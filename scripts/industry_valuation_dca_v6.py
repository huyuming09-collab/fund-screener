# -*- coding: utf-8 -*-
"""
v6：把「低估定投」与债仓拼起来，能否做到「至少不负、不低于债券」（2026-12-24）

为什么做这一层：v3~v5 已把「低估定投」单独测透了——纯股票腿 100 只标的、
月预算固定、估值分位定分配，8.9 年 IRR 5.54%、TWR 3.87%、回撤 −12.0%，
但 2021→2024 那个 3 年窗口仍然是负（−1.37%），且 7 个滚动 3 年窗口里 2 个跑输同额中债。

用户要的不是「单一策略永不亏损」（数学上不可能），而是**一个组合**能否做到：
  断言① 至少不会负收益（任一 3 年窗口 IRR ≥ 0）
  断言② 年化不会低于债券（任一 3 年窗口 IRR ≥ 同额中债）

所以本脚本把股票腿与债券腿按固定比例合成，逐月投入，看两句话在什么仓位下成立。

口径（预登记，见 docs/34）：
  · 网格 465 周（2018-01-05 → 2026-11-27），月投入 1 元，按 w_equity : (1−w_equity) 分到两条腿；
    两腿各自计息计费，组合总值 = 股票腿市值 + 债券腿市值
  · 股票腿：v3 净化宇宙（100 只，剔除「发布日晚于回测起点」与「伪造起点」的污染）
  · 债券腿：中债-新综合财富指数（CBA00101.CS）月度收益按周推进，扣 0.30%/年管理费
  · 基准：同额资金全部买中债新综合财富（同 IRR 口径）
  · 评价指标：资金加权 IRR（v2.irr）为主，辅以 TWR、最大回撤、滚动 3 年窗口

实现要点（2026-12-24 踩过的坑，勿再犯）：
  1. run_dca 返回的 values 是**含累计投入的组合总值**，不是单位净值。
     做混合前必须先经 unit_nav() 换算，否则会算出 40% 的荒谬 IRR。
  2. unit_nav 的链式公式必须与记账约定一致：V_i = V_{i-1}·g_i + F_i，
     故 g_i = (V_i − F_i)/V_{i-1}。初版写成 V_i/(V_{i-1}+F_i) 会系统性低估。
  3. 混合结果的一致性校验：w_equity=1.0 时组合 IRR 必须与股票腿独立计算逐位相同。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import industry_valuation_backtest as ivb              # noqa: E402
import industry_valuation_dca_v2 as v2                 # noqa: E402
import industry_valuation_dca_v3 as v3                 # noqa: E402

BOND_FEE_ANNUAL = v2.BOND_FEE_ANNUAL      # 0.30%/年，与 v2 的债券基准同费率
W_LIST = [0.0, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 1.0]


def bond_path(bond_monthly: pd.Series, grid: pd.DatetimeIndex):
    """把月度债券收益按周推进，得到债券腿**单位净值指数**（费后）。

    必须与 v2.bench_same_flows_bond 同节奏：每周把当月收益按 (1+y)**(1/4.33) 计入，
    再扣周管理费。若改为「每笔现金流推进一次」，月收益会被少算约 4.33 倍。
    """
    b = bond_monthly
    nav = []
    v = 1.0
    for idx, T in enumerate(grid):
        if idx > 0:
            y = b.get(pd.Period(T, "M"), np.nan)
            if not np.isnan(y) and v > 0:
                v *= (1.0 + y) ** (1 / 4.33)
            v *= (1.0 - BOND_FEE_ANNUAL / 52)
        nav.append(v)
    return np.asarray(nav, dtype=float)


def unit_nav(values, added):
    """把「组合总值路径 + 逐期新增资金」换算成**单位净值指数**（链式 TWR）。

    run_dca 返回的 values 是**含累计投入的组合总值**，不是单位净值；
    直接拿它当净值做混合会严重高估（早期 V 很小 → 除出巨量份额）。

    推导（必须与 run_dca / run_blend 的记账方式一致）：
      在第 i 期，存量先按净值增长 g_i，然后当期新增资金 F_i 立即按 nav_i 买入：
        V_i = V_{i-1} · g_i + F_i      →      g_i = (V_i − F_i) / V_{i-1}
      于是 nav_i = nav_{i-1} · g_i。

    **2026-12-24 修正**：初版写成 nav[i] = nav[i-1]·V_i/(V_{i-1}+F_i)，那是「期初投入
    并计息」的另一套约定，与本脚本的记账不符，会**系统性低估**股票腿净值
    （每期误差 = −F·(g−1)/(V+F)，在真实周度增长下约 0.2~1%/全样本）。
    单元测试 `test_unit_nav_known_growth` 抓住了它。

    注：`v2.twr()` 用的是「期初投入并计息」那套约定，与 run_dca 的记账不一致，
    因此 v2/v3/v4/v5 报告里的 TWR 也存在同方向的小幅低估（量级 ~0.1pp/年），
    不影响 IRR 结论。本脚本的组合口径以 IRR 为准。
    """
    vals = np.asarray(values, dtype=float)
    add = np.asarray(added, dtype=float)
    nav = np.ones(len(vals))
    for i in range(1, len(vals)):
        prev = vals[i - 1]
        if prev > 0:
            g = (vals[i] - add[i]) / prev
            nav[i] = nav[i - 1] * g if g > 0 else nav[i - 1]
        else:
            nav[i] = nav[i - 1]
    return nav


def run_blend(eq_nav, added, bd_nav, grid, w_equity):
    """把股票腿**单位净值指数**与债券腿**单位净值指数**按 w_equity 逐月投入混合。

    每月投入 added[i]：w_equity 买股票腿份额，(1−w_equity) 买债券腿份额。
    返回组合总值路径、现金流、投入合计、期末市值、IRR、最大回撤。
    """
    eq = np.asarray(eq_nav, dtype=float)
    bd = np.asarray(bd_nav, dtype=float)
    add = np.asarray(added, dtype=float)
    n = len(grid)
    units_eq = 0.0
    units_bd = 0.0
    vals = []
    flows = []
    for i in range(n):
        added_i = float(add[i])
        if added_i > 0:
            units_eq += added_i * w_equity / eq[i]
            units_bd += added_i * (1.0 - w_equity) / bd[i]
            flows.append((grid[i], -added_i))
        vals.append(units_eq * eq[i] + units_bd * bd[i])
    vals = np.asarray(vals, dtype=float)
    invested = float(add.sum())
    end_value = float(vals[-1])
    flows2 = flows + [(grid[-1], end_value)]
    irr = v2.irr(flows2) if flows else float("nan")
    peak = np.maximum.accumulate(vals)
    dd = vals / peak - 1.0
    return {
        "values": vals,
        "flows": flows2,
        "invested": invested,
        "end_value": end_value,
        "irr": float(irr),
        "max_dd": float(dd.min()) if len(dd) else float("nan"),
        "w_equity": float(w_equity),
    }


def _slice_window(eq_nav, eq_added, bd_nav, grid, yr):
    """取出 [yr-01-01, yr+3-01-01) 子窗口，并把两条腿各自归一到 1。"""
    s0, s1 = pd.Timestamp(f"{yr}-01-01"), pd.Timestamp(f"{yr+3}-01-01")
    m = np.asarray((grid >= s0) & (grid < s1))
    if m.sum() < 100:
        return None
    g2 = grid[m]
    e2 = eq_nav[m] / eq_nav[m][0]
    b2 = bd_nav[m] / bd_nav[m][0]
    a2 = [a for a, k in zip(eq_added, m) if k]
    return g2, e2, b2, a2


def main():
    indices = ivb.load_web_indices()
    grid = pd.date_range(v3.START, v3.END, freq="W-FRI")
    print(f"[网格] {len(grid)} 个决策周 {grid[0].date()} → {grid[-1].date()}")
    bm = v2.bond_monthly_return()

    clean, audit, excluded = v3.build_clean_universe(indices, verbose=False)
    print(f"[宇宙] 原始 {len(indices)} 只 → 净化后 {len(clean)} 只（剔除 {len(excluded)} 只）")

    comp_pct_s, close_at = v3.prep(clean, grid)
    r_eq = v2.run_dca(clean, comp_pct_s, close_at, grid,
                      cash_yield=bm, mode="A", cash_accrues=True)
    eq_values = np.asarray(r_eq["values"], dtype=float)
    # run_dca 的逐期新增资金序列：由现金流还原（flows 里存的是负号投入）
    flow_map = {t: -c for t, c in r_eq["flows"][:-1]}
    eq_added = [float(flow_map.get(T, 0.0)) for T in grid]
    eq_nav = unit_nav(eq_values, eq_added)
    bd_nav = bond_path(bm, grid)

    eq_alone_irr = float(r_eq["irr"])
    bond_leg_irr = v2.irr([(grid[i], -a) for i, a in enumerate(eq_added) if a > 0]
                          + [(grid[-1], bd_nav[-1] * 0.0 + eq_values[-1])])  # 占位，下方用真实基准
    b_bond_full = v2.bench_same_flows_bond(r_eq["flows"], bm, grid)
    bond_leg_irr = float(b_bond_full["irr"])

    print("=" * 122)
    print(f"股票腿（净化宇宙 {len(clean)} 只，v3 口径A）：IRR {eq_alone_irr*100:.2f}%｜"
          f"TWR {r_eq['twr']*100:.2f}%｜回撤 {r_eq['mdd']*100:.1f}%｜"
          f"单位净值末值 {eq_nav[-1]:.4f}")
    print(f"债券腿（中债新综合财富，费后 {BOND_FEE_ANNUAL*100:.2f}%/年）："
          f"单位净值末值 {bd_nav[-1]:.4f}｜同额资金全买债 IRR {bond_leg_irr*100:.2f}%")
    print("=" * 122)
    print("一、股债合成（月投入 1 元，按 w_equity : (1−w_equity) 分配）")
    print("=" * 122)
    print(f"  {'股:债':<10} {'组合IRR':>9} {'组合回撤':>9} {'同额中债IRR':>11} {'组合−中债':>10} {'3年负窗口':>10} {'3年跑输债':>10}")
    rows = {}
    for w in W_LIST:
        bl = run_blend(eq_nav, eq_added, bd_nav, grid, w)
        bb = v2.bench_same_flows_bond(bl["flows"], bm, grid)
        neg = below = 0
        for yr in range(2018, 2025):
            sw = _slice_window(eq_nav, eq_added, bd_nav, grid, yr)
            if sw is None:
                continue
            g2, e2, b2, a2 = sw
            bl2 = run_blend(e2, a2, b2, g2, w)
            bb2 = v2.bench_same_flows_bond(bl2["flows"], bm, g2)
            if np.isnan(bl2["irr"]):
                continue
            if bl2["irr"] < 0:
                neg += 1
            if bl2["irr"] < bb2["irr"]:
                below += 1
        rows[w] = {"blend": bl, "bench": float(bb["irr"]), "neg": neg, "below": below}
        print(f"  {round(w*100):>3}:{round((1-w)*100):<6} {bl['irr']*100:>8.2f}% {bl['max_dd']*100:>8.1f}% "
              f"{bb['irr']*100:>10.2f}% {(bl['irr']-bb['irr'])*100:>+9.2f}pp {neg:>10d} {below:>10d}")

    print()
    print("=" * 122)
    print("二、滚动 3 年窗口明细（组合IRR / 同额中债IRR）")
    print("=" * 122)
    print("  " + f"{'股:债':<10}" + "".join(f"{y}→{y+3}".rjust(13) for y in range(2018, 2025)))
    detail = {}
    for w in W_LIST:
        cells = []
        detail[w] = {}
        for yr in range(2018, 2025):
            sw = _slice_window(eq_nav, eq_added, bd_nav, grid, yr)
            if sw is None:
                cells.append("—".rjust(13))
                continue
            g2, e2, b2, a2 = sw
            bl2 = run_blend(e2, a2, b2, g2, w)
            bb2 = v2.bench_same_flows_bond(bl2["flows"], bm, g2)
            detail[w][f"{yr}→{yr+3}"] = {"blend": float(bl2["irr"]), "bench": float(bb2["irr"])}
            cells.append(f"{bl2['irr']*100:.2f}%/{bb2['irr']*100:.2f}%".rjust(13))
        print("  " + f"{round(w*100):>3}:{round((1-w)*100):<6}" + "".join(cells))

    print()
    print("=" * 122)
    print("三、用户断言的裁定（按「组合」而非「单一策略」口径）")
    print("=" * 122)
    for w in W_LIST:
        r = rows[w]
        bl, bb, neg, below = r["blend"], r["bench"], r["neg"], r["below"]
        a1 = "✓" if neg == 0 else f"✗（3年负窗口 {neg} 个）"
        a2all = "✓" if bl["irr"] >= bb else "✗"
        a2win = "✓" if below == 0 else f"✗（跑输 {below} 个）"
        print(f"  股 {round(w*100):>3}/债 {round((1-w)*100):<3} 全样本IRR {bl['irr']*100:.2f}%｜同额中债 {bb*100:.2f}%｜"
              f"断言「不负」{a1}｜断言「不低于债」全样本{a2all}、逐窗口{a2win}")

    # 一致性自检：w=1.0 必须与股票腿独立计算逐位相同
    full_eq = rows[1.0]["blend"]["irr"]
    print(f"\n[自检] w=1.0 组合 IRR {full_eq*100:.4f}% vs 股票腿独立 IRR {eq_alone_irr*100:.4f}% "
          f"→ 差 {abs(full_eq-eq_alone_irr)*100:.6f}pp")

    out = {
        "generated_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
        "grid": {"start": str(grid[0].date()), "end": str(grid[-1].date()), "n_weeks": int(len(grid))},
        "universe": {"raw": len(indices), "clean": len(clean), "excluded": len(excluded)},
        "equity_leg": {"irr": eq_alone_irr, "twr": float(r_eq["twr"]), "mdd": float(r_eq["mdd"]),
                       "unit_nav_end": float(eq_nav[-1]), "n_indices": len(clean)},
        "bond_leg": {"unit_nav_end": float(bd_nav[-1]), "fee_annual": BOND_FEE_ANNUAL,
                     "irr_same_flows": bond_leg_irr},
        "weights": W_LIST,
        "rows": {str(k): {"irr": v["blend"]["irr"], "max_dd": v["blend"]["max_dd"],
                          "invested": v["blend"]["invested"], "end_value": v["blend"]["end_value"],
                          "bench_bond_irr": v["bench"], "neg_windows": v["neg"],
                          "below_bond_windows": v["below"]}
                 for k, v in rows.items()},
        "rolling_3y": {str(k): v for k, v in detail.items()},
    }
    p = ROOT / "docs" / "industry_valuation_dca_v6_blend.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[写出] {p.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
