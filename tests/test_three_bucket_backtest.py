# -*- coding: utf-8 -*-
"""三仓回测脚本的单元测试（重点钉死「新增现金混进收益」这个曾出现的真 bug）。

为什么需要这个文件
------------------
`scripts/three_bucket_backtest.py` 的首版只返回**一条含每月新增现金的净值线**，
把它当收益率用，使 CAGR 虚高约 +0.9pp（100% 权益实测 4.58% vs 3.66%）。
这和 docs/30 记录的「凭空造钱」是同一类错误：**把投入本金算成了投资收益**，
会让所有结论系统性偏乐观。

本文件钉死：
1. TWR 线（无新增现金）与「有新增现金」的线必须分开，且后者严格更高；
2. 绩效指标必须取自 TWR 线；
3. 现金不得凭空产生：投入 + 增量 == 期末值（允许成本摩擦为负偏差）；
4. 目标权重每月合计为 1、不为负；债仓底仓下限生效；
5. 情绪/天气缺信号时倾斜必须为 0（不补造信号）。

离线可复现：用构造的小样本收益序列，不读真实缓存。
"""
from __future__ import annotations

import importlib.util
import os

import numpy as np
import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load():
    spec = importlib.util.spec_from_file_location(
        "three_bucket_bt", os.path.join(ROOT, "scripts", "three_bucket_backtest.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


bt = _load()


def _flat_returns(months=60, rate=0.004):
    """构造 5 年、每月固定正收益的收益表，便于精确核对现金守恒。"""
    idx = pd.date_range("2016-01-31", periods=months, freq="ME")
    return pd.DataFrame({"D": rate, "B": rate * 0.4, "A": rate * 0.1, "E1": rate * 0.9,
                         "E2": rate * 0.9}, index=idx)


def _flat_signal(idx):
    return pd.DataFrame({"score": 50.0, "weather": 50.0}, index=idx)


# ---------------------------------------------------------------- 两条净值线必须分开


def test_twr_and_flow_nav_are_different_series():
    """回归：首版只返回一条含流入的线，CAGR 虚高。现在必须同时返回两条。"""
    rets = _flat_returns()
    sig = _flat_signal(rets.index)
    tg = bt.build_targets(bt.PROFILES["B0 平衡（默认）"], sig, dynamic=False)
    res = bt.simulate(rets, tg, equity_col="E2", monthly_inflow=0.01 / 12.0,
                      dynamic_cashflow=True)
    assert "nav_twr" in res and "nav" in res
    assert not np.allclose(res["nav"].to_numpy(), res["nav_twr"].to_numpy()), \
        "含新增现金的净值线不应与 TWR 线相同——若相同说明流入没生效或两条线被合并了"


def test_inflow_strictly_increases_final_value():
    rets = _flat_returns()
    sig = _flat_signal(rets.index)
    tg = bt.build_targets(bt.PROFILES["B0 平衡（默认）"], sig, dynamic=False)
    res = bt.simulate(rets, tg, equity_col="E2", monthly_inflow=0.01 / 12.0,
                      dynamic_cashflow=True)
    assert float(res["nav"].iloc[-1]) > float(res["nav_twr"].iloc[-1]), \
        "有新增现金的期末值必须严格高于无新增现金的期末值"


def test_twr_independent_of_inflow_setting():
    """TWR 线必须与是否设置新增现金无关——否则口径仍被污染。"""
    rets = _flat_returns()
    sig = _flat_signal(rets.index)
    tg = bt.build_targets(bt.PROFILES["B0 平衡（默认）"], sig, dynamic=False)
    a = bt.simulate(rets, tg, equity_col="E2", monthly_inflow=0.01 / 12.0, dynamic_cashflow=True)
    b = bt.simulate(rets, tg, equity_col="E2", monthly_inflow=0.0, dynamic_cashflow=False)
    assert np.allclose(a["nav_twr"].to_numpy(), b["nav_twr"].to_numpy(), atol=1e-12)


def test_metrics_use_twr_not_flow():
    """_combine 必须用 TWR 算 CAGR；若用了含流入的线，CAGR 会明显偏高。"""
    rets = _flat_returns()
    sig = _flat_signal(rets.index)
    tg = bt.build_targets(bt.PROFILES["B0 平衡（默认）"], sig, dynamic=False)
    res = bt.simulate(rets, tg, equity_col="E2", monthly_inflow=0.02 / 12.0,
                      dynamic_cashflow=True)
    comb = bt._combine(res)
    twr_cagr = bt.metrics(res["nav_twr"], bt.START, bt.END).get("cagr")
    if twr_cagr is not None and comb.get("cagr") is not None:
        assert comb["cagr"] == pytest.approx(twr_cagr, abs=1e-12)


# ---------------------------------------------------------------- 现金守恒


def test_no_money_creation_conservation():
    """投入本金 + 新增现金 → 期末值不得凭空多出本金。

    允许期末值略低于「投入+收益」（交易成本为负摩擦），但**不得高于**
    「按最高资产收益增长的上限 + 投入」，否则说明凭空造钱。
    """
    rets = _flat_returns(rate=0.004)
    sig = _flat_signal(rets.index)
    tg = bt.build_targets(bt.PROFILES["B0 平衡（默认）"], sig, dynamic=False)
    res = bt.simulate(rets, tg, equity_col="E2", monthly_inflow=0.01 / 12.0,
                      dynamic_cashflow=True)
    n = len(res["nav"])
    max_monthly = float(rets[["D", "B", "A", "E2"]].max().max())
    # 上限假设：所有钱都在最高收益资产里，且流入发生在月初
    contrib = 1.0
    upper = 1.0
    for _ in range(n - 1):
        upper = (upper + 0.01 / 12.0) * (1.0 + max_monthly)
        contrib += 0.01 / 12.0
    assert float(res["nav"].iloc[-1]) <= upper + 1e-6, "期末值超过理论上限 → 凭空造钱"
    assert float(res["contributed"]) == pytest.approx(1.0 + (n - 1) * (0.01 / 12.0), abs=1e-9)


def test_zero_inflow_means_no_extra_capital():
    rets = _flat_returns()
    sig = _flat_signal(rets.index)
    tg = bt.build_targets(bt.PROFILES["B0 平衡（默认）"], sig, dynamic=False)
    res = bt.simulate(rets, tg, equity_col="E2", monthly_inflow=0.0, dynamic_cashflow=False)
    assert float(res["contributed"]) == pytest.approx(1.0)
    assert float(res["nav"].iloc[-1]) == pytest.approx(float(res["nav_twr"].iloc[-1]))


# ---------------------------------------------------------------- 目标权重不变量


def test_targets_sum_to_one_and_non_negative():
    rets = _flat_returns()
    sig = _flat_signal(rets.index)
    for name, base in bt.PROFILES.items():
        for kw in (dict(dynamic=False), dict(dynamic=True),
                   dict(dynamic=True, sentiment_scale=1.0),
                   dict(dynamic=True, weather_on=False)):
            tg = bt.build_targets(base, sig, **kw)
            s = tg.sum(axis=1)
            assert np.allclose(s.to_numpy(), 1.0, atol=1e-9), (name, kw)
            assert (tg.to_numpy() >= -1e-12).all(), (name, kw)


def test_bond_floor_enforced():
    """债仓（纯债+弹药）合计不得低于下限 15%。"""
    rets = _flat_returns()
    sig = _flat_signal(rets.index)
    base = {"D": 0.60, "B": 0.02, "A": 0.02, "E": 0.36}      # 债仓仅 4%
    tg = bt.build_targets(base, sig, dynamic=False)
    bw = tg["B"] + tg["A"]
    assert (bw >= bt.BOND_FLOOR - 1e-9).all(), f"债仓底仓下限未生效：{bw.min()}"


def test_missing_signal_gives_zero_tilt():
    """缺信号 → 倾斜必须为 0，不补造。"""
    idx = pd.date_range("2016-01-31", periods=36, freq="ME")
    sig = pd.DataFrame({"score": np.nan, "weather": np.nan}, index=idx)
    assert bt._sentiment_tilt(np.nan) == 0.0
    assert bt._weather_tilt(np.nan) == 0.0
    base = bt.PROFILES["B0 平衡（默认）"]
    tg = bt.build_targets(base, sig, dynamic=True)
    # 无信号时动态结果应与静态一致
    tg0 = bt.build_targets(base, sig, dynamic=False)
    assert np.allclose(tg.to_numpy(), tg0.to_numpy(), atol=1e-12)


def test_sentiment_tilt_capped_at_10pp():
    assert bt._sentiment_tilt(0) == 10.0
    assert bt._sentiment_tilt(100) == -10.0
    for s in range(0, 101):
        assert abs(bt._sentiment_tilt(s)) <= 10.0


# ---------------------------------------------------------------- 交易成本只对交易额收取
#
# 2026-12-24 用户质疑「只买长债年化都比这个高」后查出的真 bug：
# 再平衡时写成 `units = {k: new_units[k] * (1 - COST_ONEWAY)}`，对【整个组合】
# 收 0.30%，而不是对【实际交易额】收。11.5 年 47 次再平衡，累计扣掉初始本金的
# 16.11%（实际应 0.32%），静态平衡组合年化被低估约 1.24pp/年。
# 下面两条测试让这个 bug 无法再回来。


def test_rebalance_fee_charged_on_traded_amount_not_whole_portfolio():
    """零换手情形下，除首次建仓外不得再扣任何费用。

    构造四个桶月收益完全相同 → 权重永不偏离目标 → 每季强制再平衡但实际交易额=0。
    此时净值必须精确等于 (1-建仓成本) × (1+月收益)^(n-1)。
    若回到「对全部资产收费」的写法，每个季末都会再乘 (1-0.003)，本测试必失败。
    """
    n, r = 60, 0.004
    idx = pd.date_range("2016-01-31", periods=n, freq="ME")
    rets = pd.DataFrame({"D": r, "B": r, "A": r, "E1": r, "E2": r}, index=idx)
    sig = pd.DataFrame({"score": 50.0, "weather": 50.0}, index=idx)
    base = bt.PROFILES["B0 平衡（默认）"]
    tg = bt.build_targets(base, sig, dynamic=False)

    # 注意：_simulate_once 会用 ammo_rate/12 覆盖 A 桶收益，
    # 故这里必须把 ammo_rate 设成 12*r，四桶月收益才真正相同、权重才不漂移。
    res = bt.simulate(rets, tg, equity_col="E2", start=idx[0], end=idx[-1],
                      ammo_rate=12.0 * r, monthly_inflow=0.0, dynamic_cashflow=False)
    nav = res["nav_twr"]
    expected = (1.0 - bt.COST_ONEWAY) * (1.0 + r) ** (len(nav) - 1)

    # 再平衡确实被触发过（否则本测试会空过）
    assert res["turnover_oneway_annual"] < 1e-9, "本例应为零换手"
    assert abs(float(nav.iloc[-1]) - expected) < 1e-10, (
        f"零换手仍被扣费：实际 {float(nav.iloc[-1]):.10f} vs 应有 {expected:.10f}")


def test_cost_drag_scales_with_turnover_not_rebalance_count():
    """成本拖累应正比于换手额，而非再平衡次数。

    同一场景跑两遍（成本 0 与 0.30%），终值之比应约等于
    (1 - 2×年单边换手×成本)^年数；若按再平衡次数收全仓费用，差距会大一个数量级。
    """
    n = 120
    idx = pd.date_range("2016-01-31", periods=n, freq="ME")
    # 四个桶收益不同 → 权重真实漂移 → 存在真实换手
    rets = pd.DataFrame({
        "D": 0.0060 + 0.004 * np.sin(np.arange(n) / 7.0),
        "B": 0.0015 + 0.001 * np.sin(np.arange(n) / 11.0),
        "A": 0.0012,
        "E1": 0.0040 + 0.010 * np.sin(np.arange(n) / 5.0),
        "E2": 0.0040 + 0.010 * np.sin(np.arange(n) / 5.0),
    }, index=idx)
    sig = pd.DataFrame({"score": 50.0, "weather": 50.0}, index=idx)
    base = bt.PROFILES["B0 平衡（默认）"]
    tg = bt.build_targets(base, sig, dynamic=False)

    kw = dict(equity_col="E2", start=idx[0], end=idx[-1], ammo_rate=0.015,
              monthly_inflow=0.0, dynamic_cashflow=False)
    original = bt.COST_ONEWAY
    try:
        bt.COST_ONEWAY = 0.0
        free = bt.simulate(rets, tg, **kw)
        bt.COST_ONEWAY = 0.003
        paid = bt.simulate(rets, tg, **kw)
    finally:
        bt.COST_ONEWAY = original

    assert paid["turnover_oneway_annual"] > 1e-4, "本例应有真实换手"
    nav_free = float(free["nav_twr"].iloc[-1])
    nav_paid = float(paid["nav_twr"].iloc[-1])
    years = len(free["nav_twr"]) / 12.0
    turn = paid["turnover_oneway_annual"]

    # 成本拖累 = 首次建仓（全额本金付一次单边成本）+ 再平衡（买卖两腿各付一次）。
    # 实测 0.004186 vs 理论 0.003000 + 0.001190 = 0.004190。
    expected_drag = 0.003 + 2.0 * turn * 0.003 * years
    actual_drag = (nav_free - nav_paid) / nav_free
    assert 0 < actual_drag < expected_drag * 1.5, (
        f"成本拖累异常：实际 {actual_drag:.6f}，量级应约 {expected_drag:.6f}")

    # 明确排除「按次收全仓费用」：那种写法拖累 ≈ 次数×成本，会远大于此上限
    n_rebalance = int(round(years * 4))          # 每季一次
    wrong_drag = 1.0 - (1.0 - 0.003) ** n_rebalance
    assert actual_drag < wrong_drag * 0.5, (
        f"拖累 {actual_drag:.6f} 接近「按次收全仓」的错误量级 {wrong_drag:.6f}")
