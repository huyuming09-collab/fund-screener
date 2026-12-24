# -*- coding: utf-8 -*-
"""策略有效性检验与规则拆解的单元测试。

对应脚本：
  · scripts/strategy_validity_test.py      —— 跨行业消融 / 卖速网格 / 跨时段 / 多指数资金分配
  · scripts/strategy_rule_decomposition.py —— 「低估多买」vs「高估不买」哪半在起作用
  · scripts/portfolio_flex_ratio.py        —— 四种多指数资金分配规则 `_alloc_want`

这些测试**不跑全量回测**（89 个行业要几分钟），只锁住「判据本身」和
「会悄悄改变结论的那几个函数」，防止以后有人改坏却没人发现。
"""
from __future__ import annotations

import os
import sys

import numpy as np
import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import portfolio_flex_ratio as pfr          # noqa: E402
import strategy_validity_test as svt        # noqa: E402
import strategy_rule_decomposition as srd   # noqa: E402


# --------------------------------------------------------------------------
# 一、多指数资金分配规则 `_alloc_want`（用户 m05962 的「资金问题」）
# --------------------------------------------------------------------------
def test_alloc_equal_splits_evenly():
    """等权：mult 相同时各腿目标相同，之和等于 F×Σmult/nE。"""
    w = pfr._alloc_want("equal", [10.0, 50.0, 90.0], [2.0, 2.0, 2.0], 90.0)
    assert len(w) == 3
    assert w[0] == pytest.approx(w[1]) == pytest.approx(w[2])
    assert sum(w) == pytest.approx(90.0 * 2.0)          # F × Σmult/nE × nE


def test_alloc_equal_scales_each_leg_by_its_own_mult():
    """等权的含义是「等权分 F 再按各自倍数缩放」，所以 mult 不同则目标不同。"""
    w = pfr._alloc_want("equal", [10.0, 50.0, 90.0], [3.0, 1.0, 0.0], 100.0)
    assert w[0] == pytest.approx(100.0)                # 100 × 3/3
    assert w[1] == pytest.approx(100.0 / 3.0)          # 100 × 1/3
    assert w[2] == pytest.approx(0.0)                  # mult 0 → 不买


def test_alloc_cheap_gives_more_to_cheaper():
    """越便宜给越多：分位最低的腿目标最大，且和仍等于同一总预算（与等权可比）。"""
    w = pfr._alloc_want("cheap", [10.0, 50.0, 90.0], [3.0, 1.0, 0.0], 100.0)
    assert w[0] > w[1] > w[2]
    assert sum(w) == pytest.approx(100.0 * (3.0 + 1.0 + 0.0) / 3.0)
    # 分位相同 → 退化为等权
    w2 = pfr._alloc_want("cheap", [40.0, 40.0, 40.0], [1.0, 1.0, 1.0], 90.0)
    assert w2[0] == pytest.approx(w2[1]) == pytest.approx(w2[2])


def test_alloc_concentrate_only_buys_cheapest_k():
    """集中买最便宜的 k 只：只有前 k 只为正，其余为 0。"""
    w = pfr._alloc_want("concentrate", [10.0, 20.0, 30.0, 40.0, 90.0],
                        [1.0] * 5, 100.0, k_concentrate=3)
    assert [x > 0 for x in w] == [True, True, True, False, False]
    assert sum(w) == pytest.approx(100.0)      # 3 只各分 100/3


def test_alloc_single_leg_is_rule_invariant():
    """只有一条腿时四种规则结果完全相同（否则单腿消融检验会被误读）。"""
    for alloc in ("equal", "cheap", "concentrate", "sequential"):
        w = pfr._alloc_want(alloc, [20.0], [2.5], 70.0)
        assert len(w) == 1 and w[0] == pytest.approx(70.0 * 2.5)


def test_alloc_unknown_rule_raises():
    """未知规则名必须报错，不能静默回退（否则网格会带着错误口径跑完）。"""
    with pytest.raises(ValueError):
        pfr._alloc_want("不存在的规则", [10.0, 90.0], [1.0, 1.0], 40.0)


# --------------------------------------------------------------------------
# 二、超额统计 `excess_stats` —— 判据 P1/P2 直接读它，符号不能反
# --------------------------------------------------------------------------
def _row(a_cagr, b_cagr, a_mdd, b_mdd):
    return {"A": {"cagr": a_cagr, "mdd": a_mdd, "calmar": a_cagr / abs(a_mdd)},
            "B": {"cagr": b_cagr, "mdd": b_mdd, "calmar": b_cagr / abs(b_mdd)}}


def test_excess_stats_sign_convention():
    """A 年化更高 / 回撤更浅 → 年化增量为正、回撤增量为正、胜率 100%。

    单位：年化增量与回撤增量都是 **百分点（pp）**，不是小数。
    """
    s = svt.excess_stats([_row(0.10, 0.08, -0.20, -0.30), _row(0.06, 0.05, -0.10, -0.15)])
    # 两行增量分别是 (0.10-0.08)×100=2.0pp 与 (0.06-0.05)×100=1.0pp → 中位数 1.5pp
    assert s["cagr_med"] == pytest.approx(1.5)
    assert s["cagr_pos_pct"] == pytest.approx(100.0)
    # 回撤增量：(-0.20 - -0.30)×100=10.0pp 与 (-0.10 - -0.15)×100=5.0pp → 中位数 7.5pp，正=更浅
    assert s["mdd_med"] == pytest.approx(7.5)
    assert s["mdd_better_pct"] == pytest.approx(100.0)


def test_excess_stats_a_worse_is_negative():
    """A 年化更低 / 回撤更深 → 全部为负、胜率 0%。符号反了结论就会反。"""
    s = svt.excess_stats([_row(0.05, 0.08, -0.30, -0.20)])
    assert s["cagr_med"] == pytest.approx(-3.0)
    assert s["cagr_pos_pct"] == pytest.approx(0.0)
    assert s["mdd_med"] == pytest.approx(-10.0)
    assert s["mdd_better_pct"] == pytest.approx(0.0)


# --------------------------------------------------------------------------
# 三、引擎：信号必须真的能改变仓位（否则消融实验测的是空气）
# --------------------------------------------------------------------------
def _toy_leg(grid, ret_wk=1.002, pct_val=10.0):
    """构造一条玩具腿：**周度收益序列的索引必须是 PeriodIndex('W')**。

    引擎里是 `wk = T.to_period("W")` 再去 `e_ret[j].index` 查找；若误用
    DatetimeIndex 索引，查找会静默失败、收益一分不计入，曲线几乎不动
    —— 这个坑首版测试就踩了（平均持股只有 4%），故写进注释。
    """
    n = len(grid)
    wk = grid.to_period("W")
    return (pd.Series(np.cumprod(np.full(n, ret_wk)), index=wk, dtype=float),
            pd.Series(np.full(n, pct_val), index=wk, dtype=float))


def test_engine_signal_actually_moves_equity():
    """mult 高 → 实际股票仓更高；mult=0 → 股票仓为 0。这条挂了 A−B 就没有意义。"""
    grid = pd.date_range("2020-01-03", periods=140, freq="W-FRI")
    n = len(grid)
    d_ret = pd.Series(np.full(n, 1.001), index=grid.to_period("W"))
    bond_ret = pd.Series(np.full(n, 1.0005), index=grid.to_period("W"))
    e_ret, e_sig = _toy_leg(grid)
    hi = pfr.run_portfolio_flex(0.20, grid, d_ret, [e_ret], [e_sig], bond_ret,
                                mult_fn=lambda p: 5.0)
    zero = pfr.run_portfolio_flex(0.20, grid, d_ret, [e_ret], [e_sig], bond_ret,
                                  mult_fn=lambda p: 0.0)
    assert float(np.mean(hi["eq_ratio"])) > 0.30
    assert float(np.max(zero["eq_ratio"])) < 1e-9


def test_engine_four_allocations_agree_on_single_leg():
    """N=1 时四种分配必须给出同一条净值曲线（多腿才分岔）。"""
    grid = pd.date_range("2020-01-03", periods=90, freq="W-FRI")
    n = len(grid)
    d_ret = pd.Series(np.full(n, 1.001), index=grid.to_period("W"))
    bond_ret = pd.Series(np.full(n, 1.0005), index=grid.to_period("W"))
    e_ret, e_sig = _toy_leg(grid, pct_val=20.0)
    curves = []
    for alloc in ("equal", "cheap", "concentrate", "sequential"):
        r = pfr.run_portfolio_flex(0.20, grid, d_ret, [e_ret], [e_sig], bond_ret,
                                   mult_fn=lambda p: 2.0, alloc=alloc)
        curves.append(np.asarray(r["values"], dtype=float))
    for c in curves[1:]:
        assert np.allclose(c, curves[0], rtol=1e-10)


# --------------------------------------------------------------------------
# 四、实际持股口径 —— 「低估多买空转」结论的唯一证据来源
# --------------------------------------------------------------------------
def test_monthly_equity_share_uses_actual_holdings_not_target():
    """必须取 `eq_ratio`（真实持仓），不是 `eq_target_hist`（封顶前目标）。

    历史上误用目标值时出现「A目标均值 131.78%」这种不可能的数字，
    并错误得出「低估多买起作用 46~85%」。这条测试锁住口径。
    """
    grid = pd.date_range("2020-01-03", periods=100, freq="W-FRI")
    r = {"eq_ratio": np.linspace(0.2, 0.6, len(grid)),
         "eq_target_hist": np.full(len(grid), 1.3)}   # 故意给不可能的 130%
    s = srd.monthly_equity_share(r, grid)
    assert float(np.max(s)) <= 0.6 + 1e-9
    assert float(np.min(s)) >= 0.2 - 1e-9
    assert float(np.max(s)) < 1.0                     # 真实持仓永远不可能 ≥ 100%


def test_low_percentile_cannot_buy_more_than_baseline():
    """「低估多买空转」的机制本身：极便宜时 A 也不能比 B 多买。

    B 的目标本来就是「灵活仓全额」，而 Σwant 受 F_val 硬上限约束，
    所以 A 想多买也买不进去 —— 这就是「低估多买」在当前机制下无效的根因。
    若哪天这条断言不再成立，说明引擎的封顶逻辑改了，结论要重跑。
    """
    grid = pd.date_range("2020-01-03", periods=180, freq="W-FRI")
    n = len(grid)
    d_ret = pd.Series(np.full(n, 1.001), index=grid.to_period("W"))
    bond_ret = pd.Series(np.full(n, 1.0005), index=grid.to_period("W"))
    e_ret, e_sig = _toy_leg(grid, pct_val=10.0)
    hi = pfr.run_portfolio_flex(0.20, grid, d_ret, [e_ret], [e_sig], bond_ret,
                                mult_fn=lambda p: 5.0)          # A：极便宜、想多买
    b = pfr.run_portfolio_flex(0.20, grid, d_ret, [e_ret], [e_sig], bond_ret,
                               mult_fn=lambda p: 1.0)           # B：不择时
    assert float(np.mean(hi["eq_ratio"])) <= float(np.mean(b["eq_ratio"])) + 1e-9
    assert float(np.mean(b["eq_ratio"])) > 0.30


def test_high_percentile_forces_a_to_zero():
    """极贵时 A 必须清仓（持股 0）且严格小于 B —— 这是策略真正起作用的那一半。"""
    grid = pd.date_range("2020-01-03", periods=180, freq="W-FRI")
    n = len(grid)
    d_ret = pd.Series(np.full(n, 1.001), index=grid.to_period("W"))
    bond_ret = pd.Series(np.full(n, 1.0005), index=grid.to_period("W"))
    e_ret, e_sig = _toy_leg(grid, pct_val=90.0)
    zero = pfr.run_portfolio_flex(0.20, grid, d_ret, [e_ret], [e_sig], bond_ret,
                                  mult_fn=lambda p: 0.0)          # A：极贵 → mult 0
    b = pfr.run_portfolio_flex(0.20, grid, d_ret, [e_ret], [e_sig], bond_ret,
                               mult_fn=lambda p: 1.0)
    assert float(np.max(zero["eq_ratio"])) < 1e-9
    assert float(np.mean(b["eq_ratio"])) > 0.30


# --------------------------------------------------------------------------
# 五、预登记常量不许被悄悄改动（改了结论就失效）
# --------------------------------------------------------------------------
def test_preregistered_constants_unchanged():
    """预登记常量被改 = 结论失效。要改必须先跟用户说，这条测试是提醒。"""
    assert svt.START == "2013-12-19"
    assert svt.END == "2026-11-27"
    assert svt.WD == 0.20
    assert svt.COST_INDEX == 0.0030
    assert svt.PACE_BUY == 0.50
    assert svt.PACE_SELL_GRID == [0.10, 0.20, 0.30, 0.40, 0.50, 0.70, 1.00]
    assert svt.MIN_CLOSE_PTS == 750
    assert svt.MIN_PE_PTS == 500
    assert svt.MIN_SPAN_Y == 8.0
    assert svt.GAP_DAYS_LIMIT == 20
    assert svt.K_CONCENTRATE == 3


def test_sub_windows_are_contiguous_and_ordered():
    """四段子窗口互不重叠且首尾相接，否则「跨时段」检验会重复或漏算。"""
    ws = svt.SUB_WINDOWS
    assert len(ws) == 4
    for name, s, e in ws:
        assert s < e, name
    for (_, _, e0), (_, s1, _) in zip(ws, ws[1:]):
        assert e0 < s1


def test_combos_have_no_duplicate_codes():
    """组合里同一只指数不能重复，否则等于给它加倍权重而没人发现。"""
    for label, codes in svt.COMBOS.items():
        assert len(codes) == len(set(codes)), label


def test_dividend_base_is_dividend_lowvol():
    """底仓必须是红利低波（用户 m03535 明确要求「不用中证红利」）。"""
    assert pfr.D_CODE == "CSIH30269"
