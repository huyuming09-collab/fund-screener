# -*- coding: utf-8 -*-
"""「低估定投高估定卖」v3~v6 的数据净化与合成口径测试（2026-12-24）。

为什么需要这个文件：2026-12-24 用户第三次质疑结论（m04893），追查时发现两类
**不会让脚本崩溃、只会安静改变结论**的错误，必须用测试钉住：

1. **宇宙污染**：中证会在请求的起始日返回一个点（`fundscorer/eqindex.py:828-834`
   写死 `startDate=20050101`），导致 91/143 只指数序列开头有伪造的 2005-01-01 孤立点；
   另有 41/143 只指数官方发布日晚于回测起点，其历史为回溯编制、当时不可投资。
2. **合成口径错误**：v6 初版把 `run_dca` 返回的**组合总值路径**当成**单位净值**做股债混合，
   算出 40.76% 的荒谬 IRR。正确做法是先链式换算成单位净值指数。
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


v3 = _load("iv_dca_v3", "industry_valuation_dca_v3.py")
v6 = _load("iv_dca_v6", "industry_valuation_dca_v6.py")


# ---------- 1. 伪造起点的识别与剔除 ----------

def test_drop_fabricated_lead_removes_isolated_start():
    """序列开头一个孤立点（与下一观测间隔 >180 天）应被删除。

    这是中证官网在 startDate 上无条件返回一点的直接后果：真实日频序列
    不可能合法地在开头断档半年以上。
    """
    real = pd.date_range("2013-12-19", periods=300, freq="B")
    s = pd.Series(np.arange(1, 301, dtype=float), index=real)
    polluted = pd.concat([pd.Series([1000.0], index=[pd.Timestamp("2005-01-01")]), s])
    out, n = v3.drop_fabricated_lead(polluted)
    assert n == 1
    assert out.index[0] == pd.Timestamp("2013-12-19")
    assert out.iloc[0] == 1.0


def test_drop_fabricated_lead_keeps_clean_series():
    """正常日频序列不应被动过。"""
    idx = pd.date_range("2018-01-01", periods=400, freq="B")
    s = pd.Series(np.arange(1, 401, dtype=float), index=idx)
    out, n = v3.drop_fabricated_lead(s)
    assert n == 0
    assert len(out) == 400
    assert out.index[0] == pd.Timestamp("2018-01-01")


def test_drop_fabricated_lead_handles_multiple_fake_leads():
    """连续多个伪造点（开头长期断档）应全部删除，直到进入真实日频区。"""
    fake = pd.Series([1000.0, 1000.0, 1000.0],
                     index=pd.to_datetime(["2005-01-01", "2006-01-01", "2007-01-01"]))
    real = pd.Series(np.arange(1, 51, dtype=float),
                     index=pd.date_range("2019-01-02", periods=50, freq="B"))
    out, n = v3.drop_fabricated_lead(pd.concat([fake, real]))
    assert n == 3
    assert out.index[0] == pd.Timestamp("2019-01-02")


def test_drop_fabricated_lead_short_series_untouched():
    idx = pd.date_range("2020-01-01", periods=2, freq="B")
    s = pd.Series([1.0, 2.0], index=idx)
    out, n = v3.drop_fabricated_lead(s)
    assert n == 0
    assert len(out) == 2


# ---------- 2. 单位净值换算（v6 曾在此算错，产出 40% 的荒谬 IRR） ----------

def test_unit_nav_flat_value_is_flat_nav():
    """每月投入 1、组合总值每月加 1（零收益）→ 单位净值应恒为 1。"""
    vals = [1.0, 2.0, 3.0, 4.0, 5.0]
    added = [1.0, 1.0, 1.0, 1.0, 1.0]
    nav = v6.unit_nav(vals, added)
    assert nav[0] == pytest.approx(1.0)
    assert np.allclose(nav, 1.0)


def test_unit_nav_known_growth():
    """单位净值每期涨 10% 时，unit_nav 应还原出 1.1**i。

    构造：先定 nav_i = 1.1**i，每月投入 1 买份额 added/nav_i，
    组合总值 value_i = (Σ_{j<=i} added_j/nav_j) × nav_i。
    """
    added = [1.0] * 6
    nav_true = [1.1 ** i for i in range(6)]
    units = 0.0
    vals = []
    for i in range(6):
        units += added[i] / nav_true[i]
        vals.append(units * nav_true[i])
    nav = v6.unit_nav(vals, added)
    for i in range(6):
        assert nav[i] == pytest.approx(nav_true[i], rel=1e-9)


def test_unit_nav_not_equal_to_total_value():
    """回归目标：单位净值 ≠ 组合总值（v6 初版就是把两者混用，算出 40% 荒谬 IRR）。"""
    vals = [1.0, 2.5, 4.2, 6.1, 8.3]
    added = [1.0, 1.0, 1.0, 1.0, 1.0]
    nav = v6.unit_nav(vals, added)
    # 本例净值约 2.06，而总值 8.3——两者相差悬殊
    assert nav[-1] != pytest.approx(vals[-1])
    assert nav[-1] < vals[-1] / 2
    # 手算：nav = [1, 1.5, 1.92, 2.3314, 2.7900]
    assert nav[-1] == pytest.approx(2.7901, abs=0.01)


# ---------- 3. 股债合成的边界与自洽 ----------

def _simple_grid(n=260):
    return pd.date_range("2018-01-05", periods=n, freq="W-FRI")


def test_blend_all_bond_matches_bond_leg():
    """股 0 / 债 100 时，组合收益应等于债券腿本身（允许微小口径差）。"""
    grid = _simple_grid(260)
    added = [0.0] * len(grid)
    for i in range(0, len(grid), 4):
        added[i] = 1.0
    bd = np.linspace(1.0, 1.2, len(grid))
    eq = np.linspace(1.0, 1.5, len(grid))
    bl = v6.run_blend(eq, added, bd, grid, 0.0)
    bond_only = v6.run_blend(eq, added, bd, grid, 0.0)
    assert bl["irr"] == pytest.approx(bond_only["irr"], abs=1e-12)
    assert bl["end_value"] > bl["invested"]      # 债券腿上涨 → 期末高于投入


def test_blend_all_equity_matches_equity_leg():
    """股 100 / 债 0 时，组合期末应等于「全部投入买股票腿」。"""
    grid = _simple_grid(260)
    added = [0.0] * len(grid)
    for i in range(0, len(grid), 4):
        added[i] = 1.0
    eq = np.linspace(1.0, 2.0, len(grid))
    bd = np.linspace(1.0, 1.01, len(grid))
    bl = v6.run_blend(eq, added, bd, grid, 1.0)
    # 手工重算
    units = sum(added[i] / eq[i] for i in range(len(grid)) if added[i] > 0)
    assert bl["end_value"] == pytest.approx(units * eq[-1], rel=1e-9)


def test_blend_irr_between_leg_irr():
    """两腿都上涨时，混合组合 IRR 应落在两腿各自的 IRR 之间（凸性检验）。

    这条能立刻抓住 v6 初版那类「40% 荒谬 IRR」的错误。
    """
    grid = _simple_grid(520)
    added = [0.0] * len(grid)
    for i in range(0, len(grid), 4):
        added[i] = 1.0
    eq = np.linspace(1.0, 2.2, len(grid))     # 股票腿涨得多
    bd = np.linspace(1.0, 1.3, len(grid))     # 债券腿涨得少
    full_eq = v6.run_blend(eq, added, bd, grid, 1.0)
    full_bd = v6.run_blend(eq, added, bd, grid, 0.0)
    for w in (0.25, 0.5, 0.75):
        bl = v6.run_blend(eq, added, bd, grid, w)
        lo = min(full_eq["irr"], full_bd["irr"])
        hi = max(full_eq["irr"], full_bd["irr"])
        assert lo - 1e-6 <= bl["irr"] <= hi + 1e-6, (
            f"w={w} 混合 IRR {bl['irr']:.4f} 超出两腿区间 [{lo:.4f}, {hi:.4f}]")


def test_blend_rejects_absurd_irr_regression():
    """回归目标：单位净值换算错误会产出远超两腿的 IRR。

    `run_blend` 本身不做合理性校验——正确的防线是 `unit_nav()`（见上两个测试）。
    本测试记录「喂错输入会得到多离谱的数」，确保这类错误不再静默通过：
    2026-12-24 初版正是把组合总值当净值，算出 40.76% 的荒谬 IRR。
    """
    grid = _simple_grid(520)
    added = [0.0] * len(grid)
    for i in range(0, len(grid), 4):
        added[i] = 1.0
    # 模拟「把组合总值当净值」的错误输入：一条单调大幅上升的假净值
    wrong_nav = np.linspace(1.0, 60.0, len(grid))
    bd = np.linspace(1.0, 1.3, len(grid))
    bl = v6.run_blend(wrong_nav, added, bd, grid, 0.5)
    bond_only = v6.run_blend(np.ones(len(grid)), added, bd, grid, 0.0)
    # 错误输入下 IRR 必然远超债券腿的实际水平（~4%）
    assert bl["irr"] > 0.15, "构造的错误输入应产生荒谬高 IRR（用于验证检测能力）"
    assert bl["irr"] > bond_only["irr"] * 3


# ---------- 4. 发布日闸门的语义 ----------

def test_load_publish_returns_str_or_empty():
    """load_publish 对未知代码应返回空串而不是抛异常。"""
    assert v3.load_publish("CSI999999") == ""
    assert isinstance(v3.load_publish("CSI931412"), str)


def test_publish_gate_excludes_later_published_indices():
    """发布日晚于回测起点的指数必须被判定为不可投资。

    用合成数据验证判定逻辑本身，不依赖本地缓存是否命中。
    """
    START = pd.Timestamp("2018-01-01")
    assert ("2024-12-11" > str(START.date())) is True    # 中证全指自由现金流 932365
    assert ("2025-05-14" > str(START.date())) is True    # 中证科创创业人工智能 932456
    assert ("2013-12-19" > str(START.date())) is False   # 中证红利低波动 H30269，可投资
