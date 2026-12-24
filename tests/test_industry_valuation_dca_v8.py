# -*- coding: utf-8 -*-
"""v8 长历史回测的三个口径修复的回归测试（2026-12-25）。

1. 全收益代理必须从真实起点截断 close——伪造回填段与真实段接缝处有一个 0，
   直接 cumprod 会先变 0 再 +inf；
2. 分桶后续收益用「比值 − 1」，不是把比值当收益；
3. 等权持有基准必须与网格对齐的周频 close，而不是元组 x[6] 的日频 close。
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


def _load(name: str, fname: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / fname)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


v8 = _load("iv_dca_v8", "industry_valuation_dca_v8.py")
v7 = _load("iv_dca_v7", "industry_valuation_dca_v7.py")


def test_prepare_tr_cuts_fabricated_lead_with_zero_seam():
    # 伪造回填段 2005-2011（1000 点），接缝 2012-12-07 有一个 0，之后才是真实行情
    fake_idx = pd.date_range("2005-01-03", "2011-12-30", freq="B")
    close = pd.Series(1000.0, index=fake_idx)
    real_idx = pd.bdate_range("2012-12-10", "2014-12-31")
    real = pd.Series(980.0 * (1.0004 ** np.arange(len(real_idx))), index=real_idx)
    seam = pd.Series({pd.Timestamp("2012-12-07"): 0.0})
    close = pd.concat([close, seam, real]).sort_index()
    pe = pd.Series(15.0, index=pd.bdate_range("2012-12-07", "2014-12-31"))
    clean = [("H30031", "测试", "行业", "周期", pe, pd.Series(dtype=float), close)]
    grid = pd.date_range("2013-01-04", "2014-12-26", freq="W-FRI")

    # 不截断直接算：序列被 0 与 +inf 污染
    raw = v8.sit.build_tri(close, None, 0.02)
    assert not np.isfinite(raw.values).all()

    cs, cl, dl = v8.prepare(clean, grid, "tr")
    s = cl["H30031"]
    assert np.isfinite(s).all()
    # 两年：价格年涨约 10.6% + 股息 2%，全收益应落在这个量级
    ratio = s.iloc[-1] / s.iloc[0]
    assert 1.15 < ratio < 1.40


def test_forward_buckets_uses_return_not_ratio():
    weeks = 60
    grid = pd.date_range("2013-01-04", periods=weeks, freq="W-FRI")
    cl_x = pd.Series(100.0 * (1.2 ** (np.arange(weeks) / 52.0)), index=grid)
    cs_x = pd.Series(4.0, index=grid)
    clean = [("X", "X", "行业", "周期", None, None, pd.Series(1.0, index=grid))]
    out = v8.forward_buckets(clean, grid, {"X": cs_x}, {"X": cl_x}, horizons=(52,))
    got = out[52]["≤5"]["mean"]
    # 每个 52 周窗口年化都是 20%；若把比值当收益会得到 120%
    assert abs(got - 0.20) < 1e-9


def test_summarize_uses_grid_aligned_close_for_hold_bench():
    n = 20
    grid = pd.date_range("2020-01-03", periods=n, freq="W-FRI")
    # uni 元组里放日频 close（旧代码误用）；网格对齐的周频 close 另给
    daily = pd.Series(np.linspace(1.0, 2.0, n * 5), index=pd.date_range("2020-01-01", periods=n * 5, freq="B"))
    weekly = pd.Series(np.linspace(1.0, 1.5, n), index=grid)
    uni = [("X", "X", "行业", "周期", None, None, daily)]
    cs = {"X": pd.Series(20.0, index=grid)}
    bm = pd.Series(0.0, index=pd.period_range(grid[0], grid[-1], freq="M"))
    r = v7.run(uni, cs, {"X": weekly}, grid, bm, buy_tiers=[(30, 1.0)], sell_tiers=[(70, 0.7)], N=2)
    d = v7.summarize(uni, r, bm, grid, close_at={"X": weekly})
    ref = v7.v2.bench_same_flows_hold(uni, {"X": weekly}, r["flows"], grid)
    assert d["hold_irr"] == ref["irr"]
    # 若用了日频元组，持仓基数完全不同
    wrong = v7.v2.bench_same_flows_hold(uni, {"X": daily}, r["flows"], grid)
    assert abs(ref["irr"] - wrong["irr"]) > 1e-4
