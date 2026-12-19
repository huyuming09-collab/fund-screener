# -*- coding: utf-8 -*-
"""动态资产配置研究回测（研究脚本，不接入周更/生产）。

先看 docs/23 预登记规则，再看本脚本结果。所有数据读本地缓存；不联网。
动态样本：2015-05 至 2026-11（2015-04 末第一次完整信号）。
基准成本：单边 0.30%；压力 0.60%。债券指数扣 0.50%/年的费用假设。
M1-M2 月度值统一滞后到下个月 15 日可见；不滞后版本只作为“前视虚高”诊断。

用法：
  .venv/bin/python scripts/alloc_backtest.py
  .venv/bin/python scripts/alloc_backtest.py --json docs/alloc_backtest_result.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "data", "cache")
sys.path.insert(0, ROOT)

import fundscorer.market as mk  # noqa: E402

END = pd.Timestamp("2026-11-30")
DYN_START = pd.Timestamp("2015-04-30")
FULL_START = pd.Timestamp("2013-01-31")
BUCKETS = ["bond", "a_share", "dividend", "overseas"]
BASE_COST = 0.0030
STRESS_COST = 0.0060
BOND_FEE = 0.0050
RF = 0.015
WEIGHTS = {"erp": 0.40, "margin": 0.25, "ivix": 0.20, "m1m2": 0.15}

PROFILES = {
    "低风险（稳健）": {"bond": 0.60, "a_share": 0.25, "dividend": 0.10, "overseas": 0.05},
    "平衡偏进取（主）": {"bond": 0.40, "a_share": 0.34, "dividend": 0.16, "overseas": 0.10},
    "高风险（进取）": {"bond": 0.30, "a_share": 0.39, "dividend": 0.17, "overseas": 0.14},
}


def _series_from_nav(code: str) -> pd.Series:
    p = os.path.join(CACHE, f"nav_{code}.pkl")
    if not os.path.exists(p):
        raise FileNotFoundError(p)
    d = pd.read_pickle(p)
    s = pd.Series(d["nav"].to_numpy(), index=pd.to_datetime(d["date"]))
    return s.sort_index()


def _monthly(s: pd.Series, name: str = "") -> pd.Series:
    s = s.dropna().sort_index()
    s = s[~s.index.duplicated(keep="last")]
    return s.resample("ME").last().dropna()


def load_asset_returns() -> pd.DataFrame:
    core = _monthly(_series_from_nav("110020")).pct_change()
    div = _monthly(_series_from_nav("090010")).pct_change()
    us = _monthly(_series_from_nav("270042")).pct_change()
    hk = _monthly(_series_from_nav("000071")).pct_change()
    # 海外 = 50% 纳指100联接 + 50% 恒生ETF联接，月度再平衡；只是有限代理。
    overseas = 0.5 * us + 0.5 * hk

    b = pd.read_pickle(os.path.join(CACHE, "bond_index_wealth.pkl"))
    bs = pd.Series(b["value"].to_numpy(), index=pd.to_datetime(b["date"])).sort_index()
    bond_gross = _monthly(bs).pct_change()
    # 中债新综合财富指数是毛指数；扣基金持续费率假设，近似费后。
    bond = (1.0 + bond_gross) / (1.0 + BOND_FEE) ** (1.0 / 12.0) - 1.0

    df = pd.concat(
        {"bond": bond, "a_share": core, "dividend": div, "overseas": overseas}, axis=1
    ).dropna()
    df = df[(df.index >= pd.Timestamp("2012-10-31")) & (df.index <= END)]
    return df


def _pairs_to_series(pairs):
    data = {}
    for d, v in pairs or []:
        try:
            data[pd.Timestamp(str(d))] = float(v)
        except Exception:
            continue
    s = pd.Series(data).sort_index()
    return s[~s.index.duplicated(keep="last")]


def load_weather_raw():
    dyr_path = os.path.join(CACHE, "lxdyr_v1_SH000922.pkl")
    if not os.path.exists(dyr_path):
        return None, None
    import pickle

    try:
        dyr = _pairs_to_series(pickle.load(open(dyr_path, "rb"))) * 100.0
        close = None
        for k in ("eqcs_v2_000922.pkl", "eqcs_v1_000922.pkl"):
            p = os.path.join(CACHE, k)
            if os.path.exists(p):
                raw = pickle.load(open(p, "rb"))
                close = _pairs_to_series(raw.get("close") or [])
                if close is not None and not close.empty:
                    break
        if close is None or close.empty:
            return None, None
        return dyr, close
    except Exception:
        return dyr if "dyr" in locals() else None, None


def yield_score(v: float) -> float:
    """与 fundscorer/eqindex.py 的股息率绝对分档相同，转成 0–10 分。"""
    pts = [(3.0, 0), (3.5, 1.5), (4.0, 3), (4.5, 4.5), (5.0, 7), (6.0, 8.5), (7.0, 10)]
    if v <= pts[0][0]:
        return 0.0
    for (x0, y0), (x1, y1) in zip(pts[:-1], pts[1:]):
        if v <= x1:
            return y0 + (v - x0) / (x1 - x0) * (y1 - y0)
    return 10.0


def _trailing_pct(s: pd.Series, t: pd.Timestamp, win_days: int = 1825) -> float | None:
    w = s[(s.index <= t) & (s.index >= t - pd.Timedelta(days=win_days))].dropna()
    if len(w) < 100 or t not in s.index:
        return None
    return float((w <= float(s[t])).mean() * 100.0)


_DYR, _CLOSE = load_weather_raw()
_W_CACHE: dict[pd.Timestamp, float | None] = {}


def weather_score_at(asof: pd.Timestamp) -> float | None:
    """按 ≤asof 的最近一个共同周频日计算天气分；没有新鲜数据返回 None。"""
    if asof in _W_CACHE:
        return _W_CACHE[asof]
    if _DYR is None or _CLOSE is None:
        _W_CACHE[asof] = None
        return None
    common = _DYR.index.intersection(_CLOSE.index)
    common = common[common <= asof]
    if len(common) == 0:
        _W_CACHE[asof] = None
        return None
    t = common[-1]
    if (asof - t).days > 35:
        _W_CACHE[asof] = None
        return None
    f1 = yield_score(float(_DYR[t])) * 10.0
    pos = _trailing_pct(_CLOSE, t)
    yp = _trailing_pct(_DYR, t)
    if pos is None or yp is None:
        _W_CACHE[asof] = None
        return None
    f2 = 100.0 * (1.0 - pos / 100.0)
    score = 0.50 * f1 + 0.25 * f2 + 0.25 * float(yp)
    _W_CACHE[asof] = float(score)
    return float(score)


def _pct_at(s: pd.Series, asof: pd.Timestamp, years: int = 5, fresh_days: int = 35) -> float | None:
    """时点分位：只用 ≤asof 的历史；与 market._interp_pct 同逻辑，并加新鲜度检查。"""
    hist = s[s.index <= asof].dropna()
    if len(hist) < 26:
        return None
    end = hist.index.max()
    if (asof - end).days > fresh_days:
        return None
    w = hist[hist.index >= end - pd.DateOffset(years=years)]
    if len(w) < 26:
        return None
    cur = float(hist.iloc[-1])
    return float((w <= cur).mean() * 100.0)


def build_signal_frame(dates: pd.DatetimeIndex, years: int = 5, m1m2_lag: bool = True) -> pd.DataFrame:
    """为每个月末生成时点信号。M1-M2 使用发布日索引，避免把月末值提前用于同月末。"""
    pe, _close, _real_last = mk._fetch_pe_close()
    bond10 = mk._fetch_bond10()
    mm = mk._fetch_m1m2()
    margin = mk._fetch_margin()
    ivix = mk._fetch_ivix()
    erp = (1.0 / pe.replace(0, pd.NA) - bond10.reindex(pe.index, method="ffill") / 100.0).dropna()
    if m1m2_lag:
        rel = mm.index.to_period("M").to_timestamp("M") + pd.Timedelta(days=15)
        sc = pd.Series(mm["scissor"].to_numpy(), index=rel).sort_index()
        sc = sc[~sc.index.duplicated(keep="last")]
    else:
        # 诊断版本：错误地把当月值在当月最后一个交易日就视为可见。
        sc = pd.Series(mm["scissor"].to_numpy(), index=mm.index.to_period("M").to_timestamp("M"))
        sc = sc[~sc.index.duplicated(keep="last")]
    sc = sc.astype(float)
    rows = []
    for d in dates:
        p_erp = _pct_at(erp, d, years)
        p_margin = _pct_at(margin, d, years)
        p_iv = _pct_at(ivix, d, years)
        p_mm = _pct_at(sc, d, years, fresh_days=45)
        heats = {}
        if p_erp is not None:
            heats["erp"] = 100.0 - p_erp
        if p_margin is not None:
            heats["margin"] = p_margin
        if p_iv is not None:
            heats["ivix"] = 100.0 - p_iv
        if p_mm is not None:
            heats["m1m2"] = p_mm
        score = None
        if len(heats) == 4:
            den = sum(WEIGHTS[k] for k in heats)
            score = round(sum(WEIGHTS[k] * h for k, h in heats.items()) / den, 1)
        wscore = weather_score_at(d)
        rows.append(
            {
                "date": d,
                "score": score,
                "weather": wscore,
                "p_erp": p_erp,
                "p_margin": p_margin,
                "p_iv": p_iv,
                "p_mm": p_mm,
            }
        )
    return pd.DataFrame(rows).set_index("date")


def _raw_sentiment_tilt(score) -> float:
    if score is None or pd.isna(score):
        return 0.0
    if score < 20:
        return 10.0
    if score < 40:
        return 5.0
    if score < 60:
        return 0.0
    if score < 80:
        return -5.0
    return -10.0


def _raw_weather_tilt(score) -> float:
    if score is None or pd.isna(score):
        return 0.0
    if score >= 70:
        return 2.0
    if score < 30:
        return -2.0
    return 0.0


def make_targets(
    base: dict,
    sig: pd.DataFrame,
    *,
    scale: float = 1.0,
    weather: bool = True,
    delay: int = 0,
) -> pd.DataFrame:
    """预登记规则：情绪±10pp最大、单月目标变化≤5pp；天气红 divid 子仓±2pp。"""
    dates = sig.index
    raw_t = sig["score"].map(_raw_sentiment_tilt).astype(float)
    raw_w = sig["weather"].map(_raw_weather_tilt).astype(float) if weather else pd.Series(0.0, index=dates)
    if delay:
        raw_t = raw_t.shift(delay).fillna(0.0)
        raw_w = raw_w.shift(delay).fillna(0.0)
    tilt = []
    prev = 0.0
    for v in raw_t:
        v = float(v) * scale
        v = float(np.clip(v, prev - 5.0, prev + 5.0))
        v = float(np.clip(v, -10.0, 10.0))
        tilt.append(v)
        prev = v
    outs = []
    for d, t, w in zip(dates, tilt, raw_w):
        w = float(np.clip(w, -2.0, 2.0))
        x = {
            "bond": base["bond"] - t / 100.0,
            "a_share": base["a_share"] + t / 100.0 - w / 100.0,
            "dividend": base["dividend"] + w / 100.0,
            "overseas": base["overseas"],
        }
        # 硬约束检查（预计都在设计范围内；不在则报错，绝不悄悄放宽）。
        assert abs(sum(x.values()) - 1.0) < 1e-9, (d, x)
        assert 0.20 <= sum(x[k] for k in ("a_share", "dividend", "overseas")) <= 0.8000001, (d, x)
        assert 0 <= x["overseas"] <= 0.1500001, (d, x)
        assert min(x.values()) >= 0, (d, x)
        outs.append(x)
    return pd.DataFrame(outs, index=dates)


def _quarter(t: pd.Timestamp) -> bool:
    return t.month in (3, 6, 9, 12)


def run_strategy(returns: pd.DataFrame, targets: pd.DataFrame, cost: float, start: pd.Timestamp, end: pd.Timestamp):
    """月末决策、下月生效；每季末固定再平衡，非季末任一大类偏离目标≥5pp才调。

    初始建仓成本计入最终净值；最终日不再做无意义的期末调仓。
    """
    idx = returns.index[(returns.index >= start) & (returns.index <= end)]
    if len(idx) < 2:
        raise ValueError("not enough months")
    if idx[0] not in targets.index:
        raise ValueError(f"target missing at {idx[0]}")
    w = targets.loc[idx[0]].astype(float).reindex(BUCKETS).copy()
    nav = 1.0 - cost * float(w.abs().sum())
    navs = {idx[0]: nav}
    traded_oneway = 0.0
    rebalances = 0
    for i, t in enumerate(idx[1:], start=1):
        r_vec = returns.loc[t]
        r = float((w * r_vec).sum())
        nav *= 1.0 + r
        w = w * (1.0 + r_vec) / (1.0 + r)
        target = targets.loc[t].astype(float).reindex(BUCKETS)
        trigger = _quarter(t) or float((w - target).abs().max()) >= 0.05
        if trigger and i < len(idx) - 1:
            turn = float((target - w).abs().sum())
            nav *= 1.0 - cost * turn
            traded_oneway += 0.5 * turn
            w = target
            rebalances += 1
        navs[t] = nav
    navs_s = pd.Series(navs).sort_index()
    return {
        "nav": navs_s,
        "oneway_turnover": traded_oneway,
        "rebalances": rebalances,
        "initial_cost": cost,
    }


def max_dd_info(nav: pd.Series) -> tuple[float, str, str, float | None]:
    running = nav.cummax()
    dd = nav / running - 1.0
    trough = dd.idxmin()
    peak_val = float(nav.loc[:trough].max())
    peak_date = nav.loc[:trough].idxmax()
    recovery_date = None
    after = nav[nav.index > trough]
    hit = after[after >= peak_val]
    if len(hit):
        recovery_date = hit.index[0]
    recovery_months = None
    if recovery_date is not None:
        recovery_months = float((recovery_date.to_period("M") - trough.to_period("M")).n)
    return (
        float(dd.min()),
        str(peak_date.date()),
        str(trough.date()),
        recovery_months,
    )


def _period_return(nav: pd.Series, start: pd.Timestamp, end: pd.Timestamp, *, gross_start: float | None = None) -> float | None:
    s = nav[(nav.index >= start) & (nav.index <= end)]
    if len(s) < 2:
        return None
    a = gross_start if gross_start is not None else float(s.iloc[0])
    b = float(s.iloc[-1])
    n = len(s) - 1
    return (b / a) ** (12.0 / n) - 1.0


def metrics(nav: pd.Series, start: pd.Timestamp, end: pd.Timestamp, *, initial_gross: float | None = None) -> dict:
    s = nav[(nav.index >= start) & (nav.index <= end)]
    r = s.pct_change().dropna()
    months = len(s) - 1
    cagr = _period_return(nav, start, end, gross_start=initial_gross)
    vol = float(r.std(ddof=0) * np.sqrt(12.0)) if len(r) > 1 else np.nan
    dd, peak_date, trough_date, rec_months = max_dd_info(s)
    sharpe = float((r.mean() - RF / 12.0) / r.std(ddof=0) * np.sqrt(12.0)) if len(r) > 1 and r.std(ddof=0) > 0 else np.nan
    calmar = float(cagr / abs(dd)) if cagr is not None and dd < 0 else np.nan
    # 10 年滚动年化（120 个月）；样本不足则空。
    roll10 = []
    vals = s.to_numpy(dtype=float)
    for i in range(0, len(vals) - 120):
        roll10.append((vals[i + 120] / vals[i]) ** (12.0 / 120.0) - 1.0)
    roll10 = np.array(roll10)
    return {
        "start": str(s.index[0].date()),
        "end": str(s.index[-1].date()),
        "months": months,
        "cagr": cagr,
        "vol": vol,
        "mdd": dd,
        "mdd_peak": peak_date,
        "mdd_trough": trough_date,
        "recovery_months": rec_months,
        "sharpe": sharpe,
        "calmar": calmar,
        "worst_10y": float(roll10.min()) if len(roll10) else None,
        "roll10_share8": float((roll10 >= 0.08).mean()) if len(roll10) else None,
        "roll10_n": int(len(roll10)),
    }


def annual_oneway(res: dict, start: pd.Timestamp, end: pd.Timestamp) -> float:
    months = len(res["nav"]) - 1
    return res["oneway_turnover"] / (months / 12.0)


def compute_risk_contrib(returns: pd.DataFrame, weights: dict, start: pd.Timestamp, end: pd.Timestamp) -> dict:
    r = returns[(returns.index >= start) & (returns.index <= end)]
    cov = r.cov().to_numpy() * 12.0
    w = np.array([weights[k] for k in BUCKETS])
    pv = float(w.T @ cov @ w)
    mrc = cov @ w
    rc = w * mrc / pv if pv > 0 else np.zeros(len(w))
    return {k: float(v) for k, v in zip(BUCKETS, rc)}


def _static_targets(weights: dict, index: pd.DatetimeIndex) -> pd.DataFrame:
    return pd.DataFrame([weights] * len(index), index=index)[BUCKETS]


def _old_draft_targets(sig: pd.DataFrame, equity0: float) -> pd.DataFrame:
    """旧两桶草案：E0=40/60，五档 ±15/±5；股票部分 68% 核心+32% 红利，无海外。"""
    base = {"bond": 1.0 - equity0, "a_share": equity0 * 0.68, "dividend": equity0 * 0.32, "overseas": 0.0}
    # 旧表没有新蒙版；直接按旧档位，不做5pp平滑，但执行季末再平衡/5pp触发。
    raw = sig["score"].map(_raw_sentiment_tilt).astype(float)
    raw = np.where(raw == 10.0, 15.0, raw)
    raw = np.where(raw == 5.0, 5.0, raw)
    raw = np.where(raw == -5.0, -5.0, raw)
    raw = np.where(raw == -10.0, -15.0, raw)
    raw = pd.Series(raw, index=sig.index)
    out = []
    for d, t in raw.items():
        out.append(
            {
                "bond": base["bond"] - t / 100.0,
                "a_share": base["a_share"] + t / 100.0,
                "dividend": base["dividend"],
                "overseas": 0.0,
            }
        )
    return pd.DataFrame(out, index=sig.index)[BUCKETS]


def _fmt_pct(x, digits=1):
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return "—"
    return f"{x * 100:.{digits}f}%"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default="", help="可选：把关键结果写为 JSON")
    args = ap.parse_args()
    returns = load_asset_returns()
    print("# 回测口径")
    print(f"- 资产月度收益：{returns.index.min().date()} 至 {returns.index.max().date()}，{len(returns)} 个月")
    print("- 资产代理：本文件顶部说明；所有收益为人民币、费后/假设费后；未含个人资本利得税。")
    idx = pd.date_range(DYN_START, END, freq="ME")
    sig = build_signal_frame(idx, years=5, m1m2_lag=True)
    first = sig["score"].first_valid_index()
    last_valid = sig["score"].last_valid_index()
    print(f"- 动态信号：情绪首个有效月末 {first.date() if first is not None else '—'}，最后有效 {last_valid.date() if last_valid is not None else '—'}；"
          f"天气首个有效月末 {sig['weather'].first_valid_index().date() if sig['weather'].first_valid_index() is not None else '—'}")
    print(f"- 动态评估：{DYN_START.date()} 月末建仓，至 {END.date()}；主样本约 {(END - DYN_START).days / 365.25:.1f} 年")
    print("- 基准成本：单边 0.30%；压力 0.60%；债券指数扣 0.50%/年费用假设；季末再平衡，非季末任一大类偏离目标≥5pp触发。")
    print("- M1-M2 已统一滞后到下月15日；不滞后版本仅用于前视虚高诊断。")

    # 目标表
    targets_by_key = {}
    for name, base in PROFILES.items():
        targets_by_key["动态-" + name] = make_targets(base, sig)
    targets_by_key["静态四桶60/40"] = _static_targets(PROFILES["平衡偏进取（主）"], idx)
    targets_by_key["静态股债50/50"] = _static_targets({"bond": 0.50, "a_share": 0.34, "dividend": 0.16, "overseas": 0.0}, idx)
    targets_by_key["静态股债60/40"] = _static_targets({"bond": 0.40, "a_share": 0.408, "dividend": 0.192, "overseas": 0.0}, idx)
    targets_by_key["静态股债70/30"] = _static_targets({"bond": 0.30, "a_share": 0.476, "dividend": 0.224, "overseas": 0.0}, idx)
    targets_by_key["旧草案-E0=40"] = _old_draft_targets(sig, 0.40)
    targets_by_key["旧式档位-E0=60"] = _old_draft_targets(sig, 0.60)

    # 敏感性
    targets_by_key["主-成本加倍"] = targets_by_key["动态-平衡偏进取（主）"]
    targets_by_key["主-延迟一月"] = make_targets(PROFILES["平衡偏进取（主）"], sig, delay=1)
    targets_by_key["主-情绪减半"] = make_targets(PROFILES["平衡偏进取（主）"], sig, scale=0.5)
    targets_by_key["主-关闭天气"] = make_targets(PROFILES["平衡偏进取（主）"], sig, weather=False)
    sig3 = build_signal_frame(idx, years=3, m1m2_lag=True)
    targets_by_key["主-3年窗口"] = make_targets(PROFILES["平衡偏进取（主）"], sig3)
    sig_nolag = build_signal_frame(idx, years=5, m1m2_lag=False)
    targets_by_key["诊断-未滞后M1M2"] = make_targets(PROFILES["平衡偏进取（主）"], sig_nolag)

    cost_for = {k: BASE_COST for k in targets_by_key}
    cost_for["主-成本加倍"] = STRESS_COST
    results = {}
    for k, tg in targets_by_key.items():
        results[k] = run_strategy(returns, tg, cost_for[k], DYN_START, END)

    # 静态全样本背景（2013-01 末建仓）
    full_idx = pd.date_range(FULL_START, END, freq="ME")
    full_targets = {
        "四桶60/40（全样本）": _static_targets(PROFILES["平衡偏进取（主）"], full_idx),
        "股债60/40（全样本）": _static_targets({"bond": 0.40, "a_share": 0.408, "dividend": 0.192, "overseas": 0.0}, full_idx),
        "股债70/30（全样本）": _static_targets({"bond": 0.30, "a_share": 0.476, "dividend": 0.224, "overseas": 0.0}, full_idx),
        "股债80/20（全样本）": _static_targets({"bond": 0.20, "a_share": 0.544, "dividend": 0.256, "overseas": 0.0}, full_idx),
    }
    full_results = {k: run_strategy(returns, tg, BASE_COST, FULL_START, END) for k, tg in full_targets.items()}

    order = [
        "动态-低风险（稳健）", "动态-平衡偏进取（主）", "动态-高风险（进取）",
        "静态四桶60/40", "静态股债50/50", "静态股债60/40", "静态股债70/30",
        "旧草案-E0=40", "旧式档位-E0=60",
    ]
    order = [o for o in order if o in results]
    # 先打印主表
    print("\n## 主结果（2015-05 至 2026-11，初始费用计入终值）")
    header = "| 策略 | CAGR | 年化波动 | 最大回撤 | 回撤修复月 | Sharpe | Calmar | 最差10年滚动 | 滚动≥8%占比 | 年单边换手 | 成本拖累 |"
    print(header)
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for k in order:
        if not k.startswith("动态-") and not k.startswith("静态") and not k.startswith("旧"):
            continue
        res = results[k]
        m = metrics(res["nav"], DYN_START, END, initial_gross=1.0)
        # 成本拖累：同策略零成本对照
        gross = run_strategy(returns, targets_by_key[k], 0.0, DYN_START, END)
        gm = metrics(gross["nav"], DYN_START, END, initial_gross=1.0)
        drag = gm["cagr"] - m["cagr"] if gm["cagr"] is not None and m["cagr"] is not None else None
        turn = annual_oneway(res, DYN_START, END)
        rec = "未修复" if m["recovery_months"] is None else f"{m['recovery_months']:.0f}"
        print(
            f"| {k} | {_fmt_pct(m['cagr'])} | {_fmt_pct(m['vol'])} | {_fmt_pct(m['mdd'])} | {rec} | "
            f"{m['sharpe']:.2f} | {m['calmar']:.2f} | {_fmt_pct(m['worst_10y'])} | "
            f"{_fmt_pct(m['roll10_share8'],0)} | {turn*100:.1f}% | {drag*100:.2f}pp |"
        )
        res["metrics"] = m
        res["gross_cagr"] = gm["cagr"]
        res["cost_drag"] = drag
        res["annual_oneway"] = turn

    print("\n## 敏感性与诊断（同一动态主方案，2015-05 至 2026-11）")
    print(header)
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    sens = ["主-成本加倍", "主-延迟一月", "主-情绪减半", "主-关闭天气", "主-3年窗口", "诊断-未滞后M1M2"]
    for k in sens:
        res = results[k]
        m = metrics(res["nav"], DYN_START, END, initial_gross=1.0)
        gross = run_strategy(returns, targets_by_key[k], 0.0, DYN_START, END)
        gm = metrics(gross["nav"], DYN_START, END, initial_gross=1.0)
        drag = gm["cagr"] - m["cagr"] if gm["cagr"] is not None and m["cagr"] is not None else None
        turn = annual_oneway(res, DYN_START, END)
        rec = "未修复" if m["recovery_months"] is None else f"{m['recovery_months']:.0f}"
        print(
            f"| {k} | {_fmt_pct(m['cagr'])} | {_fmt_pct(m['vol'])} | {_fmt_pct(m['mdd'])} | {rec} | "
            f"{m['sharpe']:.2f} | {m['calmar']:.2f} | {_fmt_pct(m['worst_10y'])} | "
            f"{_fmt_pct(m['roll10_share8'],0)} | {turn*100:.1f}% | {drag*100:.2f}pp |"
        )
        res["metrics"] = m
        res["cost_drag"] = drag

    print("\n## 分段年化（同一净值）")
    print("| 策略 | 2015-05~2020-12 | 2021-01~2026-11 |")
    print("|---|---:|---:|")
    for k in order:
        if not k:
            continue
        r = results[k]["nav"]
        a = _period_return(r, pd.Timestamp("2015-05-31"), pd.Timestamp("2020-12-31"))
        b = _period_return(r, pd.Timestamp("2021-01-31"), pd.Timestamp("2026-11-30"))
        print(f"| {k} | {_fmt_pct(a)} | {_fmt_pct(b)} |")

    print("\n## 静态长期背景（2013-02 至 2026-11，非动态可比的更早起点）")
    print("| 策略 | CAGR | 年化波动 | 最大回撤 | 回撤修复月 | 最差10年滚动 | 滚动≥8%占比 |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for k, res in full_results.items():
        m = metrics(res["nav"], FULL_START, END, initial_gross=1.0)
        rec = "未修复" if m["recovery_months"] is None else f"{m['recovery_months']:.0f}"
        print(f"| {k} | {_fmt_pct(m['cagr'])} | {_fmt_pct(m['vol'])} | {_fmt_pct(m['mdd'])} | {rec} | {_fmt_pct(m['worst_10y'])} | {_fmt_pct(m['roll10_share8'],0)} |")

    print("\n## 主方案当前（最后一个月末 2026-11-30）信号与目标")
    last = sig.index[-1]
    base = PROFILES["平衡偏进取（主）"]
    tg = targets_by_key["动态-平衡偏进取（主）"].loc[last]
    print(f"- 月份信号：情绪分 {sig.loc[last,'score']}，天气分 {sig.loc[last,'weather']}；"
          f"M1-M2已按发布日滞后。")
    print("- 目标权重：" + "，".join(f"{k} {v*100:.1f}%" for k, v in tg.items()))
    print("- 目标权益合计：%.1f%%；海外：%.1f%%" % ((tg["a_share"] + tg["dividend"] + tg["overseas"]) * 100, tg["overseas"] * 100))

    print("\n## 风险贡献（主方案 SAA 权重 × 2015-05—2026-11 月度协方差；事后诊断）")
    w = PROFILES["平衡偏进取（主）"]
    rc = compute_risk_contrib(returns, w, DYN_START, END)
    for k in BUCKETS:
        print(f"- {k}: 权重 {w[k]*100:.0f}%，风险贡献 {rc[k]*100:.1f}%")
    print("- 风险贡献不是优化目标；它只说明当前权重下风险主要来自哪里。")

    if args.json:
        out = {"asof": str(END.date()), "signals": {"first": str(first.date()) if first is not None else None,
                                                     "last": str(last_valid.date()) if last_valid is not None else None,
                                                     "last_score": None if pd.isna(sig.loc[last, "score"]) else float(sig.loc[last, "score"]),
                                                     "last_weather": None if pd.isna(sig.loc[last, "weather"]) else float(sig.loc[last, "weather"])},
               "weights_last": {k: float(v) for k, v in tg.items()}, "results": {}}
        for k, res in results.items():
            out["results"][k] = {"metrics": res.get("metrics"), "gross_cagr": res.get("gross_cagr"),
                                 "cost_drag": res.get("cost_drag"), "annual_oneway": res.get("annual_oneway")}
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2, default=float)
        print(f"\nJSON 写入 {args.json}")


if __name__ == "__main__":
    main()
