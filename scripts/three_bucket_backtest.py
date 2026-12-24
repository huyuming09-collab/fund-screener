# -*- coding: utf-8 -*-
"""三仓组合回测：红利+自由现金流 / 债仓(含弹药) / 低估定投股票（研究稿，2026-12-24）

为什么有这个脚本
----------------
用户提出的组合口径是「整体 = 红利+自由现金流 / 债 / 股 三部分」，债有固定底仓
10%~20% 并兼作弹药库、结余优先进债仓；低估定投股票按估值给定投倍数。
现有 docs/23、24 回测的是「债券/A股核心/红利/海外」四桶，docs/25 是红利低波+纯债+
固收+ 的静态矩阵，docs/28 是 55%权益/35%债券/10%弹药——**都不是用户这个三仓口径**。
本脚本补这一块：把用户的三仓结构和动态规则写成可回测的预登记规则，跑历史对照。

预登记口径（本脚本任何结果都不得回头改这些定义）
--------------------------------------------------
【三仓】四个账户，三大块：
  D  红利+自由现金流：中证红利(000922) 与 中证全指自由现金流(932365) 各半，月内再平衡
  B  债仓·纯债：中债新综合财富指数，扣 0.50%/年持续费用
  A  债仓·弹药：现金类，按 1.50%/年计息（无货基净值缓存，用常数，另跑 2.50% 敏感性）
  E  低估定投股票：见 EQUITY_VARIANTS

【基准比例 SAA】三档（研究参考值，**不是生产参数**，可覆盖）：
  B0 平衡（默认） D25 / 纯债35 / 弹药10 / 股30   → 总权益 55%
  B1 防守         D20 / 纯债45 / 弹药10 / 股25   → 总权益 45%
  B2 进取         D30 / 纯债25 / 弹药10 / 股35   → 总权益 65%

【动态规则】（逐条预登记，编号固定）
  R1 情绪TAA：市场情绪综合分 → t ∈ {+10,+5,0,−5,−10}pp（<20/<40/<60/<80/其余），
     作用于总权益预算；单月目标变化 ≤5pp；|t|≤10；信号缺失 t=0（不补造）。
     方向分配：t>0 时增量 60% 给股、40% 给 D；t<0 时减量 60% 从股、40% 从 D
     ——体现用户「红利变化不大」的要求。
  R2 红利天气：天气分 ≥70 → D +2pp、股 −2pp；<30 → 反向；其余 0。总权益不变。
     注意：此处天气作用在「红利+自由现金流」整桶上，与 docs/23 只调纯红利不同。
  R3 弹药投放：弹药常备 10%；情绪分 ≤30 **连续 2 个月**后，每月从弹药转 5pp 给股仓，
     直至弹药降至 5%；情绪分 >50 **连续 2 个月**后，每月从股仓转回弹药 5pp 至 10%。
     （docs/28 滞回 H1 口径）
  R4 债仓底仓：纯债+弹药合计下限 15%；若目标低于此，截断并把差额加到股仓。
  R5 结余优先进债仓：每月新增现金（= 初始资产的 1%/12）优先买债仓直至其达标，
     剩余投入「低于目标最多」的仓；若债仓已达标则投入偏离目标负值最大的仓。

【对照】
  C0 静态 B0（无动态、弹药仍按目标持有）
  C1 静态 B1、C2 静态 B2
  C3 两仓 60/40（股60 / 债40），最简对照
  C4 静态 B0 但弹药收益 2.50%/年（敏感性）

【成本与再平衡】单边交易成本 0.30%；季末再平衡；非季末任一账户偏离目标 ≥5pp 才
  再平衡。不计个人所得税、申购费折扣、QDII 溢价、最小交易额。同 docs/24 口径。

【样本】主样本 2015-05-31 ~ 2026-11-30（与 docs/24 一致）。情绪分需 5 年分位，
  官方 ATM IV 连续史自 2015-02 起，故动态从 2015-05 起计。
  分段另报 2015-05~2020-12 与 2021-01~2026-11。

【已声明的代理缺陷】（不得当作真实可投资历史）
  1. 中证全指自由现金流 932365 的 2014~2024 段是指数发布后回溯计算，非当时可投资；
     真实自由现金流指数基金 2025 年才成立。另跑「D 全用中证红利」的稳健性变体。
  2. 中证红利/中证全指自由现金流缓存为价格指数，按年化股息率（红利 4.5%、FCF 3.0%）
     折算补回近似全收益。
  3. 弹药按常数计息，无真实货基净值缓存；docs/28 已记录 2013~2015 真实货基更高，
     会低估含弹药方案收益。
  4. 股仓代理是基金净值（110020/000248/000059/161025/164905/270042/000071），
     非指数全收益，已含各自费用。

用法
----
    .venv\\Scripts\\python.exe scripts\\three_bucket_backtest.py
    .venv\\Scripts\\python.exe scripts\\three_bucket_backtest.py --json docs\\three_bucket_result.json

只写研究产物，不改任何生产权重、阈值、红线，不接网页或周更。
"""
from __future__ import annotations

import argparse
import json
import os
import pickle
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "data", "cache")
sys.path.insert(0, ROOT)

BOND_FEE = 0.005          # 纯债持续费用假设 0.50%/年
AMMO_RATE = 0.015         # 弹药（现金类）计息 1.50%/年
AMMO_RATE_ALT = 0.025     # 敏感性 2.50%/年
DIV_YIELD_D = 0.045       # 中证红利 年化股息率近似
DIV_YIELD_FCF = 0.030     # 中证全指自由现金流 年化股息率近似
COST_ONEWAY = 0.003       # 单边交易成本
MONTHLY_INFLOW = 0.01 / 12.0   # 每月新增现金 = 初始资产的 1%/12
DRIFT_TRIGGER = 0.05      # 非季末再平衡触发带 5pp
BOND_FLOOR = 0.15         # 债仓（纯债+弹药）合计下限

START = pd.Timestamp("2015-05-31")
END = pd.Timestamp("2026-11-30")

WEIGHTS_MKT = {"erp": 0.40, "margin": 0.25, "ivix": 0.20, "m1m2": 0.15}

# 三档基准：(D, 纯债, 弹药, 股) —— 研究参考值，非生产参数
PROFILES = {
    "B0 平衡（默认）": {"D": 0.25, "B": 0.35, "A": 0.10, "E": 0.30},
    "B1 防守": {"D": 0.20, "B": 0.45, "A": 0.10, "E": 0.25},
    "B2 进取": {"D": 0.30, "B": 0.25, "A": 0.10, "E": 0.35},
}

KEYS = ("D", "B", "A", "E")


# ---------------------------------------------------------------- 数据装载


def _nav_series(code: str) -> pd.Series:
    p = os.path.join(CACHE, f"nav_{code}.pkl")
    if not os.path.exists(p):
        raise FileNotFoundError(p)
    d = pd.read_pickle(p)
    s = pd.Series(d["nav"].to_numpy(), index=pd.to_datetime(d["date"]))
    return s.sort_index()


def _monthly_last(s: pd.Series) -> pd.Series:
    s = s.dropna().sort_index()
    s = s[~s.index.duplicated(keep="last")]
    return s.resample("ME").last().dropna()


def _fund_monthly_return(code: str) -> pd.Series:
    return _monthly_last(_nav_series(code)).pct_change()


def _index_close(cs_code: str) -> pd.Series | None:
    for kind in ("v2", "v1"):
        p = os.path.join(CACHE, f"eqcs_{kind}_{cs_code}.pkl")
        if os.path.exists(p):
            raw = pickle.load(open(p, "rb"))
            close = raw.get("close") or []
            if not close:
                return None
            data = {}
            for k, v in close:
                try:
                    data[pd.Timestamp(str(k))] = float(v)
                except Exception:
                    continue
            s = pd.Series(data).sort_index()
            return s[~s.index.duplicated(keep="last")]
    return None


def _index_monthly_total_return(cs_code: str, div_yield: float) -> pd.Series | None:
    """价格指数 → 近似全收益：月收益率 = 价格收益率 + 股息率/12。"""
    s = _index_close(cs_code)
    if s is None or s.dropna().empty:
        return None
    m = _monthly_last(s)
    r = m.pct_change().dropna()
    return r + div_yield / 12.0


def load_asset_returns(div_proxy: str = "index") -> tuple[pd.DataFrame, list[str]]:
    """返回 (月度收益表, 代理说明)。div_proxy='index' 用中证红利+FCF指数；'fund' 用090010代理红利。"""
    notes = []
    # --- D 红利+自由现金流
    div_idx = _index_monthly_total_return("000922", DIV_YIELD_D)
    fcf_idx = _index_monthly_total_return("932365", DIV_YIELD_FCF)
    if div_proxy == "fund":
        div_part = _fund_monthly_return("090010")
        notes.append("红利半边用 090010 基金复权净值（真实全收益）")
    else:
        div_part = div_idx
        notes.append("红利半边用中证红利价格指数 + 4.5%/年 股息补回（近似全收益）")
    notes.append("自由现金流半边用中证全指自由现金流 932365 价格指数 + 3.0%/年 股息补回；"
                 "该指数 2014~2024 段为发布后回溯计算，非当时可投资")
    # FCF 与红利各自可得后才等权；FCF 缺的早期只用红利，并显式记录
    if fcf_idx is None or fcf_idx.empty:
        D = div_part
        notes.append("FCF 指数不可得，D 只用红利")
    else:
        common = div_part.index.intersection(fcf_idx.index)
        D = (0.5 * div_part.reindex(common) + 0.5 * fcf_idx.reindex(common)).dropna()
        notes.append(f"D 等权区间 {common.min().date()} ~ {common.max().date()}")

    # --- B 纯债（中债新综合财富，扣费用）
    bw = pd.read_pickle(os.path.join(CACHE, "bond_index_wealth.pkl"))
    bs = pd.Series(bw["value"].to_numpy(), index=pd.to_datetime(bw["date"])).sort_index()
    bond_gross = _monthly_last(bs).pct_change()
    B = (1.0 + bond_gross) / (1.0 + BOND_FEE) ** (1.0 / 12.0) - 1.0
    notes.append("纯债用中债新综合财富指数 − 0.50%/年费用假设")

    # --- A 弹药（常数计息，无货基缓存）
    A = pd.Series(AMMO_RATE / 12.0, index=B.index, name="A")
    notes.append(f"弹药按常数 {AMMO_RATE:.2%}/年 计息（无货基净值缓存）")

    # --- E 低估定投股票
    wide = _fund_monthly_return("110020")
    sat_codes = ["000248", "000059", "161025", "164905"]
    sat = pd.concat({c: _fund_monthly_return(c) for c in sat_codes}, axis=1).mean(axis=1)
    ov = 0.5 * _fund_monthly_return("270042") + 0.5 * _fund_monthly_return("000071")
    E1 = wide
    E2 = 0.60 * wide + 0.25 * sat + 0.15 * ov
    notes.append("E1=沪深300联接110020 单代理；E2=宽基60%+行业卫星等权(000248/000059/161025/164905)25%+海外(270042/000071)15%")

    df = pd.concat({"D": D, "B": B, "A": A, "E1": E1, "E2": E2}, axis=1)
    return df.dropna(subset=["D", "B", "A"]), notes


# ---------------------------------------------------------------- 信号（时点、无前视）


def _pairs_to_series(pairs):
    data = {}
    for d, v in pairs or []:
        try:
            data[pd.Timestamp(str(d))] = float(v)
        except Exception:
            continue
    s = pd.Series(data).sort_index()
    return s[~s.index.duplicated(keep="last")]


def _pct_at(s: pd.Series, asof: pd.Timestamp, years: int = 5, fresh_days: int = 35) -> float | None:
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


def load_signal_series() -> pd.DataFrame:
    """市场情绪综合分 + 红利天气分，月末时点值，仅用 ≤月末可见数据。"""
    from fundscorer import market as mk

    pe, _close, _real_last = mk._fetch_pe_close()
    bond10 = mk._fetch_bond10()
    mm = mk._fetch_m1m2()
    margin = mk._fetch_margin()
    ivix = mk._fetch_ivix()
    erp = (1.0 / pe.replace(0, pd.NA) - bond10.reindex(pe.index, method="ffill") / 100.0).dropna()

    # M1-M2 统一滞后到下月 15 日（避免月末值被同月末提前使用）
    rel = mm.index.to_period("M").to_timestamp("M") + pd.Timedelta(days=15)
    sc = pd.Series(mm["scissor"].to_numpy(), index=rel).sort_index()
    sc = sc[~sc.index.duplicated(keep="last")].astype(float)

    # 红利天气：中证红利 股息率水平50% + 点位反向分位25% + 股息率分位25%（5年滚动，同 docs/23/24 预登记）
    dyr_p = os.path.join(CACHE, "lxdyr_v1_SH000922.pkl")
    dyr = _pairs_to_series(pickle.load(open(dyr_p, "rb"))) * 100.0 if os.path.exists(dyr_p) else None
    close = _index_close("000922")

    idx = pd.date_range("2013-01-31", END, freq="ME")
    rows = []
    for d in idx:
        p_erp = _pct_at(erp, d)
        p_margin = _pct_at(margin, d)
        p_iv = _pct_at(ivix, d)
        p_mm = _pct_at(sc, d, fresh_days=45)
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
            den = sum(WEIGHTS_MKT[k] for k in heats)
            score = round(sum(WEIGHTS_MKT[k] * h for k, h in heats.items()) / den, 1)

        wscore = None
        if dyr is not None and close is not None:
            common = dyr.index.intersection(close.index)
            common = common[common <= d]
            if len(common):
                t = common[-1]
                if (d - t).days <= 35:
                    w1 = dyr[(dyr.index <= t) & (dyr.index >= t - pd.Timedelta(days=1825))].dropna()
                    c1 = close[(close.index <= t) & (close.index >= t - pd.Timedelta(days=1825))].dropna()
                    if len(w1) >= 100 and len(c1) >= 100:
                        yscore = _yield_score(float(dyr[t])) * 10.0
                        pos = float((c1 <= float(close[t])).mean() * 100.0)
                        yp = float((w1 <= float(dyr[t])).mean() * 100.0)
                        wscore = 0.50 * yscore + 0.25 * (100.0 - pos) + 0.25 * yp
        rows.append({"date": d, "score": score, "weather": wscore})
    return pd.DataFrame(rows).set_index("date")


def _yield_score(v: float) -> float:
    pts = [(3.0, 0), (3.5, 1.5), (4.0, 3), (4.5, 4.5), (5.0, 7), (6.0, 8.5), (7.0, 10)]
    if v <= pts[0][0]:
        return 0.0
    for (x0, y0), (x1, y1) in zip(pts[:-1], pts[1:]):
        if v <= x1:
            return y0 + (v - x0) / (x1 - x0) * (y1 - y0)
    return 10.0


def _sentiment_tilt(score) -> float:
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


def _weather_tilt(score) -> float:
    if score is None or pd.isna(score):
        return 0.0
    if score >= 70:
        return 2.0
    if score < 30:
        return -2.0
    return 0.0


# ---------------------------------------------------------------- 目标权重


def build_targets(
    base: dict,
    sig: pd.DataFrame,
    *,
    dynamic: bool = True,
    weather_on: bool = True,
    ammo_on: bool = True,
    bond_floor: float = BOND_FLOOR,
    sentiment_scale: float = 1.0,
) -> pd.DataFrame:
    """预登记规则 R1~R4。返回各月末目标权重（D/B/A/E，合计恒为1）。"""
    dates = sig.index
    n = len(dates)
    raw_t = sig["score"].map(_sentiment_tilt).astype(float) if dynamic else pd.Series(0.0, index=dates)
    raw_w = (sig["weather"].map(_weather_tilt).astype(float)
             if (dynamic and weather_on) else pd.Series(0.0, index=dates))

    # R1：单月目标变化 ≤5pp，|t| ≤10
    tilt = []
    prev = 0.0
    for v in raw_t:
        v = float(np.clip(float(v) * sentiment_scale, prev - 5.0, prev + 5.0))
        v = float(np.clip(v, -10.0, 10.0))
        tilt.append(v)
        prev = v

    # R3：弹药滞回投放
    ammo_shift = []          # 当月应从弹药移给股仓的累计 pp（正=投放，负=回补）
    deployed = 0.0
    cold_run = 0
    hot_run = 0
    for d in dates:
        s = sig.loc[d, "score"]
        if dynamic and ammo_on and not pd.isna(s):
            if s <= 30:
                cold_run += 1
                hot_run = 0
            elif s > 50:
                hot_run += 1
                cold_run = 0
            else:
                cold_run = 0
                hot_run = 0
            if cold_run >= 2 and deployed < 5.0:
                deployed = min(5.0, deployed + 5.0)
            elif hot_run >= 2 and deployed > 0.0:
                deployed = max(0.0, deployed - 5.0)
        ammo_shift.append(deployed)

    outs = []
    for i, d in enumerate(dates):
        t = tilt[i]
        w = float(np.clip(raw_w.iloc[i], -2.0, 2.0))
        dep = ammo_shift[i] / 100.0 if (dynamic and ammo_on) else 0.0

        D = base["D"]
        B = base["B"]
        A = base["A"]
        E = base["E"]
        if dynamic:
            # R1：t>0 加权益（60%股 / 40% D）；t<0 减权益（60%从股 / 40%从 D）
            if t > 0:
                E += 0.60 * t / 100.0
                D += 0.40 * t / 100.0
            elif t < 0:
                E += 0.60 * t / 100.0
                D += 0.40 * t / 100.0
                if E < 0:
                    D += E
                    E = 0.0
                if D < 0:
                    E += D
                    D = 0.0
            # R2：天气在 D 与 E 之间转移，总权益不变
            D += w / 100.0
            E -= w / 100.0
            # R3：弹药投放/回补
            E += dep
            A -= dep
        # R4：债仓底仓下限（纯债+弹药），差额加到股
        if B + A < bond_floor:
            gap = bond_floor - (B + A)
            B += gap
            E -= gap
        # 兜底：任何账户不为负；若为负则从其他账户按比例扣回
        vals = {"D": D, "B": B, "A": A, "E": E}
        for _ in range(3):
            neg = {k: v for k, v in vals.items() if v < 0}
            if not neg:
                break
            short = -sum(neg.values())
            for k in neg:
                vals[k] = 0.0
            pos = {k: v for k, v in vals.items() if v > 0}
            tot = sum(pos.values())
            if tot <= 0:
                break
            for k in pos:
                vals[k] = max(0.0, vals[k] - short * pos[k] / tot)
        tot = sum(vals.values())
        vals = {k: v / tot for k, v in vals.items()}
        outs.append(vals)
    return pd.DataFrame(outs, index=dates)


# ---------------------------------------------------------------- 模拟


def simulate(
    returns: pd.DataFrame,
    targets: pd.DataFrame,
    *,
    equity_col: str = "E2",
    start: pd.Timestamp = START,
    end: pd.Timestamp = END,
    ammo_rate: float = AMMO_RATE,
    monthly_inflow: float = MONTHLY_INFLOW,
    dynamic_cashflow: bool = True,
) -> dict:
    """月频模拟。

    **同时返回两条净值线，两种口径必须分开看**（同 docs/30 的教训）：
      - `nav`      含每月新增现金 → 回答「我每月投一笔，最后有多少钱」（资金路径）；
      - `nav_twr`  无新增现金     → 回答「这个策略本身赚多少、风险多大」（时间加权收益 TWR）。

    早期版本只返回含流入的一条，把「投入本金」算进了收益，使 CAGR 虚高约 +0.9pp
    （100% 权益实测 4.58% vs 3.66%）。绩效指标一律用 `nav_twr`；
    「结余优先进债仓」（R5）只在含流入的那条里起作用。
    """
    nav_flow = _simulate_once(returns, targets, equity_col=equity_col, start=start, end=end,
                              ammo_rate=ammo_rate, monthly_inflow=monthly_inflow,
                              dynamic_cashflow=dynamic_cashflow)
    if dynamic_cashflow and monthly_inflow > 0:
        nav_twr = _simulate_once(returns, targets, equity_col=equity_col, start=start, end=end,
                                 ammo_rate=ammo_rate, monthly_inflow=0.0, dynamic_cashflow=False)
    else:
        nav_twr = nav_flow
    return {"nav": nav_flow["nav"], "weights": nav_flow["weights"],
            "nav_twr": nav_twr["nav"], "weights_twr": nav_twr["weights"],
            "turnover_oneway_annual": nav_flow["turnover_oneway_annual"],
            "inflow_total": nav_flow["inflow_total"],
            "contributed": nav_flow["contributed"]}


def _simulate_once(
    returns: pd.DataFrame,
    targets: pd.DataFrame,
    *,
    equity_col: str,
    start: pd.Timestamp,
    end: pd.Timestamp,
    ammo_rate: float,
    monthly_inflow: float,
    dynamic_cashflow: bool,
) -> dict:
    r = returns.copy()
    r["E"] = r[equity_col]
    r["A"] = ammo_rate / 12.0          # 允许敏感性覆盖弹药收益率
    r = r[["D", "B", "A", "E"]].dropna()
    idx = r.index[(r.index >= start) & (r.index <= end)]
    if len(idx) < 24:
        raise ValueError(f"样本太短：{len(idx)}")

    tg = targets.reindex(idx).ffill()
    # 首月建仓成本
    w = tg.iloc[0].to_dict()
    cash = 1.0
    units = {k: w[k] * cash * (1.0 - COST_ONEWAY) for k in KEYS}
    nav = []
    turnover = 0.0
    inflow_total = 0.0

    for i, d in enumerate(idx):
        if i > 0:
            for k in KEYS:
                units[k] *= (1.0 + float(r.loc[d, k]))
        total = sum(units.values())
        inflow = 0.0
        # i==0 是建仓月，初始本金已是 1.0，不再叠加当月结余；结余从第 2 个月起计入。
        # 早期版本在建仓月也加了流入，使「投入本金」比声明口径多算一个月。
        if dynamic_cashflow and monthly_inflow > 0 and i > 0:
            inflow = monthly_inflow * 1.0
            inflow_total += inflow
            # R5：结余优先进债仓（纯债+弹药），达标后补最低仓
            tgt = tg.iloc[i].to_dict()
            bond_now = units["B"] + units["A"]
            bond_tgt = (tgt["B"] + tgt["A"]) * (total + inflow)
            if bond_now < bond_tgt - 1e-12:
                gap = bond_tgt - bond_now
                add = min(gap, inflow)
                # 债仓内部按目标比例分给纯债与弹药
                b_share = tgt["B"] / max(tgt["B"] + tgt["A"], 1e-12)
                units["B"] += add * b_share * (1.0 - COST_ONEWAY)
                units["A"] += add * (1 - b_share)
                inflow -= add
            if inflow > 1e-12:
                tgt_val = {k: tgt[k] * (total + inflow) for k in KEYS}
                gaps = {k: tgt_val[k] - units[k] for k in KEYS}
                k = max(gaps, key=lambda x: gaps[x])
                units[k] += inflow * (1.0 - COST_ONEWAY)
            total = sum(units.values())

        # 再平衡：季末强制；非季末任一账户偏离目标 ≥5pp 才触发
        tgt = tg.iloc[i].to_dict()
        drift = max(abs(units[k] / total - tgt[k]) for k in KEYS)
        if (d.month in (3, 6, 9, 12) and i > 0) or drift >= DRIFT_TRIGGER:
            new_units = {}
            for k in KEYS:
                new_units[k] = tgt[k] * total
            # 交易额（双边）：Σ|目标-当前|；单边换手额为其一半。
            # 成本只对【实际交易额】收取：卖出腿与买入腿各付一次单边成本，
            # 与 alloc_backtest.py 的 `nav *= 1.0 - cost * turn` 同一口径。
            # 2026-12-24 修：原写法对【全部资产】收 COST_ONEWAY，使每次再平衡
            # 都扣掉整个组合的 0.30%（11.5 年累计 16.11% 本金，实际应 0.32%），
            # 静态平衡组合年化被低估约 1.24pp/年（3.23% → 4.43%）。
            traded = sum(abs(new_units[k] - units[k]) for k in KEYS)
            moved = traded / 2.0
            turnover += moved / total if total > 0 else 0.0
            fee = traded * COST_ONEWAY
            scale = (total - fee) / total if total > 0 else 1.0
            units = {k: new_units[k] * scale for k in KEYS}
            total = sum(units.values())
        nav.append({"date": d, "nav": total, **{f"w_{k}": units[k] / total for k in KEYS}})

    df = pd.DataFrame(nav).set_index("date")
    return {"nav": df["nav"], "weights": df[[f"w_{k}" for k in KEYS]],
            "turnover_oneway_annual": turnover / max(len(idx) / 12.0, 1e-9),
            "inflow_total": inflow_total,
            "contributed": 1.0 + inflow_total}


def metrics(nav: pd.Series, start: pd.Timestamp, end: pd.Timestamp) -> dict:
    nav = nav.dropna()
    nav = nav[(nav.index >= start) & (nav.index <= end)]
    if len(nav) < 24:
        return {}
    total_ret = float(nav.iloc[-1] / nav.iloc[0] - 1.0)
    years = (nav.index[-1] - nav.index[0]).days / 365.25
    cagr = (1.0 + total_ret) ** (1.0 / years) - 1.0 if years > 0 else float("nan")
    mr = nav.pct_change().dropna()
    vol = float(mr.std() * np.sqrt(12.0))
    peak = nav.cummax()
    dd = nav / peak - 1.0
    mdd = float(dd.min())
    # 修复月数
    trough = dd.idxmin()
    after = dd.loc[trough:]
    rec = after[after >= -1e-12]
    repair = int((rec.index[0] - trough).days / 30.4) if len(rec) else None
    sharpe = float((cagr - 0.015) / vol) if vol > 0 else float("nan")
    calmar = float(cagr / abs(mdd)) if mdd < 0 else float("nan")
    # 最差10年滚动
    w10 = nav / nav.shift(120) - 1.0
    w10 = w10.dropna()
    worst10 = float((1.0 + w10.min()) ** (1 / 10.0) - 1.0) if len(w10) else None
    share8 = float(((1.0 + w10) ** (1 / 10.0) - 1.0 >= 0.08).mean()) if len(w10) else None
    return {"cagr": cagr, "vol": vol, "mdd": mdd, "repair_m": repair, "sharpe": sharpe,
            "calmar": calmar, "worst_10y": worst10, "share_8pct": share8, "years": years}


# ---------------------------------------------------------------- 主流程


def start_sensitivity(div_proxy: str = "index", equity_col: str = "E2", ammo_rate: float = AMMO_RATE) -> list[dict]:
    """起点敏感性：同一静态 B0 方案，从不同月份起步。

    为什么必须做：主样本 2015-05-31 起步，2 周后就是 2015-06 股灾，
    开头即 -17% 会永久拖累全期 CAGR（后续 10 年滚动窗口看起来好得多）。
    只报一个起点会把「入场时点运气」当成「策略能力」。"""
    rets, _notes = load_asset_returns(div_proxy=div_proxy)
    sig = load_signal_series()
    base = PROFILES["B0 平衡（默认）"]
    tg = build_targets(base, sig, dynamic=False)
    rows = []
    for s in ["2015-05-31", "2016-01-31", "2016-06-30", "2017-01-31", "2018-01-31",
              "2019-01-31", "2020-01-31", "2021-01-31", "2022-01-31", "2023-01-31"]:
        res = simulate(rets, tg, equity_col=equity_col, start=pd.Timestamp(s), end=END,
                       ammo_rate=ammo_rate)
        m = metrics(res["nav_twr"], pd.Timestamp(s), END)
        if m:
            m["start"] = s
            rows.append(m)
    return rows


def equity_sweep(div_proxy: str = "index", equity_col: str = "E2", ammo_rate: float = AMMO_RATE) -> list[dict]:
    """权益中枢扫描：把总权益从 30% 扫到 100%，其余按 债:弹药 = 3.5:1 分配，D:E 保持 45:55。
    回答「要多少权益中枢，历史样本才接近 8%」。**这是研究扫描，不是推荐**。"""
    rets, _notes = load_asset_returns(div_proxy=div_proxy)
    sig = load_signal_series()
    rows = []
    for eq in [0.30, 0.40, 0.45, 0.55, 0.65, 0.75, 0.85, 1.00]:
        # D 占权益的 45%，E 占 55%（与 B0 的 25:30 同比例）；剩余给债与弹药（弹药=剩余/4.5）
        D = eq * 0.4545
        E = eq * 0.5455
        rest = 1.0 - eq
        A = rest / 4.5
        B = rest - A
        tg = pd.DataFrame({"D": D, "B": B, "A": A, "E": E}, index=sig.index)
        res = simulate(rets, tg, equity_col=equity_col, ammo_rate=ammo_rate)
        m = metrics(res["nav_twr"], START, END)
        m["equity"] = eq
        m["last_weights"] = {k: float(res["weights_twr"][f"w_{k}"].iloc[-1]) for k in KEYS}
        rows.append(m)
    return rows


def _combine(res: dict) -> dict:
    """绩效指标一律取 TWR（无新增现金）；资金路径另给，两者分开不混。"""
    m = metrics(res["nav_twr"], START, END)
    m["turnover_oneway_annual"] = res["turnover_oneway_annual"]
    m["last_weights"] = {k: float(res["weights_twr"][f"w_{k}"].iloc[-1]) for k in KEYS}
    # 资金路径（含每月新增现金）——只回答「最后有多少钱」，不作收益率结论
    navf = res["nav"].dropna()
    if len(navf):
        m["path_contributed"] = float(res["contributed"])
        m["path_final"] = float(navf.iloc[-1])
        m["path_gain"] = float(navf.iloc[-1] / res["contributed"] - 1.0)
    return m


def run(div_proxy: str = "index", equity_col: str = "E2", ammo_rate: float = AMMO_RATE) -> dict:
    rets, notes = load_asset_returns(div_proxy=div_proxy)
    sig = load_signal_series()

    base_cases = {
        "C0 静态B0（无动态）": (PROFILES["B0 平衡（默认）"], dict(dynamic=False)),
        "D1 动态B0（R1~R5全开）": (PROFILES["B0 平衡（默认）"], dict(dynamic=True)),
        "D2 动态B0（关天气R2）": (PROFILES["B0 平衡（默认）"], dict(dynamic=True, weather_on=False)),
        "D3 动态B0（关弹药R3）": (PROFILES["B0 平衡（默认）"], dict(dynamic=True, ammo_on=False)),
        "D4 动态B0（情绪减半）": (PROFILES["B0 平衡（默认）"], dict(dynamic=True, sentiment_scale=0.5)),
        "C1 静态B1（防守）": (PROFILES["B1 防守"], dict(dynamic=False)),
        "D5 动态B1（防守）": (PROFILES["B1 防守"], dict(dynamic=True)),
        "C2 静态B2（进取）": (PROFILES["B2 进取"], dict(dynamic=False)),
        "D6 动态B2（进取）": (PROFILES["B2 进取"], dict(dynamic=True)),
    }

    out: dict = {"notes": notes, "proxy": div_proxy, "equity_col": equity_col,
                 "ammo_rate": ammo_rate, "cases": {}}
    for name, (base, kw) in base_cases.items():
        tg = build_targets(base, sig, **kw)
        res = simulate(rets, tg, equity_col=equity_col, ammo_rate=ammo_rate)
        out["cases"][name] = _combine(res)

    # 两仓 60/40 最简对照
    simple = pd.DataFrame({"D": 0.0, "B": 0.40, "A": 0.0, "E": 0.60}, index=sig.index)
    res = simulate(rets, simple, equity_col=equity_col, ammo_rate=ammo_rate)
    out["cases"]["C3 两仓60/40（最简对照）"] = _combine(res)

    # 分段（绩效口径仍用 TWR）
    out["segments"] = {}
    for name, (base, kw) in [("D1 动态B0（R1~R5全开）", (PROFILES["B0 平衡（默认）"], dict(dynamic=True))),
                             ("C0 静态B0（无动态）", (PROFILES["B0 平衡（默认）"], dict(dynamic=False)))]:
        tg = build_targets(base, sig, **kw)
        res = simulate(rets, tg, equity_col=equity_col, ammo_rate=ammo_rate)
        out["segments"][name] = {
            "2015-05~2020-12": metrics(res["nav_twr"], pd.Timestamp("2015-05-31"), pd.Timestamp("2020-12-31")),
            "2021-01~2026-11": metrics(res["nav_twr"], pd.Timestamp("2020-12-31"), pd.Timestamp("2026-11-30")),
        }
    return out


def _pct(x, d=2):
    return "—" if x is None or (isinstance(x, float) and (pd.isna(x))) else f"{x*100:.{d}f}%"


def main():
    ap = argparse.ArgumentParser(description="三仓组合回测（研究稿）")
    ap.add_argument("--json", dest="json_path", default=None, help="机器可读结果输出路径")
    ap.add_argument("--div-proxy", choices=["index", "fund"], default="index",
                    help="D 桶红利半边：index=中证红利价格指数+股息补回（默认）；fund=090010 基金净值")
    ap.add_argument("--equity", choices=["E1", "E2"], default="E2", help="股仓代理：E1=纯宽基；E2=宽基+行业卫星+海外")
    ap.add_argument("--ammo-rate", type=float, default=AMMO_RATE, help="弹药年化计息，默认 0.015")
    ap.add_argument("--sweep", action="store_true", help="额外输出权益中枢扫描（回答 8% 需要多少权益）")
    ap.add_argument("--start-sens", action="store_true", help="额外输出起点敏感性（入场时点运气）")
    args = ap.parse_args()

    out = run(div_proxy=args.div_proxy, equity_col=args.equity, ammo_rate=args.ammo_rate)

    print("=" * 96)
    print("三仓组合回测：红利+自由现金流 / 债仓(含弹药) / 低估定投股票（研究稿，不改生产规则）")
    print("=" * 96)
    print(f"样本 {START.date()} ~ {END.date()}｜股仓代理 {args.equity}｜弹药计息 {args.ammo_rate:.2%}/年｜"
          f"红利半边代理 {args.div_proxy}")
    print("口径：单边成本 0.30%；季末再平衡、非季末偏离≥5pp 触发；债仓底仓下限 15%；每月新增现金=初始资产 1%/12")
    print("**下表 CAGR/波动/回撤/Sharpe 一律为 TWR（不含每月新增现金）**；末列「资金路径」为含流入的实际倍数，两者不可混读")
    print("代理缺陷：" + "；".join(out["notes"]))
    print()
    hdr = f"{'方案':<26}{'CAGR':>8}{'波动':>8}{'最大回撤':>10}{'修复月':>8}{'Sharpe':>8}{'Calmar':>8}{'换手/年':>9}{'最差10年':>9}{'≥8%占比':>9}{'路径倍数':>9}"
    print(hdr)
    print("-" * len(hdr))
    for name, m in out["cases"].items():
        if not m:
            continue
        pc = m.get("path_contributed")
        mult = f"{m['path_final'] / pc:.2f}x" if pc else "—"
        print(f"{name:<26}{_pct(m['cagr']):>8}{_pct(m['vol']):>8}{_pct(m['mdd']):>10}"
              f"{str(m['repair_m']):>8}{m['sharpe']:>8.2f}{m['calmar']:>8.2f}"
              f"{_pct(m.get('turnover_oneway_annual')):>9}{_pct(m['worst_10y']):>9}{_pct(m['share_8pct'],0):>9}"
              f"{mult:>9}")
    print()
    print("分段 CAGR：")
    for name, seg in out["segments"].items():
        print(f"  {name}: " + "；".join(f"{k} {_pct(v.get('cagr'))}" for k, v in seg.items()))
    print()
    print("最后月末实际权重：")
    for name, m in out["cases"].items():
        if m.get("last_weights"):
            print(f"  {name}: " + "，".join(f"{k} {v*100:.1f}%" for k, v in m["last_weights"].items()))
    if args.sweep:
        sw = equity_sweep(div_proxy=args.div_proxy, equity_col=args.equity, ammo_rate=args.ammo_rate)
        out["equity_sweep"] = sw
        print()
        print("权益中枢扫描（静态三仓，其余按 债:弹药=3.5:1，D:E=45:55；研究扫描，不是推荐）：")
        h2 = f"{'权益中枢':>10}{'CAGR':>9}{'波动':>9}{'最大回撤':>11}{'修复月':>8}{'Sharpe':>8}{'Calmar':>8}{'最差10年':>10}{'≥8%占比':>9}"
        print(h2)
        print("-" * len(h2))
        for m in sw:
            print(f"{m['equity']*100:>9.0f}%{_pct(m['cagr']):>9}{_pct(m['vol']):>9}{_pct(m['mdd']):>11}"
                  f"{str(m['repair_m']):>8}{m['sharpe']:>8.2f}{m['calmar']:>8.2f}"
                  f"{_pct(m['worst_10y']):>10}{_pct(m['share_8pct'],0):>9}")
        print()

    if args.start_sens:
        ss = start_sensitivity(div_proxy=args.div_proxy, equity_col=args.equity, ammo_rate=args.ammo_rate)
        out["start_sensitivity"] = ss
        print()
        print("起点敏感性（同一静态 B0 平衡方案，只换入场月份；TWR，不含新增现金）：")
        h3 = f"{'起点':>12}{'CAGR':>9}{'波动':>9}{'最大回撤':>11}{'修复月':>8}{'Sharpe':>8}{'Calmar':>8}{'最差10年':>10}{'≥8%占比':>9}"
        print(h3)
        print("-" * len(h3))
        for m in ss:
            print(f"{m['start']:>12}{_pct(m['cagr']):>9}{_pct(m['vol']):>9}{_pct(m['mdd']):>11}"
                  f"{str(m['repair_m']):>8}{m['sharpe']:>8.2f}{m['calmar']:>8.2f}"
                  f"{_pct(m['worst_10y']):>10}{_pct(m['share_8pct'],0):>9}")
        print()

    if args.json_path:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_path)), exist_ok=True)
        with open(args.json_path, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1, default=str)
        print(f"\n机器可读结果：{args.json_path}")


if __name__ == "__main__":
    main()
