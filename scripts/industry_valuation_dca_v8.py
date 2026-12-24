# -*- coding: utf-8 -*-
"""v8：把「低估定投、高估定卖」的回测再往前拉 + 补回股息 + 看低估值起点的后续收益（研究稿，不接生产）。

本脚本做四件事（都用 v7 的推荐规则：买入 30/20/10/5→1/2/3/5 份，卖出 70/80/90→目标 70/40/0，N=10 周）：
  1) 2018 起点、100 只净化指数：价格指数（v7 原口径） vs 全收益代理（股息补回）。
  2) 把起点提前到 2013-12-20（发布日早于起点 + 真实历史起点早于起点），得到 2013→2026 的长历史；
     同时试 2010-01-01（更早、但样本更小）。
  3) 2013 起点的滚动 3 年窗口（含 2015 泡沫与 2016 熔断）。
  4) 「入场分位 → 后续 1/3 年收益」的分桶统计，用于回答「现在很多指数低估，未来年化是不是偏低」。

口径说明：
  - 全收益代理沿用 scripts/small_index_timing_backtest.build_tri：r_tri = r_price + 股息率/52；
    有 lxdyr_v1 真实历史股息率的指数用真实值（2016 年起），否则用蛋卷当前股息率快照（常数），
    再否则用 2.0%/年常数。股息补回是**近似**：真实股息率逐年变化，快照/常数只是平均水平的估计。
  - 其余口径（净化闸门、综合分位、费用、中债现金池）与 v3/v7 一致。
  - 基准「同额等权持有」必须用与网格对齐的 close_at（v7 的 summarize 里传的是日频序列，是 bug，已在 v7 修正）；
    本脚本自己算，不再调用 v7.summarize。

用法：.venv\\Scripts\\python.exe scripts\\industry_valuation_dca_v8.py
输出：docs/industry_valuation_dca_v8_result.json
"""
from __future__ import annotations

import argparse
import json
import pickle
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import industry_valuation_backtest as ivb  # noqa: E402
import industry_valuation_dca_v2 as v2  # noqa: E402
import industry_valuation_dca_v3 as v3  # noqa: E402
import industry_valuation_dca_v7 as v7  # noqa: E402
import small_index_timing_backtest as sit  # noqa: E402

CACHE = ROOT / "data" / "cache"
END = pd.Timestamp("2026-11-27")
BUY = v7.BUY_EXAMPLE
SELL = [(70, 0.70), (80, 0.40), (90, 0.0)]
N = 10
RAW = None


def raw_universe():
    global RAW
    if RAW is None:
        RAW = ivb.build_universe(ivb.load_web_indices())
    return RAW


def build_clean(start: pd.Timestamp):
    """按 v3 闸门构建起点为 start 的宇宙（等价于把 v3.START 改成 start）。
    返回 (clean, audit)：clean 的每项是 v3 的七元组 (code,name,typ,vs,pe,pb,close)。"""
    clean, audit = [], []
    for code, name, typ, vs, pe, pb, close in raw_universe():
        if close is None or pe is None:
            continue
        cl, _ = v3.drop_fabricated_lead(close.dropna().sort_index())
        pe2, _ = v3.drop_fabricated_lead(pe.dropna().sort_index())
        if pb is not None and len(pb.dropna()):
            pb2, _ = v3.drop_fabricated_lead(pb.dropna().sort_index())
        else:
            pb2 = pd.Series(dtype=float)
        pub = v3.load_publish(code)
        reasons = []
        if pub and pd.Timestamp(pub) > start:
            reasons.append(f"发布日{pub}晚于起点")
        if not len(cl) or cl.index[0] > start:
            reasons.append("真实起点晚于起点")
        if reasons:
            continue
        clean.append((code, name, typ, vs, pe2, pb2, cl))
        audit.append({"code": code, "name": name, "type": typ, "vstyle": vs,
                      "publish": pub or "", "start": str(cl.index[0].date())})
    return clean, audit


def prepare(clean, grid, mode="price"):
    """返回 (comp_pct_s, close_at, div_labels)。mode: price | tr。"""
    comp_pct_s, close_at, div_labels = {}, {}, {}
    for code, name, typ, vs, pe, pb, close in clean:
        comp_pct_s[code] = pd.Series(
            [ivb.comp_pct(ivb.pct_at(pe, T), ivb.pct_at(pb, T), vs) for T in grid], index=grid)
        if mode == "price":
            close_at[code] = close.asof(grid)
            div_labels[code] = "价格指数(不含股息)"
        else:
            dy, dy_const, lab = sit.load_div_yield(code)
            # close 可能带回填的伪造历史段，与真实段接缝处有一个 0（如 H30031 在 2012-12-07），
            # 直接 cumprod 会先 0 再 +inf 污染全收益序列。用估值数据（PE/PB 较早者）的真实起点截断：
            # 不能只用 PE 起点——有些指数 PB 从 2016 起而 PE 从 2021 起，信号在 PB 段已可用。
            start = min([d for d in (pe.index[0] if len(pe) else None,
                                     pb.index[0] if len(pb) else None) if d is not None])
            c2 = close.loc[(close.index >= start) & (close > 0)]
            tri = sit.build_tri(c2, dy, dy_const)
            close_at[code] = tri.asof(grid)
            div_labels[code] = lab
    return comp_pct_s, close_at, div_labels


def unit_nav(values, flow_in):
    u = [1.0]
    for t in range(1, len(values)):
        base = values[t - 1] + flow_in[t]
        u.append(u[-1] * (values[t] / base) if base > 0 else u[-1])
    return np.array(u)


def evaluate(clean, grid, cs, cl, bm):
    """跑推荐规则 + 基准，返回指标字典。"""
    r = v7.run(clean, cs, cl, grid, bm, buy_tiers=BUY, sell_tiers=SELL, N=N)
    bond = v2.bench_same_flows_bond(r["flows"], bm, grid)
    hold = v2.bench_same_flows_hold(clean, cl, r["flows"], grid)
    u = unit_nav(r["values"], r["flow_in"])
    out = {k: r[k] for k in ("irr", "twr", "mdd", "total_invested", "end_value", "multiple",
                             "cash_share_avg", "n_buys", "buy_weeks", "n_sell_weeks")}
    out["unit_mdd"] = float((u / np.maximum.accumulate(u) - 1).min())
    out["bond_irr"] = bond["irr"]; out["bond_twr"] = bond["twr"]; out["bond_mdd"] = bond["mdd"]
    out["hold_irr"] = hold["irr"]; out["hold_twr"] = hold["twr"]; out["hold_mdd"] = hold["mdd"]
    out["vs_bond_pp"] = (r["irr"] - bond["irr"]) * 100
    out["vs_hold_pp"] = (r["irr"] - hold["irr"]) * 100
    return out, r


def fmt_run(label, s):
    print(f"{label:<34} IRR {s['irr']*100:6.2f}%  TWR {s['twr']*100:6.2f}%  账户回撤 {s['mdd']*100:6.1f}%  "
          f"单位回撤 {s['unit_mdd']*100:6.1f}%  多倍 {s['multiple']:.2f}  现金 {s['cash_share_avg']*100:4.0f}%  "
          f"持有 {s['hold_irr']*100:6.2f}%  中债 {s['bond_irr']*100:5.2f}%")


def subwindows(clean, grid, cs, cl, bm, years):
    rows = []
    for yr in years:
        s0, s1 = pd.Timestamp(f"{yr}-01-01"), pd.Timestamp(f"{yr+3}-01-01")
        g = grid[(grid >= s0) & (grid < s1)]
        if len(g) < 100:
            continue
        cs2 = {k: v.loc[g] for k, v in cs.items()}
        cl2 = {k: v.loc[g] for k, v in cl.items()}
        s, _ = evaluate(clean, g, cs2, cl2, bm)
        row = {"start": yr, "weeks": len(g), "irr": s["irr"], "twr": s["twr"], "mdd": s["mdd"],
               "unit_mdd": s["unit_mdd"], "hold_irr": s["hold_irr"], "hold_mdd": s["hold_mdd"],
               "bond_irr": s["bond_irr"], "total_invested": s["total_invested"],
               "cash_share_avg": s["cash_share_avg"]}
        rows.append(row)
        print(f"  {yr}→{yr+3} 周数{len(g):3d}  IRR {row['irr']*100:6.2f}%  TWR {row['twr']*100:6.2f}%  "
              f"回撤 {row['mdd']*100:6.1f}%  单位回撤 {row['unit_mdd']*100:6.1f}%  "
              f"持有 {row['hold_irr']*100:6.2f}%  中债 {row['bond_irr']*100:5.2f}%  现金 {row['cash_share_avg']*100:3.0f}%")
    return rows


def forward_buckets(clean, grid, cs, cl, horizons=(52, 156)):
    """按当期综合分位分桶，统计该指数后续 h 周的年化收益（全收益代理）。重叠样本，仅作方向性证据。"""
    edges = [(-1, 5), (5, 10), (10, 20), (20, 30), (30, 70), (70, 101)]
    labels = ["≤5", "5~10", "10~20", "20~30", "30~70", "≥70"]
    out = {}
    for h in horizons:
        rec = {lab: [] for lab in labels}
        for code, *_ in clean:
            r = cl[code].values
            s = cs[code].values
            for i in range(len(grid) - h):
                if not np.isfinite(s[i]) or not np.isfinite(r[i]) or r[i] <= 0:
                    continue
                fwd = r[i + h] / r[i] - 1.0
                if not np.isfinite(fwd):
                    continue
                ann = (1.0 + fwd) ** (52.0 / h) - 1.0
                for (lo, hi), lab in zip(edges, labels):
                    if lo < s[i] <= hi:
                        rec[lab].append(ann)
                        break
        out[h] = {}
        for lab in labels:
            a = np.array(rec[lab])
            if len(a) == 0:
                continue
            out[h][lab] = {"n": int(len(a)), "mean": float(a.mean()), "median": float(np.median(a)),
                           "win": float((a > 0).mean())}
            print(f"    h={h//52}y {lab:>6}  n={len(a):5d}  平均 {a.mean()*100:6.2f}%  中位 {np.median(a)*100:6.2f}%  正收益 { (a>0).mean()*100:5.1f}%")
    return out


def snapshot(clean, T):
    """截至 T 的各指数 10 年滚动综合分位分布。"""
    rows = []
    for code, name, typ, vs, pe, pb, close in clean:
        p = ivb.comp_pct(ivb.pct_at(pe, T), ivb.pct_at(pb, T), vs)
        rows.append({"code": code, "name": name, "type": typ, "vstyle": vs, "pct": None if not np.isfinite(p) else float(p)})
    vals = np.array([r["pct"] for r in rows if r["pct"] is not None])
    dist = {
        "n": int(len(vals)), "n_le5": int((vals <= 5).sum()), "n_le10": int((vals <= 10).sum()),
        "n_le20": int((vals <= 20).sum()), "n_le30": int((vals <= 30).sum()),
        "n_gt30": int((vals > 30).sum()), "n_ge70": int((vals >= 70).sum()),
        "median": float(np.median(vals)), "mean": float(vals.mean()),
    }
    return dist, rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="只跑 2018 与 2013 两个截面，不做分段/分桶")
    args = ap.parse_args()
    t0 = time.time()
    bm = v2.bond_monthly_return()
    out = {"n_fee": {"buy": v2.COST_BUY, "sell": v2.COST_SELL, "annual": v2.FEE_ANNUAL}, "sections": {}}

    # ---------- A. 2018 起点：价格 vs 股息补回 ----------
    print("\n=== A. 2018-01 起点（v7 原宇宙）===")
    grid = pd.date_range(pd.Timestamp("2018-01-05"), END, freq="W-FRI")
    clean18, audit18 = build_clean(pd.Timestamp("2018-01-01"))
    print(f"[宇宙] 2018 起点净化后 {len(clean18)} 只（发布日已知 {sum(1 for a in audit18 if a['publish'])}）")
    secA = {"n": len(clean18), "weeks": len(grid), "start": str(grid[0].date()), "end": str(grid[-1].date())}
    for mode in ("price", "tr"):
        cs, cl, dl = prepare(clean18, grid, mode)
        s, _ = evaluate(clean18, grid, cs, cl, bm)
        fmt_run(f"2018 {mode}", s)
        src = {}
        for lab in dl.values():
            k = ("真实历史" if lab.startswith("真实历史") else "蛋卷当前快照" if lab.startswith("蛋卷") else "常数2%")
            src[k] = src.get(k, 0) + 1
        secA[mode] = {"metrics": s, "div_src": src}
        if mode == "tr":
            tr18_cs, tr18_cl = cs, cl
            # 逐只：红利指数的结果
            div_names = [x for x in clean18 if any(k in x[1] for k in ("红利", "高股息", "股息"))]
            per = []
            for x in div_names:
                c = x[0]
                cs1 = {c: cs[c]}; cl1 = {c: cl[c]}
                s1, _ = evaluate([x], grid, cs1, cl1, bm)
                per.append({"code": c, "name": x[1], "irr": s1["irr"], "twr": s1["twr"], "mdd": s1["mdd"],
                            "multiple": s1["multiple"], "total_invested": s1["total_invested"], "div": dl[c]})
                print(f"   红利单只 {x[1]:<14} IRR {s1['irr']*100:6.2f}%  多倍 {s1['multiple']:.2f}  投入 {s1['total_invested']:.0f}  股息源 {dl[c]}")
            secA["dividend_indices"] = per
    out["sections"]["A_2018"] = secA

    # 最新一期分位快照（2018 宇宙，截至 2026-11-27）
    dist, rows = snapshot(clean18, grid[-1])
    print(f"[快照 2026-11-27] 100只中 ≤5:{dist['n_le5']} ≤10:{dist['n_le10']} ≤20:{dist['n_le20']} ≤30:{dist['n_le30']} ≥70:{dist['n_ge70']} 中位 {dist['median']:.1f}")
    secA["snapshot_20261127"] = {"dist": dist, "rows": rows}
    out["sections"]["A_2018"] = secA

    # ---------- B. 长历史：2013-12-20 起点 ----------
    print("\n=== B. 2013-12-20 起点（发布日≤起点 & 真实历史起点≤起点）===")
    start13 = pd.Timestamp("2013-12-20")
    grid13 = pd.date_range(start13, END, freq="W-FRI")
    clean13, audit13 = build_clean(start13)
    known = [a for a in audit13 if a["publish"]]
    print(f"[宇宙] {len(clean13)} 只（发布日已知 {len(known)} 只；未知 {len(clean13)-len(known)} 只按真实数据起点纳入）")
    secB = {"n": len(clean13), "n_pub_known": len(known), "weeks": len(grid13),
            "start": str(grid13[0].date()), "end": str(grid13[-1].date()), "audit": audit13}
    for mode in ("price", "tr"):
        cs, cl, dl = prepare(clean13, grid13, mode)
        s, _ = evaluate(clean13, grid13, cs, cl, bm)
        fmt_run(f"2013 {mode}", s)
        secB[mode] = {"metrics": s}
        if mode == "tr":
            cs13, cl13 = cs, cl
    out["sections"]["B_2013"] = secB

    # 严谨子集：只用发布日已知的 24 只
    strict_codes = {a["code"] for a in known}
    clean_strict = [x for x in clean13 if x[0] in strict_codes]
    cs, cl, dl = prepare(clean_strict, grid13, "tr")
    s, _ = evaluate(clean_strict, grid13, cs, cl, bm)
    fmt_run(f"2013 TR 发布日已知({len(clean_strict)})", s)
    secB["tr_pub_known_only"] = {"metrics": s, "n": len(clean_strict)}

    # 滚动 3 年窗口（2013 宇宙，TR）
    if not args.quick:
        print("\n--- B1. 2013 起点滚动 3 年窗口（TR）---")
        secB["rolling3y"] = subwindows(clean13, grid13, cs13, cl13, bm, range(2014, 2025))
        print("\n--- B2. 按综合分位分桶：后续年化收益（2013 宇宙，TR，重叠样本）---")
        secB["forward_buckets"] = forward_buckets(clean13, grid13, cs13, cl13, (52, 156))
    dist13, rows13 = snapshot(clean13, grid13[-1])
    print(f"[快照 2026-11-27 / 2013宇宙] n={dist13['n']} ≤10:{dist13['n_le10']} ≤20:{dist13['n_le20']} ≤30:{dist13['n_le30']} ≥70:{dist13['n_ge70']} 中位 {dist13['median']:.1f}")
    secB["snapshot_20261127"] = {"dist": dist13, "rows": rows13}
    out["sections"]["B_2013"] = secB

    # ---------- C. 更早：2010-01-01 ----------
    print("\n=== C. 2010-01-01 起点（更早但样本小、无发布日的多）===")
    start10 = pd.Timestamp("2010-01-01")
    grid10 = pd.date_range(pd.Timestamp("2010-01-08"), END, freq="W-FRI")
    clean10, audit10 = build_clean(start10)
    print(f"[宇宙] {len(clean10)} 只（发布日已知 {sum(1 for a in audit10 if a['publish'])}）")
    secC = {"n": len(clean10), "n_pub_known": sum(1 for a in audit10 if a["publish"]), "weeks": len(grid10),
            "start": str(grid10[0].date()), "end": str(grid10[-1].date()), "audit": audit10}
    cs10, cl10, dl10 = prepare(clean10, grid10, "tr")
    s, _ = evaluate(clean10, grid10, cs10, cl10, bm)
    fmt_run("2010 TR", s)
    secC["tr"] = {"metrics": s}
    known10 = {a["code"] for a in audit10 if a["publish"]}
    if known10:
        c10 = [x for x in clean10 if x[0] in known10]
        cs, cl, dl = prepare(c10, grid10, "tr")
        s, _ = evaluate(c10, grid10, cs, cl, bm)
        fmt_run(f"2010 TR 发布日已知({len(c10)})", s)
        secC["tr_pub_known_only"] = {"metrics": s, "n": len(c10)}
    out["sections"]["C_2010"] = secC

    out["runtime_s"] = round(time.time() - t0, 1)
    (ROOT / "docs" / "industry_valuation_dca_v8_result.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\n[完成] {time.time()-t0:.0f}s → docs/industry_valuation_dca_v8_result.json")


if __name__ == "__main__":
    main()
