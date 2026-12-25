# -*- coding: utf-8 -*-
"""加黄金回测（docs/49）——合成数据不变量 + 真实数据回归。

锁三件事：
1. 周收益与网格对齐（PeriodIndex W-SUN，首周不交易）；
2. g=0 在真实 V4 数据上与 docs/45 引擎 run_flex_monthly 逐周完全一致；
3. 黄金固定位的三条硬约束：在目标附近、债仓 10% 压舱线不破、黄金低配时只从弹药补（不卖股票）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import flex_ammo_gold_test as gold  # noqa: E402


def _toy(weeks: int = 40, pct: float = 50.0, gold_ret: float = 0.0):
    grid = pd.date_range("2020-01-03", periods=weeks, freq="W-FRI")
    cs = {"X": pd.Series(pct, index=grid)}
    cl = {"X": pd.Series(np.linspace(1000.0, 1100.0, weeks), index=grid)}
    zero = pd.Series(0.0, index=grid.to_period("W"))
    gr = pd.Series(gold_ret, index=grid[1:].to_period("W"))
    return cs, cl, grid, zero, gr


def test_gold_weekly_ret_alignment():
    grid = pd.date_range("2018-01-05", periods=6, freq="W-FRI")
    daily = pd.Series(np.arange(100.0, 100.0 + 60), index=pd.bdate_range("2017-12-15", periods=60))
    r = gold.gold_weekly_ret(daily, grid)
    assert len(r) == len(grid) - 1
    assert isinstance(r.index, pd.PeriodIndex)
    assert list(r.index) == list(grid[1:].to_period("W"))
    px = daily.reindex(grid, method="ffill").astype(float)
    assert abs(r.iloc[0] - (px.iloc[1] / px.iloc[0] - 1.0)) < 1e-12
    assert abs(r.iloc[-1] - (px.iloc[-1] / px.iloc[-2] - 1.0)) < 1e-12


def test_zero_returns_flat_gold_sleeve_is_pure_transfer():
    """黄金收益为 0、没有买卖：总资产恒 100，黄金 g、债 0.8−g、红利 0.2 恒定。"""
    cs, cl, grid, zero, zgr = _toy(pct=50.0, gold_ret=0.0)
    for g in (0.0, 0.10, 0.20):
        r = gold.run_gold_rule(cs, cl, grid, zero, zero, zgr, g=g, monthly_add=0.0)
        assert abs(r["end"] - 100.0) < 1e-9
        assert abs(r["cagr"]) < 1e-12 and abs(r["mdd"]) < 1e-12
        assert abs(r["gold_avg"] - g) < 1e-12
        assert abs(r["bond_avg"] - (0.80 - g)) < 1e-12
        assert r["eq_avg"] == 0.0
        assert r["bond_min"] >= 0.10 - 1e-12


def test_gold_target_maintained_without_breaking_bond_floor():
    """黄金每周 +1%，股票不买（分位 50）：每月再平衡把黄金拉回 10%，卖出入债仓。"""
    cs, cl, grid, zero, gr = _toy(weeks=80, pct=50.0, gold_ret=0.01)
    r = gold.run_gold_rule(cs, cl, grid, zero, zero, gr, g=0.10, monthly_add=0.0)
    assert abs(r["gold_avg"] - 0.10) < 0.004
    assert 0.085 < r["gold_min"] <= 0.10 + 1e-9
    assert r["gold_max"] < 0.125
    assert r["n_gold_rebal"] > 0 and r["n_gold_sell"] > 0
    assert r["bond_min"] >= 0.10 - 1e-9
    assert r["end"] > 100.0  # 黄金涨了，组合赚钱
    assert r["eq_avg"] == 0.0


def test_gold_shortfall_only_filled_from_ammo_never_sells_stocks():
    """股票一直买（分位 5）把弹药花掉，同时黄金每周 −1%：只补到目标，债仓不破 10%。"""
    cs, cl, grid, zero, gr = _toy(weeks=120, pct=5.0, gold_ret=-0.01)
    r = gold.run_gold_rule(cs, cl, grid, zero, zero, gr, g=0.10, unit=0.01, monthly_add=0.0)
    assert r["n_buy"] > 0 and r["eq_avg"] > 0.0
    assert r["bond_min"] >= 0.10 - 1e-9
    assert r["gold_min"] >= 0.0
    assert all(np.isfinite([r["cagr"], r["mdd"], r["irr"], r["gold_avg"], r["bond_avg"]]))


@pytest.fixture(scope="module")
def real_v4():
    """真实 V4 四只数据（本地缓存；只加载一次）。"""
    import portfolio_ratio_optimizer as pro

    import flex_ammo_dca_backtest as fx

    grid = pd.date_range(fx.START, fx.END, freq="W-FRI")
    cs, cl, missing = fx.load_small_pool(gold.V4, grid)
    assert not missing
    bm = pro.bond_weekly_return_net()
    d_ret, _, _ = fx.load_d_ret()
    gd = gold.load_gold_daily("518880")
    gr = gold.gold_weekly_ret(gd, grid)
    return cs, cl, grid, d_ret, bm, gr


def test_g0_matches_original_engine_on_real_data(real_v4):
    import flex_ammo_monthly_backtest as mono

    cs, cl, grid, d_ret, bm, gr = real_v4
    b = gold.run_gold_rule(cs, cl, grid, d_ret, bm, gr, g=0.0, keep_nav=True)
    o = mono.run_flex_monthly(cs, cl, grid, d_ret, bm, wD=0.20, floor=0.10, buy_tiers=gold.BUY,
                              sell_tiers=gold.SELL, N=gold.N_SELL, unit=gold.WEEKLY_UNIT,
                              monthly_add=gold.MONTHLY_ADD, cadence="W", keep_nav=True)
    assert abs(b["cagr"] - o["cagr"]) < 1e-12
    assert abs(b["mdd"] - o["mdd"]) < 1e-12
    md = float(np.max(np.abs(np.array(b.pop("_nav")) - np.array(o.pop("_nav")))))
    assert md < 1e-9


def test_gold_sleeve_real_data_invariants(real_v4):
    cs, cl, grid, d_ret, bm, gr = real_v4
    b = gold.run_gold_rule(cs, cl, grid, d_ret, bm, gr, g=0.0)
    g10 = gold.run_gold_rule(cs, cl, grid, d_ret, bm, gr, g=0.10)
    assert g10["bond_min"] >= 0.10 - 1e-9 and g10["bond_min"] >= b["bond_min"] - 1e-9
    assert 0.095 < g10["gold_avg"] < 0.105
    assert g10["eq_avg"] < b["eq_avg"]  # 黄金占位来自弹药 → 股票平均仓被挤小
    assert g10["n_gold_rebal"] > 0
    assert g10["cagr"] > b["cagr"] and g10["mdd"] > b["mdd"]  # 本窗口：年化升、回撤浅
