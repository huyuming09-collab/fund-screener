# -*- coding: utf-8 -*-
"""三仓组合回测 v2：红利低波 / 债仓 / 行业指数股票（研究稿，2026-12-24）

为什么有这个脚本
------------------
用户 2026-12-24 对 v1（docs/31）提出四点修正（原话）：
    「红利不要用中证红利，用中证红利低波或者红利低波100，暂时不考虑自由现金流，
      红利里面全用红利低波。股票用行业指数，另外回撤时间拉长」
因此 v2 相对 v1 的四处结构性变化：
  1. D 红利桶：**中证红利低波（H30269）**，另跑**红利低波100（930955）**；
     **不用中证红利（000922），不含自由现金流（932365）**。
  2. E 股票桶：**行业指数**（不再用宽基+卫星的旧混合代理）。
  3. **回测窗口拉长**：v1 主样本只有 2015-05~2026-11（11.5 年）。v2 拆成三层窗口，
     主窗口拉到 2013-12-19 起（13.0 年），另跑 2018-04 起的「真实基金」窗口，
     并单列 2006 起的超长风格观察（明确标注不可投资段）。
  4. **回撤时间拉长**：不只报最大回撤深度，还报**峰谷持续月数、修复月数、最长水下期**，
     以及 3/5/10 年滚动窗口内的最差回撤。

数据全部来自本地缓存，无需联网（2026-12-24 中证/东财接口被 WAF 临时封禁，
但项目自身缓存已含 322 个指数的 2005-01-01 起日频收盘，见下方「数据地基」）。

预登记口径（本脚本任何结果都不得回头改这些定义）
--------------------------------------------------
【三仓】
  D  红利：中证红利低波动指数（H30269，本地代码 30269）；备选 红利低波100（930955）
  B  债仓·纯债：中债新综合财富指数，扣 0.50%/年持续费用
  A  债仓·弹药：现金类，按 1.50%/年计息（无货基净值缓存，用常数，另跑 2.50% 敏感性）
  E  股票：**行业指数组合**，见 EQUITY_VARIANTS

【基准比例 SAA】三档（研究参考值，**不是生产参数**，可覆盖）：
  B0 平衡（默认） D25 / 纯债35 / 弹药10 / 股30   → 总权益 55%
  B1 防守         D20 / 纯债45 / 弹药10 / 股25   → 总权益 45%
  B2 进取         D30 / 纯债25 / 弹药10 / 股35   → 总权益 65%

【动态规则】（逐条预登记，编号固定，沿用 v1）
  R1 情绪TAA：市场情绪综合分 → t ∈ {+10,+5,0,−5,−10}pp（<20/<40/<60/<80/其余），
     作用于总权益预算；单月目标变化 ≤5pp；|t|≤10；信号缺失 t=0（不补造）。
     方向分配：t>0 时增量 60% 给股、40% 给 D；t<0 时减量 60% 从股、40% 从 D。
  R2 红利天气：天气分 ≥70 → D +2pp、股 −2pp；<30 → 反向；其余 0。总权益不变。
     **v2 变更**：天气的输入从「中证红利股息率」改为**红利低波自身股息率**
     （lxdyr_v1_CSIH30269），与 D 桶标的保持一致。
  R3 弹药投放：弹药常备 10%；情绪分 ≤30 连续 2 个月后，每月从弹药转 5pp 给股仓，
     直至弹药降至 5%；情绪分 >50 连续 2 个月后，每月从股仓转回弹药 5pp 至 10%。
  R4 债仓底仓：纯债+弹药合计下限 15%；若目标低于此，截断并把差额加到股仓。
  R5 结余优先进债仓：每月新增现金（= 初始资产的 1%/12）优先买债仓直至其达标，
     剩余投入「低于目标最多」的仓；若债仓已达标则投入偏离目标负值最大的仓。

【E 桶行业组合 EQUITY_VARIANTS】（预登记，用户要求「股票用行业指数」）
  EA 核心三行业等权：中证主要消费(000932) + 中证医药卫生(000933) + 中证信息技术(000935)
     —— 三者官方发布日同为 2009-07-03，是本地可得历史最长的行业指数组
  EB 五行业分散等权：EA + 中证银行(399986) + 证券公司(399975)
  EC 全指行业等权：全指可选消费(000989) + 全指医药(000991) + 全指信息(000993)
     —— 三者官方发布日同为 2011-08-02
  ED 真实行业基金等权（**最真实可投资，含分红与费用**）：
     217017 招商上证消费80联接 / 160219 国泰国证医药卫生A / 160626 鹏华中证信息技术A
     —— 分别成立于 2010-12-08 / 2013-08-29 / 2014-05-05

【窗口】（预登记，四层，逐层更保守）
  W1 主窗口   2013-12-19 ~ 2026-11-30（13.0 年）：红利低波官方发布日起，可投资
  W2 基金窗口 2018-04-26 ~ 2026-11-30（8.6 年）：D 用真实红利低波基金 005561 净值
  W3 超长观察 2006-01-31 ~ 2026-11-30（20.8 年）：**含发布前回溯编制段，不可投资**，
     仅用于回答「长期风格年化大概多少」，不作为可投资证据
  W4 红利低波100窗口 2017-05-26 ~ 2026-11-30（9.5 年）：D 换红利低波100

【分红处理】（v1 的最大弱点，v2 分层处理）
  红利低波/红利低波100/行业指数本地缓存是**价格指数**，不含分红。v2 分三层：
   (a) **真实股息率重构**（首选）：红利低波股息率 lxdyr_v1_CSIH30269 逐日实际值
       （2016-01-04 起，2640 个交易日，中位 4.91%，最新 4.68%），
       月收益率 = 价格月收益率 + 当月实际股息率/12
   (b) **固定股息率近似**（2013-12~2015-12 无实际股息率时）：默认 4.5%/年，
       另跑 3.5% / 5.5% 敏感性；并用 2016-2026 段**校验「固定 vs 实际」的年化误差**，
       误差 ≤0.5pp/年 才认为该近似可用
   (c) **真实基金净值**（最真实）：直接用 005561 等复权净值，已含分红与费用

【成本与再平衡】单边交易成本 0.30%；季末再平衡；非季末任一账户偏离目标 ≥5pp 才
  再平衡。不计个人所得税、申购费折扣、QDII 溢价、最小交易额。同 docs/24、31 口径。

【数据地基】（全部本地，2026-12-24 实测）
  · 指数日收盘：`data/cache/eqcs_v2_<code>.pkl`，共 322 个，多数自 2005-01-01 起
  · 指数 PE：同上 `pe` 字段，用于 E 桶估值分位与低估定投
  · 红利低波股息率：`data/cache/lxdyr_v1_CSIH30269.pkl`（2016-01-04 起，n=2640）
  · 红利低波100股息率：`data/cache/lxdyr_v1_CSI930955.pkl`（2017-05-26 起）
  · 债券财富：`data/cache/bond_index_wealth.pkl`（2002-01-03 起，n=6243）
  · 基金净值：`data/cache/nav_<code>.pkl`（复权净值）
  · **官方发布日铁律**：H30269 红利低波发布 2013-12-19；930955 红利低波100 发布 2017-05-26；
    800消费/800医卫/800信息 发布 2009-07-03；中证银行/证券公司 发布 2013-07-15；
    全指可选/医药/信息 发布 2011-08-02。发布日之前为回溯编制，**不可投资**。

用法
----
    .venv\\Scripts\\python.exe scripts\\three_bucket_backtest_v2.py
    .venv\\Scripts\\python.exe scripts\\three_bucket_backtest_v2.py --json docs\\three_bucket_v2_result.json
    .venv\\Scripts\\python.exe scripts\\three_bucket_backtest_v2.py --window W2 --equity EA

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

# ---------------------------------------------------------------- 预登记常量

BOND_FEE = 0.005          # 纯债持续费用假设 0.50%/年
AMMO_RATE = 0.015         # 弹药（现金类）计息 1.50%/年
AMMO_RATE_ALT = 0.025     # 敏感性 2.50%/年
DIV_YIELD_DEFAULT = 0.045   # 红利低波固定股息率近似（仅在无实际股息率时使用）
DIV_YIELD_SENS = (0.035, 0.055)   # 固定股息率敏感性区间
IND_DIV_YIELD = 0.015     # 行业指数年化股息率近似（消费/医药/信息普遍较低）
COST_ONEWAY = 0.003       # 单边交易成本
MONTHLY_INFLOW = 0.01 / 12.0   # 每月新增现金 = 初始资产的 1%/12
DRIFT_TRIGGER = 0.05      # 非季末再平衡触发带 5pp
BOND_FLOOR = 0.15         # 债仓（纯债+弹药）合计下限

END = pd.Timestamp("2026-11-30")

WEIGHTS_MKT = {"erp": 0.40, "margin": 0.25, "ivix": 0.20, "m1m2": 0.15}

PROFILES = {
    "B0 平衡（默认）": {"D": 0.25, "B": 0.35, "A": 0.10, "E": 0.30},
    "B1 防守": {"D": 0.20, "B": 0.45, "A": 0.10, "E": 0.25},
    "B2 进取": {"D": 0.30, "B": 0.25, "A": 0.10, "E": 0.35},
}
KEYS = ("D", "B", "A", "E")

# 窗口定义：名称 → (起, 说明, D 桶真实基金 or None)
WINDOWS = {
    "W1": (pd.Timestamp("2013-12-19"), "主窗口·红利低波发布日起（可投资）", None),
    "W2": (pd.Timestamp("2018-04-26"), "真实基金窗口·D用005561净值（最保守）", "005561"),
    "W3": (pd.Timestamp("2006-01-31"), "超长观察·含回溯编制段（不可投资，仅风格参考）", None),
    "W4": (pd.Timestamp("2017-05-26"), "红利低波100窗口·D换930955", None),
}

# E 桶行业组合（预登记）
EQUITY_VARIANTS = {
    "EA": {"name": "核心三行业等权(消费/医药/信息)", "indices": ["000932", "000933", "000935"], "funds": None},
    "EB": {"name": "五行业分散等权(+银行/证券)", "indices": ["000932", "000933", "000935", "399986", "399975"], "funds": None},
    "EC": {"name": "全指行业等权(可选/医药/信息)", "indices": ["000989", "000991", "000993"], "funds": None},
    "ED": {"name": "真实行业基金等权(消费80/医药/信息)", "indices": None, "funds": ["217017", "160219", "160626"]},
}

# 官方发布日（可投资起点）——2026-12-24 经中证官网 index-basic-info 与 akshare 列表交叉核实
PUBLISH_DATE = {
    "30269": "2013-12-19",    # 中证红利低波动指数（本地缓存 publish 为空，此处补权威值）
    "H30269": "2013-12-19",
    "930955": "2017-05-26",   # 中证红利低波动100指数
    "000922": "2008-05-26",   # 中证红利指数（v2 不作持仓，仅校验用）
    "000932": "2009-07-03",   # 中证主要消费（800消费）
    "000933": "2009-07-03",   # 中证医药卫生（800医卫）
    "000935": "2009-07-03",   # 中证信息技术（800信息）
    "399986": "2013-07-15",   # 中证银行
    "399975": "2013-07-15",   # 证券公司
    "000989": "2011-08-02",   # 中证全指可选消费
    "000991": "2011-08-02",   # 中证全指医药卫生
    "000993": "2011-08-02",   # 中证全指信息技术
}
# 指数基日（用于识别「发布日早于基日」这类中证官网自身的错误）
BASE_DATE = {
    "30269": "2005-12-30", "930955": "2005-12-30", "000922": "2004-12-31",
    "000932": "2004-12-31", "000933": "2004-12-31", "000935": "2004-12-31",
}

D_INDEX = {"W1": "30269", "W3": "30269", "W2": "30269", "W4": "930955"}
D_DYR_FILE = {"30269": "lxdyr_v1_CSIH30269.pkl", "930955": "lxdyr_v1_CSI930955.pkl"}

# 真实红利低波基金（D 桶最保守口径）
D_REAL_FUND = {"code": "005561", "name": "创金合信中证红利低波动指数A", "start": "2018-04-26"}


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


def _fund_start(code: str) -> pd.Timestamp:
    """基金净值序列的首个日期（≈成立/可投资起点）。"""
    return _nav_series(code).index.min()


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


def _index_pe(cs_code: str) -> pd.Series | None:
    for kind in ("v2", "v1"):
        p = os.path.join(CACHE, f"eqcs_{kind}_{cs_code}.pkl")
        if os.path.exists(p):
            raw = pickle.load(open(p, "rb"))
            pe = raw.get("pe") or []
            if not pe:
                return None
            data = {}
            for k, v in pe:
                try:
                    fv = float(v)
                    if fv > 0:
                        data[pd.Timestamp(str(k))] = fv
                except Exception:
                    continue
            s = pd.Series(data).sort_index()
            return s[~s.index.duplicated(keep="last")] if len(s) else None
    return None


def _pairs_to_series(pairs):
    data = {}
    for d, v in pairs or []:
        try:
            data[pd.Timestamp(str(d))] = float(v)
        except Exception:
            continue
    s = pd.Series(data).sort_index()
    return s[~s.index.duplicated(keep="last")] if len(s) else pd.Series(dtype=float)


def _dyr_series(code: str) -> pd.Series:
    """指数股息率（小数，如 0.0468）。"""
    fn = D_DYR_FILE.get(code)
    if not fn:
        return pd.Series(dtype=float)
    p = os.path.join(CACHE, fn)
    if not os.path.exists(p):
        return pd.Series(dtype=float)
    return _pairs_to_series(pickle.load(open(p, "rb"))).astype(float)


def _publish_start(cs_code: str) -> pd.Timestamp | None:
    v = PUBLISH_DATE.get(cs_code)
    if not v:
        return None
    try:
        return pd.Timestamp(v)
    except Exception:
        return None


def _price_monthly_return(cs_code: str, div_yield: float,
                          dyr: pd.Series | None = None,
                          fixed_fallback: float = DIV_YIELD_DEFAULT) -> pd.Series | None:
    """价格指数 → 近似全收益。

    月收益率 = 价格月收益率 + 股息率/12。
    若提供了逐日实际股息率 `dyr`（小数），则**优先用当月实际股息率**（按当月均值），
    缺实际值的月份退回 `fixed_fallback`。这样 2016 年之后用真实分红、之前用固定近似，
    两段在月度层面自然衔接。
    """
    s = _index_close(cs_code)
    if s is None or s.dropna().empty:
        return None
    m = _monthly_last(s)
    r = m.pct_change().dropna()
    if dyr is not None and len(dyr):
        dm = _monthly_last(dyr)
        y = dm.reindex(r.index, method="ffill")
        # 实际股息率缺失时（该月之前）用固定值补齐
        y = y.fillna(fixed_fallback)
        y = y.clip(lower=0.0, upper=0.20)   # 防御：股息率不可能超过 20%
        return r + y / 12.0
    return r + div_yield / 12.0


def _bond_monthly_return(short: bool = False) -> pd.Series:
    fn = "bond_index_wealth_short.pkl" if short else "bond_index_wealth.pkl"
    bw = pd.read_pickle(os.path.join(CACHE, fn))
    bs = pd.Series(bw["value"].to_numpy(), index=pd.to_datetime(bw["date"])).sort_index()
    gross = _monthly_last(bs).pct_change()
    return (1.0 + gross) / (1.0 + BOND_FEE) ** (1.0 / 12.0) - 1.0


def load_asset_returns(window: str = "W1", equity_key: str = "EA",
                       div_yield: float = DIV_YIELD_DEFAULT,
                       use_real_dyr: bool = True) -> tuple[pd.DataFrame, list[str]]:
    """返回 (月度收益表, 代理说明)。列：D / B / A / E。

    **回溯编制段必须点名**：用户要求「回撤时间拉长」，但拉长到指数发布日之前
    只能用中证**回溯编制**的历史（发布前按编制规则倒推计算），当年不存在、
    也买不到。因此说明里逐个资产点名其「发布日之前的历史不可投资」，
    绝不把回溯段混进可投资结论。
    """
    notes = []
    wstart, wdesc, real_d_fund = WINDOWS[window]
    d_code = D_INDEX[window]
    notes.append(f"窗口 {window}：{wdesc}（{wstart.date()} ~ {END.date()}）")
    backfilled: list[str] = []   # 记录「发布日之前的历史」有哪些资产受影响

    # --- D 红利
    if real_d_fund:
        D = _fund_monthly_return(real_d_fund)
        notes.append(f"D 用真实基金 {real_d_fund} 复权净值（{D_REAL_FUND['name']}，"
                     f"{D_REAL_FUND['start']} 起，已含分红与费用）")
    else:
        dyr = _dyr_series(d_code) if use_real_dyr else pd.Series(dtype=float)
        D = _price_monthly_return(d_code, div_yield, dyr=dyr if len(dyr) else None,
                                  fixed_fallback=div_yield)
        pub = PUBLISH_DATE.get(d_code, "?")
        notes.append(f"D 用{'红利低波' if d_code == '30269' else '红利低波100'}({d_code}) 价格指数 + 股息率补回"
                     f"（官方发布日 {pub}）")
        if len(dyr):
            notes.append(f"  · 实际股息率区间 {dyr.index.min().date()} ~ {dyr.index.max().date()}，"
                         f"中位 {dyr.median():.2%}、最新 {dyr.iloc[-1]:.2%}（lxdyr 本地缓存）")
            notes.append(f"  · 实际股息率缺失的月份（早于 {dyr.index.min().date()}）用固定 "
                         f"{div_yield:.1%}/年 近似，须以校验误差为准")
        else:
            notes.append(f"  · 无实际股息率缓存，全程用固定 {div_yield:.1%}/年 近似（**精度较低**）")
        if pub != "?" and pd.Timestamp(pub) > wstart:
            backfilled.append(f"D {d_code} 红利指数：官方发布日 {pub}，"
                              f"本窗口起点 {wstart.date()} 早于发布日 → "
                              f"{wstart.date()} ~ {pub} 为中证**回溯编制**历史，当年买不到")

    # --- B 纯债
    B = _bond_monthly_return(short=False)
    notes.append("B 用中债新综合财富指数 − 0.50%/年费用假设（2002-01-03 起，n=6243）")

    # --- A 弹药
    A = pd.Series(AMMO_RATE / 12.0, index=B.index, name="A")
    notes.append(f"A 弹药按常数 {AMMO_RATE:.2%}/年 计息（无货基净值缓存）")

    # --- E 行业指数
    spec = EQUITY_VARIANTS[equity_key]
    if spec["funds"]:
        parts = {c: _fund_monthly_return(c) for c in spec["funds"]}
        E = pd.concat(parts, axis=1).mean(axis=1)
        notes.append(f"E 用真实行业基金等权：{' / '.join(spec['funds'])}（{spec['name']}）")
        notes.append("  · 基金净值已含分红与费用，是**最真实可投资**的行业口径")
        for c in spec["funds"]:
            try:
                pub = pd.Timestamp(_fund_start(c))
            except Exception:
                continue
            if pub > wstart:
                backfilled.append(f"E {c} 行业基金：成立日 {pub.date()}，"
                                  f"本窗口起点 {wstart.date()} 更早 → 该段无真实净值，"
                                  f"等权组合在 {pub.date()} 前实际只用已成立者")
    else:
        parts = {}
        for c in spec["indices"]:
            r = _price_monthly_return(c, IND_DIV_YIELD)
            if r is not None:
                parts[c] = r
        E = pd.concat(parts, axis=1).mean(axis=1) if parts else pd.Series(dtype=float)
        notes.append(f"E 用行业指数等权：{' / '.join(spec['indices'])}（{spec['name']}）")
        notes.append(f"  · 价格指数 + {IND_DIV_YIELD:.1%}/年 股息补回（行业指数股息率普遍较低）")
        for c in spec["indices"]:
            pub = PUBLISH_DATE.get(c, "?")
            notes.append(f"  · {c} 官方发布日 {pub}")
            if pub != "?" and pd.Timestamp(pub) > wstart:
                backfilled.append(f"E {c} 行业指数：官方发布日 {pub}，"
                                  f"本窗口起点 {wstart.date()} 早于发布日 → "
                                  f"{wstart.date()} ~ {pub} 为中证**回溯编制**历史，当年买不到")

    df = pd.concat({"D": D, "B": B, "A": A, "E": E}, axis=1, sort=True)
    df = df.dropna(subset=["D", "B", "A", "E"])

    if backfilled:
        notes.append("【回溯编制段警示】本窗口含不可投资区间，以下资产在其发布日之前为指数公司回溯计算：")
        for b in backfilled:
            notes.append("  ⚠ " + b)
        notes.append("  → 含回溯段的 CAGR 只能当「风格参考」，**不能当成你当年能拿到的收益**。")
    else:
        notes.append("【回溯编制段检查】本窗口所有资产均在其发布日/成立日之后 → **全程可投资**。")
    return df, notes


# ---------------------------------------------------------------- 信号（时点、无前视）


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


def load_signal_series(d_index: str = "30269") -> pd.DataFrame:
    """市场情绪综合分 + 红利天气分，月末时点值，仅用 ≤月末可见数据。

    **v2 变更**：红利天气的输入改用红利低波自身股息率与点位（与 D 桶一致）。
    """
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

    # 红利天气：红利低波股息率水平50% + 点位反向分位25% + 股息率分位25%（5年滚动）
    dyr = _dyr_series(d_index) * 100.0
    close = _index_close(d_index)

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
        if len(dyr) and close is not None:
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
    index: pd.Index | None = None,
) -> pd.DataFrame:
    """预登记规则 R1~R4。返回各月末目标权重（D/B/A/E，合计恒为1）。

    `index`：要覆盖的目标日期轴（一般传收益表的完整月序）。**必须传**，
    因为信号序列往往比收益序列晚（本项目市场情绪指标最早只到 2013-01），
    若不补齐，回测起点早于信号起点的窗口（如 W3 2006 起）会出现
    「目标权重全 NaN → 净值全 NaN → 指标为空 → KeyError」的崩溃。
    信号缺失的月份按**中性**处理：情绪倾斜=0、天气倾斜=0、弹药不投放，
    即该月就是基准比例。这是诚实做法——没有数据时不假装能择时。
    """
    if index is not None:
        sig = sig.reindex(index).ffill()
    dates = sig.index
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
    ammo_shift = []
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

        D, B, A, E = base["D"], base["B"], base["A"], base["E"]
        if dynamic:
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
            D += w / 100.0
            E -= w / 100.0
            E += dep
            A -= dep
        if B + A < bond_floor:
            gap = bond_floor - (B + A)
            B += gap
            E -= gap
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


def _simulate_once(
    returns: pd.DataFrame,
    targets: pd.DataFrame,
    *,
    start: pd.Timestamp,
    end: pd.Timestamp,
    ammo_rate: float,
    monthly_inflow: float,
    dynamic_cashflow: bool,
) -> dict:
    r = returns.copy()
    r["A"] = ammo_rate / 12.0
    r = r[["D", "B", "A", "E"]].dropna()
    idx = r.index[(r.index >= start) & (r.index <= end)]
    if len(idx) < 24:
        raise ValueError(f"样本太短：{len(idx)}（{start.date()} ~ {end.date()}）")

    tg = targets.reindex(idx).ffill()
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
        if dynamic_cashflow and monthly_inflow > 0 and i > 0:
            inflow = monthly_inflow * 1.0
            inflow_total += inflow
            tgt = tg.iloc[i].to_dict()
            bond_now = units["B"] + units["A"]
            bond_tgt = (tgt["B"] + tgt["A"]) * (total + inflow)
            if bond_now < bond_tgt - 1e-12:
                gap = bond_tgt - bond_now
                add = min(gap, inflow)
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

        tgt = tg.iloc[i].to_dict()
        drift = max(abs(units[k] / total - tgt[k]) for k in KEYS)
        if (d.month in (3, 6, 9, 12) and i > 0) or drift >= DRIFT_TRIGGER:
            new_units = {k: tgt[k] * total for k in KEYS}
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


def simulate(
    returns: pd.DataFrame,
    targets: pd.DataFrame,
    *,
    start: pd.Timestamp,
    end: pd.Timestamp = END,
    ammo_rate: float = AMMO_RATE,
    monthly_inflow: float = MONTHLY_INFLOW,
    dynamic_cashflow: bool = True,
) -> dict:
    """返回两条净值线（同 docs/30、31 的教训，两种口径必须分开看）：
      - `nav`      含每月新增现金 → 资金路径；
      - `nav_twr`  无新增现金     → 时间加权收益 TWR，绩效指标一律用这条。
    """
    nav_flow = _simulate_once(returns, targets, start=start, end=end,
                              ammo_rate=ammo_rate, monthly_inflow=monthly_inflow,
                              dynamic_cashflow=dynamic_cashflow)
    if dynamic_cashflow and monthly_inflow > 0:
        nav_twr = _simulate_once(returns, targets, start=start, end=end,
                                 ammo_rate=ammo_rate, monthly_inflow=0.0, dynamic_cashflow=False)
    else:
        nav_twr = nav_flow
    return {"nav": nav_flow["nav"], "weights": nav_flow["weights"],
            "nav_twr": nav_twr["nav"], "weights_twr": nav_twr["weights"],
            "turnover_oneway_annual": nav_flow["turnover_oneway_annual"],
            "inflow_total": nav_flow["inflow_total"],
            "contributed": nav_flow["contributed"]}


# ---------------------------------------------------------------- 绩效指标（含回撤时长）


def drawdown_profile(nav: pd.Series) -> dict:
    """回撤画像：深度之外，还给出持续与修复时长。

    用户 2026-12-24 要求「回撤时间拉长」，因此这里除了最大回撤深度，
    还输出：峰→谷月数、谷→回到前高的修复月数、最长水下期月数。
    """
    nav = nav.dropna()
    if len(nav) < 3:
        return {}
    peak = nav.cummax()
    dd = nav / peak - 1.0
    mdd = float(dd.min())
    trough = dd.idxmin()

    # 峰：最大回撤之前的最近一次新高日
    pre = nav.loc[:trough]
    peak_day = pre.idxmax() if len(pre) else nav.index[0]

    # 峰→谷月数
    dur_m = int(round((trough - peak_day).days / 30.44))

    # 修复：谷之后首次回到前高
    peak_val = float(peak.loc[trough])
    after = nav.loc[trough:]
    rec = after[after >= peak_val * (1 - 1e-12)]
    repair_m = int(round((rec.index[0] - trough).days / 30.44)) if len(rec) else None

    # 最长水下期（连续低于前高的最长月数）
    under = dd < -1e-12
    max_run = 0
    run = 0
    for flag in under:
        if flag:
            run += 1
            max_run = max(max_run, run)
        else:
            run = 0
    return {"mdd": mdd, "peak_day": str(pd.Timestamp(peak_day).date()),
            "trough_day": str(pd.Timestamp(trough).date()),
            "dd_dur_m": dur_m, "repair_m": repair_m, "underwater_max_m": int(max_run)}


def rolling_drawdown(nav: pd.Series, years: int) -> dict:
    """滚动窗口内的最差回撤（深度与发生窗口）。"""
    nav = nav.dropna()
    win = years * 12
    if len(nav) < win + 1:
        return {}
    worst = None
    worst_span = None
    vals = nav.to_numpy()
    idx = nav.index
    for i in range(win, len(vals)):
        seg = pd.Series(vals[i - win:i + 1])
        dd = seg / seg.cummax() - 1.0
        m = float(dd.min())
        if worst is None or m < worst:
            worst = m
            worst_span = f"{idx[i - win].date()}~{idx[i].date()}"
    return {"worst_mdd": worst, "span": worst_span}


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
    dp = drawdown_profile(nav)
    sharpe = float((cagr - 0.015) / vol) if vol > 0 else float("nan")
    calmar = float(cagr / abs(dp["mdd"])) if dp.get("mdd", 0) < 0 else float("nan")
    w10 = nav / nav.shift(120) - 1.0
    w10 = w10.dropna()
    worst10 = float((1.0 + w10.min()) ** (1 / 10.0) - 1.0) if len(w10) else None
    share8 = float(((1.0 + w10) ** (1 / 10.0) - 1.0 >= 0.08).mean()) if len(w10) else None
    out = {"cagr": cagr, "vol": vol, "mdd": dp.get("mdd"), "repair_m": dp.get("repair_m"),
           "sharpe": sharpe, "calmar": calmar, "worst_10y": worst10, "share_8pct": share8,
           "years": years}
    out.update({f"dd_{k}": v for k, v in dp.items() if k not in ("mdd", "repair_m")})
    for y in (3, 5, 10):
        rd = rolling_drawdown(nav, y)
        if rd:
            out[f"roll{y}y_mdd"] = rd["worst_mdd"]
            out[f"roll{y}y_span"] = rd["span"]
    return out


# ---------------------------------------------------------------- 主流程


def dividend_validation() -> list[dict]:
    """校验「固定股息率近似 vs 实际股息率」的年化误差。

    为什么必须做：v1 用固定股息率（红利 4.5%）补回价格指数，被用户质疑过。
    v2 在 2016-2026 有实际股息率，正好可以量化这个近似的误差。
    方法：同一段价格序列，分别用 (a) 逐日实际股息率、(b) 固定 4.5% 重构全收益，
    比较两者的年化收益差。

    **窗口对齐纪律**：两条序列必须在**同一段月份**上比较。实际股息率从某个日期才可得，
    因此校验段的起点取「实际股息率可得的第一个完整月」，否则缺失月会被 pandas 的
    prod()/mean() 静默跳过，造成两条序列窗口不同、差异虚高（红利低波100 首跑时
    就出现过 +3.69pp/年的假差异，实为窗口未对齐）。
    """
    rows = []
    for code, label in (("30269", "红利低波"), ("930955", "红利低波100")):
        s = _index_close(code)
        dyr = _dyr_series(code)
        if s is None or not len(dyr):
            continue
        m = _monthly_last(s).pct_change().dropna()
        # 校验段起点 = 实际股息率第一个可得月份的下一个月（保证当月有实际值可用）
        dyr_first_month = dyr.index.min().to_period("M").to_timestamp("M") + pd.Timedelta(days=1)
        start = max(pd.Timestamp("2016-02-29"), dyr_first_month)
        m = m[(m.index >= start) & (m.index <= END)]
        if len(m) < 24:
            continue
        dm = _monthly_last(dyr).reindex(m.index, method="ffill")
        # 防御：若仍有缺失（理论上不应发生，因为起点已对齐），显式用固定值补并计数
        missing = int(dm.isna().sum())
        dm = dm.fillna(DIV_YIELD_DEFAULT).clip(lower=0.0, upper=0.20)
        r_real = m + dm / 12.0
        r_fix = m + DIV_YIELD_DEFAULT / 12.0
        n = len(m)
        c_real = float((1.0 + r_real).prod() ** (12.0 / n) - 1.0)
        c_fix = float((1.0 + r_fix).prod() ** (12.0 / n) - 1.0)
        rows.append({"index": label, "code": code,
                     "span": f"{m.index.min().date()}~{m.index.max().date()}",
                     "n": n, "dyr_start": str(dyr.index.min().date()),
                     "missing_filled": missing,
                     "实际股息率中位": float(dm.median()),
                     "cagr_实际": c_real, "cagr_固定4.5%": c_fix,
                     "年化差_pp": (c_fix - c_real) * 100.0})
    return rows


def run_case(returns, sig, base, start, ammo_rate: float = AMMO_RATE,
             monthly_inflow: float = MONTHLY_INFLOW, **kw) -> dict:
    tg = build_targets(base, sig, index=returns.index, **kw)
    # 注意：ammo_rate / monthly_inflow 必须显式透传。早期版本漏传了 ammo_rate，
    # 导致「弹药利率敏感性」扫描的五档结果完全相同（静默用了默认 1.5%），
    # 灵敏度检验因此失效。凡是做敏感性扫描的参数，都必须确认真的传到底。
    res = simulate(returns, tg, start=start, ammo_rate=ammo_rate,
                    monthly_inflow=monthly_inflow)
    m = metrics(res["nav_twr"], start, END)
    m["turnover_oneway_annual"] = res["turnover_oneway_annual"]
    m["last_weights"] = {k: float(res["weights_twr"][f"w_{k}"].iloc[-1]) for k in KEYS}
    navf = res["nav"].dropna()
    if len(navf):
        m["path_contributed"] = float(res["contributed"])
        m["path_final"] = float(navf.iloc[-1])
        m["path_gain"] = float(navf.iloc[-1] / res["contributed"] - 1.0)
    return m


def run(window: str = "W1", equity_key: str = "EA",
        div_yield: float = DIV_YIELD_DEFAULT, ammo_rate: float = AMMO_RATE,
        monthly_inflow: float = MONTHLY_INFLOW) -> dict:
    wstart, wdesc, _ = WINDOWS[window]
    rets, notes = load_asset_returns(window=window, equity_key=equity_key, div_yield=div_yield)
    d_code = D_INDEX[window]
    sig = load_signal_series(d_index=d_code)

    out: dict = {"window": window, "window_desc": wdesc,
                 "start": str(wstart.date()), "end": str(END.date()),
                 "equity_key": equity_key, "equity_name": EQUITY_VARIANTS[equity_key]["name"],
                 "div_yield": div_yield, "ammo_rate": ammo_rate,
                 "notes": notes, "cases": {}}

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
    for name, (base, kw) in base_cases.items():
        try:
            out["cases"][name] = run_case(rets, sig, base, wstart,
                                          ammo_rate=ammo_rate,
                                          monthly_inflow=monthly_inflow, **kw)
        except Exception as e:
            out["cases"][name] = {"_err": f"{type(e).__name__}: {str(e)[:120]}"}

    # 两仓 60/40 最简对照
    simple = pd.DataFrame({"D": 0.0, "B": 0.40, "A": 0.0, "E": 0.60}, index=rets.index)
    try:
        res = simulate(rets, simple, start=wstart, ammo_rate=ammo_rate,
                       monthly_inflow=monthly_inflow)
        m = metrics(res["nav_twr"], wstart, END)
        m["turnover_oneway_annual"] = res["turnover_oneway_annual"]
        out["cases"]["C3 两仓60/40（最简对照）"] = m
    except Exception as e:
        out["cases"]["C3 两仓60/40（最简对照）"] = {"_err": f"{type(e).__name__}: {str(e)[:120]}"}

    # 分段
    out["segments"] = {}
    for name, (base, kw) in [("D1 动态B0（R1~R5全开）", (PROFILES["B0 平衡（默认）"], dict(dynamic=True))),
                             ("C0 静态B0（无动态）", (PROFILES["B0 平衡（默认）"], dict(dynamic=False)))]:
        tg = build_targets(base, sig, index=rets.index, **kw)
        res = simulate(rets, tg, start=wstart, ammo_rate=ammo_rate,
                       monthly_inflow=monthly_inflow)
        nav = res["nav_twr"]
        mid = pd.Timestamp("2020-12-31")
        seg = {}
        if wstart < mid:
            seg["前半段"] = metrics(nav, wstart, mid)
            seg["后半段"] = metrics(nav, mid, END)
        else:
            seg["全段"] = metrics(nav, wstart, END)
        out["segments"][name] = seg
    return out


def start_sensitivity(window: str = "W1", equity_key: str = "EA") -> list[dict]:
    """起点敏感性：同一静态 B0 方案，从不同月份起步。"""
    wstart, _, _ = WINDOWS[window]
    rets, _notes = load_asset_returns(window=window, equity_key=equity_key)
    sig = load_signal_series(d_index=D_INDEX[window])
    base = PROFILES["B0 平衡（默认）"]
    tg = build_targets(base, sig, dynamic=False, index=rets.index)
    rows = []
    for s in ["2014-01-31", "2015-01-31", "2016-01-31", "2017-01-31", "2018-01-31",
              "2019-01-31", "2020-01-31", "2021-01-31", "2022-01-31", "2023-01-31"]:
        st = pd.Timestamp(s)
        if st < wstart:
            continue
        try:
            res = simulate(rets, tg, start=st, end=END)
        except Exception:
            continue
        m = metrics(res["nav_twr"], st, END)
        if m:
            m["start"] = s
            rows.append(m)
    return rows


def equity_sweep(window: str = "W1", equity_key: str = "EA") -> list[dict]:
    """权益中枢扫描：总权益从 30% 扫到 100%。研究扫描，不是推荐。"""
    wstart, _, _ = WINDOWS[window]
    rets, _notes = load_asset_returns(window=window, equity_key=equity_key)
    sig = load_signal_series(d_index=D_INDEX[window])
    rows = []
    for eq in [0.30, 0.40, 0.45, 0.55, 0.65, 0.75, 0.85, 1.00]:
        D = eq * 0.4545
        E = eq * 0.5455
        rest = 1.0 - eq
        A = rest / 4.5
        B = rest - A
        tg = pd.DataFrame({"D": D, "B": B, "A": A, "E": E}, index=rets.index)
        try:
            res = simulate(rets, tg, start=wstart)
            m = metrics(res["nav_twr"], wstart, END)
            m["equity"] = eq
            rows.append(m)
        except Exception:
            continue
    return rows


def _pct(x, d=2):
    return "—" if x is None or (isinstance(x, float) and pd.isna(x)) else f"{x*100:.{d}f}%"


def _m(x):
    return "—" if x is None or (isinstance(x, float) and pd.isna(x)) else f"{int(x)}"


def _print_cases(out: dict):
    hdr = (f"{'方案':<26}{'CAGR':>8}{'波动':>8}{'最大回撤':>10}{'峰谷月':>7}{'修复月':>7}"
           f"{'水下月':>7}{'Sharpe':>8}{'Calmar':>8}{'换手/年':>9}{'最差10年':>9}{'≥8%占比':>9}")
    print(hdr)
    print("-" * len(hdr))
    for name, m in out["cases"].items():
        if not m or "_err" in m or "cagr" not in m:
            print(f"{name:<26}{str((m or {}).get('_err', '样本不足，未计算'))[:60]}")
            continue
        print(f"{name:<26}{_pct(m.get('cagr')):>8}{_pct(m.get('vol')):>8}{_pct(m.get('mdd')):>10}"
              f"{_m(m.get('dd_dd_dur_m')):>7}{_m(m.get('repair_m')):>7}{_m(m.get('dd_underwater_max_m')):>7}"
              f"{m.get('sharpe', float('nan')):>8.2f}{m.get('calmar', float('nan')):>8.2f}"
              f"{_pct(m.get('turnover_oneway_annual')):>9}{_pct(m.get('worst_10y')):>9}{_pct(m.get('share_8pct'),0):>9}")


def main():
    ap = argparse.ArgumentParser(description="三仓组合回测 v2（红利低波/债/行业指数，研究稿）")
    ap.add_argument("--json", dest="json_path", default=None, help="机器可读结果输出路径")
    ap.add_argument("--window", choices=list(WINDOWS), default="W1", help="窗口，默认 W1 主窗口")
    ap.add_argument("--equity", choices=list(EQUITY_VARIANTS), default="EA", help="E 桶行业组合")
    ap.add_argument("--div-yield", type=float, default=DIV_YIELD_DEFAULT, help="红利低波固定股息率近似")
    ap.add_argument("--ammo-rate", type=float, default=AMMO_RATE, help="弹药年化计息")
    ap.add_argument("--monthly-inflow", type=float, default=MONTHLY_INFLOW,
                    help="每月新增现金占初始资产的比例（默认 0.01/12≈0.083%%，即每年约投入初始资产的1%%）")
    ap.add_argument("--all-windows", action="store_true", help="跑全部窗口 W1~W4 做对照")
    ap.add_argument("--all-equity", action="store_true", help="跑全部 E 桶方案 EA~ED 做对照")
    ap.add_argument("--sweep", action="store_true", help="额外输出权益中枢扫描")
    ap.add_argument("--start-sens", action="store_true", help="额外输出起点敏感性")
    args = ap.parse_args()

    print("=" * 110)
    print("三仓组合回测 v2：红利低波 / 债仓(含弹药) / 行业指数股票（研究稿，不改生产规则）")
    print("=" * 110)
    print("用户 2026-12-24 修正：红利用红利低波/红利低波100（不用中证红利、不含自由现金流）；"
          "股票用行业指数；回撤时间拉长")
    print()

    # 分红近似校验（任何窗口都先给）
    dv = dividend_validation()
    print("【先决校验】固定股息率近似 vs 实际股息率（2016-02 起，同一段价格序列）")
    if dv:
        for r in dv:
            print(f"  {r['index']}({r['code']}) {r['span']} n={r['n']}：实际股息率中位 {r['实际股息率中位']:.2%}｜"
                  f"实际口径 CAGR {_pct(r['cagr_实际'])}｜固定4.5%口径 {_pct(r['cagr_固定4.5%'])}｜"
                  f"差 {r['年化差_pp']:+.2f}pp/年")
        print("  判据：|年化差| ≤0.5pp/年 → 固定近似可用于 2016 年前无实际股息率的月份；否则该段只能标注为低精度。")
    else:
        print("  无法校验（缺价格指数或股息率缓存）")
    print()

    windows = list(WINDOWS) if args.all_windows else [args.window]
    equities = list(EQUITY_VARIANTS) if args.all_equity else [args.equity]

    all_out = {"dividend_validation": dv, "runs": {}}
    for wk in windows:
        for ek in equities:
            print("=" * 110)
            try:
                out = run(window=wk, equity_key=ek, div_yield=args.div_yield, ammo_rate=args.ammo_rate,
                          monthly_inflow=args.monthly_inflow)
            except Exception as e:
                print(f"窗口 {wk} × {ek} 运行失败：{type(e).__name__}: {str(e)[:200]}")
                continue
            all_out["runs"][f"{wk}_{ek}"] = out
            print(f"窗口 {wk}：{out['window_desc']}")
            print(f"E 桶 {ek}：{out['equity_name']}｜样本 {out['start']} ~ {out['end']}｜"
                  f"弹药计息 {out['ammo_rate']:.2%}/年｜红利低波固定股息率近似 {out['div_yield']:.1%}/年")
            print(f"口径：单边成本 0.30%；季末再平衡、非季末偏离≥5pp 触发；债仓底仓下限 15%；"
                  f"每月新增现金=初始资产 {args.monthly_inflow*100:.3f}%（年化约 {args.monthly_inflow*12*100:.2f}%）")
            print("**下表 CAGR/波动/回撤/Sharpe 一律为 TWR（不含每月新增现金）**；「峰谷月」=最大回撤从峰到谷的月数，"
                  "「修复月」=从谷回到前高的月数，「水下月」=最长连续低于前高的月数")
            print("代理说明：")
            for n in out["notes"]:
                print("  " + n)
            print()
            _print_cases(out)
            print()
            print("分段 CAGR（TWR）：")
            for name, seg in out["segments"].items():
                print(f"  {name}: " + "；".join(
                    f"{k} {_pct(v.get('cagr'))}(回撤{_pct(v.get('mdd'))})" for k, v in seg.items() if v))
            print()

    if args.sweep:
        print("=" * 110)
        print("权益中枢扫描（静态三仓，其余按 债:弹药=3.5:1，D:E=45:55；研究扫描，不是推荐）")
        for wk in windows:
            sw = equity_sweep(window=wk, equity_key=args.equity)
            all_out.setdefault("equity_sweep", {})[wk] = sw
            print(f"\n窗口 {wk}：")
            h2 = (f"{'权益中枢':>10}{'CAGR':>9}{'波动':>9}{'最大回撤':>11}{'峰谷月':>7}"
                  f"{'修复月':>8}{'Sharpe':>8}{'Calmar':>8}{'最差10年':>10}{'≥8%占比':>9}")
            print(h2)
            print("-" * len(h2))
            for m in sw:
                print(f"{m['equity']*100:>9.0f}%{_pct(m['cagr']):>9}{_pct(m['vol']):>9}{_pct(m['mdd']):>11}"
                      f"{_m(m.get('dd_dd_dur_m')):>7}{_m(m.get('repair_m')):>8}"
                      f"{m['sharpe']:>8.2f}{m['calmar']:>8.2f}"
                      f"{_pct(m.get('worst_10y')):>10}{_pct(m.get('share_8pct'),0):>9}")
        print()

    if args.start_sens:
        print("=" * 110)
        print("起点敏感性（同一静态 B0 平衡方案，只换入场月份；TWR，不含新增现金）")
        for wk in windows:
            ss = start_sensitivity(window=wk, equity_key=args.equity)
            all_out.setdefault("start_sensitivity", {})[wk] = ss
            print(f"\n窗口 {wk}：")
            h3 = (f"{'起点':>12}{'CAGR':>9}{'波动':>9}{'最大回撤':>11}{'峰谷月':>7}"
                  f"{'修复月':>8}{'Sharpe':>8}{'Calmar':>8}{'最差10年':>10}{'≥8%占比':>9}")
            print(h3)
            print("-" * len(h3))
            for m in ss:
                print(f"{m['start']:>12}{_pct(m['cagr']):>9}{_pct(m['vol']):>9}{_pct(m['mdd']):>11}"
                      f"{_m(m.get('dd_dd_dur_m')):>7}{_m(m.get('repair_m')):>8}"
                      f"{m['sharpe']:>8.2f}{m['calmar']:>8.2f}"
                      f"{_pct(m.get('worst_10y')):>10}{_pct(m.get('share_8pct'),0):>9}")
        print()

    if args.json_path:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_path)), exist_ok=True)
        with open(args.json_path, "w", encoding="utf-8") as f:
            json.dump(all_out, f, ensure_ascii=False, indent=1, default=str)
        print(f"机器可读结果：{args.json_path}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
