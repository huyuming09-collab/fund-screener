#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""低估定投高估定卖 —— v3：数据净化后的重做（2026-12-24 用户质疑触发）

为什么有 v3
==========
用户第三次质疑结论（m04893）：「按理说纯行业股按这个策略来至少不会负收益，年化也不会低于债券」。
追查时发现**宇宙数据本身有污染**，与用户前两次抓到我的错误同类（中证全指自由现金流 932365
2024 年发布却用 2015 起回溯）。审计结论（pytest-tmp/audit_universe_integrity.py）：

  1) **91/143 只指数序列开头有伪造的 2005-01-01 孤立点**（46 只首值恰为 1000.00）。
     根因已定位：`fundscorer/eqindex.py` 第 828-834 行请求中证官网时写死
     `startDate=20050101`，中证会在**请求的起始日**返回一个点，即使该指数当时并不存在。
  2) **41/143 只指数的官方发布日晚于回测起点 2018-01-01**（本地缓存
     `data/cache/eqcs_v2_*.pkl` 的 `publish` 字段）。这些指数 2018~发布日之间的历史是
     中证**回溯编制**的——当时市场上不存在、买不到，用它做「可投资」回测会系统性高估策略。
     例：中证全指自由现金流 932365 发布 2024-12-11，却参与 2018 年起的回测。
  3) **6 只指数的真实日频起点晚于 2018-01-01**（如中证科创创业人工智能 932456 真实起点
     2019-12-31），`close.asof(grid)` 在 2018~2019 年会取到那个从未存在过的 1000.00 价格
     → 虚增收益；`pct_at()` 在 hist 只有 2 个点时会退化成「2 个点算分位」→ 估值信号是垃圾。

v3 做了什么
===========
  ① **剔除伪造起点**：序列开头与下一个观测间隔 >180 天的点一律删除（日频价格序列不可能
     合法地在开头断档半年以上）。这是「2005-01-01 孤立点」的通用识别。
  ② **可投资性闸门**：`publish <= 2018-01-01`（发布日可得时）**且** 净化后的真实日频起点
     `<= 2018-01-01`。不满足者**整只剔除**，不参与回测。
     理由：这是唯一无前视的口径——你只能持有回测起点当时已经存在、已经在发布日之后
     正常运行的指数。代价是偏保守（剔除了后来才发布的好指数），但不会虚增。
  ③ **公平基准**：等权持有基准同样扣 0.50%/年管理费（`bench_same_flows_hold` 已扣）。
  ④ 其余口径（分位定义、买入/卖出档位、成本、月预算）与 v2 完全一致，可直接对照。

用户断言的检验口径
==================
  断言①「至少不会负收益」→ 用滚动 3 年窗口 IRR 是否全部 >0 检验。
  断言②「年化不会低于债券」→ 用同额同期投入中债新综合财富的 IRR 作为下界基准，
     因为策略在「无标的分位 ≤30%」时资金留现金并计息，理论上收益下界≈现金收益率。
     **只有在现金按债券收益率计息时，断言②才是数学必然**；现金不计息则不然——v3 同时
     跑两种现金口径，把这个差别摆到台面上。

运行：.venv/Scripts/python.exe scripts/industry_valuation_dca_v3.py
"""
from __future__ import annotations

import json
import pickle
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import industry_valuation_backtest as ivb          # noqa: E402
import industry_valuation_dca_v2 as v2             # noqa: E402

START = v2.START
END = v2.END
GAP_DAYS_FAKE = 180          # 开头与下一观测间隔超过此天数 → 判定为伪造起点


# ------------------------------------------------------------------ 数据净化
def drop_fabricated_lead(s: pd.Series) -> tuple[pd.Series, int]:
    """删除序列开头的伪造孤立点。返回 (净化后序列, 删除点数)。"""
    if s is None or len(s) < 3:
        return s, 0
    idx = s.index
    i = 0
    while i + 1 < len(s) and (idx[i + 1] - idx[i]).days > GAP_DAYS_FAKE:
        i += 1
    return (s.iloc[i:], i) if i > 0 else (s, 0)


def load_publish(code: str) -> str:
    """从项目本地缓存取中证指数的官方发布日；取不到返回空串。"""
    bare = code[3:] if code.startswith("CSI") else code
    for key in (f"eqcs_v2_{bare}", f"eqcs_v2_{code}", f"eqcs_v1_{bare}", f"eqcs_v1_{code}"):
        f = ROOT / "data" / "cache" / f"{key}.pkl"
        if not f.exists():
            continue
        try:
            d = pickle.load(open(f, "rb"))
        except Exception:                                   # noqa: BLE001
            continue
        p = d.get("publish") or d.get("publishDate") or "" if isinstance(d, dict) else ""
        if p:
            return str(p)
    return ""


def build_clean_universe(indices, verbose: bool = True):
    """净化宇宙。返回 (clean_uni, audit_rows, excluded_rows)。"""
    raw = ivb.build_universe(indices)
    clean, audit, excluded = [], [], []
    for code, name, typ, vstyle, pe, pb, close in raw:
        if close is None or pe is None:
            excluded.append({"code": code, "name": name, "type": typ, "publish": load_publish(code) or "缓存无",
                             "real_start": "无", "fake_lead_dropped": 0, "n_obs": 0, "first_value": None,
                             "reason": "缺 close 或 pe 序列"})
            continue
        close_c, n_drop_close = drop_fabricated_lead(close.dropna().sort_index())
        pe_c, n_drop_pe = drop_fabricated_lead(pe.dropna().sort_index())
        if pb is None or len(pb.dropna()) == 0:
            # 无 PB 序列：只能用 PE 分位，comp_pct 会自动退回 PE（见 ivb.comp_pct）
            pb_c, n_drop_pb = pd.Series(dtype=float), 0
        else:
            pb_c, n_drop_pb = drop_fabricated_lead(pb.dropna().sort_index())
        pub = load_publish(code)
        real_start = close_c.index[0] if len(close_c) else None
        reason = []
        if pub and pub > str(START.date()):
            reason.append(f"发布日 {pub} 晚于起点（历史为中证回溯编制，当时不可投资）")
        if real_start is None or real_start > START:
            reason.append(f"真实日频起点 {real_start.date() if real_start is not None else '无'} 晚于起点")
        row = {"code": code, "name": name, "type": typ,
               "publish": pub or "缓存无", "real_start": str(real_start.date()) if real_start is not None else "无",
               "fake_lead_dropped": n_drop_close, "n_obs": len(close_c),
               "first_value": float(close_c.iloc[0]) if len(close_c) else None}
        if reason:
            excluded.append({**row, "reason": "；".join(reason)})
        else:
            clean.append((code, name, typ, vstyle, pe_c, pb_c, close_c))
            audit.append(row)
    if verbose:
        print(f"[宇宙] 原始 {len(raw)} 只 → 净化后 {len(clean)} 只（剔除 {len(excluded)} 只）")
        n_fake = sum(1 for r in audit if r["fake_lead_dropped"] > 0)
        print(f"       净化后仍删除伪造起点的指数：{n_fake} 只")
    return clean, audit, excluded


def prep(uni, grid):
    comp_pct_s, close_at = {}, {}
    for code, name, typ, vstyle, pe, pb, close in uni:
        close_at[code] = close.asof(grid)
        comp_pct_s[code] = pd.Series(
            [ivb.comp_pct(ivb.pct_at(pe, T), ivb.pct_at(pb, T), vstyle) for T in grid],
            index=grid)
    return comp_pct_s, close_at


def run_set(uni, grid, bm, label):
    """跑一套口径并打印对照。"""
    comp_pct_s, close_at = prep(uni, grid)
    out = {}
    for sub_label, kw in [
        ("口径A 固定月预算·估值定分配（现金按中债计息）", dict(mode="A", cash_accrues=True)),
        ("口径A 但现金不计息", dict(mode="A", cash_accrues=False)),
        ("口径B 每标的基准额×倍数（现金按中债计息）", dict(mode="B", cash_accrues=True)),
        ("口径B_cap B+月投入封顶", dict(mode="B_cap", cash_accrues=True)),
    ]:
        r = v2.run_dca(uni, comp_pct_s, close_at, grid, cash_yield=bm, **kw)
        b_bond = v2.bench_same_flows_bond(r["flows"], bm, grid)
        b_hold = v2.bench_same_flows_hold(uni, close_at, r["flows"], grid)
        out[sub_label] = {"r": r, "bond": b_bond, "hold": b_hold}
        v2.report(f"{label}｜{sub_label[:14]}", r, b_bond, b_hold)
        print(f"    └ n标的 {len(uni)}｜定投月 {r['invest_months']}｜买入 {r['buys']}｜卖出 {r['sells']}"
              f"｜平均现金占比 {r['cash_share_avg']*100:.1f}%"
              f"｜同额中债IRR {v2.fmt(b_bond['irr'])}｜同额等权持有IRR {v2.fmt(b_hold['irr'])}"
              f"｜策略−中债 {(r['irr']-b_bond['irr'])*100:+.2f}pp")
    return out, comp_pct_s, close_at


def rolling_3y(uni, comp_pct_s, close_at, grid, bm, label):
    rows = []
    for yr in range(2018, 2025):
        s0, s1 = pd.Timestamp(f"{yr}-01-01"), pd.Timestamp(f"{yr+3}-01-01")
        g2 = grid[(grid >= s0) & (grid < s1)]
        if len(g2) < 100:
            continue
        cs2 = {k: v.loc[g2] for k, v in comp_pct_s.items()}
        cl2 = {k: v.loc[g2] for k, v in close_at.items()}
        r = v2.run_dca(uni, cs2, cl2, g2, cash_yield=bm, mode="A")
        b_bond = v2.bench_same_flows_bond(r["flows"], bm, g2)
        rows.append({"start_year": yr, "strategy_irr": r["irr"], "bond_irr": b_bond["irr"],
                     "mdd": r["mdd"]})
        print(f"  [{label}] {yr}→{yr+3}: 策略IRR {v2.fmt(r['irr']):>8} | 同额中债IRR {v2.fmt(b_bond['irr']):>8}"
              f" | 回撤 {v2.fmt(r['mdd'],1):>8}")
    return rows


def main():
    indices = ivb.load_web_indices()
    grid = pd.date_range(START, END, freq="W-FRI")
    print(f"[网格] {len(grid)} 个决策周 {grid[0].date()} → {grid[-1].date()}")
    bm = v2.bond_monthly_return()
    bm_win = bm[(bm.index >= pd.Period(grid[0], "M")) & (bm.index <= pd.Period(grid[-1], "M"))]
    tot_bond = float((1 + bm_win).prod() ** (12 / len(bm_win)) - 1)
    print(f"[债] 中债新综合财富 {grid[0].date()}→{grid[-1].date()} 期间几何年化 {v2.fmt(tot_bond)}")

    clean, audit, excluded = build_clean_universe(indices)
    print(f"\n[剔除明细] 共 {len(excluded)} 只；前 12 条：")
    for e in excluded[:12]:
        print(f"    {e['code']:<10} {e['name']:<16} {e['type']:<4} {e['reason']}")
    if len(excluded) > 12:
        print(f"    …… 其余 {len(excluded)-12} 条见 JSON")

    raw_uni = ivb.build_universe(indices)

    print("\n" + "=" * 100)
    print("一、净化后宇宙（可投资、无回溯污染、无伪造起点）")
    print("=" * 100)
    clean_out, cs_clean, cl_clean = run_set(clean, grid, bm, "净化")

    print("\n" + "=" * 100)
    print("二、原宇宙（含 41 只回溯编制指数 + 91 只伪造 2005-01-01 起点）——仅作对照，不可采信")
    print("=" * 100)
    raw_out, cs_raw, cl_raw = run_set(raw_uni, grid, bm, "原始")

    print("\n" + "=" * 100)
    print("三、分类型拆解（净化宇宙，口径A）")
    print("=" * 100)
    print(f"  {'类型':<16} {'n':>4} {'策略IRR':>9} {'TWR':>9} {'回撤':>8} {'同额等权持有':>11} {'同额中债':>9} {'策略−中债':>10}")
    breakdown = {}
    for lab, flt in [("A股行业+策略", lambda t: t in ("行业", "策略")),
                     ("海外(港股通)", lambda t: t == "海外"),
                     ("仅行业", lambda t: t == "行业"),
                     ("仅策略", lambda t: t == "策略")]:
        sub = [x for x in clean if flt(x[2])]
        if not sub:
            print(f"  {lab:<16} {0:>4} （净化后无标的）")
            continue
        cs2 = {k: v for k, v in cs_clean.items() if k in {x[0] for x in sub}}
        cl2 = {k: v for k, v in cl_clean.items() if k in {x[0] for x in sub}}
        r = v2.run_dca(sub, cs2, cl2, grid, cash_yield=bm, mode="A")
        b_bond = v2.bench_same_flows_bond(r["flows"], bm, grid)
        b_hold = v2.bench_same_flows_hold(sub, cl2, r["flows"], grid)
        breakdown[lab] = {"n": len(sub), "irr": r["irr"], "twr": r["twr"], "mdd": r["mdd"],
                          "hold_irr": b_hold["irr"], "bond_irr": b_bond["irr"],
                          "invest_months": r["invest_months"], "buys": r["buys"], "sells": r["sells"]}
        print(f"  {lab:<16} {len(sub):>4} {v2.fmt(r['irr']):>9} {v2.fmt(r['twr']):>9} {v2.fmt(r['mdd'],1):>8} "
              f"{v2.fmt(b_hold['irr']):>11} {v2.fmt(b_bond['irr']):>9} {(r['irr']-b_bond['irr'])*100:>+9.2f}pp")

    print("\n" + "=" * 100)
    print("四、滚动 3 年窗口：检验「是否至少不会负收益」（净化宇宙，口径A）")
    print("=" * 100)
    roll_clean = rolling_3y(clean, cs_clean, cl_clean, grid, bm, "净化")
    print("\n  —— 对照：原始宇宙（含污染）——")
    roll_raw = rolling_3y(raw_uni, cs_raw, cl_raw, grid, bm, "原始")

    # ---- 断言裁定 ----
    neg_clean = [r for r in roll_clean if r["strategy_irr"] is not None and r["strategy_irr"] <= 0]
    neg_raw = [r for r in roll_raw if r["strategy_irr"] is not None and r["strategy_irr"] <= 0]
    print("\n" + "=" * 100)
    print("五、用户两条断言的裁定")
    print("=" * 100)
    print(f"  断言①「至少不会负收益」：净化宇宙滚动 3 年窗口负收益个数 {len(neg_clean)}/{len(roll_clean)}"
          f"（原始宇宙 {len(neg_raw)}/{len(roll_raw)}）")
    if neg_clean:
        for r in neg_clean:
            print(f"      ✗ {r['start_year']}→{r['start_year']+3} 策略IRR {v2.fmt(r['strategy_irr'])}"
                  f"（同额中债 {v2.fmt(r['bond_irr'])}）→ 断言①不成立")
    else:
        print("      ✓ 全部窗口为正 → 断言①在本样本成立")
    print(f"  断言②「年化不会低于债券」：见上表「策略−中债」列；")
    for lab, v in clean_out.items():
        print(f"      {lab}: 策略IRR {v2.fmt(v['r']['irr'])} vs 同额中债 {v2.fmt(v['bond']['irr'])} "
              f"→ {(v['r']['irr']-v['bond']['irr'])*100:+.2f}pp")

    out = {
        "run_date": "2026-12-24",
        "universe_raw": len(raw_uni), "universe_clean": len(clean),
        "excluded_n": len(excluded), "excluded": excluded,
        "audit_clean": audit,
        "grid_weeks": len(grid), "start": str(grid[0].date()), "end": str(grid[-1].date()),
        "bond_cagr_in_window": tot_bond,
        "clean_variants": {k: {"r": v["r"], "bond": v["bond"], "hold": v["hold"]}
                           for k, v in clean_out.items()},
        "raw_variants": {k: {"r": v["r"], "bond": v["bond"], "hold": v["hold"]}
                         for k, v in raw_out.items()},
        "breakdown_clean": breakdown,
        "rolling_3y_clean": roll_clean, "rolling_3y_raw": roll_raw,
    }
    p = ROOT / "docs" / "industry_valuation_dca_v3_result.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\n[写出] {p.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
