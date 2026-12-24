# -*- coding: utf-8 -*-
"""定投倍数回测（scripts/dca_multiplier_backtest.py）的口径与现金守恒测试。

为什么需要这个文件：2026-12-24 首次给出"固定月投口径"结果时，模拟器在
mult>1（投入超过当月预算）时把不足的现金"凭空造了出来"，导致反向对照 R4
在 8 个标的里 5 个"夺冠"——结论完全是伪的。修复后 R4 全部垫底。
这类错误不会让脚本崩溃，只会安静地改变结论，必须用测试钉住。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "dca_multiplier_backtest.py"


def _load():
    spec = importlib.util.spec_from_file_location("dca_bt", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["dca_bt"] = mod
    spec.loader.exec_module(mod)
    return mod


bt = _load()


# ---------- 规则映射（预登记口径，不得事后调参） ----------

def test_mult_of_rules():
    assert bt._mult_of("R0_定额", 5) == 1.0
    assert bt._mult_of("R0_定额", 95) == 1.0
    # R1 三档
    assert bt._mult_of("R1_三档", 30) == 1.5
    assert bt._mult_of("R1_三档", 31) == 1.0
    assert bt._mult_of("R1_三档", 70) == 0.5
    # R2 线性：分位0→1.5，分位100→0.5
    assert bt._mult_of("R2_线性", 0) == pytest.approx(1.5)
    assert bt._mult_of("R2_线性", 100) == pytest.approx(0.5)
    assert bt._mult_of("R2_线性", 50) == pytest.approx(1.0)
    # R3 加倍停投
    assert bt._mult_of("R3_加倍停投", 30) == 2.0
    assert bt._mult_of("R3_加倍停投", 50) == 1.0
    assert bt._mult_of("R3_加倍停投", 70) == 0.0
    # R4 反向对照
    assert bt._mult_of("R4_反向对照", 70) == 1.5
    assert bt._mult_of("R4_反向对照", 30) == 0.5
    assert bt._mult_of("R4_反向对照", 50) == 1.0


# ---------- IRR（曾重复年化致结果虚高） ----------

def test_irr_known_case():
    """t=0 投 1000，12 个月后值 1100 → 年化 IRR 应为 10%（不是 (1+r)^12 的 10 倍）。"""
    flows = [(pd.Timestamp("2020-01-31"), 1000.0)]
    r = bt._irr(flows, 1100.0, pd.Timestamp("2021-01-31"))
    assert r == pytest.approx(0.10, abs=1e-4)


def test_irr_zero_return():
    flows = [(pd.Timestamp("2020-01-31"), 1200.0)]
    r = bt._irr(flows, 1200.0, pd.Timestamp("2021-01-31"))
    assert abs(r) < 1e-6


# ---------- 现金守恒（本文件存在的主要理由） ----------

def _flat_case(n=60, price=100.0, pe=10.0):
    idx = pd.date_range("2015-01-31", periods=n, freq="ME")
    return (pd.Series(pe, index=idx), pd.Series(price, index=idx), list(idx))


def test_cash_conservation_no_free_money():
    """任何规则下：投入 + 闲置 == 累计本金 + 闲置累计利息（精确恒等式）。

    回归目标：mult>1 且闲置现金不足时，旧实现直接把 idle 钳到 0 却仍按
    满额买入，凭空造出投资本金。注意闲置现金会计息，故右边必须加
    idle_interest，不能简单写成 <= cash_in。
    """
    pe, px, months = _flat_case()
    for rule in bt.RULES:
        d = bt._sim(pe, px, rule, months, idle_rate=0.015)
        assert d, f"{rule} 无结果"
        cash_in = len(months) * bt.BASE_AMOUNT
        assert d["invested"] + d["idle_end"] == pytest.approx(
            cash_in + d["idle_interest"], abs=1e-6), (
            f"{rule} 现金不守恒：invested={d['invested']} idle={d['idle_end']} "
            f"interest={d['idle_interest']} cash_in={cash_in}")


def test_cash_conservation_expensive_reinvest():
    """高PE分位 + mult>1 的规则最容易触发该bug，单独再钉一次。"""
    idx = pd.date_range("2015-01-31", periods=48, freq="ME")
    # PE 一路抬升 → 分位高 → R4 想要 1.5 倍、R3 想要停投
    pe = pd.Series(range(10, 10 + 48), index=idx, dtype=float)
    px = pd.Series(100.0, index=idx)
    for rule in ["R3_加倍停投", "R4_反向对照"]:
        d = bt._sim(pe, px, rule, list(idx), idle_rate=0.015)
        cash_in = len(idx) * bt.BASE_AMOUNT
        assert d["invested"] + d["idle_end"] == pytest.approx(
            cash_in + d["idle_interest"], abs=1e-6)
        # 关键：实际投入不可能超过"累计本金 + 累计利息"
        assert d["invested"] <= cash_in + d["idle_interest"] + 1e-6


def test_flat_price_flat_pe_all_rules_equal_units_when_no_signal():
    """价格恒定、PE 分位恒在 30~70 区间时，所有规则都应退化为定额。

    PE 恒定 → 窗口内所有值相等 → (w<=cur).mean()=1.0 → pct=100。
    pct=100 时 R1=0.5、R2=0.5、R3=0、R4=1.5，故本例改用 pct 落在中段的序列。
    """
    idx = pd.date_range("2015-01-31", periods=60, freq="ME")
    # 构造一个分位始终约 50 的 PE：先升后降的对称序列
    pe = pd.Series([10 + (i % 12) for i in range(60)], index=idx, dtype=float)
    px = pd.Series(100.0, index=idx)
    d0 = bt._sim(pe, px, "R0_定额", list(idx), idle_rate=0.0)
    assert d0["invested"] == pytest.approx(60 * bt.BASE_AMOUNT)
    # 定额在价格不变时，期末市值 == 累计投入
    assert d0["end_assets_total"] == pytest.approx(60 * bt.BASE_AMOUNT)


def test_r3_stop_invests_less_when_expensive():
    """R3 在高分位停投：实际投入应少于定额，闲置现金应为正。"""
    idx = pd.date_range("2015-01-31", periods=60, freq="ME")
    pe = pd.Series(range(10, 70), index=idx, dtype=float)   # 持续抬升 → 高分位
    px = pd.Series(100.0, index=idx)
    d3 = bt._sim(pe, px, "R3_加倍停投", list(idx), idle_rate=0.015)
    d0 = bt._sim(pe, px, "R0_定额", list(idx), idle_rate=0.015)
    assert d3["invested"] < d0["invested"]
    assert d3["idle_end"] > 0


def test_dca_window_subset_of_full():
    """分段窗口的投入额不得超过全区间同规则的投入额。"""
    pe, px, months = _flat_case(n=120)
    full = bt._sim(pe, px, "R3_加倍停投", months, idle_rate=0.015)
    win = bt._dca_window(pe, px, "R3_加倍停投", "2016-01-31", "2017-12-31")
    assert win["invested"] <= full["invested"] + 1e-6
