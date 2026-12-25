# -*- coding: utf-8 -*-
"""拉取「经典组合对照」所需外部数据（联网，换机后跑一次即可）。
   黄金 518880 日线（新浪；失败回退东财 hfq，统一为 date/close）
   中债国债财富指数 30Y/10Y/5Y/0-1Y（akshare bond_treasury_index_cbond）
   输出 data/cache/classic_*.pkl（data/cache 被 gitignore，不入库）
用法: .venv\Scripts\python.exe scripts\fetch_classic_assets.py
"""
import time
from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "data" / "cache"
CACHE.mkdir(parents=True, exist_ok=True)
GOLD_PKL = CACHE / "classic_gold_518880_sina_raw.pkl"


def _try(fn, times=2, label=""):
    for i in range(times):
        try:
            return fn()
        except Exception as e:
            print(label, "attempt", i, type(e).__name__, str(e)[:100])
            time.sleep(3)
    return None


def fetch_gold(ak):
    g = _try(lambda: ak.fund_etf_hist_sina(symbol="sh518880"), label="gold_sina")
    if g is not None and len(g) and "close" in g.columns:
        g.to_pickle(GOLD_PKL)
        print("gold saved (sina)", len(g))
        return
    g = _try(lambda: ak.fund_etf_hist_em(symbol="518880", period="daily", start_date="20130101",
                                         end_date="20261231", adjust="hfq"), label="gold_em")
    if g is not None and len(g):
        pd.DataFrame({"date": g["日期"], "close": g["收盘"]}).to_pickle(GOLD_PKL)
        print("gold saved (em hfq)", len(g))
        return
    print("gold FAILED")


def fetch_bonds(ak):
    for per, name in [("30Y", "cbond_30y_wealth"), ("10Y", "cbond_10y_wealth"), ("5Y", "cbond_5y_wealth"),
                      ("0-1Y", "cbond_0_1y_wealth")]:
        d = _try(lambda per=per: ak.bond_treasury_index_cbond(indicator="财富", period=per), label=per)
        if d is None or len(d) == 0:
            print("FAIL", per)
            continue
        s = pd.DataFrame({"date": d.iloc[:, 0].astype(str), "value": d.iloc[:, -1].astype(float)})
        s.to_pickle(CACHE / f"classic_{name}.pkl")
        print("saved", name, len(s), str(s["date"].iloc[-1])[:10])


def main():
    import akshare as ak
    fetch_gold(ak)
    fetch_bonds(ak)


if __name__ == "__main__":
    main()
