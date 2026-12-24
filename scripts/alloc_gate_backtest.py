#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""情绪极值门控下的三仓组合回测（离线，只读缓存，不联网、不改生产）。

用户 2026-12-24 提出的三个担忧（原话要点）：
  1) 市场疯狂、人人说"一定涨"时确实危险；没人讨论时才是机会；
  2) 保留底仓，行业腰斩时底仓会吃满跌幅，且下跌惯性一旦形成会跌很久；
  3) 真到谷底时没有足够子弹买入。

本脚本把这套直觉写成可检验的规则，并给出历史数字，回答：
  - 极值门控（≥80 减权益 / ≤30 用弹药加仓）相对静态组合到底有没有改善？
  - 底仓在熊市里实际吃掉多少回撤？
  - 弹药留多少才够在谷底加仓？

数据全部来自本地缓存（nav_*.pkl / bond_index_wealth*.pkl / data.js market.backtest），
代理资产仅为近似，不构成投资建议。

用法：.venv/Scripts/python.exe scripts/alloc_gate_backtest.py
"""
from __future__ import annotations

import json
import os
import re
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "data", "cache")
sys.path.insert(0, ROOT)

END = pd.Timestamp("2026-11-30")
# 情绪序列起点 2011-07，动态规则只能从这里开始
GATE_START = pd.Timestamp("2011-07-31")
BOND_FEE = 0.0050
RF_ANNUAL = 0.015          # 现金/货基近似收益（当前水平，历史段偏高，属保守近似）

# 平衡偏进取主方案（docs/23 主方案），此处改为三仓 + 弹药结构
BASE = {"a_share": 0.30, "dividend": 0.15, "overseas": 0.10, "bond": 0.35, "cash": 0.10}
EQUITY_KEYS = ["a_share", "dividend", "overseas"]
BOND_KEYS = ["bond"]


def _nav(code: str) -> pd.Series:
    d = pd.read_pickle(os.path.join(CACHE, f"nav_{code}.pkl"))
    s = pd.Series(d["nav"].to_numpy(), index=pd.to_datetime(d["date"]))
    return s.sort_index()


def _monthly_ret(s: pd.Series) -> pd.Series:
    s = s.dropna().sort_index()
    s = s[~s.index.duplicated(keep="last")]
    return s.resample("ME").last().dropna().pct_change()


def load_returns() -> pd.DataFrame:
    a = _monthly_ret(_nav("110020"))          # 沪深300ETF联接
    d = _monthly_ret(_nav("090010"))          # 中证红利指数基金
    us = _monthly_ret(_nav("270042"))         # 纳指100联接
    hk = _monthly_ret(_nav("000071"))         # 恒生ETF联接
    ov = 0.5 * us + 0.5 * hk
    b = pd.read_pickle(os.path.join(CACHE, "bond_index_wealth.pkl"))
    bs = pd.Series(b["value"].to_numpy(), index=pd.to_datetime(b["date"])).sort_index()
    bond = _monthly_ret(bs)
    bond = (1.0 + bond) / (1.0 + BOND_FEE) ** (1.0 / 12.0) - 1.0
    cash = pd.Series(RF_ANNUAL / 12.0, index=bond.index)
    df = pd.concat({"a_share": a, "dividend": d, "overseas": ov,
                    "bond": bond, "cash": cash}, axis=1).dropna()
    return df[(df.index >= pd.Timestamp("2010-01-31")) & (df.index <= END)]


def load_sentiment() -> pd.Series:
    """data.js 内嵌的 market.backtest（月度综合情绪分）。"""
    s = open(os.path.join(ROOT, "web", "data.js"), encoding="utf-8").read()
    m = re.search(r"window\.CARD_DATA\s*=\s*(\{.*\})\s*;?\s*$", s, re.S)
    d = json.loads(m.group(1))
    bt = (d.get("market") or {}).get("backtest") or []
    rows = []
    for r in bt:
        if r.get("score") is None:
            continue
        rows.append((pd.Timestamp(str(r["d"]) + "-01") + pd.offsets.MonthEnd(0), float(r["score"])))
    ser = pd.Series(dict(rows)).sort_index()
    return ser


def metrics(r: pd.Series, rf_annual: float = RF_ANNUAL) -> dict:
    r = r.dropna()
    if r.empty:
        return {}
    nav = (1.0 + r).cumprod()
    yrs = len(r) / 12.0
    cagr = nav.iloc[-1] ** (1.0 / yrs) - 1.0
    dd = (nav / nav.cummax() - 1.0).min()
    vol = r.std(ddof=0) * np.sqrt(12.0)
    sharpe = (cagr - rf_annual) / vol if vol > 0 else float("nan")
    return {"cagr": cagr, "mdd": dd, "vol": vol, "sharpe": sharpe,
            "end": float(nav.iloc[-1]), "n": len(r)}


def run_static(rets: pd.DataFrame, w: dict, rebalance: str = "M") -> pd.Series:
    cols = list(w)
    wv = np.array([w[c] for c in cols], dtype=float)
    port = (rets[cols] * wv).sum(axis=1)
    return port


def run_gate(rets: pd.DataFrame, score: pd.Series, base: dict,
             hi: float = 80.0, lo: float = 30.0,
             hi_mult: float = 0.5, lo_mult: float = 1.2,
             band: float = 0.05) -> tuple[pd.Series, list]:
    """极值门控 + 偏离触发再平衡。

    规则（每月末只看已公布的当月情绪分）：
      - score >= hi  → 权益目标 = 基准权益 × hi_mult（默认 0.5），差额转入 cash（弹药）
      - score <= lo  → 权益目标 = 基准权益 × lo_mult（默认 1.2），从 cash 划出（弹药→权益）
      - 其余月份     → 维持基准
      - 仅当目标权重与当前权重偏离 > band 时才交易（降低换手）
      - 债券权重不变，权益/现金此消彼长；权益内部按基准比例缩放
    """
    cols = list(base)
    b_eq = sum(base[k] for k in EQUITY_KEYS)
    eq_inner = {k: base[k] / b_eq for k in EQUITY_KEYS}
    w = dict(base)                      # 当前权重
    out, trades = [], []
    for t, row in rets.iterrows():
        sc = score.get(t, np.nan)       # 当月末情绪分（同月可知）
        if not np.isnan(sc):
            if sc >= hi:
                tgt_eq = b_eq * hi_mult
                act = "减权益"
            elif sc <= lo:
                tgt_eq = min(b_eq * lo_mult, b_eq + base["cash"])
                act = "用弹药加仓"
            else:
                tgt_eq = b_eq
                act = "不动"
            tgt = dict(base)
            for k in EQUITY_KEYS:
                tgt[k] = tgt_eq * eq_inner[k]
            tgt["cash"] = base["cash"] + (b_eq - tgt_eq)
            # 偏离触发
            dev = max(abs(tgt[k] - w[k]) for k in cols)
            if dev > band:
                trades.append((t.date(), act, round(float(sc), 1), round(dev, 4)))
                w = dict(tgt)
        # 当月收益按期初权重（t-1 末决定），此处用更新后的 w 近似（月末信号月末调仓）
        out.append(float(sum(w[k] * row[k] for k in cols)))
    return pd.Series(out, index=rets.index), trades


def run_gate_hyst(rets: pd.DataFrame, score: pd.Series, base: dict,
                  hi: float = 80.0, lo: float = 30.0,
                  exit_hi: float = 60.0, exit_lo: float = 50.0,
                  confirm: int = 2, hi_mult: float = 0.5, lo_mult: float = 1.2,
                  band: float = 0.05) -> tuple[pd.Series, list]:
    """带滞回/确认期的极值门控。

    动机：月度情绪分在 80 上下抖动时，单月触发会被下一个月立刻撤销（2015-01 92.5 减仓、
    2015-02 75.3 即加回），风控等于没做。故加滞回带 + 确认月数：
      - 进入"减仓态"：score >= hi（连续 confirm 月）
      - 退出"减仓态"：score < exit_hi（连续 confirm 月）
      - 进入"加仓态"：score <= lo（连续 confirm 月）
      - 退出"加仓态"：score > exit_lo（连续 confirm 月）
    """
    cols = list(base)
    b_eq = sum(base[k] for k in EQUITY_KEYS)
    eq_inner = {k: base[k] / b_eq for k in EQUITY_KEYS}
    w = dict(base)
    state = "base"          # base / reduce / add
    cnt_hi = cnt_lo = cnt_exhi = cnt_exlo = 0
    out, trades = [], []
    for t, row in rets.iterrows():
        sc = score.get(t, np.nan)
        if not np.isnan(sc):
            # 状态机
            cnt_hi = cnt_hi + 1 if sc >= hi else 0
            cnt_lo = cnt_lo + 1 if sc <= lo else 0
            cnt_exhi = cnt_exhi + 1 if sc < exit_hi else 0
            cnt_exlo = cnt_exlo + 1 if sc > exit_lo else 0
            if state != "reduce" and cnt_hi >= confirm:
                state = "reduce"
            elif state == "reduce" and cnt_exhi >= confirm:
                state = "base"
            if state != "add" and cnt_lo >= confirm:
                state = "add"
            elif state == "add" and cnt_exlo >= confirm:
                state = "base"
            tgt_eq = b_eq if state == "base" else (
                b_eq * hi_mult if state == "reduce" else min(b_eq * lo_mult, b_eq + base["cash"]))
            tgt = dict(base)
            for k in EQUITY_KEYS:
                tgt[k] = tgt_eq * eq_inner[k]
            tgt["cash"] = base["cash"] + (b_eq - tgt_eq)
            dev = max(abs(tgt[k] - w[k]) for k in cols)
            if dev > band:
                trades.append((t.date(), {"base": "回基准", "reduce": "减权益", "add": "用弹药加仓"}[state],
                                round(float(sc), 1), round(dev, 4)))
                w = dict(tgt)
        out.append(float(sum(w[k] * row[k] for k in cols)))
    return pd.Series(out, index=rets.index), trades


def main() -> int:
    rets = load_returns()
    score = load_sentiment()
    print(f"资产月收益样本：{rets.index.min().date()} ~ {rets.index.max().date()}，{len(rets)} 个月")
    print(f"情绪分样本：{score.index.min().date()} ~ {score.index.max().date()}，{len(score)} 个月")
    print(f"基准权重：{BASE}（权益合计 {sum(BASE[k] for k in EQUITY_KEYS):.0%}）")
    print(f"现金近似收益：年化 {RF_ANNUAL:.1%}；债券扣费 {BOND_FEE:.2%}/年\n")

    dyn = rets[rets.index >= GATE_START]
    sc = score.reindex(dyn.index).ffill()
    print(f"门控回测区间：{dyn.index.min().date()} ~ {dyn.index.max().date()}，{len(dyn)} 个月")
    print(f"该区间情绪分覆盖：{sc.notna().sum()} 个月；≥80 的 {(sc >= 80).sum()} 个月；"
          f"≤30 的 {(sc <= 30).sum()} 个月\n")

    rows = []
    # 1) 静态基准（含10%现金弹药）
    rows.append(("静态三仓（含10%弹药）", metrics(run_static(dyn, BASE))))
    # 2) 无弹药：现金并入债券
    no_cash = dict(BASE); no_cash["bond"] += no_cash["cash"]; no_cash["cash"] = 0.0
    rows.append(("静态三仓（无弹药）", metrics(run_static(dyn, no_cash))))
    # 3) 60/40 经典
    rows.append(("经典60/40（股60/债40）", metrics(run_static(dyn, {"a_share": 0.60, "dividend": 0.0,
                                                          "overseas": 0.0, "bond": 0.40, "cash": 0.0}))))
    # 4) 纯股
    rows.append(("纯沪深300（110020）", metrics(dyn["a_share"])))
    # 5) 门控
    for hm, lm, tag in ((0.5, 1.2, "门控 A：≥80减半/≤30加2成"),
                        (0.6, 1.15, "门控 B：≥80减4成/≤30加1.5成"),
                        (0.4, 1.3, "门控 C：≥80减6成/≤30加3成")):
        r, tr = run_gate(dyn, sc, BASE, hi_mult=hm, lo_mult=lm)
        m = metrics(r)
        m["trades"] = len(tr)
        rows.append((tag, m))
    # 6) 只减不加（纯风控）
    r, tr = run_gate(dyn, sc, BASE, hi_mult=0.5, lo_mult=1.0)
    m = metrics(r); m["trades"] = len(tr)
    rows.append(("门控 D：只减不加（≥80减半，≤30不动）", m))
    # 7) 只加不减（纯机会）
    r, tr = run_gate(dyn, sc, BASE, hi_mult=1.0, lo_mult=1.2)
    m = metrics(r); m["trades"] = len(tr)
    rows.append(("门控 E：只加不减（≤30加2成）", m))

    # 8) 滞回/确认期门控：修复"单月触发被次月撤销"的噪声问题
    hyst_specs = [
        ("门控 H1：≥80减半/≤30加2成（滞回·连2月）", dict(hi=80.0, lo=30.0, exit_hi=60.0, exit_lo=50.0, confirm=2, hi_mult=0.5, lo_mult=1.2)),
        ("门控 H2：≥80减4成/≤30加1.5成（滞回·连2月）", dict(hi=80.0, lo=30.0, exit_hi=60.0, exit_lo=50.0, confirm=2, hi_mult=0.6, lo_mult=1.15)),
        ("门控 H3：≥80减半/≤30加2成（滞回·连1月）", dict(hi=80.0, lo=30.0, exit_hi=60.0, exit_lo=50.0, confirm=1, hi_mult=0.5, lo_mult=1.2)),
    ]
    h1_series = None
    for tag, kw in hyst_specs:
        r, tr = run_gate_hyst(dyn, sc, BASE, **kw)
        m = metrics(r); m["trades"] = len(tr)
        rows.append((tag, m))
        if tag.startswith("门控 H1"):
            h1_series, h1_trades = r, tr

    print(f"{'方案':38} {'年化':>7} {'最大回撤':>9} {'年化波动':>8} {'Sharpe':>7} {'期末净值':>8} {'调仓次数':>8}")
    for name, m in rows:
        if not m:
            continue
        print(f"{name:38} {m['cagr']*100:6.2f}% {m['mdd']*100:8.2f}% {m['vol']*100:7.2f}% "
              f"{m['sharpe']:7.2f} {m['end']:8.3f} {m.get('trades', 0):8d}")

    # 换手与交易明细（门控 A）
    rA, trA = run_gate(dyn, sc, BASE, hi_mult=0.5, lo_mult=1.2)
    print(f"\n门控 A 调仓时点（共 {len(trA)} 次）：")
    for t, act, s, dev in trA:
        print(f"  {t}  {act:8} 情绪分 {s:5.1f}  最大权重偏离 {dev:.3f}")

    # 熊市段表现：底仓到底吃掉多少（注意：门控必须在**全区间**连续运行后再切片，
    # 否则子区间回测会丢失区间前已降下来的仓位，得出"门控没用"的假结论）
    print("\n熊市区间表现（沪深300联接 从峰到谷；门控为全区间连续运行后的切片）：")
    episodes = [("2015-06~2016-01", "2015-05-31", "2016-01-31"),
                ("2018-01~2019-01", "2018-01-31", "2019-01-31"),
                ("2021-06~2024-01", "2021-05-31", "2024-01-31")]
    full_static = run_static(dyn, BASE)
    full_gate, _ = run_gate(dyn, sc, BASE, hi_mult=0.5, lo_mult=1.2)
    for lab, a, b in episodes:
        seg = dyn.loc[(dyn.index >= a) & (dyn.index <= b)]
        if seg.empty:
            continue
        idx = seg.index
        eq = float((1.0 + seg["a_share"]).prod() - 1.0)
        p = float((1.0 + full_static.reindex(idx)).prod() - 1.0)
        gg = float((1.0 + full_gate.reindex(idx)).prod() - 1.0)
        hh = float((1.0 + h1_series.reindex(idx)).prod() - 1.0) if h1_series is not None else float("nan")
        print(f"  {lab}: 沪深300 {eq*100:7.2f}% | 静态三仓 {p*100:7.2f}% | 门控A {gg*100:7.2f}% | 滞回H1 {hh*100:7.2f}%")

    # 最大回撤发生时点（解释"门控与静态回撤相同"的原因）
    print("\n最大回撤区间（静态 vs 门控A vs 滞回H1）：")
    cand = [("静态三仓", full_static), ("门控A", full_gate)]
    if h1_series is not None:
        cand.append(("滞回H1", h1_series))
    for tag, ser in cand:
        nav = (1.0 + ser).cumprod()
        ddv = nav / nav.cummax() - 1.0
        end = ddv.idxmin()
        peak = nav.loc[:end].idxmax()
        print(f"  {tag}: 峰 {peak.date()} → 谷 {end.date()}，回撤 {ddv.min()*100:.2f}%；"
              f"该谷底月情绪分 {score.get(end, float('nan')):.1f}")

    # 弹药充足性：谷底可加仓量
    print("\n弹药充足性（谷底可把权益仓位抬到多少）：")
    b_eq = sum(BASE[k] for k in EQUITY_KEYS)
    for cash_w in (0.05, 0.10, 0.15, 0.20, 0.30):
        room = b_eq + cash_w          # 全部弹药打完的权益上限（债券不动）
        print(f"  现金弹药 {cash_w:.0%} → 权益可由 {b_eq:.0%} 最高加到 {room:.0%}"
              f"（+{cash_w*100:.0f}pp，相对基准 {room/b_eq:.2f} 倍）")

    # 错过最好月份的风险（回应"空仓等谷底"）
    print("\n错过最好月份对长期收益的影响（沪深300联接 2010-01~2026-11）：")
    a = rets["a_share"].dropna()
    full = (1.0 + a).prod() ** (12.0 / len(a)) - 1.0
    print(f"  全部持有：{full*100:.2f}%/年")
    for k in (3, 5, 10, 20):
        best = a.nlargest(k).index
        rest = a.drop(index=best)
        c = (1.0 + rest).prod() ** (12.0 / len(rest)) - 1.0
        print(f"  错过最好 {k:2d} 个月：{c*100:6.2f}%/年")

    # 输出 JSON 供文档引用
    res = {"base": BASE, "rf_annual": RF_ANNUAL, "bond_fee": BOND_FEE,
           "window": [str(dyn.index.min().date()), str(dyn.index.max().date())],
           "rows": [{"name": n, **{k: (float(v) if isinstance(v, (int, float, np.floating)) else v)
                                   for k, v in m.items()}} for n, m in rows],
           "gate_a_trades": [[str(t), act, s, dev] for t, act, s, dev in trA]}
    out = os.path.join(ROOT, "data", "alloc_gate_backtest.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    print(f"\n结果已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
