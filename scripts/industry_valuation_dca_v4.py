#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""低估定投高估定卖 —— v4：为什么 2021→2024 是负的？能不能用简单规则修好？（2026-12-24）

背景
====
v3（scripts/industry_valuation_dca_v3.py）把宇宙净化到 100 只后，滚动 3 年窗口 7 个里有 1 个为负：
  2021→2024 策略IRR −6.65%，同期同额买中债 +4.06%。
用户断言「至少不会负收益，年化也不会低于债券」，本脚本回答：这个负窗口的成因是什么，能不能修。

先排除的解释（v3 已证伪）
==========================
  ✗ 「数据污染/回溯指数导致虚增或虚减」——净化前后几乎无差别（口径A：原始 5.51% vs 净化 5.54%）。
    污染确实存在（41 只回溯编制 + 91 只伪造 2005-01-01 起点），但它不是负窗口的原因。

待检验的三个成因假设
====================
  H1「越跌越买」放大了熊市亏损：ivb.tier_mult 在分位<1% 时给 5 倍、<10% 给 3 倍。
     2021-2024 行业指数持续下跌 → 分位长期低位 → 持续 3~5 倍买入 → 不断接飞刀。
  H2「卖出侧只在分位≥70/80 触发」在熊市永不触发：没有任何获利了结/止损机制，
     所以 2021 年攒下的仓位只能一路扛到 2024 年低点。
  H3「10 年滚动分位窗口」在长熊市中会持续给出「便宜」信号：跌得越久分位越低，买得越凶。

检验方式：在**净化宇宙**上逐项开关，做消融实验（ablation），只改一个变量。
所有变体的成本口径与 v3 完全一致（买/卖各 0.30%、管理费 0.50%/年、现金按中债计息）。

运行：.venv/Scripts/python.exe scripts/industry_valuation_dca_v4.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import industry_valuation_backtest as ivb              # noqa: E402
import industry_valuation_dca_v2 as v2                 # noqa: E402
import industry_valuation_dca_v3 as v3                 # noqa: E402

FEE = v2.FEE_ANNUAL


def run_dca_variant(uni, comp_pct_s, close_at, grid, *, cash_yield,
                    mult_scale=1.0, fixed_mult=None,
                    trend_filter_buy=False, trend_exit=False, ma_weeks=40,
                    cash_accrues=True, mode="A"):
    """run_dca 的消融版。

    mult_scale:      倍数整体缩放（0 = 关掉「越跌越买」的放大，即任何分位都按 1 倍买）
    fixed_mult:      若非 None，所有档位统一用这个倍数（完全抹平分位强度）
    trend_filter_buy: 只在 close > 长期均线时才允许买入
    trend_exit:      跌破长期均线且持有 → 全部卖出（趋势止损/离场）
    ma_weeks:        均线周数（40 周 ≈ 200 日均线）
    """
    shares = {code: 0.0 for code, *_ in uni}
    cash = 0.0
    flows: list[tuple[pd.Timestamp, float]] = []
    flow_in_series, values, cash_hist = [], [], []
    dca_idx = set(v2.monthly_grid(grid))
    total_invested = 0.0
    n_buys = n_sells = invest_months = 0
    n_trend_skips = n_trend_exits = 0
    n = len(uni)

    # 预计算长期均线（用截至该周的历史 close，无前视）
    ma = {}
    for code, name, typ, vstyle, pe, pb, close in uni:
        s = close.dropna().sort_index()
        ma[code] = s.rolling(ma_weeks, min_periods=max(10, ma_weeks // 2)).mean().asof(grid)

    for idx, T in enumerate(grid):
        added = 0.0
        if cash_accrues and idx > 0 and cash > 0:
            y = cash_yield.get(pd.Period(T, "M"), np.nan)
            if not np.isnan(y):
                cash *= (1.0 + y) ** (1 / 4.33)
            cash *= (1.0 - v2.CASH_FEE_ANNUAL / 52)

        # --- 卖出：高估止盈 + 可选趋势止损 ---
        for code, *_ in uni:
            if shares[code] <= 0:
                continue
            cl = close_at[code].iloc[idx]
            if np.isnan(cl) or cl <= 0:
                continue
            p = comp_pct_s[code].iloc[idx]
            exited = False
            if trend_exit:
                m = ma[code].iloc[idx]
                if not np.isnan(m) and cl < m:
                    cash += shares[code] * cl * (1 - v2.COST_SELL)
                    shares[code] = 0.0
                    n_sells += 1
                    n_trend_exits += 1
                    exited = True
            if exited or np.isnan(p):
                continue
            if p >= v2.SELL_ALL:
                cash += shares[code] * cl * (1 - v2.COST_SELL)
                shares[code] = 0.0
                n_sells += 1
            elif p >= v2.SELL_HALF:
                cash += shares[code] * 0.5 * cl * (1 - v2.COST_SELL)
                shares[code] *= 0.5
                n_sells += 1

        # --- 定投 ---
        if idx in dca_idx:
            invest_months += 1
            cands = []
            for code, *_ in uni:
                p = comp_pct_s[code].iloc[idx]
                if np.isnan(p):
                    continue
                m = ivb.tier_mult(p)
                if m <= 0:
                    continue
                if trend_filter_buy:
                    cl = close_at[code].iloc[idx]
                    mv = ma[code].iloc[idx]
                    if np.isnan(cl) or np.isnan(mv) or cl <= mv:
                        n_trend_skips += 1
                        continue
                if fixed_mult is not None:
                    m = fixed_mult
                else:
                    m = m * mult_scale
                if m > 0:
                    cands.append((code, float(p), float(m)))
            if mode == "A":
                added = v2.M_BASE
                cash += added
                if cands:
                    total_w = sum(m for _, _, m in cands)
                    for code, p, mult in cands:
                        amt = added * mult / total_w
                        amt = min(amt, cash)
                        cl = close_at[code].iloc[idx]
                        if np.isnan(cl) or cl <= 0 or amt <= 0:
                            continue
                        shares[code] += (amt * (1 - v2.COST_BUY)) / cl
                        cash -= amt
                        n_buys += 1
            if added > 0:
                flows.append((T, -added))
                total_invested += added

        total = cash
        for code, *_ in uni:
            if shares[code] > 0:
                cl = close_at[code].iloc[idx]
                if not np.isnan(cl):
                    total += shares[code] * cl
        total *= (1 - FEE / 52)
        values.append(total)
        flow_in_series.append(added)
        cash_hist.append(cash)

    end_val = float(values[-1])
    flows.append((grid[-1], end_val))
    return {
        "values": values, "flows": flows, "irr": v2.irr(flows),
        "twr": v2.twr(values, flow_in_series), "mdd": v2.mdd(values),
        "total_invested": total_invested, "end_value": end_val,
        "invest_months": invest_months, "buys": n_buys, "sells": n_sells,
        "trend_skips": n_trend_skips, "trend_exits": n_trend_exits,
        "cash_share_avg": float(np.mean([c / v if v > 0 else 0 for c, v in zip(cash_hist, values)])),
    }


def main():
    indices = ivb.load_web_indices()
    grid = pd.date_range(v2.START, v2.END, freq="W-FRI")
    bm = v2.bond_monthly_return()
    clean, audit, excluded = v3.build_clean_universe(indices, verbose=False)
    comp_pct_s, close_at = v3.prep(clean, grid)
    print(f"[宇宙] 净化后 {len(clean)} 只；[网格] {len(grid)} 周 {grid[0].date()} → {grid[-1].date()}")

    # 消融实验
    variants = [
        ("V0 基线（分位定倍数 1~5 倍，无趋势规则）", dict()),
        ("V1 关掉「越跌越买」放大（所有分位固定 1 倍）", dict(fixed_mult=1.0)),
        ("V2 倍数减半（0.5 倍缩放）", dict(mult_scale=0.5)),
        ("V3 买入趋势过滤（仅 close>40周均线才买）", dict(trend_filter_buy=True)),
        ("V4 趋势止损（跌破40周均线全部卖出）", dict(trend_exit=True)),
        ("V5 V3+V4（趋势过滤买入 + 趋势止损）", dict(trend_filter_buy=True, trend_exit=True)),
        ("V6 固定1倍 + 趋势过滤买入 + 趋势止损", dict(fixed_mult=1.0, trend_filter_buy=True, trend_exit=True)),
        ("V7 V5 且现金不计息", dict(trend_filter_buy=True, trend_exit=True, cash_accrues=False)),
    ]
    print("\n" + "=" * 118)
    print("一、消融实验（净化宇宙 100 只，口径A，2018-01-05 → 2026-11-27）")
    print("=" * 118)
    print(f"  {'变体':<38} {'IRR':>8} {'TWR':>8} {'回撤':>8} {'同额中债':>9} {'同额等权持有':>12} {'策略−中债':>10} {'买/卖':>11} {'现金%':>7}")
    res = {}
    for label, kw in variants:
        cash_accrues = kw.pop("cash_accrues", True)
        r = run_dca_variant(clean, comp_pct_s, close_at, grid, cash_yield=bm,
                            cash_accrues=cash_accrues, **kw)
        b_bond = v2.bench_same_flows_bond(r["flows"], bm, grid)
        b_hold = v2.bench_same_flows_hold(clean, close_at, r["flows"], grid)
        res[label] = {"r": {k: v for k, v in r.items() if k not in ("values", "flows")},
                      "bond": b_bond, "hold": b_hold}
        print(f"  {label:<38} {v2.fmt(r['irr']):>8} {v2.fmt(r['twr']):>8} {v2.fmt(r['mdd'],1):>8} "
              f"{v2.fmt(b_bond['irr']):>9} {v2.fmt(b_hold['irr']):>12} "
              f"{(r['irr']-b_bond['irr'])*100:>+9.2f}pp {r['buys']:>5}/{r['sells']:<5} {r['cash_share_avg']*100:>6.1f}%")

    # 滚动 3 年：每个变体
    print("\n" + "=" * 118)
    print("二、滚动 3 年窗口（策略IRR / 同额中债IRR），看负窗口是否消失")
    print("=" * 118)
    hdr = "  " + f"{'变体':<38}" + "".join(f"{y}→{y+3}".rjust(13) for y in range(2018, 2025))
    print(hdr)
    roll_all = {}
    for label, kw in variants:
        cash_accrues = kw.get("cash_accrues", True)
        kw2 = {k: v for k, v in kw.items() if k != "cash_accrues"}
        cells, rolls = [], []
        for yr in range(2018, 2025):
            s0, s1 = pd.Timestamp(f"{yr}-01-01"), pd.Timestamp(f"{yr+3}-01-01")
            g2 = grid[(grid >= s0) & (grid < s1)]
            if len(g2) < 100:
                cells.append("—".rjust(13)); continue
            cs2 = {k: v.loc[g2] for k, v in comp_pct_s.items()}
            cl2 = {k: v.loc[g2] for k, v in close_at.items()}
            r = run_dca_variant(clean, cs2, cl2, g2, cash_yield=bm, cash_accrues=cash_accrues, **kw2)
            bb = v2.bench_same_flows_bond(r["flows"], bm, g2)
            cells.append(f"{v2.fmt(r['irr'])}/{v2.fmt(bb['irr'])}".rjust(13))
            rolls.append({"start_year": yr, "strategy_irr": r["irr"], "bond_irr": bb["irr"]})
        roll_all[label] = rolls
        n_neg = sum(1 for x in rolls if x["strategy_irr"] is not None and x["strategy_irr"] <= 0)
        n_below = sum(1 for x in rolls if x["strategy_irr"] is not None and x["bond_irr"] is not None
                      and x["strategy_irr"] < x["bond_irr"])
        print("  " + f"{label:<38}" + "".join(cells) + f"   负{n_neg} 低于债{n_below}")

    # 归因：2021→2024 逐月看基线组合里发生了什么
    print("\n" + "=" * 118)
    print("三、归因：2021→2024 基线组合发生了什么（逐季，前 8 大持仓）")
    print("=" * 118)
    s0, s1 = pd.Timestamp("2021-01-01"), pd.Timestamp("2024-01-01")
    g2 = grid[(grid >= s0) & (grid < s1)]
    cs2 = {k: v.loc[g2] for k, v in comp_pct_s.items()}
    cl2 = {k: v.loc[g2] for k, v in close_at.items()}
    r0 = run_dca_variant(clean, cs2, cl2, g2, cash_yield=bm)
    name_of = {c: n for c, n, *_ in clean}
    for i in range(0, len(g2), 13):
        T = g2[i]
        pos = []
        for code, *_ in clean:
            sh = r0["values"]  # placeholder
        # 重新跑一次并记录持仓快照（简化：用固定网格重算）
    print("  （见下方逐季快照）")
    snap = snapshot_holdings(clean, cs2, cl2, g2, bm)
    for T, info in snap:
        top = "、".join(f"{name_of[c]}({w*100:.0f}%)" for c, w in info["top"])
        print(f"  {T.date()} 组合 {info['value']:.3f}｜现金 {info['cash_share']*100:.0f}%｜分位中位 {info['pct_median']:.0f}%｜前几大：{top}")

    out = {"run_date": "2026-12-24", "universe_clean_n": len(clean),
           "ablation": res, "rolling_3y": roll_all,
           "snapshot_2021_2024": [{"date": str(T.date()), **info} for T, info in snap]}
    p = ROOT / "docs" / "industry_valuation_dca_v4_ablation.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\n[写出] {p.relative_to(ROOT)}")


def snapshot_holdings(uni, comp_pct_s, close_at, grid, bm):
    """跑基线并记录每季持仓快照。"""
    shares = {code: 0.0 for code, *_ in uni}
    cash = 0.0
    dca_idx = set(v2.monthly_grid(grid))
    out = []
    for idx, T in enumerate(grid):
        if idx > 0 and cash > 0:
            y = bm.get(pd.Period(T, "M"), np.nan)
            if not np.isnan(y):
                cash *= (1.0 + y) ** (1 / 4.33)
        for code, *_ in uni:
            if shares[code] <= 0:
                continue
            p = comp_pct_s[code].iloc[idx]
            cl = close_at[code].iloc[idx]
            if np.isnan(cl) or cl <= 0 or np.isnan(p):
                continue
            if p >= v2.SELL_ALL:
                cash += shares[code] * cl * (1 - v2.COST_SELL); shares[code] = 0.0
            elif p >= v2.SELL_HALF:
                cash += shares[code] * 0.5 * cl * (1 - v2.COST_SELL); shares[code] *= 0.5
        if idx in dca_idx:
            cands = [(code, float(p), float(ivb.tier_mult(p))) for code, *_ in uni
                     for p in [comp_pct_s[code].iloc[idx]] if not np.isnan(p) and ivb.tier_mult(p) > 0]
            cash += v2.M_BASE
            if cands:
                tw = sum(m for _, _, m in cands)
                for code, p, m in cands:
                    amt = min(v2.M_BASE * m / tw, cash)
                    cl = close_at[code].iloc[idx]
                    if np.isnan(cl) or cl <= 0 or amt <= 0:
                        continue
                    shares[code] += (amt * (1 - v2.COST_BUY)) / cl
                    cash -= amt
        if idx % 13 == 0:
            pos = {code: shares[code] * close_at[code].iloc[idx]
                   for code, *_ in uni
                   if shares[code] > 0 and not np.isnan(close_at[code].iloc[idx])}
            total = sum(pos.values()) + cash
            if total <= 0:
                continue
            tops = sorted(((c, v / total) for c, v in pos.items() if v > 0), key=lambda x: -x[1])[:5]
            pcts = [comp_pct_s[c].iloc[idx] for c, *_ in uni if not np.isnan(comp_pct_s[c].iloc[idx])]
            out.append((T, {"value": float(total), "cash_share": float(cash / total),
                            "pct_median": float(np.median(pcts)) if pcts else float("nan"),
                            "top": tops}))
    return out


if __name__ == "__main__":
    main()
