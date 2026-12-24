# -*- coding: utf-8 -*-
"""新阶梯引擎（scripts/strategy_ladder_v2.py）的语义测试。

对应脚本：scripts/strategy_ladder_v2.py —— 降低开始买入分位 T、1x 基础比例 B 变小、
更低分位再放大（hold 语义 + 锚定阶梯）。用合成数据锁定：
  · T < p < 70 的持有带里不买也不卖；
  · 只在 p ≤ T 买，1x=B、倍率封顶在 70%（2×35%=70%）；
  · p ≥ 70 才卖；target 语义在 p > T 时直接卖；
  · old 语义与生产引擎 portfolio_flex_ratio.run_portfolio_flex 逐点一致。
不跑全量回测。
"""
from __future__ import annotations

import os
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import strategy_ladder_v2 as sl      # noqa: E402
import portfolio_flex_ratio as fx    # noqa: E402

ANCH30 = ((10.0, 2.0), (20.0, 1.5), (30.0, 1.0))


def _grid(n=140):
    grid = pd.date_range("2020-01-03", periods=n, freq="W-FRI")
    zero = pd.Series(0.0, index=grid.to_period("W"))
    return grid, zero


def _run(sig, **kw):
    grid, zero = _grid()
    if callable(sig):
        sig = sig(grid)
    return sl.run_ladder(0.20, grid, zero, [zero], [pd.Series(sig, index=grid, dtype=float)], zero, **kw)


def test_hold_band_does_nothing():
    r = _run(50.0, mode="hold", T=30.0, B=0.35)
    assert r["n_buy_m"] == 0 and r["n_sell_m"] == 0
    assert np.allclose(r["eq_ratio"], 0.0)


def test_buy_starts_earler_than_before_but_only_at_or_below_T():
    # T=30：p=35 不买；p=30 买；1x=B=35%×μ1.2=42% 总资产
    r35 = _run(35.0, mode="hold", T=30.0, B=0.35)
    assert r35["n_buy_m"] == 0
    r30 = _run(30.0, mode="hold", T=30.0, B=0.35)
    assert r30["n_buy_m"] > 0
    assert abs(r30["eq_ratio"][-1] - 0.42) < 0.01


def test_two_x_is_capped_at_70pct():
    r = _run(5.0, mode="hold", T=30.0, B=0.35)
    assert abs(r["eq_ratio"][-1] - 0.70) < 0.01
    assert float(np.max(r["eq_ratio"])) <= 0.70 + 1e-9


def test_tiers_anchored_on_T():
    # 锚定 T=30：≤30→1.0x(35%)，≤20→1.5x(52.5%)，≤10→2.0x(70%)
    r25 = _run(25.0, mode="hold", T=30.0, B=0.35, tiers=ANCH30)
    r15 = _run(15.0, mode="hold", T=30.0, B=0.35, tiers=ANCH30)
    r05 = _run(5.0, mode="hold", T=30.0, B=0.35, tiers=ANCH30)
    assert abs(r25["eq_ratio"][-1] - 0.35) < 0.01
    assert abs(r15["eq_ratio"][-1] - 0.525) < 0.01
    assert abs(r05["eq_ratio"][-1] - 0.70) < 0.01


def test_sell_only_when_expensive():
    grid, _ = _grid()
    sig = pd.Series(5.0, index=grid)
    sig.iloc[90:] = 75.0
    r = _run(sig, mode="hold", T=30.0, B=0.35)
    assert r["n_sell_m"] > 0
    assert r["eq_ratio"][-1] < 0.05
    # 从未 ≥70 时不应有任何卖出
    r2 = _run(50.0, mode="hold", T=30.0, B=0.35)
    assert r2["n_sell_m"] == 0


def test_target_semantics_sells_above_T():
    # target：p=50 > T=40 → 目标 0，不买；hold：p=50 在持有带，同样不买也不卖
    rt = _run(50.0, mode="target", T=40.0, B=0.35)
    assert rt["n_buy_m"] == 0 and rt["n_sell_m"] == 0
    # 先便宜后 50：target 卖光，hold 留着
    grid, _ = _grid()
    sig = pd.Series(25.0, index=grid)
    sig.iloc[80:] = 50.0
    rh = _run(sig, mode="hold", T=40.0, B=0.35)
    rt = _run(sig, mode="target", T=40.0, B=0.35)
    assert rh["eq_ratio"][-1] > 0.2
    assert rt["eq_ratio"][-1] < 0.05


def test_nan_signal_holds_under_hold_and_buys_base_under_target():
    grid, _ = _grid()
    sig = pd.Series(np.nan, index=grid)
    rh = _run(sig, mode="hold", T=40.0, B=0.35)
    assert rh["n_buy_m"] == 0
    rt = _run(sig, mode="target", T=40.0, B=0.35)
    assert abs(rt["eq_ratio"][-1] - 0.35) < 0.01


def test_old_mode_matches_production_engine():
    grid, zero = _grid()
    sig = pd.Series(np.linspace(5, 90, len(grid)), index=grid)
    r1 = sl.run_ladder(0.20, grid, zero, [zero], [sig], zero, mode="old")
    r2 = fx.run_portfolio_flex(0.20, grid, zero, [zero], [sig], zero,
                               pace_buy=0.50, pace_sell=0.20, alloc="equal", mult_fn=None)
    assert float(np.max(np.abs(r1["values"] - r2["values"]))) < 1e-8
    assert r1["n_buy_m"] == r2["n_buy_m"] and r1["n_sell_m"] == r2["n_sell_m"]
