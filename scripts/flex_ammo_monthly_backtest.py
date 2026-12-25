#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""底仓 + 流动弹药库 + 每月少量新钱进弹药 + 低估定投 / 高估定卖（研究稿，不接生产）。

用户 m08013 口径：「选几只指数执行低估定投高估定卖。其余持有红利和债券固定仓。
每个月会有少量钱加入债券当弹药。有弹药，有低谷的就一直买，还是按照不同档位分不同
倍数买入，高估就开始卖。给我一个最优方案。」

结构：初始总资金 100。
  D 红利低波底仓 wD（默认 20%）：长期持有、季末再平衡回 wD×总值；
  B 债仓 = 初始 80%：其中 floor×总值（默认 10%）是压舱，其余 70% 是流动弹药；
  E 股票池 = 选几只指数（V1 现行五只 / 子集），用弹药买；
  每月第一周转入 monthly_add×100 到债仓（新钱进弹药）。
规则：买入按 10 年综合分位：≤30 → 1 份；≤20 → 2 份；≤10 → 3 份；≤5 → 5 份，>30 不买；
      每月第一个交易周评估，按分位从低到高买，弹药用完即停。
      卖出：首次 ≥70 记基数，≥70 卖到 70%、≥80 卖到 40%、≥90 卖到 0%，差额分 N=10 周卖完，
      卖款回债仓当弹药，直到卖完；回到低估区再买时清零卖出状态。
收益：同时报 TWR 年化（时间加权，含新增资金按外部流量剔除）与 IRR（资金加权）。

用法：.venv\\Scripts\\python.exe scripts\\flex_ammo_monthly_backtest.py
输出：docs/flex_ammo_monthly_result.json
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import flex_ammo_dca_backtest as fx            # noqa: E402
import industry_valuation_dca_v7 as v7         # noqa: E402
import portfolio_ratio_optimizer as pro        # noqa: E402

START, END = fx.START, fx.END
BUY, SELL, N = fx.BUY, fx.SELL, fx.N
UNIT_GRID = (0.001, 0.002, 0.003, 0.005, 0.0075, 0.01)   # 每份/月，占初始总资金
ADD_GRID = (0.0005, 0.001, 0.002, 0.003, 0.005)          # 每月新增/初始总资金
OUT = ROOT / "docs" / "flex_ammo_monthly_result.json"

POOLS = dict(fx.SMALL_POOLS)
POOLS["V4四只(300/500/可选/信息)"] = ["SH000300", "SH000905", "SH000989", "CSI000935"]


def _irr_annual(values, flows, total0=100.0):
    """资金加权年化 IRR（按周计）。flows 为每周外部新增资金。"""
    v = np.asarray(values, dtype=float)
    f = np.asarray(flows, dtype=float)
    t = np.arange(len(v))
    cf = -f.copy()
    cf[0] -= total0
    cf[-1] += v[-1]

    def npv(r):
        return float(np.sum(cf / (1.0 + r) ** (t / 52.0)))

    lo, hi = -0.95, 5.0
    if npv(lo) < 0 or npv(hi) > 0:
        return float("nan")
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if npv(mid) > 0:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def run_flex_monthly(cs, cl, grid, d_ret, bond_ret, *, wD=0.20, floor=0.10,
                     buy_tiers=BUY, sell_tiers=SELL, N=10, unit=0.01,
                     monthly_add=0.0, cadence="M", cost_buy=0.003,
                     cost_sell=0.003, fee_annual=0.005, rebal_d=True,
                     keep_nav=False):
    """底仓 + 流动弹药 + 每月新钱 + 低估定投 / 高估定卖。"""
    codes = list(cs)
    total0 = 100.0
    vD = total0 * wD
    vB = total0 - vD
    hold = {c: 0.0 for c in codes}
    sbase = {c: None for c in codes}
    active = {c: None for c in codes}
    sched = {c: 0.0 for c in codes}
    values, eqs, bonds, flows = [], [], [], []
    n_buy = n_sell = n_dry = 0
    hold_counts = []
    n_buy_months = 0
    turned = 0.0
    qdates = set(pd.date_range(grid[0], grid[-1], freq="QE")) if rebal_d else set()
    for i, T in enumerate(grid):
        wk = T.to_period("W")
        if wk in d_ret.index:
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
        # 每月新钱进债仓（月初第一周，先入账再决定买入）
        is_month_first = (i == 0) or (T.month != grid[i - 1].month)
        flow = monthly_add * total0 if is_month_first else 0.0
        if flow:
            vB += flow
        # 每周硬约束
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
        do_trade = (cadence == "W") or is_month_first
        # 先卖：高估定卖，每周都执行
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
                use = min(amt, avail)
                vB -= use
                hold[c] += use * (1.0 - cost_buy)
                turned += use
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
        hold_counts.append(sum(1 for c in codes if hold[c] > 0))
        total = vD + vB + sum(hold.values())
        values.append(total)
        flows.append(flow)
        eqs.append(sum(hold.values()) / total)
        bonds.append(vB / total)
    values = np.array(values)
    flows = np.array(flows)
    eqs = np.array(eqs)
    hc = np.array(hold_counts)
    # TWR 净值（把外部新增资金从流量中剔除）
    nav = np.empty(len(values))
    prev = total0
    for i in range(len(values)):
        base = prev
        nav[i] = (nav[i - 1] if i else 1.0) * (values[i] - flows[i]) / base
        prev = values[i]
    weeks = len(values)
    cagr = float(nav[-1] ** (52.0 / weeks) - 1.0)
    mdd = float((nav / np.maximum.accumulate(nav) - 1.0).min())
    irr = _irr_annual(values, flows, total0)
    out = {"cagr": cagr, "mdd": mdd, "irr": float(irr),
           "end": float(values[-1]), "invested": float(total0 + flows.sum()),
           "moic": float(values[-1] / (total0 + flows.sum())),
           "eq_avg": float(np.mean(eqs)), "eq_max": float(np.max(eqs)),
           "bond_min": float(np.min(bonds)), "bond_avg": float(np.mean(bonds)),
           "n_buy": n_buy, "n_sell": n_sell, "n_dry": n_dry,
           "turnover_x": float(turned / np.mean(values)),
           "n_codes": len(codes), "hold_avg": float(hc.mean()),
           "hold_max": int(hc.max()), "buy_months": n_buy_months,
           "add_total": float(flows.sum())}
    if keep_nav:
        out["_nav"] = [float(x) for x in nav]
    return out


def static_bench_monthly(d_ret, bond_ret, grid, wD=0.20, monthly_add=0.003,
                         rebal_d=True):
    """同结构不买股 + 同样每月新钱：D wD + 债 1−wD。TWR 口径。"""
    total0 = 100.0
    vD = total0 * wD
    vB = total0 - vD
    values, flows = [], []
    qdates = set(pd.date_range(grid[0], grid[-1], freq="QE")) if rebal_d else set()
    for i, T in enumerate(grid):
        wk = T.to_period("W")
        if wk in d_ret.index:
            vD *= 1.0 + float(d_ret.loc[wk])
        if wk in bond_ret.index:
            vB *= 1.0 + float(bond_ret.loc[wk])
        is_month_first = (i == 0) or (T.month != grid[i - 1].month)
        flow = monthly_add * total0 if is_month_first else 0.0
        vB += flow
        if T in qdates:
            total = vD + vB
            tgt = wD * total
            vD, vB = tgt, total - tgt
        values.append(vD + vB)
        flows.append(flow)
    values = np.array(values)
    flows = np.array(flows)
    nav = []
    prev = total0
    for i in range(len(values)):
        nav.append((nav[-1] if i else 1.0) * (values[i] - flows[i]) / prev)
        prev = values[i]
    nav = np.array(nav)
    return {"cagr": float(nav[-1] ** (52.0 / len(values)) - 1.0),
            "irr": float(_irr_annual(values, flows, total0)),
            "mdd": float((nav / np.maximum.accumulate(nav) - 1.0).min()),
            "end": float(values[-1]), "invested": float(total0 + flows.sum())}


def subwindow(nav, grid, start, end):
    """从一条 TWR 净值里取子区间，返回到该区间起点的年化与区间内回撤。"""
    sub = [(n, d) for n, d in zip(nav, grid) if start <= d <= end]
    if len(sub) < 20:
        return None
    a = np.array([x[0] for x in sub])
    return {"cagr": float((a[-1] / a[0]) ** (52.0 / len(a)) - 1.0),
            "mdd": float((a / np.maximum.accumulate(a) - 1.0).min()),
            "weeks": len(a)}


def main():
    t0 = time.time()
    bm = pro.bond_weekly_return_net()
    d_ret, d_src, d_start = fx.load_d_ret()
    grid = pd.date_range(START, END, freq="W-FRI")
    all_small = sorted({c for cc in POOLS.values() for c in cc})
    pool_cs, pool_cl, missing = fx.load_small_pool(all_small, grid)
    if missing:
        print("缺:", missing)
    print(f"{len(grid)} 周 {grid[0].date()}~{grid[-1].date()}；池子: "
          + ", ".join(POOLS))

    out = {"window": {"start": str(grid[0].date()), "end": str(grid[-1].date()),
                      "weeks": int(len(grid))},
           "basis": {"wD": 0.20, "bond_floor": 0.10, "cost_buy_sell": 0.003,
                     "stock_fee_annual": 0.005, "bond_net": 0.002, "D_fee": 0.003,
                     "buy_tiers": BUY, "sell_tiers": SELL, "N": N,
                     "unit_grid": list(UNIT_GRID), "add_grid": list(ADD_GRID),
                     "cadence": "M (每月第一周)"},
           "sweep": {}, "bench": {}}
    # 基准：同样每月新钱、D20+债80、不买股（add=0.3%）
    for add in (0.001, 0.003, 0.005):
        out["bench"][f"static_wD20_add{add*100:.1f}%/月"] = static_bench_monthly(
            d_ret, bm, grid, 0.20, add)
        r = out["bench"][f"static_wD20_add{add*100:.1f}%/月"]
        print(f"[基准 不买股 D20+债80 add={add*100:.1f}%/月] 年化 {r['cagr']*100:.2f}% "
              f"回撤 {r['mdd']*100:.1f}% IRR {r['irr']*100:.2f}%")

    keys = []
    for pname, codes in POOLS.items():
        sub = [c for c in codes if c in pool_cs]
        csm = {c: pool_cs[c] for c in sub}
        clm = {c: pool_cl[c] for c in sub}
        for add in ADD_GRID:
            for unit in UNIT_GRID:
                r = run_flex_monthly(csm, clm, grid, d_ret, bm, unit=unit,
                                     monthly_add=add, cadence="M")
                key = f"{pname}|unit={unit*100:.2f}%/月|add={add*100:.2f}%/月"
                out["sweep"][key] = r
                keys.append(key)
        print(f"[{pname}] done, elapsed {time.time()-t0:.0f}s")

    # 打印候选：按 TWR 年化排序，分别列全样本与回撤≤20%/25%的
    rows = [(k, r) for k, r in out["sweep"].items()]
    print("\n=== 全样本 TWR 年化 Top 15 ===")
    for k, r in sorted(rows, key=lambda x: -x[1]["cagr"])[:15]:
        print(f"{k:<58} 年化 {r['cagr']*100:5.2f}% 回撤 {r['mdd']*100:6.1f}% IRR {r['irr']*100:5.2f}% 股票均 {r['eq_avg']*100:5.1f}%")
    for lim in (0.15, 0.20, 0.25):
        sel = [(k, r) for k, r in rows if r["mdd"] >= -lim]
        print(f"\n=== 回撤 ≤{lim*100:.0f}% 的 Top 8 ===")
        for k, r in sorted(sel, key=lambda x: -x[1]["cagr"])[:8]:
            print(f"{k:<58} 年化 {r['cagr']*100:5.2f}% 回撤 {r['mdd']*100:6.1f}% IRR {r['irr']*100:5.2f}% 股票均 {r['eq_avg']*100:5.1f}%")

    # 稳健性：候选方案的子区间、成本、底仓比例、压舱比例、买入频率
    V4 = "V4四只(300/500/可选/信息)"
    V1 = "V1五只(300/500/可选/医药/信息)"
    tests = [
        ("V4|unit0.50|add0.30  [主候选]", V4, 0.005, 0.003, {}),
        ("V4|unit0.50|add0.10", V4, 0.005, 0.001, {}),
        ("V4|unit0.30|add0.30", V4, 0.003, 0.003, {}),
        ("V4|unit0.30|add0.10", V4, 0.003, 0.001, {}),
        ("V1|unit0.50|add0.30", V1, 0.005, 0.003, {}),
        ("V4|unit0.50|add0.30|wD30%", V4, 0.005, 0.003, dict(wD=0.30)),
        ("V4|unit0.50|add0.30|wD40%", V4, 0.005, 0.003, dict(wD=0.40)),
        ("V4|unit0.50|add0.30|floor20%", V4, 0.005, 0.003, dict(floor=0.20)),
        ("V4|unit0.50|add0.30|weekly", V4, 0.005, 0.003, dict(cadence="W")),
        ("V4|unit0.50|add0.30|ETF费0.15%", V4, 0.005, 0.003, dict(fee_annual=0.0015)),
        ("V4|unit0.50|add0.30|无交易成本", V4, 0.005, 0.003, dict(cost_buy=0.0, cost_sell=0.0)),
    ]
    out["robust"] = {}
    print("\n=== 稳健性（子区间 / 成本 / 底仓 / 压舱 / 频率） ===")
    for label, pname, unit, add, kw in tests:
        codes = [c for c in POOLS[pname] if c in pool_cs]
        csm = {c: pool_cs[c] for c in codes}
        clm = {c: pool_cl[c] for c in codes}
        kw2 = dict(cadence="M")
        kw2.update(kw)
        r = run_flex_monthly(csm, clm, grid, d_ret, bm, unit=unit,
                             monthly_add=add, keep_nav=True, **kw2)
        nav = np.array(r.pop("_nav"))
        r["sub"] = {
            "2018-01~2021-12": subwindow(nav, grid, grid[0], pd.Timestamp("2021-12-31")),
            "2022-01~2026-11": subwindow(nav, grid, pd.Timestamp("2022-01-01"), grid[-1]),
        }
        out["robust"][label] = r
        s1, s2 = r["sub"]["2018-01~2021-12"], r["sub"]["2022-01~2026-11"]
        print(f"{label:<34} 年化 {r['cagr']*100:5.2f}% 回撤 {r['mdd']*100:6.1f}% IRR {r['irr']*100:5.2f}% "
              f"股票均 {r['eq_avg']*100:5.1f}% | 前半 {s1['cagr']*100:5.2f}%/{s1['mdd']*100:5.1f}% "
              f"后半 {s2['cagr']*100:5.2f}%/{s2['mdd']*100:5.1f}%")

    out["runtime_s"] = round(time.time() - t0, 1)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str),
                   encoding="utf-8")
    print(f"\n[完成] {time.time()-t0:.0f}s → {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
