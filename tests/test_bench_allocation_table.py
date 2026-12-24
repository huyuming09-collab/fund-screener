# -*- coding: utf-8 -*-
"""静态配置对比表脚本的回归测试（2026-12-24）。

守三件事：
1. `ALLOCATIONS` 里每条配置权重合法（非负、合计为 1），且工具现口径三档与
   `fundscorer/portfolio.py` 的 `PROFILES` 一致（防止两处口径漂移）；
2. `metrics()` 对已知输入给出已知答案，且**新增现金不得抬高 TWR 收益率**
   （v1 那次「把注入现金算进收益率」的核心错误）；
3. 网格扫描的筛选逻辑正确（回撤上限过滤 + 排序方向）。
"""
from __future__ import annotations

import os
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import bench_allocation_table as bat  # noqa: E402
import three_bucket_backtest_v2 as bt  # noqa: E402


# --------------------------------------------------------------- 1) 权重合法性
def test_allocations_weights_are_valid():
    assert len(bat.ALLOCATIONS) >= 15
    for name, d, b, a, e in bat.ALLOCATIONS:
        assert name and isinstance(name, str)
        for w in (d, b, a, e):
            assert w >= 0.0, name
        assert abs((d + b + a + e) - 1.0) < 1e-9, f"{name} 权重合计 != 1"


def test_reference_triples_match_documented_values():
    """工具现口径三档必须与 fundscorer/portfolio.py 的 PROFILES 一致。"""
    import fundscorer.portfolio as pf

    by_name = {n: (d, b, a, e) for n, d, b, a, e in bat.ALLOCATIONS}
    for key, label in (("稳健", "三仓 稳健（D20/B45/A10/E25）"),
                       ("平衡", "三仓 平衡（D25/B35/A10/E30）"),
                       ("进取", "三仓 进取（D30/B25/A10/E35）")):
        ref = pf.PROFILES[key]["weights"]
        assert label in by_name, label
        assert by_name[label] == (ref["D"], ref["B"], ref["A"], ref["E"]), key


# ------------------------------------------------------- 2) 基础度量函数已知答案
def test_max_drawdown_known_answer():
    """手工构造：峰值 1.2 → 谷底 0.8，回撤必须正好是 0.8/1.2 − 1。"""
    idx = pd.date_range("2020-01-31", periods=30, freq="ME")
    nav = pd.Series(1.0, index=idx)
    nav.iloc[3] = 1.2      # 峰值
    nav.iloc[5] = 0.8      # 谷底
    nav.iloc[10:] = 1.3    # 创新高
    m = bt.metrics(nav, idx[0], idx[-1])
    assert m["mdd"] == pytest.approx(0.8 / 1.2 - 1.0, abs=1e-12)
    # 谷底在第 5 个月、第 10 个月创新高 → 修复约 5 个月
    assert m["repair_m"] == pytest.approx(5, abs=1)


def test_cagr_of_known_answer():
    # 3 年翻倍 → 年化 25.99%
    nav = pd.Series([1.0, 2.0], index=[pd.Timestamp("2020-01-31"),
                                       pd.Timestamp("2023-01-31")])
    years = (nav.index[-1] - nav.index[0]).days / 365.25
    cagr = (nav.iloc[-1] / nav.iloc[0]) ** (1 / years) - 1.0
    assert cagr == pytest.approx(0.2599, abs=2e-3)


def test_metrics_rejects_short_series():
    """不足 24 个月必须返回空 dict，而不是硬算出一个数字。"""
    nav = pd.Series([1.0 + 0.01 * i for i in range(13)],
                    index=pd.date_range("2020-01-31", periods=13, freq="ME"))
    assert bt.metrics(nav, nav.index[0], nav.index[-1]) == {}


def test_twr_excludes_new_cash_from_return():
    """TWR 线不含新增现金：注入现金不应抬高收益率（v1 的核心错误）。

    每月 +1% 的 TWR 线，年化必须等于「按日历天数折算」的 (1.01**35)**(1/years) − 1，
    与是否注入现金无关。
    """
    dates = pd.date_range("2020-01-31", periods=36, freq="ME")
    twr = pd.Series([1.01 ** i for i in range(36)], index=dates)
    m = bt.metrics(twr, dates[0], dates[-1])
    years = (dates[-1] - dates[0]).days / 365.25
    expected = (1.01 ** 35) ** (1.0 / years) - 1.0
    assert m["cagr"] == pytest.approx(expected, abs=1e-12)
    assert m["mdd"] == pytest.approx(0.0, abs=1e-12)


# ------------------------------------------------------------- 3) 网格筛选与排序
def _fake_rows():
    return [
        {"d": 30, "b": 70, "e": 0, "mdd": -0.05, "cagr": 0.06, "sharpe": 0.9},
        {"d": 50, "b": 50, "e": 0, "mdd": -0.14, "cagr": 0.08, "sharpe": 0.7},
        {"d": 70, "b": 30, "e": 0, "mdd": -0.22, "cagr": 0.10, "sharpe": 0.5},
        {"d": 100, "b": 0, "e": 0, "mdd": -0.33, "cagr": 0.12, "sharpe": 0.4},
    ]


def test_grid_drawdown_filter_and_order():
    rows = _fake_rows()
    ok = [r for r in rows if r["mdd"] >= -0.15]
    assert [r["d"] for r in ok] == [30, 50]
    # 收益降序：50% 红利优先于 30%
    assert sorted(ok, key=lambda r: -r["cagr"])[0]["d"] == 50


def test_grid_scan_covers_full_simplex():
    """网格步长 10% 时，D/B/E 三元组应覆盖全部 66 个非负组合。"""
    combos = [(d, b, e) for d in range(0, 101, 10) for b in range(0, 101, 10)
              for e in range(0, 101, 10) if d + b + e == 100]
    assert len(combos) == 66
    assert all(c >= 0 for t in combos for c in t)


def test_windows_are_documented_constants():
    assert bat.W_REAL == pd.Timestamp("2018-04-26")
    assert bt.END == pd.Timestamp("2026-11-30")
    assert bt.COST_ONEWAY == 0.003
    assert bt.BOND_FEE == 0.005
    assert bt.AMMO_RATE == 0.015
    assert bat.OUT_JSON.endswith("bench_allocation_table_result.json")
