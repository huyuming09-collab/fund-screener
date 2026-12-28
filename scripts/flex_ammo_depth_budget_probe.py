#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""深度分档预算快测（研究稿，不接生产）：回应「越低点应该买得越多，怎么会越买越少」。

两种「越低越多」的预算设计（都按各指数自己的估值分位 p 分档）：
- 深度钱包 depth_wallets：初始可用弹药按 4 档 [15,20) / [10,15) / [5,10) / <5 分账，
  每只只从自己所在档的钱包扣；可选 wallet_borrow 允许深档借用浅档剩余。
- 每只累计阶梯 ladder：每只指数自己的累计买入上限按所在档递增（占初始总资产）。
同时跑 A（每只各 0.5%×档位倍数）、F_1/18（余额/18）做对照；N=6，100 个随机组合，不补弹。

用法：.venv\\Scripts\\python.exe scripts\\flex_ammo_depth_budget_probe.py
输出：docs/flex_ammo_depth_budget_probe_result.json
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


def main():
    t0 = time.time()
    grid = pd.date_range(bt.fx.START, bt.fx.END, freq="W-FRI")
    bond = bt.pro.bond_weekly_return_net()
    d_ret, _, _ = bt.fx.load_d_ret()
    cs, cl, labels, dropped, drop_nan = bt.mi.load_universe(grid)
    codes = sorted(cs)
    troughs = bt.anchor_troughs(grid, cl, "SH000300")
    rng = random.Random(20261228)

    def make_pools(N):
        seen, pools = set(), []
        while len(pools) < 100:
            p = tuple(sorted(rng.sample(codes, N)))
            if p in seen:
                continue
            seen.add(p)
            pools.append(p)
        return pools

    make_pools(4)
    pools6 = make_pools(6)
    B = bt.BASE_UNIT
    cases = {
        "A 每只各0.5%": dict(unit=B),
        "F_1/18": dict(unit=B, ammo_fraction=1 / 18),
        "W1 钱包10/20/30/40": dict(unit=B, depth_wallets=[0.10, 0.20, 0.30, 0.40]),
        "W5 钱包10/20/30/40+借浅档": dict(unit=B, depth_wallets=[0.10, 0.20, 0.30, 0.40], wallet_borrow=True),
        "L1 阶梯1/3/6/10%": dict(unit=B, ladder=[0.010, 0.030, 0.060, 0.100]),
        "L2 阶梯0.6/1.8/4/9%": dict(unit=B, ladder=[0.006, 0.018, 0.040, 0.090]),
        "L3 阶梯1.5/4/7/12%": dict(unit=B, ladder=[0.015, 0.040, 0.070, 0.120]),
        "L4 阶梯0.5/2/5/12%": dict(unit=B, ladder=[0.005, 0.020, 0.050, 0.120]),
    }
    out = {"window": {"start": str(grid[0].date()), "end": str(grid[-1].date()), "weeks": int(len(grid))},
           "n_pools": len(pools6), "N": 6, "monthly_add": 0.0, "seed": 20261228,
           "troughs": [str(grid[ti].date()) for ti, _, _ in troughs], "results": {}}
    for name, kw in cases.items():
        t1 = time.time()
        rows, stat_list = [], []
        for pool in pools6:
            r = bt.run_ammo_cash({c: cs[c] for c in pool}, {c: cl[c] for c in pool}, grid, d_ret, bond,
                                 N=6, monthly_add=0.0, floor=0.1, **kw)
            stats = bt.bottom_stats(r["_ammo"], troughs)
            stat_list.append(stats)
            rows.append(dict(
                cagr=r["cagr"], mdd=r["mdd"], eq=r["eq_avg"], ammo=r["ammo_avg"],
                early=float(np.mean([s["early_dry"] for s in stats])),
                dry=float(np.mean([s["dry_at_trough"] for s in stats])),
                bigleft=float(np.mean([s["big_left"] for s in stats])),
                trough_med=float(np.median([s["ammo_at_trough"] for s in stats])),
                nbuy=r["n_buy"], turnover=r["turnover_x"]))
        g = lambda k: np.array([x[k] for x in rows], float)  # noqa: E731
        per = [float(np.median([s[j]["ammo_at_trough"] for s in stat_list])) for j in range(len(troughs))]
        res = {"cagr_med": float(np.median(g("cagr"))), "mdd_med": float(np.median(g("mdd"))),
               "eq_avg_med": float(np.median(g("eq"))), "ammo_avg_med": float(np.median(g("ammo"))),
               "early_mean": float(g("early").mean()), "dry_mean": float(g("dry").mean()),
               "bigleft_mean": float(g("bigleft").mean()), "trough_ammo_med": float(np.median(g("trough_med"))),
               "n_buy_med": float(np.median(g("nbuy"))), "turnover_med": float(np.median(g("turnover"))),
               "per_trough_ammo_med": {str(grid[troughs[j][0]].date()): per[j] for j in range(len(troughs))}}
        out["results"][name] = res
        print(f"{name:<26} cagr {res['cagr_med']*100:5.2f}% mdd {res['mdd_med']*100:6.1f}% "
              f"eq {res['eq_avg_med']*100:5.1f}% | 早干 {res['early_mean']*100:3.0f}% 底剩≥30% {res['bigleft_mean']*100:3.0f}% "
              f"底弹药中位 {res['trough_ammo_med']*100:5.1f}% ({time.time()-t1:.0f}s)", flush=True)
    out["elapsed_s"] = round(time.time() - t0, 1)
    outpath = ROOT / "docs" / "flex_ammo_depth_budget_probe_result.json"
    outpath.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("wrote", outpath, f"({out['elapsed_s']}s)")


if __name__ == "__main__":
    main()
