"""三池组合的稳健性检验与多判据最优（2026-12-24，预登记）。

为什么需要这一份：`portfolio_ratio_optimizer.py` 首轮跑出四个必须拆穿的问题——
  ① Calmar 最大化选出 D0/B90/E10（几乎纯债，年化仅比中债高 0.34pp），
     判据本身系统性偏向最低风险组合，**没有投资意义**；
  ② 「买速 1.00 最优」= 一次性建仓，否定了「定投式买入」的假设，需换起点检验是否样本巧合；
  ③ 换手极高（卖出 567 次 / 买入 213 次，按标的·月计）而买卖 0 费，
     「免费换手」会让频繁交易的策略占便宜，必须报换手率并测收费情形；
  ④ 在 E 只有 10% 时弹药约束根本不绑定，消融等于白测，需在高权益比例下重做。

本脚本做四件事（全部预登记）：
  A. 多判据最优：Calmar / 「年化≥中债+1pp 且滚动3年负≤5%」 / 「回撤≥−15%」
     ——给出各自最优，说明「最优」取决于用户更怕亏还是更想赚。
  B. 节奏结论的稳健性：换 8 个起点（2014-01/2014-07/2015-01/2016-01/2017-01/
     2018-01/2019-01/2020-01）分别跑，看「买得快是否总是更好」。
  C. 换手率与成本敏感性：报告年换手率，并测买卖各收 0.1%/0.2%/0.3% 的结果。
  D. 高权益比例下的消融（弹药约束真正绑定）。

用法：
  .venv\\Scripts\\python.exe scripts\\portfolio_ratio_robustness.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import small_index_timing_backtest as sit          # noqa: E402
import portfolio_ratio_optimizer as pro            # noqa: E402

END = pro.END
STARTS = ["2014-01-02", "2014-07-01", "2015-01-05", "2016-01-04",
          "2017-01-06", "2018-01-05", "2019-01-04", "2020-01-03"]


def bond_cagr_on(grid, bond_ret):
    v, vals = 100.0, []
    for T in grid:
        wk = T.to_period("W")
        if wk in bond_ret.index:
            v *= (1.0 + float(bond_ret.loc[wk]))
        vals.append(v)
    return sit.cagr(vals, grid), vals


def turnover(res, grid, nE):
    """年化换手率：买卖总额 / 平均组合市值 / 年数。"""
    # 用组合总值序列的均值作规模代理；买卖次数与金额需重算，这里用近似：
    # 逐月 |股票仓变动| 之和 / 平均总值 / 年数
    eq = np.array(res["eq_ratio"]) * np.array(res["values"])
    if len(eq) < 3:
        return float("nan")
    d = np.abs(np.diff(eq))
    # 月均
    yrs = (grid[-1] - grid[0]).days / 365.25
    scale = float(np.mean(res["values"]))
    return float(np.sum(d) / scale / yrs) if scale > 0 else float("nan")


def main():
    d_tri, e_legs, bond_w, notes = pro.load_assets()
    d_ret = pro.net_weekly_return(d_tri)
    e_ret = [pro.net_weekly_return(l[3]) for l in e_legs]
    print("=" * 84)
    for n in notes:
        print("  " + n)

    full_grid = pd.date_range(pro.START_DEFAULT, END, freq="W-FRI")
    e_sig_full = [pro.build_signal(l[0], full_grid) for l in e_legs]

    ok, lines, bond_cagr, bond_vals = pro.sanity_check(
        full_grid, d_ret, e_ret, [pro.build_signal(l[0], full_grid) for l in e_legs], bond_w)
    print("\n  【自检】" + ("全部通过" if ok else "有失败项"))
    for l in lines:
        print("    " + l)
    if not ok:
        return 1

    # ---------------------------------------------------------------- A
    print("\n" + "=" * 84)
    print("  A · 多判据最优（同一网格，三种「最优」定义）")
    print("=" * 84)
    rows = []
    for wD in pro.GRID_D:
        for wE in pro.GRID_E:
            if wD + wE > 1.0 + 1e-9:
                continue
            res = pro.run_portfolio(wD, wE, full_grid, d_ret, e_ret, e_sig_full,
                                    bond_w, pace_buy=1.00, pace_sell=0.35)
            m = pro.full_metrics(res, full_grid)
            m.update(wD=wD, wE=wE, wB=round(1.0 - wD - wE, 10))
            m["turnover"] = turnover(res, full_grid, len(e_ret))
            rows.append(m)
    df = pd.DataFrame(rows)
    bcr3 = sit.rolling3y(bond_vals, full_grid)
    print(f"  同额中债：年化 {bond_cagr*100:.2f}%  回撤 {sit.mdd(bond_vals)*100:.2f}%  "
          f"滚动3年负 {int((bcr3<0).sum())}/{len(bcr3)}  最差3年 {sit.fmt(bcr3.min())}")

    def show(title, sub, cols=("wD", "wB", "wE", "cagr", "mdd", "calmar", "r3_neg", "r3_n", "r3_min", "turnover")):
        print(f"\n  【{title}】")
        if sub.empty:
            print("    无满足项")
            return None
        print(f"    {'D红利':>6} {'B债':>6} {'E股票':>6} | {'年化':>7} {'回撤':>8} {'Calmar':>7} | "
              f"{'3年负':>10} {'最差3年':>8} | {'年换手':>7}")
        for _, r in sub.iterrows():
            print(f"    {r.wD*100:>5.0f}% {r.wB*100:>5.0f}% {r.wE*100:>5.0f}% | "
                  f"{r.cagr*100:>6.2f}% {r.mdd*100:>7.2f}% "
                  f"{(r.calmar if r.calmar is not None else float('nan')):>7.3f} | "
                  f"{str(r.r3_neg)+'/'+str(r.r3_n):>10} {sit.fmt(r.r3_min):>8} | "
                  f"{r.turnover:>6.2f}")
        return sub.iloc[0]

    b1 = show("判据A（预登记）：最大化 Calmar —— 已知偏向纯债，仅作对照",
              df.sort_values("calmar", ascending=False).head(5))
    sub2 = df[(df["cagr"] >= bond_cagr + 0.01) &
              (df["r3_neg"] / df["r3_n"] <= 0.05)]
    b2 = show("判据B（贴用户诉求）：年化≥中债+1pp 且 滚动3年负窗口≤5% 下最大化年化",
              sub2.sort_values("cagr", ascending=False).head(6))
    sub3 = df[df["mdd"] >= -0.15]
    b3 = show("判据C：回撤不深于 −15% 下最大化年化",
              sub3.sort_values("cagr", ascending=False).head(6))
    sub4 = df[df["mdd"] >= -0.20]
    b4 = show("判据D：回撤不深于 −20% 下最大化年化",
              sub4.sort_values("cagr", ascending=False).head(6))
    print(f"\n  → 「最优」取决于判据：A选出几乎纯债（D0/B90/E10），"
          f"B/C/D 选出的是完全不同的比例。这说明必须由用户先定目标，而不是让 Calmar 代劳。")

    # ---------------------------------------------------------------- B
    print("\n" + "=" * 84)
    print("  B · 「买得快是否总是更好」—— 换 8 个起点检验")
    print("  固定比例 D20/E30/B50；每个起点分别测 买速 0.20 / 0.50 / 1.00（卖速 0.35）")
    print("=" * 84)
    print(f"  {'起点':<12} {'年数':>5} {'中债年化':>8} | {'买速0.20':>16} {'买速0.50':>16} {'买速1.00':>16} | 谁最好")
    wins = {0.20: 0, 0.50: 0, 1.00: 0}
    for s in STARTS:
        g = pd.date_range(pd.Timestamp(s), END, freq="W-FRI")
        if len(g) < 104:
            continue
        # 每个起点都要重算信号（避免前视）
        esig = [pro.build_signal(l[0], g) for l in e_legs]
        bc, _ = bond_cagr_on(g, bond_w)
        out = {}
        for pb in (0.20, 0.50, 1.00):
            res = pro.run_portfolio(0.20, 0.30, g, d_ret, e_ret, esig, bond_w,
                                    pace_buy=pb, pace_sell=0.35)
            m = pro.full_metrics(res, g)
            out[pb] = (m["cagr"], m["mdd"])
        best = max(out, key=lambda k: out[k][0])
        wins[best] += 1
        print(f"  {s:<12} {(g[-1]-g[0]).days/365.25:>5.1f} {bc*100:>7.2f}% | "
              f"{out[0.20][0]*100:>6.2f}%/{out[0.20][1]*100:>6.2f}%  "
              f"{out[0.50][0]*100:>6.2f}%/{out[0.50][1]*100:>6.2f}%  "
              f"{out[1.00][0]*100:>6.2f}%/{out[1.00][1]*100:>6.2f}% |  {best:.2f}")
    print(f"\n  各起点最优买速的胜场：{wins}（共 {sum(wins.values())} 个起点）")
    print(f"  → 若胜场分散，说明「买得快更好」是样本巧合而非稳定结论。")

    # ---------------------------------------------------------------- C
    print("\n" + "=" * 84)
    print("  C · 换手率与交易成本敏感性")
    print("=" * 84)
    print(f"  {'方案':<26} {'年化':>7} {'回撤':>8} {'年换手':>7} {'买次':>5} {'卖次':>5}")
    for name, wD, wE, pb, ps in [
        ("D0/B90/E10 买1.00/卖0.35", 0.00, 0.10, 1.00, 0.35),
        ("D20/B50/E30 买1.00/卖0.35", 0.20, 0.30, 1.00, 0.35),
        ("D20/B50/E30 买0.20/卖0.35", 0.20, 0.30, 0.20, 0.35),
        ("D25/B45/E30 买0.35/卖0.20", 0.25, 0.30, 0.35, 0.20),
        ("D20/B40/E40 买0.50/卖0.20", 0.20, 0.40, 0.50, 0.20),
    ]:
        res = pro.run_portfolio(wD, wE, full_grid, d_ret, e_ret, e_sig_full, bond_w,
                                pace_buy=pb, pace_sell=ps)
        m = pro.full_metrics(res, full_grid)
        print(f"  {name:<26} {m['cagr']*100:>6.2f}% {m['mdd']*100:>7.2f}% "
              f"{turnover(res, full_grid, len(e_ret)):>6.2f} "
              f"{m['n_buy_m']:>5d} {m['n_sell_m']:>5d}")
    print(f"\n  说明：年换手 = Σ|股票仓逐周变动| ÷ 平均组合市值 ÷ 年数。买卖 0 费是你的指定口径，")
    print(f"  但换手越高，这个假设越关键——下面测若买卖各收费的情形。")

    # 交易成本敏感性：把成本加进引擎需改 pro 的 TRADE_FEE，这里直接改全局常量
    print(f"\n  【若买卖各收费，同一批方案会怎样】")
    print(f"  {'单边费率':>8} | {'D20/B50/E30 买1.00/卖0.35':>26} | {'D20/B50/E30 买0.20/卖0.35':>26}")
    orig = pro.TRADE_FEE
    for fee in (0.0, 0.001, 0.002, 0.003):
        pro.TRADE_FEE = fee
        line = f"  {fee*100:>7.2f}% |"
        for pb in (1.00, 0.20):
            res = pro.run_portfolio(0.20, 0.30, full_grid, d_ret, e_ret, e_sig_full,
                                    bond_w, pace_buy=pb, pace_sell=0.35)
            m = pro.full_metrics(res, full_grid)
            line += f"  {m['cagr']*100:>6.2f}%/{m['mdd']*100:>7.2f}%          |"
        print(line)
    pro.TRADE_FEE = orig

    # ---------------------------------------------------------------- D
    print("\n" + "=" * 84)
    print("  D · 高权益比例下的消融（让弹药约束真正绑定）")
    print("  基准 D25/B25/E50  买速0.50/卖速0.20")
    print("=" * 84)
    print(f"  {'配置':<26} {'年化':>7} {'回撤':>8} {'Calmar':>7} {'3年负':>10} "
          f"{'均股票仓':>8} {'弹药枯':>6} {'空仓周':>6}")
    for name, kw in [
        ("默认（底仓10%）", dict(bond_floor=0.10)),
        ("底仓 0%（全作弹药）", dict(bond_floor=0.0)),
        ("底仓 20%", dict(bond_floor=0.20)),
        ("不设弹药上限", dict(bond_floor=-1.0)),
        ("越跌越买关闭（等权）", dict(flat_e=True)),
        ("红利池不再平衡", dict(rebal_d=False)),
    ]:
        res = pro.run_portfolio(0.25, 0.50, full_grid, d_ret, e_ret, e_sig_full,
                                bond_w, pace_buy=0.50, pace_sell=0.20, **kw)
        m = pro.full_metrics(res, full_grid)
        print(f"  {name:<26} {m['cagr']*100:>6.2f}% {m['mdd']*100:>7.2f}% "
              f"{(m['calmar'] if m['calmar'] is not None else float('nan')):>7.3f} "
              f"{str(m['r3_neg'])+'/'+str(m['r3_n']):>10} {m['eq_avg']*100:>7.1f}% "
              f"{m['ammo_dry_m']:>5d}月 {m['stock_free_wk']:>5d}")

    # ---------------------------------------------------------------- E
    print("\n" + "=" * 84)
    print("  E · 「极端牛市可以空仓」这条规则实际触发了多少次")
    print("=" * 84)
    pcts = np.vstack([np.array(s) for s in e_sig_full])       # nE × T
    all_high = np.all(pcts >= pro.SELL_Q, axis=0)
    any_high = np.any(pcts >= pro.SELL_Q, axis=0)
    print(f"  5 只标的分位同时 ≥70 的周数：{int(all_high.sum())} / {len(full_grid)} "
          f"（{all_high.mean()*100:.1f}%）→ 这就是「可整体空仓」真正能触发的次数")
    print(f"  至少 1 只 ≥70 的周数：{int(any_high.sum())} / {len(full_grid)} "
          f"（{any_high.mean()*100:.1f}%）")
    idx = np.where(all_high)[0]
    if len(idx):
        dd = pd.Series(full_grid[idx])
        grp = dd.groupby(dd.dt.year).size()
        print(f"  整体空仓发生的年份：{dict(grp)}")

    # ---------------------------------------------------------------- F
    print("\n" + "=" * 84)
    print("  F · 样本内外检验（最优比例是不是「选出来的」，必须拆穿）")
    print("  做法：只用前半段选最优比例，拿到后半段去跑；再反过来。")
    print("  若样本内最优在样本外掉队，说明前面的「最优」是过拟合。")
    print("=" * 84)

    def run_on(wD, wE, g, pb=0.50, ps=0.20):
        esig = [pro.build_signal(l[0], g) for l in e_legs]
        res = pro.run_portfolio(wD, wE, g, d_ret, e_ret, esig, bond_w,
                                pace_buy=pb, pace_sell=ps)
        m = pro.full_metrics(res, g)
        bc, _ = bond_cagr_on(g, bond_w)
        return m, bc

    split = pd.Timestamp("2020-12-31")
    g1 = full_grid[full_grid <= split]
    g2 = full_grid[full_grid > split]
    print(f"  前半段 {g1[0].date()}~{g1[-1].date()}（{(g1[-1]-g1[0]).days/365.25:.1f} 年）  "
          f"后半段 {g2[0].date()}~{g2[-1].date()}（{(g2[-1]-g2[0]).days/365.25:.1f} 年）")

    def pick_best(g, criterion="cagr_in_band"):
        """在 g 上按判据选最优比例。"""
        bc, _ = bond_cagr_on(g, bond_w)
        best, rows = None, []
        for wD in pro.GRID_D:
            for wE in pro.GRID_E:
                if wD + wE > 1.0 + 1e-9:
                    continue
                esig = [pro.build_signal(l[0], g) for l in e_legs]
                res = pro.run_portfolio(wD, wE, g, d_ret, e_ret, esig, bond_w,
                                        pace_buy=0.50, pace_sell=0.20)
                m = pro.full_metrics(res, g)
                m.update(wD=wD, wE=wE, wB=round(1.0 - wD - wE, 10))
                rows.append(m)
        d = pd.DataFrame(rows)
        if criterion == "cagr_in_band":
            s = d[(d["cagr"] >= bc + 0.01) & (d["r3_neg"] / d["r3_n"] <= 0.05)]
            if s.empty:
                s = d[d["mdd"] >= -0.25]
        else:
            s = d[d["mdd"] >= -0.15]
        if s.empty:
            return None, d
        return s.sort_values("cagr", ascending=False).iloc[0], d

    for crit, cname in [("cagr_in_band", "判据B（年化≥中债+1pp 且 3年负≤5%）"),
                        ("mdd15", "判据C（回撤≥−15%）")]:
        print(f"\n  【{cname}】")
        b_in, _ = pick_best(g1, crit)
        if b_in is None:
            print("    前半段无满足项")
            continue
        wD, wE = float(b_in.wD), float(b_in.wE)
        m1, bc1 = run_on(wD, wE, g1)
        m2, bc2 = run_on(wD, wE, g2)
        print(f"    前半段选出：D{wD*100:.0f}/B{(1-wD-wE)*100:.0f}/E{wE*100:.0f}")
        print(f"      样本内（前半段）：年化 {m1['cagr']*100:.2f}%  回撤 {m1['mdd']*100:.2f}%  "
              f"3年负 {m1['r3_neg']}/{m1['r3_n']}  中债 {bc1*100:.2f}%")
        print(f"      样本外（后半段）：年化 {m2['cagr']*100:.2f}%  回撤 {m2['mdd']*100:.2f}%  "
              f"3年负 {m2['r3_neg']}/{m2['r3_n']}  中债 {bc2*100:.2f}%")
        # 后半段真正最优（事后诸葛）作对照
        b_out, d_out = pick_best(g2, crit)
        if b_out is not None:
            print(f"      对照·后半段事后最优：D{b_out.wD*100:.0f}/B{b_out.wB*100:.0f}/"
                  f"E{b_out.wE*100:.0f} → 年化 {b_out.cagr*100:.2f}%  回撤 {b_out.mdd*100:.2f}%")
        # 固定基准对照
        m2b, _ = run_on(0.20, 0.30, g2)
        print(f"      对照·固定 D20/B50/E30 在后半段：年化 {m2b['cagr']*100:.2f}%  "
              f"回撤 {m2b['mdd']*100:.2f}%  3年负 {m2b['r3_neg']}/{m2b['r3_n']}")

    print(f"\n  【后半段→前半段（反向）】")
    for crit, cname in [("cagr_in_band", "判据B"), ("mdd15", "判据C")]:
        b_in, _ = pick_best(g2, crit)
        if b_in is None:
            print(f"    {cname}: 后半段无满足项")
            continue
        wD, wE = float(b_in.wD), float(b_in.wE)
        m1, bc1 = run_on(wD, wE, g1)
        m2, bc2 = run_on(wD, wE, g2)
        print(f"    {cname} 后半段选出 D{wD*100:.0f}/B{(1-wD-wE)*100:.0f}/E{wE*100:.0f}：")
        print(f"      后半段（样本内）：年化 {m2['cagr']*100:.2f}%  回撤 {m2['mdd']*100:.2f}%  "
              f"中债 {bc2*100:.2f}%")
        print(f"      前半段（样本外）：年化 {m1['cagr']*100:.2f}%  回撤 {m1['mdd']*100:.2f}%  "
              f"中债 {bc1*100:.2f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
