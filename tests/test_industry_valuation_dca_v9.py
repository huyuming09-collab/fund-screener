# -*- coding: utf-8 -*-
"""v9 综合回测的组合层控制 / 执行纪律回归测试（2026-12-25）。

覆盖三个曾经写错的语义：
1. 组合层「股票总仓位上限」不能把外部新增资金凭空丢掉（外部资金先入账为现金，再按上限买）；
2. 「每月只执行一次」不能把非交易周的钱留在现金里不投（应累积到下一个交易周一次性投入）；
3. 「关掉卖出」对照必须真的不卖。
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


v9 = _load("iv_dca_v9", "industry_valuation_dca_v9.py")


def _toy(weeks: int = 40, pct: float = 20.0):
    grid = pd.date_range("2020-01-03", periods=weeks, freq="W-FRI")
    rng = np.random.default_rng(7)
    ret = rng.normal(0.001, 0.012, weeks)
    close = pd.Series(1000.0 * np.cumprod(1.0 + ret), index=grid)
    uni = [("X", "测试指数", "行业", "周期", None, None, close)]
    cs = {"X": pd.Series(pct, index=grid)}
    cl = {"X": close}
    bm = pd.Series(0.0, index=pd.period_range(grid[0], grid[-1], freq="M"))
    return uni, cs, cl, grid, bm


def _run(uni, cs, cl, grid, bm, **kw):
    return v9.run_v9(uni, cs, cl, grid, bm,
                     buy_tiers=[(30, 1.0)], sell_tiers=[(70, 0.7)], N=2, **kw)


def test_equity_cap_does_not_drop_external_cash():
    uni, cs, cl, grid, bm = _toy()
    base = _run(uni, cs, cl, grid, bm)
    capped = _run(uni, cs, cl, grid, bm, max_equity_share=0.50, equity_cap_mode="scale")
    # 外部资金一分不能少：上限只改变资产结构（股票 vs 现金），不是没收资金
    assert abs(capped["total_invested"] - base["total_invested"]) < 1e-6
    assert capped["n_capped"] > 0
    # 上限被真正遵守（买入端缩量，不超）
    assert capped["equity_share_max"] <= 0.50 + 1e-6
    # 且上限确实降低了股票占比
    assert capped["equity_share_avg"] < base["equity_share_avg"]


def test_equity_cap_sell_mode_trims_back_to_cap():
    # 稳步上涨 → 股票市值自己涨过上限，sell 模式必须主动减仓把它压回上限
    grid = pd.date_range("2020-01-03", periods=60, freq="W-FRI")
    close = pd.Series(1000.0 * np.cumprod(np.full(60, 1.05)), index=grid)
    uni = [("X", "测试指数", "行业", "周期", None, None, close)]
    cs = {"X": pd.Series(20.0, index=grid)}
    bm = pd.Series(0.0, index=pd.period_range(grid[0], grid[-1], freq="M"))
    capped = _run(uni, cs, {"X": close}, grid, bm, max_equity_share=0.50, equity_cap_mode="sell")
    assert capped["equity_share_max"] <= 0.50 + 1e-6
    assert capped["n_cap_sells"] >= 1


def test_monthly_only_keeps_all_external_money_but_trades_less():
    uni, cs, cl, grid, bm = _toy()
    weekly = _run(uni, cs, cl, grid, bm)
    monthly = _run(uni, cs, cl, grid, bm, monthly_only=True)
    # 非交易周的钱累积到下一个交易周投入，累计投入不应变少
    assert abs(monthly["total_invested"] - weekly["total_invested"]) < 1e-6
    assert monthly["n_buys"] < weekly["n_buys"]
    assert monthly["buy_weeks"] <= len(grid)


def test_fee_deduct_actually_charges_annual_fee():
    # v7/v8 的 fee_annual 只在上报值上乘一次，等于没扣；fee_deduct=True 才真扣
    uni, cs, cl, grid, bm = _toy(weeks=104)
    report_only = _run(uni, cs, cl, grid, bm)
    report_only_high = _run(uni, cs, cl, grid, bm, fee_annual=0.012)
    assert abs(report_only_high["twr"] - report_only["twr"]) < 0.001   # 旧语义：费率几乎无影响
    ded_05 = _run(uni, cs, cl, grid, bm, fee_deduct=True)
    ded_15 = _run(uni, cs, cl, grid, bm, fee_deduct=True, fee_annual=0.0015)
    ded_12 = _run(uni, cs, cl, grid, bm, fee_deduct=True, fee_annual=0.012)
    assert ded_05["twr"] < report_only["twr"] - 0.001
    assert ded_12["end_value"] < ded_05["end_value"] < ded_15["end_value"]
    assert ded_12["twr"] < ded_05["twr"] < ded_15["twr"]


def test_disable_sell_really_disables_sell():
    uni, cs, cl, grid, bm = _toy(pct=20.0)
    # 该构造里价格分位恒定 20，不会触发卖出；改成一个先低后高的分位序列
    p = pd.Series(20.0, index=grid)
    p.iloc[len(grid) // 2:] = 95.0
    cs2 = {"X": p}
    off = _run(uni, cs2, cl, grid, bm, disable_sell=True)
    on = _run(uni, cs2, cl, grid, bm)
    assert off["n_sell_weeks"] == 0
    assert on["n_sell_weeks"] > 0
