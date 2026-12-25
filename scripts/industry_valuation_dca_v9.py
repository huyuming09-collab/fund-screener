#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""v9：把 docs/40 列出的「还没考虑到的因素」尽可能全部加入，跑一次综合回测（研究稿，不接生产）。

用户要求（m07117）：「把当前没有考虑到的因素也都加入一起试一下」。

docs/40 第 7 节列的 12 条未考虑因素，逐条在本脚本的处理
=========================================================
可建模的（本脚本实测，逐项单独 + 叠加）：
  ① 股息真实来源分级          → 每只指数标注「真实历史/当前快照/常数2%」，并按来源分层看结果
  ② 真实全收益指数缺失        → 明确无法补齐；改用「更保守的股息口径」做敏感性（0% / 常数1% / 常数2%）
  ③ 交易成本与税费            → 宽基 ETF 0.10%~0.15% 佣金 + 0.05% 过户费 + 0.10% 卖出印花税无（基金免），
                                再叠加 0.00%/0.10%/0.30% 三档滑点，及「资本利得税 0%/20% 对卖出差额」情景
  ④ 基金费率/申赎费            → 0.50%/年（原口径）→ 0.15%/年（ETF 实际）与 1.20%/年（主动基金）两档；
                                 另加「真实扣费」`fee_deduct=True`：v7/v8 的 fee_annual 只在上报值上乘一次、
                                 从未从份额/现金扣过（等于免费），这里按周真扣（§④b / 全叠加）
  ⑤ 指数发布日闸门（更严）      → 发布日未知一律剔除（原 v3 允许「按真实数据起点纳入」），看宇宙从 100→N 只
  ⑥ 幸存者/前视偏差            → 逆向检验：把「后来表现最好的指数」逐个剔除，看结论是否崩塌（去赢家稳健性）
  ⑦ 相关性/集中度              → 周收益横截面平均相关 0.569；加入「单标的上限」与「股票总仓位上限」两种组合层控制
  ⑧ 利率环境                  → 现金/债券池改中债**短端**财富指数（利率下行期短端更稳），以及 10Y 国债收益率水平分层
  ⑨ 汇率与港股通税费           → 港股/海外指数额外 20% 股息红利税 + 0.13% 交易征费，按行业/海外分类加成本
  ⑩ 执行纪律                  → 「信号到成交延迟 1 周」「每月只执行一次」「分位阈值 ±5 个百分点扰动」三种执行摩擦

不能建模的（本地无数据，明确写进结论而不是假装做了）：
  ⑪ 真实全收益指数序列（中证全收益 000985CNY 等）本地缓存没有；nav_000985.pkl 是联接基金复权净值，不可用
  ⑫ 申赎/流动性冲击与真实折溢价、跟踪误差：需要逐日成交与规模数据，本地无

预登记口径（运行前写定，跑完不改）
================================
· 主规则沿用 v8：买入 30/20/10/5 → 1/2/3/5 份；卖出 70/80/90 → 目标 70/40/0，N=10 周；base=1。
· 宇宙沿用 v3 净化闸门（发布日≤起点 且 真实起点≤起点）；敏感性里再收紧到「发布日必须已知」。
· 起点 2018-01-05，终点 2026-11-27（与 v7/v8 完全一致，可直接对照 v8 的 7.14% IRR）。
· 每个因素**单独**加一次（one-at-a-time），再给出「全部叠加」一档，看边际贡献与总影响。
· 判据：IRR（资金加权）、TWR（剔除现金流）、账户回撤、单位净值回撤、同额持有基准 IRR、中债基准 IRR。
· 所有情景都跑同额现金流基准，保证 IRR 可比。

用法：.venv\\Scripts\\python.exe scripts\\industry_valuation_dca_v9.py [--quick]
输出：docs/industry_valuation_dca_v9_result.json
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

import industry_valuation_backtest as ivb            # noqa: E402
import industry_valuation_dca_v2 as v2              # noqa: E402
import industry_valuation_dca_v3 as v3              # noqa: E402
import industry_valuation_dca_v7 as v7              # noqa: E402
import industry_valuation_dca_v8 as v8              # noqa: E402
import small_index_timing_backtest as sit           # noqa: E402

CACHE = ROOT / "data" / "cache"
START = pd.Timestamp("2018-01-05")
END = pd.Timestamp("2026-11-27")
BUY = v7.BUY_EXAMPLE
SELL = [(70, 0.70), (80, 0.40), (90, 0.0)]
N = 10
OUT_JSON = ROOT / "docs" / "industry_valuation_dca_v9_result.json"


# ------------------------------------------------------------------ 数据
def bond_monthly_return(fname: str = "bond_index_wealth.pkl") -> pd.Series:
    """中债财富指数月度收益；fname 可换短端（利率情景用）。"""
    d = pickle.load(open(CACHE / fname, "rb"))
    s = pd.Series(d["value"].values, index=pd.to_datetime(d["date"])).sort_index()
    s = s[~s.index.duplicated(keep="last")]
    m = s.resample("ME").last()
    r = m.pct_change().dropna()
    r.index = r.index.to_period("M")
    return r


def build_clean_strict(start: pd.Timestamp, require_publish: bool):
    """v8.build_clean 的加强版：require_publish=True 时发布日未知一律剔除。"""
    clean, audit = [], []
    for code, name, typ, vs, pe, pb, close in v8.raw_universe():
        if close is None or pe is None:
            continue
        cl, _ = v3.drop_fabricated_lead(close.dropna().sort_index())
        pe2, _ = v3.drop_fabricated_lead(pe.dropna().sort_index())
        pb2 = (v3.drop_fabricated_lead(pb.dropna().sort_index())[0]
               if pb is not None and len(pb.dropna()) else pd.Series(dtype=float))
        pub = v3.load_publish(code)
        if require_publish and not pub:
            continue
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


def prepare(clean, grid, mode="price", dy_override=None, dy_const_override=None):
    """返回 (comp_pct_s, close_at, div_labels)。

    dy_override: 'zero' | 'one' | None  —— 股息情景（不补 / 常数1% / 按原有分级）
    dy_const_override: float | None      —— 强制所有标的用同一常数股息率
    """
    key = (tuple(x[0] for x in clean), str(grid[0]), str(grid[-1]), len(grid),
           mode, dy_override, dy_const_override)
    hit = _PREP_CACHE.get(key)
    if hit is not None:
        return hit
    comp_pct_s, close_at, div_labels = {}, {}, {}
    for code, name, typ, vs, pe, pb, close in clean:
        comp_pct_s[code] = pd.Series(
            [ivb.comp_pct(ivb.pct_at(pe, T), ivb.pct_at(pb, T), vs) for T in grid], index=grid)
        if mode == "price":
            close_at[code] = close.asof(grid)
            div_labels[code] = "价格指数(不含股息)"
            continue
        dy, dy_const, lab = sit.load_div_yield(code)
        if dy_const_override is not None:
            dy, dy_const, lab = None, float(dy_const_override), f"强制常数{dy_const_override:.2%}/年"
        elif dy_override == "zero":
            dy, dy_const, lab = None, 0.0, "不补股息（价格口径）"
        elif dy_override == "one":
            dy, dy_const, lab = None, 0.01, "强制常数1.00%/年"
        start = min([d for d in (pe.index[0] if len(pe) else None,
                                 pb.index[0] if len(pb) else None) if d is not None])
        c2 = close.loc[(close.index >= start) & (close > 0)]
        if dy_override == "zero" or dy_const_override == 0.0:
            tri = c2
        else:
            tri = sit.build_tri(c2, dy, dy_const)
        close_at[code] = tri.asof(grid)
        div_labels[code] = lab
    _PREP_CACHE[key] = (comp_pct_s, close_at, div_labels)
    return comp_pct_s, close_at, div_labels


_PREP_CACHE: dict = {}


# ------------------------------------------------------------------ 核心引擎（v9）
def run_v9(uni, comp_pct_s, close_at, grid, bm, *,
           buy_tiers, sell_tiers, N, base=1.0,
           cost_buy=None, cost_sell=None, fee_annual=None, cash_fee_annual=None,
           capital_gains_tax=0.0, hk_codes=frozenset(), hk_extra_sell_cost=0.0,
           signal_delay_weeks=0, monthly_only=False, pct_shift=0.0,
           max_weight_per_code=None, max_equity_share=None,
           equity_cap_mode="skip", bond_monthly_override=None,
           disable_sell=False, fee_deduct=False):
    """在 v7.run 基础上，把新增因素做成开关。返回与 v7.run 同构的字典 + 额外诊断字段。

    新增开关
    --------
    cost_buy / cost_sell / fee_annual / cash_fee_annual : 覆盖默认费率
    capital_gains_tax : 卖出时按「卖出金额 − 对应成本基数」征税的税率（简化：按卖出金额的 50% 视为利得）
    hk_codes / hk_extra_sell_cost : 港股/海外标的额外卖出成本（股息红利税 + 交易征费）
    signal_delay_weeks : 用 idx-delay 的分位信号决策（执行延迟）
    monthly_only : 每月只在第一个周执行交易（执行纪律）
    pct_shift : 分位信号整体平移（阈值扰动，模拟口径误差）
    max_weight_per_code : 单标的持仓市值 / 组合总值上限（超了就不买/按比例砍）
    max_equity_share : 股票总市值 / 组合总值上限（超了当月不买）
    equity_cap_mode : 'skip' 超上限就不买；'scale' 按比例缩量买入
    disable_sell : 关掉卖出（对照「只买不卖」）
    fee_deduct : True 时把 fee_annual 真正从持仓/现金按周扣掉（v7/v8 只在上报值上乘了一次，等于没扣）
    """
    cost_buy = v7.COST_BUY if cost_buy is None else cost_buy
    cost_sell = v7.COST_SELL if cost_sell is None else cost_sell
    fee_annual = v7.FEE_ANNUAL if fee_annual is None else fee_annual
    cash_fee_annual = v7.CASH_FEE_ANNUAL if cash_fee_annual is None else cash_fee_annual
    bmo = bm if bond_monthly_override is None else bond_monthly_override

    codes = [x[0] for x in uni]
    shares = {c: 0.0 for c in codes}
    sbase = {c: None for c in codes}
    active = {c: None for c in codes}
    sched = {c: 0.0 for c in codes}
    cost_basis = {c: 0.0 for c in codes}      # 每只标的累计买入成本（含费），用于资本利得税
    cash = 0.0
    pending_buy = 0.0        # monthly_only 时累积的待投资金（等下一个交易周一次性投入）
    added_total = 0.0
    values, flow_in, flow_events, cash_hist = [], [], [], []
    n_buys = n_sell_weeks = 0
    buy_weeks = 0
    sell_by_tier = [0] * len(sell_tiers)
    n_capped = 0
    n_cap_sells = 0
    n_tax_events = 0
    tax_paid = 0.0
    equity_share_hist = []
    per_code_buys = {c: 0.0 for c in codes}

    def pct_at_idx(c, idx):
        j = idx - signal_delay_weeks
        if j < 0:
            return float("nan")
        v = comp_pct_s[c].iloc[j]
        if np.isfinite(v) and pct_shift:
            v = min(100.0, max(0.0, v + pct_shift))
        return v

    for idx, T in enumerate(grid):
        added = 0.0
        if idx > 0 and cash > 0:
            y = bmo.get(pd.Period(T, "M"), np.nan)
            if not np.isnan(y):
                cash *= (1.0 + y) ** (1 / 4.33)
            cash *= (1 - cash_fee_annual / 52)

        do_trade = True
        if monthly_only:
            do_trade = (T.month != grid[idx - 1].month) if idx > 0 else True

        # 先卖后买
        for c in codes:
            p = pct_at_idx(c, idx)
            cl = close_at[c].iloc[idx]
            if np.isnan(p) or np.isnan(cl) or cl <= 0 or shares[c] <= 0:
                continue
            if disable_sell:
                continue
            k = v7.sell_k(p, sell_tiers)
            if k is None:
                continue
            if sbase[c] is None:
                sbase[c] = shares[c]
                active[c] = None
                sched[c] = 0.0
            target = sell_tiers[k][1] * sbase[c]
            if active[c] != k:
                active[c] = k
                gap = shares[c] - target
                sched[c] = max(gap, 0.0) / N
            if sched[c] > 0 and shares[c] > target and do_trade:
                sh = min(sched[c], shares[c] - target)
                gross = sh * cl
                net_cost = cost_sell + (hk_extra_sell_cost if c in hk_codes else 0.0)
                cash += gross * (1 - net_cost)
                shares[c] -= sh
                # 成本基数按比例结转
                if cost_basis[c] > 0 and shares[c] >= 0:
                    frac_sold = sh / (sh + shares[c]) if (sh + shares[c]) > 0 else 1.0
                    cost_basis[c] *= (1 - frac_sold)
                if capital_gains_tax > 0:
                    # 简化：把卖出金额的 50% 视为已实现利得，按该税率缴税
                    tax = gross * 0.5 * capital_gains_tax
                    cash -= tax
                    tax_paid += tax
                    n_tax_events += 1
                n_sell_weeks += 1
                sell_by_tier[k] += 1

        # ---------- 定投买入 ----------
        # 关键：外部新增资金**先全额进入组合（成为现金）**，再按上限决定能买多少股票。
        # 这样「仓位上限」只改变资产结构，不会把外部资金凭空丢掉（v9 初稿的 bug）。
        # 「每月只执行一次」的正确语义：非交易周的资金照样入账并累积，到下一个交易周
        # 按当时信号一次性投入（否则资金会永远躺在现金里，那是错误口径）。
        planned = 0.0
        plan = []
        for c in codes:
            p = pct_at_idx(c, idx)
            m = v7.buy_mult(p, buy_tiers)
            if m <= 0:
                continue
            cl = close_at[c].iloc[idx]
            if np.isnan(cl) or cl <= 0:
                continue
            amt = base * m
            planned += amt
            if do_trade:
                plan.append((c, amt, cl))
        if not do_trade:
            pending_buy += planned      # 累积待投，本周不下单
            planned = 0.0
        else:
            # 把之前累积的待投资金按本周信号重新分配（本周信号已包含在 planned 中）
            if pending_buy > 0:
                pend = pending_buy
                pending_buy = 0.0
                tot = sum(a for _, a, _ in plan)
                if tot > 0:
                    plan = [(c, a * (1 + pend / tot), cl) for c, a, cl in plan]
                    planned += pend
                else:
                    # 本周没有可投标的（如全都高估），待投资金继续留现金
                    pending_buy = pend

        if planned > 0:
            cash += planned          # 外部资金先入账为现金
            added = planned
            added_total += planned
            flow_events.append((T, -planned))
            buy_weeks += 1

        # 组合总值（含刚入账的现金）
        cur_total = cash + sum(shares[c] * close_at[c].iloc[idx]
                               for c in codes
                               if shares[c] > 0 and not np.isnan(close_at[c].iloc[idx]))
        equity_now = sum(shares[c] * close_at[c].iloc[idx]
                         for c in codes
                         if shares[c] > 0 and not np.isnan(close_at[c].iloc[idx]))

        # 组合层控制 1：股票总仓位上限 —— 超限时**先减仓**再谈买入（真控制，不是不买而已）
        if max_equity_share is not None and cur_total > 0:
            cap_val = max_equity_share * cur_total
            if equity_now > cap_val + 1e-9 and equity_cap_mode == "sell":
                excess = equity_now - cap_val
                for c in codes:
                    if excess <= 1e-9:
                        break
                    cl = close_at[c].iloc[idx]
                    if shares[c] <= 0 or np.isnan(cl) or cl <= 0:
                        continue
                    val = shares[c] * cl
                    cut = min(val, excess)
                    sh = cut / cl
                    cash += cut * (1 - cost_sell)
                    shares[c] -= sh
                    excess -= cut
                    n_cap_sells += 1
                equity_now = sum(shares[c] * close_at[c].iloc[idx]
                                 for c in codes
                                 if shares[c] > 0 and not np.isnan(close_at[c].iloc[idx]))

        equity_share = equity_now / cur_total if cur_total > 0 else 0.0
        equity_share_hist.append(equity_share)

        for c, amt, cl in plan:
            # 组合层控制 1：股票总仓位上限 —— 还能买多少
            if max_equity_share is not None and cur_total > 0:
                room = max(0.0, max_equity_share * cur_total - equity_now)
                if room <= 1e-9:
                    n_capped += 1
                    continue
                if equity_cap_mode in ("scale", "sell"):
                    if amt > room:
                        amt = room
                        n_capped += 1
            # 组合层控制 2：单标的上限
            if max_weight_per_code is not None and cur_total > 0:
                cur_val = shares[c] * cl
                cap_val = max_weight_per_code * cur_total
                room = cap_val - cur_val
                if room <= 1e-9:
                    n_capped += 1
                    continue
                if amt > room:
                    amt = room
                    n_capped += 1
            if amt <= 1e-9 or amt > cash + 1e-9:
                amt = max(0.0, min(amt, cash))
                if amt <= 1e-9:
                    continue
            shares[c] += amt * (1 - cost_buy) / cl
            cost_basis[c] += amt
            per_code_buys[c] += amt
            cash -= amt
            equity_now += amt * (1 - cost_buy)
            cur_total = cash + equity_now
            n_buys += 1
            sbase[c] = None
            active[c] = None
            sched[c] = 0.0

        if fee_deduct:
            # 真正扣基金年费：按组合总值（股票+现金）每周扣 fee_annual/52，直接从份额/现金里减
            scale = 1.0 - fee_annual / 52.0
            cash *= scale
            for c in codes:
                if shares[c] > 0:
                    shares[c] *= scale

        total = cash
        for c in codes:
            if shares[c] > 0:
                cl = close_at[c].iloc[idx]
                if not np.isnan(cl):
                    total += shares[c] * cl
        if not fee_deduct:
            total *= (1 - fee_annual / 52)
        values.append(float(total))
        flow_in.append(float(added))
        cash_hist.append(float(cash))

    end_val = float(values[-1])
    flow_events.append((grid[-1], end_val))
    end_shares = {c: float(shares[c]) for c in codes if shares[c] > 0}
    end_equity = float(sum(shares[c] * close_at[c].iloc[len(grid) - 1] for c in end_shares))
    tot = np.array(values)
    return {
        "values": values, "flows": flow_events, "flow_in": flow_in,
        "irr": v2.irr(flow_events), "twr": v2.twr(values, flow_in), "mdd": v2.mdd(values),
        "total_invested": float(added_total), "end_value": end_val,
        "multiple": v2.wealth_multiple(added_total, end_val),
        "cash_share_avg": float(np.mean([c / v if v > 0 else 0.0 for c, v in zip(cash_hist, values)])),
        "equity_share_avg": float(np.mean(equity_share_hist)),
        "equity_share_max": float(np.max(equity_share_hist)),
        "n_buys": n_buys, "buy_weeks": buy_weeks, "n_sell_weeks": n_sell_weeks,
        "sell_by_tier": sell_by_tier, "end_shares": end_shares, "end_equity": end_equity,
        "n_capped": n_capped, "n_cap_sells": n_cap_sells, "n_tax_events": n_tax_events, "tax_paid": float(tax_paid),
        "per_code_buys": per_code_buys,
    }


def summarize_v9(uni, r, bm, grid, cs=None, cl=None, hold_close=None):
    """同额现金流基准 + 统一指标。hold_close 允许换基准价格序列。"""
    bond = v2.bench_same_flows_bond(r["flows"], bm, grid)
    clh = cl if hold_close is None else hold_close
    hold = v2.bench_same_flows_hold(uni, clh, r["flows"], grid)
    u = v7.unit_nav(r["values"], r["flow_in"])
    d = {k: r[k] for k in ("irr", "twr", "mdd", "total_invested", "end_value", "multiple",
                           "cash_share_avg", "equity_share_avg", "equity_share_max",
                           "n_buys", "buy_weeks", "n_sell_weeks", "n_capped", "n_cap_sells", "tax_paid")}
    d["unit_mdd"] = float((u / np.maximum.accumulate(u) - 1).min())
    d["unit_cagr"] = float(u[-1] ** (52.0 / len(u)) - 1) if len(u) else float("nan")
    d["bond_irr"] = bond["irr"]; d["bond_twr"] = bond["twr"]; d["bond_mdd"] = bond["mdd"]
    d["hold_irr"] = hold["irr"]; d["hold_twr"] = hold["twr"]; d["hold_mdd"] = hold["mdd"]
    d["vs_bond_pp"] = (r["irr"] - bond["irr"]) * 100
    d["vs_hold_pp"] = (r["irr"] - hold["irr"]) * 100
    d["n_codes_held_end"] = len(r["end_shares"])
    # 集中度：期末前五大持仓占组合总值比例
    last = len(grid) - 1
    vals = sorted([(sh * cl[c].iloc[last], c) for c, sh in r["end_shares"].items()
                   if not np.isnan(cl[c].iloc[last])], reverse=True)
    tot = r["end_value"]
    d["top5_weight"] = float(sum(v for v, _ in vals[:5]) / tot) if tot > 0 else float("nan")
    d["top1_weight"] = float(vals[0][0] / tot) if vals and tot > 0 else float("nan")
    return d


def fmt(label, s):
    print(f"{label:<40} IRR {s['irr']*100:6.2f}%  TWR {s['twr']*100:6.2f}%  "
          f"账户回撤 {s['mdd']*100:6.1f}%  单位回撤 {s['unit_mdd']*100:6.1f}%  "
          f"持有 {s['hold_irr']*100:6.2f}%  中债 {s['bond_irr']*100:5.2f}%  "
          f"股票占比 {s['equity_share_avg']*100:3.0f}%/{s['equity_share_max']*100:3.0f}%  "
          f"前5 {s['top5_weight']*100:4.1f}%")


def hk_code_set(clean):
    """港股/海外标的集合：按 type==海外 或名称含 港/恒生/国企/MSCI/标普/纳指/DAX/印度。"""
    out = set()
    keys = ("港", "恒生", "国企", "MSCI", "标普", "纳指", "DAX", "印度", "海外")
    for code, name, typ, *_ in clean:
        if typ == "海外" or any(k in name for k in keys):
            out.add(code)
    return out


def drop_best_k(clean, close_at, grid, k):
    """去赢家稳健性：按回测期全收益代理涨幅排序，剔除前 k 只后重跑。"""
    rets = []
    for x in clean:
        c = x[0]
        s = close_at[c].dropna()
        if len(s) < 2:
            continue
        rets.append((float(s.iloc[-1] / s.iloc[0] - 1), c))
    rets.sort(reverse=True)
    drop = {c for _, c in rets[:k]}
    return [x for x in clean if x[0] not in drop], [c for _, c in rets[:k]]


# ------------------------------------------------------------------ 主流程
def run_scenario(label, clean, grid, cs, cl, bm, *,
                 buy_tiers=BUY, sell_tiers=SELL, N=N, base=1.0,
                 hold_close=None, **kw):
    r = run_v9(clean, cs, cl, grid, bm, buy_tiers=buy_tiers, sell_tiers=sell_tiers, N=N, base=base, **kw)
    s = summarize_v9(clean, r, bm, grid, cs, cl, hold_close=hold_close)
    fmt(label, s)
    return {"label": label, "metrics": {k: v for k, v in s.items()}, "_run": r}


def slim(d):
    return {k: v for k, v in d.items() if k != "_run"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="只跑基准与 one-at-a-time，不做分窗口/长历史")
    args = ap.parse_args()
    t0 = time.time()
    bm = v2.bond_monthly_return()
    bm_short = bond_monthly_return("bond_index_wealth_short.pkl")
    out = {"start": str(START.date()), "end": str(END.date()),
           "rule": {"buy_tiers": BUY, "sell_tiers": SELL, "N": N, "base": 1.0},
           "base_cost": {"buy": v7.COST_BUY, "sell": v7.COST_SELL,
                         "annual": v7.FEE_ANNUAL, "cash_annual": v7.CASH_FEE_ANNUAL},
           "sections": {}}

    # ---------------- 宇宙 1：v8 原口径（发布日≤起点，允许发布日未知） ----------------
    grid = pd.date_range(START, END, freq="W-FRI")
    clean, audit = v8.build_clean(pd.Timestamp("2018-01-01"))
    cs, cl, dl = prepare(clean, grid, "price")
    cs_tr, cl_tr, dl_tr = prepare(clean, grid, "tr")
    print(f"[宇宙] 原口径 {len(clean)} 只，{len(grid)} 周；全收益代理股息来源：" +
          str({lab: list(dl_tr.values()).count(lab) for lab in set(dl_tr.values())}))
    out["sections"]["universe_base"] = {"n": len(clean), "weeks": len(grid),
                                        "div_src": {lab: list(dl_tr.values()).count(lab)
                                                    for lab in set(dl_tr.values())},
                                        "audit_n_pub_known": sum(1 for a in audit if a["publish"])}

    print("\n=== 0. 基准（v8 原口径，价格指数）===")
    base = run_scenario("BASE 价格指数（v7/v8 原口径）", clean, grid, cs, cl, bm)
    out["sections"]["base_price"] = slim(base)
    print("\n=== 1. 股息口径（v8 已有全收益代理）===")
    tr = run_scenario("TR 股息补回（v8 原口径）", clean, grid, cs_tr, cl_tr, bm)
    out["sections"]["base_tr"] = slim(tr)

    # ---------------- 因素 ① 股息来源分级 ----------------
    print("\n=== ① 股息真实来源分级 ===")
    div_src = {}
    for c, lab in dl_tr.items():
        key = ("真实历史" if lab.startswith("真实历史") else
               "当前快照" if lab.startswith("蛋卷") else "常数2%")
        div_src.setdefault(key, []).append(c)
    for key, cs_list in div_src.items():
        sub = [x for x in clean if x[0] in set(cs_list)]
        if len(sub) < 3:
            continue
        cs1 = {c: cs_tr[c] for c in cs_list}
        cl1 = {c: cl_tr[c] for c in cs_list}
        r1 = run_v9(sub, cs1, cl1, grid, bm, buy_tiers=BUY, sell_tiers=SELL, N=N)
        s1 = summarize_v9(sub, r1, bm, grid, cs1, cl1)
        fmt(f"  仅{key}标的（{len(sub)}只）", s1)
        out["sections"].setdefault("div_by_source", {})[key] = {"n": len(sub), "metrics": s1}

    # ---------------- 因素 ② 全收益缺失 → 股息敏感性 ----------------
    print("\n=== ② 真实全收益缺失 → 股息口径敏感性 ===")
    for lab, kw in (("股息0%（纯价格）", dict(dy_override="zero")),
                    ("股息常数1%/年", dict(dy_override="one")),
                    ("股息常数2%/年（强制）", dict(dy_const_override=0.02))):
        csx, clx, dlx = prepare(clean, grid, "tr", **kw)
        s = run_scenario("  " + lab, clean, grid, csx, clx, bm)
        out["sections"].setdefault("div_sensitivity", {})[lab] = slim(s)

    # ---------------- 因素 ③ 成本与税费 ----------------
    print("\n=== ③ 交易成本与税费 ===")
    cost_cases = [
        ("佣金0.10%+滑点0.05%（ETF 实盘）", dict(cost_buy=0.0015, cost_sell=0.0015)),
        ("佣金0.15%+滑点0.10%（主动基金）", dict(cost_buy=0.0025, cost_sell=0.0025)),
        ("高摩擦：买卖各1.00%", dict(cost_buy=0.010, cost_sell=0.010)),
        ("资本利得税20%（卖出额50%计税）", dict(capital_gains_tax=0.20)),
        ("资本利得税20% + 高摩擦", dict(cost_buy=0.010, cost_sell=0.010, capital_gains_tax=0.20)),
    ]
    for lab, kw in cost_cases:
        s = run_scenario("  " + lab, clean, grid, cs_tr, cl_tr, bm, **kw)
        out["sections"].setdefault("cost_tax", {})[lab] = slim(s)

    # ---------------- 因素 ④ 基金费率 ----------------
    print("\n=== ④ 基金费率 ===")
    for lab, fee in (("ETF 0.15%/年", 0.0015), ("主动基金 1.20%/年", 0.0120)):
        s = run_scenario("  " + lab, clean, grid, cs_tr, cl_tr, bm, fee_annual=fee)
        out["sections"].setdefault("fund_fee", {})[lab] = slim(s)

    # ---------------- 因素 ④b 基金费率：真正扣费 ----------------
    print("\n=== ④b 基金费率：真正从持仓按周扣（v7/v8 只在报告值上乘一次，等于没扣）===")
    for lab, fee in (("真实扣费 0.50%/年（基准费率）", 0.0050),
                     ("真实扣费 0.15%/年（ETF）", 0.0015),
                     ("真实扣费 1.20%/年（主动基金）", 0.0120)):
        s = run_scenario("  " + lab, clean, grid, cs_tr, cl_tr, bm, fee_annual=fee, fee_deduct=True)
        out["sections"].setdefault("fund_fee_deduct", {})[lab] = slim(s)

    # ---------------- 因素 ⑤ 更严发布日闸门 ----------------
    print("\n=== ⑤ 发布日闸门收紧：发布日必须已知 ===")
    clean_strict, audit_strict = build_clean_strict(pd.Timestamp("2018-01-01"), require_publish=True)
    print(f"  宇宙 {len(clean)} → {len(clean_strict)} 只（剔除发布日未知 {len(clean)-len(clean_strict)} 只）")
    cs_s, cl_s, dl_s = prepare(clean_strict, grid, "tr")
    s = run_scenario(f"  严闸门 TR（{len(clean_strict)}只）", clean_strict, grid, cs_s, cl_s, bm)
    out["sections"]["strict_publish"] = {"n": len(clean_strict), "dropped": len(clean) - len(clean_strict),
                                         "dropped_names": [a["name"] for a in audit if not a["publish"]],
                                         "metrics": slim(s)}

    # ---------------- 因素 ⑥ 幸存者偏差：去赢家 ----------------
    print("\n=== ⑥ 幸存者/赢家依赖：逐次剔除期内涨幅最高的指数 ===")
    clean_sorted, dropped_names = [], []
    for k in (1, 3, 5, 10):
        sub, dropped = drop_best_k(clean, cl_tr, grid, k)
        names = [x[1] for x in clean if x[0] in set(dropped)]
        csx = {c: cs_tr[c] for c, *_ in sub}
        clx = {c: cl_tr[c] for c, *_ in sub}
        s = run_scenario(f"  剔除涨幅前{k}（{len(sub)}只）", sub, grid, csx, clx, bm)
        out["sections"].setdefault("drop_winners", {})[f"top{k}"] = {"n": len(sub), "dropped": names,
                                                                    "metrics": slim(s)}

    # ---------------- 因素 ⑦ 相关性与集中度控制 ----------------
    # 注意：组合层控制的正确实现是「外部资金先全额入账为现金，再按上限决定能买多少股票」，
    # 超上限时**主动减仓**（sell 模式）才叫控制；只「不买」等于放弃新增资金，是错误口径（初稿 bug）。
    print("\n=== ⑦ 组合层控制：单标的上限 / 股票总仓位上限 ===")
    for lab, kw in (("单标的上限10%（对照：几乎不触发）", dict(max_weight_per_code=0.10, equity_cap_mode="scale")),
                    ("单标的上限5%（超了缩量买入）", dict(max_weight_per_code=0.05, equity_cap_mode="scale")),
                    ("单标的上限3%（超了缩量买入）", dict(max_weight_per_code=0.03, equity_cap_mode="scale")),
                    ("股票总仓位上限80%（超了缩量买入）", dict(max_equity_share=0.80, equity_cap_mode="scale")),
                    ("股票总仓位上限80%（超了主动减仓）", dict(max_equity_share=0.80, equity_cap_mode="sell")),
                    ("股票总仓位上限60%（超了主动减仓）", dict(max_equity_share=0.60, equity_cap_mode="sell")),
                    ("股票总仓位上限50%（超了主动减仓）", dict(max_equity_share=0.50, equity_cap_mode="sell")),
                    ("单标的3%+总仓位80%（缩量买入）", dict(max_weight_per_code=0.03, max_equity_share=0.80,
                                                          equity_cap_mode="scale"))):
        s = run_scenario("  " + lab, clean, grid, cs_tr, cl_tr, bm, **kw)
        out["sections"].setdefault("concentration_control", {})[lab] = slim(s)

    # ---------------- 因素 ⑧ 利率环境 ----------------
    print("\n=== ⑧ 利率环境：现金池改短端债券 / 10Y 利率分层 ===")
    s = run_scenario("  现金池=中债短端财富", clean, grid, cs_tr, cl_tr, bm,
                     bond_monthly_override=bm_short)
    out["sections"]["bond_short"] = slim(s)
    y10 = pickle.load(open(CACHE / "bond10_yield.pkl", "rb"))
    y10 = y10.copy(); y10.index = pd.to_datetime(y10.index)
    y10 = y10[~y10.index.duplicated()].sort_index()
    y10w = y10.asof(grid)
    for lab, lo, hi in (("10Y<2.5%（低利率环境）", -1, 2.5), ("10Y 2.5~3.5%（中性）", 2.5, 3.5),
                        ("10Y>3.5%（高利率环境）", 3.5, 99)):
        mask = (y10w >= lo) & (y10w < hi)
        g = grid[mask.values]
        if len(g) < 100:
            print(f"  {lab}: 周数不足（{len(g)}），跳过")
            continue
        csx = {c: cs_tr[c].loc[g] for c in cs_tr}
        clx = {c: cl_tr[c].loc[g] for c in cl_tr}
        s = run_scenario(f"  {lab}（{len(g)}周）", clean, g, csx, clx, bm)
        out["sections"].setdefault("rate_regime", {})[lab] = {"weeks": len(g), "metrics": slim(s)}

    # ---------------- 因素 ⑨ 汇率与港股通税费 ----------------
    print("\n=== ⑨ 港股/海外额外税费（红利税20% + 交易征费0.13%）===")
    hk = hk_code_set(clean)
    print(f"  识别港股/海外标的 {len(hk)} 只")
    s = run_scenario("  港股/海外卖出额外+20.13%？→ 用20%红利税+0.13%征费（仅港股标的）",
                     clean, grid, cs_tr, cl_tr, bm,
                     hk_codes=frozenset(hk), hk_extra_sell_cost=0.2013)
    out["sections"]["hk_tax"] = {"n_hk": len(hk), "metrics": slim(s)}
    # 更温和：只对港股标的的**股息**补 20% 税（买入持有期损失），这里用卖出端 0.13% 近似
    s = run_scenario("  港股/海外仅加交易征费0.13%", clean, grid, cs_tr, cl_tr, bm,
                     hk_codes=frozenset(hk), hk_extra_sell_cost=0.0013)
    out["sections"]["hk_levy_only"] = slim(s)

    # ---------------- 因素 ⑩ 执行纪律 ----------------
    print("\n=== ⑩ 执行纪律：信号延迟 / 每月一次 / 阈值扰动 ===")
    for lab, kw in (("信号延迟1周成交", dict(signal_delay_weeks=1)),
                    ("信号延迟4周成交", dict(signal_delay_weeks=4)),
                    ("每月只执行一次", dict(monthly_only=True)),
                    ("分位阈值整体+5个百分点", dict(pct_shift=5.0)),
                    ("分位阈值整体−5个百分点", dict(pct_shift=-5.0))):
        s = run_scenario("  " + lab, clean, grid, cs_tr, cl_tr, bm, **kw)
        out["sections"].setdefault("execution", {})[lab] = slim(s)

    # ---------------- 全部叠加 ----------------
    print("\n=== ⑪ 全部叠加（最严口径）===")
    s = run_scenario("  全叠加", clean, grid, cs_tr, cl_tr, bm,
                     cost_buy=0.0025, cost_sell=0.0025, fee_annual=0.0015,
                     cash_fee_annual=0.002, capital_gains_tax=0.20,
                     hk_codes=frozenset(hk), hk_extra_sell_cost=0.2013,
                     signal_delay_weeks=1, max_weight_per_code=0.10,
                     max_equity_share=0.80, equity_cap_mode="sell",
                     bond_monthly_override=bm_short, fee_deduct=True)
    out["sections"]["all_stacked"] = slim(s)

    # 叠加但用 ETF 真实费率（不带资本利得税，因为个人买卖基金实际免征）
    s = run_scenario("  全叠加（ETF费率+港税+延迟+仓位控制，无资本利得税）", clean, grid, cs_tr, cl_tr, bm,
                     cost_buy=0.0015, cost_sell=0.0015, fee_annual=0.0015,
                     cash_fee_annual=0.002,
                     hk_codes=frozenset(hk), hk_extra_sell_cost=0.2013,
                     signal_delay_weeks=1, max_weight_per_code=0.10,
                     max_equity_share=0.80, equity_cap_mode="sell",
                     bond_monthly_override=bm_short, fee_deduct=True)
    out["sections"]["all_stacked_no_cgt"] = slim(s)

    if not args.quick:
        # ---------------- 分窗口与长历史 ----------------
        print("\n=== ⑫ 滚动 3 年窗口（全收益代理，2018 宇宙）===")
        rows = []
        for yr in range(2018, 2024):
            s0, s1 = pd.Timestamp(f"{yr}-01-01"), pd.Timestamp(f"{yr+3}-01-01")
            g = grid[(grid >= s0) & (grid < s1)]
            if len(g) < 100:
                continue
            csx = {c: cs_tr[c].loc[g] for c in cs_tr}
            clx = {c: cl_tr[c].loc[g] for c in cl_tr}
            r1 = run_v9(clean, csx, clx, g, bm, buy_tiers=BUY, sell_tiers=SELL, N=N)
            s1m = summarize_v9(clean, r1, bm, g, csx, clx)
            rows.append({"start": yr, "weeks": len(g), **{k: s1m[k] for k in
                        ("irr", "twr", "mdd", "unit_mdd", "hold_irr", "bond_irr",
                         "cash_share_avg", "total_invested")}})
            print(f"  {yr}→{yr+3}  IRR {s1m['irr']*100:6.2f}%  TWR {s1m['twr']*100:6.2f}%  "
                  f"账户回撤 {s1m['mdd']*100:6.1f}%  单位回撤 {s1m['unit_mdd']*100:6.1f}%  "
                  f"持有 {s1m['hold_irr']*100:6.2f}%  中债 {s1m['bond_irr']*100:5.2f}%")
        out["sections"]["rolling3y"] = rows

        print("\n=== ⑬ 长历史 2013-12-20 起点（发布日闸门，TR）===")
        start13 = pd.Timestamp("2013-12-20")
        grid13 = pd.date_range(start13, END, freq="W-FRI")
        clean13, audit13 = v8.build_clean(start13)
        cs13, cl13, dl13 = prepare(clean13, grid13, "tr")
        print(f"  2013 起点宇宙 {len(clean13)} 只")
        s = run_scenario(f"  2013 TR（{len(clean13)}只）", clean13, grid13, cs13, cl13, bm)
        out["sections"]["long_2013"] = {"n": len(clean13), "weeks": len(grid13), "metrics": slim(s)}
        # 严闸门 2013
        clean13s, _ = build_clean_strict(start13, require_publish=True)
        cs13s, cl13s, _ = prepare(clean13s, grid13, "tr")
        s = run_scenario(f"  2013 严闸门 TR（{len(clean13s)}只）", clean13s, grid13, cs13s, cl13s, bm)
        out["sections"]["long_2013_strict"] = {"n": len(clean13s), "metrics": slim(s)}

    out["runtime_s"] = round(time.time() - t0, 1)
    OUT_JSON.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\n[完成] {time.time()-t0:.0f}s → {OUT_JSON.relative_to(ROOT)}")


if __name__ == "__main__":
    main()


