# -*- coding: utf-8 -*-
"""中国版 永久组合/全天候 vs 用户规则 V4：同一窗口、同一周频网格。"""
import json, sys
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import flex_ammo_dca_backtest as fx
import flex_ammo_monthly_backtest as mono
import flex_ammo_multi_index as fxm
import portfolio_ratio_optimizer as pro
import industry_valuation_dca_v9 as v9
import industry_valuation_backtest as ivb

CACHE = ROOT / "data" / "cache"
BUY = [(5, 5), (10, 3), (15, 2), (20, 1)]
SELL = [(80, 0.0)]
N_SELL = 6
WEEKLY_UNIT = 0.005 * 12.0 / 52.0
MONTHLY_ADD = 0.003
V4 = ["SH000300", "SH000905", "SH000989", "CSI000935"]

def _read_block(name, col="close"):
    raw = pd.read_pickle(CACHE / name)
    if isinstance(raw, pd.Series):
        s = raw.astype(float)
        s.index = pd.to_datetime(s.index)
        s = s.sort_index()
    elif "date" in raw.columns:
        s = raw.assign(date=pd.to_datetime(raw["date"])).set_index("date")[col].astype(float).sort_index()
    else:
        s = raw.astype(float).sort_index()
    return s[~s.index.duplicated(keep="last")]

def metrics(nav):
    nav = np.asarray(nav, dtype=float); n = len(nav)
    cagr = float(nav[-1] ** (52.0 / n) - 1.0)
    mdd = float((nav / np.maximum.accumulate(nav) - 1.0).min())
    r = nav[1:] / nav[:-1] - 1.0
    vol = float(np.std(r, ddof=1) * np.sqrt(52))
    sharpe = float(np.mean(r) / np.std(r, ddof=1) * np.sqrt(52))
    yrs = {}
    dt = pd.DatetimeIndex(grid)
    for y in sorted(set(dt.year)):
        idx = np.where(dt.year == y)[0]
        a = idx[0]; b = idx[-1]
        yrs[str(y)] = float(nav[b] / nav[a - 1] - 1.0) if a > 0 else float(nav[b] - 1.0)
    return {"cagr": cagr, "mdd": mdd, "vol": vol, "sharpe": sharpe,
            "calmar": float(cagr / abs(mdd)) if mdd < 0 else None,
            "yearly": yrs, "worst_year": float(min(yrs.values())), "n_years": len(yrs)}

def sim_static(weights, prices, rebal="annual"):
    """prices: DataFrame weekly on grid, columns assets."""
    cols = list(weights)
    P = prices[cols].astype(float)
    w0 = np.array([weights[c] for c in cols], dtype=float)
    units = w0 / P.iloc[0].values
    nav = np.empty(len(P)); nav[0] = 1.0
    for i in range(1, len(P)):
        val = float((units * P.iloc[i].values).sum())
        T = P.index[i]
        do = False
        if rebal == "weekly":
            do = True
        elif rebal == "monthly":
            do = (i == 1) or (T.to_period("M") != P.index[i-1].to_period("M"))
        elif rebal == "annual":
            do = (i == 1) or (T.to_period("Y") != P.index[i-1].to_period("Y"))
        nav[i] = val
        if do:
            units = val * w0 / P.iloc[i].values
    return nav

def main():
    global grid
    grid = pd.date_range(fx.START, fx.END, freq="W-FRI")
    t0 = pd.Timestamp(grid[0]); t1 = pd.Timestamp(grid[-1])
    print("grid", t0.date(), t1.date(), len(grid))

    # assets
    cs, cl, labels, dropped, drop_nan = fxm.load_universe(grid)
    d_ret, d_src, d_start = fx.load_d_ret()
    bm = pro.bond_weekly_return_net()
    gold = _read_block("classic_gold_518880_sina_raw.pkl")
    b30 = _read_block("classic_cbond_30y_wealth.pkl", "value")
    b5 = _read_block("classic_cbond_5y_wealth.pkl", "value")
    c01 = _read_block("classic_cbond_0_1y_wealth.pkl", "value")

    def on_grid(s):
        x = s.reindex(grid, method="ffill").astype(float)
        return x / x.iloc[0]
    P = pd.DataFrame({
        "hs300": cl["SH000300"] / float(cl["SH000300"].iloc[0]),
        "gold": on_grid(gold),
        "bond30": on_grid(b30),
        "bond5": on_grid(b5),
        "cash": on_grid(c01),
    }, index=grid)
    print(P.head(2)); print(P.tail(2))

    out = {"window": {"start": str(t0.date()), "end": str(t1.date()), "weeks": int(len(grid))},
           "assets_last": {c: float(P[c].iloc[-1]) for c in P.columns},
           "rule": {}, "static": {}, "long_window": {}}
    for c in ["hs300", "gold", "bond30", "bond5", "cash"]:
        out["static"][c] = metrics(P[c].values)

    portfolios = {
        "permanent_annual": ({"hs300": .25, "bond30": .25, "gold": .25, "cash": .25}, "annual"),
        "permanent_monthly": ({"hs300": .25, "bond30": .25, "gold": .25, "cash": .25}, "monthly"),
        "permanent_5y_annual": ({"hs300": .25, "bond5": .25, "gold": .25, "cash": .25}, "annual"),
        "allweather_monthly": ({"hs300": .30, "bond30": .40, "bond5": .15, "gold": .15}, "monthly"),
        "allweather_annual": ({"hs300": .30, "bond30": .40, "bond5": .15, "gold": .15}, "annual"),
        "p6040_monthly": ({"hs300": .60, "bond30": .40}, "monthly"),
    }
    for k, (w, rb) in portfolios.items():
        nav = sim_static(w, P, rb)
        out["static"][k] = metrics(nav)
        out["static"][k]["weights"] = w; out["static"][k]["rebal"] = rb

    # 用户规则 V4 周频
    res = mono.run_flex_monthly({c: cs[c] for c in V4}, {c: cl[c] for c in V4}, grid, d_ret, bm,
                                wD=0.20, floor=0.10, buy_tiers=BUY, sell_tiers=SELL, N=N_SELL,
                                unit=WEEKLY_UNIT, monthly_add=MONTHLY_ADD, cadence="W", keep_nav=True)
    rnav = np.array(res.pop("_nav"), dtype=float)
    rm = metrics(rnav); rm.update({k: v for k, v in res.items() if k in ("eq_avg", "eq_max", "irr", "end", "invested")})
    # corr with hs300 weekly returns
    rr = rnav[1:] / rnav[:-1] - 1.0
    hr = P["hs300"].values[1:] / P["hs300"].values[:-1] - 1.0
    rm["corr_hs300"] = float(np.corrcoef(rr, hr)[0, 1])
    out["rule"]["V4_weekly"] = rm
    print("RULE", json.dumps({k: rm[k] for k in ("cagr","mdd","vol","sharpe","eq_avg","irr","corr_hs300")}, ensure_ascii=False))

    for k in ["hs300", "gold", "bond30", "bond5", "cash", "permanent_annual", "permanent_monthly", "permanent_5y_annual", "allweather_monthly", "allweather_annual", "p6040_monthly"]:
        m = out["static"][k]
        print(k, "cagr %.2f%% mdd %.1f%% vol %.1f%% sharpe %.2f" % (m["cagr"]*100, m["mdd"]*100, m["vol"]*100, m["sharpe"]))

    # 长窗口（2014-01-03 ~ 2026-11-27）：经典组合
    grid_l = pd.date_range(pd.Timestamp("2014-01-03"), fx.END, freq="W-FRI")
    pe = ivb.load_pe("SH000300"); pb = ivb.load_pb("SH000300"); close = ivb.load_close("SH000300")
    vs = "broad"
    for x in ivb.load_web_indices():
        if ivb.strip_prefix(x.get("code", "")) == "000300":
            vs = x.get("vstyle", vs); break
    _, cl_l, _ = v9.prepare([("SH000300", "沪深300", "宽基", vs, pe, pb, close)], grid_l, "tr")
    Pl = pd.DataFrame({"hs300": cl_l["SH000300"] / float(cl_l["SH000300"].iloc[0]),
                       "gold": on_grid_l(gold, grid_l), "bond30": on_grid_l(b30, grid_l),
                       "bond5": on_grid_l(b5, grid_l), "cash": on_grid_l(c01, grid_l)}, index=grid_l)
    globals()["grid"] = grid_l
    for k, (w, rb) in portfolios.items():
        nav = sim_static(w, Pl, rb)
        out["long_window"][k] = metrics(nav)
    for c in Pl.columns:
        out["long_window"][c] = metrics(Pl[c].values)
    for k in ["hs300", "gold", "permanent_annual", "permanent_monthly", "allweather_monthly", "p6040_monthly"]:
        m = out["long_window"][k]
        print("LONG", k, "cagr %.2f%% mdd %.1f%% vol %.1f%% sharpe %.2f" % (m["cagr"]*100, m["mdd"]*100, m["vol"]*100, m["sharpe"]))
    # 用户规则 V4 周频 扩展窗口 2014-01-03..END（历史不足 10 年用扩展窗口；非正式口径，仅稳健性）
    cs_l, cl_l2, _lab, _dr, _dn = fxm.load_universe(grid_l)
    _V4 = [c for c in V4 if c in cl_l2]
    _res = mono.run_flex_monthly({c: cs_l[c] for c in _V4}, {c: cl_l2[c] for c in _V4}, grid_l, d_ret, bm,
                                 wD=0.20, floor=0.10, buy_tiers=BUY, sell_tiers=SELL, N=N_SELL,
                                 unit=WEEKLY_UNIT, monthly_add=MONTHLY_ADD, cadence="W", keep_nav=True)
    _nav = np.array(_res.pop("_nav"), dtype=float)
    _rm = metrics(_nav); _rm.update({k: _res[k] for k in ("eq_avg", "eq_max", "irr", "end", "invested")})
    _rr = _nav[1:] / _nav[:-1] - 1.0
    _hr = Pl["hs300"].values[1:] / Pl["hs300"].values[:-1] - 1.0
    _rm["corr_hs300"] = float(np.corrcoef(_rr, _hr)[0, 1])
    out["rule_long"] = _rm
    print("RULE_LONG", json.dumps({k: _rm[k] for k in ("cagr","mdd","vol","sharpe","eq_avg","irr","corr_hs300")}, ensure_ascii=False))
    out["long_window"]["_window"] = {"start": str(grid_l[0].date()), "end": str(grid_l[-1].date()), "weeks": len(grid_l)}
    out["long_window"]["_note"] = "hs300 TR from v9.prepare(single); gold=Sina 518880 close; bonds=cbond wealth indices"

    (ROOT / "docs" / "classic_portfolio_compare_result.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print("saved")

def on_grid_l(s, grid_l):
    x = s.reindex(grid_l, method="ffill").astype(float)
    return x / x.iloc[0]

if __name__ == "__main__":
    main()

