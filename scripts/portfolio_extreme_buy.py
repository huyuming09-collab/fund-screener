# -*- coding: utf-8 -*-
"""极端低估加仓 + 换半导体系股票池的三仓组合回测（用户口径，2026-12-24 预登记）。

为什么写这个脚本
----------------
用户 m05767 提了三件事，前两件都指向同一处模型缺陷，第三件是换池检验：

  1) 「你的债券底仓很高。那理论上是能找到一个极端的场景下股票跌的特别低，然后债券多减一些
      买入股票，在一段时间里股票肯定超过债券。而且我的股票不买的时候都是放在债券里能吃到
      债券收益。所以还是有债券打底的。」
     → **指出缺陷**：现行引擎 `portfolio_ratio_optimizer.py:260` 的
       `budgetE = total * wE_now` 把股票预算写死成固定比例，**再便宜也不能多买**，
       正是用户说的「极端低估时该多减债买股」做不到。
       后半句「不买的时候放债券吃收益」现行引擎已经做到（弹药在债仓按中债计息）。
  2) 「还有就是医疗目前是处于历史比较低的位置，买入它还处于潜伏期，没起来是正常的。」
     → 需要给出医药**当前**的生产口径分位，并单独检验「只投医药」在样本内到底怎样、
       拖累发生在哪一段，而不是笼统说「医药是拖累」。
  3) 「你换成半导体之类的呢？」
     → 把股票池换成半导体 / 芯片 / 电子，同口径重跑。

预登记口径（**跑之前定死，不看结果改**）
----------------------------------------
【机制 A · 极端低估突破固定比例上限】
  唯一改动是把固定的 `wE_target` 换成随估值分位上浮的 `wE_eff`：
      q = 股票池各标的综合估值分位的**中位数**（抗单标的噪声）
      boost(q):  q≤5 → +25pp｜q≤10 → +18pp｜q≤15 → +12pp｜q≤20 → +6pp｜q>20 → +0pp
      wE_eff = min(wE_base + boost(q), wE_cap)，wE_cap 预登记 0.35（股票仓最多 35%）
  其余**一字不改**：弹药约束仍为 `可用弹药 = 债仓 − 组合总值×10%`（加仓只能来自债仓，
  不加杠杆）；分位≥70 的标的 mult=0 按月定卖；买速/卖速沿用已优化值；买卖 0 费。
  消融对照：boost 关闭（= 现行引擎，作为基准），以及 wE_cap ∈ {0.25, 0.35, 0.50}。

【机制 B · 换半导体系股票池】
  SEMI-A H30184 半导体（PE 2013-06-28 起，发布 2013-07-15）
  SEMI-B H30007 中证芯片产业（PE 2012-12-04 起，发布 2012-12-20）
  SEMI-C CSI930652 中证电子（PE 2015-05-20 起，发布 2015-06-05）
  对照组：V1 现行五只（沪深300/中证500/全指可选/中证医药卫生/中证信息技术）、
          W300 只投沪深300、PHARMA 只投中证医药卫生。
  **股息口径（关键，见下）**：半导体/芯片无本地股息率来源，`build_tri` 会退到 2.0% 假设，
  而半导体真实股息率远低于此，用 2.0% 会凭空给半导体加约 1.7pp/年收益。因此半导体系腿
  主口径按 **0.3%/年** 计（`DIV_SEMI`），并同时跑 **0%** 与 **2.0%** 两端给出区间，
  避免用一个虚高的数字「证明」半导体更好。中证电子有实测 0.75%，主口径用 0.75%。

【机制 C · 医药低位检验】
  报当前（2026-12）各医药指数生产口径分位；只投医药的组合按同样口径跑全程与分段。

【窗口】
  主窗口 2013-12-19 ~ 2026-11-27（与既有 docs/31~35 一致）。
  半导体系额外跑 2016-01-01 起（多 2.5 年 PE 历史，分位噪声更小）作稳健性对照。

用法
----
    .venv\\Scripts\\python.exe scripts\\portfolio_extreme_buy.py [--json 路径]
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
import industry_valuation_backtest as ivb  # noqa: E402

START_DEFAULT = pro.START_DEFAULT          # 2013-12-19
END = pro.END                              # 2026-11-27
PACE_BUY, PACE_SELL = 0.50, 0.20          # docs/35 已优化的节奏

# ---- 机制 A 参数（预登记）----
BOOST_STEPS = [(5.0, 0.25), (10.0, 0.18), (15.0, 0.12), (20.0, 0.06)]  # 依次判 ≤
WE_CAPS = [0.25, 0.35, 0.50]              # 股票仓绝对上限，预登记三档
WE_CAP_DEFAULT = 0.35
# 上限必须是对**实际持仓**的硬约束，而不只是目标值。首跑时自检抓到：只压目标不压持仓，
# 股票上涨会让实际股票仓漂到 36.88%（超过 35% 上限）。故每周收益结算后检查，
# 实际股票仓 > wE_cap 时削回上限，钱回债仓。这样「上限」二字才是字面成立的。

# ---- 股息假设（预登记，见 docstring）----
DIV_SEMI = 0.0030        # 半导体/芯片：真实股息率低，主口径 0.3%/年
DIV_ELEC = 0.0075        # 中证电子：蛋卷实测当前股息率 0.75%
DIV_WIDE = None          # None = 沿用 sit.load_div_yield 的既有回退口径

# ---- 股票池定义（预登记）----
POOLS = {
    "V1 现行五只":   (["SH000300", "SH000905", "SH000989", "CSI000933", "CSI000935"], DIV_WIDE),
    "W300 只投沪深300": (["SH000300"], DIV_WIDE),
    "SEMI-A 半导体":   (["H30184"], DIV_SEMI),
    "SEMI-B 芯片产业":  (["H30007"], DIV_SEMI),
    "SEMI-C 中证电子":  (["CSI930652"], DIV_ELEC),
    "PHARMA 只投医药":  (["CSI000933"], DIV_WIDE),
    "MED+SEMI 医药+半导体": (["CSI000933", "H30184"], DIV_SEMI),
}

# ---- 比例候选（预登记，围绕 docs/35 的三档推荐）----
RATIOS = [(0.20, 0.10), (0.20, 0.20), (0.20, 0.30), (0.30, 0.20), (0.40, 0.20)]


def boost_of(q: float) -> float:
    """综合分位 q → 股票目标比例上浮量（预登记阶梯）。"""
    if q is None or np.isnan(q):
        return 0.0
    for hi, b in BOOST_STEPS:
        if q <= hi:
            return b
    return 0.0


# ------------------------------------------------------------------ 数据清洗
# 首跑发现半导体系指数的 close 缓存有三类脏数据，若不处理会算出**虚假结论**：
#   ① H30184 半导体 2013-06-28 值为 0（前后都是 1450+）→ 该周收益 −100%，全收益净值归零，
#      年化算出 inf；
#   ② H30007 芯片产业 2012-12-19→2015-12-31 **整整 1107 天无数据**，而该指数 2012-12-20 发布，
#      回测窗口正好落在空白期 → 出现一次 −57.5% 的假收益，把年化「抬高」到 8.36%；
#   ③ 各指数 close 都有 publish 日之前的**回溯编制**数据（如 CSI930652 电子 publish 2015-06-05
#      但数据从 2005 起），这部分不可投资，此前 docs/34 已确立必须截断，本脚本首跑时漏了。
# 因此这里加 `clean_close_guard`，并把清洗结果逐条打印，保证透明。
GAP_DAYS_LIMIT = 20        # 相邻两点间隔超过此天数视为数据缺口


def clean_close_guard(code: str, grid_start: pd.Timestamp):
    """返回 (清洗后的日频 close, 清洗说明列表, 是否可用)。

    规则（预登记）：
      a) 剔除 ≤0 的坏点（价格指数不可能非正）；
      b) 按指数**发布日**截断，只用 publish 之后的数据（回溯编制不可投资）；
      c) 剔除窗口起点之前的孤立伪点；
      d) 检查 grid_start 之后是否仍有 >GAP_DAYS_LIMIT 天的缺口 —— 有则该腿**不可用**
         （宁可少一个标的，也不要一个用缺口算出来的假收益）。
    """
    notes = []
    cl = sit.load_close_clean(code)
    if cl is None or cl.empty:
        return None, [f"{code} 无 close 缓存"], False
    n0 = len(cl)

    # a) 剔除非正值
    bad = cl[cl <= 0]
    if len(bad):
        notes.append(f"剔除 {len(bad)} 个非正坏点：" +
                     "、".join(f"{t.date()}={v}" for t, v in bad.items()))
        cl = cl[cl > 0]
    if cl.empty:
        return None, notes + ["剔除非正点后为空"], False

    # b) 按发布日截断（回溯编制数据不可投资）
    pub = sit.load_publish(code)
    if pub is not None and not pd.isna(pub):
        before = cl[cl.index < pub]
        if len(before):
            notes.append(f"按发布日 {pub.date()} 截断，弃用之前 {len(before)} 个回溯编制点"
                         f"（{before.index.min().date()}~{before.index.max().date()}）")
            cl = cl[cl.index >= pub]
    if cl.empty:
        return None, notes + ["按发布日截断后为空"], False

    # c) 起点须在 grid_start 之前有足够历史，否则该腿不可用
    if cl.index.min() > grid_start + pd.Timedelta(days=40):
        notes.append(f"可用起点 {cl.index.min().date()} 晚于窗口起点 {grid_start.date()}，不可用")
        return None, notes, False

    # d) 窗口内是否仍有大缺口
    win = cl[cl.index >= grid_start]
    if len(win) >= 2:
        gaps = win.index.to_series().diff()
        big = gaps[gaps > pd.Timedelta(days=GAP_DAYS_LIMIT)]
        if len(big):
            for t, g in big.items():
                notes.append(f"窗口内数据缺口 {(t-g).date()}→{t.date()}（{g.days} 天），该腿不可用")
            return None, notes, False
    notes.append(f"清洗后 {len(cl)} 点（原 {n0}），可用区间 {cl.index.min().date()}~{cl.index.max().date()}")
    return cl, notes, True


# ------------------------------------------------------------------ 数据
def build_legs(pool_name: str, codes, div_override, grid):
    """加载某股票池的腿：[(code,name,tri)] + 周度净收益 + 估值分位信号。

    div_override 为 None 时沿用既有回退口径；否则强制用该常数作股息率。
    **每条腿都经 clean_close_guard 清洗**（剔坏点、按发布日截断、查窗口内缺口），
    不可用的腿直接剔除并打印原因 —— 宁可少一个标的，也不要缺口算出的假收益。
    """
    meta = {x["code"]: x for x in ivb.load_web_indices()}
    legs, notes = [], []
    grid_start = grid[0]
    for c in codes:
        cl, cnotes, usable = clean_close_guard(c, grid_start)
        name = (meta.get(c) or {}).get("name", c)
        for n in cnotes:
            notes.append(f"  {c} {name}：{n}" if n == cnotes[0] else f"      {n}")
        if not usable or cl is None:
            notes.append(f"  ✗ {c} {name}：剔除（数据不可用）")
            continue
        if div_override is None:
            dy, dc, src = sit.load_div_yield(c)
        else:
            dy, dc, src = None, div_override, f"预登记假设 {div_override*100:.2f}%/年"
        tri = sit.build_tri(cl, dy, dc)
        legs.append((c, name, tri))
        notes.append(f"  ✓ {c} {name}：股息口径 {src}")
    return legs, notes


def legs_to_ret_sig(legs, grid):
    e_ret = [pro.net_weekly_return(l[2]) for l in legs]
    e_sig = [pro.build_signal(l[0], grid) for l in legs]
    return e_ret, e_sig


# ------------------------------------------------------------------ 引擎（含机制 A）
def run_portfolio_extreme(wD, wE_base, grid, d_ret, e_ret, e_sig, bond_ret, *,
                          pace_buy=PACE_BUY, pace_sell=PACE_SELL,
                          bond_floor=pro.BOND_FLOOR, band=pro.BAND, rebal_d=True,
                          use_boost=True, wE_cap=WE_CAP_DEFAULT):
    """与 pro.run_portfolio 完全同构，**唯一差别**是股票预算随估值分位上浮。

    pro.run_portfolio 的原逻辑（第 260 行）是：
        budgetE = total * wE_now          # 写死，再便宜也不能多买
    本函数改为：
        q = 各标的综合分位的中位数
        wE_eff = min(wE_base + boost(q), wE_cap)
        budgetE = total * wE_eff
    use_boost=False 时 wE_eff ≡ wE_base，须与 pro.run_portfolio 逐点一致（自检①）。
    """
    total0 = 100.0
    nE = len(e_ret)
    vD = total0 * wD
    vB = total0 * (1.0 - wD)
    vE = np.zeros(nE, dtype=float)

    values, bond_ratio, eq_ratio, d_ratio = [], [], [], []
    wE_eff_hist, boost_hist, q_hist = [], [], []
    rebal_dates = set(pd.date_range(grid[0], grid[-1], freq="QE"))
    n_buy_m = n_sell_m = ammo_dry_m = stock_free_wk = 0
    eq_cap_wk = 0                 # 股票仓触及目标上限的周数（与 pro 引擎同名字段）
    eq_peak = 0.0

    for i, T in enumerate(grid):
        wk = T.to_period("W")
        if wk in d_ret.index:
            vD *= (1.0 + float(d_ret.loc[wk]))
        if wk in bond_ret.index:
            vB *= (1.0 + float(bond_ret.loc[wk]))
        for j in range(nE):
            if wk in e_ret[j].index:
                vE[j] *= (1.0 + float(e_ret[j].loc[wk]))
        total = vB + vD + float(vE.sum())
        if float(vE.sum()) <= 1e-9:
            stock_free_wk += 1

        is_month_start = (i == 0) or (T.month != grid[i - 1].month)
        if is_month_start and nE and total > 0:
            pcts = [float(e_sig[j].iloc[i]) for j in range(nE)]
            valid = [p for p in pcts if not np.isnan(p)]
            q = float(np.median(valid)) if valid else float("nan")
            b = boost_of(q) if use_boost else 0.0
            wE_eff = min(max(wE_base + b, 0.0), wE_cap)
            wE_eff_hist.append(wE_eff); boost_hist.append(b); q_hist.append(q)

            mults = np.array([pro.dca_mult(p) for p in pcts])
            budgetE = total * wE_eff
            want_list = [budgetE * (mults[j] / nE) for j in range(nE)]
            want_sum = sum(want_list)
            if want_sum > budgetE + 1e-9 and want_sum > 0:
                scale = budgetE / want_sum
                want_list = [w * scale for w in want_list]
            for j in range(nE):
                gap = want_list[j] - vE[j]
                if gap < -1e-9:
                    sell = min(-gap * pace_sell, vE[j])
                    if sell > 1e-9:
                        vE[j] -= sell; vB += sell; n_sell_m += 1
            total = vB + vD + float(vE.sum())
            for j in range(nE):
                gap = want_list[j] - vE[j]
                if gap > 1e-9:
                    ammo_avail = max(0.0, vB - total * bond_floor)
                    if ammo_avail <= 1e-9:
                        ammo_dry_m += 1
                        continue
                    buy = min(gap * pace_buy, ammo_avail)
                    if buy > 1e-9:
                        vE[j] += buy * (1 - pro.TRADE_FEE); vB -= buy; n_buy_m += 1
                        total = vB + vD + float(vE.sum())

        if rebal_d and T in rebal_dates and total > 0:
            cur = vD / total
            if abs(cur - wD) > band:
                delta = total * wD - vD
                ammo_avail = max(0.0, vB - total * bond_floor)
                if delta > 0 and ammo_avail > 0:
                    s = min(delta, ammo_avail); vD += s; vB -= s
                elif delta < 0:
                    s = min(-delta, vD); vD -= s; vB += s

        total = vB + vD + float(vE.sum())

        # ---- 硬上限：实际股票仓不得超 wE_cap ----
        # 位置很关键：必须在**所有交易（月度定投买入、D/B 再平衡）之后、记录持仓之前**执行。
        # 首跑时放在收益结算之后，月度买入又把仓位顶到 35.07%，上限名不副实。
        if nE and total > 0 and use_boost:
            eq_val = float(vE.sum())
            if eq_val / total > wE_cap + 1e-12:
                excess = eq_val - total * wE_cap
                for j in range(nE):
                    cut = excess * (vE[j] / eq_val) if eq_val > 0 else 0.0
                    if cut > 1e-12:
                        vE[j] -= cut
                        vB += cut          # 卖出所得回债仓，弹药变多
                total = vB + vD + float(vE.sum())

        values.append(total)
        bond_ratio.append(vB / total if total > 0 else 1.0)
        eqr = float(vE.sum()) / total if total > 0 else 0.0
        eq_ratio.append(eqr)
        d_ratio.append(vD / total if total > 0 else 0.0)
        eq_peak = max(eq_peak, eqr)
        if eqr > 1e-9 and eqr >= wE_cap - 1e-12:
            eq_cap_wk += 1          # 触及硬上限的周数（说明上限真的绑定过）

    return dict(values=values, bond_ratio=bond_ratio, eq_ratio=eq_ratio, d_ratio=d_ratio,
                end_val=values[-1] if values else float("nan"),
                n_buy_m=n_buy_m, n_sell_m=n_sell_m, ammo_dry_m=ammo_dry_m,
                stock_free_wk=stock_free_wk, eq_cap_wk=eq_cap_wk, eq_peak=eq_peak,
                wE_eff_hist=wE_eff_hist, boost_hist=boost_hist, q_hist=q_hist)


def metrics(res, grid, bond_ret):
    m = pro.full_metrics(res, grid)
    bc, bm = bond_cagr_on(grid, bond_ret)
    m["bond_cagr"] = bc; m["bond_mdd"] = bm
    m["beat_bond"] = bool(m["cagr"] > bc)
    m["excess_pp"] = (m["cagr"] - bc) * 100.0
    m["eq_peak"] = res["eq_peak"]
    if res["boost_hist"]:
        bh = np.array(res["boost_hist"], dtype=float)
        m["boost_m"] = int((bh > 0).sum()); m["n_m"] = int(len(bh))
        m["wE_eff_avg"] = float(np.mean(res["wE_eff_hist"]))
    else:
        m["boost_m"] = 0; m["n_m"] = 0; m["wE_eff_avg"] = float("nan")
    return m


def bond_cagr_on(grid, bond_ret):
    v, vals = 100.0, []
    for T in grid:
        wk = T.to_period("W")
        if wk in bond_ret.index:
            v *= (1.0 + float(bond_ret.loc[wk]))
        vals.append(v)
    return sit.cagr(vals, grid), sit.mdd(vals)


def fmt_row(m):
    return (f"{m['cagr']*100:6.2f}% {m['mdd']*100:8.2f}% "
            f"{m['calmar'] if m['calmar'] is not None else float('nan'):6.3f} "
            f"{int(m['r3_neg']):>4}/{int(m['r3_n']):<4} "
            f"{m['r3_min']*100:8.2f}% {m['excess_pp']:+7.2f}pp "
            f"{m['eq_avg']*100:5.1f}% {m['eq_peak']*100:5.1f}%")


HDR = (f"  {'D/B/E':>12} | {'年化':>7} {'回撤':>8} {'Calmar':>6} | {'3年负':>9} "
       f"{'最差3年':>8} {'超中债':>8} | {'均股票仓':>7} {'峰股票仓':>7}")


def run_window(start, end, d_tri, bond_w, pool, div_override):
    """在指定窗口、指定池上跑全部比例，返回 (grid, rows, notes)。"""
    codes, divo = pool
    grid = pd.date_range(pd.Timestamp(start), pd.Timestamp(end), freq="W-FRI")
    d_ret = pro.net_weekly_return(d_tri)
    bond_ret = bond_w
    legs, notes = build_legs("", codes, div_override if div_override is not None else divo, grid)
    if not legs:
        return None, None, notes
    e_ret, e_sig = legs_to_ret_sig(legs, grid)
    return (grid, (d_ret, e_ret, e_sig, bond_ret), notes)


# ------------------------------------------------------------------ 主流程
def main(argv=None):
    ap = argparse.ArgumentParser(description="极端低估加仓与半导体系股票池回测")
    ap.add_argument("--json", default=None)
    ap.add_argument("--start", default=str(START_DEFAULT.date()))
    ap.add_argument("--end", default=str(END.date()))
    args = ap.parse_args(argv)

    # 红利池与债仓一次加载
    d_close = sit.load_close_clean(pro.D_CODE)
    dy, dc, dsrc = sit.load_div_yield(pro.D_CODE)
    d_tri = sit.build_tri(d_close, dy, dc)
    bond_w = pro.bond_weekly_return_net()

    print("=" * 108)
    print("  极端低估加仓 + 换半导体系股票池 三仓组合回测（预登记口径）")
    print("=" * 108)
    print(f"  主窗口 {args.start} ~ {args.end}；初始资金固定 100，中间不加钱")
    print(f"  红利池 {pro.D_NAME} {pro.D_CODE}（一次性买入）股息口径 {dsrc}")
    print(f"  债仓 中债新综合财富指数，扣 {pro.BOND_FEE_ANNUAL*100:.2f}%/年，底仓 "
          f"{pro.BOND_FLOOR*100:.0f}%，其余作弹药（不买股票时仍在债仓吃息）")
    print(f"  成本 指数持有 {pro.EQUITY_FEE_ANNUAL*100:.2f}%/年，买卖 {pro.TRADE_FEE*100:.2f}")
    print(f"  节奏 买速 {PACE_BUY} / 卖速 {PACE_SELL}（docs/35 优化值）")
    print(f"  机制A boost 阶梯 {BOOST_STEPS}，wE_cap ∈ {WE_CAPS}")
    print(f"  半导体股息主口径 {DIV_SEMI*100:.2f}%/年；电子 {DIV_ELEC*100:.2f}%/年")

    results = {"window": [args.start, args.end], "boost_steps": BOOST_STEPS}

    # ============ 自检 ①：boost 关闭时须与现行引擎逐点一致 ============
    print("\n" + "=" * 108)
    print("  【自检】boost 关闭时，本引擎须与 pro.run_portfolio 逐点一致（否则结果不可用）")
    print("=" * 108)
    grid0 = pd.date_range(pd.Timestamp(args.start), pd.Timestamp(args.end), freq="W-FRI")
    d_ret0 = pro.net_weekly_return(d_tri)
    base_codes, base_div = POOLS["V1 现行五只"]
    legs0, notes0 = build_legs("", base_codes, base_div, grid0)
    for n in notes0:
        print(n)
    e_ret0, e_sig0 = legs_to_ret_sig(legs0, grid0)
    ok_all = True
    for wD, wE in RATIOS[:3]:
        a = pro.run_portfolio(wD, wE, grid0, d_ret0, e_ret0, e_sig0, bond_w,
                              pace_buy=PACE_BUY, pace_sell=PACE_SELL)
        b = run_portfolio_extreme(wD, wE, grid0, d_ret0, e_ret0, e_sig0, bond_w,
                                  use_boost=False)
        va = np.array(a["values"]); vb = np.array(b["values"])
        diff = float(np.max(np.abs(va - vb) / np.maximum(np.abs(va), 1e-9)))
        ok = diff < 1e-9
        ok_all &= ok
        print(f"    D{wD*100:.0f}/E{wE*100:.0f}：最大相对差 {diff:.2e} → {'OK' if ok else '✗'}")
    # 自检 ②：三池合计恒等 100%，且股票仓不得超 wE_cap
    r2 = run_portfolio_extreme(0.20, 0.20, grid0, d_ret0, e_ret0, e_sig0, bond_w,
                               use_boost=True, wE_cap=0.35)
    tot = (np.array(r2["d_ratio"]) + np.array(r2["bond_ratio"]) + np.array(r2["eq_ratio"]))
    c2 = float(np.max(np.abs(tot - 1.0))) < 1e-6
    c3 = max(r2["eq_ratio"]) <= 0.35 + 1e-9
    c4 = min(r2["bond_ratio"]) >= -1e-9
    print(f"    三池合计恒等 100%：最大偏离 {float(np.max(np.abs(tot-1))):.2e} → {'OK' if c2 else '✗'}")
    print(f"    股票仓未超上限 35%：峰值 {max(r2['eq_ratio'])*100:.2f}% → {'OK' if c3 else '✗'}")
    print(f"    债仓市值非负：最低 {min(r2['bond_ratio'])*100:.2f}% → {'OK' if c4 else '✗'}")
    ok_all &= (c2 and c3 and c4)
    print(f"  自检总体：{'全部通过' if ok_all else '未通过，结果不可用'}")
    if not ok_all:
        return 1

    # ============ 一 · 机制 A：极端低估突破固定比例（用户第1点）============
    print("\n" + "=" * 108)
    print("  一 · 机制A：极端低估时从债仓多拿钱买股票（用户：债券多减一些买入股票）")
    print("  基准池 V1 现行五只；wE_cap = 股票仓绝对上限")
    print("=" * 108)
    g1 = pd.date_range(pd.Timestamp(args.start), pd.Timestamp(args.end), freq="W-FRI")
    d_ret1 = pro.net_weekly_return(d_tri)
    legs1, _ = build_legs("", base_codes, base_div, g1)
    e_ret1, e_sig1 = legs_to_ret_sig(legs1, g1)
    a_rows = []
    print(HDR)
    print("  " + "-" * (len(HDR) + 2))
    for wD, wE in RATIOS:
        for label, kw in [("boost关闭（现行引擎）", dict(use_boost=False)),
                          ("boost开 cap=25%", dict(use_boost=True, wE_cap=0.25)),
                          ("boost开 cap=35%", dict(use_boost=True, wE_cap=0.35)),
                          ("boost开 cap=50%", dict(use_boost=True, wE_cap=0.50))]:
            res = run_portfolio_extreme(wD, wE, g1, d_ret1, e_ret1, e_sig1, bond_w, **kw)
            m = metrics(res, g1, bond_w)
            m.update(wD=wD, wE=wE, wB=round(1.0 - wD - wE, 10), mode=label)
            a_rows.append(m)
            tag = f"D{wD*100:.0f}/B{m['wB']*100:.0f}/E{wE*100:.0f} {label[:14]:<14}"
            print(f"  {tag:>26} | {fmt_row(m)}")
        print("  " + "-" * (len(HDR) + 2))
    results["mechanism_a"] = a_rows
    print("\n  读法：「boost开启的月数/总月数」= 估值低到触发加仓的月份占比；")
    print("  「峰股票仓」= 期间股票仓实际达到的最高点（不是目标）。")

    # ============ 二 · 机制 B：换半导体系股票池（用户第3点）============
    print("\n" + "=" * 108)
    print("  二 · 机制B：股票池换成半导体 / 芯片 / 电子（用户：你换成半导体之类的呢？）")
    print("=" * 108)
    b_rows = []
    grid_b = pd.date_range(pd.Timestamp(args.start), pd.Timestamp(args.end), freq="W-FRI")
    d_ret_b = pro.net_weekly_return(d_tri)
    for pname, (codes, divo) in POOLS.items():
        print(f"\n  ---- 池：{pname} ----")
        legs, notes = build_legs("", codes, divo, grid_b)
        for n in notes:
            print(n)
        if not legs:
            print("    无可用标的，跳过")
            continue
        e_ret, e_sig = legs_to_ret_sig(legs, grid_b)
        print(HDR)
        print("  " + "-" * (len(HDR) + 2))
        for wD, wE in RATIOS:
            res = run_portfolio_extreme(wD, wE, grid_b, d_ret_b, e_ret, e_sig, bond_w,
                                        use_boost=True, wE_cap=0.35)
            m = metrics(res, grid_b, bond_w)
            m.update(pool=pname, wD=wD, wE=wE, wB=round(1.0 - wD - wE, 10))
            b_rows.append(m)
            tag = f"D{wD*100:.0f}/B{m['wB']*100:.0f}/E{wE*100:.0f}"
            print(f"  {tag:>26} | {fmt_row(m)}")
    results["mechanism_b"] = b_rows

    # ---- 半导体股息敏感性（0% / 0.3% / 2.0%）----
    print("\n" + "=" * 108)
    print("  二之二 · 半导体股息口径敏感性（关键：用 2.0% 假设会虚增收益）")
    print("=" * 108)
    semi_codes = {"H30184 半导体": ["H30184"], "H30007 芯片产业": ["H30007"]}
    sens_rows = []
    for pname, codes in semi_codes.items():
        print(f"\n  ---- {pname} ----")
        print(f"  {'股息假设':>10} | " + " ".join(f"{'D'+str(int(d*100))+'/E'+str(int(e*100)):>10}"
                                                   for d, e in RATIOS))
        print("  " + "-" * 74)
        for dv, dlabel in [(0.0, "0%"), (DIV_SEMI, "0.3%(主)"), (0.02, "2.0%(虚高)")]:
            legs, _ = build_legs("", codes, dv, grid_b)
            e_ret, e_sig = legs_to_ret_sig(legs, grid_b)
            cells = []
            for wD, wE in RATIOS:
                res = run_portfolio_extreme(wD, wE, grid_b, d_ret_b, e_ret, e_sig, bond_w,
                                            use_boost=True, wE_cap=0.35)
                m = metrics(res, grid_b, bond_w)
                cells.append(f"{m['cagr']*100:9.2f}%")
                sens_rows.append(dict(pool=pname, div=dlabel, wD=wD, wE=wE,
                                      cagr=m["cagr"], mdd=m["mdd"]))
            print(f"  {dlabel:>12} | " + " ".join(cells))
    results["semi_div_sensitivity"] = sens_rows
    print("\n  读法：同一指数、同一比例，仅股息假设不同，年化就差这么多 ——")
    print("  所以「换半导体更好」这句话，在虚高股息假设下是量出来的假象。")

    # ---- 半导体长历史窗口对照（2016 起，分位噪声更小）----
    print("\n" + "=" * 108)
    print("  二之三 · 稳健性：2016-01-01 起（PE 历史更长，分位信号噪声更小）")
    print("=" * 108)
    b2_rows = []
    grid2 = pd.date_range(pd.Timestamp("2016-01-01"), pd.Timestamp(args.end), freq="W-FRI")
    d_ret2 = pro.net_weekly_return(d_tri)
    for pname in ["V1 现行五只", "W300 只投沪深300", "SEMI-A 半导体", "SEMI-B 芯片产业",
                  "SEMI-C 中证电子", "PHARMA 只投医药"]:
        codes, divo = POOLS[pname]
        legs, _ = build_legs("", codes, divo, grid2)
        if not legs:
            continue
        e_ret, e_sig = legs_to_ret_sig(legs, grid2)
        for wD, wE in [(0.20, 0.10), (0.20, 0.20)]:
            res = run_portfolio_extreme(wD, wE, grid2, d_ret2, e_ret, e_sig, bond_w,
                                        use_boost=True, wE_cap=0.35)
            m = metrics(res, grid2, bond_w)
            m.update(pool=pname, wD=wD, wE=wE)
            b2_rows.append(m)
            print(f"  {pname:<18} D{wD*100:.0f}/E{wE*100:.0f} | "
                  f"{m['cagr']*100:6.2f}% {m['mdd']*100:8.2f}% "
                  f"3年负 {int(m['r3_neg']):>3}/{int(m['r3_n']):<3} "
                  f"最差3年 {m['r3_min']*100:7.2f}%  超中债 {m['excess_pp']:+6.2f}pp "
                  f"(中债 {m['bond_cagr']*100:.2f}%)")
    results["window_2016"] = b2_rows

    # ============ 三 · 检验 C：医药低位（用户第2点）============
    print("\n" + "=" * 108)
    print("  三 · 机制C：医药当前到底在什么位置（用户：医疗处于历史比较低的位置）")
    print("=" * 108)
    raw = (ROOT / "web" / "data.js").read_text(encoding="utf-8")
    import re
    mm = re.search(r"window\.CARD_DATA\s*=\s*(\{.*\})\s*;?\s*$", raw, re.S)
    wdata = json.loads(mm.group(1))
    idx = wdata["eq_index"]["indices"]
    kw = ["医药", "医疗", "生物", "创新药"]
    print(f"  {'代码':<12}{'名称':<22}{'分位%':>8}  {'档位':<8}{'股息率':>8}  估值风格")
    print("  " + "-" * 78)
    pharma_rows = []
    for x in idx:
        n = x.get("name", "")
        if any(k in n for k in kw) and x.get("type") in ("行业", "策略", "海外"):
            pharma_rows.append(dict(code=x.get("code"), name=n, pct=x.get("percentile"),
                                    tier=x.get("tier"), dyr=x.get("div_yield"),
                                    vstyle=x.get("valuation_style")))
            print(f"  {str(x.get('code')):<12}{n:<22}"
                  f"{(x.get('percentile') if x.get('percentile') is not None else float('nan')):>8.2f}  "
                  f"{str(x.get('tier')):<8}{str(x.get('div_yield')):>8}  {x.get('valuation_style')}")
    results["pharma_current"] = pharma_rows

    # 只投医药的分段表现：拖累发生在哪一段
    print("\n  ---- 只投中证医药卫生（CSI000933）的分段表现（D20/E20/B60）----")
    g_c = pd.date_range(pd.Timestamp(args.start), pd.Timestamp(args.end), freq="W-FRI")
    d_ret_c = pro.net_weekly_return(d_tri)
    legs_c, _ = build_legs("", ["CSI000933"], DIV_WIDE, g_c)
    e_ret_c, e_sig_c = legs_to_ret_sig(legs_c, g_c)
    from portfolio_ratio_stable import PERIODS
    print(f"  {'时段':<22}{'组合年化':>9}{'组合回撤':>10}{'同额中债':>9}{'超额':>9}{'是否赢债':>9}")
    print("  " + "-" * 74)
    ph_seg = []
    for name, a, b in PERIODS:
        gg = g_c[(g_c >= pd.Timestamp(a)) & (g_c <= pd.Timestamp(b))]
        if len(gg) < 60:
            continue
        esig = [s.reindex(gg).ffill() for s in e_sig_c]
        res = run_portfolio_extreme(0.20, 0.20, gg, d_ret_c, e_ret_c, esig, bond_w,
                                    use_boost=True, wE_cap=0.35)
        m = metrics(res, gg, bond_w)
        ph_seg.append(dict(period=name, cagr=m["cagr"], mdd=m["mdd"],
                           bond=m["bond_cagr"], excess=m["excess_pp"], beat=m["beat_bond"]))
        print(f"  {name:<22}{m['cagr']*100:8.2f}%{m['mdd']*100:9.2f}%"
              f"{m['bond_cagr']*100:8.2f}%{m['excess_pp']:+8.2f}pp{'是' if m['beat_bond'] else '否':>9}")
    results["pharma_segments"] = ph_seg
    print("\n  读法：医药的拖累不是均匀分布的，要看是哪一段拖的 —— 若集中在某一段，")
    print("  而那段正是医药高估值期，则「现在低位买是潜伏期」这个说法有数据基础。")

    if args.json:
        Path(args.json).write_text(json.dumps(results, ensure_ascii=False, indent=2,
                                              default=float), encoding="utf-8")
        print(f"\n  JSON 已存 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
