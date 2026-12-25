#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""2–8 只指数随机组合上的规则验证（研究稿，不接生产）。

用户 2026-12-25 口径：
- 「一份 0.5%」是**每只指数各一份**：每只每月 0.5%×初始总资金，周频 = 0.5%×12/52；
  N 只 → 总基准额度 N×0.5%/月。对照变体 B：总预算固定 0.5%/月，N 只平分。
- 定投、定卖均为周频。
- 抽 2–8 只指数组合，测这套规则是否有效。

规则沿用 docs/45 推荐：买入 20/15/10/5 → 1/2/3/5 份；≥80 分 6 周清；
红利低波底仓 20%、债仓地板 10%、每月结余 0.3%×初始总资金进债仓（定死为初始本金的比例）。
对照组：同池同额「每周无脑买 1 份、不卖」。

数据：行业/策略 + 8 只可用宽基（tr 口径，与 V4 一致）。
用法：.venv\\Scripts\\python.exe scripts\\flex_ammo_multi_index.py [--pools 150] [--seed 20261225]
输出：docs/flex_ammo_multi_index_result.json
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
sys.path.insert(0, str(ROOT / "scripts"))

import flex_ammo_dca_backtest as fx
import flex_ammo_monthly_backtest as mono
import industry_valuation_dca_v9 as v9
import portfolio_ratio_optimizer as pro
import strategy_validity_test as svt

BUY = [(5, 5), (10, 3), (15, 2), (20, 1)]
SELL = [(80, 0.0)]
N_SELL = 6
WEEKLY_UNIT = 0.005 * 12.0 / 52.0   # 每只指数每周一份（= 每月 0.5%×初始总资金）
MONTHLY_ADD = 0.003
BROAD = ["SH000852", "SH000001", "CSI000906", "SH000300", "SH000905",
         "SH000010", "SH000016", "SH000903"]


def load_universe(grid):
    """行业/策略 + 可用宽基，tr 口径；剔除任一周收盘缺失的代码。

    sector_universe 返回 (code, name, vstyle, close, pe, pb)；v9.prepare 需要
    (code, name, 类型, vstyle, pe, pb, close)，与 fx.load_small_pool 的映射一致。
    """
    uni, dropped = svt.sector_universe(grid[0], extra_codes=BROAD)
    empty = pd.Series(dtype=float)
    clean = [(x[0], x[1], "行业", x[2], x[4], x[5] if x[5] is not None else empty, x[3])
             for x in uni]
    cs, cl, labels = v9.prepare(clean, grid, "tr")
    keep = [c for c in cs if np.isfinite(cl[c].values).all() and (cl[c].values > 0).all()]
    drop_nan = [c for c in cs if c not in keep]
    return {c: cs[c] for c in keep}, {c: cl[c] for c in keep}, labels, dropped, drop_nan


def q(vals, p):
    return float(np.percentile(np.asarray(vals, dtype=float), p))


def summarize(vals):
    v = np.asarray(vals, dtype=float)
    return {"n": int(len(v)), "median": float(np.median(v)), "mean": float(np.mean(v)),
            "p10": q(v, 10), "p25": q(v, 25), "p75": q(v, 75), "p90": q(v, 90),
            "min": float(np.min(v)), "max": float(np.max(v))}


def run_rule(codes, cs, cl, grid, d_ret, bm, unit):
    return mono.run_flex_monthly(
        {c: cs[c] for c in codes}, {c: cl[c] for c in codes}, grid, d_ret, bm,
        wD=0.20, floor=0.10, buy_tiers=BUY, sell_tiers=SELL, N=N_SELL,
        unit=unit, monthly_add=MONTHLY_ADD, cadence="W")


def run_bench(codes, cs, cl, grid, d_ret, bm, unit):
    """同池、同份额、同新钱：每周无脑买 1 份、不卖（只在 70% 硬上限处被动减持）。"""
    return mono.run_flex_monthly(
        {c: cs[c] for c in codes}, {c: cl[c] for c in codes}, grid, d_ret, bm,
        wD=0.20, floor=0.10, buy_tiers=[(100, 1.0)], sell_tiers=[], N=N_SELL,
        unit=unit, monthly_add=MONTHLY_ADD, cadence="W")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pools", type=int, default=150, help="每个 N 抽多少个组合")
    ap.add_argument("--seed", type=int, default=20261225)
    ap.add_argument("--out", default=str(ROOT / "docs" / "flex_ammo_multi_index_result.json"))
    a = ap.parse_args()
    t0 = time.time()
    grid = pd.date_range(fx.START, fx.END, freq="W-FRI")
    bm = pro.bond_weekly_return_net()
    d_ret, d_src, d_start = fx.load_d_ret()
    cs, cl, labels, dropped, drop_nan = load_universe(grid)
    codes = sorted(cs)
    print(f"universe n={len(codes)} (drop_nan={len(drop_nan)}); {grid[0].date()}~{grid[-1].date()} {len(grid)}周")

    rng = random.Random(a.seed)
    out = {"window": {"start": str(grid[0].date()), "end": str(grid[-1].date()), "weeks": int(len(grid))},
           "universe": {"n": len(codes), "codes": codes,
                        "labels": {c: str(labels.get(c, "")) for c in codes},
                        "dropped_nan": drop_nan,
                        "dropped": [[d[0], d[1], d[2]] for d in dropped]},
           "params": {"buy_tiers": BUY, "sell_tiers": SELL, "N_sell": N_SELL,
                      "weekly_unit_per_index": WEEKLY_UNIT, "monthly_add": MONTHLY_ADD,
                      "wD": 0.20, "floor": 0.10, "cost_buy_sell": 0.003,
                      "fee_stock": 0.005, "cadence": "W", "d_src": d_src},
           "seed": a.seed, "pools_per_N": a.pools, "results": {}, "details": {}}

    for variant, div in (("A_per_index", 1.0), ("B_total_split", None)):
        key = variant
        out["results"][key] = {}
        out["details"][key] = {}
        for N in range(2, 9):
            unit = WEEKLY_UNIT * div if div is not None else WEEKLY_UNIT / N
            pools = []
            seen = set()
            while len(pools) < a.pools:
                pool = tuple(sorted(rng.sample(codes, N)))
                if pool in seen:
                    continue
                seen.add(pool)
                pools.append(pool)
            rule_r, bench_r, details = [], [], []
            for pool in pools:
                r = run_rule(pool, cs, cl, grid, d_ret, bm, unit)
                b = run_bench(pool, cs, cl, grid, d_ret, bm, unit)
                rule_r.append(r)
                bench_r.append(b)
                details.append({"pool": list(pool), "rule_cagr": r["cagr"], "rule_mdd": r["mdd"],
                                "rule_eq_avg": r["eq_avg"], "bench_cagr": b["cagr"],
                                "bench_mdd": b["mdd"], "bench_eq_avg": b["eq_avg"]})
            rc = np.array([r["cagr"] for r in rule_r])
            bc = np.array([b["cagr"] for b in bench_r])
            rm = np.array([r["mdd"] for r in rule_r])
            bmdd = np.array([b["mdd"] for b in bench_r])
            win_c = float(np.mean(rc > bc))
            win_m = float(np.mean(rm > bmdd))
            both = float(np.mean((rc > bc) & (rm > bmdd)))
            out["results"][key][str(N)] = {
                "unit_weekly": unit,
                "rule": {"cagr": summarize(rc), "mdd": summarize(rm),
                         "eq_avg": summarize([r["eq_avg"] for r in rule_r])},
                "bench": {"cagr": summarize(bc), "mdd": summarize(bmdd),
                          "eq_avg": summarize([b["eq_avg"] for b in bench_r])},
                "diff": {"cagr": summarize(rc - bc), "mdd": summarize(rm - bmdd)},
                "win_rate": {"cagr": win_c, "mdd": win_m, "both": both},
            }
            out["details"][key][str(N)] = details
            print(f"[{key}] N={N} 规则 cagr 中位 {np.median(rc):.2%} 回撤中位 {np.median(rm):.2%} | "
                  f"无脑买 {np.median(bc):.2%} / {np.median(bmdd):.2%} | 胜率 {win_c:.0%} "
                  f"({time.time()-t0:.0f}s)", flush=True)
    out["elapsed_s"] = round(time.time() - t0, 1)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("wrote", a.out)


if __name__ == "__main__":
    main()
