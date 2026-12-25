#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""底仓 + 流动弹药库 + 低估定投 / 高估定卖 回测（研究稿，不接生产）。

用户 m07738 口径（逐字）：「有一个流动弹药库，保留一部分底仓，其余都可以买股票的。
采用的也是低估定投高估定卖，直到卖完为止」

结构（占初始总资金 100，一次性投入、中间不加钱）：
  D 红利低波底仓 wD（默认 20%）：长期持有、季末再平衡回 wD×总值、不择时
  B 债仓：初始 80% 全在债；其中 floor×总值（默认 10%）是压舱底仓，任何情况不卖，
    其余是「流动弹药」，可以全部买股票
  E 股票池（v9 的 100 只净化指数，全收益代理）：初始 0，用弹药买入
  ⇒ 股票最高可到 70%（灵活仓全部），不是旧方案 docs/42 写的 10% 上限

规则：
  买入（低估定投）：每月第一个交易周看一次（可改 weekly）。每只指数按 10 年综合分位：
        ≤30 → 1 份；≤20 → 2 份；≤10 → 3 份；≤5 → 5 份；>30 不买。
        每份 = unit×初始总资金（unit 是扫描参数）；同时多只时按分位从低到高依次满足，
        可用弹药 = 债仓 − floor×总值，用完即停（最后一只可部分成交）。
  卖出（高估定卖）：首次 ≥70 记录持仓为基数；≥70 目标 70%、≥80 目标 40%、≥90 目标 0%；
        差额分 N=10 周卖完；升档重算、回落暂停；直到卖到 0 为止；卖款回债仓当弹药，可再投。
  买回（回落到低估区）后卖出状态清零，下次进高估区重新记基数。
  每周硬约束：股票 ≤ 总−D−floor×总；债仓 ≥ floor×总。

成本：买卖各 0.30%；股票基金年费 0.50%/年（按周从持仓真扣）；债仓用中债周度净收益（已扣
0.20%/年）；D 用红利低波全收益净（已扣 0.30%/年）。

用法：.venv\\Scripts\\python.exe scripts\\flex_ammo_dca_backtest.py
输出：docs/flex_ammo_dca_result.json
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

import industry_valuation_dca_v7 as v7        # noqa: E402
import industry_valuation_dca_v8 as v8        # noqa: E402
import industry_valuation_dca_v9 as v9        # noqa: E402
import portfolio_ratio_optimizer as pro       # noqa: E402
import small_index_timing_backtest as sit     # noqa: E402
import strategy_validity_test as svt           # noqa: E402

START = pd.Timestamp("2018-01-05")
END = pd.Timestamp("2026-11-27")
BUY = v7.BUY_EXAMPLE
SELL = [(70, 0.70), (80, 0.40), (90, 0.0)]
N = 10
OUT = ROOT / "docs" / "flex_ammo_dca_result.json"

# 用户口径是「只选几只指数」，不是把平台 100 只全部一起买。这里用 docs/35 的
# 「现行五只」（宽基 2 + 行业 3）及其子集做对照（2026-12-25 补）。
SMALL_POOLS = {
    "V1五只(300/500/可选/医药/信息)": ["SH000300", "SH000905", "SH000989", "CSI000933", "CSI000935"],
    "V2宽基两只(300/500)": ["SH000300", "SH000905"],
    "V3单只沪深300": ["SH000300"],
    "V5行业三只(可选/医药/信息)": ["SH000989", "CSI000933", "CSI000935"],
}


def load_d_ret():
    """红利低波全收益代理的周度净收益（已扣 0.30%/年）。"""
    d_close = sit.load_close_clean(pro.D_CODE)
    dy, dc, src = sit.load_div_yield(pro.D_CODE)
    d_tri = sit.build_tri(d_close, dy, dc)
    return pro.net_weekly_return(d_tri), src, str(d_close.index.min().date())


def load_small_pool(codes, grid):
    """用 svt.sector_universe 取宽基/行业指数（含 SH000300/905），同 v9.prepare 口径。"""
    uni, _dropped = svt.sector_universe(grid[0], extra_codes=codes)
    have = {x[0]: x for x in uni}
    missing = [c for c in codes if c not in have]
    clean = [(c, have[c][1], "行业", have[c][2], have[c][4], have[c][5], have[c][3])
             for c in codes if c in have]
    sc, sl, _dl = v9.prepare(clean, grid, "tr")
    return sc, sl, missing


def run_flex_dca(cs, cl, grid, d_ret, bond_ret, *, wD=0.20, floor=0.10,
                 buy_tiers=BUY, sell_tiers=SELL, N=10, unit=0.01,
                 cadence="M", cost_buy=0.003, cost_sell=0.003,
                 fee_annual=0.005, rebal_d=True):
    """底仓 + 流动弹药 + 低估定投 / 高估定卖。返回指标字典。"""
    codes = list(cs)
    total0 = 100.0
    vD = total0 * wD
    vB = total0 - vD
    hold = {c: 0.0 for c in codes}
    sbase = {c: None for c in codes}
    active = {c: None for c in codes}
    sched = {c: 0.0 for c in codes}
    values, eqs, bonds = [], [], []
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
        # 股票基金年费：真扣（每周按比例减）
        sc = 1.0 - fee_annual / 52.0
        for c in codes:
            if hold[c] > 0:
                hold[c] *= sc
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
        # 交易时点
        do_trade = (cadence == "W") or i == 0 or T.month != grid[i - 1].month
        # 先卖：高估定卖，每周都执行（差额分 N=10 周卖完，直到卖到目标）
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
            # 再买：低估定投，按分位从低到高，弹药耗尽即停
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
        # 底仓季末再平衡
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
        eqs.append(sum(hold.values()) / total)
        bonds.append(vB / total)
    values = np.array(values)
    eqs = np.array(eqs)
    hc = np.array(hold_counts)
    month_ends = [i for i in range(1, len(grid)) if grid[i].month != grid[i - 1].month]
    eq_first_month = float(eqs[month_ends[0] - 1]) if month_ends else float(eqs[0])
    cagr = (values[-1] / total0) ** (52.0 / len(values)) - 1.0
    mdd = float((values / np.maximum.accumulate(values) - 1).min())
    out = {"cagr": float(cagr), "mdd": mdd, "end": float(values[-1]),
           "eq_avg": float(np.mean(eqs)), "eq_max": float(np.max(eqs)),
           "bond_min": float(np.min(bonds)), "bond_avg": float(np.mean(bonds)),
           "n_buy": n_buy, "n_sell": n_sell, "n_dry": n_dry,
           "turnover_x": float(turned / np.mean(values)),
           "n_codes": len(codes), "hold_avg": float(hc.mean()),
           "hold_max": int(hc.max()), "eq_first_month": eq_first_month,
           "buy_months": n_buy_months}
    return out


def static_bench(d_ret, bond_ret, grid, wD=0.20, rebal_d=True):
    """同结构但不买股：D wD + 债 1−wD（季末再平衡 D）。"""
    total0 = 100.0
    vD = total0 * wD
    vB = total0 - vD
    values = []
    qdates = set(pd.date_range(grid[0], grid[-1], freq="QE")) if rebal_d else set()
    for T in grid:
        wk = T.to_period("W")
        if wk in d_ret.index:
            vD *= 1.0 + float(d_ret.loc[wk])
        if wk in bond_ret.index:
            vB *= 1.0 + float(bond_ret.loc[wk])
        if T in qdates:
            total = vD + vB
            tgt = wD * total
            vD, vB = tgt, total - tgt
        values.append(vD + vB)
    values = np.array(values)
    return {"cagr": float((values[-1] / total0) ** (52.0 / len(values)) - 1.0),
            "mdd": float((values / np.maximum.accumulate(values) - 1).min()),
            "end": float(values[-1])}


def main():
    t0 = time.time()
    bm = pro.bond_weekly_return_net()
    d_ret, d_src, d_start = load_d_ret()
    grid = pd.date_range(START, END, freq="W-FRI")
    clean, audit = v8.build_clean(pd.Timestamp("2018-01-01"))
    cs, cl, dl = v9.prepare(clean, grid, "tr")
    print(f"宇宙 {len(clean)} 只，{len(grid)} 周（{grid[0].date()}~{grid[-1].date()}），"
          f"红利低波 D 起点 {d_start}，股息口径 {d_src}")
    out = {"window": {"start": str(grid[0].date()), "end": str(grid[-1].date()),
                      "weeks": int(len(grid)), "n": len(clean)},
           "basis": {"wD": 0.20, "bond_floor": 0.10, "cost_buy_sell": 0.003,
                     "stock_fee_annual": 0.005, "bond_net": 0.002, "D_fee": 0.003,
                     "buy_tiers": BUY, "sell_tiers": SELL, "N": N},
           "rows": {}, "benchmark": {}}
    out["benchmark"]["D20_bond80"] = static_bench(d_ret, bm, grid, 0.20)
    print("静态对照（D20 + 债80，不买股）:", {k: round(v, 4) for k, v in out["benchmark"]["D20_bond80"].items()})

    # 1 份大小扫描（月度整份买入；unit = 每份占初始总资金比例）
    for unit in (0.001, 0.002, 0.005, 0.01, 0.02, 0.05):
        r = run_flex_dca(cs, cl, grid, d_ret, bm, unit=unit, cadence="M")
        key = f"unit={unit*100:.1f}%/月"
        out["rows"][key] = r
        print(f"{key:<16} 年化 {r['cagr']*100:6.2f}%  回撤 {r['mdd']*100:6.1f}%  "
              f"股票均/峰 {r['eq_avg']*100:5.1f}/{r['eq_max']*100:5.1f}%  "
              f"债最低 {r['bond_min']*100:5.1f}%  买入 {r['n_buy']:5d} 次  卖出 {r['n_sell']:5d} 次  "
              f"弹药不足 {r['n_dry']:4d} 次  换手 {r['turnover_x']:.2f}x")
    # 2 周度 vs 月度（同一份大小 0.5%）
    r = run_flex_dca(cs, cl, grid, d_ret, bm, unit=0.005, cadence="W")
    out["rows"]["unit=0.5%/周"] = r
    print(f"{'unit=0.5%/周':<16} 年化 {r['cagr']*100:6.2f}%  回撤 {r['mdd']*100:6.1f}%  "
          f"股票均/峰 {r['eq_avg']*100:5.1f}/{r['eq_max']*100:5.1f}%  "
          f"债最低 {r['bond_min']*100:5.1f}%  买入 {r['n_buy']:5d} 次  卖出 {r['n_sell']:5d} 次  "
          f"弹药不足 {r['n_dry']:4d} 次  换手 {r['turnover_x']:.2f}x")
    # 3 费率敏感（unit 0.5%/月）
    for lab, kw in (("ETF 0.15%/年", dict(fee_annual=0.0015)),
                    ("无交易成本", dict(cost_buy=0.0, cost_sell=0.0)),
                    ("wD=30%（灵活仓 60%）", dict(wD=0.30))):
        r = run_flex_dca(cs, cl, grid, d_ret, bm, unit=0.005, cadence="M", **kw)
        out["rows"][f"敏感性: {lab}"] = r
        print(f"{'敏感性 ' + lab:<16} 年化 {r['cagr']*100:6.2f}%  回撤 {r['mdd']*100:6.1f}%  "
              f"股票均/峰 {r['eq_avg']*100:5.1f}/{r['eq_max']*100:5.1f}%  "
              f"债最低 {r['bond_min']*100:5.1f}%")
    # 4 小池（几只指数）：按用户「只选几只」的口径
    out["small_pools"] = {}
    all_small = sorted({c for cc in SMALL_POOLS.values() for c in cc})
    pool_cs, pool_cl, pool_missing = load_small_pool(all_small, grid)
    if pool_missing:
        print(f"[小池] 缺 {pool_missing}")
    for pname, codes in SMALL_POOLS.items():
        sub = [c for c in codes if c in pool_cs]
        missing = [c for c in codes if c not in pool_cs]
        if missing:
            print(f"[小池] {pname}: 缺 {missing}，跳过")
            continue
        csm = {c: pool_cs[c] for c in sub}
        clm = {c: pool_cl[c] for c in sub}
        for unit in (0.001, 0.005, 0.02):
            r = run_flex_dca(csm, clm, grid, d_ret, bm, unit=unit, cadence="M")
            key = f"{pname}｜unit={unit*100:.1f}%/月"
            out["small_pools"][key] = r
            print(f"{key:<44} 年化 {r['cagr']*100:6.2f}%  回撤 {r['mdd']*100:6.1f}%  "
                  f"股票均/峰 {r['eq_avg']*100:5.1f}/{r['eq_max']*100:5.1f}%  首月末 {r['eq_first_month']*100:5.1f}%  "
                  f"持仓只数 均/最大 {r['hold_avg']:4.1f}/{r['hold_max']:2d}  买入月 {r['buy_months']:3d}  "
                  f"债最低 {r['bond_min']*100:5.1f}%")
    print(f"[100只全池诊断] 各 unit 持仓只数 均/最大 / 首月末股票占比：")
    for k, r in out["rows"].items():
        if "unit=" in k and "周" not in k:
            print(f"  {k:<14} 持仓 {r['hold_avg']:4.1f}/{r['hold_max']:3d}  首月末 {r['eq_first_month']*100:5.1f}%  买入月 {r['buy_months']}")
    out["runtime_s"] = round(time.time() - t0, 1)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"[完成] {time.time() - t0:.0f}s → {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
