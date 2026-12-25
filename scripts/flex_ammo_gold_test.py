#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""在用户规则（V4 四只 + 红利低波 20% + 债压舱 10% + 流动弹药 + 每月新钱）里加黄金：
要不要加、加多少、怎么再平衡（研究稿，不接生产）。

用户 2026-12-25：「那测一下要不要加黄金」。

设计（固定黄金位）：
- 黄金目标 = g × 总资产（g 为初始就设好、之后按总资产比例维持）。
- 每月第一周（或季/年，见 rebal）把黄金调回目标：
    超配 → 卖出超出部分，卖款进债仓当弹药；
    低配 → 只从「债仓高于 10% 压舱线」的弹药里补足；弹药不够就不补，不卖股票。
- 股票买入仍然只花「债仓超过 10% 压舱线」的部分（黄金不用于买股票）。
- g=0 时与 flex_ammo_monthly_backtest.run_flex_monthly 逐周完全一致（有断言）。
- 黄金价格：518880 华安黄金 ETF 新浪收盘价（未复权，价格已含基金费用）；周频收益与
  债券/红利同一网格。黄金再平衡交易成本默认 0.3%/边（与股票一致），另做 0 / 0.1% 敏感性。
- 其他参数沿用 docs/45 推荐：买入 20/15/10/5 → 1/2/3/5 份；≥80 首次记基数分 6 周清；
  每份 0.5%×12/52（每只指数）/周；每月新钱 0.3%×初始总资金进债仓；股票费 0.5%/年。

用法：.venv\\Scripts\\python.exe scripts\\flex_ammo_gold_test.py
输出：docs/flex_ammo_gold_result.json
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
import flex_ammo_monthly_backtest as mono      # noqa: E402
import portfolio_ratio_optimizer as pro        # noqa: E402

BUY = [(5, 5), (10, 3), (15, 2), (20, 1)]
SELL = [(80, 0.0)]
N_SELL = 6
WEEKLY_UNIT = 0.005 * 12.0 / 52.0
MONTHLY_ADD = 0.003
V4 = ["SH000300", "SH000905", "SH000989", "CSI000935"]
V1 = ["SH000300", "SH000905", "SH000989", "CSI000933", "CSI000935"]
CACHE = ROOT / "data" / "cache"
OUT = ROOT / "docs" / "flex_ammo_gold_result.json"

GOLDS = {"518880": "classic_gold_518880_sina_raw.pkl",
         "sge": "classic_sge_au9999_raw.pkl"}


# ---------------------------------------------------------------- data helpers
def load_gold_daily(source="518880"):
    raw = pd.read_pickle(CACHE / GOLDS[source])
    s = raw.assign(date=pd.to_datetime(raw["date"])).set_index("date")["close"].astype(float)
    s = s.sort_index()
    return s[~s.index.duplicated(keep="last")]


def gold_weekly_ret(daily, grid):
    """与 d_ret / bond_ret 同口径：PeriodIndex(W-SUN)，第一个周不交易、没有收益。"""
    px = daily.reindex(grid, method="ffill").astype(float)
    assert px.notna().all(), "黄金收盘价在网格前段缺数"
    r = px.pct_change().iloc[1:].copy()
    r.index = grid[1:].to_period("W")
    return r


def nav_stats(nav, grid):
    nav = np.asarray(nav, dtype=float)
    n = len(nav)
    cagr = float(nav[-1] ** (52.0 / n) - 1.0)
    mdd = float((nav / np.maximum.accumulate(nav) - 1.0).min())
    r = nav[1:] / nav[:-1] - 1.0
    sd = float(np.std(r, ddof=1))
    vol = float(sd * np.sqrt(52))
    sharpe = float(np.mean(r) / sd * np.sqrt(52)) if sd > 0 else None
    dt = pd.DatetimeIndex(grid)
    yrs = {}
    for y in sorted(set(dt.year)):
        idx = np.where(dt.year == y)[0]
        a, b = idx[0], idx[-1]
        yrs[str(y)] = float(nav[b] / nav[a - 1] - 1.0) if a > 0 else float(nav[b] - 1.0)
    return {"cagr": cagr, "mdd": mdd, "vol": vol, "sharpe": sharpe,
            "calmar": float(cagr / abs(mdd)) if mdd < 0 else None,
            "yearly": yrs, "worst_year": float(min(yrs.values())), "n_years": len(yrs)}


# ---------------------------------------------------------------- the engine
def run_gold_rule(cs, cl, grid, d_ret, bond_ret, gold_ret, *, g=0.0, rebal="M", band=0.0,
                  wD=0.20, floor=0.10, buy_tiers=BUY, sell_tiers=SELL, N=N_SELL,
                  unit=WEEKLY_UNIT, monthly_add=MONTHLY_ADD, cadence="W",
                  cost_buy=0.003, cost_sell=0.003, fee_annual=0.005,
                  cost_gold=0.003, rebal_d=True, keep_nav=False):
    """底仓 + 黄金目标位 + 债仓弹药：低估定投 / 高估定卖。"""
    codes = list(cs)
    total0 = 100.0
    vD = total0 * wD
    vG = total0 * g
    vB = total0 - vD - vG
    hold = {c: 0.0 for c in codes}
    sbase = {c: None for c in codes}
    active = {c: None for c in codes}
    sched = {c: 0.0 for c in codes}
    values, eqs, bonds, golds, flows = [], [], [], [], []
    n_buy = n_sell = n_dry = 0
    n_gold = n_gold_buy = n_gold_sell = 0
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
        if wk in gold_ret.index and vG > 0:
            vG *= 1.0 + float(gold_ret.loc[wk])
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
        total = vD + vB + vG + sum(hold.values())
        # ---- 黄金固定位再平衡（在每周硬约束与买卖之前）
        if g > 0 and i > 0 and total > 0:
            do_gold = (rebal == "W"
                       or (rebal == "M" and is_month_first)
                       or (rebal == "Q" and T in qdates)
                       or (rebal == "A" and T.year != grid[i - 1].year))
            if do_gold:
                share = vG / total
                if band <= 0 or abs(share - g) >= band - 1e-12:
                    tgt = g * total
                    if vG > tgt + 1e-9:
                        excess = vG - tgt
                        vG -= excess
                        vB += excess * (1.0 - cost_gold)
                        turned += excess
                        n_gold += 1
                        n_gold_sell += 1
                    elif vG < tgt - 1e-9:
                        need = tgt - vG
                        avail = max(0.0, vB - floor * total)
                        use = min(need, avail)
                        if use > 1e-9:
                            vB -= use
                            vG += use * (1.0 - cost_gold)
                            turned += use
                            n_gold += 1
                            n_gold_buy += 1
        total = vD + vB + vG + sum(hold.values())
        # ---- 每周硬约束（股票 ≤ 总资产 − 底仓 − 黄金目标位 − 债压舱）
        eqv = sum(hold.values())
        flex = max(0.0, total - vD - g * total - total * floor)
        if eqv > flex + 1e-9 and eqv > 0:
            excess = eqv - flex
            k = 1.0 - excess / eqv
            for c in codes:
                hold[c] *= k
            vB += excess
            turned += excess
            total = vD + vB + vG + sum(hold.values())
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
        # ---- 先卖：高估定卖，每周都执行（与 run_flex_monthly 完全相同）
        for c in codes:
            p = cs[c].iloc[i]
            h = hold[c]
            if not np.isfinite(p) or h <= 0:
                continue
            k = svt_sell_k(p, sell_tiers)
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
        # ---- 再买：低估定投（每周都执行），只花债仓高于压舱线的部分
        if do_trade:
            cands = []
            for c in codes:
                p = cs[c].iloc[i]
                m = svt_buy_mult(p, buy_tiers)
                if m <= 0:
                    continue
                if not (np.isfinite(cl[c].iloc[i]) and cl[c].iloc[i] > 0):
                    continue
                cands.append((float(p), c, unit * total0 * m))
            cands.sort()
            did_buy = False
            for p, c, amt in cands:
                total = vD + vB + vG + sum(hold.values())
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
        # ---- 季度再平衡红利底仓回 wD（与 run_flex_monthly 完全相同）
        if T in qdates and vD > 0:
            total = vD + vB + vG + sum(hold.values())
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
        total = vD + vB + vG + sum(hold.values())
        values.append(total)
        flows.append(flow)
        eqs.append(sum(hold.values()) / total)
        bonds.append(vB / total)
        golds.append(vG / total)
    values = np.array(values)
    flows = np.array(flows)
    eqs = np.array(eqs)
    bonds = np.array(bonds)
    golds = np.array(golds)
    hc = np.array(hold_counts)
    nav = np.empty(len(values))
    prev = total0
    for i in range(len(values)):
        base = prev
        nav[i] = (nav[i - 1] if i else 1.0) * (values[i] - flows[i]) / base
        prev = values[i]
    weeks = len(values)
    cagr = float(nav[-1] ** (52.0 / weeks) - 1.0)
    mdd = float((nav / np.maximum.accumulate(nav) - 1.0).min())
    irr = mono._irr_annual(values, flows, total0)
    out = {"cagr": cagr, "mdd": mdd, "irr": float(irr),
           "end": float(values[-1]), "invested": float(total0 + flows.sum()),
           "moic": float(values[-1] / (total0 + flows.sum())),
           "eq_avg": float(np.mean(eqs)), "eq_max": float(np.max(eqs)),
           "bond_min": float(np.min(bonds)), "bond_avg": float(np.mean(bonds)),
           "gold_avg": float(np.mean(golds)), "gold_min": float(np.min(golds)),
           "gold_max": float(np.max(golds)),
           "n_buy": n_buy, "n_sell": n_sell, "n_dry": n_dry,
           "n_gold_rebal": n_gold, "n_gold_buy": n_gold_buy, "n_gold_sell": n_gold_sell,
           "turnover_x": float(turned / np.mean(values)),
           "n_codes": len(codes), "hold_avg": float(hc.mean()),
           "hold_max": int(hc.max()), "buy_months": n_buy_months,
           "add_total": float(flows.sum())}
    st = nav_stats(nav, grid)
    out["vol"] = st["vol"]
    out["sharpe"] = st["sharpe"]
    out["calmar"] = st["calmar"]
    out["yearly"] = st["yearly"]
    if keep_nav:
        out["_nav"] = [float(x) for x in nav]
    return out


# v7 的 sell_k / buy_mult 是纯函数，这里直接转调（保留同口径、避免重复实现）
import industry_valuation_dca_v7 as v7  # noqa: E402


def svt_sell_k(p, tiers):
    return v7.sell_k(p, tiers)


def svt_buy_mult(p, tiers):
    return v7.buy_mult(p, tiers)


# ---------------------------------------------------------------- experiments
def fmt(r):
    return (f"年化 {r['cagr']*100:5.2f}% 回撤 {r['mdd']*100:6.2f}% 波动 {r['vol']*100:5.2f}% "
            f"Sharpe {r['sharpe']:4.2f} 股票均 {r['eq_avg']*100:5.1f}% 金均 {r['gold_avg']*100:5.1f}% "
            f"金 {r['gold_min']*100:4.1f}~{r['gold_max']*100:4.1f}% 债最低 {r['bond_min']*100:4.1f}%")


def main():
    t0 = time.time()
    grid = pd.date_range(fx.START, fx.END, freq="W-FRI")
    bm = pro.bond_weekly_return_net()
    d_ret, d_src, d_start = fx.load_d_ret()
    cs, cl, missing = fx.load_small_pool(V4, grid)
    assert not missing, missing
    gold_daily = load_gold_daily("518880")
    g_ret = gold_weekly_ret(gold_daily, grid)
    print(f"grid {grid[0].date()}~{grid[-1].date()} {len(grid)}周; 黄金周收益 {len(g_ret)} 个, "
          f"年化均值 {g_ret.mean()*52*100:.2f}% 波动 {g_ret.std()*np.sqrt(52)*100:.1f}%")

    out = {"window": {"start": str(grid[0].date()), "end": str(grid[-1].date()), "weeks": int(len(grid))},
           "params": {"wD": 0.20, "floor": 0.10, "buy_tiers": BUY, "sell_tiers": SELL, "N_sell": N_SELL,
                      "weekly_unit": WEEKLY_UNIT, "monthly_add": MONTHLY_ADD, "cadence": "W",
                      "cost_buy_sell": 0.003, "stock_fee": 0.005, "cost_gold": 0.003,
                      "gold_source": "518880 华安黄金ETF 新浪收盘价(未复权)",
                      "gold_rebal_default": "M(每月第一周)"},
           "sweep_monthly": {}, "sweep_rebal": {}, "robust": {}, "long_window": {},
           "alt_proxy": {}, "baseline_check": {}}

    # ---- 0. 回归：g=0 必须与 run_flex_monthly 完全一致
    b = run_gold_rule(cs, cl, grid, d_ret, bm, g_ret, g=0.0, keep_nav=True)
    orig = mono.run_flex_monthly(cs, cl, grid, d_ret, bm, wD=0.20, floor=0.10,
                                 buy_tiers=BUY, sell_tiers=SELL, N=N_SELL, unit=WEEKLY_UNIT,
                                 monthly_add=MONTHLY_ADD, cadence="W", keep_nav=True)
    nav_b = np.array(b.pop("_nav")); nav_o = np.array(orig.pop("_nav"))
    md = float(np.max(np.abs(nav_b - nav_o)))
    out["baseline_check"] = {"cagr_diff": b["cagr"] - orig["cagr"], "end_diff": b["end"] - orig["end"],
                             "max_abs_nav_diff": md}
    print(f"[回归] g=0 vs run_flex_monthly: cagr diff {b['cagr']-orig['cagr']:.2e} "
          f"max|nav diff| {md:.2e} | {fmt(b)}")
    assert abs(b["cagr"] - orig["cagr"]) < 1e-12 and md < 1e-9

    # ---- 1. 主扫描：g × 每月再平衡
    print("\n=== 主扫描：黄金目标占总资产 g，每月第一周再平衡 ===")
    for g in [0.0, 0.02, 0.03, 0.05, 0.08, 0.10, 0.15, 0.20, 0.25]:
        r = run_gold_rule(cs, cl, grid, d_ret, bm, g_ret, g=g)
        out["sweep_monthly"][f"{g*100:.0f}%"] = r
        print(f"g={g*100:4.0f}%  {fmt(r)}  Calmar {r['calmar']:.2f}")

    # ---- 2. 再平衡方式：月 / 季 / 年 / 偏离带 / 不再平衡（初始买入持有）
    print("\n=== 再平衡方式（g=5/8/10/15%） ===")
    for g in [0.05, 0.08, 0.10, 0.15]:
        for rebal, band, name in [("M", 0.02, "月检·偏离2pp才调"), ("M", 0.03, "月检·偏离3pp才调"),
                                   ("Q", 0.0, "季度"), ("A", 0.0, "年度"), ("N", 0.0, "不再平衡")]:
            key = f"g={g*100:.0f}%|{name}"
            r = run_gold_rule(cs, cl, grid, d_ret, bm, g_ret, g=g, rebal=rebal, band=band)
            out["sweep_rebal"][key] = r
            print(f"{key:<26} {fmt(r)} 黄金调仓 {r['n_gold_rebal']} 次 换手 {r['turnover_x']:.2f}")

    # ---- 3. 稳健性：成本、子区间、V1 五只池
    print("\n=== 稳健性 ===")
    for g in [0.0, 0.05, 0.08, 0.10, 0.15]:
        for cg in [0.0, 0.001]:
            r = run_gold_rule(cs, cl, grid, d_ret, bm, g_ret, g=g, cost_gold=cg)
            out["robust"][f"g={g*100:.0f}%|金成本{cg*100:.1f}%"] = r
            print(f"g={g*100:4.0f}% 金成本{cg*100:.1f}% {fmt(r)}")
    for g in [0.0, 0.05, 0.10, 0.15]:
        r = run_gold_rule(cs, cl, grid, d_ret, bm, g_ret, g=g, keep_nav=True)
        nav = np.array(r.pop("_nav"))
        r["sub_2018_2021"] = mono.subwindow(nav, grid, grid[0], pd.Timestamp("2021-12-31"))
        r["sub_2022_2026"] = mono.subwindow(nav, grid, pd.Timestamp("2022-01-01"), grid[-1])
        out["robust"][f"g={g*100:.0f}%|子区间"] = r
        s1, s2 = r["sub_2018_2021"], r["sub_2022_2026"]
        print(f"g={g*100:4.0f}% 前半 {s1['cagr']*100:5.2f}%/{s1['mdd']*100:5.1f}%  后半 {s2['cagr']*100:5.2f}%/{s2['mdd']*100:5.1f}%")
    cs1, cl1, miss1 = fx.load_small_pool(V1, grid)
    for g in [0.0, 0.05, 0.10, 0.15]:
        r = run_gold_rule(cs1, cl1, grid, d_ret, bm, g_ret, g=g)
        out["robust"][f"V1五只|g={g*100:.0f}%"] = r
        print(f"V1五只 g={g*100:4.0f}% {fmt(r)}")

    # ---- 4. 黄金数据源替换：上海金交所 Au99.99（2018 起可用）
    gold_sge = load_gold_daily("sge")
    g_ret_sge = gold_weekly_ret(gold_sge, grid)
    for g in [0.05, 0.10, 0.15]:
        r = run_gold_rule(cs, cl, grid, d_ret, bm, g_ret_sge, g=g)
        out["alt_proxy"][f"SGE_Au9999|g={g*100:.0f}%"] = r
        print(f"Au99.99 g={g*100:4.0f}% {fmt(r)}")

    # ---- 5. 拉长窗口 2014-01-03~2026-11-27（早期分位用扩展窗口，非正式口径）
    print("\n=== 拉长窗口 2014-01~2026-11（非正式口径：早期估值用扩展窗口） ===")
    grid_l = pd.date_range(pd.Timestamp("2014-01-03"), fx.END, freq="W-FRI")
    cs_l, cl_l, miss_l = fx.load_small_pool(V4, grid_l)
    g_ret_l = gold_weekly_ret(gold_daily, grid_l)
    for g in [0.0, 0.05, 0.08, 0.10, 0.15]:
        r = run_gold_rule(cs_l, cl_l, grid_l, d_ret, bm, g_ret_l, g=g)
        out["long_window"][f"g={g*100:.0f}%"] = r
        print(f"长窗 g={g*100:4.0f}% {fmt(r)} {r['yearly']}")

    out["elapsed_s"] = round(time.time() - t0, 1)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n[完成] {time.time()-t0:.0f}s → {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
