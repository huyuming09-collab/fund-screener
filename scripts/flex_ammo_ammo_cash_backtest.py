#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""弹药库（ammo_cash = 弹药·债券基金）口径下的多指数定投预算规则回测（研究稿，不接生产）。

用户 2026-12-28 拍板口径：
- 弹药库 = 1a「弹药·债券基金」——即回测里 vB 超过 floor×总值 的部分（回测框架同 docs/46）。
- 回测 2：每只各 0.5%/月（A） vs 总基准 0.5%/月 N 只平分（B）。
- 回测 3：方案一「共享月度总预算 B + 低分位优先」（S_shared_*）；以及配套补弹（每月 0.3% 新钱进弹药）。
- 评价目标：尽量不要还没跌到底就把子弹买光，也别到底了还剩一大半没打出去。

底 = 沪深300全收益（SH000300）从运行高点回撤 ≥20% 的 zigzag 阶段低点（随后反弹 ≥10%）。
复用了 docs/46 的 run_flex_monthly 交易骨架（周频买/卖、20% 红利低波、10% 债仓地板、
股票 70% 硬上限、季末 D 再平衡、买/卖成本 0.3%、股票年费 0.5%），额外加了：
- 月度总预算上限（当月额度用完即停，跨周不重置、跨月不结转）；
- 「每月最多花剩余弹药的 1/N」自适应预算（F_ammo_*）；
- 记录每周弹药占比 ammo/total，用于底部指标。

用法：.venv\\Scripts\\python.exe scripts\\flex_ammo_ammo_cash_backtest.py [--pools 100] [--ns 4,6,9]
输出：docs/flex_ammo_ammo_cash_result.json
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import flex_ammo_dca_backtest as fx            # noqa: E402
import flex_ammo_multi_index as mi             # noqa: E402
import industry_valuation_dca_v7 as v7         # noqa: E402
import portfolio_ratio_optimizer as pro        # noqa: E402

BUY = [(5, 5), (10, 3), (15, 2), (20, 1)]
SELL = [(80, 0.0)]
N_SELL = 6
BASE_UNIT = 0.005 * 12.0 / 52.0   # 每只指数每周一份 = 每只每月 0.5%×初始总资金
MONTHLY_ADD = 0.003               # 每月新钱 0.3%×初始总资金进弹药（docs/46 口径）


# ---------------------------------------------------------------- 回测内核
def wallet_band(p):
    """p 所在深度档（越低越深）：0=[15,20), 1=[10,15), 2=[5,10), 3=<5；p≥20 返回 -1。"""
    for k in (3, 2, 1, 0):
        if p < 20.0 - 5.0 * k:
            return k
    return -1


def run_ammo_cash(cs, cl, grid, d_ret, bond_ret, *, wD=0.20, floor=0.10,
                  d_weights=None,
                  buy_tiers=BUY, sell_tiers=SELL, N=6, unit=BASE_UNIT,
                  monthly_add=0.0, monthly_budget=None, ammo_fraction=None,
                  depth_wallets=None, wallet_borrow=False, ladder=None,
                  depth_budget=None, depth_power=1.0, depth_budget_offset=0.0,
                  ammo_rate_power=None, target_eq=None, target_close_months=6.0,
                  target_ammo=None, target_ammo_close_months=6.0,
                  monthly_budget_cap=None,
                  cost_buy=0.003, cost_sell=0.003, fee_annual=0.005,
                  cadence="W", rebal_d=True):
    """在 docs/46 的 run_flex_monthly 骨架上，增加月度总预算与弹药占比记录。

    unit: 每周每份 = unit×total0。
    monthly_budget: 固定月度总预算（占 total0 的比例，如 0.02）；None = 不设固定上限。
    ammo_fraction: 自适应预算——每月第一周把当月预算设为 该比例×当时可用弹药；
                   当月花完即停，剩余额度跨周保留、跨月重置。
    depth_wallets: 深度分档钱包，4 个比例（占初始可用弹药 A0），按各指数自己的 p 档
                   [15,20) / [10,15) / [5,10) / <5 分账；每只只从自己所在档的钱包扣，
                   p≥20 不允许买。钱包越大=该档可投入越多（越低越多）。
    wallet_borrow: 某档钱包用完时，是否可借用更浅档（0..k-1）的剩余。
    ladder: 每只指数自己的累计阶梯上限（4 个数，占 total0 的比例），对应该指数 p 所在
            档 [15,20) / [10,15) / [5,10) / <5；每只累计买入达到所在档上限后停手，
            越跌档位越深、上限越大。与 A 相同的到档倍数 m（1/2/3/5）决定节奏。
    depth_budget: 深度联动月预算——月初预算 = depth_budget × total0 × (Σm_i/N)^depth_power，
                  其中 m_i 是该指数当周的到档倍数（0/1/2/3/5）。越低、越多的指数到档，
                  月预算越大；不随已花掉的弹药递减（纯「越低越多」，不受余额影响）。
    ammo_rate_power: 与 ammo_fraction 配合的凸性。月初预算 = ammo_fraction × ammo ×
                  (ammo / a0_avail)^ammo_rate_power。0 = 原 F；>0 = 弹药多时花得更快、越少
                  越省（前重后轻）；<0 = 反之。
    target_eq: 目标股仓缺口法。四元组 (a, b, lo, hi)：月初目标股仓 = clip(a + b×mbar, lo, hi)
               （占总资产比例，mbar = Σm_i/N）；当月预算 = 正缺口（目标股仓市值 − 当前股仓市值）
               ÷ target_close_months。越低 → mbar 越高 → 目标越高、权益市值越低 → 缺口越大 →
               「越低越多」；不是按余额比例递减。满仓上限仍由 wD + floor 的硬约束管。
    target_close_months: 缺口分几个月补完（K），K 越小越激进。
    depth_budget_offset: depth_budget 的门槛——预算 = depth_budget × total0 ×
                  max(0, mbar − offset)^depth_power；offset > 0 表示「不够便宜就不投」。
    target_ammo: 目标弹药法（与 target_eq 对偶）。四元组 (c, d, lo, hi)：月初目标弹药占比
                  = clip(c − d×mbar, lo, hi)（弹药占比 = 可用弹药 / 总资产）；当月预算 =
                  正差额（当前可用弹药 − 目标弹药）÷ target_ammo_close_months。
                  越低 → mbar 越高 → 目标弹药越低 → 越买越多；越高 → 目标弹药高 → 少买。
                  c 取初始可用弹药占比（默认初始可用 70% 总资产）时，高位可以完全不买。
    target_ammo_close_months: 弹药差额分几个月花完（K），K 越小越激进。
    monthly_budget_cap: 任何预算规则的单月上限（占 total0 的比例）；None = 不封顶。
    d_weights: 仅当 d_ret 是 DataFrame 时生效。D 底仓拆成多只资产（如红利低波 20% +
               自由现金流 5% + 价值100 5%），按列名对齐周收益；缺列的周该资产当周收益按 0。
               权重未给则等权；每周各资产各自涨跌（权重漂移），季末先把 D 总市值调回 wD×总资产
               （与单资产口径相同，差额与 vB 往来并记换手），再在 D 内部恢复目标权重（内部换仓
               不另计成本，与单资产季末再平衡的既有假设一致）。单资产 Series 路径完全不变。
    """
    codes = list(cs)
    total0 = 100.0
    vD = total0 * wD
    vB = total0 - vD
    d_cols = None
    d_w = None
    d_vals = None
    if isinstance(d_ret, pd.DataFrame):
        d_cols = list(d_ret.columns)
        if d_weights is None:
            d_w = np.array([1.0 / len(d_cols)] * len(d_cols), dtype=float)
        else:
            d_w = np.asarray(list(d_weights), dtype=float)
        if len(d_w) != len(d_cols):
            raise ValueError("d_weights 长度必须等于 d_ret 列数")
        if not np.isfinite(d_w).all() or (d_w < 0).any() or d_w.sum() <= 0:
            raise ValueError("d_weights 必须是非负且有正的权重")
        d_w = d_w / d_w.sum()
        d_vals = {col: vD * float(w) for col, w in zip(d_cols, d_w)}
    hold = {c: 0.0 for c in codes}
    sbase = {c: None for c in codes}
    active = {c: None for c in codes}
    sched = {c: 0.0 for c in codes}
    values, flows, nav = [], [], []
    ammo_ratio, eq_ratio, spent_trace = [], [], []
    budget_trace, budget_months = [], []
    n_buy = n_sell = n_dry = 0
    n_buy_months = 0
    turned = 0.0
    spent_month = 0.0
    budget_left = None
    a0_avail = (total0 - vD) - floor * total0
    wallet_rem = [f * a0_avail for f in depth_wallets] if depth_wallets is not None else None
    spent_f = {c: 0.0 for c in codes}
    prev = total0
    navv = 1.0
    qdates = set(pd.date_range(grid[0], grid[-1], freq="QE")) if rebal_d else set()
    for i, T in enumerate(grid):
        wk = T.to_period("W")
        if d_vals is not None:
            for col in d_cols:
                if wk in d_ret.index:
                    r = d_ret.at[wk, col]
                    if np.isfinite(r):
                        d_vals[col] *= 1.0 + float(r)
            vD = float(sum(d_vals.values()))
        elif wk in d_ret.index:
            vD *= 1.0 + float(d_ret.loc[wk])
        if wk in bond_ret.index:
            vB *= 1.0 + float(bond_ret.loc[wk])
        if i > 0:
            for c in codes:
                if hold[c] > 0:
                    r = cl[c].iloc[i] / cl[c].iloc[i - 1] - 1.0
                    if np.isfinite(r):
                        hold[c] *= 1.0 + r
        sc = 1.0 - fee_annual / 52.0
        for c in codes:
            if hold[c] > 0:
                hold[c] *= sc
        is_month_first = (i == 0) or (T.month != grid[i - 1].month)
        flow = monthly_add * total0 if is_month_first else 0.0
        if flow:
            vB += flow
        if is_month_first:
            spent_month = 0.0
            budget_left = None
        # 每周硬约束（同 docs/46）
        total = vD + vB + sum(hold.values())
        eqv = sum(hold.values())
        flex = max(0.0, total - vD - total * floor)
        if eqv > flex + 1e-9 and eqv > 0:
            excess = eqv - flex
            k = 1.0 - excess / eqv
            for c in codes:
                hold[c] *= k
            vB += excess
            turned += excess
            total = vD + vB + sum(hold.values())
        if vB < total * floor - 1e-9:
            need = total * floor - vB
            eqv = sum(hold.values())
            if eqv > 0:
                take = min(need, eqv)
                k = 1.0 - take / eqv
                for c in codes:
                    hold[c] *= k
                vB += take
                turned += take
                total = vD + vB + sum(hold.values())
        do_trade = (cadence == "W") or is_month_first
        # 高估定卖（卖款回弹药·债券基金）
        for c in codes:
            p = cs[c].iloc[i]
            h = hold[c]
            if not np.isfinite(p) or h <= 0:
                continue
            k = v7.sell_k(p, sell_tiers)
            if k is None:
                continue
            if sbase[c] is None:
                sbase[c] = h
                active[c] = None
                sched[c] = 0.0
            target = sell_tiers[k][1] * sbase[c]
            if active[c] != k:
                active[c] = k
                sched[c] = max(h - target, 0.0) / N
            if sched[c] > 0 and h > target:
                amt = min(sched[c], h - target)
                hold[c] = h - amt
                vB += amt * (1.0 - cost_sell)
                n_sell += 1
                turned += amt
        # 月度预算（在月初第一周确定当月额度）
        if is_month_first:
            if monthly_budget is not None:
                budget_left = monthly_budget * total0
            elif ammo_fraction is not None:
                total = vD + vB + sum(hold.values())
                avail0 = max(0.0, vB - floor * total)
                if ammo_rate_power:
                    avail0 = avail0 * (min(1.0, avail0 / max(a0_avail, 1e-9)) ** ammo_rate_power)
                budget_left = ammo_fraction * avail0
            elif depth_budget is not None:
                ms = []
                for c in codes:
                    p = cs[c].iloc[i]
                    ms.append(v7.buy_mult(p, buy_tiers) if np.isfinite(p) else 0.0)
                mbar = float(np.mean(ms)) if ms else 0.0
                depth_x = max(0.0, mbar - depth_budget_offset)
                budget_left = depth_budget * total0 * (depth_x ** depth_power) if depth_x > 0 else 0.0
            elif target_eq is not None:
                total = vD + vB + sum(hold.values())
                ms = []
                for c in codes:
                    p = cs[c].iloc[i]
                    ms.append(v7.buy_mult(p, buy_tiers) if np.isfinite(p) else 0.0)
                mbar = float(np.mean(ms)) if ms else 0.0
                a_t, b_t, lo_t, hi_t = target_eq
                tgt = min(max(a_t + b_t * mbar, lo_t), hi_t)
                gap = max(0.0, tgt * total - sum(hold.values()))
                budget_left = gap / target_close_months
            elif target_ammo is not None:
                total = vD + vB + sum(hold.values())
                ms = []
                for c in codes:
                    p = cs[c].iloc[i]
                    ms.append(v7.buy_mult(p, buy_tiers) if np.isfinite(p) else 0.0)
                mbar = float(np.mean(ms)) if ms else 0.0
                c_a, d_a, lo_a, hi_a = target_ammo
                tgt_ratio = min(max(c_a - d_a * mbar, lo_a), hi_a)
                avail_ratio = max(0.0, vB - floor * total) / total if total > 0 else 0.0
                budget_left = max(0.0, avail_ratio - tgt_ratio) * total / target_ammo_close_months
            if monthly_budget_cap is not None and budget_left is not None:
                budget_left = min(budget_left, monthly_budget_cap * total0)
            budget_trace.append(float(budget_left) if budget_left is not None else float("nan"))
            budget_months.append(str(T.date()))
        if do_trade:
            cands = []
            for c in codes:
                p = cs[c].iloc[i]
                m = v7.buy_mult(p, buy_tiers)
                if m <= 0:
                    continue
                if not (np.isfinite(cl[c].iloc[i]) and cl[c].iloc[i] > 0):
                    continue
                cands.append((float(p), c, unit * total0 * m))
            cands.sort()
            did_buy = False
            for p, c, amt in cands:
                total = vD + vB + sum(hold.values())
                avail = vB - floor * total
                if avail <= 1e-9:
                    n_dry += 1
                    break
                if budget_left is not None and budget_left <= 1e-9:
                    break
                use = min(amt, avail)
                if budget_left is not None:
                    use = min(use, budget_left)
                wk_band = None
                if wallet_rem is not None or ladder is not None:
                    wk_band = wallet_band(p)
                if wallet_rem is not None:
                    wleft = wallet_rem[wk_band]
                    if wallet_borrow:
                        wleft += sum(wallet_rem[:wk_band])
                    if wleft <= 1e-9:
                        continue
                    use = min(use, wleft)
                if ladder is not None:
                    cap = ladder[wk_band] * total0 - spent_f[c]
                    if cap <= 1e-9:
                        continue
                    use = min(use, cap)
                if use <= 1e-9:
                    break
                vB -= use
                hold[c] += use * (1.0 - cost_buy)
                turned += use
                spent_month += use
                spent_f[c] += use
                if wallet_rem is not None:
                    rest = use
                    d = min(rest, wallet_rem[wk_band])
                    wallet_rem[wk_band] -= d
                    rest -= d
                    if wallet_borrow:
                        j = wk_band - 1
                        while rest > 1e-12 and j >= 0:
                            d = min(rest, wallet_rem[j])
                            wallet_rem[j] -= d
                            rest -= d
                            j -= 1
                if budget_left is not None:
                    budget_left -= use
                sbase[c] = None
                active[c] = None
                sched[c] = 0.0
                n_buy += 1
                did_buy = True
            if did_buy:
                n_buy_months += 1
        if T in qdates and vD > 0:
            total = vD + vB + sum(hold.values())
            tgt = wD * total
            if vD > tgt:
                moved = vD - tgt
                vD = tgt
                vB += moved
                turned += moved
            elif vD < tgt:
                ammo = max(0.0, vB - floor * total)
                use = min(tgt - vD, ammo)
                if use > 0:
                    vD += use
                    vB -= use
                    turned += use
            if d_vals is not None:
                # 季末 D 内部恢复目标权重（先按刚与 vB 往来后的 D 总市值缩放，再归到 wD 比例）
                s = float(sum(d_vals.values()))
                if s > 0 and vD > 0:
                    k = vD / s
                    for col in d_cols:
                        d_vals[col] *= k
                for col, w in zip(d_cols, d_w):
                    d_vals[col] = vD * float(w)
        total = vD + vB + sum(hold.values())
        values.append(total)
        flows.append(flow)
        eq_ratio.append(sum(hold.values()) / total)
        ammo_ratio.append(max(0.0, vB - floor * total) / total)
        spent_trace.append(spent_month)
        navv = (navv if i else 1.0) * (total - flow) / prev
        prev = total
        nav.append(navv)
    values = np.array(values)
    flows = np.array(flows)
    ammo_ratio = np.array(ammo_ratio)
    eq_ratio = np.array(eq_ratio)
    nav = np.array(nav)
    weeks = len(values)
    cagr = float(nav[-1] ** (52.0 / weeks) - 1.0)
    mdd = float((nav / np.maximum.accumulate(nav) - 1.0).min())
    return {"cagr": cagr, "mdd": mdd, "end": float(values[-1]),
            "invested": float(total0 + flows.sum()),
            "eq_avg": float(eq_ratio.mean()), "eq_max": float(eq_ratio.max()),
            "ammo_avg": float(ammo_ratio.mean()),
            "ammo_min": float(ammo_ratio.min()),
            "ammo_end": float(ammo_ratio[-1]),
            "n_buy": n_buy, "n_sell": n_sell, "n_dry": n_dry,
            "turnover_x": float(turned / values.mean()),
            "n_codes": len(codes),
            "buy_weeks": n_buy_months, "add_total": float(flows.sum()),
            "_ammo": ammo_ratio, "_nav": nav,
            "_budgets": np.array(budget_trace), "_budget_months": budget_months}


# ---------------------------------------------------------------- 底部锚点
def anchor_troughs(grid, cl, code="SH000300", dd_thr=0.20, rebound=0.10):
    """沪深300全收益：回撤≥dd_thr 的 zigzag 阶段低点（随后反弹≥rebound）。
    返回 [(trough_idx, peak_idx, dd)]，peak_idx = 该低点之前的运行最高点。"""
    v = np.asarray(cl[code].values, dtype=float)
    n = len(v)
    peak = np.maximum.accumulate(v)
    dd = v / peak - 1.0
    out = []
    i = 0
    while i < n:
        if dd[i] <= -dd_thr:
            low = v[i]
            li = i
            j = i
            while j + 1 < n:
                j += 1
                if v[j] < low:
                    low = v[j]
                    li = j
                elif v[j] >= low * (1.0 + rebound):
                    break
            pk = int(np.argmax(v[: li + 1]))
            out.append((int(li), int(pk), float(dd[li])))
            i = j + 1
        else:
            i += 1
    return out


def bottom_stats(ammo, troughs, *, dry_thr=0.01, early_weeks=4, dry_bottom=0.05, big_left=0.30):
    """每个底部事件的弹药使用情况。

    主指标 = 底部当周 ammo / total（占总资产的弹药比例）：
      dry_at_trough : ≤ dry_bottom（底部基本打光）
      early_dry     : 底部 ≤ dry_bottom 且首次 ≤ dry_thr 至少 early_weeks 周之前（没到底就打光了）
      big_left      : ≥ big_left（到底还剩不少）
    retention（底部弹药 / 前高周弹药）仅作参考，高估卖出/新钱会让它 >100%。
    """
    rows = []
    for ti, pk, dd in troughs:
        a_t = float(ammo[ti])
        a_pk = float(ammo[pk])
        # 从阶段高点到该底之间：弹药首次 ≤ dry_thr 的周
        first_dry = None
        for k in range(pk, ti + 1):
            if ammo[k] <= dry_thr:
                first_dry = k
                break
        weeks_dry = (ti - first_dry) if first_dry is not None else None
        dry_here = bool(a_t <= dry_bottom)
        rows.append({"trough": ti, "peak": pk,
                     "ammo_at_peak": a_pk, "ammo_at_trough": a_t,
                     "retention": (a_t / a_pk) if a_pk > 1e-9 else float("nan"),
                     "weeks_dry_before_trough": weeks_dry,
                     "dry_at_trough": dry_here,
                     "early_dry": bool(dry_here and weeks_dry is not None and weeks_dry >= early_weeks),
                     "big_left": bool(a_t >= big_left)})
    return rows


def summarize(vals, name):
    v = np.asarray(vals, dtype=float)
    v = v[np.isfinite(v)]
    return {"n": int(len(v)), "median": float(np.median(v)), "mean": float(np.mean(v)),
            "p10": float(np.percentile(v, 10)), "p25": float(np.percentile(v, 25)),
            "p75": float(np.percentile(v, 75)), "p90": float(np.percentile(v, 90)),
            "min": float(np.min(v)), "max": float(np.max(v))}


# ---------------------------------------------------------------- 变体
def variants():
    v = [("A_per_index", dict(unit=BASE_UNIT, monthly_budget=None, ammo_fraction=None)),
         ("B_split_0.5%", dict(unit=BASE_UNIT, monthly_budget=None, ammo_fraction=None, split=True))]
    for B in (0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0):
        v.append((f"S_shared_{B:.1f}%", dict(unit=BASE_UNIT, monthly_budget=B / 100.0,
                                            ammo_fraction=None)))
    for lab, frac in (("1/18", 1 / 18), ("1/12", 1 / 12), ("1/9", 1 / 9), ("1/6", 1 / 6)):
        v.append((f"F_ammo_{lab}", dict(unit=BASE_UNIT, monthly_budget=None,
                                        ammo_fraction=frac)))
    return v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pools", type=int, default=100, help="每个 N 抽多少个组合")
    ap.add_argument("--ns", default="4,6,9")
    ap.add_argument("--seed", type=int, default=20261228)
    ap.add_argument("--adds", default="0.003,0.0", help="补弹口径（占总资产/月）")
    ap.add_argument("--floor", type=float, default=0.10, help="债券底仓地板（占总资产）；初始可用弹药 = 1 - wD - floor")
    ap.add_argument("--out", default=str(ROOT / "docs" / "flex_ammo_ammo_cash_result.json"))
    a = ap.parse_args()
    t0 = time.time()
    grid = pd.date_range(fx.START, fx.END, freq="W-FRI")
    bm = pro.bond_weekly_return_net()
    d_ret, d_src, d_start = fx.load_d_ret()
    cs, cl, labels, dropped, drop_nan = mi.load_universe(grid)
    codes = sorted(cs)
    print(f"universe n={len(codes)}; {grid[0].date()}~{grid[-1].date()} {len(grid)}周; load {time.time()-t0:.0f}s", flush=True)

    troughs = anchor_troughs(grid, cl, "SH000300")
    print("沪深300阶段底（回撤≥20%且随后反弹≥10%）:")
    for ti, pk, dd in troughs:
        print(f"  {grid[ti].date()}  dd={dd*100:.1f}%  前高 {grid[pk].date()}")
    ns = [int(x) for x in a.ns.split(",")]
    adds = [float(x) for x in a.adds.split(",")]
    rng = random.Random(a.seed)
    pools_by_n = {}
    for N in ns:
        seen = set()
        pools = []
        while len(pools) < a.pools:
            pool = tuple(sorted(rng.sample(codes, N)))
            if pool in seen:
                continue
            seen.add(pool)
            pools.append(pool)
        pools_by_n[N] = pools

    out = {"window": {"start": str(grid[0].date()), "end": str(grid[-1].date()), "weeks": int(len(grid))},
           "universe_n": len(codes), "seed": a.seed, "pools_per_n": a.pools,
           "params": {"wD": 0.20, "floor": a.floor, "buy_tiers": BUY, "sell_tiers": SELL,
                      "N_sell": N_SELL, "base_unit_weekly": BASE_UNIT,
                      "cost_buy_sell": 0.003, "fee_stock": 0.005, "cadence": "W",
                      "ammo_source": "vB - floor*total (≈弹药·债券基金 ammo_cash)"},
           "anchor": {"index": "SH000300", "dd_thr": 0.20, "rebound": 0.10,
                      "troughs": [{"date": str(grid[ti].date()), "dd": dd,
                                   "peak_date": str(grid[pk].date())} for ti, pk, dd in troughs]},
           "results": {}}

    allvars = variants()
    for add in adds:
        out["results"][f"add{add*100:.1f}%/月"] = {}
        for N in ns:
            pools = pools_by_n[N]
            for vname, kw in allvars:
                t1 = time.time()
                rows, stats_list = [], []
                for pool in pools:
                    csm = {c: cs[c] for c in pool}
                    clm = {c: cl[c] for c in pool}
                    u = kw["unit"] / N if kw.get("split") else kw["unit"]
                    r = run_ammo_cash(csm, clm, grid, d_ret, bm, N=N_SELL, unit=u,
                                      monthly_add=add, monthly_budget=kw["monthly_budget"],
                                      ammo_fraction=kw["ammo_fraction"], floor=a.floor)
                    stats = bottom_stats(r["_ammo"], troughs)
                    stats_list.append(stats)
                    row = {k: r[k] for k in ("cagr", "mdd", "eq_avg", "ammo_avg", "n_dry",
                                             "turnover_x", "n_buy", "n_sell")}
                    row["early_share"] = float(np.mean([s["early_dry"] for s in stats]))
                    row["dry_share"] = float(np.mean([s["dry_at_trough"] for s in stats]))
                    row["bigleft_share"] = float(np.mean([s["big_left"] for s in stats]))
                    row["ammo_trough_med"] = float(np.median([s["ammo_at_trough"] for s in stats]))
                    row["retention_med"] = float(np.median([s["retention"] for s in stats]))
                    rows.append(row)
                # 聚合
                def col(k):
                    return [x[k] for x in rows]
                per_trough = []
                for j, (ti, pk, dd) in enumerate(troughs):
                    per_trough.append({
                        "date": str(grid[ti].date()), "dd": dd,
                        "ammo_at_trough_med": float(np.median([s[j]["ammo_at_trough"] for s in stats_list])),
                        "ammo_at_trough_mean": float(np.mean([s[j]["ammo_at_trough"] for s in stats_list])),
                        "ammo_at_trough_p25": float(np.percentile([s[j]["ammo_at_trough"] for s in stats_list], 25)),
                        "ammo_at_trough_p75": float(np.percentile([s[j]["ammo_at_trough"] for s in stats_list], 75)),
                        "retention_med": float(np.nanmedian([s[j]["retention"] for s in stats_list])),
                        "dry_at_trough_share": float(np.mean([s[j]["dry_at_trough"] for s in stats_list])),
                        "early_dry_share": float(np.mean([s[j]["early_dry"] for s in stats_list])),
                        "big_left_share": float(np.mean([s[j]["big_left"] for s in stats_list])),
                        "weeks_dry_med": float(np.nanmedian(
                            [np.nan if s[j]["weeks_dry_before_trough"] is None
                             else s[j]["weeks_dry_before_trough"] for s in stats_list]))
                    })
                out["results"][f"add{add*100:.1f}%/月"][f"{vname}|N{N}"] = {
                    "variant": vname, "N": N, "monthly_add": add,
                    "n_pools": len(pools),
                    "cagr": summarize(col("cagr"), "cagr"),
                    "mdd": summarize(col("mdd"), "mdd"),
                    "eq_avg": summarize(col("eq_avg"), "eq_avg"),
                    "ammo_avg": summarize(col("ammo_avg"), "ammo_avg"),
                    "ammo_trough_med_pool": summarize(col("ammo_trough_med"), "x"),
                    "early_share": summarize(col("early_share"), "x"),
                    "dry_share": summarize(col("dry_share"), "x"),
                    "bigleft_share": summarize(col("bigleft_share"), "x"),
                    "n_dry": summarize(col("n_dry"), "x"),
                    "turnover_x": summarize(col("turnover_x"), "x"),
                    "per_trough": per_trough,
                }
                s = out["results"][f"add{add*100:.1f}%/月"][f"{vname}|N{N}"]
                print(f"[add={add*100:.1f}%] N={N} {vname:<14} cagr {s['cagr']['median']*100:5.2f}% "
                      f"mdd {s['mdd']['median']*100:6.1f}% eq {s['eq_avg']['median']*100:5.1f}% "
                      f"ammo均 {s['ammo_avg']['median']*100:5.1f}% | 底部 ammo {s['ammo_trough_med_pool']['median']*100:4.1f}% "
                      f"底干 {s['dry_share']['mean']*100:3.0f}% 早干 {s['early_share']['mean']*100:3.0f}% "
                      f"底剩不少 {s['bigleft_share']['mean']*100:3.0f}% "
                      f"({time.time()-t1:.0f}s)", flush=True)

    out["elapsed_s"] = round(time.time() - t0, 1)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("wrote", a.out, f"({out['elapsed_s']}s)")


if __name__ == "__main__":
    main()
