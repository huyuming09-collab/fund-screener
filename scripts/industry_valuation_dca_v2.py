"""「低估定投高估定卖」执行方式诊断 + 正确执行版重跑（2026-12-24，v2 修正版）。

背景：用户质疑 docs/27 的行业估值择时结论——
「你的低估定投高估定卖的策略怎么执行的？执行的准确吗？按理说纯行业股按这个策略来
至少不会负收益，年化也不会低于债券」。

本脚本 v1 有三个致命 bug（首次运行结果荒谬：纯债定投 IRR −0.30%，而中债新综合
2018~2026 实际年化约 +3.5%）：① 债券月度收益用「月初日」去查月末索引 → 永远
取不到 → 债券收益恒为 0；② V1 的「倍数」被乘到 143 个标的上，月投入高达基准的
上百倍，与基准完全不同量级，比较无意义；③「单位净值年化」把巨额新增资金算成了
收益（89%/年），不是 TWR。本版全部修正。

预登记口径（运行前写定，跑完不改）
--------------------------------
用户铁律原样：
  买入分档：分位 ≤1%→5倍、≤10%→3倍、≤30%→1倍、>30%→不买
  卖出分档：分位 ≥80%→清仓、≥70%→减半、其余持有
  无标的不买：无指数分位 ≤30% 时不建仓不加仓，资金留现金（宁愿错过也不追高）

「定投」的正确含义，两种合理读法都实现，不替用户做选择：
  口径 A（固定月预算，估值定分配）：每月固定新增资金 M=1。各标的按分位档倍数
      加权分配当月预算（M×mult_i/Σmult），总额恒为 M。没有便宜标的时整月 M 留
      现金。这是「每月定投固定金额 + 低估时多给便宜标的」的标准实现。
  口径 B（固定每标的基准额，估值定倍数）：每个标的月基准额 m=M/n，分位 ≤1% 投
      5m、≤10% 投 3m、≤30% 投 1m、>30% 投 0。总投入随信号波动（低估期投得多、
      高估期投得少）。这是用户字面「低估时投 5 倍」的直接实现。
  口径 B_cap：口径 B 但当月总投入封顶 M（不超预算），最贴近真实现金流约束。

现金：按中债新综合财富指数计息，扣 0.20%/年管理费（「资金留现金」≠ 零收益）。
费用：买卖各 0.30% 单边，持仓 0.50%/年持续费。债券基准 0.30%/年。

**同口径基准（关键设计）**：每个策略跑完后把它**真实的现金流序列**（日期+金额）
原样喂给两个基准，使三者投入金额与日期完全一致，IRR 直接可比：
  · 等权买入持有：同样的钱、同样的日期，等权买入全部标的并持有（不择时）
  · 纯中债：同样的钱、同样的日期，全部买入中债新综合财富
这直接回答用户的两个断言，且不因投入金额不同而失真。

无前视：分位只用 ≤T 的数据（pct_at 内 series.index <= T）；成交价用 close.asof(T)；
买卖同周用同一收盘价，无前视。

度量：IRR（资金加权，定投的正确度量）+ 严格 TWR（逐期剔除现金流后的几何连乘）。
"""
from __future__ import annotations

import json
import pickle
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import industry_valuation_backtest as ivb  # noqa: E402

CACHE = ROOT / "data" / "cache"

START = pd.Timestamp("2018-01-01")
END = pd.Timestamp("2026-11-27")
COST_BUY = 0.0030
COST_SELL = 0.0030
FEE_ANNUAL = 0.0050
CASH_FEE_ANNUAL = 0.0020
BOND_FEE_ANNUAL = 0.0030
M_BASE = 1.0
BUY_TIERS = [(1, 5.0), (10, 3.0), (30, 1.0)]
SELL_HALF = 70
SELL_ALL = 80
WIN_YEARS = 10


# ------------------------------------------------------------------ 数据
def bond_monthly_return() -> pd.Series:
    """中债新综合财富指数月度收益，索引为 PeriodIndex('M')，便于按月查找。"""
    d = pickle.load(open(CACHE / "bond_index_wealth.pkl", "rb"))
    s = pd.Series(d["value"].values, index=pd.to_datetime(d["date"])).sort_index()
    s = s[~s.index.duplicated(keep="last")]
    m = s.resample("ME").last()
    r = m.pct_change().dropna()
    r.index = r.index.to_period("M")
    return r


def monthly_grid(grid: pd.DatetimeIndex) -> list[int]:
    out, seen = [], set()
    for i, T in enumerate(grid):
        key = (T.year, T.month)
        if key not in seen:
            seen.add(key)
            out.append(i)
    return out


# ------------------------------------------------------------------ 度量
def irr(cashflows: list[tuple[pd.Timestamp, float]], lo=-0.95, hi=5.0) -> float:
    if not cashflows:
        return float("nan")
    t0 = cashflows[0][0]
    ts = np.array([(t - t0).days / 365.25 for t, _ in cashflows])
    cf = np.array([c for _, c in cashflows], dtype=float)

    def npv(r):
        return float(np.sum(cf / (1.0 + r) ** ts))

    if npv(lo) * npv(hi) > 0:
        return float("nan")
    for _ in range(300):
        mid = (lo + hi) / 2
        if npv(lo) * npv(mid) <= 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def twr(values: list[float], flows_in: list[float]) -> float:
    """严格 TWR：逐期剔除现金流后的几何连乘年化。

    r_t = (V_t - C_t) / V_{t-1}，C_t 为期初净新增资金。
    """
    if len(values) < 2:
        return float("nan")
    acc = 1.0
    for t in range(1, len(values)):
        base = values[t - 1] + flows_in[t]
        if base <= 0:
            continue
        r = values[t] / base
        if r > 0:
            acc *= r
    years = len(values) / 52.0
    return float(acc ** (1 / years) - 1) if years > 0 else float("nan")


def mdd(values: list[float]) -> float:
    s = pd.Series(values)
    if s.empty:
        return float("nan")
    return float((s / s.cummax() - 1.0).min())


def wealth_multiple(total_invested: float, end_value: float) -> float:
    return end_value / total_invested if total_invested > 0 else float("nan")


def fmt(x, d=2):
    return "—" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x*100:.{d}f}%"


# ------------------------------------------------------------------ 诊断原执行
def diagnose_original(uni, comp_pct_s, close_at, grid):
    cash = 1.0
    shares = {code: 0.0 for code, *_ in uni}
    cash_path, buy_events, deploy_events = [], [], []
    first_buy_week = None
    for idx, T in enumerate(grid):
        for code, *_ in uni:
            p = comp_pct_s[code].iloc[idx]
            if np.isnan(p) or shares[code] <= 0:
                continue
            cl = close_at[code].iloc[idx]
            if np.isnan(cl) or cl <= 0:
                continue
            if p >= SELL_ALL:
                cash += shares[code] * cl * (1 - COST_SELL)
                shares[code] = 0.0
            elif p >= SELL_HALF:
                cash += shares[code] * 0.5 * cl * (1 - COST_SELL)
                shares[code] *= 0.5
        cands = [(c, comp_pct_s[c].iloc[idx], ivb.tier_mult(comp_pct_s[c].iloc[idx]))
                 for c, *_ in uni
                 if not np.isnan(comp_pct_s[c].iloc[idx]) and comp_pct_s[c].iloc[idx] <= 30]
        if cands and cash > 1e-6:
            total_w = sum(m for _, _, m in cands)
            avail = cash * 1.0
            for code, p, mult in cands:
                amt = avail * mult / total_w
                cl = close_at[code].iloc[idx]
                if np.isnan(cl) or cl <= 0:
                    continue
                shares[code] += amt / cl
                cash -= amt
                buy_events.append((T, code, float(p), float(amt)))
            deploy_events.append((T, avail))
            if first_buy_week is None:
                first_buy_week = T
        cash_path.append(cash)
    cash_s = pd.Series(cash_path, index=grid)
    return {
        "初始资金": 1.0,
        "定投次数": 0,
        "首次买入周": str(first_buy_week.date()) if first_buy_week else "从未买入",
        "买入事件数": len(buy_events),
        "有买入的周数": len(deploy_events),
        "总周数": len(grid),
        "现金首次归零周": str(cash_s[cash_s < 1e-6].index[0].date()) if (cash_s < 1e-6).any() else "未归零",
        "现金为0的周数占比": float((cash_s < 1e-6).mean()),
        "现金收益": "0%/年（完全不计息）",
        "首次买入当周投入占初始资金": float(buy_events[0][3] / 1.0) if buy_events else None,
        "买入事件_前5": [(str(t.date()), c, round(p, 2), round(a, 4)) for t, c, p, a in buy_events[:5]],
        "买入事件_后5": [(str(t.date()), c, round(p, 2), round(a, 4)) for t, c, p, a in buy_events[-5:]],
    }


# ------------------------------------------------------------------ 核心：真定投
def run_dca(uni, comp_pct_s, close_at, grid, *, cash_yield: pd.Series,
            mode: str = "A", cash_accrues: bool = True):
    """mode: A=固定月预算估值分配；B=每标的基准额×倍数；B_cap=B 但月总投入封顶 M。"""
    shares = {code: 0.0 for code, *_ in uni}
    cash = 0.0
    flows: list[tuple[pd.Timestamp, float]] = []   # 真实外部现金流
    flow_in_series = []                            # 每期新增资金（算 TWR 用）
    values = []
    dca_idx = set(monthly_grid(grid))
    total_invested = 0.0
    n_buys = n_sells = invest_months = 0
    cash_hist = []
    n = len(uni)

    for idx, T in enumerate(grid):
        added = 0.0

        # --- 现金计息 ---
        if cash_accrues and idx > 0 and cash > 0:
            y = cash_yield.get(pd.Period(T, "M"), np.nan)
            if not np.isnan(y):
                cash *= (1.0 + y) ** (1 / 4.33)
            cash *= (1.0 - CASH_FEE_ANNUAL / 52)

        # --- 卖出（每周检查）---
        for code, *_ in uni:
            p = comp_pct_s[code].iloc[idx]
            if np.isnan(p) or shares[code] <= 0:
                continue
            cl = close_at[code].iloc[idx]
            if np.isnan(cl) or cl <= 0:
                continue
            if p >= SELL_ALL:
                cash += shares[code] * cl * (1 - COST_SELL)
                shares[code] = 0.0
                n_sells += 1
            elif p >= SELL_HALF:
                cash += shares[code] * 0.5 * cl * (1 - COST_SELL)
                shares[code] *= 0.5
                n_sells += 1

        # --- 定投 ---
        if idx in dca_idx:
            invest_months += 1
            cands = []
            for code, *_ in uni:
                p = comp_pct_s[code].iloc[idx]
                if np.isnan(p):
                    continue
                m = ivb.tier_mult(p)
                if m > 0:
                    cands.append((code, float(p), float(m)))

            if mode == "A":
                added = M_BASE                       # 固定月预算
                cash += added
                if cands:
                    total_w = sum(m for _, _, m in cands)
                    for code, p, mult in cands:
                        amt = added * mult / total_w
                        amt = min(amt, cash)
                        cl = close_at[code].iloc[idx]
                        if np.isnan(cl) or cl <= 0 or amt <= 0:
                            continue
                        shares[code] += (amt * (1 - COST_BUY)) / cl
                        cash -= amt
                        n_buys += 1
            else:
                # B / B_cap：每标的基准额 m=M/n，乘倍数
                plan = M_BASE * sum(m for _, _, m in cands) / n if cands else 0.0
                if mode == "B_cap":
                    plan = min(plan, M_BASE)
                added = plan
                cash += added
                if cands and added > 0:
                    total_w = sum(m for _, _, m in cands)
                    for code, p, mult in cands:
                        amt = added * mult / total_w
                        amt = min(amt, cash)
                        cl = close_at[code].iloc[idx]
                        if np.isnan(cl) or cl <= 0 or amt <= 0:
                            continue
                        shares[code] += (amt * (1 - COST_BUY)) / cl
                        cash -= amt
                        n_buys += 1
            if added > 0:
                flows.append((T, -added))
                total_invested += added

        # --- 净值 ---
        total = cash
        for code, *_ in uni:
            if shares[code] > 0:
                cl = close_at[code].iloc[idx]
                if not np.isnan(cl):
                    total += shares[code] * cl
        total *= (1 - FEE_ANNUAL / 52)
        values.append(total)
        flow_in_series.append(added)
        cash_hist.append(cash)

    end_val = float(values[-1])
    flows.append((grid[-1], end_val))
    return {
        "values": values, "flows": flows, "irr": irr(flows),
        "twr": twr(values, flow_in_series), "mdd": mdd(values),
        "total_invested": total_invested, "end_value": end_val,
        "multiple": wealth_multiple(total_invested, end_val),
        "invest_months": invest_months, "buys": n_buys, "sells": n_sells,
        "cash_share_avg": float(np.mean([c / v if v > 0 else 0 for c, v in zip(cash_hist, values)])),
        "zero_invest_weeks": int(sum(1 for f in flow_in_series if f <= 0)),
    }


# ------------------------------------------------------------------ 同口径基准
def bench_same_flows_bond(flows: list[tuple[pd.Timestamp, float]],
                          bond_monthly: pd.Series, grid: pd.DatetimeIndex) -> dict:
    """把策略的真实现金流原样投入中债新综合财富（费后 0.30%/年）。

    必须与 run_dca 的现金计息完全同节奏：按**周**推进，每周把当月收益按
    (1+y)**(1/4.33) 计入。若改为「每笔现金流推进一次」，月收益会被少算约 4.33 倍，
    债券 IRR 会从 ~4.6% 掉到 ~0.8%（本脚本 v2 初稿即犯此错，已修正）。
    """
    b = bond_monthly
    fmap = {t: -c for t, c in flows[:-1]}
    val = 0.0
    values, flow_in = [], []
    total_invested = 0.0
    for idx, T in enumerate(grid):
        added = fmap.get(T, 0.0)
        if added > 0:
            val += added
            total_invested += added
        if idx > 0:
            y = b.get(pd.Period(T, "M"), np.nan)
            if not np.isnan(y) and val > 0:
                val *= (1.0 + y) ** (1 / 4.33)
            val *= (1 - BOND_FEE_ANNUAL / 52)
        values.append(val)
        flow_in.append(added)
    end = val
    flows2 = flows[:-1] + [(grid[-1], end)]
    return {"irr": irr(flows2), "twr": twr(values, flow_in), "mdd": mdd(values),
            "total_invested": total_invested, "end_value": end,
            "multiple": wealth_multiple(total_invested, end)}


def bench_same_flows_hold(uni, close_at, flows, grid) -> dict:
    """把策略的真实现金流原样等权买入持有全部标的（不择时）。"""
    shares = {code: 0.0 for code, *_ in uni}
    cash = 0.0
    flow_in = []
    values = []
    total_invested = 0.0
    fmap = {t: -c for t, c in flows[:-1]}
    for idx, T in enumerate(grid):
        amt = fmap.get(T, 0.0)
        added = 0.0
        if amt > 0:
            cash += amt
            added = amt
            total_invested += amt
            per = cash / len(uni)
            for code, *_ in uni:
                cl = close_at[code].iloc[idx]
                if np.isnan(cl) or cl <= 0:
                    continue
                a = min(per, cash)
                shares[code] += (a * (1 - COST_BUY)) / cl
                cash -= a
        total = cash
        for code, *_ in uni:
            if shares[code] > 0:
                cl = close_at[code].iloc[idx]
                if not np.isnan(cl):
                    total += shares[code] * cl
        total *= (1 - FEE_ANNUAL / 52)
        values.append(total)
        flow_in.append(added)
    end = float(values[-1])
    flows2 = flows[:-1] + [(grid[-1], end)]
    return {"irr": irr(flows2), "twr": twr(values, flow_in), "mdd": mdd(values),
            "total_invested": total_invested, "end_value": end,
            "multiple": wealth_multiple(total_invested, end)}


def run_original_style(uni, comp_pct_s, close_at, grid) -> dict:
    cash = 1.0
    shares = {code: 0.0 for code, *_ in uni}
    values = []
    for idx, T in enumerate(grid):
        for code, *_ in uni:
            p = comp_pct_s[code].iloc[idx]
            if np.isnan(p) or shares[code] <= 0:
                continue
            cl = close_at[code].iloc[idx]
            if np.isnan(cl) or cl <= 0:
                continue
            if p >= SELL_ALL:
                cash += shares[code] * cl * (1 - COST_SELL)
                shares[code] = 0.0
            elif p >= SELL_HALF:
                cash += shares[code] * 0.5 * cl * (1 - COST_SELL)
                shares[code] *= 0.5
        cands = [(c, comp_pct_s[c].iloc[idx], ivb.tier_mult(comp_pct_s[c].iloc[idx]))
                 for c, *_ in uni
                 if not np.isnan(comp_pct_s[c].iloc[idx]) and comp_pct_s[c].iloc[idx] <= 30]
        if cands and cash > 1e-6:
            total_w = sum(m for _, _, m in cands)
            avail = cash
            for code, p, mult in cands:
                amt = avail * mult / total_w
                cl = close_at[code].iloc[idx]
                if np.isnan(cl) or cl <= 0:
                    continue
                shares[code] += amt / cl
                cash -= amt
        total = cash
        for code, *_ in uni:
            if shares[code] > 0:
                cl = close_at[code].iloc[idx]
                if not np.isnan(cl):
                    total += shares[code] * cl
        total *= (1 - FEE_ANNUAL / 52)
        values.append(total)
    s = pd.Series(values, index=grid)
    y = (grid[-1] - grid[0]).days / 365.25
    return {"cagr": float((values[-1] / values[0]) ** (1 / y) - 1) if y > 0 else float("nan"),
            "mdd": mdd(values), "end_value": float(values[-1])}


# ------------------------------------------------------------------ 主流程
def report(label, r, bond_b, hold_b):
    print(f"  {label:<30} IRR {fmt(r['irr']):>8} | TWR {fmt(r['twr']):>8} | 回撤 {fmt(r['mdd'],1):>8} "
          f"| 投入 {r['total_invested']:>8.1f} → 期末 {r['end_value']:>8.1f} ({r['multiple']:.2f}倍)")
    if bond_b:
        print(f"    └ 同额同期买中债：IRR {fmt(bond_b['irr'])} ｜同额同期等权持有：IRR {fmt(hold_b['irr'])}"
              f" ｜策略−中债 {fmt(r['irr'] - bond_b['irr'])}")


def main():
    indices = ivb.load_web_indices()
    uni = ivb.build_universe(indices)
    print(f"[宇宙] 卫星指数 {len(uni)} 只（行业/策略/海外，起点前已有收盘）")
    if not uni:
        return
    grid = pd.date_range(START, END, freq="W-FRI")
    print(f"[网格] {len(grid)} 个决策周 {grid[0].date()} → {grid[-1].date()}")

    comp_pct_s, close_at = {}, {}
    for code, name, typ, vstyle, pe, pb, close in uni:
        close_at[code] = close.asof(grid)
        comp_pct_s[code] = pd.Series(
            [ivb.comp_pct(ivb.pct_at(pe, T), ivb.pct_at(pb, T), vstyle) for T in grid],
            index=grid)

    bm = bond_monthly_return()
    bm_win = bm[(bm.index >= pd.Period(grid[0], "M")) & (bm.index <= pd.Period(grid[-1], "M"))]
    tot_bond = float((1 + bm_win).prod() ** (12 / len(bm_win)) - 1)
    print(f"[债] 中债新综合财富月度收益 n={len(bm)}；{grid[0].date()}→{grid[-1].date()} "
          f"期间几何年化 {fmt(tot_bond)}")

    print("\n" + "=" * 92)
    print("A. 原执行方式诊断（scripts/industry_valuation_backtest.py 的 simulate()）")
    print("=" * 92)
    dg = diagnose_original(uni, comp_pct_s, close_at, grid)
    for k, v in dg.items():
        print(f"  {k}: {v}")

    print("\n" + "=" * 92)
    print("B. 正确执行的「低估定投高估定卖」——同额同期基准对照")
    print("=" * 92)
    results = {}
    for label, kw in [
        ("口径A 固定月预算·估值定分配", dict(mode="A", cash_accrues=True)),
        ("口径A 但现金不计息", dict(mode="A", cash_accrues=False)),
        ("口径B 每标的基准额×倍数", dict(mode="B", cash_accrues=True)),
        ("口径B_cap B+月投入封顶", dict(mode="B_cap", cash_accrues=True)),
    ]:
        r = run_dca(uni, comp_pct_s, close_at, grid, cash_yield=bm, **kw)
        b_bond = bench_same_flows_bond(r["flows"], bm, grid)
        b_hold = bench_same_flows_hold(uni, close_at, r["flows"], grid)
        results[label] = {"r": r, "bond": b_bond, "hold": b_hold}
        report(label, r, b_bond, b_hold)
        print(f"    └ 定投月数 {r['invest_months']}（其中零投入 {r['zero_invest_weeks']} 个决策周）"
              f"｜买入 {r['buys']}｜卖出 {r['sells']}｜平均现金占比 {r['cash_share_avg']*100:.1f}%")

    orig = run_original_style(uni, comp_pct_s, close_at, grid)
    print(f"  {'原脚本口径(一次性1.0/周全投/现金0%)':<30} CAGR {fmt(orig['cagr']):>8} | 回撤 {fmt(orig['mdd'],1):>8} "
          f"| 1.00 → {orig['end_value']:.2f}")

    print("\n" + "=" * 92)
    print("C. 按类型拆解（口径A 固定月预算）")
    print("=" * 92)
    print(f"  {'类型':<16} {'n':>4} {'策略IRR':>9} {'TWR':>9} {'回撤':>8} {'同额等权持有':>11} {'同额中债':>9} {'策略−中债':>10}")
    breakdown = {}
    for label, flt in [("A股行业+策略", lambda t: t in ("行业", "策略")),
                       ("海外(港股通)", lambda t: t == "海外"),
                       ("仅行业", lambda t: t == "行业"),
                       ("仅策略", lambda t: t == "策略")]:
        sub = [x for x in uni if flt(x[2])]
        if not sub:
            continue
        r = run_dca(sub, comp_pct_s, close_at, grid, cash_yield=bm, mode="A")
        b_bond = bench_same_flows_bond(r["flows"], bm, grid)
        b_hold = bench_same_flows_hold(sub, close_at, r["flows"], grid)
        breakdown[label] = {"n": len(sub), "irr": r["irr"], "twr": r["twr"], "mdd": r["mdd"],
                            "hold_irr": b_hold["irr"], "bond_irr": b_bond["irr"]}
        print(f"  {label:<16} {len(sub):>4} {fmt(r['irr']):>9} {fmt(r['twr']):>9} {fmt(r['mdd'],1):>8} "
              f"{fmt(b_hold['irr']):>11} {fmt(b_bond['irr']):>9} {fmt(r['irr'] - b_bond['irr']):>10}")

    # ---- 分时段 ----
    print("\n" + "=" * 92)
    print("D. 分时段检验「是否至少不会负收益」（口径A，滚动 3 年窗口）")
    print("=" * 92)
    rows = []
    for yr in range(2018, 2025):
        s0, s1 = pd.Timestamp(f"{yr}-01-01"), pd.Timestamp(f"{yr+3}-01-01")
        g2 = grid[(grid >= s0) & (grid < s1)]
        if len(g2) < 100:
            continue
        cs2 = {k: v.loc[g2] for k, v in comp_pct_s.items()}
        cl2 = {k: v.loc[g2] for k, v in close_at.items()}
        r = run_dca(uni, cs2, cl2, g2, cash_yield=bm, mode="A")
        b_bond = bench_same_flows_bond(r["flows"], bm, g2)
        rows.append((yr, r["irr"], b_bond["irr"], r["mdd"]))
        print(f"  {yr}→{yr+3}: 策略IRR {fmt(r['irr']):>8} | 同额中债IRR {fmt(b_bond['irr']):>8} | 回撤 {fmt(r['mdd'],1):>8}")

    out = {
        "universe": len(uni), "grid_weeks": len(grid),
        "start": str(grid[0].date()), "end": str(grid[-1].date()),
        "bond_cagr_in_window": tot_bond,
        "diagnose_original": dg,
        "variants": {k: {kk: (vv if not isinstance(vv, (list, pd.Series)) else None)
                         for kk, vv in v["r"].items()} | {"bond": v["bond"], "hold": v["hold"]}
                     for k, v in results.items()},
        "original_style": orig,
        "breakdown": breakdown,
        "rolling_3y": [{"start_year": y, "strategy_irr": a, "bond_irr": b, "mdd": c} for y, a, b, c in rows],
    }
    (ROOT / "docs" / "industry_valuation_dca_v2_result.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\n[写出] docs/industry_valuation_dca_v2_result.json")


if __name__ == "__main__":
    main()
