# -*- coding: utf-8 -*-
"""股票池换一组，结论会不会变？（预登记，2026-12-24）

为什么写这个脚本
----------------
`portfolio_ratio_stable.py` 给出一个很干净的结论：红利+债（D20~D60 / E0）是唯一
在 5 个互不重叠子时段里**全部跑赢同额中债**的结构，一旦加入股票仓（E>0），
「5 段全胜」就破功，且股票仓越大越不稳。

但这个结论有一个显而易见的反驳：**是不是我选的 5 只指数不好？** 现行 E 池是
沪深300 / 中证500 / 全指可选 / 中证医药卫生 / 中证信息技术，其中医药与消费行业
指数在 2021-2026 跌幅极大，很可能是它们拖累了股票仓，而不是「低估定投」本身无效。
用户此前反复质疑的正是这一类「你的输入选错了」，所以必须自己先拆。

本脚本在**完全相同的引擎与口径**下，只替换股票池构成，对比四类：
  V1 现行五只（宽基2 + 行业3）              —— 基准
  V2 只用宽基：沪深300 + 中证500
  V3 只用红利类 + 宽基：红利低波 + 沪深300 + 中证500
  V4 现行五只剔除医药：沪深300/中证500/全指可选/中证信息技术
  V5 只用行业：全指可选 + 中证医药卫生 + 中证信息技术

同时修正一处数据缺陷：现行 E 池里**中证医药卫生与中证信息技术没有股息率来源**，
被塞了「假设 2.0%/年」，属于无来源假设（已在 optimizer 的 notes 里披露）。本脚本
用 `sit.load_div_yield` 的三级回退（真实历史股息率 → 蛋卷当前股息率 → 2.0% 假设）
并**逐只打印用了哪一级**，让口径透明。

用法
----
    .venv\\Scripts\\python.exe scripts\\portfolio_pool_variants.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import small_index_timing_backtest as sit  # noqa: E402
import portfolio_ratio_optimizer as pro  # noqa: E402

# 预登记的股票池变体（写死，不看完结果再挑）
POOLS = {
    "V1 现行五只(宽基2+行业3)": ["SH000300", "SH000905", "SH000989", "CSI000933", "CSI000935"],
    "V2 只用宽基300+500": ["SH000300", "SH000905"],
    "V3 只用沪深300": ["SH000300"],
    "V4 剔除医药": ["SH000300", "SH000905", "SH000989", "CSI000935"],
    "V5 只用行业": ["SH000989", "CSI000933", "CSI000935"],
}
# 预登记的候选比例（围绕 stable.py 的稳健区间）
CANDIDATES = [
    (0.20, 0.00), (0.20, 0.10), (0.20, 0.20), (0.20, 0.30),
    (0.30, 0.00), (0.30, 0.10), (0.30, 0.20),
    (0.40, 0.00), (0.40, 0.10), (0.40, 0.20),
    (0.50, 0.00), (0.50, 0.10),
    (0.00, 0.10), (0.00, 0.20), (0.00, 0.30),
]
PERIODS = [
    ("P1 2013-12~2016-12", "2013-12-20", "2016-12-31"),
    ("P2 2017-01~2019-12", "2017-01-01", "2019-12-31"),
    ("P3 2020-01~2021-12", "2020-01-01", "2021-12-31"),
    ("P4 2022-01~2024-12", "2022-01-01", "2024-12-31"),
    ("P5 2025-01~2026-11", "2025-01-01", "2026-11-27"),
]
PACE_BUY, PACE_SELL = 0.50, 0.20
split = pd.Timestamp("2020-12-31")


def bond_cagr_on(grid, bond_ret):
    v, vals = 100.0, []
    for T in grid:
        wk = T.to_period("W")
        if wk in bond_ret.index:
            v *= (1.0 + float(bond_ret.loc[wk]))
        vals.append(v)
    return sit.cagr(vals, grid), sit.mdd(vals)


def main():
    grid = pd.date_range(pro.START_DEFAULT, pro.END, freq="W-FRI")
    d_tri, e_legs_all, bond_w, notes = pro.load_assets()
    print("=" * 100)
    print("  股票池换一组，结论会不会变？（预登记）")
    print("=" * 100)
    for n in notes:
        print("  " + n)
    d_ret = pro.net_weekly_return(d_tri)
    by_code = {l[0]: l for l in e_legs_all}

    # 逐只打印股息口径（数据透明）
    print("\n  逐只股息口径：")
    div_src = {}
    for code, name, tag in pro.E_POOL:
        dy, dc, src = sit.load_div_yield(code)
        div_src[code] = src
        print(f"    {name:<12} {src}")
    print(f"    {pro.D_NAME:<12} {div_src.get('CSIH30269', '（红利池）')}")

    sub_grids = {}
    for name, a, b in PERIODS:
        g = grid[(grid >= pd.Timestamp(a)) & (grid <= pd.Timestamp(b))]
        if len(g) >= 60:
            sub_grids[name] = g
    gh = {"前半 2013-12~2020-12": grid[grid <= split],
          "后半 2021-01~2026-11": grid[grid > split]}

    summary_rows = []
    for pname, codes in POOLS.items():
        legs = [by_code[c] for c in codes if c in by_code]
        missing = [c for c in codes if c not in by_code]
        if missing:
            print(f"\n  !! {pname} 缺缓存：{missing}")
        e_ret = [pro.net_weekly_return(l[3]) for l in legs]
        e_sig_full = [pro.build_signal(l[0], grid) for l in legs]
        print("\n" + "=" * 100)
        print(f"  {pname}   标的：{[l[1] for l in legs]}")
        print("=" * 100)

        def run(wD, wE, g, pb=PACE_BUY, ps=PACE_SELL):
            esig = [s.reindex(g).ffill() for s in e_sig_full]
            res = pro.run_portfolio(wD, wE, g, d_ret, e_ret, esig, bond_w,
                                    pace_buy=pb, pace_sell=ps)
            m = pro.full_metrics(res, g)
            bc, bd = bond_cagr_on(g, bond_w)
            m["bond_cagr"] = bc
            m["beat_bond"] = bool(m["cagr"] > bc)
            m["excess_pp"] = (m["cagr"] - bc) * 100.0
            return m

        print(f"  {'D红利':>5} {'B债':>5} {'E股票':>5} | "
              f"{'全程年化':>8} {'回撤':>9} {'3年负':>9} {'最差3年':>8} | "
              f"{'前半年化':>8} {'后半年化':>8} {'后半中债':>8} | "
              f"{'5段跑赢':>7} {'最小超额':>8}")
        print("  " + "-" * 112)
        for wD, wE in CANDIDATES:
            wB = round(1.0 - wD - wE, 10)
            mf = run(wD, wE, grid)
            mh1 = run(wD, wE, list(gh.values())[0])
            mh2 = run(wD, wE, list(gh.values())[1])
            per = [run(wD, wE, g) for g in sub_grids.values()]
            nb = sum(1 for m in per if m["beat_bond"])
            mine = min(m["excess_pp"] for m in per)
            print(f"  {wD*100:4.0f}% {wB*100:4.0f}% {wE*100:4.0f}% | "
                  f"{mf['cagr']*100:7.2f}% {mf['mdd']*100:8.2f}% "
                  f"{int(mf['r3_neg']):>4}/{int(mf['r3_n']):<4} {mf['r3_min']*100:7.2f}% | "
                  f"{mh1['cagr']*100:7.2f}% {mh2['cagr']*100:7.2f}% "
                  f"{mh2['bond_cagr']*100:7.2f}% | "
                  f"{nb:>4}/5 {mine:+7.2f}pp")
            summary_rows.append({"pool": pname, "wD": wD, "wB": wB, "wE": wE,
                                 "full_cagr": mf["cagr"], "full_mdd": mf["mdd"],
                                 "r3_neg": mf["r3_neg"], "r3_n": mf["r3_n"],
                                 "r3_min": mf["r3_min"],
                                 "h1_cagr": mh1["cagr"], "h2_cagr": mh2["cagr"],
                                 "h2_bond": mh2["bond_cagr"],
                                 "n_beat": nb, "min_excess_pp": mine})

    print("\n" + "=" * 100)
    print("  跨池汇总：同一比例在不同股票池下，「5 段全胜」是否成立")
    print("=" * 100)
    sd = pd.DataFrame(summary_rows)
    piv = sd.pivot_table(index=["wD", "wE"], columns="pool", values="n_beat")
    print("  （单元格 = 5 个子时段里跑赢同额中债的段数）")
    print(piv.to_string())
    print("\n  跨池汇总：全程年化（%）")
    piv2 = sd.pivot_table(index=["wD", "wE"], columns="pool", values="full_cagr")
    print((piv2 * 100).round(2).to_string())
    print("\n  跨池汇总：全程回撤（%）")
    piv3 = sd.pivot_table(index=["wD", "wE"], columns="pool", values="full_mdd")
    print((piv3 * 100).round(2).to_string())

    print("\n  读法：若「5 段全胜」只在某个特定股票池出现，说明结论依赖选池，不可靠；")
    print("        若在多个池都成立，说明结论不依赖选池。")


if __name__ == "__main__":
    main()
