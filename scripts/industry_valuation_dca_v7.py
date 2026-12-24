# -*- coding: utf-8 -*-
"""v7：按用户确认的「低估定投、高估定卖」口径回测（研究稿，不接生产）。

规则（周频决策，持有到期末）：
- 买入：每只指数独立，分位落到某档就每期恒定投入 base×该档倍数，外部追加资金；
  >最高买档不投。可迭加的档位例：(5,5x)(10,3x)(20,2x)(30,1x)。
- 卖出：分位升到某档，把「当时持仓」设为 100% 基数，目标仓位=基数×该档目标比例；
  把（当前持仓−目标）的差额平均分成 N 期卖出，卖款进入债券现金池。
  同一档内按计划继续卖；升到更高档时用【未卖完的实际持仓−新目标】重新均分；
  回落到已触发档以下则暂停卖出（不追卖）；回落到买入区重新定投时，
  本次卖出状态清零，下次进入高估区刷新 100% 基数。
- 每只指数各自买、各自卖，不共用资金。
- 成本/费率沿用 v2：买/卖 0.30%，组合年费 0.50%，现金(债)年费 0.20%，按周计提。

用法：.venv\\Scripts\\python.exe scripts\\industry_valuation_dca_v7.py
"""
import json
import pickle
import sys
import time
import argparse
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import industry_valuation_backtest as ivb  # noqa: E402
import industry_valuation_dca_v2 as v2  # noqa: E402
import industry_valuation_dca_v3 as v3  # noqa: E402

CACHE = ROOT / "data" / "cache"
START = pd.Timestamp("2018-01-01")
END = pd.Timestamp("2026-11-27")
FEE_ANNUAL = v2.FEE_ANNUAL
COST_BUY = v2.COST_BUY
COST_SELL = v2.COST_SELL
CASH_FEE_ANNUAL = v2.CASH_FEE_ANNUAL
PREP_CACHE = CACHE / "dca_v7_prep.pkl"


def load_or_build_prep():
    """净化宇宙 + 周频综合分位；首次约 1-2 分钟，之后读缓存。"""
    grid = pd.date_range(START, END, freq="W-FRI")
    if PREP_CACHE.exists():
        d = pickle.load(open(PREP_CACHE, "rb"))
        if len(d["grid"]) == len(grid) and d["grid"][0] == grid[0] and d["grid"][-1] == grid[-1]:
            return d
    t0 = time.time()
    clean, audit, excluded = v3.build_clean_universe(ivb.load_web_indices())
    cs, cl = v3.prep(clean, grid)
    d = {"uni": clean, "grid": grid, "comp_pct_s": cs, "close_at": cl,
         "n_excluded": len(excluded), "audit": audit}
    pickle.dump(d, open(PREP_CACHE, "wb"))
    print(f"[准备] 净化宇宙 {len(clean)} 只，剔除 {len(excluded)} 只，耗时 {time.time()-t0:.0f}s")
    return d


def buy_mult(p, buy_tiers):
    """买入倍数：tiers 按分位阈值升序 [(5,5),(10,3),(20,2),(30,1)]。"""
    if np.isnan(p):
        return 0.0
    for hi, m in buy_tiers:
        if p <= hi:
            return float(m)
    return 0.0


def sell_k(p, sell_tiers):
    """当前所在卖出档（tiers 按分位阈值升序），低于最低档返回 None。"""
    k = None
    for i, (thr, _frac) in enumerate(sell_tiers):
        if p >= thr:
            k = i
    return k


def run(uni, comp_pct_s, close_at, grid, bm, *, buy_tiers, sell_tiers, N, base=1.0):
    """执行一套档位规则。返回净值序列、真实资金流和摘要指标。"""
    codes = [x[0] for x in uni]
    shares = {c: 0.0 for c in codes}
    sbase = {c: None for c in codes}      # 卖出基数（进入高估区那刻的 100% 持仓）
    active = {c: None for c in codes}
    sched = {c: 0.0 for c in codes}
    cash = 0.0                            # 债券现金池（卖出款 + 现金计息）
    added_total = 0.0
    values, flow_in, flow_events = [], [], []
    cash_hist = []
    n_buys = n_sell_weeks = 0
    buy_weeks = 0
    sell_by_tier = [0] * len(sell_tiers)

    for idx, T in enumerate(grid):
        added = 0.0
        # 债券现金池周度计息（与 v2 一致：月度收益按 4.33 周摊）
        if idx > 0 and cash > 0:
            y = bm.get(pd.Period(T, "M"), np.nan)
            if not np.isnan(y):
                cash *= (1.0 + y) ** (1 / 4.33)
            cash *= (1 - CASH_FEE_ANNUAL / 52)

        # 先卖后买（与 v2 同周序）
        for c in codes:
            p = comp_pct_s[c].iloc[idx]
            cl = close_at[c].iloc[idx]
            if np.isnan(p) or np.isnan(cl) or cl <= 0 or shares[c] <= 0:
                continue
            k = sell_k(p, sell_tiers)
            if k is None:
                continue                  # 回落到最低档以下：暂停，状态保留
            if sbase[c] is None:
                sbase[c] = shares[c]
                active[c] = None
                sched[c] = 0.0
            target = sell_tiers[k][1] * sbase[c]
            if active[c] != k:
                active[c] = k
                gap = shares[c] - target
                sched[c] = max(gap, 0.0) / N
            if sched[c] > 0 and shares[c] > target:
                sh = min(sched[c], shares[c] - target)
                cash += sh * cl * (1 - COST_SELL)
                shares[c] -= sh
                n_sell_weeks += 1
                sell_by_tier[k] += 1

        # 定投买入：每只指数独立、固定金额×倍数（外部资金）
        for c in codes:
            p = comp_pct_s[c].iloc[idx]
            m = buy_mult(p, buy_tiers)
            if m <= 0:
                continue
            cl = close_at[c].iloc[idx]
            if np.isnan(cl) or cl <= 0:
                continue
            amt = base * m
            shares[c] += amt * (1 - COST_BUY) / cl
            added += amt
            n_buys += 1
            sbase[c] = None               # 重新开始定投：卖出状态清零
            active[c] = None
            sched[c] = 0.0

        if added > 0:
            buy_weeks += 1
            flow_events.append((T, -added))
            added_total += added

        total = cash
        for c in codes:
            if shares[c] > 0:
                cl = close_at[c].iloc[idx]
                if not np.isnan(cl):
                    total += shares[c] * cl
        total *= (1 - FEE_ANNUAL / 52)
        values.append(float(total))
        flow_in.append(float(added))
        cash_hist.append(float(cash))

    end_val = float(values[-1])
    flow_events.append((grid[-1], end_val))
    tot = np.array(values)
    last_idx = len(grid) - 1
    end_shares = {c: float(shares[c]) for c in codes if shares[c] > 0}
    end_equity = float(sum(shares[c] * close_at[c].iloc[last_idx] for c in end_shares))
    return {
        "values": values, "flows": flow_events, "flow_in": flow_in,
        "irr": v2.irr(flow_events), "twr": v2.twr(values, flow_in), "mdd": v2.mdd(values),
        "total_invested": float(added_total), "end_value": end_val,
        "multiple": v2.wealth_multiple(added_total, end_val),
        "cash_share_avg": float(np.mean([c / v if v > 0 else 0.0 for c, v in zip(cash_hist, values)])),
        "equity_share_end": float(1 - cash_hist[-1] / values[-1]) if values[-1] > 0 else 0.0,
        "n_buys": n_buys, "buy_weeks": buy_weeks, "n_sell_weeks": n_sell_weeks,
        "sell_by_tier": sell_by_tier, "end_shares": end_shares, "end_equity": end_equity,
    }


def volatility(values, flow_in):
    v = np.array(values)
    f = np.array(flow_in)
    out = []
    for i in range(1, len(v)):
        base = v[i - 1] + f[i]
        if base > 0:
            out.append(v[i] / base - 1)
    return float(np.std(out) * np.sqrt(52))


def unit_nav(values, flow_in):
    """把组合总值链式换算成单位净值（剔除外部追加资金的影响）。"""
    u = [1.0]
    for t in range(1, len(values)):
        base = values[t - 1] + flow_in[t]
        u.append(u[-1] * (values[t] / base) if base > 0 else u[-1])
    return np.array(u)


def summarize(uni, r, bm, grid, comp_pct_s=None, close_at=None):
    bond = v2.bench_same_flows_bond(r["flows"], bm, grid)
    # 2026-12-25 修正：close_at 必须是**与网格对齐**的周频序列（x[6] 是日频，
    # 按周 idx 取 iloc 会取到完全错误的日期 → 等权持有基准失真）。main 现在传入 cl。
    cl = close_at if close_at is not None else {x[0]: x[6] for x in uni}
    hold = v2.bench_same_flows_hold(uni, cl, r["flows"], grid)
    d = {k: r[k] for k in ("irr", "twr", "mdd", "total_invested", "end_value", "multiple",
                           "cash_share_avg", "n_buys", "buy_weeks", "n_sell_weeks", "sell_by_tier")}
    u = unit_nav(r["values"], r["flow_in"])
    d["unit_mdd"] = float((u / np.maximum.accumulate(u) - 1).min())
    d["unit_cagr"] = float(u[-1] ** (52.0 / len(u)) - 1) if len(u) > 0 else float("nan")
    d.update({
        "bond_irr": bond["irr"], "bond_twor": bond["twr"], "bond_mdd": bond["mdd"],
        "hold_irr": hold["irr"], "hold_twr": hold["twr"], "hold_mdd": hold["mdd"],
        "vs_bond_pp": (r["irr"] - bond["irr"]) * 100,
        "vs_hold_pp": (r["irr"] - hold["irr"]) * 100,
    })
    return d


# 候选参数（第一轮粗筛）
SELL_BASE = [(70, 0.70), (80, 0.40), (90, 0.20), (95, 0.0)]
BUY_EXAMPLE = [(5, 5.0), (10, 3.0), (20, 2.0), (30, 1.0)]

CONFIGS = [
    # name, buy, sell, N  —— 第一轮（示例档位）
    ("B30_1x", [(30, 1.0)], SELL_BASE, 20),
    ("B30_1x_简单卖", [(30, 1.0)], [(70, 0.70), (80, 0.40), (90, 0.0)], 20),
    ("买例_卖例_N20", BUY_EXAMPLE, SELL_BASE, 20),
    ("买例_卖例_N10", BUY_EXAMPLE, SELL_BASE, 10),
    ("买例_卖例_N5", BUY_EXAMPLE, SELL_BASE, 5),
    ("买例_卖例_N40", BUY_EXAMPLE, SELL_BASE, 40),
    ("买例_卖简单_N20", BUY_EXAMPLE, [(70, 0.70), (80, 0.40), (90, 0.0)], 20),
    ("买例_卖简单_N10", BUY_EXAMPLE, [(70, 0.70), (80, 0.40), (90, 0.0)], 10),
    ("买例_卖急_N20", BUY_EXAMPLE, [(70, 0.50), (80, 0.0)], 20),
    ("买例_卖急_N10", BUY_EXAMPLE, [(70, 0.50), (80, 0.0)], 10),
    ("买例_卖阶梯4_N20", BUY_EXAMPLE, [(70, 0.70), (80, 0.40), (90, 0.10), (95, 0.0)], 20),
    ("买例_卖阶梯4_N10", BUY_EXAMPLE, [(70, 0.70), (80, 0.40), (90, 0.10), (95, 0.0)], 10),
    ("买例_不到70不卖", BUY_EXAMPLE, [(70, 1.0)], 20),
    # —— 第二轮：买入阶梯（卖出固定为 SELL_BASE，N=10）
    ("buy_1x", [(30, 1.0)], SELL_BASE, 10),
    ("buy_10x2_20x1.5_30x1", [(10, 2.0), (20, 1.5), (30, 1.0)], SELL_BASE, 10),
    ("buy_10x3_20x2_30x1", [(10, 3.0), (20, 2.0), (30, 1.0)], SELL_BASE, 10),
    ("buy_20x2_30x1", [(20, 2.0), (30, 1.0)], SELL_BASE, 10),
    ("buy_5x5_10x3_20x2", [(5, 5.0), (10, 3.0), (20, 2.0)], SELL_BASE, 10),
    ("buy_5x4_10x3_20x2_30x1", [(5, 4.0), (10, 3.0), (20, 2.0), (30, 1.0)], SELL_BASE, 10),
    ("buy_5x7_10x4_20x2_30x1", [(5, 7.0), (10, 4.0), (20, 2.0), (30, 1.0)], SELL_BASE, 10),
    ("buy_5x5_10x3_20x2_30x1_40x0.5", [(5, 5.0), (10, 3.0), (20, 2.0), (30, 1.0), (40, 0.5)], SELL_BASE, 10),
    ("buy_5x9_10x5_20x3_30x2", [(5, 9.0), (10, 5.0), (20, 3.0), (30, 2.0)], SELL_BASE, 10),
    ("buy_5x10_10x6_20x3_30x1", [(5, 10.0), (10, 6.0), (20, 3.0), (30, 1.0)], SELL_BASE, 10),
    # —— 第三轮：卖出阶梯（买入固定为 BUY_EXAMPLE）
    ("sell_70_70_80_40_90_0", BUY_EXAMPLE, [(70, 0.70), (80, 0.40), (90, 0.0)], 10),
    ("sell_70_70_80_40_90_10_95_0", BUY_EXAMPLE, [(70, 0.70), (80, 0.40), (90, 0.10), (95, 0.0)], 10),
    ("sell_60_80_70_50_80_20_90_0", BUY_EXAMPLE, [(60, 0.80), (70, 0.50), (80, 0.20), (90, 0.0)], 10),
    ("sell_70_50_80_20_90_0", BUY_EXAMPLE, [(70, 0.50), (80, 0.20), (90, 0.0)], 10),
    ("sell_70_80_80_50_90_20_95_0", BUY_EXAMPLE, [(70, 0.80), (80, 0.50), (90, 0.20), (95, 0.0)], 10),
    ("sell_70_90_80_60_90_30_95_0", BUY_EXAMPLE, [(70, 0.90), (80, 0.60), (90, 0.30), (95, 0.0)], 10),
    ("sell_70_0_80_0", BUY_EXAMPLE, [(70, 0.0), (80, 0.0)], 10),
    ("sell_80_50_90_20_95_0", BUY_EXAMPLE, [(80, 0.50), (90, 0.20), (95, 0.0)], 10),
    ("sell_60_70_70_40_80_20_90_0", BUY_EXAMPLE, [(60, 0.70), (70, 0.40), (80, 0.20), (90, 0.0)], 10),
    # —— 第四轮：卖出速度 N（买入 BUY_EXAMPLE，卖出 SELL_BASE）
    ("speed_N1", BUY_EXAMPLE, SELL_BASE, 1),
    ("speed_N2", BUY_EXAMPLE, SELL_BASE, 2),
    ("speed_N5", BUY_EXAMPLE, SELL_BASE, 5),
    ("speed_N6", BUY_EXAMPLE, SELL_BASE, 6),
    ("speed_N8", BUY_EXAMPLE, SELL_BASE, 8),
    ("speed_N10", BUY_EXAMPLE, SELL_BASE, 10),
    ("speed_N12", BUY_EXAMPLE, SELL_BASE, 12),
    ("speed_N15", BUY_EXAMPLE, SELL_BASE, 15),
    ("speed_N20", BUY_EXAMPLE, SELL_BASE, 20),
    ("speed_N25", BUY_EXAMPLE, SELL_BASE, 25),
    ("speed_N30", BUY_EXAMPLE, SELL_BASE, 30),
    ("speed_N40", BUY_EXAMPLE, SELL_BASE, 40),
    ("speed_N80", BUY_EXAMPLE, SELL_BASE, 80),
    # —— 旧 v2 规则对照（70 减半 / 80 清仓，立即执行；买入 1/10/30 分位 5/3/1 倍）
    ("old_v2_rule", [(1, 5.0), (10, 3.0), (30, 1.0)], [(70, 0.50), (80, 0.0)], 1),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sub", action="store_true", help="只跑分段/滚动窗口稳健性检验")
    args = ap.parse_args()
    t0 = time.time()
    d = load_or_build_prep()
    uni, grid, cs, cl = d["uni"], d["grid"], d["comp_pct_s"], d["close_at"]
    bm = v2.bond_monthly_return()
    print(f"[网格] {len(grid)} 周 {grid[0].date()}→{grid[-1].date()}｜净化宇宙 {len(uni)} 只")

    if args.sub:
        subwindow(uni, grid, cs, cl, bm)
        return

    rows = []
    for name, buy, sell, N in CONFIGS:
        r = run(uni, cs, cl, grid, bm, buy_tiers=buy, sell_tiers=sell, N=N)
        s = summarize(uni, r, bm, grid, close_at=cl)
        rows.append({"name": name, "buy": buy, "sell": sell, "N": N, **s})
        print(f"{name:<22} IRR {v2.fmt(s['irr']):>7} TWR {v2.fmt(s['twr']):>7} 回撤 {v2.fmt(s['mdd'],1):>7} "
              f"多倍 {s['multiple']:.2f} 期末 {s['end_value']:.2f} 投入 {s['total_invested']:.1f} "
              f"中债 {v2.fmt(s['bond_irr']):>7} 等权持有 {v2.fmt(s['hold_irr']):>7} 现金 {s['cash_share_avg']*100:.0f}% "
              f"卖档 {s['sell_by_tier']}")

    out = {"configs": rows, "n_universe": len(uni), "n_weeks": len(grid),
           "start": str(grid[0].date()), "end": str(grid[-1].date()), "runtime_s": round(time.time() - t0, 1)}
    (ROOT / "docs" / "industry_valuation_dca_v7_result.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"[完成] {time.time()-t0:.0f}s → docs/industry_valuation_dca_v7_result.json")


def subwindow(uni, grid, cs, cl, bm):
    """分段（每 3 年一个独立窗口）检验最终候选，防止只看全期最优。"""
    finalists = [
        ("示例档_N10", BUY_EXAMPLE, SELL_BASE, 10),
        ("示例档_N20", BUY_EXAMPLE, SELL_BASE, 20),
        ("示例档_简单卖_N10", BUY_EXAMPLE, [(70, 0.70), (80, 0.40), (90, 0.0)], 10),
        ("1x_N10", [(30, 1.0)], SELL_BASE, 10),
        ("old_v2_rule", [(1, 5.0), (10, 3.0), (30, 1.0)], [(70, 0.50), (80, 0.0)], 1),
    ]
    windows = [(f"{yr}-01-01→{yr+3}-01-01", yr) for yr in range(2018, 2025)]
    rows = []
    for label, yr in windows:
        s0, s1 = pd.Timestamp(f"{yr}-01-01"), pd.Timestamp(f"{yr+3}-01-01")
        g = grid[(grid >= s0) & (grid < s1)]
        if len(g) < 100:
            continue
        cs2 = {k: v.loc[g] for k, v in cs.items()}
        cl2 = {k: v.loc[g] for k, v in cl.items()}
        print(f"\n== 窗口 {label}（{len(g)} 周）==")
        for name, buy, sell, N in finalists:
            r = run(uni, cs2, cl2, g, bm, buy_tiers=buy, sell_tiers=sell, N=N)
            bond = v2.bench_same_flows_bond(r["flows"], bm, g)
            hold = v2.bench_same_flows_hold(uni, cl2, r["flows"], g)
            row = {"window": label, "name": name, "irr": r["irr"], "twr": r["twr"], "mdd": r["mdd"],
                   "total_invested": r["total_invested"], "end_value": r["end_value"],
                   "bond_irr": bond["irr"], "hold_irr": hold["irr"], "hold_mdd": hold["mdd"],
                   "vs_bond_pp": (r["irr"] - bond["irr"]) * 100,
                   "vs_hold_pp": (r["irr"] - hold["irr"]) * 100}
            u = unit_nav(r["values"], r["flow_in"])
            row["unit_mdd"] = float((u / np.maximum.accumulate(u) - 1).min())
            rows.append(row)
            print(f"  {name:<20} IRR {v2.fmt(row['irr']):>7} TWR {v2.fmt(row['twr']):>7} 回撤 {v2.fmt(row['mdd'],1):>7} "
                  f"中债 {v2.fmt(row['bond_irr']):>7} 等权持有 {v2.fmt(row['hold_irr']):>7} "
                  f"投入 {row['total_invested']:.0f}")
    out = {"rows": rows, "n_universe": len(uni)}
    (ROOT / "docs" / "industry_valuation_dca_v7_subwindow.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("\n[完成] docs/industry_valuation_dca_v7_subwindow.json")


if __name__ == "__main__":
    main()
