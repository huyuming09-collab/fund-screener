#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""弹药预算规则大范围扫参（研究稿，不接生产）——回应「再多测几组方案 / 别的参数设置」。

在 docs/51 §7.3 的「目标股仓缺口法 T」之外，再测：
1) T 的参数：补完月数 K、基线 a、斜率 b、上下限 lo/hi、单月封顶 cap；
2) 新家族「目标弹药法 AT」：月初目标弹药占比 = clip(c − d×m̄, lo, hi)，
   当月预算 = max(0, 当前可用弹药 − 目标弹药) ÷ K —— 与 T 对偶，用弹药余量定节奏；
3) 新家族「门槛深度联动 HD」：当月预算 = c×total0×max(0, m̄−offset)^power，
   offset>0 = 不够便宜就不投，避免浅回撤阶段就把弹药花掉。

口径与 docs/51 完全一致：N=6、100 个随机组合（主样本复刻 seed=20261228 的 pools6）、
每周一份 0.5%/月×到档倍数、月预算月初定/当月花完即停/不结转、不补弹、floor=10%、
wD=20%、8 个沪深300 回撤≥20% 的阶段底。

用法：
  .venv\\Scripts\\python.exe scripts/flex_ammo_budget_sweep_probe.py --mode main
  .venv\\Scripts\\python.exe scripts/flex_ammo_budget_sweep_probe.py --mode robust --names T_35_08_K4,AT_70_08_K4
输出：
  main   -> docs/flex_ammo_budget_sweep_probe_result.json
  robust -> docs/flex_ammo_budget_sweep_robust_result.json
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
import flex_ammo_ammo_cash_backtest as bt  # noqa: E402

MAIN_SEED = 20261228


def _t(a=0.35, b=0.08, lo=0.30, hi=0.70, K=4):
    return dict(target_eq=(a, b, lo, hi), target_close_months=K)


# 名称 -> run_ammo_cash 关键字参数
CASES = {
    # ---- 对照（上一轮结论）----
    "F_1/18": dict(ammo_fraction=1 / 18),
    "T_35_08_K4": _t(),
    "T_40_08_K4": _t(a=0.40),
    # ---- T 参数：补完月数 K ----
    "T_K2": _t(K=2), "T_K3": _t(K=3), "T_K6": _t(K=6), "T_K8": _t(K=8), "T_K12": _t(K=12),
    # ---- T 参数：基线 a / 斜率 b ----
    "T_a30": _t(a=0.30), "T_a45": _t(a=0.45),
    "T_b05": _t(b=0.05), "T_b10": _t(b=0.10), "T_b12": _t(b=0.12),
    # ---- T 参数：上下限 lo / hi ----
    "T_lo20": _t(lo=0.20), "T_hi60": _t(hi=0.60), "T_lo35hi80": _t(lo=0.35, hi=0.80),
    # ---- T + 单月封顶 cap（占初始总资产）----
    "T_cap5": dict(_t(), monthly_budget_cap=0.05),
    "T_cap8": dict(_t(), monthly_budget_cap=0.08),
    # ---- 目标弹药法 AT：(c, d, lo, hi), K；c 取初始可用弹药占比 0.70 ----
    "AT_70_06_K4": dict(target_ammo=(0.70, 0.06, 0.10, 0.70), target_ammo_close_months=4),
    "AT_70_08_K4": dict(target_ammo=(0.70, 0.08, 0.10, 0.70), target_ammo_close_months=4),
    "AT_70_10_K4": dict(target_ammo=(0.70, 0.10, 0.10, 0.70), target_ammo_close_months=4),
    "AT_70_15_K4": dict(target_ammo=(0.70, 0.15, 0.10, 0.70), target_ammo_close_months=4),
    "AT_70_10_K2": dict(target_ammo=(0.70, 0.10, 0.10, 0.70), target_ammo_close_months=2),
    "AT_70_10_K6": dict(target_ammo=(0.70, 0.10, 0.10, 0.70), target_ammo_close_months=6),
    "AT_60_10_K4": dict(target_ammo=(0.60, 0.10, 0.10, 0.70), target_ammo_close_months=4),
    # ---- 门槛深度联动 HD：depth_budget × total0 × max(0, mbar − offset)^power ----
    "HD_08_05": dict(depth_budget=0.008, depth_budget_offset=0.5),
    "HD_10_05": dict(depth_budget=0.010, depth_budget_offset=0.5),
    "HD_12_05": dict(depth_budget=0.012, depth_budget_offset=0.5),
    "HD_15_05": dict(depth_budget=0.015, depth_budget_offset=0.5),
    "HD_10_10": dict(depth_budget=0.010, depth_budget_offset=1.0),
    "HD_15_10": dict(depth_budget=0.015, depth_budget_offset=1.0),
    "HD_15_15": dict(depth_budget=0.015, depth_budget_offset=1.5),
    "HD_10_05_g15": dict(depth_budget=0.010, depth_budget_offset=0.5, depth_power=1.5),
    # ---- 第二批：跟着第一批的结果收紧 ----
    # T：K 中段与封顶/上限组合
    "T_K5": _t(K=5),
    "T_cap4": dict(_t(), monthly_budget_cap=0.04),
    "T_cap6": dict(_t(), monthly_budget_cap=0.06),
    "T_K6_cap5": dict(_t(K=6), monthly_budget_cap=0.05),
    "T_hi60_cap5": dict(_t(hi=0.60), monthly_budget_cap=0.05),
    # AT：c 下调（高位也敢花）、斜率 d 加大，让弹药别留太多
    "AT_50_10_K4": dict(target_ammo=(0.50, 0.10, 0.10, 0.70), target_ammo_close_months=4),
    "AT_55_10_K4": dict(target_ammo=(0.55, 0.10, 0.10, 0.70), target_ammo_close_months=4),
    "AT_50_15_K4": dict(target_ammo=(0.50, 0.15, 0.10, 0.70), target_ammo_close_months=4),
    "AT_55_15_K4": dict(target_ammo=(0.55, 0.15, 0.10, 0.70), target_ammo_close_months=4),
    "AT_45_15_K4": dict(target_ammo=(0.45, 0.15, 0.10, 0.70), target_ammo_close_months=4),
    "AT_55_10_K2": dict(target_ammo=(0.55, 0.10, 0.10, 0.70), target_ammo_close_months=2),
    "AT_50_10_K2": dict(target_ammo=(0.50, 0.10, 0.10, 0.70), target_ammo_close_months=2),
    "AT_55_15_K2": dict(target_ammo=(0.55, 0.15, 0.10, 0.70), target_ammo_close_months=2),
    # HD：加大 c 或幂次，看能否在「底不干」的同时不剩太多
    "HD_12_05_g15": dict(depth_budget=0.012, depth_budget_offset=0.5, depth_power=1.5),
    "HD_15_05_g15": dict(depth_budget=0.015, depth_budget_offset=0.5, depth_power=1.5),
    "HD_20_05_g15": dict(depth_budget=0.020, depth_budget_offset=0.5, depth_power=1.5),
    "HD_15_05_g2": dict(depth_budget=0.015, depth_budget_offset=0.5, depth_power=2.0),
    "HD_20_05_g2": dict(depth_budget=0.020, depth_budget_offset=0.5, depth_power=2.0),
    "HD_15_10_g15": dict(depth_budget=0.015, depth_budget_offset=1.0, depth_power=1.5),
    "HD_20_10_g15": dict(depth_budget=0.020, depth_budget_offset=1.0, depth_power=1.5),
}


def summarize(rows, stat_list, nt):
    g = lambda k: np.array([x[k] for x in rows], float)  # noqa: E731
    per = [float(np.median([s[j]["ammo_at_trough"] for s in stat_list])) for j in range(nt)]
    return {
        "cagr_med": float(np.median(g("cagr"))), "mdd_med": float(np.median(g("mdd"))),
        "cagr_q": [float(np.percentile(g("cagr"), q)) for q in (25, 75)],
        "mdd_q": [float(np.percentile(g("mdd"), q)) for q in (25, 75)],
        "eq_avg_med": float(np.median(g("eq"))), "ammo_avg_med": float(np.median(g("ammo"))),
        "early_mean": float(g("early").mean()), "dry_mean": float(g("dry").mean()),
        "bigleft_mean": float(g("bigleft").mean()),
        "trough_ammo_med": float(np.median(g("trough_med"))),
        "zero_budget_share_med": float(np.median(g("zero"))),
        "budget_avg_med": float(np.median(g("budget_avg"))),
        "n_buy_med": float(np.median(g("nbuy"))), "turnover_med": float(np.median(g("turnover"))),
        "per_trough_ammo_med": per,
        "per_trough_early_mean": [float(np.mean([s[j]["early_dry"] for s in stat_list])) for j in range(nt)],
        "per_trough_dry_mean": [float(np.mean([s[j]["dry_at_trough"] for s in stat_list])) for j in range(nt)],
        "per_trough_bigleft_mean": [float(np.mean([s[j]["big_left"] for s in stat_list])) for j in range(nt)],
    }


def print_row(label, res, t0):
    print(f"{label:<14} cagr {res['cagr_med']*100:5.2f}% mdd {res['mdd_med']*100:6.1f}% eq {res['eq_avg_med']*100:5.1f}% | "
          f"早干 {res['early_mean']*100:3.0f}% 底干 {res['dry_mean']*100:3.0f}% 底剩 {res['bigleft_mean']*100:3.0f}% "
          f"底中位 {res['trough_ammo_med']*100:5.1f}% 空月 {res['zero_budget_share_med']*100:3.0f}% | 底弹药 "
          + " ".join("%2.0f" % (x * 100) for x in res["per_trough_ammo_med"])
          + f" ({time.time()-t0:.0f}s)", flush=True)


def make_pools(codes, N, rng):
    """从同一个 rng 连续抽 100 个互不重复的组合（复刻上一轮 probe 的抽样顺序）。"""
    seen, pools = set(), []
    while len(pools) < 100:
        p = tuple(sorted(rng.sample(codes, N)))
        if p in seen:
            continue
        seen.add(p)
        pools.append(p)
    return pools


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("main", "robust"), default="main")
    ap.add_argument("--names", default="", help="逗号分隔的配置名；main 默认全部，robust 必须给")
    ap.add_argument("--seeds", default="7,20270101")
    ap.add_argument("--ns", default="4,6,8")
    a = ap.parse_args()
    t0 = time.time()
    grid = pd.date_range(bt.fx.START, bt.fx.END, freq="W-FRI")
    bond = bt.pro.bond_weekly_return_net()
    d_ret, _, _ = bt.fx.load_d_ret()
    cs, cl, labels, dropped, drop_nan = bt.mi.load_universe(grid)
    codes = sorted(cs)
    troughs = bt.anchor_troughs(grid, cl, "SH000300")
    nt = len(troughs)
    print(f"universe n={len(codes)}; {grid[0].date()}~{grid[-1].date()} {len(grid)}周; troughs {nt}; load {time.time()-t0:.0f}s", flush=True)

    def run(pool, N, kw):
        r = bt.run_ammo_cash({c: cs[c] for c in pool}, {c: cl[c] for c in pool}, grid, d_ret, bond,
                             N=6, monthly_add=0.0, floor=0.10, **kw)
        stats = bt.bottom_stats(r["_ammo"], troughs)
        budgets = np.asarray(r["_budgets"], float)
        nav = np.asarray(r["_nav"], float)
        dd = nav / np.maximum.accumulate(nav) - 1.0
        ti = int(np.argmin(dd))
        ar = np.asarray(r["_ammo"], float)
        ye = pd.Series(ar, index=grid).groupby(grid.year).last()
        row = dict(cagr=r["cagr"], mdd=r["mdd"], eq=r["eq_avg"], ammo=r["ammo_avg"],
                   nbuy=r["n_buy"], turnover=r["turnover_x"],
                   early=float(np.mean([s["early_dry"] for s in stats])),
                   dry=float(np.mean([s["dry_at_trough"] for s in stats])),
                   bigleft=float(np.mean([s["big_left"] for s in stats])),
                   trough_med=float(np.median([s["ammo_at_trough"] for s in stats])),
                   zero=float(np.mean(budgets <= 1e-9)) if budgets.size else float("nan"),
                   budget_avg=float(np.nanmean(budgets)) / 100.0 if budgets.size else float("nan"),
                   mdd_year=int(grid[ti].year),
                   yearend={str(int(y)): float(v) for y, v in ye.items()})
        return row, stats

    if a.mode == "main":
        names = [x for x in a.names.split(",") if x] or list(CASES)
        out = {"meta": {"window": [str(grid[0].date()), str(grid[-1].date())], "weeks": int(len(grid)),
                        "n_pools": 100, "N": 6, "monthly_add": 0.0, "floor": 0.10,
                        "seed": MAIN_SEED, "troughs": [str(grid[ti].date()) for ti, _, _ in troughs]},
               "main": {}}
        # 主样本抽样顺序：同一个 rng 先抽 N=4 的 100 个（与上一轮一致），再抽 N=6
        rng_main = random.Random(MAIN_SEED)
        _ = make_pools(codes, 4, rng_main)
        pools = make_pools(codes, 6, rng_main)
        for name in names:
            kw = CASES[name]
            t1 = time.time()
            rows, stat_list, ye = [], [], []
            for pool in pools:
                row, stats = run(pool, 6, kw)
                ye.append(row.pop("yearend"))
                rows.append(row)
                stat_list.append(stats)
            res = summarize(rows, stat_list, nt)
            res["yearend_med"] = {k: float(np.median([y[k] for y in ye])) for k in ye[0]}
            res["mdd_year_counts"] = {str(y): int(sum(1 for x in rows if x["mdd_year"] == y))
                                      for y in sorted(set(x["mdd_year"] for x in rows))}
            out["main"][name] = res
            print_row(name, res, t1)
        out["elapsed_s"] = round(time.time() - t0, 1)
        op = ROOT / "docs" / "flex_ammo_budget_sweep_probe_result.json"
        if a.names and op.exists():
            old = json.loads(op.read_text(encoding="utf-8"))
            if "main" in old:
                old["main"].update(out["main"])
                old["elapsed_s"] = out["elapsed_s"]
                out = old
        op.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        print("wrote", op, f"({out['elapsed_s']}s)")
    else:
        names = [x for x in a.names.split(",") if x]
        if not names:
            raise SystemExit("robust requires --names")
        seeds = [int(x) for x in a.seeds.split(",")]
        ns = [int(x) for x in a.ns.split(",")]
        out = {"meta": {"window": [str(grid[0].date()), str(grid[-1].date())], "weeks": int(len(grid)),
                        "n_pools": 100, "monthly_add": 0.0, "floor": 0.10, "seeds": seeds, "ns": ns,
                        "troughs": [str(grid[ti].date()) for ti, _, _ in troughs]},
               "robustness": {}}
        for seed in seeds:
            for N in ns:
                pools = make_pools(codes, N, random.Random(seed * 1000 + N))
                for name in names:
                    kw = CASES[name]
                    t1 = time.time()
                    rows, stat_list = [], []
                    for pool in pools:
                        row, stats = run(pool, N, kw)
                        row.pop("yearend")
                        rows.append(row)
                        stat_list.append(stats)
                    res = summarize(rows, stat_list, nt)
                    key = f"seed{seed}_N{N}"
                    out["robustness"].setdefault(key, {})[name] = res
                    print_row(f"{key}|{name}", res, t1)
                    outp = ROOT / "docs" / "flex_ammo_budget_sweep_robust_result.json"
                    outp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        out["elapsed_s"] = round(time.time() - t0, 1)
        op = ROOT / "docs" / "flex_ammo_budget_sweep_robust_result.json"
        op.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        print("wrote", op, f"({out['elapsed_s']}s)")


if __name__ == "__main__":
    main()
