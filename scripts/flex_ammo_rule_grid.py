#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""买入/卖出执行规则网格（研究稿，不接生产）。

框架固定为 docs/44 的最优框架：V4 四只（沪深300/中证500/全指可选/中证信息技术）；
红利低波底仓 20%（季末再平衡）；债压舱 10% 总值；其余 70% 是流动弹药；
每份 = 初始总资金 0.5%/月；每月新钱 = 0.3%/月进债仓；
每月第一个交易周按 10 年综合分位买入；每周按分位执行高估卖出。

在这一固定框架上，扫描「买入档位结构 × 卖出档位结构 × 卖出速度 N」：
- 买入档位结构（阈值 → 倍数）22 种：例档 1/2/3/5、平买、1/1.5/2/3、1/2/4/8、高倍/低倍、
  更早/更晚开始买、只在深低估买、渐进线性等；
- 卖出档位结构 17 种：例档 70→70%/80→40%/90→0、二档、到 70/80/90 一次清、
  更早开始卖（60）、更晚开始卖（80/90）、留 10%~20% 不清仓、更慢的档位等；
- 卖出速度 N（周）另扫。

结果 → docs/flex_ammo_rule_grid_result.json；文档 docs/45。

用法：.venv\\Scripts\\python.exe scripts\\flex_ammo_rule_grid.py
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

import flex_ammo_dca_backtest as fx           # noqa: E402
import flex_ammo_monthly_backtest as mono     # noqa: E402
import portfolio_ratio_optimizer as pro       # noqa: E402

START, END = fx.START, fx.END
BUY0, SELL0, N0 = fx.BUY, fx.SELL, fx.N           # 用户举例档
UNIT, ADD = 0.005, 0.003                           # docs/44 固定
W_D, FLOOR = 0.20, 0.10
OUT = ROOT / "docs" / "flex_ammo_rule_grid_result.json"
V4 = "V4四只(300/500/可选/信息)"
V1 = "V1五只(300/500/可选/医药/信息)"
V4_CODES = ["SH000300", "SH000905", "SH000989", "CSI000935"]

# ---------------------------------------------------------------------------
# 买入规则（阈值升序：p <= hi → 买 m 份）
# ---------------------------------------------------------------------------
BUY_RULES = [
    ("例档30/20/10/5→1/2/3/5", [(5, 5.0), (10, 3.0), (20, 2.0), (30, 1.0)]),
    ("平买30→1", [(30, 1.0)]),
    ("30/20→1/2", [(20, 2.0), (30, 1.0)]),
    ("30/20/10→1/2/3", [(10, 3.0), (20, 2.0), (30, 1.0)]),
    ("30/20/10/5→1/2/4/8", [(5, 8.0), (10, 4.0), (20, 2.0), (30, 1.0)]),
    ("30/20/10/5→1/1.5/2/3", [(5, 3.0), (10, 2.0), (20, 1.5), (30, 1.0)]),
    ("30/20/10/5→2/3/5/8", [(5, 8.0), (10, 5.0), (20, 3.0), (30, 2.0)]),
    ("30/20/10/5→0.5/1/2/3", [(5, 3.0), (10, 2.0), (20, 1.0), (30, 0.5)]),
    ("30/20/10/5→0.5/1/1.5/2", [(5, 2.0), (10, 1.5), (20, 1.0), (30, 0.5)]),
    ("40/30/20/10→1/2/3/5", [(10, 5.0), (20, 3.0), (30, 2.0), (40, 1.0)]),
    ("40/30/20/10→0.5/1/2/3", [(10, 3.0), (20, 2.0), (30, 1.0), (40, 0.5)]),
    ("20/15/10/5→1/2/3/5", [(5, 5.0), (10, 3.0), (15, 2.0), (20, 1.0)]),
    ("20/15/10/5→0.5/1/2/4", [(5, 4.0), (10, 2.0), (15, 1.0), (20, 0.5)]),
    ("20/10/5→1/2/4", [(5, 4.0), (10, 2.0), (20, 1.0)]),
    ("渐进30起每5档+0.5", [(5, 4.0), (10, 3.0), (15, 2.5), (20, 2.0), (25, 1.5), (30, 1.0)]),
    ("平买30→2", [(30, 2.0)]),
    ("30/20/10/5→1.5/3/5/8", [(5, 8.0), (10, 5.0), (20, 3.0), (30, 1.5)]),
    ("20/10/5→1/2/5", [(5, 5.0), (10, 2.0), (20, 1.0)]),
    ("50/40/30/20/10→0.5/1/1.5/2/3", [(10, 3.0), (20, 2.0), (30, 1.5), (40, 1.0), (50, 0.5)]),
    ("例档+≤3再翻倍", [(3, 10.0), (5, 5.0), (10, 3.0), (20, 2.0), (30, 1.0)]),
    ("30/20/10/5→1/1.5/2.5/4", [(5, 4.0), (10, 2.5), (20, 1.5), (30, 1.0)]),
    ("35/25/15/5→1/2/3/5", [(5, 5.0), (15, 3.0), (25, 2.0), (35, 1.0)]),
]

# ---------------------------------------------------------------------------
# 卖出规则：[(阈值, 卖到基数比例), ...] + 卖出周数 N
# ---------------------------------------------------------------------------
SELL_RULES = [
    ("例档70→70/80→40/90→0", [(70, 0.70), (80, 0.40), (90, 0.0)], N0),
    ("70→70/80→0", [(70, 0.70), (80, 0.0)], N0),
    ("70→0（到70清）", [(70, 0.0)], N0),
    ("80→0（到80清）", [(80, 0.0)], N0),
    ("90→0（到90清）", [(90, 0.0)], N0),
    ("70→80/80→50/90→20（留20%）", [(70, 0.80), (80, 0.50), (90, 0.20)], N0),
    ("70→50/80→25/90→0", [(70, 0.50), (80, 0.25), (90, 0.0)], N0),
    ("60→70/70→40/80→0", [(60, 0.70), (70, 0.40), (80, 0.0)], N0),
    ("60→80/70→50/80→20/90→0", [(60, 0.80), (70, 0.50), (80, 0.20), (90, 0.0)], N0),
    ("75→50/85→0", [(75, 0.50), (85, 0.0)], N0),
    ("70→70/85→0", [(70, 0.70), (85, 0.0)], N0),
    ("70→70/80→40/90→10（留10%）", [(70, 0.70), (80, 0.40), (90, 0.10)], N0),
    ("70→90/80→70/90→40/95→0", [(70, 0.90), (80, 0.70), (90, 0.40), (95, 0.0)], N0),
    ("80→50/90→0", [(80, 0.50), (90, 0.0)], N0),
    ("80→50（只卖一半）", [(80, 0.50)], N0),
    ("70→60/80→30/90→10", [(70, 0.60), (80, 0.30), (90, 0.10)], N0),
    ("85→0", [(85, 0.0)], N0),
    ("60→0（到60清）", [(60, 0.0)], N0),
    ("70→50/90→0", [(70, 0.50), (90, 0.0)], N0),
    ("例档N=20（慢卖）", [(70, 0.70), (80, 0.40), (90, 0.0)], 20),
    ("例档N=5（快卖）", [(70, 0.70), (80, 0.40), (90, 0.0)], 5),
]

# 速度 N 扫描（周）
N_GRID = (1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 30, 40, 52)


def _slim(r):
    """去掉内部字段，保留报告用的数。"""
    out = dict(r)
    out.pop("_nav", None)
    return out


def _sub(nav, grid):
    s1 = mono.subwindow(np.asarray(nav), grid, grid[0], pd.Timestamp("2021-12-31"))
    s2 = mono.subwindow(np.asarray(nav), grid, pd.Timestamp("2022-01-01"), grid[-1])
    return {"前半": s1, "后半": s2}


def main():
    t0 = time.time()
    bm = pro.bond_weekly_return_net()
    d_ret, d_src, d_start = fx.load_d_ret()
    grid = pd.date_range(START, END, freq="W-FRI")
    need = sorted(set(V4_CODES) | set(fx.SMALL_POOLS[V1]))
    pcs, pcl, missing = fx.load_small_pool(need, grid)
    if missing:
        print("缺:", missing)
    cs = {c: pcs[c] for c in V4_CODES}
    cl = {c: pcl[c] for c in V4_CODES}

    out = {
        "window": {"start": str(grid[0].date()), "end": str(grid[-1].date()),
                   "weeks": int(len(grid))},
        "basis": {"pool": V4, "codes": V4_CODES, "unit": UNIT, "monthly_add": ADD,
                  "wD": W_D, "floor": FLOOR, "cost_buy_sell": 0.003,
                  "stock_fee_annual": 0.005, "bond_net": 0.002, "D_fee": 0.003,
                  "cadence": "每月第一个交易周买；每周卖；季末红利再平衡",
                  "buy_rules": {n: b for n, b in BUY_RULES},
                  "sell_rules": {n: {"tiers": s, "N": nw} for n, s, nw in SELL_RULES}},
        "grid": {}, "by_buy": {}, "by_sell": {}, "top": {},
        "bench_static_add0.3": mono.static_bench_monthly(d_ret, bm, grid, W_D, ADD),
        "pace_scan": {}, "robust": {},
    }

    # 1) 全交叉网格
    for bname, btiers in BUY_RULES:
        for sname, stiers, nw in SELL_RULES:
            r = mono.run_flex_monthly(cs, cl, grid, d_ret, bm, wD=W_D, floor=FLOOR,
                                      buy_tiers=btiers, sell_tiers=stiers, N=nw,
                                      unit=UNIT, monthly_add=ADD, keep_nav=True)
            nav = r.pop("_nav")
            subs = _sub(nav, grid)
            key = bname + " || " + sname
            out["grid"][key] = {**_slim(r), "sub": subs,
                                "calmar": r["cagr"] / abs(r["mdd"]) if r["mdd"] else float("nan")}
        print(f"[buy] {bname} done ({time.time()-t0:.0f}s)")

    # 2) 边际汇总
    for bname, _ in BUY_RULES:
        rows = [v for k, v in out["grid"].items() if k.startswith(bname + " || ")]
        c = np.array([x["cagr"] for x in rows])
        m = np.array([x["mdd"] for x in rows])
        k2 = np.array([x["calmar"] for x in rows])
        out["by_buy"][bname] = {
            "mean_cagr": float(c.mean()), "median_cagr": float(np.median(c)),
            "mean_mdd": float(m.mean()), "mean_calmar": float(np.nanmean(k2)),
            "best_cagr": float(c.max()), "worst_cagr": float(c.min()),
            "n_mdd_le_25": int((m >= -0.25).sum()), "n_mdd_le_20": int((m >= -0.20).sum()),
            "mean_eq_avg": float(np.mean([x["eq_avg"] for x in rows])),
        }
    for sname, _, _ in SELL_RULES:
        rows = [v for k, v in out["grid"].items() if k.endswith(" || " + sname)]
        c = np.array([x["cagr"] for x in rows])
        m = np.array([x["mdd"] for x in rows])
        out["by_sell"][sname] = {
            "mean_cagr": float(c.mean()), "median_cagr": float(np.median(c)),
            "mean_mdd": float(m.mean()), "mean_calmar": float(np.nanmean([x["calmar"] for x in rows])),
            "best_cagr": float(c.max()), "worst_cagr": float(c.min()),
            "n_mdd_le_25": int((m >= -0.25).sum()),
            "mean_eq_avg": float(np.mean([x["eq_avg"] for x in rows])),
            "mean_nsell": float(np.mean([x["n_sell"] for x in rows])),
        }

    # 3) 排名表
    rows = sorted(out["grid"].items(), key=lambda kv: -kv[1]["cagr"])
    out["top"]["all_top20"] = [(k, v["cagr"], v["mdd"]) for k, v in rows[:20]]
    sel = [(k, v) for k, v in rows if v["mdd"] >= -0.25]
    out["top"]["mdd_le_25_top20"] = [(k, v["cagr"], v["mdd"]) for k, v in sel[:20]]
    sel20 = [(k, v) for k, v in rows if v["mdd"] >= -0.20]
    out["top"]["mdd_le_20_top10"] = [(k, v["cagr"], v["mdd"]) for k, v in sel20[:10]]
    by_calmar = sorted(out["grid"].items(), key=lambda kv: -(kv[1]["calmar"] if np.isfinite(kv[1]["calmar"]) else -1))
    out["top"]["calmar_top15"] = [(k, v["cagr"], v["mdd"], v["calmar"]) for k, v in by_calmar[:15]]

    print("\n=== buy 边际（按平均年化；跨 21 个卖法）===")
    for k, v in sorted(out["by_buy"].items(), key=lambda kv: -kv[1]["mean_cagr"]):
        print(f"{k:<34} 均 {v['mean_cagr']*100:5.2f}%  中位 {v['median_cagr']*100:5.2f}%  均回撤 {v['mean_mdd']*100:6.1f}%  最好 {v['best_cagr']*100:5.2f}%  ≤25%档 {v['n_mdd_le_25']:2d}  股票均 {v['mean_eq_avg']*100:5.1f}%")
    print("\n=== sell 边际（跨 22 个买法）===")
    for k, v in sorted(out["by_sell"].items(), key=lambda kv: -kv[1]["mean_cagr"]):
        print(f"{k:<34} 均 {v['mean_cagr']*100:5.2f}%  中位 {v['median_cagr']*100:5.2f}%  均回撤 {v['mean_mdd']*100:6.1f}%  最好 {v['best_cagr']*100:5.2f}%  ≤25%档 {v['n_mdd_le_25']:2d}  股票均 {v['mean_eq_avg']*100:5.1f}%")

    print("\n=== 回撤 ≤25% 年化 Top 20 ===")
    for k, c, m in out["top"]["mdd_le_25_top20"]:
        v = out["grid"][k]
        print(f"{k:<52} 年化 {c*100:5.2f}% 回撤 {m*100:6.1f}% IRR {v['irr']*100:5.2f}% 股票均 {v['eq_avg']*100:5.1f}% Calmar {v['calmar']:.3f} 前半 {v['sub']['前半']['cagr']*100:5.2f}% 后半 {v['sub']['后半']['cagr']*100:5.2f}%")
    print("\n=== 全样本年化 Top 15 ===")
    for k, c, m in out["top"]["all_top20"][:15]:
        print(f"{k:<52} 年化 {c*100:5.2f}% 回撤 {m*100:6.1f}%")
    print("\n=== Calmar Top 15 ===")
    for k, c, m, cal in out["top"]["calmar_top15"]:
        print(f"{k:<52} Calmar {cal:.3f} 年化 {c*100:5.2f}% 回撤 {m*100:6.1f}%")

    # 4) 卖出速度 N 扫描：对最终入选的 (买, 卖档) 另扫
    final_pairs = FINAL_PACE_PAIRS
    for bname, sname in final_pairs:
        bt = dict(BUY_RULES)[bname]
        st = dict((n, s) for n, s, _ in SELL_RULES)[sname]
        for nw in N_GRID:
            r = mono.run_flex_monthly(cs, cl, grid, d_ret, bm, wD=W_D, floor=FLOOR,
                                      buy_tiers=bt, sell_tiers=st, N=nw,
                                      unit=UNIT, monthly_add=ADD, keep_nav=True)
            nav = r.pop("_nav")
            out["pace_scan"][f"{bname} || {sname} || N={nw}"] = _slim(r)
            out["pace_scan"][f"{bname} || {sname} || N={nw}"]["sub"] = _sub(nav, grid)
    if final_pairs:
        print("\n=== N 扫描 ===")
        for key, r in out["pace_scan"].items():
            print(f"{key:<70} 年化 {r['cagr']*100:5.2f}% 回撤 {r['mdd']*100:6.1f}%")
    # 5) 最终候选的稳健性（双口径：月、N 由 FINAL_ROBUST 指定；另换 V1 五只池）
    cs1 = {c: pcs[c] for c in fx.SMALL_POOLS[V1]}
    cl1 = {c: pcl[c] for c in fx.SMALL_POOLS[V1]}
    for label, (bname, sname, nw) in FINAL_ROBUST.items():
        bt = dict(BUY_RULES)[bname]
        st = dict((n, s) for n, s, _ in SELL_RULES).get(sname)
        if st is None:
            continue
        res = {}
        variants = [
            ("基准", cs, cl, {}),
            ("wD30%", cs, cl, dict(wD=0.30)),
            ("每份0.3%", cs, cl, dict(unit=0.003)),
            ("ETF费0.15%", cs, cl, dict(fee_annual=0.0015)),
            ("无交易成本", cs, cl, dict(cost_buy=0.0, cost_sell=0.0)),
            ("V1五只池", cs1, cl1, {}),
        ]
        for vn, c_v, cl_v, kw in variants:
            r = mono.run_flex_monthly(c_v, cl_v, grid, d_ret, bm, wD=kw.get("wD", W_D), floor=FLOOR,
                                      buy_tiers=bt, sell_tiers=st, N=nw,
                                      unit=kw.get("unit", UNIT), monthly_add=ADD,
                                      keep_nav=True,
                                      **{kk: vv for kk, vv in kw.items() if kk not in ("wD", "unit")})
            nav = r.pop("_nav")
            r["sub"] = _sub(nav, grid)
            res[vn] = _slim(r)
        out["robust"][label] = res
    out["runtime_s"] = round(time.time() - t0, 1)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n[完成] {time.time()-t0:.0f}s → {OUT.relative_to(ROOT)}")


# 首轮跑完看结果后再填：N 扫描的 (买规则名, 卖档名) 对；稳健性候选
FINAL_PACE_PAIRS = [
    ("20/15/10/5→1/2/3/5", "80→0（到80清）"),      # 网格年化第一
    ("20/10/5→1/2/5", "80→0（到80清）"),           # 高年化 + 低回撤
    ("例档30/20/10/5→1/2/3/5", "80→0（到80清）"),   # 例档买 + 最优卖
    ("20/15/10/5→1/2/3/5", "85→0"),
    ("20/10/5→1/2/5", "85→0"),
    ("20/15/10/5→0.5/1/2/4", "85→0"),               # 保守
    ("平买30→1", "70→0（到70清）"),                  # 最低风险
    ("例档30/20/10/5→1/2/3/5", "例档70→70/80→40/90→0"),  # 原例档基准
]
FINAL_ROBUST = {
    "A 20/15/10/5×1/2/3/5 + 80清 N=6": ("20/15/10/5→1/2/3/5", "80→0（到80清）", 6),
    "B 20/10/5×1/2/5 + 80清 N=8": ("20/10/5→1/2/5", "80→0（到80清）", 8),
    "C 例买 + 80清 N=6": ("例档30/20/10/5→1/2/3/5", "80→0（到80清）", 6),
    "D 保守 20/15/10/5×0.5/1/2/4 + 85清": ("20/15/10/5→0.5/1/2/4", "85→0", 10),
    "E 最低风险 平买30→1 + 70清": ("平买30→1", "70→0（到70清）", 10),
    "F 原例档": ("例档30/20/10/5→1/2/3/5", "例档70→70/80→40/90→0", 10),
}

if __name__ == "__main__":
    main()
