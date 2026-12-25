# -*- coding: utf-8 -*-
r"""自由现金流指数（932365/932368）vs 红利低波（H30269/930955）+ 静态混合对比。
只读本地缓存，不联网。
用法: .venv\Scripts\python.exe scripts\fcf_index_compare.py   → docs/fcf_index_compare_result.json
"""
import json, sys
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import portfolio_ratio_optimizer as pro
import industry_valuation_backtest as ivb
import small_index_timing_backtest as sit
import classic_portfolio_compare as cpc

CODES = {"红利低波H30269": pro.D_CODE, "红利低波100(930955)": "CSI930955",
         "全指自由现金流(932365)": "CSI932365", "800自由现金流(932368)": "CSI932368"}


def load_assets():
    meta = {x.get("code"): x for x in ivb.load_web_indices()}
    D = {}
    for n, c in CODES.items():
        if c == pro.D_CODE:
            close = sit.load_close_clean(c)
        else:
            close = ivb.load_close(c)
        dy, dconst, dlabel = sit.load_div_yield(c)
        close = close.sort_index()
        close = close[~close.index.duplicated(keep="last")]
        m = meta.get(c, {})
        w = m.get("windows") or {}
        D[n] = {"close": close, "tri": sit.build_tri(close, dy, dconst), "dy_label": dlabel,
                "hist_label": m.get("history_label"), "default_metric": m.get("default_metric"),
                "pct_windows": {k: (w.get(k) or {}).get("comp_pct") for k in ("3y", "5y", "10y")}}
    return D


def metrics(s):
    x = s.dropna()
    days = (x.index[-1] - x.index[0]).days
    tot = float(x.iloc[-1] / x.iloc[0])
    w = x.resample("W-FRI").last().dropna()
    r = w.pct_change().dropna()
    return {"cagr": round(tot ** (365.25 / days) - 1, 4), "mdd": round(float((x / x.cummax() - 1).min()), 4),
            "vol": round(float(r.std(ddof=1) * np.sqrt(52)), 4),
            "sharpe": round(float((r.mean() - 0.02 / 52) / r.std(ddof=1) * np.sqrt(52)), 2)}


def blends(D, kind, start, end):
    w = pd.DataFrame({n: d[kind].resample("W-FRI").last() for n, d in D.items()}).loc[start:end].dropna()
    spec = {"100% 红利低波H30269": [("红利低波H30269", 1.0)], "100% 932365": [("全指自由现金流(932365)", 1.0)],
            "100% 932368": [("800自由现金流(932368)", 1.0)], "100% 930955": [("红利低波100(930955)", 1.0)],
            "50/50 H30269+932365": [("红利低波H30269", .5), ("全指自由现金流(932365)", .5)],
            "50/50 H30269+932368": [("红利低波H30269", .5), ("800自由现金流(932368)", .5)],
            "50/50 930955+932365": [("红利低波100(930955)", .5), ("全指自由现金流(932365)", .5)],
            "70/30 H30269+932365": [("红利低波H30269", .7), ("全指自由现金流(932365)", .3)]}
    out = {}
    for name, ws in spec.items():
        rp = sum(w[a].pct_change().fillna(0) * wt for a, wt in ws)
        nav = (1 + rp).cumprod(); nav.iloc[0] = 1.0
        out[name] = metrics(nav)
    return out, w.pct_change().corr().round(3).to_dict()


def main():
    D = load_assets()
    res = {"data": {n: {"dy_label": d["dy_label"], "hist_label": d["hist_label"], "default_metric": d["default_metric"],
                        "pct_windows": d["pct_windows"], "last": str(d["close"].index.max().date()),
                        "start": str(d["close"].index.min().date())} for n, d in D.items()}}
    for tag, kind, s, e in (("full_tri", "tri", "2014-01-02", "2026-11-06"), ("full_price", "close", "2014-01-02", "2026-11-06"),
                            ("pub_tri", "tri", "2024-12-11", "2026-11-06"), ("pub_price", "close", "2024-12-11", "2026-11-06")):
        b, c = blends(D, kind, pd.Timestamp(s), pd.Timestamp(e))
        res[tag] = b; res[tag + "_corr"] = c
        print("==", tag)
        for k, v in b.items():
            print(f"  {k:26s} cagr {v['cagr']*100:.2f}% mdd {v['mdd']*100:.1f}% vol {v['vol']*100:.1f}% sharpe {v['sharpe']}")
    outp = ROOT / "docs" / "fcf_index_compare_result.json"
    outp.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print("saved", outp)


if __name__ == "__main__":
    main()
