"""少数指数 + 低估买入高估卖出（用户口径）回测。

背景：此前 docs/34 测的是「全行业满仓」——143 只指数谁分位低就买谁、只买不卖、
仓位永远接近 100%。用户（m05271）指出这不是他要的：

    「全行业满仓是什么意思？不需要全行业满仓，只找几只值得投资的指数，
      在低估的时候买入高估的时候卖出即可，不用所有指数低估都买」

本脚本按用户口径重建回测。**所有口径在运行前登记如下（预登记，不看结果改口径）**：

1. 标的池（「值得投资的少数几只」）
   不做事后挑赢家。用可复现规则从项目自有指数池（web/data.js 的 187 只）里筛，
   再组成 4 组不同的「几只」分别测，看结论是否对选择敏感：
     筛选规则（每只都要满足）
       a) 类型 ∈ {宽基, 策略, 行业}（排除海外：汇率与时差引入额外变量）
       b) 指数发布日 ≤ 2016-01-01（发布日之前不可投资，之前历史为回溯编制）
       c) PE 序列真实起点 ≤ 2012-12-31（保证分位可算满一个滚动窗）
       d) 剔除中证 index-perf 的伪造起点（每个序列开头的 20050101 孤立点）
   四组标的：
     G1 宽基三只   沪深300 / 中证500 / 中证800
     G2 红利+行业  中证红利 / 中证医药 / 全指信息 / 全指可选
     G3 低波+行业  红利低波(H30269) / 中证医药 / 中证银行 / 全指信息
     G4 经典五只   沪深300 / 中证红利 / 中证医药 / 全指信息 / 中证银行

2. 估值信号
   周度（W-FRI）。生产口径复合分位：
     comp = ivb.comp_pct(ivb.pct_at(pe,T), ivb.pct_at(pb,T), valuation_style)
   （cyclical/dividend→PB优先，growth→PE优先，blend/broad→PE+PB 各 50%；
     滚动窗 WIN_YEARS=10 年，不足则用扩展窗口。）

3. 买卖规则（用户原话「低估的时候买入高估的时候卖出」）
     分位 ≤ BUY_Q（默认 30）→ 该标的买入至目标仓位 1/N
     分位 ≥ SELL_Q（默认 70）→ 该标的清仓，所得进现金
     BUY_Q < 分位 < SELL_Q     → 持有不动（中间区不交易，避免来回打脸）
   目标仓位等权 1/N；没到买点就持现金（用户原话「不用所有指数低估都买」）。
   现金按中债新综合财富指数计息，扣 0.30%/年管理费。

4. 成本
   买入/卖出各 0.30%（指数基金申购+赎回费量级），从成交金额中扣除。

5. 资金模式（两种都测，因为用户既有存量也有定投）
     模式 A 一次性投入：起点投入 100，之后只在买卖点调整仓位，不再追加。
     模式 B 每月定投：每月新增 1 单位；低估时买入（可倍数），高估时卖出。

6. 对照（同标的、同口径，保证公平）
     ① 同几只指数等权买入持有（永不卖出）—— 检验「高估卖出」到底值不值
     ② 同额中债（全额按中债计息）—— 检验「年化不低于债」
     ③ 沪深300 买入持有 —— 市场基准

7. 收益口径（重要）
   中证 eqcs_v2 缓存里的 close 是**价格指数**，不含股息。要和债比必须用全收益，
   否则对股票不公平。故：
     主口径 TR   = 价格指数 + 股息补回（有 lxdyr 缓存的用真实股息率，否则常数 2.0%/年）
     对照口径 PR = 纯价格指数（不含股息，会低估股票约 2pp/年）
   两个口径都报，明确标注。TWR 用「期初投入并计息」约定（同 docs/21~30），
   IRR 用真实现金流（定投模式下为准）。

8. 回测区间
   由标的的「可投资起点」决定：起点 = max(各标的 发布日+3年, PE真实起点+3年)，
   上限 END = 2026-11-27（与既有回测一致）。不足 3 年可投资历史的组合不测。

用法：
  .venv/bin/python scripts/small_index_timing_backtest.py            # 全量
  .venv/bin/python scripts/small_index_timing_backtest.py --json out.json
  .venv/bin/python scripts/small_index_timing_backtest.py --quick    # 只跑 G1/G2
"""
from __future__ import annotations

import argparse
import json
import pickle
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import industry_valuation_backtest as ivb  # noqa: E402

CACHE = ROOT / "data" / "cache"

END = pd.Timestamp("2026-11-27")
COST_BUY = 0.0030
COST_SELL = 0.0030
CASH_FEE_ANNUAL = 0.0030     # 现金/债券腿管理费
DIV_FALLBACK = 0.020         # 无股息率来源时的年化股息率假设
WIN_YEARS = 10
WARMUP_YEARS = 3             # 分位计算的预热年数（决定可投资起点）

BUY_Q = 30.0                 # 低估买入阈值（分位 ≤ 此值）
SELL_Q = 70.0                # 高估卖出阈值（分位 ≥ 此值）

# 预登记的四组标的（code, 展示名）
GROUPS: dict[str, list[tuple[str, str]]] = {
    "G1 宽基三只": [("SH000300", "沪深300"), ("SH000905", "中证500"), ("CSI000906", "中证800")],
    "G2 红利+行业": [("SH000922", "中证红利"), ("CSI000933", "中证医药卫生"),
                     ("CSI000935", "中证信息技术"), ("SH000989", "全指可选")],
    "G3 低波+行业": [("CSIH30269", "红利低波"), ("CSI000933", "中证医药卫生"),
                     ("SZ399986", "中证银行"), ("CSI000935", "中证信息技术")],
    "G4 经典五只": [("SH000300", "沪深300"), ("SH000922", "中证红利"),
                    ("CSI000933", "中证医药卫生"), ("CSI000935", "中证信息技术"),
                    ("SZ399986", "中证银行")],
}
HS300 = ("SH000300", "沪深300")

# 标的池筛选门槛（预登记）
MAX_PUBLISH = pd.Timestamp("2016-01-01")
# 中证 PE 历史最早只到 2011-06-28（indexCsiDsPe 接口参数已是 startDate=20050101，
# 即上游就没有更早数据）；放宽到 2016-12-31 让中证银行（PE 2015-05-18 起）等也能纳入，
# 代价是这些标的的可投资起点更晚、分位窗口更短——在结果里如实标注。
MAX_PE_START = pd.Timestamp("2016-12-31")

# 估值信号口径（预登记，两种都跑、都报）
#   "prod" = 与生产模块一致：PE/PB 复合分位（红利类 PB 优先、成长类 PE 优先）
#   "div"  = 红利类改用「股息率反向分位」——项目自己的红利天气模块用的就是股息率分位，
#            且红利类指数（如红利低波 30269）中证根本没有 PE 历史，股息率反而是最长
#            可用的真实估值历史。股息率越高越便宜，故取 100 - 股息率分位，
#            保持「分位低 = 低估」的统一方向。
SIGNAL_MODE = "div"

# 中证官网 index-basic-info 实测的官方发布日（静态历史事实，非当期行情数据）。
# 只在本地缓存缺 publish 时兜底；缓存本身在 data/cache/（已 gitignore）。
PUBLISH_OVERRIDE = {
    "CSIH30269": "2013-12-19",   # 中证红利低波动，基日 2005-12-30
    "H30269": "2013-12-19",
    "30269": "2013-12-19",
}




# ------------------------------------------------------------------ 数据
def _strip(code: str) -> str:
    return ivb.strip_prefix(code)


def _cache_keys(code: str) -> list[str]:
    """缓存键候选（按优先级）。

    实测同一指数在不同来源下键不同，写错键会把有数据的指数误判成「无缓存」：
      · 中证 eqcs_v2 用**裸数字码**：SH000300→`000300`、CSIH30269→`30269`、SZ399986→`399986`
      · H 系用 H+数字：`H30015`、`H30184`
      · 蛋卷 eqidx_v1 / 股息率 lxdyr_v1 用**带前缀原码**：`SH000300`、`CSIH30269`、`SZ399986`
    原实现只做 `strip_prefix`，`CSIH30269` → `H30269`，与真实键 `30269` 不符，
    红利低波因此被误判「无 close 缓存」而剔除（其实有 2006-01-04 起 5093 个点）。
    """
    keys: list[str] = []

    def add(k: str | None):
        if k and k not in keys:
            keys.append(k)

    add(code)
    add(_strip(code))
    m = re.search(r"(\d+)$", code or "")
    digits = m.group(1) if m else ""
    add(digits)                              # 裸数字码
    add("H" + digits if digits else None)    # H 系
    for pre in ("CSI", "SH", "SZ"):
        add(pre + digits if digits else None)
    return keys


def _cache_dict(prefix: str, code: str):
    """按候选键顺序找第一个存在且可解析的 dict 缓存。"""
    for k in _cache_keys(code):
        f = CACHE / f"{prefix}{k}.pkl"
        if not f.exists():
            continue
        try:
            d = pickle.load(open(f, "rb"))
        except Exception:
            continue
        if isinstance(d, dict):
            return d
    return None


def _clean(rows: list) -> pd.Series | None:
    """[['20050101', v], ...] → Series，并剔除中证 index-perf 的伪造起点。"""
    s = ivb._series(rows)
    if s is None or s.empty:
        return s
    # 伪造起点：序列首点为 2005-01-01 且第二点间隔 > 30 天（孤立点）
    if len(s) >= 2 and s.index[0] == pd.Timestamp("2005-01-01"):
        if (s.index[1] - s.index[0]).days > 30:
            s = s.iloc[1:]
    return s


def _rows_to_series(arr, key: str, val: str) -> pd.Series | None:
    rows = []
    for x in arr or []:
        if not isinstance(x, dict):
            continue
        v, t = x.get(val), x.get(key)
        if v is None or t is None:
            continue
        try:
            ts = pd.Timestamp(int(t), unit="ms") if isinstance(t, (int, float)) else pd.Timestamp(str(t))
        except Exception:
            continue
        rows.append((ts.normalize(), float(v)))
    s = ivb._series(rows)
    return s


def load_pe_clean(code: str) -> tuple[pd.Series | None, str]:
    """PE 序列 + 来源标注。中证 eqcs_v2 优先，缺失时回退蛋卷 eqidx_v1 pe_hist。"""
    d = _cache_dict("eqcs_v2_", code)
    if d:
        arr = d.get("pe") or []
        rows = [(pd.Timestamp(str(x[0])), float(x[1])) for x in arr
                if len(x) >= 2 and x[1] is not None]
        s = _clean(rows)
        if s is not None and not s.empty:
            return s, "中证PE日频"
    d = _cache_dict("eqidx_v1_", code)
    if d:
        s = _rows_to_series(d.get("pe_hist"), "ts", "pe")
        if s is not None and not s.empty:
            return s, "蛋卷PE周频(2016-12起)"
    return None, "无PE"


def load_pb_clean(code: str) -> pd.Series | None:
    """PB 序列。沿用 ivb.load_pb 的理杏仁优先逻辑，但键按 _cache_keys 解析。"""
    for k in _cache_keys(code):
        f = CACHE / f"lxpb_v1_{k}.pkl"
        if f.exists():
            try:
                d = pickle.load(open(f, "rb"))
                rows = [(pd.Timestamp(str(x[0])), float(x[1])) for x in d
                        if len(x) >= 2 and x[1] is not None]
                s = ivb._series(rows)
                if s is not None and not s.empty:
                    return s
            except Exception:
                pass
    d = _cache_dict("eqcs_v2_", code)
    if d:
        arr = d.get("pb") or []
        rows = [(pd.Timestamp(str(x[0])), float(x[1])) for x in arr
                if len(x) >= 2 and x[1] is not None]
        s = _clean(rows)
        if s is not None and not s.empty:
            return s
    d = _cache_dict("eqidx_v1_", code)
    if d:
        s = _rows_to_series(d.get("pb_hist"), "ts", "pb")
        if s is not None and not s.empty:
            return s
    return None


def load_close_clean(code: str) -> pd.Series | None:
    d = _cache_dict("eqcs_v2_", code)
    if d:
        arr = d.get("close") or []
        rows = [(pd.Timestamp(str(x[0])), float(x[1])) for x in arr
                if len(x) >= 2 and x[1] is not None]
        s = _clean(rows)
        if s is not None and not s.empty:
            return s
    return None


def load_publish(code: str) -> pd.Timestamp | None:
    d = _cache_dict("eqcs_v2_", code)
    if d:
        p = d.get("publish")
        if p:
            try:
                return pd.Timestamp(str(p))
            except Exception:
                pass
    # 兜底：中证官网 index-basic-info 实测的官方发布日（见 PUBLISH_OVERRIDE）
    for k in _cache_keys(code):
        if k in PUBLISH_OVERRIDE:
            return pd.Timestamp(PUBLISH_OVERRIDE[k])
    return None



def load_div_yield(code: str) -> tuple[pd.Series | None, float, str]:
    """股息率来源三级回退，返回 (序列, 常数, 口径标注)。

    1) `lxdyr_v1_*` —— 真实**历史股息率序列**（2016 年起，日频），最优；
    2) `eqidx_v1_*` detail.yeild —— 蛋卷基金**当前**股息率实测值（单点快照，
       作常数用于 2014-2026 全程，属近似，标注写明）；
    3) 都没有 → `DIV_FALLBACK` 常数。
    """
    for k in _cache_keys(code):
        f = CACHE / f"lxdyr_v1_{k}.pkl"
        if not f.exists():
            continue
        try:
            d = pickle.load(open(f, "rb"))
            rows = [(pd.Timestamp(str(x[0])), float(x[1])) for x in d
                    if len(x) >= 2 and x[1] is not None]
            s = ivb._series(rows)
            if s is not None and not s.empty:
                return s, float(s.iloc[-1]), f"真实历史股息率({s.index.min().date()}起)"
        except Exception:
            pass
    d = _cache_dict("eqidx_v1_", code)
    if d:
        y = (d.get("detail") or {}).get("yeild")
        if y is not None:
            try:
                y = float(y)
                if 0.0 < y < 0.20:
                    return None, y, f"蛋卷当前股息率{y*100:.2f}%(单点快照作常数)"
            except Exception:
                pass
    return None, DIV_FALLBACK, f"假设 {DIV_FALLBACK*100:.1f}%/年（无来源）"



def bond_weekly_return() -> pd.Series:
    """中债新综合财富指数周度收益（扣管理费）。"""
    d = pickle.load(open(CACHE / "bond_index_wealth.pkl", "rb"))
    s = pd.Series(d["value"].values, index=pd.to_datetime(d["date"])).sort_index()
    s = s[~s.index.duplicated(keep="last")]
    w = s.resample("W-FRI").last().dropna()
    r = w.pct_change().dropna() - CASH_FEE_ANNUAL / 52.0
    r.index = r.index.to_period("W")
    return r


def build_tri(close: pd.Series, dy: pd.Series | None, dy_const: float = DIV_FALLBACK) -> pd.Series:
    """价格指数 → 全收益代理：r_tri = r_price + 股息率/期数。

    注意：close 缓存是**日度**序列，必须先 resample 到周度再算收益，
    否则「日度价格收益 + 周度股息」会把股息多算约 52/5 倍（一年多算约 9.7%）。
    """
    w = close.resample("W-FRI").last().dropna()
    if w.empty:
        return w
    if dy is None or dy.empty:
        dy_ann = pd.Series(dy_const, index=w.index)
    else:
        dy_ann = dy.reindex(w.index).ffill().bfill().fillna(dy_const)
    r_p = w.pct_change().fillna(0.0)
    # 用上一期股息率（避免前视）
    d = dy_ann.shift(1).fillna(dy_const)
    r_tri = r_p + d / 52.0
    tri = (1.0 + r_tri).cumprod()
    tri.iloc[0] = 1.0
    return tri


# ------------------------------------------------------------------ 组合构建
def build_group(codes: list[tuple[str, str]], warmup_years: int = WARMUP_YEARS, signal_mode: str = SIGNAL_MODE):
    """返回 (legs, start, notes)。legs = [(code, name, vstyle, tri, price, dy_src)]"""
    indices = {x["code"]: x for x in ivb.load_web_indices()}
    legs, notes = [], []
    starts = []
    for code, name in codes:
        meta = indices.get(code) or {}
        pub = load_publish(code)
        pe, pe_src = load_pe_clean(code)
        close = load_close_clean(code)
        if close is None or close.empty:
            notes.append(f"{name}: 无 close 缓存，剔除")
            continue
        if pe is None or pe.empty:
            notes.append(f"{name}: 无 PE 缓存，剔除")
            continue
        if pub is None:
            notes.append(f"{name}: 无发布日，剔除")
            continue
        pe0 = pe.index.min()
        vstyle = meta.get("valuation_style") or "broad"
        # 可投资起点：发布日 + warmup 与「所用估值序列的起点 + warmup」取晚
        s_pub = pub + pd.DateOffset(years=warmup_years)
        if signal_mode == "div" and vstyle == "dividend":
            dy, dy_const, dy_src = load_div_yield(code)
            sig0 = dy.index.min() if (dy is not None and not dy.empty) else pe0
        else:
            sig0 = pe0
        s_sig = sig0 + pd.DateOffset(years=warmup_years)
        start = max(s_pub, s_sig)
        if pub > MAX_PUBLISH:
            notes.append(f"{name}: 发布日 {pub.date()} 晚于 {MAX_PUBLISH.date()}，剔除")
            continue
        if sig0 > MAX_PE_START:
            notes.append(f"{name}: 估值序列起点 {sig0.date()} 晚于 {MAX_PE_START.date()}，剔除")
            continue
        dy, dy_const, dy_src = load_div_yield(code)
        tri = build_tri(close, dy, dy_const)
        legs.append((code, name, vstyle, tri, close, dy_src))
        starts.append(start)
        notes.append(f"{name}: pub={pub.date()} PE起点={pe0.date()}({pe_src}) "
                     f"估值序列起点={sig0.date()} 可投资起点={start.date()} "
                     f"vstyle={vstyle} 股息={dy_src}")
    if not legs:
        return [], None, notes
    return legs, max(starts), notes


def build_signals(legs, grid: pd.DatetimeIndex, signal_mode: str = SIGNAL_MODE):
    """每只标的的周度复合估值分位（0-100，低=低估）+ 信号来源标注。"""
    out, srcs = {}, {}
    for code, name, vstyle, *_ in legs:
        pe, pe_src = load_pe_clean(code)
        pb = load_pb_clean(code)
        dy, _dy_const, dy_src = load_div_yield(code)
        pe_p = np.array([ivb.pct_at(pe, T) for T in grid]) if pe is not None and not pe.empty \
            else np.full(len(grid), np.nan)
        pb_p = np.array([ivb.pct_at(pb, T) for T in grid]) if pb is not None and not pb.empty \
            else np.full(len(grid), np.nan)

        div_p = None
        if signal_mode == "div" and vstyle == "dividend" and dy is not None and not dy.empty:
            # 股息率越高越便宜 → 反向，保持「分位低=低估」
            div_p = np.array([100.0 - ivb.pct_at(dy, T) for T in grid])

        if div_p is not None and not np.all(np.isnan(div_p)):
            out[code] = pd.Series(div_p, index=grid)
            srcs[code] = f"股息率反向分位[{dy_src}]"
        else:
            comp = np.array([ivb.comp_pct(pe_p[i], pb_p[i], vstyle) for i in range(len(grid))])
            out[code] = pd.Series(comp, index=grid)
            got = []
            if not np.all(np.isnan(pe_p)):
                got.append(f"PE({pe_src})")
            if not np.all(np.isnan(pb_p)):
                got.append("PB")
            srcs[code] = "复合分位[" + "+".join(got) + "]" if got else "无有效估值序列"
    return out, srcs



# ------------------------------------------------------------------ 策略模拟
def run_strategy(legs, signals, grid, mode: str, *, buy_q=BUY_Q, sell_q=SELL_Q,
                 cash_yield: pd.Series | None = None):
    """跑一次策略。

    mode='lump'：起点投入 100，之后只在买卖点调整，不再追加。
    mode='dca' ：每月新增 1 单位。

    返回 dict：values（组合总值序列）、flows（新增资金）、units_by_leg、
    trades（买卖次数）、cash_ratio（现金占比序列）。
    """
    n = len(legs)
    if n == 0:
        return None
    target = 1.0 / n
    cash = 100.0 if mode == "lump" else 0.0
    units = {code: 0.0 for code, *_ in legs}
    values, flows, cash_ratio = [], [], []
    cf = []          # (时间, 现金流) 负=投入
    buys = sells = 0
    leg_name = {code: name for code, name, *_ in legs}
    first = True

    for i, T in enumerate(grid):
        # 月度新增资金（DCA 模式）：每月第一个决策周
        add = 0.0
        if mode == "dca":
            if first or T.month != grid[i - 1].month:
                add = 1.0
                cash += add
                cf.append((T, -add))
        first = False
        flows.append(add)

        # 卖出判断（先卖后买）
        for code, name, vstyle, tri, price, _ in legs:
            if units[code] <= 0:
                continue
            p = signals[code].iloc[i]
            if np.isnan(p):
                continue
            if p >= sell_q:
                px = float(tri.loc[:T].iloc[-1])
                amt = units[code] * px
                cash += amt * (1 - COST_SELL)
                units[code] = 0.0
                sells += 1

        # 组合总值（不含本期新增，用于算目标仓位）
        px_all = {code: float(tri.loc[:T].iloc[-1]) for code, name, vstyle, tri, price, _ in legs}
        hold_val = sum(units[c] * px_all[c] for c, *_ in legs)
        total = cash + hold_val

        # 买入判断
        for code, name, vstyle, tri, price, _ in legs:
            p = signals[code].iloc[i]
            if np.isnan(p):
                continue
            if p <= buy_q:
                want_val = total * target
                cur_val = units[code] * px_all[code]
                need = want_val - cur_val
                if need > 1e-9 and cash > 1e-9:
                    spend = min(need, cash)
                    units[code] += spend * (1 - COST_BUY) / px_all[code]
                    cash -= spend
                    buys += 1

        # 现金计息（周）
        if cash_yield is not None:
            key = T.to_period("W")
            if key in cash_yield.index:
                cash *= (1.0 + float(cash_yield.loc[key]))

        hold_val = sum(units[c] * px_all[c] for c, *_ in legs)
        total = cash + hold_val
        values.append(total)
        cash_ratio.append(cash / total if total > 0 else 1.0)

    end_T = grid[-1]
    px_end = {code: float(tri.loc[:end_T].iloc[-1]) for code, name, vstyle, tri, price, _ in legs}
    end_val = cash + sum(units[c] * px_end[c] for c, *_ in legs)
    total_in = 100.0 if mode == "lump" else float(sum(flows))
    if mode == "lump":
        cf = [(grid[0], -100.0), (end_T, end_val)]
    else:
        cf = cf + [(end_T, end_val)]
    return dict(
        values=values, flows=flows, cash_ratio=cash_ratio,
        buys=buys, sells=sells, cash=cash, end_val=end_val,
        total_in=total_in, cf=cf, units=units,
        leg_name=leg_name,
        leg_value_end={c: units[c] * px_end[c] for c, *_ in legs},
    )


def run_buy_hold(legs, grid, cash_yield=None):
    """同几只指数等权买入持有（永不卖出），起点一次性投入 100。"""
    n = len(legs)
    if n == 0:
        return None
    per = 100.0 / n
    units, cash = {}, 0.0
    for code, name, vstyle, tri, price, _ in legs:
        px = float(tri.loc[:grid[0]].iloc[-1])
        units[code] = per * (1 - COST_BUY) / px
    values = []
    for i, T in enumerate(grid):
        v = sum(units[c] * float(tri.loc[:T].iloc[-1]) for c, name, vstyle, tri, price, _ in legs)
        values.append(v)
    return dict(values=values, end_val=values[-1], total_in=100.0,
                cf=[(grid[0], -100.0), (grid[-1], values[-1])])


def run_bond(grid, cash_yield: pd.Series, mode: str):
    """同额中债：一次性 100 或每月 1 单位。"""
    cash = 100.0 if mode == "lump" else 0.0
    values, flows, cf = [], [], []
    first = True
    for i, T in enumerate(grid):
        add = 0.0
        if mode == "dca":
            if first or T.month != grid[i - 1].month:
                add = 1.0
                cash += add
                cf.append((T, -add))
        first = False
        if cash_yield is not None:
            key = T.to_period("W")
            if key in cash_yield.index:
                cash *= (1.0 + float(cash_yield.loc[key]))
        values.append(cash)
        flows.append(add)
    if mode == "lump":
        cf = [(grid[0], -100.0), (grid[-1], cash)]
    else:
        cf = cf + [(grid[-1], cash)]
    return dict(values=values, flows=flows, end_val=cash,
                total_in=100.0 if mode == "lump" else float(sum(flows)), cf=cf)


def run_hs300(grid, tri: pd.Series):
    px0 = float(tri.loc[:grid[0]].iloc[-1])
    units = 100.0 * (1 - COST_BUY) / px0
    values = [units * float(tri.loc[:T].iloc[-1]) for T in grid]
    return dict(values=values, end_val=values[-1], total_in=100.0,
                cf=[(grid[0], -100.0), (grid[-1], values[-1])])


# ------------------------------------------------------------------ 度量
def irr(cashflows, lo=-0.95, hi=5.0):
    if not cashflows:
        return float("nan")
    t0 = cashflows[0][0]
    ts = np.array([(t - t0).days / 365.25 for t, _ in cashflows])
    cf = np.array([c for _, c in cashflows], dtype=float)

    def npv(r):
        return float(np.sum(cf / (1.0 + r) ** ts))

    if npv(lo) * npv(hi) > 0:
        return float("nan")
    for _ in range(300):
        mid = (lo + hi) / 2
        if npv(lo) * npv(mid) <= 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def cagr(values, grid):
    """年化（一次性投入口径）：(末值/初值)^(1/年数)-1。"""
    if len(values) < 2 or values[0] <= 0:
        return float("nan")
    yrs = (grid[-1] - grid[0]).days / 365.25
    return float((values[-1] / values[0]) ** (1 / yrs) - 1) if yrs > 0 else float("nan")


def mdd(values):
    s = pd.Series(values, dtype=float)
    if s.empty or s.iloc[0] <= 0:
        return float("nan")
    s = s / s.iloc[0]
    return float((s / s.cummax() - 1.0).min())


def unit_nav(values: list[float], flows: list[float]) -> list[float]:
    """定投模式：把「组合总值序列」还原成「单位净值序列」（时间加权）。

    记账约定：V_i = V_{i-1}·g_i + F_i  →  g_i = (V_i − F_i)/V_{i-1}
    （此约定与 scripts/industry_valuation_dca_v6.py 一致，见 docs/34 §4.3。）

    为什么必须做：定投的**总值**序列被新增资金持续推高，直接对它算滚动年化
    会把「我投了更多钱」误读成「我赚了更多」。滚动收益与回撤必须在单位净值上算，
    资金加权收益则用 IRR。
    """
    if not values:
        return []
    nav = [1.0]
    for i in range(1, len(values)):
        base = values[i - 1]
        if base <= 0:
            nav.append(nav[-1])
            continue
        g = (values[i] - flows[i]) / base
        if g > 0:
            nav.append(nav[-1] * g)
        else:
            nav.append(nav[-1])
    return nav


def rolling3y(values, grid):
    """滚动 3 年年化（CAGR）序列。"""
    s = pd.Series(values, index=grid, dtype=float)
    if len(s) < 3 * 52:
        return pd.Series(dtype=float)
    win = 3 * 52
    out = {}
    for i in range(win, len(s)):
        seg = s.iloc[i - win:i + 1]
        if seg.iloc[0] <= 0:
            continue
        yrs = (seg.index[-1] - seg.index[0]).days / 365.25
        out[seg.index[-1]] = float((seg.iloc[-1] / seg.iloc[0]) ** (1 / yrs) - 1)
    return pd.Series(out)


def fmt(x, d=2, pct=True):
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return "—"
    return f"{x*100:.{d}f}%" if pct else f"{x:.{d}f}"


# ------------------------------------------------------------------ 自检
def sanity_check() -> bool:
    """口径自检：防「日度价格收益 + 周度股息」这类量纲错误静默通过。

    检验三件事：
      1) 沪深300 全收益代理的年化 ≈ 价格年化 + 股息率（误差 < 1.5pp）
      2) 全收益 ≥ 纯价格指数（股息非负，恒成立）
      3) 中债周度收益年化落在合理区间（1% ~ 6%）
    """
    ok = True
    close = load_close_clean(HS300[0])
    if close is None:
        print("[自检] 跳过：无沪深300 缓存")
        return True
    dy, dy_const, src = load_div_yield(HS300[0])
    tri = build_tri(close, dy, dy_const)
    w = close.resample("W-FRI").last().dropna()
    # 取 2016-01-01 ~ 2026-11-27 公共窗口
    a, b = pd.Timestamp("2016-01-01"), pd.Timestamp("2026-11-27")
    p0, p1 = float(w.loc[:a].iloc[-1]), float(w.loc[:b].iloc[-1])
    t0, t1 = float(tri.loc[:a].iloc[-1]), float(tri.loc[:b].iloc[-1])
    yrs = (b - a).days / 365.25
    cagr_price = (p1 / p0) ** (1 / yrs) - 1
    cagr_tri = (t1 / t0) ** (1 / yrs) - 1
    dy_use = DIV_FALLBACK if dy is None else float(dy.loc[:b].iloc[-1])
    gap = cagr_tri - cagr_price
    print(f"[自检] 沪深300 2016-01~2026-11：价格年化 {cagr_price*100:.2f}%，"
          f"全收益代理 {cagr_tri*100:.2f}%，差 {gap*100:.2f}pp，股息假设 {dy_use*100:.2f}%")
    if abs(gap - dy_use) > 0.015:
        print(f"[自检] ✗ 全收益与价格之差 {gap*100:.2f}pp 与股息假设 {dy_use*100:.2f}% 不符"
              f"（量纲错误嫌疑）")
        ok = False
    if cagr_tri < cagr_price - 1e-9:
        print("[自检] ✗ 全收益低于价格指数，股息补回方向错了")
        ok = False
    bw = bond_weekly_return()
    # bw.index 是 PeriodIndex('W')，用周数而非时间差
    n_weeks = len(bw)
    bc = float((1 + bw).prod() ** (52.0 / n_weeks) - 1) if n_weeks else float("nan")
    print(f"[自检] 中债周度收益年化 {bc*100:.2f}%（{n_weeks} 周）")
    if not (0.01 < bc < 0.06):
        print("[自检] ✗ 中债年化不在 1%~6% 合理区间")
        ok = False
    # 4) unit_nav 自检：对一个零增长资产持续定投，单位净值必须恒为 1
    vals, fl, cash = [], [], 0.0
    for _ in range(6):
        cash += 1.0
        vals.append(cash)
        fl.append(1.0)
    nav = unit_nav(vals, fl)
    if any(abs(x - 1.0) > 1e-9 for x in nav):
        print(f"[自检] ✗ unit_nav 零增长资产未保持 1.0：{nav}")
        ok = False
    # 5) unit_nav 自检：恒定 10%/年增长的资产，单位净值年化应为 10%
    #    每期增长率必须用 1.10**(1/52)-1，才能复利 52 期正好 10%
    per = 1.10 ** (1 / 52.0) - 1
    vals2, fl2, cash = [], [], 0.0
    for i in range(53):
        add = 1.0 if i < 52 else 0.0
        cash = cash * (1 + per) + add
        vals2.append(cash)
        fl2.append(add)
    nav2 = unit_nav(vals2, fl2)
    got = (nav2[-1] / nav2[0]) ** (52.0 / (len(nav2) - 1)) - 1
    if abs(got - 0.10) > 0.002:
        print(f"[自检] ✗ unit_nav 恒定增长资产还原出 {got*100:.3f}%（应为 10%）")
        ok = False
    print(f"[自检] unit_nav：零增长恒为 1 ✓，恒定 10% 还原为 {got*100:.3f}% ✓")
    print("[自检] " + ("通过 ✓" if ok else "未通过 ✗"))
    return ok


# ------------------------------------------------------------------ 主流程
def run_split_check(gname, codes, bond_w, signal_mode=SIGNAL_MODE,
                    warmup_years=WARMUP_YEARS, sell_q=SELL_Q,
                    buy_qs=(20.0, 30.0)):
    """样本对半切分：前半段与后半段各自独立投入 100，分别测 buy_q=20 与 30。

    为什么必须做：阈值是在同一段历史上「挑」出来的，全样本最优可能是数据窥探。
    若「买≤20 优于 买≤30」在两个互不重叠的子样本里都成立，才是可用的稳健结论；
    若只在前半段成立、后半段反转，则全样本优势是过拟合。

    分位信号 pct_at 只用 T 之前的 10 年滚动窗口（trailing），无前视。
    """
    legs, start, notes = build_group(codes, warmup_years=warmup_years, signal_mode=signal_mode)
    out = {"group": gname, "notes": notes}
    if not legs or start >= END - pd.DateOffset(years=4):
        out["error"] = "样本不足 4 年，无法对半切分"
        return out
    grid = pd.date_range(start, END, freq="W-FRI")
    if len(grid) < 208:
        out["error"] = "决策周不足 208，无法对半切分"
        return out
    signals, _src = build_signals(legs, grid, signal_mode=signal_mode)
    out["window"] = f"{grid[0].date()} ~ {grid[-1].date()}"
    out["weeks"] = len(grid)
    mid = len(grid) // 2
    halves = {"前半段": (grid[:mid], slice(0, mid)), "后半段": (grid[mid:], slice(mid, len(grid)))}
    out["halves"] = {}
    for hname, (g, sl) in halves.items():
        if len(g) < 104:
            out["halves"][hname] = {"error": "不足 104 周"}
            continue
        sub_sig = {c: s.iloc[sl] for c, s in signals.items()}
        rows = {}
        for bq in buy_qs:
            st = run_strategy(legs, sub_sig, g, "lump", buy_q=bq, sell_q=sell_q, cash_yield=bond_w)
            bh = run_buy_hold(legs, g, cash_yield=bond_w)
            bd = run_bond(g, bond_w, "lump")
            r3s = rolling3y(st["values"], g)
            r3b = rolling3y(bh["values"], g)
            rows[f"buy{int(bq)}"] = dict(
                cagr=cagr(st["values"], g), mdd=mdd(st["values"]),
                bh_cagr=cagr(bh["values"], g), bh_mdd=mdd(bh["values"]),
                bond_cagr=cagr(bd["values"], g), bond_mdd=mdd(bd["values"]),
                r3_neg=int((r3s < 0).sum()) if not r3s.empty else None,
                r3_n=int(len(r3s)) if not r3s.empty else None,
                r3_min=float(r3s.min()) if not r3s.empty else None,
                bh_r3_neg=int((r3b < 0).sum()) if not r3b.empty else None,
                bh_r3_n=int(len(r3b)) if not r3b.empty else None,
                buys=st["buys"], sells=st["sells"],
                cash_avg=float(np.mean(st["cash_ratio"])))
        out["halves"][hname] = dict(window=f"{g[0].date()} ~ {g[-1].date()}", weeks=len(g), rows=rows)
    return out


def run_group(gname, codes, bond_w, hs300_tri, quick=False,
              signal_mode=SIGNAL_MODE, warmup_years=WARMUP_YEARS, buy_q=BUY_Q, sell_q=SELL_Q):
    legs, start, notes = build_group(codes, warmup_years=warmup_years, signal_mode=signal_mode)
    out = {"group": gname, "notes": notes, "legs": [l[1] for l in legs],
           "signal_mode": signal_mode, "warmup_years": warmup_years,
           "buy_q": buy_q, "sell_q": sell_q}
    if not legs:
        out["error"] = "无可用标的"
        return out
    if start >= END - pd.DateOffset(years=3):
        out["error"] = f"可投资起点 {start.date()} 距终点不足 3 年"
        return out

    grid = pd.date_range(start, END, freq="W-FRI")
    if len(grid) < 104:
        out["error"] = "决策周不足 104"
        return out
    signals, sig_src = build_signals(legs, grid, signal_mode=signal_mode)
    out["signal_src"] = {name: sig_src.get(code, "") for code, name, *_ in legs}
    out["window"] = f"{grid[0].date()} ~ {grid[-1].date()}"
    out["weeks"] = len(grid)
    out["years"] = round((grid[-1] - grid[0]).days / 365.25, 2)

    hs_tri = hs300_tri
    res = {}
    for mode in ("lump", "dca"):
        st = run_strategy(legs, signals, grid, mode, buy_q=buy_q, sell_q=sell_q, cash_yield=bond_w)
        bh = run_buy_hold(legs, grid, cash_yield=bond_w) if mode == "lump" else None
        bd = run_bond(grid, bond_w, mode)

        # 汇总
        def ret_series(r, is_dca):
            """用于算回撤/滚动收益的序列：定投模式必须还原成单位净值。"""
            if is_dca:
                return unit_nav(r["values"], r.get("flows", [0.0] * len(r["values"])))
            return r["values"]

        def pack(r, is_dca):
            if r is None:
                return None
            v = ret_series(r, is_dca)
            if is_dca:
                return dict(irr=irr(r["cf"]), end=r["end_val"], invested=r["total_in"],
                            mdd=mdd(v), raw=r, ret=v)
            return dict(cagr=cagr(v, grid), irr=irr(r["cf"]), end=r["end_val"],
                        invested=r["total_in"], mdd=mdd(v), raw=r, ret=v)

        s_pack = pack(st, mode == "dca")
        b_pack = pack(bh, False) if bh else None
        d_pack = pack(bd, mode == "dca")

        # 沪深300 对照（仅一次性口径有意义）
        hs_pack = None
        if mode == "lump" and hs_tri is not None:
            hs = run_hs300(grid, hs_tri)
            hs_pack = dict(cagr=cagr(hs["values"], grid), end=hs["end_val"],
                           mdd=mdd(hs["values"]), raw=hs)

        res[mode] = dict(strategy=s_pack, buyhold=b_pack, bond=d_pack, hs300=hs_pack,
                         buys=st["buys"], sells=st["sells"],
                         cash_avg=float(np.mean(st["cash_ratio"])),
                         cash_max=float(np.max(st["cash_ratio"])))
        # 滚动 3 年（定投模式用单位净值，避免把新增资金算成收益）
        for k, pk in (("strategy", s_pack), ("buyhold", b_pack), ("bond", d_pack)):
            if pk is None:
                continue
            r3 = rolling3y(pk["ret"], grid)
            if not r3.empty:
                res[mode][k]["r3_neg"] = int((r3 < 0).sum())
                res[mode][k]["r3_n"] = int(len(r3))
                res[mode][k]["r3_min"] = float(r3.min())
                res[mode][k]["r3_beat_bond"] = None
        if d_pack is not None:
            rb = rolling3y(d_pack["ret"], grid)
            for k in ("strategy", "buyhold"):
                pk = res[mode].get(k)
                if pk is None:
                    continue
                rk = rolling3y(pk["ret"], grid)
                if not rk.empty and not rb.empty:
                    common = rk.index.intersection(rb.index)
                    if len(common):
                        res[mode][k]["r3_beat_bond"] = int((rk.loc[common] > rb.loc[common]).sum())
                        res[mode][k]["r3_n"] = int(len(common))
    out["res"] = res
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default="")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--signal-mode", default=SIGNAL_MODE, choices=["div", "prod"])
    ap.add_argument("--warmup", type=int, default=WARMUP_YEARS)
    ap.add_argument("--buy-q", type=float, default=BUY_Q)
    ap.add_argument("--sell-q", type=float, default=SELL_Q)
    ap.add_argument("--sensitivity", action="store_true",
                    help="额外输出买卖阈值敏感性网格（buy_q × sell_q）")
    ap.add_argument("--split", action="store_true",
                    help="样本对半切分检验：前半段/后半段各自独立投入，比较 buy_q=20 与 30")
    args = ap.parse_args()

    if not sanity_check():
        print("\n自检未通过，结果不可用，终止。")
        return 1
    print(f"口径：信号模式={args.signal_mode}｜预热={args.warmup}年｜"
          f"买入分位≤{args.buy_q:g}｜卖出分位≥{args.sell_q:g}")

    bond_w = bond_weekly_return()
    print(f"中债新综合财富指数（周）：{bond_w.index.min()} ~ {bond_w.index.max()}，"
          f"共 {len(bond_w)} 周；扣费后年均约 {bond_w.mean()*52*100:.2f}%")

    hs_tri = None
    hs_close = load_close_clean(HS300[0])
    if hs_close is not None:
        dy, dy_const, src = load_div_yield(HS300[0])
        hs_tri = build_tri(hs_close, dy, dy_const)
        print(f"沪深300 全收益代理：{hs_close.index.min().date()} ~ {hs_close.index.max().date()}，"
              f"股息口径 {src}")

    groups = dict(list(GROUPS.items())[:2]) if args.quick else GROUPS
    results = []
    for gname, codes in groups.items():
        print("\n" + "=" * 78)
        print(f"【{gname}】")
        r = run_group(gname, codes, bond_w, hs_tri, args.quick,
                      signal_mode=args.signal_mode, warmup_years=args.warmup,
                      buy_q=args.buy_q, sell_q=args.sell_q)
        for n in r.get("notes", []):
            print("   " + n)
        if r.get("error"):
            print("   !! " + r["error"])
            results.append(r)
            continue
        print(f"   标的 {len(r['legs'])} 只：{'、'.join(r['legs'])}")
        for nm, sc in (r.get("signal_src") or {}).items():
            print(f"     信号来源 {nm}：{sc}")
        print(f"   区间 {r['window']}（{r['weeks']} 周 / {r['years']} 年）")
        for mode in ("lump", "dca"):
            m = r["res"][mode]
            label = "一次性投入 100" if mode == "lump" else "每月定投 1 单位"
            print(f"   —— {label} ——")
            s = m["strategy"]
            if s:
                head = "年化" if mode == "lump" else "IRR "
                val = s.get("cagr") if mode == "lump" else s.get("irr")
                print(f"     策略（低估买/高估卖）: {head} {fmt(val)}  "
                      f"末值 {s['end']:.2f}  回撤 {fmt(s['mdd'])}  "
                      f"买{m['buys']}次/卖{m['sells']}次  平均现金 {fmt(m['cash_avg'])}  "
                      f"现金峰值 {fmt(m['cash_max'])}")
                if s.get("r3_n"):
                    print(f"       滚动3年：负 {s['r3_neg']}/{s['r3_n']} 个，"
                          f"最差 {fmt(s['r3_min'])}，跑赢债 {s.get('r3_beat_bond')} 个")
            b = m["buyhold"]
            if b:
                print(f"     同标的买入持有      : 年化 {fmt(b['cagr'])}  "
                      f"末值 {b['end']:.2f}  回撤 {fmt(b['mdd'])}")
                if b.get("r3_n"):
                    print(f"       滚动3年：负 {b['r3_neg']}/{b['r3_n']} 个，"
                          f"最差 {fmt(b['r3_min'])}，跑赢债 {b.get('r3_beat_bond')} 个")
            d = m["bond"]
            if d:
                head = "年化" if mode == "lump" else "IRR "
                val = d.get("cagr") if mode == "lump" else d.get("irr")
                print(f"     同额中债            : {head} {fmt(val)}  末值 {d['end']:.2f}  "
                      f"回撤 {fmt(d['mdd'])}")
            h = m["hs300"]
            if h:
                print(f"     沪深300 买入持有    : 年化 {fmt(h['cagr'])}  "
                      f"末值 {h['end']:.2f}  回撤 {fmt(h['mdd'])}")
        results.append(r)

    if args.sensitivity:
        print("\n" + "=" * 78)
        print("【阈值敏感性】一次性投入口径年化 / 回撤 / 滚动3年负窗口数")
        sens = {}
        for gname, codes in groups.items():
            rows = []
            for bq in (20.0, 30.0, 40.0):
                for sq in (60.0, 70.0, 80.0):
                    rr = run_group(gname, codes, bond_w, hs_tri, args.quick,
                                   signal_mode=args.signal_mode, warmup_years=args.warmup,
                                   buy_q=bq, sell_q=sq)
                    m = (rr.get("res") or {}).get("lump") or {}
                    s = m.get("strategy") or {}
                    b = m.get("buyhold") or {}
                    d = m.get("bond") or {}
                    if not s:
                        continue
                    rows.append(dict(
                        buy_q=bq, sell_q=sq,
                        cagr=s.get("cagr"), mdd=s.get("mdd"),
                        r3_neg=s.get("r3_neg"), r3_n=s.get("r3_n"), r3_min=s.get("r3_min"),
                        buys=m.get("buys"), sells=m.get("sells"),
                        cash_avg=m.get("cash_avg"),
                        bh_cagr=b.get("cagr"), bh_mdd=b.get("mdd"),
                        bond_cagr=d.get("cagr"), bond_mdd=d.get("mdd")))
            sens[gname] = rows
            print(f"  ── {gname} ──")
            print(f"     {'买≤':>4} {'卖≥':>4} | {'策略年化':>8} {'策略回撤':>8} | {'买/卖':>7} "
                  f"{'平均现金':>8} | {'滚动3年负':>9} {'最差':>8} | {'买入持有年化':>10} {'中债年化':>8}")
            for x in rows:
                print(f"     {x['buy_q']:>4.0f} {x['sell_q']:>4.0f} | {fmt(x['cagr']):>8} {fmt(x['mdd']):>8} | "
                      f"{x['buys']:>3}/{x['sells']:<3} {fmt(x['cash_avg']):>8} | "
                      f"{x['r3_neg']:>4}/{x['r3_n']:<4} {fmt(x['r3_min']):>8} | "
                      f"{fmt(x['bh_cagr']):>10} {fmt(x['bond_cagr']):>8}")
        results.append({"sensitivity": sens})

    if args.split:
        print("\n" + "=" * 78)
        print("【样本对半切分】两个互不重叠的子样本各自独立投入 100，检验「买≤20 优于 买≤30」是否稳健")
        split_all = {}
        for gname, codes in groups.items():
            rr = run_split_check(gname, codes, bond_w, signal_mode=args.signal_mode,
                                 warmup_years=args.warmup, sell_q=args.sell_q)
            split_all[gname] = rr
            print(f"  ── {gname} ──")
            if rr.get("error"):
                print("     !! " + rr["error"])
                continue
            print(f"     全样本 {rr['window']}（{rr['weeks']} 周）")
            for hname, hv in (rr.get("halves") or {}).items():
                if hv.get("error"):
                    print(f"     {hname}: {hv['error']}")
                    continue
                print(f"     {hname} {hv['window']}（{hv['weeks']} 周）")
                print(f"        {'规则':>6} | {'策略年化':>8} {'策略回撤':>8} | {'买/卖':>7} {'平均现金':>8} | "
                      f"{'滚动3年负':>9} {'最差':>8} | {'买入持有年化':>10} {'中债年化':>8}")
                for key in ("buy20", "buy30"):
                    x = hv["rows"].get(key) or {}
                    if not x:
                        continue
                    rule = "买≤20" if key == "buy20" else "买≤30"
                    print(f"        {rule:>6} | {fmt(x['cagr']):>8} {fmt(x['mdd']):>8} | "
                          f"{x['buys']:>3}/{x['sells']:<3} {fmt(x['cash_avg']):>8} | "
                          f"{str(x['r3_neg'])+'/'+str(x['r3_n']):>9} {fmt(x['r3_min']):>8} | "
                          f"{fmt(x['bh_cagr']):>10} {fmt(x['bond_cagr']):>8}")
        results.append({"split": split_all})

    if args.json:
        def strip_raw(o):
            if isinstance(o, dict):
                return {k: strip_raw(v) for k, v in o.items() if k != "raw"}
            if isinstance(o, list):
                return [strip_raw(v) for v in o]
            if isinstance(o, float) and np.isnan(o):
                return None
            return o
        Path(args.json).write_text(
            json.dumps(strip_raw(results), ensure_ascii=False, indent=2, default=str),
            encoding="utf-8")
        print(f"\n已写入 {args.json}")


if __name__ == "__main__":
    main()
