# -*- coding: utf-8 -*-
"""市场情绪「资金面」指标替代方案对比（2026-12-17，M1 口径风险审计）。

背景：M1-M2 剪刀差 2025-01 起 M1 统计口径调整（纳入个人活期存款等），
5 年分位混用新旧口径；核心权重 15%。本脚本用同一套其余指标（ERP/两融/
官方50ETF ATM IV）+ 同一 5 年分位，对比：
  m1m2      M1-M2 剪刀差（现行，含 2025 口径断裂）
  m2        M2 同比（稳定口径，但语义变成广义货币）
  m1        M1 同比（仍含口径断裂）
  loan12yoy 新增人民币贷款 12 个月滚动同比（稳定口径，信用脉冲）

运行（仓库根）：.venv/Scripts/python -X utf8 scripts/market_funding_alt.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import akshare as ak
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from fundscorer import market as MK  # noqa: E402


def main() -> int:
    MK._REFRESH[0] = False
    pe, close, real_last = MK._fetch_pe_close()
    bond = MK._fetch_bond10()
    mm = MK._fetch_m1m2()
    margin = MK._fetch_margin()
    ivix = MK._fetch_ivix()
    cut = pd.Timestamp(real_last)
    ivix = ivix[ivix.index <= cut]
    erp = (1.0 / pe.replace(0, pd.NA)
           - bond.reindex(pe.index, method="ffill") / 100.0).dropna()

    cred = ak.macro_china_new_financial_credit().copy()
    cred["dt"] = pd.to_datetime(
        cred["月份"].astype(str).str.replace("年", "-").str.replace("月份", "-01"),
        errors="coerce")
    cred = cred.dropna(subset=["dt"]).sort_values("dt")
    loan = pd.to_numeric(cred["当月"], errors="coerce")
    loan.index = cred["dt"].values
    loan = loan.dropna()
    roll = loan.rolling(12).sum()
    loan12 = (roll / roll.shift(12) - 1) * 100

    months = pe.resample("ME").last().dropna().index
    cm = close.resample("ME").last().dropna()
    fwd = (cm.shift(-12) / cm - 1) * 100
    weights = {"erp": 0.40, "margin": 0.25, "iv": 0.20, "alt": 0.15}

    def score(core, when):
        h = {}
        for k, s in core.items():
            invert = k in ("erp", "iv")
            h[k] = MK._heat_of(MK._interp_pct(s, when, 5), invert=invert)
        num = den = 0.0
        for k, v in h.items():
            if v is not None:
                num += v * weights[k]
                den += weights[k]
        return round(num / den, 1) if den else None

    alts = {"m1m2": mm["scissor"], "m2": mm["m2"], "m1": mm["m1"], "loan12yoy": loan12}
    print("name       last      pct5   heat   now   rho     top_n  top_med  top_wr  low_n")
    for name, alt in alts.items():
        core = {"erp": erp, "margin": margin, "iv": ivix, "alt": alt}
        rows = [(w, score(core, w), fwd.get(w, float("nan"))) for w in months]
        df = pd.DataFrame(rows, columns=["m", "sc", "fwd"]).dropna(subset=["sc", "fwd"])
        df = df[df["m"] >= pd.Timestamp("2020-02-01")]
        rho = df["sc"].rank().corr(df["fwd"].rank())
        p = MK._pct_rank(alt, 5)
        h = MK._heat_of(p, invert=False)
        cur = score(core, close.index.max())
        top = df[df["sc"] >= 80]["fwd"]
        low = df[df["sc"] <= 20]["fwd"]
        print(f"{name:10s} {float(alt.iloc[-1]):8.2f}  {str(p):6s} {str(h):6s} "
              f"{str(cur):5s} {rho:+.3f}  {len(top):5d}  "
              f"{(top.median() if len(top) else float('nan')):+6.1f}%  "
              f"{(100 * (top > 0).mean() if len(top) else float('nan')):5.0f}%  "
              f"{len(low):5d}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
