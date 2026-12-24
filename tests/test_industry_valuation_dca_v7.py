# -*- coding: utf-8 -*-
"""v7「低估定投、高估定卖」用户口径引擎的规则测试（2026-12-24）。

钉住四条容易写错、且一旦错了会安静改变结论的规则：
1. 买入是「每期固定金额 × 档位倍数」的外部追加，不按总仓位补缺口；
2. 卖出是「进入高估区那刻的持仓 = 100% 基数」，差额按 N 期均分；
3. 升到更高档用未卖完的实际持仓 − 新目标重新均分，回落到档下暂停；
4. 回落到买入区重新定投时，卖出状态清零，下次进高估区刷新基数。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load(name: str, fname: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / fname)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


v7 = _load("iv_dca_v7", "industry_valuation_dca_v7.py")


def _prep(mapping, closes=None):
    """mapping: {code: [pct,...]}；合成周频数据与零收益债券。"""
    n = len(next(iter(mapping.values())))
    grid = pd.date_range("2020-01-03", periods=n, freq="W-FRI")
    uni = []
    cs, cl = {}, {}
    for code, pcts in mapping.items():
        cl_series = pd.Series((closes or {}).get(code, [1.0] * n), index=grid, dtype=float)
        uni.append((code, code, "行业", "周期", None, None, cl_series))
        cs[code] = pd.Series(pcts, index=grid, dtype=float)
        cl[code] = cl_series
    months = pd.period_range(grid[0], grid[-1], freq="M")
    bm = pd.Series([0.0] * len(months), index=months)
    return uni, grid, cs, cl, bm


def _run(pcts, buy, sell, N):
    uni, grid, cs, cl, bm = _prep({"X": pcts})
    return v7.run(uni, cs, cl, grid, bm, buy_tiers=buy, sell_tiers=sell, N=N)


def test_buy_is_fixed_amount_times_tier_multiplier():
    """≤30→1 份、≤20→2 份、≤10→3 份、≤5→5 份；外部资金按档位倍数追加。"""
    r = _run([25, 15, 5, 35], [(5, 5.0), (10, 3.0), (20, 2.0), (30, 1.0)], [(70, 0.7)], 2)
    assert r["total_invested"] == pytest.approx(1.0 + 2.0 + 5.0)
    assert r["n_buys"] == 3
    # 买 1/2/5 份，扣买费 0.3% 后按 1.0 的价格变成份额
    assert r["end_shares"]["X"] == pytest.approx(8.0 * (1 - v7.COST_BUY))


def test_sell_tiers_split_gap_over_N_and_continue_to_new_target():
    """70 档卖到 70% 基数，80 档用「当前持仓 − 40% 基数」重新均分。"""
    r = _run([25, 75, 80, 80, 80], [(30, 1.0)], [(70, 0.70), (80, 0.40)], N=2)
    base = 1.0 * (1 - v7.COST_BUY)                      # 进入高估区时的 100% 持仓
    assert r["end_shares"]["X"] == pytest.approx(0.4 * base, rel=1e-6)
    assert r["sell_by_tier"] == [1, 2]
    assert r["n_sell_weeks"] == 3


def test_pause_when_percentile_falls_below_sell_tier_then_resume():
    r = _run([25, 75, 60, 75, 75, 75], [(30, 1.0)], [(70, 0.70)], N=2)
    base = 1.0 * (1 - v7.COST_BUY)
    assert r["end_shares"]["X"] == pytest.approx(0.70 * base, rel=1e-6)
    assert r["n_sell_weeks"] == 2                         # 60 那一周不卖、也不改计划


def test_buy_resets_sell_state_and_refreshes_base():
    """75 卖到 70% 基数的半途又回到 ≤30 买入：下次 80 档按新持仓重新设 100% 基数。"""
    r = _run([25, 75, 75, 25, 80, 80], [(30, 1.0)], [(70, 0.70), (80, 0.40)], N=2)
    new_base = 0.70 * (1 - v7.COST_BUY) + 1.0 * (1 - v7.COST_BUY)   # 旧仓 70% + 新买 1 份
    assert r["end_shares"]["X"] == pytest.approx(0.40 * new_base, rel=1e-6)
    assert r["n_buys"] == 2
    assert r["n_sell_weeks"] == 4


def test_no_sell_below_lowest_sell_threshold():
    r = _run([25, 65, 65, 30], [(30, 1.0)], [(70, 0.70), (80, 0.40)], N=2)
    assert r["n_sell_weeks"] == 0
    assert r["sell_by_tier"] == [0, 0]
    assert r["end_shares"]["X"] == pytest.approx(2.0 * (1 - v7.COST_BUY))


def test_indices_buy_and_sell_independently():
    """A 涨到 75 在卖、B 仍在 25 在买：各自独立，不共享资金也不互相抵消。"""
    uni, grid, cs, cl, bm = _prep({"A": [25, 75, 75], "B": [25, 25, 25]})
    r = v7.run(uni, cs, cl, grid, bm, buy_tiers=[(30, 1.0)],
               sell_tiers=[(70, 0.70)], N=2)
    assert r["total_invested"] == pytest.approx(1.0 * 3 + 1.0)     # B 买 3 次 + A 买 1 次
    assert r["n_buys"] == 4
    assert r["end_shares"]["A"] == pytest.approx(0.70 * (1 - v7.COST_BUY), rel=1e-6)
    assert r["end_shares"]["B"] == pytest.approx(3.0 * (1 - v7.COST_BUY), rel=1e-6)
