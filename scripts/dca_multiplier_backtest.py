#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""指数估值分位 → 定投倍数 规则回测（离线，只读本地缓存，不联网、不改生产）。

问题：用户想要"低估多投、高估少投"的定投倍数规则。本脚本用本地缓存的长历史
PE/收盘序列做月频定投回测，回答：按估值分位调整定投金额，相对每月定额，
到底能不能提高资金加权收益（IRR）与期末份额/市值。

口径（先声明，属预登记）：
  - 信号：滚动 N 年 PE 分位（默认 5 年，至少 3 年样本才出信号）
  - 倍数规则（候选，全部样本内设定）：
      R1 三档：分位<=30 → 1.5 倍；30~70 → 1.0 倍；>=70 → 0.5 倍
      R2 线性：倍数 = 1.5 - 分位*1.0（分位0→1.5，分位100→0.5）
      R3 加倍/停投：分位<=30 → 2.0 倍；30~70 → 1.0；>=70 → 0（停投，钱留现金）
      R4 反向（对照）：分位>=70 → 1.5 倍，<=30 → 0.5 倍（检验方向是否真的重要）
  - 每月第一个交易日按当日收盘买入，金额=基准额×倍数；R3 停投月金额留现金不计息
  - 对比基准：每月定额 1.0 倍
  - 绩效：资金加权 IRR（XIRR 近似，月内投入）、期末市值、累计投入、份额加权成本

数据质量：缓存 pe/close 首条为 20050101 哨兵、且可能含发布日前回填历史，
        故必须按 publish 日过滤并丢弃哨兵首条（见 docs/29 §6.1）。
"""
from __future__ import annotations

import json
import os
import pickle
import re
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "cache"
OUT = ROOT / "data" / "dca_multiplier_backtest.json"

# 可回测的宽基/策略指数（代码 -> 名称）；要求 PE 历史 >= 8 年
# 含 SP500 作"持续牛市"反向检验：A股样本是均值回归市，规则在趋势市可能失效。
UNIVERSE = [
    ("000300", "沪深300"),
    ("000905", "中证500"),
    ("000016", "上证50"),
    ("000922", "中证红利"),
    ("000852", "中证1000"),
    ("000906", "中证800"),
    ("SP500", "标普500(牛市检验)"),
]
PE_WIN_YEARS = 5          # 滚动分位窗口
MIN_WIN_POINTS = 36      # 窗口内最少样本（月频口径：3 年；日频需另设）
MIN_SIGNAL_YEARS = 3      # 序列至少 3 年才开始定投
# 缓存 close 为价格指数，按下表股息率补回，近似全收益口径
DIV_YIELD = {"000300": 0.022, "000905": 0.015, "000016": 0.028, "000922": 0.045,
             "000852": 0.010, "000906": 0.020, "SP500": 0.018}
DIV_YIELD_ANNUAL = 0.022  # 默认
IDLE_RATE_ANNUAL = 0.015  # 未投入部分的现金收益率（货基/活期理财，决策相关口径）
BASE_AMOUNT = 1000.0      # 基准月定投额（元，可任意缩放）
END = pd.Timestamp("2026-11-30")


def _load_cs(code: str) -> tuple[pd.Series, pd.Series, str]:
    """返回 (pe 日序列, close 日序列, publish)。已按 publish 过滤并去哨兵首条。"""
    p = CACHE / f"eqcs_v2_{code}.pkl"
    if not p.exists():
        raise FileNotFoundError(p)
    o = pickle.load(open(p, "rb"))
    pub = str(o.get("publish") or "")
    pe_raw = o.get("pe") or []
    cl_raw = o.get("close") or []

    def to_series(raw):
        # 丢首条哨兵（20050101 且第二条年份不同）
        rows = [(str(d), float(v)) for d, v in raw if v not in (None, "")]
        if len(rows) > 1 and rows[0][0] == "20050101" and rows[1][0][:4] != "2005":
            rows = rows[1:]
        s = pd.Series({pd.Timestamp(d): v for d, v in rows}).sort_index()
        return s[~s.index.duplicated(keep="last")]

    pe = to_series(pe_raw)
    cl = to_series(cl_raw)
    # 缓存 close 是**价格指数**，不含股息。定投长期收益若用价格指数会系统性低估
    # （沪深300 股息率约 2.2%/年）。此处按各自指数股息率折算补回，近似全收益口径。
    dy = DIV_YIELD.get(code, DIV_YIELD_ANNUAL)
    if dy > 0:
        cl = cl * (1.0 + dy) ** ((cl.index - cl.index[0]).days / 365.25)
    if pub:
        st = pd.Timestamp(pub)
        pe = pe[pe.index >= st]
        cl = cl[cl.index >= st]
    return pe, cl, pub


def _monthly_last(s: pd.Series) -> pd.Series:
    return s.resample("ME").last().dropna()


RULES = ["R0_定额", "R1_三档", "R2_线性", "R3_加倍停投", "R4_反向对照"]


def _irr(flows, fv, at):
    """年化 IRR（二分）。r 即年化利率，不可再 ^12（曾重复年化致结果虚高）。"""
    def npv(r):
        tot = fv
        for d, a in flows:
            n = (at.year - d.year) * 12 + (at.month - d.month)
            tot -= a * (1.0 + r) ** (n / 12.0)
        return tot
    lo, hi = -0.99, 5.0
    if npv(lo) * npv(hi) > 0:
        return float("nan")
    for _ in range(200):
        mid = (lo + hi) / 2
        if npv(lo) * npv(mid) <= 0:
            hi = mid
        else:
            lo = mid
    return float((lo + hi) / 2)   # 已是年化利率


def _mult_of(rule: str, pct: float) -> float:
    """按估值分位给出投入倍数（规则预登记，不得事后调参）。"""
    if rule == "R0_定额":
        return 1.0
    if rule == "R1_三档":
        return 1.5 if pct <= 30 else (0.5 if pct >= 70 else 1.0)
    if rule == "R2_线性":
        return max(0.3, min(2.0, 1.5 - pct / 100.0))
    if rule == "R3_加倍停投":
        return 2.0 if pct <= 30 else (0.0 if pct >= 70 else 1.0)
    if rule == "R4_反向对照":
        return 0.5 if pct <= 30 else (1.5 if pct >= 70 else 1.0)
    raise ValueError(rule)


def _sim(pe_m: pd.Series, px_m: pd.Series, rule: str, months: list,
         idle_rate: float = IDLE_RATE_ANNUAL) -> dict:
    """核心定投模拟。px_m 为可投标的（指数收盘/基金净值）月末序列。

    **两种口径都要给**：
    - deployed：只算真正投入的钱（含 IRR）——衡量"投出去的钱赚得怎么样"；
    - fixed_outlay：每月固定拿出 BASE_AMOUNT，未投入部分按 idle_rate 计息——
      这是决策相关的口径（用户每月就这么多钱，比较不同规则最终谁资产更多）。
    只报 deployed 会系统性偏袒"高估停投"类规则（它投入的本金更少）。
    """
    units = 0.0
    invested = 0.0
    idle = 0.0                     # 闲置现金账户（按 idle_rate 月复利）
    interest_earned = 0.0         # 闲置账户累计利息（用于现金守恒自检）
    flows_dep = []                 # 仅实际投入
    flows_fix = []                 # 每月固定流出 BASE_AMOUNT
    mults = []
    m_idle = (1.0 + idle_rate) ** (1.0 / 12.0) - 1.0
    for t in months:
        c = px_m.get(t, np.nan)
        if not np.isfinite(c) or c <= 0:
            continue
        # 滚动分位：过去 PE_WIN_YEARS 年（含当月）
        lo = t - pd.DateOffset(years=PE_WIN_YEARS)
        w = pe_m.loc[(pe_m.index >= lo) & (pe_m.index <= t)].dropna()
        if len(w) < MIN_WIN_POINTS:
            mult = 1.0
        else:
            cur = pe_m.loc[t]
            if not np.isfinite(cur):
                mult = 1.0
            else:
                mult = _mult_of(rule, float((w <= cur).mean() * 100.0))
        mults.append(mult)
        idle *= (1.0 + m_idle)     # 先给已有闲置现金计息
        interest_earned += idle * m_idle / (1.0 + m_idle) if m_idle else 0.0
        avail = BASE_AMOUNT + idle  # 本月可动用的全部现金：新预算 + 累积闲置
        amt = min(BASE_AMOUNT * mult, avail)   # 现金守恒：不能投入没有的钱
        if amt > 0:
            units += amt / c
            invested += amt
            flows_dep.append((t, amt))
        flows_fix.append((t, BASE_AMOUNT))
        idle = avail - amt         # 未投入部分留在闲置账户（恒 >= 0）
    if units <= 0 or not mults:
        return {}
    last_t = months[-1]
    last_c = float(px_m.loc[last_t])
    mv = units * last_c
    # 口径A（deployed）：只算投进指数的钱，期末只看指数市值（不含闲置）
    irr_dep = _irr(flows_dep, mv, last_t)
    # 口径B（fixed_outlay）：每月固定流出 BASE_AMOUNT，期末 = 指数市值 + 闲置现金
    irr_fix = _irr(flows_fix, mv + idle, last_t)
    # 现金守恒自检（精确恒等式）：投入 + 闲置 == 累计本金 + 闲置累计利息
    # 防止"mult>1 时凭空造钱"这类bug（曾使反向对照R4虚高）
    cash_in = len(months) * BASE_AMOUNT
    assert abs((invested + idle) - (cash_in + interest_earned)) < 1e-6, (
        f"现金不守恒：invested={invested} idle={idle} cash_in={cash_in} "
        f"interest={interest_earned}")
    return {
        "start": str(months[0].date()), "end": str(last_t.date()), "months": len(months),
        "invested": round(invested, 2), "idle_end": round(idle, 2),
        "idle_interest": round(interest_earned, 2),
        "end_value_invested": round(mv, 2),
        "end_assets_total": round(mv + idle, 2),
        "multiple_on_invested": round(mv / invested, 4) if invested else None,
        "irr_deployed": None if np.isnan(irr_dep) else round(float(irr_dep), 4),
        "irr_fixed_outlay": None if np.isnan(irr_fix) else round(float(irr_fix), 4),
        "avg_multiple": round(float(np.mean(mults)), 4) if mults else None,
        "units": round(units, 4),
    }


def _dca(pe_m: pd.Series, close_m: pd.Series, rule: str) -> dict:
    """月频定投回测。pe_m/close_m 为月末序列（同索引）。"""
    idx = pe_m.index
    # 起始：需至少 MIN_SIGNAL_YEARS 的 PE 历史
    start = None
    for i, t in enumerate(idx):
        hist = pe_m.loc[:t]
        if len(hist) >= MIN_SIGNAL_YEARS * 12:
            start = t
            break
    if start is None:
        return {}
    months = [t for t in idx if t >= start and t <= END]
    return _sim(pe_m, close_m, rule, months)


def _dca_window(pe_m: pd.Series, close_m: pd.Series, rule: str,
                a: str, b: str) -> dict:
    """在指定子区间内跑定投（牛市/熊市分段检验，防止全区间结论被单边行情掩盖）。"""
    ia = pd.Timestamp(a)
    ib = pd.Timestamp(b)
    months = [t for t in pe_m.index if ia <= t <= ib]
    if not months:
        return {}
    d = _sim(pe_m, close_m, rule, months)
    if not d:
        return {}
    return {"months": d["months"], "invested": d["invested"],
            "end_assets_total": d["end_assets_total"],
            "multiple_on_invested": d["multiple_on_invested"],
            "irr_fixed_outlay": d["irr_fixed_outlay"],
            "avg_multiple": d["avg_multiple"]}


WINDOWS = [
    ("单边上涨 2014-07~2015-06", "2014-07-31", "2015-06-30"),
    ("单边上涨 2019-01~2021-02", "2019-01-31", "2021-02-28"),
    ("单边下跌 2021-03~2024-01", "2021-03-31", "2024-01-31"),
    ("震荡 2016-01~2018-12", "2016-01-31", "2018-12-31"),
]

# ---- 趋势市反向检验：A股样本是均值回归市，必须验证"高估停投"在持续牛市里会不会跑输 ----
# 信号：标普500 PE（data/cache/eqidx_v1_SP500.pkl，周频 2016-12~2026-12）
# 可投标的：161125 易方达标普500指数(QDII-LOF)（NAV 2016-12~2026-12）
#          270042 广发纳斯达克100ETF联接(QDII)A（NAV 2012-08~2026-12，更强的趋势市）
US_SIGNAL_PKL = CACHE / "eqidx_v1_SP500.pkl"
US_CASES = [
    ("161125", "标普500指数LOF（SP500 PE分位驱动）"),
    ("270042", "纳指100联接（SP500 PE分位驱动，更强趋势市）"),
]


def _load_sp500_pe() -> pd.Series:
    """标普500 PE 月频序列（周频历史取月末），2016-12 ~ 2026-12。"""
    o = pickle.load(open(US_SIGNAL_PKL, "rb"))
    rows = o.get("pe_hist") or []
    if not rows:
        raise RuntimeError("SP500 pe_hist 为空")
    s = pd.Series({pd.Timestamp(int(r["ts"]), unit="ms"): float(r["pe"]) for r in rows})
    s = s.sort_index()
    return _monthly_last(s)


def _load_fund_nav(code: str) -> pd.Series:
    """基金复权净值（本地 nav_<code>.pkl，列 date/nav）。"""
    d = pickle.load(open(CACHE / f"nav_{code}.pkl", "rb"))
    if not isinstance(d, pd.DataFrame) or "date" not in d.columns or "nav" not in d.columns:
        raise RuntimeError(f"{code} 净值结构异常：{type(d)}")
    s = pd.Series(pd.to_numeric(d["nav"], errors="coerce").values,
                  index=pd.to_datetime(d["date"]))
    s = s.dropna().sort_index()
    return s[~s.index.duplicated(keep="last")]


def _us_case(pe_m: pd.Series, nav: pd.Series) -> dict:
    """用标普PE分位驱动 QDII 指数基金定投，返回各规则结果（不补股息：基金净值已含分红再投资）。"""
    nav_m = _monthly_last(nav)
    start = max(pe_m.index[0], nav_m.index[0])
    start = start + pd.DateOffset(years=MIN_SIGNAL_YEARS)
    end = min(END, pe_m.index[-1], nav_m.index[-1])
    months = [t for t in nav_m.index if start <= t <= end]
    out = {}
    for rule in RULES:
        d = _sim(pe_m, nav_m, rule, months)
        if d:
            out[rule] = d
    return {"range": f"{start.date()}~{end.date()}", "rules": out}


def main() -> int:
    rules = ["R0_定额", "R1_三档", "R2_线性", "R3_加倍停投", "R4_反向对照"]
    all_out = {}
    print(f"{'指数':10} {'规则':12} {'区间':24} {'月数':>4} {'累计投入':>10} {'期末市值':>10} {'市值/投入':>8} {'年化IRR':>8} {'均倍数':>6}")
    for code, name in UNIVERSE:
        try:
            pe, cl, pub = _load_cs(code)
        except Exception as e:                     # noqa: BLE001
            print(f"{name:10} 跳过：{e}")
            continue
        pe_m = _monthly_last(pe)
        cl_m = _monthly_last(cl)
        # 对齐
        idx = pe_m.index.intersection(cl_m.index)
        pe_m, cl_m = pe_m.reindex(idx).dropna(), cl_m.reindex(idx)
        idx = pe_m.index.intersection(cl_m.index)
        pe_m, cl_m = pe_m.reindex(idx), cl_m.reindex(idx)
        if len(pe_m) < 48:
            print(f"{name:10} PE 月样本仅 {len(pe_m)} 个月，跳过")
            continue
        print(f"--- {name}（{code}，发布 {pub}）PE 月样本 {len(pe_m)} 个，"
              f"{pe_m.index.min().date()} ~ {pe_m.index.max().date()} ---")
        res = {}
        print(f"{'指数':10} {'规则':12} {'区间':24} {'月数':>4} {'实际投入':>9} {'期末总资产':>10} "
              f"{'投入市值比':>10} {'投入IRR':>8} {'固定月投IRR':>10} {'均倍数':>6}")
        for r in rules:
            d = _dca(pe_m, cl_m, r)
            if not d:
                continue
            res[r] = d
            print(f"{name:10} {r:12} {d['start']}~{d['end']} {d['months']:4d} "
                  f"{d['invested']:9.0f} {d['end_assets_total']:10.0f} {d['multiple_on_invested']:10.3f} "
                  f"{(d['irr_deployed'] or 0)*100:7.2f}% {(d['irr_fixed_outlay'] or 0)*100:9.2f}% "
                  f"{d['avg_multiple']:6.2f}")
        all_out[code] = {"name": name, "publish": pub,
                         "pe_months": len(pe_m),
                         "pe_span": [str(pe_m.index.min().date()), str(pe_m.index.max().date())],
                         "results": res}
        print()
        # 分段检验：牛市里"高估停投"会怎样（关键稳健性检查）
        seg_out = {}
        print(f"  分段检验（{name}）：固定月投口径 期末总资产/总投入")
        hdr = "    {:26}".format("区间") + "".join(f"{r:>14}" for r in rules)
        print(hdr)
        for lab, a, b in WINDOWS:
            row = {}
            cells = []
            for r in rules:
                d = _dca_window(pe_m, cl_m, r, a, b)
                row[r] = d
                cells.append(f"{d.get('irr_fixed_outlay', float('nan'))*100:13.2f}%" if d and d.get('irr_fixed_outlay') is not None else f"{'—':>14}")
            print(f"    {lab:26}" + "".join(cells))
            seg_out[lab] = row
        all_out[code]["segments"] = seg_out
        print()

    # ---- 趋势市反向检验（关键稳健性检查）----
    print("=" * 78)
    print("趋势市反向检验：标普500 PE 分位驱动 QDII 指数定投（持续牛市，非均值回归）")
    print("若 R3_加倍停投 在此明显跑输 R0_定额，则『低估多投/高估停投』只在均值回归市成立")
    print("=" * 78)
    us_out = {}
    try:
        sp_pe = _load_sp500_pe()
        print(f"信号：标普500 PE 月样本 {len(sp_pe)} 个，"
              f"{sp_pe.index.min().date()} ~ {sp_pe.index.max().date()}")
        for code, label in US_CASES:
            try:
                nav = _load_fund_nav(code)
            except Exception as e:
                print(f"{label} 跳过：{e}")
                continue
            r = _us_case(sp_pe, nav)
            if not r or not r.get("rules"):
                print(f"{label} 样本不足，跳过")
                continue
            print(f"--- {label}（{code}）区间 {r['range']}，净值 "
                  f"{nav.index.min().date()}~{nav.index.max().date()} ---")
            print(f"    {'规则':14}{'月数':>5}{'实际投入':>10}{'期末总资产':>11}"
                  f"{'投入市值比':>10}{'投入IRR':>10}{'固定月投IRR':>12}{'均倍数':>8}")
            for rule in RULES:
                d = r["rules"].get(rule) or {}
                if not d:
                    print(f"    {rule:14}{'—':>5}")
                    continue
                irr_d = d.get("irr_deployed")
                irr_f = d.get("irr_fixed_outlay")
                print(f"    {rule:14}{d['months']:>5}{d['invested']:>10.0f}{d['end_assets_total']:>11.0f}"
                      f"{d['multiple_on_invested']:>10.3f}"
                      f"{(irr_d*100 if irr_d is not None else float('nan')):>9.2f}%"
                      f"{(irr_f*100 if irr_f is not None else float('nan')):>11.2f}%{d['avg_multiple']:>8.2f}")
            us_out[code] = {"label": label, **r}
            print()
    except Exception as e:
        print(f"趋势市反向检验跳过：{e}")
    all_out["us_reverse_test"] = us_out

    OUT.write_text(json.dumps(all_out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结果已写入 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
