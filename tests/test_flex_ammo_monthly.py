# -*- coding: utf-8 -*-
"""每月少量新钱进债仓当弹药的回测引擎（docs/44）—— 合成数据回归。

只锁三件事（不碰真实缓存、不依赖网络）：
1. 零收益时 TWR 必须把每月新增资金当成外部流量剔除（净值恒 1、年化 0、回撤 0），IRR 也为 0；
2. 分位 ≤5 时真的会用弹药买（n_buy>0、平均股票仓>0）；
3. 每周买比每月买成交次数多（执行频率是真实生效的参数）。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load():
    spec = importlib.util.spec_from_file_location(
        "flex_ammo_monthly", SCRIPTS / "flex_ammo_monthly_backtest.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


fm = _load()


def _toy(weeks: int = 30, pct: float = 5.0):
    grid = pd.date_range("2020-01-03", periods=weeks, freq="W-FRI")
    cs = {"X": pd.Series(pct, index=grid)}
    cl = {"X": pd.Series(np.linspace(1000.0, 1100.0, weeks), index=grid)}
    zero = pd.Series(0.0, index=grid.to_period("W"))
    return cs, cl, grid, zero


def test_twr_excludes_monthly_external_cash_and_irr_is_zero():
    cs, cl, grid, zero = _toy(pct=100.0)
    r = fm.run_flex_monthly(cs, cl, grid, zero, zero, unit=0.01, monthly_add=0.003)
    months = len({(d.year, d.month) for d in grid})
    assert r["add_total"] == r["add_total"]  # finite
    assert abs(r["add_total"] - months * 0.003 * 100.0) < 1e-6
    assert abs(r["end"] - (100.0 + r["add_total"])) < 1e-6
    # 收益为零 + 没有买股票 → TWR 年化与回撤都必须为 0（新钱不是收益）
    assert abs(r["cagr"]) < 1e-9
    assert abs(r["mdd"]) < 1e-9
    assert abs(r["irr"]) < 1e-6
    assert r["eq_avg"] == 0.0 and r["n_buy"] == 0


def test_low_percentile_uses_ammo_and_high_does_not():
    cs, cl, grid, zero = _toy(pct=5.0)
    lo = fm.run_flex_monthly(cs, cl, grid, zero, zero, unit=0.01, monthly_add=0.0)
    assert lo["n_buy"] > 0
    assert lo["eq_avg"] > 0.0 and lo["eq_max"] > 0.0
    cs, cl, grid, zero = _toy(pct=50.0)
    hi = fm.run_flex_monthly(cs, cl, grid, zero, zero, unit=0.01, monthly_add=0.0)
    assert hi["n_buy"] == 0 and hi["eq_avg"] == 0.0


def test_weekly_cadence_buys_more_often_than_monthly():
    cs, cl, grid, zero = _toy(pct=5.0)
    m = fm.run_flex_monthly(cs, cl, grid, zero, zero, unit=0.01, cadence="M")
    w = fm.run_flex_monthly(cs, cl, grid, zero, zero, unit=0.01, cadence="W")
    assert m["n_buy"] > 0 and w["n_buy"] > m["n_buy"]
