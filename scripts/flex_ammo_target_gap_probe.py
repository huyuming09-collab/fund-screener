#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""目标股仓缺口法（研究稿，不接生产）——回应「F_1/18 还是不好，优化」。

规则（每月第一周定当月预算，当月花完即停、跨月不结转）：
  月初 m̄ = 当期各指数到档倍数 m_i 的均值（m_i = 0/1/2/3/5，对应 p 落入 <20 的四个买入档）
  目标股仓 T = clip(a + b × m̄, lo, hi)         # 占总资产比例
  当月预算   = max(0, T × 总资产 − 当前股仓市值) ÷ K
越低 → m̄ 越高 → T 越高，且持仓市值随下跌缩水 → 缺口越大 → 当月可投越多（越低越多）。
月预算由「仓位缺口」决定，而不是「余额/18」按余额比例递减；补完缺口自然减速。
其余规则全部沿用 docs/46 / docs/51 回测口径：N=6 只、每只每周一份 0.5%/月×倍数、
p≤20/15/10/5 买到档、p≥80 定卖、wD=20% 防守、floor=10%、不补弹、100 个随机组合、8 个沪深300 回撤底。

用法：.venv\\Scripts\\python.exe scripts\\flex_ammo_target_gap_probe.py
输出：docs/flex_ammo_target_gap_probe_result.json（主样本 + 跨种子/池大小稳健性）
"""
from __future__ import annotations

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
import flex_ammo_ammo_cash_backtest as bt  # noqa: E402

MAIN_SEED = 20261228
CASES = {
    "A": dict(),
    "F_1/18": dict(ammo_fraction=1 / 18),
    "T_35_08_K4": dict(target_eq=(0.35, 0.08, 0.30, 0.70), target_close_months=4),
    "T_40_08_K4": dict(target_eq=(0.40, 0.08, 0.30, 0.70), target_close_months=4),
}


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
    t0 = time.time()
    grid = pd.date_range(bt.fx.START, bt.fx.END, freq="W-FRI")
    bond = bt.pro.bond_weekly_return_net()
    d_ret, _, _ = bt.fx.load_d_ret()
    cs, cl, labels, dropped, drop_nan = bt.mi.load_universe(grid)
    codes = sorted(cs)
    troughs = bt.anchor_troughs(grid, cl, "SH000300")
    nt = len(troughs)
    td = [str(grid[ti].date()) for ti, _, _ in troughs]

    rng = random.Random(MAIN_SEED)

    def make_pools(N, r):
        seen, pools = set(), []
        while len(pools) < 100:
            p = tuple(sorted(r.sample(codes, N)))
            if p in seen:
                continue
            seen.add(p)
            pools.append(p)
        return pools

    make_pools(4, rng)
    pools6 = make_pools(6, rng)

    def run(pool, N, kw):
        r = bt.run_ammo_cash({c: cs[c] for c in pool}, {c: cl[c] for c in pool}, grid, d_ret, bond,
                             N=N, monthly_add=0.0, floor=0.10, **kw)
        stats = bt.bottom_stats(r["_ammo"], troughs)
        nav = np.asarray(r["_nav"], float)
        dd = nav / np.maximum.accumulate(nav) - 1.0
        ti = int(np.argmin(dd))
        a = pd.Series(np.asarray(r["_ammo"], float), index=grid)
        ye = a.groupby(grid.year).last()
        row = dict(cagr=r["cagr"], mdd=r["mdd"], eq=r["eq_avg"], ammo=r["ammo_avg"],
                   nbuy=r["n_buy"], turnover=r["turnover_x"],
                   early=float(np.mean([s["early_dry"] for s in stats])),
                   dry=float(np.mean([s["dry_at_trough"] for s in stats])),
                   bigleft=float(np.mean([s["big_left"] for s in stats])),
                   trough_med=float(np.median([s["ammo_at_trough"] for s in stats])),
                   mdd_year=int(grid[ti].year),
                   yearend={str(int(y)): float(v) for y, v in ye.items()})
        return row, stats

    out = {"meta": {"window": [str(grid[0].date()), str(grid[-1].date())], "weeks": int(len(grid)),
                    "n_pools": 100, "N": 6, "monthly_add": 0.0, "floor": 0.10,
                    "seed": MAIN_SEED, "troughs": td},
           "main": {}, "robustness": {}}

    print("== main: 100 pools, N=6, seed 20261228 ==", flush=True)
    for name, kw in CASES.items():
        t1 = time.time()
        rows, stat_list, ye = [], [], []
        for pool in pools6:
            row, stats = run(pool, 6, kw)
            ye.append(row.pop("yearend"))
            rows.append(row)
            stat_list.append(stats)
        res = summarize(rows, stat_list, nt)
        res["yearend_med"] = {k: float(np.median([y[k] for y in ye])) for k in ye[0]}
        res["mdd_year_counts"] = {str(y): int(sum(1 for x in rows if x["mdd_year"] == y))
                                  for y in sorted(set(x["mdd_year"] for x in rows))}
        out["main"][name] = res
        print(f"{name:<12} cagr {res['cagr_med']*100:5.2f}% mdd {res['mdd_med']*100:6.1f}% eq {res['eq_avg_med']*100:5.1f}% | "
              f"早干 {res['early_mean']*100:3.0f}% 底干 {res['dry_mean']*100:3.0f}% 底剩 {res['bigleft_mean']*100:3.0f}% "
              f"底中位 {res['trough_ammo_med']*100:5.1f}% | 底弹药 {' '.join('%2.0f' % (x * 100) for x in res['per_trough_ammo_med'])} "
              f"({time.time()-t1:.0f}s)", flush=True)

    print("== robustness: 2 seeds x N in {4,6,8}, 100 pools each ==", flush=True)
    for seed in (7, 20270101):
        for N in (4, 6, 8):
            pools = make_pools(N, random.Random(seed * 1000 + N))
            for name in ("A", "F_1/18", "T_35_08_K4", "T_40_08_K4"):
                rows, stat_list = [], []
                for pool in pools:
                    row, stats = run(pool, N, CASES[name])
                    row.pop("yearend")
                    rows.append(row)
                    stat_list.append(stats)
                res = summarize(rows, stat_list, nt)
                key = f"seed{seed}_N{N}"
                out["robustness"].setdefault(key, {})[name] = res
                print(f"{key:<18} {name:<12} cagr {res['cagr_med']*100:5.2f}% mdd {res['mdd_med']*100:6.1f}% eq {res['eq_avg_med']*100:5.1f}% | "
                      f"早干 {res['early_mean']*100:3.0f}% 底干 {res['dry_mean']*100:3.0f}% 底剩 {res['bigleft_mean']*100:3.0f}% "
                      f"底中位 {res['trough_ammo_med']*100:5.1f}% ({time.time()-t0:.0f}s)", flush=True)

    out["elapsed_s"] = round(time.time() - t0, 1)
    op = ROOT / "docs" / "flex_ammo_target_gap_probe_result.json"
    op.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("wrote", op, f"({out['elapsed_s']}s)")


if __name__ == "__main__":
    main()
