#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""按「参与计划的指数只数 N」定每只每份基数的方案回测（研究稿，不接生产）。

用户 2026-12-29 的新规则：
- 每只指数仍按 p 分位买 1/2/3/5 份（档位不变）；
- 每只的「1 份基数」由当前参与计划的指数只数 N 决定：N 越多，每只基数越低；
- 总投入 N×基数 不能随 N 线性增长（需次线性，甚至恒定）。

本探针对 N∈{3,4,5,6,7,8} 各抽 100 个随机组合，比较几种基数刻度：
- A_0.5      : 每只固定 0.5%/月（现状；总基数 = N×0.5%，线性）
- C15        : 总基数恒定 1.5%/月 → 每只 1.5%/N
- C20        : 总基数恒定 2.0%/月 → 每只 2.0%/N
- SQ         : 每只 0.5%×sqrt(3/N)（总基数 = 1.5%×sqrt(N/3)，次线性）
- P075       : 每只 0.5%×(3/N)^0.75（弱次线性）
其余回测口径与 docs/51 一致：80% 弹药(债券) / 20% 红利低波、floor=10%、
p≥80 六周定卖、成本 0.3%、无补弹（monthly_add=0）。

用法：.venv\\Scripts\\python.exe scripts\\flex_ammo_count_base_probe.py [--ns 3,4,5,6,7,8] [--pools 100] [--cases A_0.5,C15,SQ]
输出：docs/flex_ammo_count_base_probe_result.json
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import flex_ammo_ammo_cash_backtest as bt  # noqa: E402

MAIN_SEED = 20261228
NS = (3, 4, 5, 6, 7, 8)


def base_unit_frac(name, n):
    """每只每份的月基数（占 A0 的比例）。"""
    if name == "A_0.5":
        return 0.005
    if name == "C15":
        return 0.015 / n
    if name == "C20":
        return 0.020 / n
    if name == "SQ":
        return 0.005 * math.sqrt(3.0 / n)
    if name == "SQ40":
        # 总基数 = 0.4%×sqrt(N)，每只每份 = 0.4%/sqrt(N)：严格次线性增长
        return 0.004 / math.sqrt(n)
    if name == "SQ50":
        # 总基数 = 0.5%×sqrt(N)，每只每份 = 0.5%/sqrt(N)
        return 0.005 / math.sqrt(n)
    if name == "SQ30":
        return 0.003 / math.sqrt(n)
    if name == "SQ35":
        return 0.0035 / math.sqrt(n)
    if name == "P075":
        return 0.005 * (3.0 / n) ** 0.75
    if name == "F125":
        return 0.0125 / n
    if name == "F10":
        return 0.010 / n
    if name == "F075":
        return 0.0075 / n
    if name == "F05":
        return 0.005 / n
    raise KeyError(name)


CASES = ("A_0.5", "C15", "C20", "SQ", "SQ40", "SQ50", "P075", "F125", "F10", "F075", "F05")


def summarize(rows, stat_list, nt):
    g = lambda k: np.array([x[k] for x in rows], float)  # noqa: E731
    per = [float(np.median([s[j]["ammo_at_trough"] for s in stat_list])) for j in range(nt)]
    per_early = [float(np.mean([s[j]["early_dry"] for s in stat_list])) for j in range(nt)]
    per_bl = [float(np.mean([s[j]["big_left"] for s in stat_list])) for j in range(nt)]
    per_dry = [float(np.mean([s[j]["dry_at_trough"] for s in stat_list])) for j in range(nt)]
    return {
        "cagr_med": float(np.median(g("cagr"))), "mdd_med": float(np.median(g("mdd"))),
        "cagr_q": [float(np.percentile(g("cagr"), q)) for q in (25, 75)],
        "mdd_q": [float(np.percentile(g("mdd"), q)) for q in (25, 75)],
        "eq_avg_med": float(np.median(g("eq"))), "ammo_avg_med": float(np.median(g("ammo"))),
        "early_mean": float(g("early").mean()), "dry_mean": float(g("dry").mean()),
        "bigleft_mean": float(g("bigleft").mean()),
        "trough_ammo_med": float(np.median(g("trough_med"))),
        "n_buy_med": float(np.median(g("nbuy"))), "turnover_med": float(np.median(g("turnover"))),
        "per_trough_ammo_med": per, "per_trough_early": per_early,
        "per_trough_bigleft": per_bl, "per_trough_dry": per_dry,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ns", default=",".join(map(str, NS)))
    ap.add_argument("--pools", type=int, default=100)
    ap.add_argument("--cases", default=",".join(CASES))
    ap.add_argument("--out", default=str(ROOT / "docs" / "flex_ammo_count_base_probe_result.json"))
    ap.add_argument("--robust", action="store_true")
    ap.add_argument("--floor", type=float, default=0.10)
    args = ap.parse_args()
    ns = [int(x) for x in args.ns.split(",")]
    case_names = [x for x in args.cases.split(",") if x]
    t0 = time.time()

    grid = pd.date_range(bt.fx.START, bt.fx.END, freq="W-FRI")
    bond = bt.pro.bond_weekly_return_net()
    d_ret, _, _ = bt.fx.load_d_ret()
    cs, cl, labels, dropped, drop_nan = bt.mi.load_universe(grid)
    codes = sorted(cs)
    troughs = bt.anchor_troughs(grid, cl, "SH000300")
    nt = len(troughs)
    td = [str(grid[ti].date()) for ti, _, _ in troughs]

    def make_pools(N, r):
        seen, pools = set(), []
        while len(pools) < args.pools:
            p = tuple(sorted(r.sample(codes, N)))
            if p in seen:
                continue
            seen.add(p)
            pools.append(p)
        return pools

    def run(pool, N, base_frac):
        unit = base_frac * 12.0 / 52.0
        # 内核的 N 参数是「高估定卖分几周卖完」，不是计划指数只数；固定 6 周。
        # 计划只数只由 pool 的长度决定（影响参与定投的代码数与每只基数）。
        return bt.run_ammo_cash({c: cs[c] for c in pool}, {c: cl[c] for c in pool}, grid,
                                d_ret, bond, N=bt.N_SELL, unit=unit, monthly_add=0.0, floor=args.floor)

    def eval_case(name, N, pools):
        rows, stat_list = [], []
        for pool in pools:
            r = run(pool, N, base_unit_frac(name, N))
            stats = bt.bottom_stats(r["_ammo"], troughs)
            nav = np.asarray(r["_nav"], float)
            dd = nav / np.maximum.accumulate(nav) - 1.0
            ti = int(np.argmin(dd))
            rows.append(dict(cagr=r["cagr"], mdd=r["mdd"], eq=r["eq_avg"], ammo=r["ammo_avg"],
                             nbuy=r["n_buy"], turnover=r["turnover_x"],
                             early=float(np.mean([s["early_dry"] for s in stats])),
                             dry=float(np.mean([s["dry_at_trough"] for s in stats])),
                             bigleft=float(np.mean([s["big_left"] for s in stats])),
                             trough_med=float(np.median([s["ammo_at_trough"] for s in stats])),
                             mdd_year=int(grid[ti].year)))
            stat_list.append(stats)
        res = summarize(rows, stat_list, nt)
        res["base_monthly_frac"] = base_unit_frac(name, N)
        res["total_base_if_all_tier1"] = N * base_unit_frac(name, N)
        res["total_if_all_tier5"] = 5.0 * N * base_unit_frac(name, N)
        return res

    out = {"meta": {"window": [str(grid[0].date()), str(grid[-1].date())], "weeks": int(len(grid)),
                    "n_pools": args.pools, "monthly_add": 0.0, "floor": args.floor,
                    "seed": MAIN_SEED, "troughs": td,
                    "cases": list(case_names), "ns": ns}, "main": {}}
    print(f"== N={ns} pools={args.pools} cases={case_names} ==", flush=True)
    for N in ns:
        pools = make_pools(N, random.Random(MAIN_SEED + 1000 * N))
        for name in case_names:
            t1 = time.time()
            res = eval_case(name, N, pools)
            out["main"].setdefault(name, {})[str(N)] = res
            print(f"{name:<6} N={N} B={res['base_monthly_frac']*100:4.2f}%/只 总基数={res['total_base_if_all_tier1']*100:4.2f}% "
                  f"cagr {res['cagr_med']*100:5.2f}% mdd {res['mdd_med']*100:6.1f}% eq {res['eq_avg_med']*100:5.1f}% "
                  f"| 早干 {res['early_mean']*100:3.0f}% 底干 {res['dry_mean']*100:3.0f}% 底剩 {res['bigleft_mean']*100:3.0f}% "
                  f"底中位 {res['trough_ammo_med']*100:5.1f}% 均弹药 {res['ammo_avg_med']*100:4.1f}% ({time.time()-t1:.0f}s)",
                  flush=True)

    if args.robust:
        out["robust"] = {}
        for seed in (7, 20270101):
            for N in (3, 6, 8):
                pools = make_pools(N, random.Random(seed * 1000 + N))
                for name in case_names:
                    res = eval_case(name, N, pools)
                    out["robust"].setdefault(f"seed{seed}_N{N}", {})[name] = res
                    print(f"rob seed{seed} N={N} {name:<6} cagr {res['cagr_med']*100:5.2f}% mdd {res['mdd_med']*100:6.1f}% "
                          f"| 早干 {res['early_mean']*100:3.0f}% 底干 {res['dry_mean']*100:3.0f}% 底剩 {res['bigleft_mean']*100:3.0f}% "
                          f"底中位 {res['trough_ammo_med']*100:5.1f}%", flush=True)

    out["elapsed_s"] = round(time.time() - t0, 1)
    op = Path(args.out)
    op.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("wrote", op, f"({out['elapsed_s']}s)")


if __name__ == "__main__":
    main()
