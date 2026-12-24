# -*- coding: utf-8 -*-
"""三仓比例「跨时段都跑赢债」的稳健性检验。

为什么要写这个脚本
------------------
`portfolio_ratio_robustness.py` 的 F 节（样本内外）暴露了两件事：
1. 样本内选出的最优比例在样本外大幅掉队（前半段 11.22% → 后半段 4.69%），
   说明「用全样本挑最优比例再报全样本表现」必然高估，不能当结论；
2. 但两个独立时段都选出「红利仓 40%」，而股票仓一个选 30%、一个选 0%，
   提示红利比例稳健、股票比例不稳健，且 D20/B50/E30 在 2021-2026 跑输中债。

本脚本把这条线索做实：对每个 (红利 wD, 股票 wE) 组合，分别在若干**互不重叠
的子时段**上计算年化、回撤、滚动 3 年负窗口、以及是否跑赢同额中债，最后统计
「有几个时段跑赢债」。只有跨时段都成立的比例才配叫「参考比例」。

口径（与前两个脚本完全一致，见 portfolio_ratio_optimizer.py docstring）
----------------------------------------------------------------------
- 红利池：红利低波 CSIH30269，一次性买入持有、季末再平衡回目标比例；
- 债仓：中债新综合财富指数，扣 0.20%/年；既是资产也是「弹药库」；
- 股票池：沪深300 / 中证500 / 全指可选 / 中证医药卫生 / 中证信息技术 五只，
  按中证 PE 的 10 年分位定投式买入（分位越低买得越多）、定卖式减仓，
  弹药（债仓超出底仓的部分）耗尽即停止买入；买卖 0 费，股票持有费 0.3%/年；
- 初始总资金固定 100，中间不加钱；股票目标比例可为 0（此时全程只有红利+债）。

子时段划分（预登记，写死在代码里，不看完结果再挑）
--------------------------------------------------
用 5 个互不重叠、时长 2.5~4 年的时段切分 2013-12~2026-11，外加前后两半：
  P1 2013-12-20~2016-12-31   P2 2017-01-01~2019-12-31
  P3 2020-01-01~2021-12-31   P4 2022-01-01~2024-12-31
  P5 2025-01-01~2026-11-27
时段短所以年化噪声大，故同时给出「跑赢债的时段数 / 总时段数」与两段（前半/后半）。

用法
----
    .venv\\Scripts\\python.exe scripts\\portfolio_ratio_stable.py [--json 路径]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import portfolio_ratio_optimizer as pro  # noqa: E402
import small_index_timing_backtest as sit  # noqa: E402

# 预登记的子时段（互不重叠，写死）
PERIODS = [
    ("P1 2013-12~2016-12", "2013-12-20", "2016-12-31"),
    ("P2 2017-01~2019-12", "2017-01-01", "2019-12-31"),
    ("P3 2020-01~2021-12", "2020-01-01", "2021-12-31"),
    ("P4 2022-01~2024-12", "2022-01-01", "2024-12-31"),
    ("P5 2025-01~2026-11", "2025-01-01", "2026-11-27"),
]
# 相邻比例（围绕稳健信号 D40 展开，含不含股票的对照）
CANDIDATES = [
    (0.00, 0.00), (0.00, 0.10), (0.00, 0.20),
    (0.20, 0.00), (0.20, 0.10), (0.20, 0.20), (0.20, 0.30),
    (0.30, 0.00), (0.30, 0.10), (0.30, 0.20),
    (0.35, 0.00), (0.35, 0.10), (0.35, 0.20),
    (0.40, 0.00), (0.40, 0.10), (0.40, 0.20), (0.40, 0.30),
    (0.50, 0.00), (0.50, 0.10), (0.50, 0.20),
    (0.60, 0.00), (0.60, 0.10),
]
PACE_BUY, PACE_SELL = 0.50, 0.20


def bond_cagr_on(grid: pd.DatetimeIndex, bond_ret: pd.Series) -> tuple[float, float]:
    """同额中债在同一 grid 上的年化、回撤（bond_ret 的索引是 PeriodIndex）。"""
    v, vals = 100.0, []
    for T in grid:
        wk = T.to_period("W")
        if wk in bond_ret.index:
            v *= (1.0 + float(bond_ret.loc[wk]))
        vals.append(v)
    return sit.cagr(vals, grid), sit.mdd(vals)


def turnover(res, grid) -> float:
    """年化换手率：Σ|股票仓逐周变动| ÷ 平均组合市值 ÷ 年数。"""
    eq = np.array(res["eq_ratio"]) * np.array(res["values"])
    if len(eq) < 3:
        return float("nan")
    d = np.abs(np.diff(eq))
    yrs = (grid[-1] - grid[0]).days / 365.25
    scale = float(np.mean(res["values"]))
    return float(np.sum(d) / scale / yrs) if scale > 0 else float("nan")


def build_series():
    """加载三个池子的周度收益率与信号（一次加载，反复用）。"""
    d_tri, e_legs, bond_w, notes = pro.load_assets()
    d_ret = pro.net_weekly_return(d_tri)
    e_ret = [pro.net_weekly_return(l[3]) for l in e_legs]
    grid = pd.date_range(pro.START_DEFAULT, pro.END, freq="W-FRI")
    e_sig = [pro.build_signal(l[0], grid) for l in e_legs]
    return grid, d_ret, e_ret, bond_w, e_sig, e_legs, notes


def run_one(wD, wE, grid, d_ret, e_ret, e_sig, bond_w, g, pb=PACE_BUY, ps=PACE_SELL):
    """在子网格 g 上跑一次完整组合，返回指标 dict。"""
    esig = [s.reindex(g).ffill() for s in e_sig]
    res = pro.run_portfolio(wD, wE, g, d_ret, e_ret, esig, bond_w,
                            pace_buy=pb, pace_sell=ps)
    m = pro.full_metrics(res, g)
    bc, bd = bond_cagr_on(g, bond_w)
    m["bond_cagr"] = bc
    m["bond_mdd"] = bd
    m["beat_bond"] = bool(m["cagr"] > bc)
    m["excess_pp"] = (m["cagr"] - bc) * 100.0
    m["turnover_yr"] = turnover(res, g)
    return m


def main(argv=None):
    ap = argparse.ArgumentParser(description="三仓比例跨时段稳健性检验")
    ap.add_argument("--json", default=None)
    args = ap.parse_args(argv)

    grid, d_ret, e_ret, bond_w, e_sig, e_legs, notes = build_series()
    print("=" * 100)
    print("  三仓比例「跨时段都跑赢债」稳健性检验")
    print("=" * 100)
    for n in notes:
        print("  " + n)
    print(f"  窗口 {grid[0].date()}~{grid[-1].date()}（{len(grid)} 周 / "
          f"{(grid[-1]-grid[0]).days/365.25:.1f} 年）  买速{PACE_BUY}/卖速{PACE_SELL}")
    print(f"  子时段（预登记，互不重叠）：")
    for name, a, b in PERIODS:
        print(f"    {name}")

    # 每段预计算中债
    sub_grids = {}
    for name, a, b in PERIODS:
        g = grid[(grid >= pd.Timestamp(a)) & (grid <= pd.Timestamp(b))]
        if len(g) < 60:
            print(f"  !! {name} 只有 {len(g)} 周，跳过")
            continue
        sub_grids[name] = g

    rows = []
    print("\n" + "=" * 100)
    print("  一 · 逐时段年化（%）与是否跑赢同额中债")
    print("=" * 100)
    hdr = f"  {'D红利':>5} {'B债':>5} {'E股票':>5} | " + " | ".join(
        f"{n[:2]:>15}" for n in sub_grids)
    print(hdr)
    print("  " + "-" * (len(hdr) + 4))
    for wD, wE in CANDIDATES:
        wB = round(1.0 - wD - wE, 10)
        cells, per = [], []
        for name, g in sub_grids.items():
            m = run_one(wD, wE, grid, d_ret, e_ret, e_sig, bond_w, g)
            per.append(m)
            mark = "✓" if m["beat_bond"] else "✗"
            cells.append(f"{m['cagr']*100:5.2f}{mark}({m['excess_pp']:+.2f})")
        n_beat = sum(1 for m in per if m["beat_bond"])
        rows.append({
            "wD": wD, "wB": wB, "wE": wE,
            "n_beat": n_beat, "n_period": len(per),
            "min_cagr": min(m["cagr"] for m in per),
            "max_mdd": min(m["mdd"] for m in per),
            "min_excess": min(m["excess_pp"] for m in per),
            "per": [{"period": n, "cagr": m["cagr"], "mdd": m["mdd"],
                     "bond_cagr": m["bond_cagr"], "beat": m["beat_bond"],
                     "r3_neg": m["r3_neg"], "r3_n": m["r3_n"]}
                    for n, m in zip(sub_grids.keys(), per)],
        })
        print(f"  {wD*100:4.0f}% {wB*100:4.0f}% {wE*100:4.0f}% | " + " | ".join(cells))

    d = pd.DataFrame(rows)
    print("\n  表内格式：年化%✓/✗(相对中债的百分点差)。✓ = 该时段跑赢同额中债。")

    print("\n" + "=" * 100)
    print("  二 · 汇总：几个时段跑赢债（5 段里）")
    print("=" * 100)
    print(f"  {'D红利':>5} {'B债':>5} {'E股票':>5} | {'跑赢段':>7} | "
          f"{'最差段年化':>10} | {'最深回撤':>9} | {'最小超额':>9}")
    print("  " + "-" * 78)
    for _, r in d.sort_values(["n_beat", "min_excess"], ascending=False).iterrows():
        print(f"  {r.wD*100:4.0f}% {r.wB*100:4.0f}% {r.wE*100:4.0f}% | "
              f"{int(r.n_beat)}/{int(r.n_period):<5} | {r.min_cagr*100:9.2f}% | "
              f"{r.max_mdd*100:8.2f}% | {r.min_excess:+8.2f}pp")

    print("\n" + "=" * 100)
    print("  三 · 前后两半（更长时段，噪声更小）")
    print("=" * 100)
    split = pd.Timestamp("2020-12-31")
    gh = {"前半 2013-12~2020-12": grid[grid <= split],
          "后半 2021-01~2026-11": grid[grid > split]}
    print(f"  {'D红利':>5} {'B债':>5} {'E股票':>5} | "
          f"{'前半年化':>9} {'前半回撤':>9} {'中债':>7} | "
          f"{'后半年化':>9} {'后半回撤':>9} {'中债':>7} | {'两段都赢债':>9}")
    print("  " + "-" * 100)
    half_rows = []
    for wD, wE in CANDIDATES:
        wB = round(1.0 - wD - wE, 10)
        ms = [run_one(wD, wE, grid, d_ret, e_ret, e_sig, bond_w, g)
              for g in gh.values()]
        both = all(m["beat_bond"] for m in ms)
        half_rows.append({"wD": wD, "wB": wB, "wE": wE, "both_beat": both,
                          "h1_cagr": ms[0]["cagr"], "h1_mdd": ms[0]["mdd"],
                          "h2_cagr": ms[1]["cagr"], "h2_mdd": ms[1]["mdd"],
                          "h1_bond": ms[0]["bond_cagr"], "h2_bond": ms[1]["bond_cagr"]})
        print(f"  {wD*100:4.0f}% {wB*100:4.0f}% {wE*100:4.0f}% | "
              f"{ms[0]['cagr']*100:8.2f}% {ms[0]['mdd']*100:8.2f}% {ms[0]['bond_cagr']*100:6.2f}% | "
              f"{ms[1]['cagr']*100:8.2f}% {ms[1]['mdd']*100:8.2f}% {ms[1]['bond_cagr']*100:6.2f}% | "
              f"{'是' if both else '否':>9}")
    hd = pd.DataFrame(half_rows)

    print("\n" + "=" * 100)
    print("  四 · 全程（2013-12-20~2026-11-27，12.94 年）")
    print("=" * 100)
    full_m = []
    for wD, wE in CANDIDATES:
        wB = round(1.0 - wD - wE, 10)
        m = run_one(wD, wE, grid, d_ret, e_ret, e_sig, bond_w, grid)
        full_m.append((wD, wB, wE, m))
    print(f"  {'D红利':>5} {'B债':>5} {'E股票':>5} | {'年化':>8} {'回撤':>9} {'Calmar':>7} | "
          f"{'3年负':>9} {'最差3年':>9} | {'年换手':>7} {'中债':>7}")
    print("  " + "-" * 100)
    for wD, wB, wE, m in full_m:
        print(f"  {wD*100:4.0f}% {wB*100:4.0f}% {wE*100:4.0f}% | "
              f"{m['cagr']*100:7.2f}% {m['mdd']*100:8.2f}% {m['calmar']:7.3f} | "
              f"{int(m['r3_neg']):>4}/{int(m['r3_n']):<4} {m['r3_min']*100:8.2f}% | "
              f"{m.get('turnover_yr', float('nan')):7.2f} {m['bond_cagr']*100:6.2f}%")

    # ---------------------------------------------------------------- 结论
    print("\n" + "=" * 100)
    print("  五 · 结论（由上面的数字直接读出，不额外加工）")
    print("=" * 100)
    stable = hd[hd["both_beat"]]
    print(f"  前后两半都跑赢同额中债的比例：{len(stable)} / {len(hd)} 个")
    for _, r in stable.iterrows():
        nb = int(d[(d.wD == r.wD) & (d.wE == r.wE)]["n_beat"].iloc[0])
        print(f"    D{r.wD*100:.0f}/B{r.wB*100:.0f}/E{r.wE*100:.0f}  "
              f"前半 {r.h1_cagr*100:.2f}%（中债 {r.h1_bond*100:.2f}%）  "
              f"后半 {r.h2_cagr*100:.2f}%（中债 {r.h2_bond*100:.2f}%）  "
              f"5 个子时段跑赢 {nb}/5")
    print("\n  读法提醒：子时段只有 2~4 年，年化噪声很大，单段跑赢/跑输不足为凭；")
    print("  要看的是「几个时段都成立」，以及最差那一段的超额是不是还是正的。")

    if args.json:
        Path(args.json).write_text(json.dumps({
            "window": [str(grid[0].date()), str(grid[-1].date())],
            "pace": [PACE_BUY, PACE_SELL],
            "periods": [p[0] for p in PERIODS],
            "by_period": rows,
            "halves": half_rows,
            "full": [{"wD": wD, "wB": wB, "wE": wE, **m} for wD, wB, wE, m in full_m],
        }, ensure_ascii=False, indent=2, default=float), encoding="utf-8")
        print(f"\n  JSON 已存 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
