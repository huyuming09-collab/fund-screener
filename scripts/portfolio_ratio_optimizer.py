"""三池组合比例与买卖节奏优化回测（用户口径，2026-12-24 预登记）。

用户口径（逐条对应用户原话，m05597 / m05647）：
  1) 「红利类不定投，红利是单独的一个池。定投只有行业或者宽基指数，选几只有代表性的
      指数来测」→ 红利低波 = 独立的 D 池，**一次性买入持有，不定投**；股票池只放
      代表性宽基/行业指数。
  2) 「这个可以不持有股票，当发现市场上确实处于极端牛市所有值得买的指数估值都在创新高，
      那就不买也行」→ **股票仓可以为 0**。
  3) 「不是持有现金，弹药库是放到债券里面」→ **没有独立现金桶**，弹药就是债仓里可动用的
      部分（债仓市值 − 底仓），按中债计息。
  4) 「是一开始总金额固定」→ 初始总资金 100 固定，**之后不再加钱**。
  5) 「买入指数的过程都是定投，卖出是定卖。卖到没钱了就停止」→ 股票仓从 0 开始，
      **按月定投买入、按月定卖卖出**；弹药（债仓可动用部分）耗尽即停止买入。
  6) 「所以说这个买卖也要一个策略，如果买的太快刚跌下来没多久就买没钱了。卖的太快刚长起来
      就卖没了。卖的太慢又会在顶部吃满跌幅」→ **买入速度 pace_buy 与卖出速度 pace_sell
      是要优化的策略参数**，三种失败模式正是速度的三个方向。
  7) 「债券持有成本每年0.2%，指数0.3%，买入卖出不收费」→ 见 COST_* 常量。
  8) 「没有体现越跌越买这条规则」→ 目标仓位倍数随估值分位放大，越低估买得越多。
  9) 「整体三类比例平衡是怎么做的？比例动态调整也没有体现」→ D/B 两池季度再平衡（带宽），
      E 池靠定投/定卖向目标靠拢，情绪与红利天气倾斜可开关做消融。

结构（三池，合计 100%，无独立现金桶）：
  D 红利池   红利低波 CSIH30269，**一次性买入持有，不定投**（用户：红利单独一个池）
  B 债仓     中债新综合财富指数；**弹药库放这里**（债仓既做底仓又做弹药）
  E 股票池   代表性宽基/行业指数，**从 0 开始按月定投建立、按月定卖减仓**；极端牛市可空仓

预登记搜索空间与最优判据（**跑之前定死，不看结果改口径**）：
  第一部分·买卖节奏（用户明确要求「这个买卖也要一个策略」）
    pace_buy  ∈ {0.05, 0.10, 0.20, 0.35, 0.50, 1.00}   每月补上目标缺口的比例
    pace_sell ∈ {0.03, 0.05, 0.10, 0.20, 0.35, 1.00}   每月卖出当前持仓的比例
    失败模式对照：买太快→弹药在下跌初期耗尽；卖太快→踏空主升浪；卖太慢→顶部吃满跌幅
  第二部分·基准比例
    wD ∈ {0, 10, 20, 25, 30, 40}%      红利池（一次性买入）
    wE ∈ {0, 10, 20, 30, 40, 50}%      股票池目标（靠定投逐步建立）
    wB = 100% − wD − wE                债仓（=弹药库）
  约束① 全样本年化 ≥ 同额中债年化
  约束② 最大回撤 ≥ −25%
  目标   最大化 Calmar = 年化 / |最大回撤|
  同时报 年化 / 最大回撤 / 滚动3年负窗口数 / 最差3年 / 平均债仓 / 平均股票仓 /
        弹药耗尽周数 / 买入月数 / 卖出月数，并给 Pareto 前沿。

口径（全部预登记）：
  窗口     2013-12-19 ~ 2026-11-27（12.94 年）；起点 = 红利低波发布日
  成本     债券持有 0.20%/年；指数持有 0.30%/年；买入卖出 **不收费**（用户指定）
  收益     全收益：价格指数 + 股息率补回（周度，用上期股息率，无前视）
  交易频率 **每月月初**执行一次定投买入 / 定卖卖出（用户：定投、定卖）
  目标仓位 want_j = 组合总值 × wE / N × mult(分位_j)
           mult：≤10 → 2.0｜≤20 → 1.5｜≤30 → 1.2｜30~70 → 1.0｜≥70 → 0
           「越跌越买」在 mult 上；「定投/定卖」在 pace 上
  买入     buy = min((want_j − 持仓) × pace_buy, 可用弹药)；弹药用完即停止
  卖出     sell = (持仓 − want_j) × pace_sell，钱回债仓（弹药变多）
  弹药上限 债仓市值 − 组合总值 × BOND_FLOOR，BOND_FLOOR = 10%（债仓压舱底仓）
  资金模式 主口径 = 一次性投入 100，中间不加钱

用法：
  .venv\\Scripts\\python.exe scripts\\portfolio_ratio_optimizer.py
  .venv\\Scripts\\python.exe scripts\\portfolio_ratio_optimizer.py --json out.json
  .venv\\Scripts\\python.exe scripts\\portfolio_ratio_optimizer.py --ablation
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import small_index_timing_backtest as sit  # noqa: E402  复用数据加载与度量
import industry_valuation_backtest as ivb  # noqa: E402

END = pd.Timestamp("2026-11-27")
START_DEFAULT = pd.Timestamp("2013-12-19")      # 红利低波发布日，全程可投资

# ---- 成本（用户 2026-12-24 指定）----
BOND_FEE_ANNUAL = 0.0020      # 债券持有成本 0.2%/年
EQUITY_FEE_ANNUAL = 0.0030    # 指数持有成本 0.3%/年
TRADE_FEE = 0.0               # 买入卖出不收费（用户指定）

# ---- 结构 ----
D_CODE, D_NAME = "CSIH30269", "红利低波"        # 红利池：单独、一次性买入、不定投
BOND_FLOOR = 0.10             # 债仓压舱底仓（占组合总值），其余可作弹药

# E 池：有代表性的宽基 + 行业指数（用户 2026-12-24：定投只投行业或宽基指数）
E_POOL = [
    ("SH000300", "沪深300", "宽基·大盘"),
    ("SH000905", "中证500", "宽基·中盘"),
    ("SH000989", "全指可选", "行业·消费"),
    ("CSI000933", "中证医药卫生", "行业·医药"),
    ("CSI000935", "中证信息技术", "行业·信息"),
]

# ---- 预登记搜索空间 ----
GRID_PACE_BUY = [0.05, 0.10, 0.20, 0.35, 0.50, 1.00]
GRID_PACE_SELL = [0.03, 0.05, 0.10, 0.20, 0.35, 1.00]
GRID_D = [0.00, 0.10, 0.20, 0.25, 0.30, 0.40]
GRID_E = [0.00, 0.10, 0.20, 0.30, 0.40, 0.50]

BUY_Q = 30.0                  # 低估买入阈值（综合估值分位，低=便宜）
SELL_Q = 70.0                 # 高估卖出阈值
BAND = 0.05                   # D/B 两池再平衡带宽 ±5pp
MAX_DD_LIMIT = -0.25          # 约束② 最大回撤不得深于 −25%

# ---- 越跌越买：分位 → 目标仓位倍数 ----
DCA_MULT = [(10.0, 2.0), (20.0, 1.5), (30.0, 1.2), (70.0, 1.0)]   # 依次判 ≤；≥70 → 0


def dca_mult(pct: float) -> float:
    """分位 → 越跌越买倍数；分位 ≥70 返回 0（该标的目标仓位为 0）。"""
    if pct is None or np.isnan(pct):
        return 1.0
    if pct >= 70.0:
        return 0.0
    for hi, m in DCA_MULT:
        if pct <= hi:
            return m
    return 1.0


# ------------------------------------------------------------------ 数据
def load_assets():
    """返回 (d_tri, e_legs, bond_w, notes)。e_legs = [(code,name,tag,tri,close)]"""
    notes = []
    d_close = sit.load_close_clean(D_CODE)
    if d_close is None or d_close.empty:
        raise SystemExit("红利低波无 close 缓存，无法回测")
    dy, dy_const, dy_src = sit.load_div_yield(D_CODE)
    d_tri = sit.build_tri(d_close, dy, dy_const)
    pub = sit.load_publish(D_CODE)
    notes.append(f"D 红利池：{D_NAME} pub={pub.date() if pub else '?'}，"
                 f"close {d_close.index.min().date()}~{d_close.index.max().date()}，"
                 f"股息口径 {dy_src}")

    e_legs = []
    for code, name, tag in E_POOL:
        cl = sit.load_close_clean(code)
        pe, pe_src = sit.load_pe_clean(code)
        if cl is None or cl.empty or pe is None or pe.empty:
            notes.append(f"E {name}: 缺 close/PE 缓存，剔除")
            continue
        ey, ec, ey_src = sit.load_div_yield(code)
        tri = sit.build_tri(cl, ey, ec)
        e_legs.append((code, name, tag, tri, cl))
        notes.append(f"E {name}（{tag}）：close {cl.index.min().date()}~"
                     f"{cl.index.max().date()}，股息口径 {ey_src}，估值源 {pe_src}")

    bond_w = bond_weekly_return_net()
    notes.append(f"B 债仓：中债新综合财富指数，{bond_w.index.min()}~{bond_w.index.max()}，"
                 f"{len(bond_w)} 周，扣 {BOND_FEE_ANNUAL*100:.2f}%/年后年均 "
                 f"{bond_w.mean()*52*100:.2f}%")
    return d_tri, e_legs, bond_w, notes


def bond_weekly_return_net() -> pd.Series:
    """中债周度收益，扣用户指定的 0.2%/年持有成本。"""
    d = sit.pickle.load(open(sit.CACHE / "bond_index_wealth.pkl", "rb"))
    s = pd.Series(d["value"].values, index=pd.to_datetime(d["date"])).sort_index()
    s = s[~s.index.duplicated(keep="last")]
    w = s.resample("W-FRI").last().dropna()
    r = w.pct_change().dropna() - BOND_FEE_ANNUAL / 52.0
    r.index = r.index.to_period("W")
    return r


def net_weekly_return(tri: pd.Series) -> pd.Series:
    """全收益指数 → 周度净收益，扣指数持有成本 0.3%/年。"""
    r = tri.resample("W-FRI").last().pct_change().dropna() - EQUITY_FEE_ANNUAL / 52.0
    r.index = r.index.to_period("W")
    return r


def build_signal(code: str, grid: pd.DatetimeIndex) -> pd.Series:
    """E 池标的的综合估值分位（0-100，低=便宜），生产口径 PE/PB 复合分位。"""
    meta = {x["code"]: x for x in ivb.load_web_indices()}.get(code) or {}
    vstyle = meta.get("valuation_style") or "broad"
    pe, _ = sit.load_pe_clean(code)
    pb = sit.load_pb_clean(code)
    pe_p = np.array([ivb.pct_at(pe, T) for T in grid]) if pe is not None and not pe.empty \
        else np.full(len(grid), np.nan)
    pb_p = np.array([ivb.pct_at(pb, T) for T in grid]) if pb is not None and not pb.empty \
        else np.full(len(grid), np.nan)
    comp = np.array([ivb.comp_pct(pe_p[i], pb_p[i], vstyle) for i in range(len(grid))])
    return pd.Series(comp, index=grid)


# ------------------------------------------------------------------ 回测引擎
def run_portfolio(wD, wE_target, grid, d_ret, e_ret, e_sig, bond_ret, *,
                  pace_buy=0.20, pace_sell=0.10, buy_q=BUY_Q, sell_q=SELL_Q,
                  bond_floor=BOND_FLOOR, rebal_d=True, band=BAND,
                  flat_e=False, dynamic=False, sentiment=None, div_weather=None):
    """跑一个组合。初始总资金固定 100，中间不加钱（用户口径 4）。

    建仓与减仓（用户口径 5、6）：
      · D 红利池：一次性买入 wD，**不定投**（用户：红利是单独一个池）
      · 其余全部进债仓 = 弹药库（用户口径 3：弹药放债仓，按中债计息）
      · E 股票池：**初始为 0**，每月月初定投买入、定卖卖出
        want_j = 组合总值 × wE_target / N × mult(分位_j)   「越跌越买」在 mult
        买入 buy = min((want_j − 持仓) × pace_buy, 可用弹药)  「定投」在 pace_buy
        卖出 sell = (持仓 − want_j) × pace_sell              「定卖」在 pace_sell
        可用弹药 = max(0, 债仓 − 组合总值 × bond_floor)，**用完即停止买入**
        极端牛市：mult 全为 0 → 股票仓空仓（用户口径 2）
      · D 池季度再平衡回 wD（带宽 ±band）——「三类比例平衡」；可关闭做消融
    """
    total0 = 100.0
    nE = len(e_ret)

    vD = total0 * wD               # 红利池：一次性买入
    vB = total0 * (1.0 - wD)       # 债仓 = 弹药库
    vE = np.zeros(nE, dtype=float) # 股票仓：从 0 开始，靠定投建立

    values, bond_ratio, eq_ratio, d_ratio = [], [], [], []
    rebal_dates = set(pd.date_range(grid[0], grid[-1], freq="QE"))
    eq_tilt, dw_tilt = 0.0, 0.0
    n_buy_m = n_sell_m = 0
    ammo_dry_m = 0                 # 弹药耗尽（想买但买不了）的月数
    stock_free_wk = 0
    eq_cap_wk = 0                 # 股票仓达到目标上限的周数

    for i, T in enumerate(grid):
        # ---- 本周收益（含持有成本）----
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

        # ---- 每月月初：定投买入 / 定卖卖出（用户口径 5）----
        is_month_start = (i == 0) or (T.month != grid[i - 1].month)
        if is_month_start and nE and total > 0:
            # 动态倾斜（月度，用上一期信号）
            if dynamic:
                if sentiment is not None:
                    s = sentiment.get(T.to_period("M"))
                    if s is not None and not np.isnan(s):
                        eq_tilt = (0.10 if s < 20 else 0.05 if s < 40 else
                                   0.0 if s < 60 else -0.05 if s < 80 else -0.10)
                if div_weather is not None:
                    dw = div_weather.get(T.to_period("M"))
                    if dw is not None and not np.isnan(dw):
                        dw_tilt = 0.02 if dw >= 70 else (-0.02 if dw < 30 else 0.0)
            wE_now = min(max(wE_target + eq_tilt - dw_tilt, 0.0), 1.0)
            pcts = [float(e_sig[j].iloc[i]) for j in range(nE)]
            if flat_e:               # 消融用：不按分位加倍，只高估清零
                mults = np.array([0.0 if p >= sell_q else 1.0 for p in pcts])
            else:
                mults = np.array([dca_mult(p) for p in pcts])
            budgetE = total * wE_now
            want_list = [budgetE * (mults[j] / nE) for j in range(nE)]
            want_sum = sum(want_list)
            # 只压不抬：总投入不得超预算（不加杠杆）；高估标的 mult=0 → 该部分预算
            # 留在债仓当弹药，而不是摊到别的标的上（用户：极端牛市可以「不买也行」）
            if want_sum > budgetE + 1e-9 and want_sum > 0:
                scale = budgetE / want_sum
                want_list = [w * scale for w in want_list]
            # 先卖后买
            for j in range(nE):
                gap = want_list[j] - vE[j]
                if gap < -1e-9:                       # 定卖：分批卖出
                    sell = min(-gap * pace_sell, vE[j])
                    if sell > 1e-9:
                        vE[j] -= sell
                        vB += sell                     # 钱回债仓（弹药变多）
                        n_sell_m += 1
            total = vB + vD + float(vE.sum())
            ammo_avail = max(0.0, vB - total * bond_floor)
            for j in range(nE):
                gap = want_list[j] - vE[j]
                if gap > 1e-9:                        # 定投：分批买入
                    ammo_avail = max(0.0, vB - total * bond_floor)
                    if ammo_avail <= 1e-9:
                        ammo_dry_m += 1                # 弹药用完，买不了 → 停止
                        continue
                    buy = min(gap * pace_buy, ammo_avail)
                    if buy > 1e-9:
                        vE[j] += buy * (1 - TRADE_FEE)
                        vB -= buy
                        n_buy_m += 1
                        total = vB + vD + float(vE.sum())

        # ---- D/B 两池再平衡（季末，带宽 ±band）——「三类比例平衡」----
        if rebal_d and T in rebal_dates and total > 0:
            wD_t = min(max(wD + dw_tilt, 0.0), 1.0)
            cur = vD / total
            if abs(cur - wD_t) > band:
                want_v = total * wD_t
                delta = want_v - vD
                ammo_avail = max(0.0, vB - total * bond_floor)
                if delta > 0 and ammo_avail > 0:
                    s = min(delta, ammo_avail); vD += s; vB -= s
                elif delta < 0:
                    s = min(-delta, vD); vD -= s; vB += s

        total = vB + vD + float(vE.sum())
        values.append(total)
        bond_ratio.append(vB / total if total > 0 else 1.0)
        eq_ratio.append(float(vE.sum()) / total if total > 0 else 0.0)
        d_ratio.append(vD / total if total > 0 else 0.0)
        if float(vE.sum()) > 1e-9 and total > 0 and \
           float(vE.sum()) / total >= wE_target - band:
            eq_cap_wk += 1

    end_val = values[-1] if values else float("nan")
    cf = [(grid[0], -100.0), (grid[-1], end_val)]
    return dict(values=values, bond_ratio=bond_ratio, eq_ratio=eq_ratio,
                d_ratio=d_ratio, end_val=end_val, cf=cf,
                n_buy_m=n_buy_m, n_sell_m=n_sell_m, ammo_dry_m=ammo_dry_m,
                stock_free_wk=stock_free_wk, eq_cap_wk=eq_cap_wk)


def full_metrics(res, grid):
    values = res["values"]
    cg = sit.cagr(values, grid)
    dd = sit.mdd(values)
    r3 = sit.rolling3y(values, grid)
    head = dict(cagr=cg, mdd=dd, end=res["end_val"],
                r3_neg=int((r3 < 0).sum()) if not r3.empty else None,
                r3_n=int(len(r3)) if not r3.empty else None,
                r3_min=float(r3.min()) if not r3.empty else None,
                r3_med=float(r3.median()) if not r3.empty else None,
                bond_avg=float(np.mean(res["bond_ratio"])),
                eq_avg=float(np.mean(res["eq_ratio"])),
                d_avg=float(np.mean(res["d_ratio"])),
                n_buy_m=int(res["n_buy_m"]), n_sell_m=int(res["n_sell_m"]),
                ammo_dry_m=int(res["ammo_dry_m"]),
                stock_free_wk=int(res["stock_free_wk"]),
                eq_cap_wk=int(res["eq_cap_wk"]))
    s = pd.Series(values, index=grid, dtype=float)
    wr = s.pct_change().dropna()
    head["vol"] = float(wr.std() * np.sqrt(52)) if len(wr) > 10 else None
    head["sharpe"] = (float((cg - 0.02) / head["vol"])
                      if head.get("vol") else None)
    head["calmar"] = (float(cg / abs(dd)) if dd and dd < 0 else None)
    return head


# ------------------------------------------------------------------ 自检
def sanity_check(grid, d_ret, e_ret, e_sig, bond_ret):
    """五项自检，任一失败则结果不可用。返回 (ok, lines)。"""
    lines, ok = [], True
    # ① wD=0、wE=0 → 应等于纯中债（年化一致）
    res = run_portfolio(0.0, 0.0, grid, d_ret, e_ret, e_sig, bond_ret,
                        pace_buy=0.2, pace_sell=0.1, rebal_d=False)
    m = full_metrics(res, grid)
    v = 100.0; vals = []
    for T in grid:
        wk = T.to_period("W")
        if wk in bond_ret.index:
            v *= (1.0 + float(bond_ret.loc[wk]))
        vals.append(v)
    bc = sit.cagr(vals, grid)
    d1 = abs(m["cagr"] - bc)
    c1 = d1 < 0.002
    lines.append(f"① 空组合≡纯中债：组合 {m['cagr']*100:.3f}% vs 中债 {bc*100:.3f}% "
                 f"差 {d1*100:.3f}pp → {'OK' if c1 else '✗'}")
    ok &= c1
    # ② 弹药不为负：债仓市值必须 ≥ 0
    c2 = min(res["bond_ratio"]) >= -1e-9
    lines.append(f"② 债仓市值非负：最低债仓占比 {min(res['bond_ratio'])*100:.2f}% → "
                 f"{'OK' if c2 else '✗'}")
    ok &= c2
    # ③ 三池合计恒为 100%（不加杠杆）
    res2 = run_portfolio(0.25, 0.30, grid, d_ret, e_ret, e_sig, bond_ret)
    tot = np.array(res2["d_ratio"]) + np.array(res2["bond_ratio"]) + np.array(res2["eq_ratio"])
    c3 = float(np.max(np.abs(tot - 1.0))) < 1e-6
    lines.append(f"③ 三池合计恒等 100%：最大偏离 {float(np.max(np.abs(tot-1))):.2e} → "
                 f"{'OK' if c3 else '✗'}")
    ok &= c3
    # ④ 股票仓非负
    c4 = min(res2["eq_ratio"]) >= -1e-9
    lines.append(f"④ 股票仓非负：最低 {min(res2['eq_ratio'])*100:.2f}% → {'OK' if c4 else '✗'}")
    ok &= c4
    # ⑤ 建仓必须是分批（定投）而非一次建满：首周股票仓须远低于目标仓位
    wE_t = 0.30
    res_fast = run_portfolio(0.25, wE_t, grid, d_ret, e_ret, e_sig, bond_ret,
                             pace_buy=1.00)
    first_slow = res2["eq_ratio"][0]
    first_fast = res_fast["eq_ratio"][0]
    c5 = first_slow < 0.5 * wE_t and first_slow < first_fast - 1e-6
    lines.append(f"⑤ 建仓是分批定投而非一次建满：买速0.20 首周股票仓 "
                 f"{first_slow*100:.2f}% vs 目标 {wE_t*100:.0f}%；"
                 f"买速1.00 首周 {first_fast*100:.2f}% → {'OK' if c5 else '✗'}")
    ok &= c5
    return ok, lines, bc, vals


# ------------------------------------------------------------------ 主流程
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default="")
    ap.add_argument("--start", default=str(START_DEFAULT.date()))
    ap.add_argument("--end", default=str(END.date()))
    ap.add_argument("--ablation", action="store_true")
    ap.add_argument("--top", type=int, default=12)
    args = ap.parse_args()

    d_tri, e_legs, bond_w, notes = load_assets()
    print("=" * 84)
    for n in notes:
        print("  " + n)

    start, end = pd.Timestamp(args.start), pd.Timestamp(args.end)
    grid = pd.date_range(start, end, freq="W-FRI")
    print(f"  窗口 {grid[0].date()} ~ {grid[-1].date()}，{len(grid)} 周 / "
          f"{(grid[-1]-grid[0]).days/365.25:.2f} 年")
    print(f"  成本：债 {BOND_FEE_ANNUAL*100:.2f}%/年｜指数 {EQUITY_FEE_ANNUAL*100:.2f}%/年｜"
          f"买卖 {TRADE_FEE*100:.2f}%")
    print(f"  资金：一次性投入 100，中间不加钱；股票仓从 0 起按月定投建立、按月定卖减仓")
    print(f"  弹药：放在债仓，底仓 {BOND_FLOOR*100:.0f}%，可动用部分用完即停止买入")
    print(f"  越跌越买倍数：{DCA_MULT}（分位≥{SELL_Q:.0f} → 0，可整体空仓）")
    print(f"  E池标的：{[l[1] for l in e_legs]}")
    print(f"  搜索空间：pace_buy∈{GRID_PACE_BUY}  pace_sell∈{GRID_PACE_SELL}")
    print(f"            wD∈{GRID_D}  wE∈{GRID_E}  wB=剩余")
    print(f"  最优判据：年化≥中债年化 且 回撤≥{MAX_DD_LIMIT*100:.0f}% 下 最大化 Calmar")

    d_ret = net_weekly_return(d_tri)
    bond_ret = bond_w
    e_ret = [net_weekly_return(l[3]) for l in e_legs]
    e_sig = [build_signal(l[0], grid) for l in e_legs]

    ok, lines, bond_cagr, bond_vals = sanity_check(grid, d_ret, e_ret, e_sig, bond_ret)
    print("\n  【自检】")
    for l in lines:
        print("    " + l)
    bond_mdd = sit.mdd(bond_vals)
    br3 = sit.rolling3y(bond_vals, grid)
    print(f"\n  对照·同额中债：年化 {bond_cagr*100:.2f}%  回撤 {bond_mdd*100:.2f}%  "
          f"滚动3年负 {int((br3<0).sum())}/{len(br3)}")
    if not ok:
        print("\n  自检未通过，结果不可用，终止。")
        return 1

    # ================= 第一部分：买卖节奏 =================
    print("\n" + "=" * 84)
    print("  第一部分 · 买卖节奏（用户：这个买卖也要一个策略）")
    print("  固定比例 D20/E30/B50，只扫 pace_buy × pace_sell")
    print("=" * 84)
    rows_p = []
    for pb, ps in itertools.product(GRID_PACE_BUY, GRID_PACE_SELL):
        res = run_portfolio(0.20, 0.30, grid, d_ret, e_ret, e_sig, bond_ret,
                            pace_buy=pb, pace_sell=ps)
        m = full_metrics(res, grid)
        m.update(pace_buy=pb, pace_sell=ps)
        rows_p.append(m)
    dp = pd.DataFrame(rows_p)
    print(f"\n  {'买速':>6} {'卖速':>6} | {'年化':>7} {'回撤':>8} {'Calmar':>7} | "
          f"{'3年负':>10} {'最差3年':>8} | {'均股票仓':>8} {'均债仓':>7} | "
          f"{'买月':>4} {'卖月':>4} {'弹药枯':>5}")
    for _, r in dp.sort_values("calmar", ascending=False).iterrows():
        print(f"  {r.pace_buy:>5.2f} {r.pace_sell:>5.2f} | {r.cagr*100:>6.2f}% "
              f"{r.mdd*100:>7.2f}% {r.calmar:>7.3f} | "
              f"{str(r.r3_neg)+'/'+str(r.r3_n):>10} {sit.fmt(r.r3_min):>8} | "
              f"{r.eq_avg*100:>7.1f}% {r.bond_avg*100:>6.1f}% | "
              f"{int(r.n_buy_m):>4d} {int(r.n_sell_m):>4d} {int(r.ammo_dry_m):>5d}")
    bp = dp.loc[dp["calmar"].idxmax()]
    print(f"\n  ★ 最优节奏：买速 {bp.pace_buy:.2f} / 卖速 {bp.pace_sell:.2f} → "
          f"年化 {bp.cagr*100:.2f}%  回撤 {bp.mdd*100:.2f}%  Calmar {bp.calmar:.3f}")
    # 三种失败模式实证
    print(f"\n  【三种失败模式实证】（其余参数固定 D20/E30/B50）")
    for name, pb, ps in [("买太快（缺口一次补满）", 1.00, bp.pace_sell),
                         ("卖太快（一次清仓）", bp.pace_buy, 1.00),
                         ("卖太慢（每月只卖3%）", bp.pace_buy, 0.03),
                         ("★ 最优节奏", bp.pace_buy, bp.pace_sell)]:
        res = run_portfolio(0.20, 0.30, grid, d_ret, e_ret, e_sig, bond_ret,
                            pace_buy=pb, pace_sell=ps)
        m = full_metrics(res, grid)
        print(f"    {name:<22} 买速{pb:.2f}/卖速{ps:.2f} → 年化 {m['cagr']*100:>6.2f}%  "
              f"回撤 {m['mdd']*100:>7.2f}%  均股票仓 {m['eq_avg']*100:>5.1f}%  "
              f"弹药枯竭 {m['ammo_dry_m']:>3d} 月  空仓 {m['stock_free_wk']:>3d} 周")

    # ================= 第二部分：基准比例 =================
    print("\n" + "=" * 84)
    print("  第二部分 · 基准比例（用上面最优节奏）")
    print("=" * 84)
    rows = []
    for wD, wE in itertools.product(GRID_D, GRID_E):
        if wD + wE > 1.0 + 1e-9:
            continue
        res = run_portfolio(wD, wE, grid, d_ret, e_ret, e_sig, bond_ret,
                            pace_buy=bp.pace_buy, pace_sell=bp.pace_sell)
        m = full_metrics(res, grid)
        m.update(wD=wD, wE=wE, wB=round(1.0 - wD - wE, 10))
        rows.append(m)
    df = pd.DataFrame(rows)
    ok_df = df[(df["cagr"] >= bond_cagr) & (df["mdd"] >= MAX_DD_LIMIT)].copy()
    print(f"\n  网格点 {len(df)} 个，满足两个约束的 {len(ok_df)} 个")
    print(f"\n  {'D红利':>6} {'B债':>6} {'E股票':>6} | {'年化':>7} {'回撤':>8} {'Calmar':>7} "
          f"{'Sharpe':>7} | {'3年负':>10} {'最差3年':>8} | {'均股票仓':>8} {'均债仓':>7}")
    show = (ok_df.sort_values("calmar", ascending=False).head(args.top)
            if len(ok_df) else df.sort_values("cagr", ascending=False).head(args.top))
    for _, r in show.iterrows():
        print(f"  {r.wD*100:>5.0f}% {r.wB*100:>5.0f}% {r.wE*100:>5.0f}% | "
              f"{r.cagr*100:>6.2f}% {r.mdd*100:>7.2f}% "
              f"{(r.calmar if r.calmar is not None else float('nan')):>7.3f} "
              f"{(r.sharpe if r.sharpe is not None else float('nan')):>7.3f} | "
              f"{str(r.r3_neg)+'/'+str(r.r3_n):>10} {sit.fmt(r.r3_min):>8} | "
              f"{r.eq_avg*100:>7.1f}% {r.bond_avg*100:>6.1f}%")
    best = (ok_df.sort_values("calmar", ascending=False).iloc[0] if len(ok_df)
            else df.sort_values("cagr", ascending=False).iloc[0])
    print(f"\n  ★ 最优比例：D红利 {best.wD*100:.0f}% / B债 {best.wB*100:.0f}% / "
          f"E股票 {best.wE*100:.0f}%（买速 {bp.pace_buy:.2f} / 卖速 {bp.pace_sell:.2f}）")
    print(f"     年化 {best.cagr*100:.2f}%  最大回撤 {best.mdd*100:.2f}%  "
          f"Calmar {best.calmar:.3f}  滚动3年负 {best.r3_neg}/{best.r3_n}  "
          f"最差3年 {sit.fmt(best.r3_min)}")
    print(f"     平均股票仓 {best.eq_avg*100:.1f}%  平均债仓(弹药) {best.bond_avg*100:.1f}%  "
          f"平均红利池 {best.d_avg*100:.1f}%")
    print(f"     买入 {int(best.n_buy_m)} 月 / 卖出 {int(best.n_sell_m)} 月 / "
          f"弹药枯竭 {int(best.ammo_dry_m)} 月 / 股票空仓 {int(best.stock_free_wk)} 周")

    # ---- Pareto 前沿 ----
    print(f"\n  === Pareto 前沿（年化越高越好、回撤越浅越好）===")
    sdf = df.sort_values("mdd", ascending=False)
    front, best_cagr = [], -9
    for _, r in sdf.iterrows():
        if r.cagr > best_cagr + 1e-12:
            front.append(r); best_cagr = r.cagr
    print(f"  {'D红利':>6} {'B债':>6} {'E股票':>6} | {'年化':>7} {'回撤':>8} {'Calmar':>7} | {'3年负':>10}")
    for r in front:
        print(f"  {r.wD*100:>5.0f}% {r.wB*100:>5.0f}% {r.wE*100:>5.0f}% | "
              f"{r.cagr*100:>6.2f}% {r.mdd*100:>7.2f}% "
              f"{(r.calmar if r.calmar is not None else float('nan')):>7.3f} | "
              f"{str(r.r3_neg)+'/'+str(r.r3_n):>10}")

    # ---- 消融 ----
    if args.ablation:
        print("\n" + "=" * 84)
        print("  第三部分 · 动态规则消融（同一比例与节奏，逐项开关）")
        print("=" * 84)
        wD, wE = best.wD, best.wE
        print(f"  基准：D{wD*100:.0f}/B{best.wB*100:.0f}/E{wE*100:.0f}  "
              f"买速{bp.pace_buy:.2f}/卖速{bp.pace_sell:.2f}")
        for name, kw in [
            ("全开（默认）", dict()),
            ("越跌越买关闭（等权）", dict(flat_e=True)),
            ("红利池不再平衡", dict(rebal_d=False)),
            ("债仓底仓 0%（全作弹药）", dict(bond_floor=0.0)),
            ("债仓底仓 20%", dict(bond_floor=0.20)),
            ("不设弹药上限（可无限买）", dict(bond_floor=-1.0)),
        ]:
            res = run_portfolio(wD, wE, grid, d_ret, e_ret, e_sig, bond_ret,
                                pace_buy=bp.pace_buy, pace_sell=bp.pace_sell, **kw)
            m = full_metrics(res, grid)
            print(f"  {name:<24} 年化 {m['cagr']*100:>6.2f}%  回撤 {m['mdd']*100:>7.2f}%  "
                  f"Calmar {(m['calmar'] if m['calmar'] is not None else float('nan')):>6.3f}  "
                  f"3年负 {str(m['r3_neg'])+'/'+str(m['r3_n']):>9}  "
                  f"均股票仓 {m['eq_avg']*100:>5.1f}%  弹药枯 {m['ammo_dry_m']:>3d}月")

    out = dict(
        window=f"{grid[0].date()} ~ {grid[-1].date()}", weeks=len(grid),
        bond_cagr=bond_cagr, bond_mdd=bond_mdd,
        cost=dict(bond_fee=BOND_FEE_ANNUAL, equity_fee=EQUITY_FEE_ANNUAL, trade_fee=TRADE_FEE),
        sanity=lines, pace_rows=rows_p, ratio_rows=rows,
        best_pace=dict(pace_buy=float(bp.pace_buy), pace_sell=float(bp.pace_sell)),
        best_ratio=dict(wD=float(best.wD), wB=float(best.wB), wE=float(best.wE),
                        cagr=float(best.cagr), mdd=float(best.mdd),
                        calmar=float(best.calmar) if best.calmar is not None else None),
        pareto=[dict(wD=r.wD, wB=r.wB, wE=r.wE, cagr=r.cagr, mdd=r.mdd,
                     calmar=r.calmar) for r in front],
        notes=notes)
    if args.json:
        Path(args.json).write_text(
            json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(f"\n已写入 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
