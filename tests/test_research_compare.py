# -*- coding: utf-8 -*-
"""对照脚本（经典组合 / 自由现金流）的小样本回归。"""
import sys
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))


def test_sim_static_weekly_equals_rebalanced_compounding():
    import classic_portfolio_compare as cpc
    idx = pd.date_range("2020-01-03", periods=10, freq="W-FRI")
    Pa = np.linspace(1.0, 1.3, 10); Pb = np.linspace(1.0, 0.95, 10)
    P = pd.DataFrame({"a": Pa, "b": Pb}, index=idx)
    nav = cpc.sim_static({"a": 0.5, "b": 0.5}, P, rebal="weekly")
    assert nav[0] == 1.0
    exp = np.prod([0.5 * (Pa[i] / Pa[i - 1]) + 0.5 * (Pb[i] / Pb[i - 1]) for i in range(1, 10)])
    assert abs(nav[-1] - exp) < 1e-12


def test_sim_static_monthly_defers_rebalance_until_month_start():
    import classic_portfolio_compare as cpc
    idx = pd.date_range("2020-01-03", periods=6, freq="W-FRI")  # 全在 1 月
    P = pd.DataFrame({"a": np.linspace(1, 1.5, 6), "b": np.linspace(1, 0.9, 6)}, index=idx)
    nav_m = cpc.sim_static({"a": 0.5, "b": 0.5}, P, rebal="monthly")
    nav_h = cpc.sim_static({"a": 0.5, "b": 0.5}, P, rebal="none")
    assert abs(nav_m[1] - nav_h[1]) < 1e-12  # i=1 仍是首次再平衡
    ra = P["a"].values; rb = P["b"].values
    exp = nav_h[1] * (0.5 * (ra[5] / ra[1]) + 0.5 * (rb[5] / rb[1]))  # 买入持有到月末
    assert abs(nav_m[-1] - exp) < 1e-12
    assert not np.allclose(nav_m, nav_h)


def test_classic_metrics_basic_properties():
    import classic_portfolio_compare as cpc
    cpc.grid = pd.date_range("2020-01-03", periods=105, freq="W-FRI")
    nav = 1.0 * (1.0 + 0.001) ** np.arange(len(cpc.grid))
    m = cpc.metrics(nav)
    assert abs(m["cagr"] - (nav[-1] ** (52.0 / len(nav)) - 1.0)) < 1e-12
    assert m["mdd"] == 0.0
    nav2 = nav.copy(); nav2[50] = nav[49] * 0.9
    assert abs(cpc.metrics(nav2)["mdd"] + 0.1) < 1e-9


def test_fcf_metrics_cagr_and_mdd():
    import fcf_index_compare as fci
    idx = pd.date_range("2021-01-01", periods=261, freq="B")
    s = pd.Series(np.linspace(100, 150, 261), index=idx)
    m = fci.metrics(s)
    assert abs(m["cagr"] - ((150 / 100) ** (365.25 / (idx[-1] - idx[0]).days) - 1)) < 1e-3
    assert m["mdd"] == 0.0
    assert m["vol"] > 0
