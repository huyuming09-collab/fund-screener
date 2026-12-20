# -*- coding: utf-8 -*-
"""红利权重降低方案的静态资产配置回测（研究脚本，不改生产参数）。

目的：用本地复权基金净值回答两个问题：
1. 把红利低波从 40% 降到 25%–30%，回测结果会变好还是变差？
2. 腾出的仓位若给宽基、行业卫星或防守，风险收益各是什么样？

口径与限制：
- 月频、人民币、费后（基金复权净值已扣基金费用；纯债再扣 0.5%/年）；
- 每月检查：每年 12 月再平衡，或任一资产偏离目标 ≥5pp 时调仓；单边成本 0.30%；
- 主样本 2018-05~2026-11（有中证红利低波动 005561 的完整数据），
  长样本 2015-05~2026-11（无 005561，用 090010 中证红利代表红利类）；
- 自由现金流指数基金 2025 年才成立，本地无足够历史，暂用 090010 中证红利作代理；
- 数据和样本均有限，不代表未来；不接生产、周更或网页。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "data" / "cache"
OUT = ROOT / "docs" / "alloc_divweight_result.json"
END = pd.Timestamp("2026-11-30")
SHORT = (pd.Timestamp("2018-05-31"), END)
LONG = (pd.Timestamp("2015-05-31"), END)
COST = 0.0030
RF = 0.0150
ASSETS = [
    "bond",
    "plus",
    "red",
    "fcf",
    "broad",
    "consumer",
    "medicine",
    "tech",
    "newenergy",
]

# 权重均为 1.0。防守中的纯债/固收+拆分沿用原方案：原方案 10/10，
# 防守提高到 30% 时新增部分给纯债；25% 时纯债 15%。
SCENARIOS = {
    "A_原方案_红利低波40": {
        "bond": 0.10,
        "plus": 0.10,
        "red": 0.40,
        "fcf": 0.10,
        "consumer": 0.10,
        "medicine": 0.10,
        "tech": 0.05,
        "newenergy": 0.05,
    },
    "B_红利30_加防守": {
        "bond": 0.20,
        "plus": 0.10,
        "red": 0.30,
        "fcf": 0.10,
        "consumer": 0.10,
        "medicine": 0.10,
        "tech": 0.05,
        "newenergy": 0.05,
    },
    "C_红利30_加行业卫星": {
        "bond": 0.10,
        "plus": 0.10,
        "red": 0.30,
        "fcf": 0.10,
        "consumer": 0.40 / 3,
        "medicine": 0.40 / 3,
        "tech": 0.20 / 3,
        "newenergy": 0.20 / 3,
    },
    "D_红利30_加宽基10": {
        "bond": 0.10,
        "plus": 0.10,
        "red": 0.30,
        "fcf": 0.10,
        "broad": 0.10,
        "consumer": 0.10,
        "medicine": 0.10,
        "tech": 0.05,
        "newenergy": 0.05,
    },
    "E_红利25_加防守和卫星": {
        "bond": 0.15,
        "plus": 0.10,
        "red": 0.25,
        "fcf": 0.10,
        "consumer": 0.40 / 3,
        "medicine": 0.40 / 3,
        "tech": 0.20 / 3,
        "newenergy": 0.20 / 3,
    },
    "F_红利20_加防守": {
        "bond": 0.20,
        "plus": 0.10,
        "red": 0.20,
        "fcf": 0.10,
        "consumer": 0.40 / 3,
        "medicine": 0.40 / 3,
        "tech": 0.20 / 3,
        "newenergy": 0.20 / 3,
    },
    "G_红利20_加宽基20": {
        "bond": 0.10,
        "plus": 0.10,
        "red": 0.20,
        "fcf": 0.10,
        "broad": 0.20,
        "consumer": 0.10,
        "medicine": 0.10,
        "tech": 0.05,
        "newenergy": 0.05,
    },
    "H_红利20_加行业卫星": {
        "bond": 0.10,
        "plus": 0.10,
        "red": 0.20,
        "fcf": 0.10,
        "consumer": 0.50 / 3,
        "medicine": 0.50 / 3,
        "tech": 0.25 / 3,
        "newenergy": 0.25 / 3,
    },
}


def monthly_nav(code: str) -> pd.Series:
    d = pd.read_pickle(CACHE / f"nav_{code}.pkl")
    s = pd.Series(d["nav"].to_numpy(dtype=float), index=pd.to_datetime(d["date"]))
    s = s.dropna().sort_index()
    s = s[~s.index.duplicated(keep="last")]
    return s.resample("ME").last().dropna()


def monthly_return(code: str) -> pd.Series:
    return monthly_nav(code).pct_change()


def load_returns(red_code: str, fcf_code: str) -> pd.DataFrame:
    ret = {
        "plus": monthly_return("110017"),
        "red": monthly_return(red_code),
        "fcf": monthly_return(fcf_code),
        "broad": monthly_return("110020"),
        "consumer": monthly_return("000248"),  # 中证主要消费ETF联接
        "medicine": monthly_return("000059"),  # 中证医药100指数
        "tech": monthly_return("161025"),  # 中证移动互联网指数
        "newenergy": monthly_return("164905"),  # 国证新能源指数
    }
    b = pd.read_pickle(CACHE / "bond_index_wealth.pkl")
    bs = pd.Series(
        b["value"].to_numpy(dtype=float), index=pd.to_datetime(b["date"])
    ).dropna().sort_index()
    bs = bs[~bs.index.duplicated(keep="last")].resample("ME").last().dropna()
    gross = bs.pct_change()
    ret["bond"] = (1.0 + gross) / (1.0 + 0.005) ** (1.0 / 12.0) - 1.0
    df = pd.DataFrame(ret).dropna()
    return df[df.index <= END]


def _recovery_months(nav: pd.Series) -> int | None:
    peak = nav.cummax()
    dd = nav / peak - 1.0
    trough = dd.idxmin()
    if dd.loc[trough] >= 0:
        return 0
    before = nav.loc[:trough]
    peak_value = before.max()
    after = nav.loc[trough:]
    recovered = after[after >= peak_value]
    if recovered.empty:
        return None
    first = recovered.index[0]
    return int((first.to_period("M") - trough.to_period("M")).n)


def _rolling_stats(nav: pd.Series, months: int) -> dict:
    if len(nav) - 1 < months:
        return {}
    ratio = nav / nav.shift(months) - 1.0
    vals = ratio.dropna()
    if vals.empty:
        return {}
    ann = (1.0 + vals) ** (12.0 / months) - 1.0
    return {
        f"rolling_{months // 12}y_min": float(ann.min()),
        f"rolling_{months // 12}y_median": float(ann.median()),
        f"rolling_{months // 12}y_ge8": float((ann >= 0.08).mean()),
    }


def run_sample(ret: pd.DataFrame, target: dict, sample: tuple, cost: float = COST) -> dict:
    start, end = sample
    idx = ret.index[(ret.index >= start) & (ret.index <= end)]
    if len(idx) < 24:
        raise ValueError("not enough months")
    w = pd.Series(target, dtype=float).reindex(ASSETS).fillna(0.0)
    if abs(w.sum() - 1.0) > 1e-6:
        raise ValueError(f"weights sum {w.sum()}")
    target_s = pd.Series(target, dtype=float).reindex(ASSETS).fillna(0.0)
    nav = 1.0 - cost * float(w.abs().sum())
    navs = {}
    traded = 0.0
    rebalances = 0
    for i, t in enumerate(idx):
        r_vec = ret.loc[t]
        r = float((w * r_vec).sum())
        nav *= 1.0 + r
        w = w * (1.0 + r_vec) / (1.0 + r)
        trig = (t.month == 12) or float(w.sub(target_s).abs().max()) >= 0.05
        if trig and i < len(idx) - 1:
            dw = target_s - w
            turn = float(dw.abs().sum())
            nav *= 1.0 - cost * turn
            traded += 0.5 * turn
            w = target_s.copy()
            rebalances += 1
        navs[t] = nav
    nav_s = pd.Series(navs).sort_index()
    pre = idx[0] - pd.offsets.MonthEnd(1)
    full = pd.concat([pd.Series([1.0], index=[pre]), nav_s])
    n = len(nav_s)
    cagr = float(nav_s.iloc[-1] ** (12.0 / n) - 1.0)
    mret = full.pct_change().dropna()
    vol = float(mret.std(ddof=1) * np.sqrt(12.0))
    mdd = float((full / full.cummax() - 1.0).min())
    excess = mret.mean() * 12.0 - RF
    sharpe = float(excess / (mret.std(ddof=1) * np.sqrt(12.0)))
    calmar = float(cagr / abs(mdd)) if mdd < 0 else None
    res = {
        "start": str(idx[0].date()),
        "end": str(idx[-1].date()),
        "months": n,
        "cagr": cagr,
        "vol": vol,
        "maxdd": mdd,
        "recovery_months": _recovery_months(full),
        "sharpe": sharpe,
        "calmar": calmar,
        "turnover_annual": traded / (n / 12.0),
        "rebalances": rebalances,
        **_rolling_stats(full, 120),
        **_rolling_stats(full, 60),
    }
    return res


def fmt(v, pct=False):
    if v is None:
        return "—"
    if pct:
        return f"{v * 100:.1f}%"
    return f"{v:.2f}"


def main():
    all_results = {}
    for label, sample, red_code, fcf_code in [
        ("primary_2018", SHORT, "005561", "090010"),
        ("long_2015", LONG, "090010", "090010"),
    ]:
        ret = load_returns(red_code, fcf_code)
        all_results[label] = {}
        for name, weights in SCENARIOS.items():
            all_results[label][name] = run_sample(ret, weights, sample)
        print(f"\n== {label} ({sample[0].date()} ~ {sample[1].date()}) ==")
        hdr = "策略 | 年化 | 波动 | 最大回撤 | 修复月 | Sharpe | 最差10年 | 10年≥8% | 5年最差 | 年单边换手"
        print(hdr)
        for name, r in all_results[label].items():
            print(
                "{} | {} | {} | {} | {} | {} | {} | {} | {} | {}".format(
                    name,
                    fmt(r["cagr"], True),
                    fmt(r["vol"], True),
                    fmt(r["maxdd"], True),
                    r["recovery_months"] if r["recovery_months"] is not None else "未修复",
                    fmt(r["sharpe"]),
                    fmt(r.get("rolling_10y_min"), True),
                    fmt(r.get("rolling_10y_ge8"), True),
                    fmt(r.get("rolling_5y_min"), True),
                    fmt(r["turnover_annual"], True),
                )
            )
    OUT.write_text(json.dumps(all_results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwritten {OUT}")


if __name__ == "__main__":
    main()
