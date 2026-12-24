"""规则拆解：「低估多买」与「高估不买」两半，到底哪半真在起作用

用户规则有两条腿：
    ① 低估时多买（dca_mult 最高 2.0）
    ② 高估时不买 / 卖出（dca_mult ≥70 时为 0）

但新机制里灵活仓总额 F_val 是**硬上限**：Σwant 不得超过 F_val。而不择时组（B）的
目标本来就是「灵活仓全额」。于是可能出现一个尴尬事实：

    **B 已经顶在 F_val 上了，A 想「多买」也买不进去 —— 第①条腿是空转的。**

如果这是真的，那用户的策略实际上只剩「高估时不买/卖」这一半在起作用。这必须查清楚，
否则「验证策略是否有效」会得出错误归因。

预登记判据（先写死再跑）
------------------------
对每个月比较 A 与 B 的**实际股票市值占比**（`eq_ratio`，不是「想买多少」的目标值）：
    · A实际持股 > B实际持股  → 「低估多买」真的多买到了
    · A实际持股 < B实际持股  → 「高估不买/卖」真的少买了
    · A实际持股 = B实际持股  → 这个月两条腿都没差别
统计 13 年里三类月份各占多少，并统计（A 实际持股 − B 实际持股）的分布。

⚠ 口径警告：引擎的 `eq_target_hist` 记录的是**封顶前的目标**，mult>1 时会出现
131% 这种不可能实现的数字。首版诊断正是误用目标值，得出「低估多买起作用
46~85%」的错误结论；改用实际持仓后才得到正确结论（见 docstring 下方「实测结论」）。

自检
----
    ① 分位恒为 10（极度低估）时，A 的实际持股必须 ≥ B 的实际持股（否则「多买」逻辑本身坏了）
    ② 分位恒为 90（极度高估）时，A 的实际持股必须 = 0 且 < B 的实际持股
    ③ 分位恒为 50（中性）时，A 与 B 的实际持股必须相同
不通过则结论不可用。

实测结论（2026-12-24 全量跑出）
------------------------------
自检①通过，但通过的方式很关键：分位恒 10 时 A 实际持股 65.02% vs B 65.02%
——**完全相同**，即即使极度便宜，A 也无法比 B 多买一分钱。原因是 B 的目标本来就
是「灵活仓全额」，而 Σwant 受 F_val 硬上限约束。89 个行业逐月实际持股差
（A − B）中位 **−8.60pp、范围 −40.73pp ~ −0.11pp、全部为负**；多指数组合上
「多买」月份占比 0.0%~51.9%，C1/C4/C6 为 0。因此：

    **「低估多买」这半条规则在当前机制下完全空转，策略实际只靠「高估不买/卖」
    这一半在工作。** 要让它真正工作，必须先改掉「灵活仓硬上限」这个设定。

用法：
    .venv/bin/python scripts/strategy_rule_decomposition.py
    .venv/bin/python scripts/strategy_rule_decomposition.py --json data/cache/rule_decomp.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import portfolio_ratio_optimizer as pro    # noqa: E402
import portfolio_flex_ratio as fx          # noqa: E402
import strategy_validity_test as svt       # noqa: E402

WD = svt.WD
BOND_FLOOR = svt.BOND_FLOOR
COST_INDEX = svt.COST_INDEX


def monthly_equity_share(r, grid):
    """实际股票市值占组合总值的比重，按月取样。

    注意：引擎的 `eq_target_hist` 记录的是**封顶前的目标**（「想买多少」），
    在 mult>1 时会出现 131% 这种不可能实现的数字。要判断「低估多买到底有没有
    真的多买到」，必须比**实际持仓**，因此这里取 `eq_ratio`（每周真实股票市值/总值）
    的月初值。首版诊断正是误用了目标值，被自检①的 131.78% 抓出来。
    """
    eq = np.asarray(r["eq_ratio"], dtype=float)
    mask = np.array([(i == 0) or (grid[i].month != grid[i - 1].month) for i in range(len(grid))])
    return eq[mask]


def target_series(wD, grid, d_ret, e_ret, e_sig, bond_ret, mult_fn, alloc="equal"):
    """跑一遍并取出「每月实际股票市值占比」与「组合总值」。"""
    r = fx.run_portfolio_flex(wD, grid, d_ret, e_ret, e_sig, bond_ret,
                              pace_buy=svt.PACE_BUY, pace_sell=0.20,
                              mult_fn=mult_fn, alloc=alloc)
    return monthly_equity_share(r, grid), r["eq_ratio"], r["values"]


def monthly_mask(grid):
    return np.array([(i == 0) or (grid[i].month != grid[i - 1].month) for i in range(len(grid))])


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default=svt.START)
    ap.add_argument("--end", default=svt.END)
    ap.add_argument("--json", default=str(ROOT / "data" / "cache" / "rule_decomp.json"))
    args = ap.parse_args(argv)

    grid = pd.date_range(pd.Timestamp(args.start), pd.Timestamp(args.end), freq="W-FRI")
    print("=" * 108)
    print("  规则拆解：「低估多买」与「高估不买」两半，到底哪半真在起作用")
    print("=" * 108)
    print(f"  窗口 {grid[0].date()} ~ {grid[-1].date()}，{len(grid)} 周；底仓 {WD*100:.0f}% 红利低波，"
          f"债券压舱 {BOND_FLOOR*100:.0f}%，灵活仓 {(1-WD-BOND_FLOOR)*100:.0f}%")
    print("  A = 估值信号驱动（你的规则）；B = 估值信号不参与（灵活仓目标恒定全额）")
    print("  逐月比较两者的**实际股票市值占比**：A>B 才是「多买」真的买到了，A<B 才是「高估不买」真的少买了")

    d_ret, dsrc = svt.dividend_leg(grid)
    bond_w = svt.bond_weekly(grid)
    universe, dropped = svt.sector_universe(grid[0])
    legs = {}
    for code, name, vstyle, cl, pe, pb in universe:
        legs[code] = svt.build_leg(code, name, vstyle, cl, pe, pb, grid)
    print(f"  可用行业/策略指数 {len(legs)} 只；红利低波股息口径 {dsrc}")

    # ---------- 自检 ----------
    print("\n" + "=" * 108)
    print("  【自检】确认「多买 / 不买」两条腿各自的行为正确（不通过则结论不可用）")
    print("=" * 108)
    ok = True
    code0 = list(legs)[0]
    leg0 = legs[code0]
    for label, flat, cond in [("① 分位恒 10（极便宜）", 10.0, "ge"),
                              ("② 分位恒 90（极贵）", 90.0, "zero"),
                              ("③ 分位恒 50（中性）", 50.0, "eq")]:
        sig = pd.Series(flat, index=grid)
        tA, _, _ = target_series(WD, grid, d_ret, [leg0["ret"]], [sig], bond_w, mult_fn=None)
        tB, _, _ = target_series(WD, grid, d_ret, [leg0["ret"]], [sig], bond_w,
                                  mult_fn=lambda p: 1.0)
        n = min(len(tA), len(tB))
        tA, tB = np.asarray(tA)[:n], np.asarray(tB)[:n]
        if cond == "ge":
            good = bool(np.all(tA >= tB - 1e-9))
            detail = f"A实际持股均值 {tA.mean()*100:.2f}% vs B实际持股均值 {tB.mean()*100:.2f}%"
        elif cond == "zero":
            good = bool(np.all(tA <= 1e-9) and np.all(tA < tB - 1e-9))
            detail = f"A实际持股均值 {tA.mean()*100:.2f}% vs B实际持股均值 {tB.mean()*100:.2f}%"
        else:
            good = bool(np.allclose(tA, tB, atol=1e-9))
            detail = f"A实际持股均值 {tA.mean()*100:.2f}% vs B实际持股均值 {tB.mean()*100:.2f}%"
        ok &= good
        print(f"  {label:<22} {detail}  → {'OK' if good else '失败'}")
    print(f"  自检总体：{'全部通过' if ok else '有失败项，结论不可用'}")
    if not ok:
        return 1

    # ---------- 逐月拆解 ----------
    print("\n" + "=" * 108)
    print("  逐月拆解：13 年里「多买起作用」与「高估不买起作用」各占多少")
    print("=" * 108)
    print(f"  {'指数':<20} | {'总月数':>6} | {'A>B 多买':>10}{'A<B 不买':>10}{'相等':>8} | "
          f"{'A持股均':>9}{'B持股均':>9}{'差':>8}")
    print("  " + "-" * 92)
    rows = []
    for code, leg in legs.items():
        tA, rA_eq, _ = target_series(WD, grid, d_ret, [leg["ret"]], [leg["sig"]], bond_w, mult_fn=None)
        tB, rB_eq, _ = target_series(WD, grid, d_ret, [leg["ret"]], [leg["sig"]], bond_w,
                                     mult_fn=lambda p: 1.0)
        n = min(len(tA), len(tB))
        tA, tB = np.asarray(tA)[:n], np.asarray(tB)[:n]
        up = int((tA > tB + 1e-9).sum())
        dn = int((tA < tB - 1e-9).sum())
        eq = n - up - dn
        print(f"  {leg['name']:<20} | {n:6d} | {up:4d}({up/n*100:4.1f}%){dn:4d}({dn/n*100:4.1f}%)"
              f"{eq:4d}({eq/n*100:3.0f}%) | {tA.mean()*100:8.2f}%{tB.mean()*100:8.2f}%"
              f"{(tA.mean()-tB.mean())*100:+7.2f}pp")
        rows.append(dict(code=code, name=leg["name"], n=n, up=up, dn=dn, eq=eq,
                         a_mean=float(tA.mean()), b_mean=float(tB.mean()),
                         up_pct=up / n * 100, dn_pct=dn / n * 100))

    up_tot = np.array([r["up_pct"] for r in rows])
    dn_tot = np.array([r["dn_pct"] for r in rows])
    diff = np.array([(r["a_mean"] - r["b_mean"]) * 100 for r in rows])
    print("  " + "-" * 92)
    print(f"\n  ★ 汇总（{len(rows)} 个行业）：")
    print(f"     「低估多买」起作用的月份占比   中位 {np.median(up_tot):.2f}%   "
          f"最大 {up_tot.max():.2f}%   为 0 的行业数 {int((up_tot == 0).sum())}/{len(rows)}")
    print(f"     「高估不买」起作用的月份占比   中位 {np.median(dn_tot):.2f}%   "
          f"最大 {dn_tot.max():.2f}%   为 0 的行业数 {int((dn_tot == 0).sum())}/{len(rows)}")
    print(f"     A 目标股票仓 − B 目标股票仓    中位 {np.median(diff):+.2f}pp   "
          f"范围 {diff.min():+.2f}pp ~ {diff.max():+.2f}pp")
    print()
    print("  读法：若「多买」占比恒为 0，说明灵活仓封顶让「低估多买」这半条规则完全空转 ——")
    print("        你的策略实际只靠「高估不买/卖」这一半在工作。")
    print("        若「多买」有非零占比，说明在部分时点它确实多买了，需要看它带来多少收益。")

    # ---------- 多腿组合上的同一问题 ----------
    print("\n" + "=" * 108)
    print("  同一问题在多指数组合上（你实际是多只一起买，资金有限）")
    print("=" * 108)
    print(f"  {'组合':<34} | {'A>B 多买':>12}{'A<B 不买':>12} | {'A持股均':>9}{'B持股均':>9}{'差':>8}")
    print("  " + "-" * 92)
    combo_rows = []
    for label, codes in svt.COMBOS.items():
        cs = [c for c in codes if c in legs]
        if len(cs) < 2:
            print(f"  {label[:32]:<34} | 可用标的不足，跳过"); continue
        e_ret = [legs[c]["ret"] for c in cs]
        e_sig = [legs[c]["sig"] for c in cs]
        tA, _, _ = target_series(WD, grid, d_ret, e_ret, e_sig, bond_w, mult_fn=None)
        tB, _, _ = target_series(WD, grid, d_ret, e_ret, e_sig, bond_w, mult_fn=lambda p: 1.0)
        n = min(len(tA), len(tB))
        tA, tB = np.asarray(tA)[:n], np.asarray(tB)[:n]
        up = int((tA > tB + 1e-9).sum()); dn = int((tA < tB - 1e-9).sum())
        print(f"  {label[:32]:<34} | {up:4d}({up/n*100:5.1f}%)  {dn:4d}({dn/n*100:5.1f}%)  | "
              f"{tA.mean()*100:8.2f}%{tB.mean()*100:8.2f}%{(tA.mean()-tB.mean())*100:+7.2f}pp")
        combo_rows.append(dict(combo=label, codes=cs, n=n, up=up, dn=dn,
                               up_pct=up / n * 100, dn_pct=dn / n * 100,
                               a_mean=float(tA.mean()), b_mean=float(tB.mean())))

    out = dict(window=dict(start=str(grid[0].date()), end=str(grid[-1].date()), weeks=len(grid)),
               basis=dict(wD=WD, bond_floor=BOND_FLOOR, pace_buy=svt.PACE_BUY, pace_sell=0.20,
                          dca_mult=pro.DCA_MULT, cost_index=COST_INDEX),
               sanity=dict(passed=bool(ok)),
               sectors=rows, combos=combo_rows,
               summary=dict(up_pct_median=float(np.median(up_tot)),
                            up_pct_max=float(up_tot.max()),
                            up_zero_sectors=int((up_tot == 0).sum()),
                            dn_pct_median=float(np.median(dn_tot)),
                            dn_pct_max=float(dn_tot.max()),
                            target_diff_median_pp=float(np.median(diff))))
    Path(args.json).parent.mkdir(parents=True, exist_ok=True)
    Path(args.json).write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(f"\n  JSON 已存 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
