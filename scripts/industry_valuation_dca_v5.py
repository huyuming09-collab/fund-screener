#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""低估定投高估定卖 —— v5：负窗口的真正成因，与用项目自身指标做的总仓位闸门（2026-12-24）

v4 消融实验的结论（先看这个）
============================
  ✗ H1「越跌越买放大亏损」——**证伪**。V1 把倍数固定为 1（完全关掉放大）后 IRR 反而略升
    （5.63% vs 5.54%），2021→2024 由 −6.65% 变 −6.55%，几乎没动。
    **原因**：口径A 的月预算固定为 M_BASE，「分位倍数」只是**分配权重**
    （amt = added × mult / Σmult），**不改变总投入**。V2「倍数减半」与 V0 逐位相同即为铁证。
    所以「越跌越买」在口径A 里从来不是「越跌投越多钱」，只是「把固定月预算多分给更便宜的标的」。
  ✗ H2「卖出侧不对称」——趋势止损（V4）确实能让 7 个窗口全部转正，但代价是**97.4% 时间空仓**，
    IRR 掉到 3.75%（**低于债券 3.83%**），7/7 窗口跑输债。这不是修复，是「不投资」。
  ✗ H3「10 年滚动分位在长熊市持续给便宜信号」——部分成立，但根子不在这里。

真正的成因（v4 归因快照直接给出）
==================================
  2021-01 ~ 2024-01 逐季快照显示：组合**几乎满仓**（现金仅 1~6%），且持仓集中在
  上证红利 / 中证红利 / 红利低波100 / 800地产 / 中证银行 / 中证一带一路 —— 全是「按 PE/PB 算便宜」的深度价值板块。
  **2022-09 全宇宙估值分位中位数跌到 9%** —— 整个市场都便宜，策略因此持续满仓、持续买入。
  结果是典型的**价值陷阱**：低分位 ≠ 会涨。2021-2024 行业指数普跌 30~50%，满仓吃满。

  结构性根因：**策略没有「总仓位」概念**。100 只标的里几乎总有分位 ≤30% 的，
  所以它几乎永远满仓股票（全样本平均现金 33%，但 2021-2024 只有 4~6%）。
  唯一的防守是「没有任何标的便宜时留现金」——在 100 只标的上这件事几乎不发生。

v5 做什么
==========
用**项目自己的指标**补上「总仓位」这一层，检验能否在不牺牲收益的前提下消掉负窗口：
  · 全市场估值分位（中证全指 000985 PE 的滚动 10 年分位）—— 项目 ERP 模块同源
  · 股债性价比 ERP = 1/PE(000985) − 10Y 国债收益率 —— 项目市场情绪模块第一权重指标
  · 10Y 国债收益率（data/cache/bond10_yield.pkl，2015-01-04 起）
闸门规则（每次定投前判定，只用截至当期的历史，无前视）：
  G1 全市场PE分位 >80% → 本月不买（资金留现金计息）
  G2 全市场PE分位 >60% → 本月预算减半
  G3 ERP 分位 <20%（股票相对债券极不划算）→ 本月不买
  G4 硬性股仓上限：股票市值/总资产 ≤ cap（0.6 / 0.8）
  G5 G1+G3 组合（两个都触发才停，或任一触发就停——两种都测）

运行：.venv/Scripts/python.exe scripts/industry_valuation_dca_v5.py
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
import industry_valuation_backtest as ivb              # noqa: E402
import industry_valuation_dca_v2 as v2                 # noqa: E402
import industry_valuation_dca_v3 as v3                 # noqa: E402
import industry_valuation_dca_v4 as v4                 # noqa: E402

FEE = v2.FEE_ANNUAL


# ------------------------------------------------------- 项目自身的总仓位指标
def load_market_series():
    """全指 000985 的 PE 与收盘价（项目 eqcs 缓存）+ 10Y 国债收益率。"""
    d = pickle.load(open(ROOT / "data" / "cache" / "eqcs_v2_000985.pkl", "rb"))
    pe_rows = d.get("pe") or []
    pr_rows = d.get("close") or []
    pe = pd.Series({pd.Timestamp(a): float(b) for a, b in pe_rows if b not in (None, "")}).sort_index()
    cl = pd.Series({pd.Timestamp(a): float(b) for a, b in pr_rows if b not in (None, "")}).sort_index()
    pe = pe[~pe.index.duplicated(keep="last")]
    cl = cl[~cl.index.duplicated(keep="last")]
    y10 = pickle.load(open(ROOT / "data" / "cache" / "bond10_yield.pkl", "rb"))
    if isinstance(y10, pd.DataFrame):
        y10 = y10.iloc[:, 0]
    y10 = y10.dropna().sort_index()
    y10 = y10 / 100.0 if y10.median() > 1 else y10      # 统一成小数
    return pe, cl, y10


def market_signals(grid):
    """截至每个决策周的：全指PE滚动10年分位、ERP及其滚动10年分位。"""
    pe, cl, y10 = load_market_series()
    pe_c, y_c = pe.asof(grid), y10.asof(grid)
    erp = (1.0 / pe_c) - y_c                     # 股债性价比：盈利收益率 − 10Y
    # 滚动 10 年分位（只用截至 T 的历史）
    pe_pct = pd.Series(index=grid, dtype=float)
    erp_pct = pd.Series(index=grid, dtype=float)
    for i, T in enumerate(grid):
        lo = T - pd.DateOffset(years=10)
        w_pe = pe[(pe.index >= lo) & (pe.index <= T)].dropna()
        w_pe = w_pe[w_pe > 0]
        if len(w_pe) >= 100:
            cur = pe_c.iloc[i]
            if not np.isnan(cur):
                pe_pct.iloc[i] = float((w_pe <= cur).mean() * 100)
        e = erp.iloc[:i + 1].dropna()
        if len(e) >= 100:
            cur = erp.iloc[i]
            if not np.isnan(cur):
                erp_pct.iloc[i] = float((e <= cur).mean() * 100)
    return pe_pct, erp_pct, pe_c, y_c


# ------------------------------------------------------------------ 带闸门的定投
def run_dca_gated(uni, comp_pct_s, close_at, grid, *, cash_yield,
                  pe_pct, erp_pct, gate=None, equity_cap=None, cash_accrues=True):
    """gate: None | 'pe80' | 'pe60half' | 'erp20' | 'either' | 'both'
       equity_cap: None 或 0.6 / 0.8（股票市值/总资产上限）
    """
    shares = {code: 0.0 for code, *_ in uni}
    cash = 0.0
    flows, flow_in_series, values, cash_hist, eq_hist = [], [], [], [], []
    dca_idx = set(v2.monthly_grid(grid))
    total_invested = 0.0
    n_buys = n_sells = invest_months = 0
    n_gated_months = n_capped_months = 0

    for idx, T in enumerate(grid):
        added = 0.0
        if cash_accrues and idx > 0 and cash > 0:
            y = cash_yield.get(pd.Period(T, "M"), np.nan)
            if not np.isnan(y):
                cash *= (1.0 + y) ** (1 / 4.33)
            cash *= (1.0 - v2.CASH_FEE_ANNUAL / 52)

        for code, *_ in uni:
            if shares[code] <= 0:
                continue
            cl = close_at[code].iloc[idx]
            if np.isnan(cl) or cl <= 0:
                continue
            p = comp_pct_s[code].iloc[idx]
            if np.isnan(p):
                continue
            if p >= v2.SELL_ALL:
                cash += shares[code] * cl * (1 - v2.COST_SELL); shares[code] = 0.0; n_sells += 1
            elif p >= v2.SELL_HALF:
                cash += shares[code] * 0.5 * cl * (1 - v2.COST_SELL); shares[code] *= 0.5; n_sells += 1

        if idx in dca_idx:
            invest_months += 1
            budget = v2.M_BASE
            pp, ep = pe_pct.iloc[idx], erp_pct.iloc[idx]
            buy_allowed = True
            if gate == "pe80" and not np.isnan(pp) and pp > 80:
                buy_allowed = False
            elif gate == "pe60half" and not np.isnan(pp) and pp > 60:
                budget = v2.M_BASE * 0.5
            elif gate == "erp20" and not np.isnan(ep) and ep < 20:
                buy_allowed = False
            elif gate == "either":
                if (not np.isnan(pp) and pp > 80) or (not np.isnan(ep) and ep < 20):
                    buy_allowed = False
            elif gate == "both":
                if (not np.isnan(pp) and pp > 80) and (not np.isnan(ep) and ep < 20):
                    buy_allowed = False

            added = budget
            cash += added
            if not buy_allowed:
                n_gated_months += 1
            else:
                # 股仓上限：先算当前股票市值
                eq_val = sum(shares[c] * close_at[c].iloc[idx] for c, *_ in uni
                             if shares[c] > 0 and not np.isnan(close_at[c].iloc[idx]))
                tot = eq_val + cash
                room = added
                if equity_cap is not None and tot > 0:
                    max_eq = equity_cap * (tot + added)
                    if eq_val >= max_eq:
                        room = 0.0
                        n_capped_months += 1
                    else:
                        room = min(added, max_eq - eq_val)
                if room > 0:
                    cands = [(code, float(p), float(ivb.tier_mult(p))) for code, *_ in uni
                             for p in [comp_pct_s[code].iloc[idx]] if not np.isnan(p) and ivb.tier_mult(p) > 0]
                    if cands:
                        tw = sum(m for _, _, m in cands)
                        for code, p, m in cands:
                            amt = min(room * m / tw, cash)
                            cl = close_at[code].iloc[idx]
                            if np.isnan(cl) or cl <= 0 or amt <= 0:
                                continue
                            shares[code] += (amt * (1 - v2.COST_BUY)) / cl
                            cash -= amt
                            n_buys += 1
            if added > 0:
                flows.append((T, -added)); total_invested += added

        total = cash
        eq_val = 0.0
        for code, *_ in uni:
            if shares[code] > 0:
                cl = close_at[code].iloc[idx]
                if not np.isnan(cl):
                    total += shares[code] * cl
                    eq_val += shares[code] * cl
        total *= (1 - FEE / 52)
        values.append(total); flow_in_series.append(added); cash_hist.append(cash)
        eq_hist.append(eq_val / total if total > 0 else np.nan)

    end_val = float(values[-1])
    flows.append((grid[-1], end_val))
    return {"values": values, "flows": flows, "irr": v2.irr(flows),
            "twr": v2.twr(values, flow_in_series), "mdd": v2.mdd(values),
            "total_invested": total_invested, "end_value": end_val,
            "invest_months": invest_months, "buys": n_buys, "sells": n_sells,
            "gated_months": n_gated_months, "capped_months": n_capped_months,
            "cash_share_avg": float(np.mean([c / v if v > 0 else 0 for c, v in zip(cash_hist, values)])),
            "equity_share_avg": float(np.nanmean(eq_hist)),
            "equity_share_21_24": float(np.nanmean([e for e, T in zip(eq_hist, grid)
                                                   if pd.Timestamp("2021-01-01") <= T < pd.Timestamp("2024-01-01")]))}


def main():
    indices = ivb.load_web_indices()
    grid = pd.date_range(v2.START, v2.END, freq="W-FRI")
    bm = v2.bond_monthly_return()
    clean, audit, excluded = v3.build_clean_universe(indices, verbose=False)
    comp_pct_s, close_at = v3.prep(clean, grid)
    pe_pct, erp_pct, pe_c, y_c = market_signals(grid)

    print(f"[宇宙] 净化后 {len(clean)} 只｜[网格] {len(grid)} 周")
    print(f"[全指PE] {pe_c.dropna().index[0].date()} 起｜PE分位有效周 {pe_pct.notna().sum()}/{len(grid)}")
    print(f"[ERP] 10Y 国债 {y_c.dropna().index[0].date()} 起，末值 {y_c.dropna().iloc[-1]*100:.2f}%｜ERP分位有效周 {erp_pct.notna().sum()}/{len(grid)}")

    variants = [
        ("V0 基线（无总仓位闸门）", dict()),
        ("G1 全指PE分位>80% 本月不买", dict(gate="pe80")),
        ("G2 全指PE分位>60% 月预算减半", dict(gate="pe60half")),
        ("G3 ERP分位<20% 本月不买", dict(gate="erp20")),
        ("G4 任一触发即停（PE>80 或 ERP<20）", dict(gate="either")),
        ("G5 两个都触发才停", dict(gate="both")),
        ("G6 硬性股仓上限 80%", dict(equity_cap=0.8)),
        ("G7 硬性股仓上限 60%", dict(equity_cap=0.6)),
        ("G8 股仓上限80% + PE>80不买", dict(equity_cap=0.8, gate="pe80")),
        ("G9 股仓上限80% + ERP<20不买", dict(equity_cap=0.8, gate="erp20")),
    ]
    print("\n" + "=" * 132)
    print("一、总仓位闸门消融（净化宇宙 100 只，口径A，2018-01-05 → 2026-11-27）")
    print("=" * 132)
    print(f"  {'变体':<34} {'IRR':>8} {'TWR':>8} {'回撤':>8} {'同额中债':>9} {'策略−中债':>10} {'股票占比':>9} {'21-24占比':>10} {'停买月':>7} {'封顶月':>7}")
    res = {}
    for label, kw in variants:
        r = run_dca_gated(clean, comp_pct_s, close_at, grid, cash_yield=bm,
                          pe_pct=pe_pct, erp_pct=erp_pct, **kw)
        bb = v2.bench_same_flows_bond(r["flows"], bm, grid)
        bh = v2.bench_same_flows_hold(clean, close_at, r["flows"], grid)
        res[label] = {"r": {k: v for k, v in r.items() if k not in ("values", "flows")},
                      "bond": bb, "hold": bh}
        print(f"  {label:<34} {v2.fmt(r['irr']):>8} {v2.fmt(r['twr']):>8} {v2.fmt(r['mdd'],1):>8} "
              f"{v2.fmt(bb['irr']):>9} {(r['irr']-bb['irr'])*100:>+9.2f}pp {r['equity_share_avg']*100:>8.1f}% "
              f"{r['equity_share_21_24']*100:>9.1f}% {r['gated_months']:>7} {r['capped_months']:>7}")

    print("\n" + "=" * 132)
    print("二、滚动 3 年窗口（策略IRR / 同额中债IRR）")
    print("=" * 132)
    print("  " + f"{'变体':<34}" + "".join(f"{y}→{y+3}".rjust(13) for y in range(2018, 2025)))
    roll_all = {}
    for label, kw in variants:
        cells, rolls = [], []
        for yr in range(2018, 2025):
            s0, s1 = pd.Timestamp(f"{yr}-01-01"), pd.Timestamp(f"{yr+3}-01-01")
            g2 = grid[(grid >= s0) & (grid < s1)]
            if len(g2) < 100:
                cells.append("—".rjust(13)); continue
            cs2 = {k: v.loc[g2] for k, v in comp_pct_s.items()}
            cl2 = {k: v.loc[g2] for k, v in close_at.items()}
            pp2, ep2 = pe_pct.loc[g2], erp_pct.loc[g2]
            r = run_dca_gated(clean, cs2, cl2, g2, cash_yield=bm, pe_pct=pp2, erp_pct=ep2, **kw)
            bb = v2.bench_same_flows_bond(r["flows"], bm, g2)
            cells.append(f"{v2.fmt(r['irr'])}/{v2.fmt(bb['irr'])}".rjust(13))
            rolls.append({"start_year": yr, "strategy_irr": r["irr"], "bond_irr": bb["irr"]})
        roll_all[label] = rolls
        n_neg = sum(1 for x in rolls if x["strategy_irr"] is not None and x["strategy_irr"] <= 0)
        n_below = sum(1 for x in rolls if x["strategy_irr"] is not None and x["bond_irr"] is not None
                      and x["strategy_irr"] < x["bond_irr"])
        print("  " + f"{label:<34}" + "".join(cells) + f"   负{n_neg} 低于债{n_below}")

    out = {"run_date": "2026-12-24", "universe_clean_n": len(clean),
           "pe_pct_valid_weeks": int(pe_pct.notna().sum()),
           "erp_pct_valid_weeks": int(erp_pct.notna().sum()),
           "ablation": res, "rolling_3y": roll_all}
    p = ROOT / "docs" / "industry_valuation_dca_v5_gate.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\n[写出] {p.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
