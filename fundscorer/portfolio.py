# -*- coding: utf-8 -*-
"""投资组合比例参考工具（研究参考，不是生产规则，不构成投资建议）。

这个模块解决什么问题
--------------------
用户要的是「输入我的持仓和定投计划 → 输出我该怎么配、这个月该投几倍」。
本模块只做**参考计算与诊断**，读的是现有项目已经产出的数据（`web/data.js`
的 market 与 eq_index 节），**不改任何评分权重、筛选阈值、红线参数**，
也不写回 `web/data.js`。输出必须带口径与免责。

三仓口径（用户 2026-12-24 修正，本模块按修正后口径实现）
--------------------------------------------------------
  D  红利低波：红利低波 / 红利低波100 类基金合计
     （用户明确：**不用中证红利、不含自由现金流**——自由现金流已从口径移除）
  B  债仓·纯债：中短债 / 长债 / 利率信用债等
  A  债仓·弹药：货币基金 / 现金 / 存单（债仓的常备弹药，兼作再平衡弹药库）
  E  行业指数股票：**行业指数**（消费 / 医药 / 信息 等），不用宽基、不用海外
     （用户明确：**股票用行业指数**）

用户既定规则：债仓有固定底仓 10%~20% 并兼作弹药库；结余优先进债仓；
低估定投股票按估值给定投倍数。

参考比例从哪来（必须可追溯）
----------------------------
三档参考比例 = `scripts/three_bucket_backtest_v2.py` 的预登记 B1/B0/B2，
权重与本模块三档完全一致（稳健=B1、平衡=B0、进取=B2）。
历史证据来自 **2013-12-19 ~ 2026-11-30（12.9 年，全程可投资）** 的 TWR 回测
（单边成本 0.30%、季末再平衡、债仓底仓下限 15%、弹药 1.5%/年计息、红利低波股息率补回）。
**⚠ 收益序列是「价格指数 + 股息补回」的近似全收益，不是真实全收益指数**：
D 用 30269 价格指数 + 实际股息率补回（2016-01-04 前用固定 4.5%/年 近似），E 用行业价格指数 +
1.50%/年 股息补回（行业实际股息率普遍更低，此假设偏乐观）。真实全收益序列取不到——
中证官网公开接口里没有红利低波/红利低波100 的全收益代码，理杏仁 Open API 免费额度已用尽。
详见 `docs/32 §9`。
**这些是研究参考值，不是生产参数**；改动它们需要用户确认并另行说明。
详见 `docs/32-三仓回测v2与参考工具口径修正.md`（v1 口径与已作废数字见 `docs/31`）。

历史可达性的诚实结论（不得粉饰）
--------------------------------
按修正后口径与可投资样本（红利低波发布日起），三档参考比例的历史年化为
**静态 7.30%~8.50%、动态 7.56%~8.79%**，最大回撤 −14.84%~−23.59%。
但必须同时记住四件事：
  1. **入场时点的运气比比例本身影响更大**：同一平衡方案，2014-01 起步年化 7.96%，
     2021-01 起步只有 3.70%。
  2. **近 5 年（2021-2026）任何方案都只有 3.1%~3.8%/年**——高收益集中在 2014~2020。
  3. **回撤深度会骗人，修复时间才是痛苦程度**：四个行业组合最大回撤深度几乎相同
     （−19%~−21%），但修复时间从 20 个月到 52 个月不等。
  4. **8% 只在特定起点下出现**：平衡档 10 年滚动窗口里 ≥8% 的占比，静态 17%、动态 28%。
因此本工具**不承诺 8%**，而是给出「按你的风险预算，历史上大概在什么区间、
缺口有多大、需要什么代价」。

免责声明：历史业绩不代表未来，本工具输出为数据分析研究结论，不构成投资建议。
"""
from __future__ import annotations

import json
import os
import re

# ---------------------------------------------------------------- 常量

BUCKETS = ("D", "B", "A", "E")

BUCKET_LABEL = {
    "D": "红利低波",
    "B": "债仓·纯债",
    "A": "债仓·弹药/现金",
    "E": "行业指数股票",
}

BUCKET_DESC = {
    "D": "红利低波 / 红利低波100 类基金合计（2026-12-24 用户修正：不用中证红利、不含自由现金流）",
    "B": "中短债 / 长债 / 利率债 / 信用债等纯债，组合的压舱石",
    "A": "货币基金 / 现金 / 存单，债仓内常备弹药，再平衡与恐慌时补仓用",
    "E": "行业指数（消费 / 医药 / 信息 等），长期收益的主要来源，也是回撤的主要来源"
         "（2026-12-24 用户修正：用行业指数，不用宽基、不用海外）",
}

# 债仓 = B + A；用户要求底仓 10%~20% 且兼作弹药库
BOND_FLOOR_MIN = 0.10
BOND_FLOOR_MAX = 0.20
AMMO_TARGET = 0.10          # 弹药常备目标（占总资产）
AMMO_MIN = 0.05             # 投放下限（docs/28 滞回 H1 口径）

EQUITY_RANGE = (0.30, 0.80)   # 总权益合理区间（含 D）

# 三档参考比例：与 scripts/three_bucket_backtest_v2.py 的 B1/B0/B2 完全一致
#   稳健=B1（总权益45%）、平衡=B0（总权益55%）、进取=B2（总权益65%）
# hist       = 静态持有（不做动态调节）的 TWR 回测结果
# hist_dyn   = 动态调节（R1~R5 全开：情绪倾斜 / 红利天气 / 弹药投放 / 估值定投）的结果
# 口径：2013-12-19~2026-11-30（12.9 年，全程可投资），TWR 不含每月新增现金，
#       单边成本 0.30%，季末再平衡，债仓底仓下限 15%，弹药 1.5%/年计息，
#       D 红利低波价格指数 + 实际股息率补回（2016-01-04 前固定 4.5%/年），
#       E 行业价格指数 + 1.50%/年 股息补回（近似全收益，非真实全收益指数，见 docs/32 §9）。
#       repair_m = 最大回撤修复月数（谷回到前高）；underwater_m = 最长连续低于前高月数。
PROFILES = {
    "稳健": {
        "weights": {"D": 0.20, "B": 0.45, "A": 0.10, "E": 0.25},
        "equity": 0.45,
        "hist": {"cagr": 0.0730, "vol": 0.0848, "mdd": -0.1499, "sharpe": 0.6837,
                 "calmar": 0.4870, "worst_10y": 0.0406, "share_8pct": 0.0278,
                 "repair_m": 19, "underwater_m": 27, "turnover": 0.0940,
                 "dd_peak": "2015-05-31", "dd_trough": "2016-02-29"},
        "hist_dyn": {"cagr": 0.0756, "vol": 0.0898, "mdd": -0.1484, "sharpe": 0.6746,
                     "calmar": 0.5095, "worst_10y": 0.0436, "share_8pct": 0.1111,
                     "repair_m": 19, "underwater_m": 27, "turnover": 0.1631},
        "hist_alt_starts": (0.0370, 0.0796),   # 起点敏感性区间（2021-01 ~ 2014-01 起步实测）
        "fit": "可接受最大回撤约 15%、优先控制亏损的人",
        "note": "三档里风险调整后最好（静态 Sharpe 0.68、Calmar 0.49），但绝对收益最低",
    },
    "平衡": {
        "weights": {"D": 0.25, "B": 0.35, "A": 0.10, "E": 0.30},
        "equity": 0.55,
        "hist": {"cagr": 0.0785, "vol": 0.1033, "mdd": -0.1966, "sharpe": 0.6146,
                 "calmar": 0.3994, "worst_10y": 0.0393, "share_8pct": 0.1667,
                 "repair_m": 20, "underwater_m": 28, "turnover": 0.0931,
                 "dd_peak": "2015-05-31", "dd_trough": "2016-02-29"},
        "hist_dyn": {"cagr": 0.0819, "vol": 0.1084, "mdd": -0.1944, "sharpe": 0.6171,
                     "calmar": 0.4211, "worst_10y": 0.0433, "share_8pct": 0.2778,
                     "repair_m": 20, "underwater_m": 28, "turnover": 0.1558},
        "hist_alt_starts": (0.0370, 0.0796),
        "fit": "能承受约 20% 回撤、希望收益与风险折中的人（默认）",
        "note": "用户所述『风险和收益结合』最接近这一档；动态调节在此档增量最大（+0.34pp/年）",
    },
    "进取": {
        "weights": {"D": 0.30, "B": 0.25, "A": 0.10, "E": 0.35},
        "equity": 0.65,
        "hist": {"cagr": 0.0850, "vol": 0.1220, "mdd": -0.2349, "sharpe": 0.5742,
                 "calmar": 0.3620, "worst_10y": 0.0395, "share_8pct": 0.3056,
                 "repair_m": 20, "underwater_m": 39, "turnover": 0.0958,
                 "dd_peak": "2015-05-31", "dd_trough": "2016-02-29"},
        "hist_dyn": {"cagr": 0.0879, "vol": 0.1269, "mdd": -0.2359, "sharpe": 0.5743,
                     "calmar": 0.3724, "worst_10y": 0.0427, "share_8pct": 0.3333,
                     "repair_m": 22, "underwater_m": 30, "turnover": 0.1506},
        "hist_alt_starts": (0.0370, 0.0796),
        "fit": "能承受 23% 以上回撤、投资期限 10 年以上的人",
        "note": "历史只比平衡多 0.65pp/年（动态），回撤却多 4.1pp、水下期长 11 个月——性价比最差",
    },
}

DEFAULT_PROFILE = "平衡"

# 定投倍数（温和版 R1温和，docs/30 §7.2 建议，已回测）
# 分位≤30 → 1.5；30~70 → 1.0；≥70 → 0.5（**永不停投**）
DCA_RULES = [
    (30.0, 1.5, "低估（分位≤30）：1.5 倍，但不得超过当月预算外的闲置现金"),
    (70.0, 1.0, "合理（分位 30~70）：1.0 倍，按定额投"),
]
DCA_HIGH_MULT = 0.5        # 分位≥70：降到 0.5 倍，保留在场，避免牛市踏空
DCA_CAP = 1.5
DCA_FLOOR = 0.5

# 情绪 → 权益预算提示（docs/23 预登记，alloc_backtest._raw_sentiment_tilt 同口径）
SENTIMENT_TILT = [(20.0, 10.0), (40.0, 5.0), (60.0, 0.0), (80.0, -5.0)]
SENTIMENT_TILT_HIGH = -10.0
SENTIMENT_MAX_PP = 10.0
SENTIMENT_MONTH_STEP = 5.0

# 弹药投放滞回（docs/28 滞回 H1 口径）
AMMO_DEPLOY_SCORE = 30.0
AMMO_STOP_SCORE = 50.0
AMMO_STEP_PP = 5.0

DISCLAIMER = ("历史业绩不代表未来。以上为基于公开历史数据的数据分析研究结论，"
              "不构成任何投资建议或基金推介；基金有风险，投资须谨慎，据此操作风险自担。")


# ---------------------------------------------------------------- 持仓归类

# 关键词 → 桶。**顺序敏感**：更具体的规则必须排在更泛的之前。
# 曾出现的真实错误：A 桶的「现金」关键词排在 D 桶之前，导致「自由现金流指数基金」
# 被判成 A（现金/弹药）——用户整个自由现金流桶被错分。故 D 类必须先于 A（现金）匹配。
_INFER_RULES = [
    # D：只用红利低波 / 红利低波100（用户 2026-12-24 明确）
    ("D", ("红利低波", "红利低波动", "中证红利低波", "低波红利")),
    ("A", ("货币", "货基", "现金", "活期", "存单", "同业存单", "现金管理", "理财")),
    ("B", ("纯债", "中短债", "短债", "长债", "利率债", "信用债", "债券", "中债", "国债",
           "政金债", "金融债", "定开债", "债基", "双债")),
    # E：行业指数（用户 2026-12-24 明确「股票用行业指数」）
    ("E", ("行业", "消费", "医药", "医疗", "生物", "信息", "科技", "新能源", "光伏", "锂电",
           "芯片", "半导体", "银行", "证券", "保险", "军工", "地产", "有色", "煤炭", "钢铁",
           "化工", "农业", "环保", "传媒", "计算机", "电子", "通信", "食品饮料", "白酒",
           "汽车", "机械", "建筑", "建材", "家电", "电力设备", "公用事业", "全指行业", "申万")),
]

# 口径外资产（2026-12-24 用户修正后明确排除）。
# **钱仍然计入对应桶**（否则总资产算不平、诊断会失真），但必须在输出里显式标出
# 「不在当前口径内」，供用户自己决定去留——工具不替用户卖持仓。
# 用户 2026-12-24 明确：红利桶只用红利低波/红利低波100（**不用中证红利、不含自由现金流**）；
# 股票桶**用行业指数**（不用宽基、不用海外）。
# 顺序同样敏感：这些关键词含「现金」「红利」，必须**先于** A/D 通用规则匹配，
# 否则会重演「自由现金流指数基金」被误判成现金/弹药的旧 bug。
_OUT_OF_SCOPE_RULES = [
    ("D", "自由现金流", "自由现金流不在当前口径内（2026-12-24 用户明确移除，红利桶只用红利低波）"),
    ("D", "现金流", "现金流类不在当前口径内（2026-12-24 用户明确移除，红利桶只用红利低波）"),
    ("D", "中证红利", "中证红利不在当前口径内（2026-12-24 用户明确『不用中证红利』，要用红利低波）"),
    ("D", "上证红利", "上证红利不在当前口径内（2026-12-24 用户明确『不用中证红利』，要用红利低波）"),
    ("D", "红利指数", "普通红利指数需确认：当前口径只用红利低波 / 红利低波100"),
    ("E", "沪深300", "宽基不在当前口径内（2026-12-24 用户明确『股票用行业指数』）"),
    ("E", "中证500", "宽基不在当前口径内（2026-12-24 用户明确『股票用行业指数』）"),
    ("E", "中证1000", "宽基不在当前口径内（2026-12-24 用户明确『股票用行业指数』）"),
    ("E", "上证50", "宽基不在当前口径内（2026-12-24 用户明确『股票用行业指数』）"),
    ("E", "中证100", "宽基不在当前口径内（2026-12-24 用户明确『股票用行业指数』）"),
    ("E", "创业板", "宽基不在当前口径内（2026-12-24 用户明确『股票用行业指数』）"),
    ("E", "科创", "宽基不在当前口径内（2026-12-24 用户明确『股票用行业指数』）"),
    ("E", "海外", "海外不在当前口径内（2026-12-24 用户明确『股票用行业指数』）"),
    ("E", "纳指", "海外不在当前口径内（2026-12-24 用户明确『股票用行业指数』）"),
    ("E", "标普", "海外不在当前口径内（2026-12-24 用户明确『股票用行业指数』）"),
    ("E", "恒生", "海外不在当前口径内（2026-12-24 用户明确『股票用行业指数』）"),
    ("E", "美股", "海外不在当前口径内（2026-12-24 用户明确『股票用行业指数』）"),
    ("E", "港股", "海外不在当前口径内（2026-12-24 用户明确『股票用行业指数』）"),
    ("E", "QDII", "海外不在当前口径内（2026-12-24 用户明确『股票用行业指数』）"),
]

# 口径内 D 桶关键词。**优先级高于 _OUT_OF_SCOPE_RULES**——否则「中证红利低波ETF」
# 会因含「中证红利」三个字被判成口径外（2026-12-24 实测到的真实 bug）。
_IN_SCOPE_D = ("红利低波", "红利低波动", "低波红利")

# 名称里含这些「行业主题」词时，即使带「科创/创业板」前缀也按行业指数算（口径内）。
# 例：「科创芯片ETF」「创业板医药」是行业主题，不是宽基指数。
_SECTOR_THEME_KEYWORDS = ("芯片", "半导体", "医药", "医疗", "生物", "信息", "科技", "新能源",
                          "光伏", "锂电", "电子", "计算机", "通信", "传媒", "军工", "证券",
                          "银行", "保险", "地产", "有色", "化工", "农业", "环保", "消费",
                          "食品饮料", "白酒", "汽车", "机械", "电力设备", "公用事业", "行业")

# 固收+：股债混合，按 50/50 拆分（docs/25 口径），显式披露
FIXED_PLUS_KEYWORDS = ("固收+", "固收＋", "固收加", "二级债", "偏债混合")


def _is_in_scope_dividend_lowvol(name: str) -> bool:
    """是否为口径内的红利低波类标的（优先于口径外判定）。"""
    s = str(name or "")
    return any(k in s for k in _IN_SCOPE_D)


def _is_sector_theme(name: str) -> bool:
    """是否为行业主题标的（用于豁免「科创/创业板」宽基判定）。"""
    s = str(name or "")
    return any(k in s for k in _SECTOR_THEME_KEYWORDS)


def out_of_scope_reason(name: str) -> str | None:
    """若名称命中「口径外」规则，返回原因；否则 None。用于输出里的显式提示。

    **红利低波优先**：「中证红利低波ETF」含「中证红利」三字，若不先放行会被误判为
    口径外（2026-12-24 实测 bug）。
    """
    s = str(name or "")
    if _is_in_scope_dividend_lowvol(s):
        return None
    for _b, kw, reason in _OUT_OF_SCOPE_RULES:
        if kw not in s:
            continue
        # 「科创芯片」「创业板医药」是行业主题，不是宽基
        if kw in ("科创", "创业板") and _is_sector_theme(s):
            continue
        return reason
    return None


def infer_bucket(name: str) -> tuple[str, bool]:
    """按名称关键词推断桶，返回 (桶, 是否为推断)。推断结果必须在输出里显式列出供核对。

    **匹配顺序**（顺序错了就是真金白银的错分）：
    1. 口径内红利低波（最高优先，避免被「中证红利」口径外规则误伤）；
    2. 口径外规则先于通用关键词匹配——否则「自由现金流指数基金」会被 A 桶的
       『现金』关键词抓走，重演历史上的错分事故；
    3. 通用关键词。
    """
    s = str(name or "")
    if _is_in_scope_dividend_lowvol(s):
        return "D", True
    for b, kw, _reason in _OUT_OF_SCOPE_RULES:
        if kw not in s:
            continue
        if kw in ("科创", "创业板") and _is_sector_theme(s):
            continue
        return b, True
    for b, kws in _INFER_RULES:
        for k in kws:
            if k in s:
                return b, True
    return "E", True


def is_fixed_plus(name: str) -> bool:
    s = str(name or "")
    return any(k in s for k in FIXED_PLUS_KEYWORDS)


def normalize_holdings(items: list[dict]) -> list[dict]:
    """校验并归一化持仓。

    每项：{name, amount, bucket?, code?}。amount 必须 >= 0。
    bucket 缺省时按名称推断；固收+ 自动拆 50/50 进 B 与 E（两条记录都标注来源）。
    非法输入抛 ValueError，不静默丢弃。
    """
    if not isinstance(items, list) or not items:
        raise ValueError("持仓为空：至少输入一笔持仓（或传空列表表示纯现金新开户）")
    out: list[dict] = []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            raise ValueError(f"第 {i+1} 笔持仓不是对象：{it!r}")
        name = str(it.get("name") or "").strip()
        if not name:
            raise ValueError(f"第 {i+1} 笔持仓缺少 name")
        try:
            amount = float(it.get("amount"))
        except (TypeError, ValueError):
            raise ValueError(f"第 {i+1} 笔「{name}」amount 不是数字：{it.get('amount')!r}")
        if amount < 0 or amount != amount:      # 负数或 NaN
            raise ValueError(f"第 {i+1} 笔「{name}」amount 非法：{amount}")

        bucket = it.get("bucket")
        inferred = False
        if bucket:
            if bucket not in BUCKETS:
                raise ValueError(f"第 {i+1} 笔「{name}」bucket 必须是 {BUCKETS} 之一，收到 {bucket!r}")
        else:
            if is_fixed_plus(name):
                # 固收+ 拆半：生成两条，各标注来源，便于用户核对
                out.append({"name": name + "（固收+·债半）", "amount": amount * 0.5,
                            "bucket": "B", "inferred": True, "code": it.get("code"),
                            "split_from": name, "out_of_scope": None})
                out.append({"name": name + "（固收+·股半）", "amount": amount * 0.5,
                            "bucket": "E", "inferred": True, "code": it.get("code"),
                            "split_from": name, "out_of_scope": None})
                continue
            bucket, inferred = infer_bucket(name)
        # 口径外检测按**名称**做，与 bucket 是否显式指定无关：
        # 用户显式标了 D 的「中证红利基金」，依然不在 2026-12-24 定的口径内，必须提示。
        out.append({"name": name, "amount": amount, "bucket": bucket,
                    "inferred": inferred, "code": it.get("code"),
                    "out_of_scope": out_of_scope_reason(name)})
    return out


def out_of_scope_items(items: list[dict]) -> list[dict]:
    """列出「计入了总资产、但不在当前口径内」的持仓，供用户决定去留。

    **不静默剔除**：剔除会让总资产算不平、诊断失真，等于替用户做了卖出决定。
    只把事实摆出来。
    """
    return [{"name": it["name"], "bucket": it["bucket"], "amount": it["amount"],
             "reason": it.get("out_of_scope")}
            for it in items if it.get("out_of_scope")]


def bucket_totals(items: list[dict]) -> dict[str, float]:
    tot = {b: 0.0 for b in BUCKETS}
    for it in items:
        tot[it["bucket"]] += float(it["amount"])
    return tot


def total_amount(items: list[dict]) -> float:
    return sum(float(it["amount"]) for it in items)


def current_weights(items: list[dict]) -> dict[str, float]:
    tot = total_amount(items)
    if tot <= 0:
        return {b: 0.0 for b in BUCKETS}
    bt = bucket_totals(items)
    return {b: bt[b] / tot for b in BUCKETS}


def bond_weight(weights: dict[str, float]) -> float:
    return weights.get("B", 0.0) + weights.get("A", 0.0)


def equity_weight(weights: dict[str, float]) -> float:
    """总权益 = D（红利低波）+ E（行业指数股票）。"""
    return weights.get("D", 0.0) + weights.get("E", 0.0)


# ---------------------------------------------------------------- 参考比例与诊断


def get_profile(name: str | None) -> tuple[str, dict]:
    if not name:
        name = DEFAULT_PROFILE
    if name not in PROFILES:
        raise ValueError(f"未知档位 {name!r}，可选：{list(PROFILES)}")
    return name, PROFILES[name]


def drift_report(items: list[dict], profile_name: str | None = None) -> dict:
    """当前比例 vs 参考比例，逐项给出偏离（百分点）与需调整金额。"""
    pname, prof = get_profile(profile_name)
    tgt = prof["weights"]
    cur = current_weights(items)
    tot = total_amount(items)
    devs = []
    for b in BUCKETS:
        d_pp = (cur[b] - tgt[b]) * 100.0
        devs.append({
            "bucket": b, "label": BUCKET_LABEL[b],
            "current": cur[b], "target": tgt[b],
            "diff_pp": d_pp,
            "amount": tot * cur[b],
            "target_amount": tot * tgt[b],
            "gap_amount": tot * (tgt[b] - cur[b]),   # 正=该买入，负=该卖出
        })
    devs.sort(key=lambda x: -abs(x["diff_pp"]))
    oos = out_of_scope_items(items)
    return {
        "profile": pname,
        "current": cur,
        "target": dict(tgt),
        "total": tot,
        "deviations": devs,
        "max_abs_pp": max((abs(d["diff_pp"]) for d in devs), default=0.0),
        "bond_weight": bond_weight(cur),
        "equity_weight": equity_weight(cur),
        "inferred_items": [it["name"] for it in items if it.get("inferred")],
        "out_of_scope_items": oos,
        "out_of_scope_amount": sum(x["amount"] for x in oos),
        "out_of_scope_note": (
            None if not oos else
            f"⚠ 有 {len(oos)} 笔（合计 {sum(x['amount'] for x in oos):,.0f}）不在当前口径内："
            + "；".join(f"{x['name']}→{x['bucket']}（{x['reason']}）" for x in oos)
            + "。这笔钱**仍已计入上方比例**（否则总资产算不平），但是否替换由你决定，工具不替你卖持仓。"),
    }


def constraint_checks(weights: dict[str, float], *,
                       bond_min: float = BOND_FLOOR_MIN,
                       bond_max: float = BOND_FLOOR_MAX) -> list[dict]:
    """用户既定规则体检：债仓底仓区间、弹药、总权益区间。返回逐条结论。

    bond_min/bond_max 默认取用户声明的 10%~20%（债仓固定底仓兼弹药库）。
    若参考比例本身超出该区间，**不静默改口径**，而是显式报冲突（见 bond_range_conflict）。
    """
    res = []
    bw = bond_weight(weights)
    ew = equity_weight(weights)
    aw = weights.get("A", 0.0)

    if bw < bond_min - 1e-9:
        res.append({"rule": "债仓底仓", "ok": False,
                    "msg": f"债仓（纯债+弹药）合计 {bw*100:.1f}%，低于你设定的下限 {bond_min*100:.0f}%"})
    elif bw > bond_max + 1e-9:
        res.append({"rule": "债仓底仓", "ok": False,
                    "msg": f"债仓合计 {bw*100:.1f}%，高于你设定的上限 {bond_max*100:.0f}%"
                           f"（更防守、回撤更小，但会压低长期收益）"})
    else:
        res.append({"rule": "债仓底仓", "ok": True,
                    "msg": f"债仓合计 {bw*100:.1f}%，在你设定的 {bond_min*100:.0f}%~"
                           f"{bond_max*100:.0f}% 区间内"})

    if aw < AMMO_MIN - 1e-9:
        res.append({"rule": "弹药常备", "ok": False,
                    "msg": f"弹药/现金仅 {aw*100:.1f}%，低于 {AMMO_MIN*100:.0f}% 下限，恐慌时无子弹"})
    elif abs(aw - AMMO_TARGET) <= 0.03:
        res.append({"rule": "弹药常备", "ok": True,
                    "msg": f"弹药/现金 {aw*100:.1f}%，接近常备目标 {AMMO_TARGET*100:.0f}%"})
    else:
        res.append({"rule": "弹药常备", "ok": True,
                    "msg": f"弹药/现金 {aw*100:.1f}%，偏离常备目标 {AMMO_TARGET*100:.0f}% "
                           f"{(aw-AMMO_TARGET)*100:+.1f}pp"})

    lo, hi = EQUITY_RANGE
    if ew < lo - 1e-9:
        res.append({"rule": "总权益中枢", "ok": False,
                    "msg": f"总权益（红利低波+行业指数）{ew*100:.1f}%，低于 {lo*100:.0f}%，"
                           f"长期收益来源不足"})
    elif ew > hi + 1e-9:
        res.append({"rule": "总权益中枢", "ok": False,
                    "msg": f"总权益 {ew*100:.1f}%，高于 {hi*100:.0f}%，超出三档参考比例覆盖范围，"
                           f"回撤会显著放大"})
    else:
        res.append({"rule": "总权益中枢", "ok": True,
                    "msg": f"总权益 {ew*100:.1f}%，在 {lo*100:.0f}%~{hi*100:.0f}% 合理区间内"})
    return res


def bond_range_conflict(profile_name: str | None, *,
                        bond_min: float = BOND_FLOOR_MIN,
                        bond_max: float = BOND_FLOOR_MAX) -> dict | None:
    """检查「参考比例的债仓权重」与「用户声明的债仓区间」是否冲突。

    用户声明过「债仓固定底仓 10%~20% 并兼作弹药库」，而三档参考比例的债仓是
    35%~55%（对应总权益 45%~65%）——两者不相容。这是**用户自己的钱的比例选择**，
    工具不替他决定，只把两套数字都摆出来。
    """
    pname, prof = get_profile(profile_name)
    w = prof["weights"]
    pb = w["B"] + w["A"]
    if bond_min - 1e-9 <= pb <= bond_max + 1e-9:
        return None

    # 用户区间隐含的权益中枢与历史证据（来自权益中枢扫描，docs/32 §4.3）
    eq_lo, eq_hi = 1.0 - bond_max, 1.0 - bond_min
    near = [r for r in EQUITY_SWEEP_EVIDENCE if eq_lo - 1e-9 <= r["equity"] <= eq_hi + 1e-9]
    if not near:
        near = [min(EQUITY_SWEEP_EVIDENCE, key=lambda r: abs(r["equity"] - (eq_lo + eq_hi) / 2))]
    best = max(near, key=lambda r: r["cagr"])
    worst = min(near, key=lambda r: r["mdd"])
    return {
        "conflict": True,
        "profile": pname,
        "profile_bond": pb,
        "profile_equity": prof["equity"],
        "profile_hist": dict(prof["hist"]),
        "user_bond_min": bond_min,
        "user_bond_max": bond_max,
        "implied_equity": (eq_lo, eq_hi),
        "implied_hist_best": best,
        "implied_hist_worst_dd": worst,
        "msg": (
            f"⚠ 口径冲突，需要你定：「{pname}」参考比例的债仓是 {pb*100:.0f}%"
            f"（总权益 {prof['equity']*100:.0f}%，历史年化 {prof['hist']['cagr']*100:.2f}%、"
            f"最大回撤 {prof['hist']['mdd']*100:.2f}%、修复 {prof['hist'].get('repair_m')} 个月）；"
            f"而你此前声明的是「债仓固定 {bond_min*100:.0f}%~{bond_max*100:.0f}%」，"
            f"对应总权益 {eq_lo*100:.0f}%~{eq_hi*100:.0f}%。"
            f"按你的债仓区间，权益要拉到 {eq_lo*100:.0f}%~{eq_hi*100:.0f}%，"
            f"历史年化约 {best['cagr']*100:.2f}%（样本内最高的一档），"
            f"但最大回撤要到 {worst['mdd']*100:.2f}%、修复要 {worst.get('repair_m')} 个月"
            f"（全权益档甚至要熬 46 个月）。"
            f"**两者不相容，工具不替你选**——要么接受更大回撤与更长修复期换略高收益，"
            f"要么把债仓放宽到 35%~55% 换取可控回撤。"),
    }


# ---------------------------------------------------------------- 调整计划（含「结余优先进债仓」）


def allocation_plan(items: list[dict], profile_name: str | None,
                    new_money: float = 0.0) -> dict:
    """给定新增资金（当月结余/定投），按用户规则给出投放顺序与金额。

    用户规则：**结余优先进债仓**，债仓达标后再补偏离目标最多的仓。
    已有持仓的调整（卖出/买入）单独列出，不与新增资金混算。
    """
    if new_money < 0:
        raise ValueError("新增资金不能为负")
    pname, prof = get_profile(profile_name)
    tgt = prof["weights"]
    cur = current_weights(items)
    tot = total_amount(items)
    post_tot = tot + new_money

    # 先算「不动存量、只投新钱」后的目标金额
    steps = []
    remain = float(new_money)

    # 第一步：结余优先进债仓（B+A 一起看，内部按目标比例分）
    bond_now = (cur["B"] + cur["A"]) * tot
    bond_tgt = (tgt["B"] + tgt["A"]) * post_tot
    if remain > 1e-9 and bond_now < bond_tgt - 1e-9:
        add = min(bond_tgt - bond_now, remain)
        share_b = tgt["B"] / max(tgt["B"] + tgt["A"], 1e-9)
        steps.append({"action": "买入", "bucket": "B", "label": BUCKET_LABEL["B"],
                      "amount": add * share_b,
                      "why": "结余优先进债仓：债仓（纯债+弹药）尚未达到参考比例"})
        steps.append({"action": "买入", "bucket": "A", "label": BUCKET_LABEL["A"],
                      "amount": add * (1 - share_b),
                      "why": "弹药/现金同步补齐，保持常备弹药库"})
        remain -= add

    # 第二步：剩余投给「低于目标最多」的仓，逐轮迭代
    cur_amt = {b: cur[b] * tot for b in BUCKETS}
    for st in steps:
        cur_amt[st["bucket"]] += st["amount"]
    guard = 0
    while remain > 1e-6 and guard < 20:
        guard += 1
        gaps = {b: tgt[b] * post_tot - cur_amt[b] for b in BUCKETS}
        b = max(gaps, key=lambda x: gaps[x])
        if gaps[b] <= 1e-9:
            break
        add = min(gaps[b], remain)
        steps.append({"action": "买入", "bucket": b, "label": BUCKET_LABEL[b],
                      "amount": add,
                      "why": f"债仓已达标，投入低于参考比例最多的「{BUCKET_LABEL[b]}」"
                             f"（当前 {cur_amt[b]/post_tot*100:.1f}% → 目标 {tgt[b]*100:.1f}%）"})
        cur_amt[b] += add
        remain -= add

    # 存量调整（与新增资金分开）
    rebalance = []
    for b in BUCKETS:
        target_amt = tgt[b] * post_tot
        delta = target_amt - cur_amt[b]
        if abs(delta) < post_tot * 0.02:      # 2% 以内不折腾
            continue
        rebalance.append({"action": "买入" if delta > 0 else "卖出", "bucket": b,
                          "label": BUCKET_LABEL[b], "amount": abs(delta),
                          "why": f"存量偏离参考比例，需{'补' if delta > 0 else '减'} "
                                 f"{abs(delta)/post_tot*100:.1f}% 总资产"})
    return {
        "profile": pname,
        "new_money": float(new_money),
        "steps": steps,
        "rebalance": rebalance,
        "post_total": post_tot,
        "post_weights": {b: cur_amt[b] / post_tot if post_tot > 0 else 0.0 for b in BUCKETS},
        "leftover": remain,
        "note": "先动新增资金，再考虑存量调整；偏离 <2% 总资产不建议交易（单边成本 0.30%）",
    }


# ---------------------------------------------------------------- 信号读数


def sentiment_tilt(score) -> float:
    """情绪分 → 权益预算提示（百分点）。与 docs/23 预登记口径一致，缺信号返回 0。"""
    if score is None or score != score:
        return 0.0
    s = float(score)
    for edge, tilt in SENTIMENT_TILT:
        if s < edge:
            return tilt
    return SENTIMENT_TILT_HIGH


def sentiment_level(score) -> str:
    if score is None or score != score:
        return "缺信号"
    s = float(score)
    if s < 20:
        return "寒冷"
    if s < 40:
        return "偏冷"
    if s < 60:
        return "中性"
    if s < 80:
        return "偏热"
    return "过热"


def weather_advice(score) -> dict:
    """红利天气分 → 红利低波桶与行业指数桶之间的提示（±2pp）。

    **重要证据（docs/32 §5，W1/EA，2013-12~2026-11）**：关掉这条规则年化反而更低
    （关 R2 的 8.1449% vs 全开的 8.1879%），即规则在修正后口径下为**微弱正贡献 +0.04pp/年**
    ——与 v1 口径下「关掉反而更好」的结论相反，已按 v2 结果更正。
    故本函数只输出「观察提示」，`caution` 字段必须随提示一起展示；
    **不建议据此自动调仓**：+0.04pp/年 的增量远小于起点运气（3.70%~7.96%）与
    E 桶选择（修复月 20~52 个月）的影响。
    """
    caution = ("回测证据（docs/32，W1/EA 2013-12~2026-11）：全开 D1 年化 8.19% vs 关天气 R2 的 8.14%，"
               "即这条规则在修正后口径下为 **+0.04pp/年的微弱正贡献**（v1 口径下曾测出负贡献，已修正）；"
               "该增量远小于起点运气（3.70%~7.96%）的影响——**建议只作观察提示，不要据此自动调仓**。")
    if score is None or score != score:
        return {"tilt_pp": 0.0, "level": "缺信号", "caution": caution,
                "msg": "红利天气缺信号，不给权重提示（不补造）"}
    s = float(score)
    if s >= 70:
        return {"tilt_pp": 2.0, "level": "晴", "caution": caution,
                "msg": "红利天气 ≥70：红利低波桶 +2pp，行业指数桶 −2pp（总权益不变）"}
    if s < 30:
        return {"tilt_pp": -2.0, "level": "雨", "caution": caution,
                "msg": "红利天气 <30：红利低波桶 −2pp，行业指数桶 +2pp（总权益不变）"}
    return {"tilt_pp": 0.0, "level": "中性", "caution": caution,
            "msg": "红利天气 30~70：不做权重提示"}


def dca_multiplier(percentile) -> dict:
    """定投倍数（温和版 R1温和，docs/30 §7.2，已回测）。

    分位≤30 → 1.5；30~70 → 1.0；≥70 → 0.5（**永不停投**）。
    回测证据：方向对但增量 ≤0.7pp/年；在持续牛市里「高估停投」明确为负贡献，
    故下限 0.5 而非 0。这是参考值，不是 config.py 生产参数。
    """
    if percentile is None or percentile != percentile:
        return {"mult": 1.0, "rule": "缺信号", "percentile": None,
                "msg": "估值分位缺信号，按定额 1.0 倍投（不补造信号）"}
    p = float(percentile)
    if p < 0 or p > 100:
        raise ValueError(f"估值分位应在 0~100，收到 {p}")
    if p >= 70.0:
        return {"mult": DCA_HIGH_MULT, "rule": "温和版·高估降半", "percentile": p,
                "msg": f"分位 {p:.1f}（≥70）：降到 {DCA_HIGH_MULT} 倍，**不要停投**——"
                       f"回测显示高估停投在持续牛市里是最差规则（docs/30）"}
    if p <= 30.0:
        return {"mult": DCA_RULES[0][1], "rule": "温和版·低估加倍", "percentile": p,
                "msg": f"分位 {p:.1f}（≤30）：{DCA_RULES[0][1]} 倍，"
                       f"超出当月预算的部分须来自此前少投攒下的闲置现金"}
    return {"mult": 1.0, "rule": "温和版·合理定额", "percentile": p,
            "msg": f"分位 {p:.1f}（30~70）：按定额 1.0 倍投"}


AMMO_EVIDENCE = (
    "回测证据（docs/32 §5，W1/EA 平衡档 2013-12-19~2026-11-30，TWR）："
    "弹药投放 R3 的边际贡献为年化 +0.20pp（全开 8.19% vs 关弹药 7.99%），"
    "但 Sharpe 反而下降 0.0048（0.6218→0.6171），换手增加 1.31pp——"
    "多赚的收益是用更高波动与更低单位风险回报换来的。"
    "整组动态规则（情绪倾斜/天气/弹药投放）合计 +0.34pp/年，"
    "换手却从 9.31% 升到 15.58%、Sharpe 只从 0.61 升到 0.62。只作提示，不自动执行。")


def ammo_advice(score, current_ammo_weight: float) -> dict:
    """弹药投放提示（docs/28 滞回 H1）。

    **只给提示，不建议自动执行**：修正后口径下自动调仓（情绪倾斜/天气/弹药投放/定投）
    合计带来 +0.34pp/年（平衡档 8.19% vs 静态 7.85%），但换手从 9.31% 升到 15.58%、
    Sharpe 只从 0.61 升到 0.62——**性价比不高**（见 docs/32 §5）。
    其中单看弹药规则：关掉它（D3）年化 7.99% vs 全开 8.19%，即弹药投放贡献 +0.20pp/年，
    是三条规则里增量最大的一条——但它的 Sharpe 反而**下降** 0.0048（0.6218→0.6171），
    即多赚的 0.20pp 是用更高的波动与更低的单位风险回报换来的。见 docs/32 §5。
    """
    if score is None or score != score:
        return {"action": "无信号", "msg": "情绪缺信号，不给弹药提示",
                "evidence": AMMO_EVIDENCE}
    s = float(score)
    if s <= AMMO_DEPLOY_SCORE and current_ammo_weight > AMMO_MIN + 1e-9:
        return {"action": "可考虑分批投放",
                "msg": f"情绪分 {s:.1f} ≤ {AMMO_DEPLOY_SCORE:.0f}（偏冷/寒冷）："
                       f"可按你自定节奏分批把部分弹药投入权益，"
                       f"弹药下限 {AMMO_MIN*100:.0f}%，单次不超过 {AMMO_STEP_PP:.0f}pp。"
                       f"注意：回测里这条规则的收益增量为 +0.20pp/年，但 Sharpe 反而下降 0.0048"
                       f"——不是免费午餐，只作提示，不自动执行。",
                "evidence": AMMO_EVIDENCE}
    if s > AMMO_STOP_SCORE:
        return {"action": "停止投放并回补",
                "msg": f"情绪分 {s:.1f} > {AMMO_STOP_SCORE:.0f}：停止投放，"
                       f"把弹药回补到 {AMMO_TARGET*100:.0f}% 常备水平",
                "evidence": AMMO_EVIDENCE}
    return {"action": "持有弹药", "msg": f"情绪分 {s:.1f}：持有常备弹药，不动作",
            "evidence": AMMO_EVIDENCE}


# ---------------------------------------------------------------- 读现有项目数据


def load_card_data(path: str | None = None) -> dict:
    """读 `web/data.js`（`window.CARD_DATA = {...};`）为 dict。只读，不写回。"""
    if path is None:
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "web", "data.js")
    if not os.path.exists(path):
        raise FileNotFoundError(
            f"找不到 {path}。先跑周更管线生成 web/data.js，或用 --data 指定路径。")
    with open(path, encoding="utf-8") as f:
        s = f.read()
    i = s.find("{")
    j = s.rfind("}")
    if i < 0 or j < 0 or j <= i:
        raise ValueError(f"{path} 不是可识别的 window.CARD_DATA 结构")
    return json.loads(s[i:j + 1])


def market_snapshot(card: dict, dca_codes: list[str] | None = None) -> dict:
    """从 data.js 抽出情绪、红利天气、可投指数估值分位。字段缺失一律 None，不补造。

    默认标的按用户 2026-12-24 口径排序：红利低波(30269) / 红利低波100(930955) 优先，
    其次行业指数，最后才是宽基（宽基已不在口径内，仅作缺信号时的兜底）。
    """
    mk = card.get("market") or {}
    eq = card.get("eq_index") or {}
    idx = {it.get("code"): it for it in (eq.get("indices") or [])}

    weather = None
    for code in ("CSIH30269", "CSI930955", "SH000922"):
        it = idx.get(code)
        if it and it.get("weather"):
            weather = {"code": code, "name": it.get("name"), "weather": it.get("weather"),
                       "score": it.get("score"), "div_yield": it.get("div_yield"),
                       "dyr_pct": it.get("dyr_pct")}
            break

    codes = dca_codes or ["CSIH30269", "CSI930955", "SH000922", "CSI932365",
                         "SH000932", "SH000933", "SH000935", "SH000300", "SH000905"]
    vals = []
    for c in codes:
        it = idx.get(c)
        if not it:
            continue
        vals.append({"code": c, "name": it.get("name"), "percentile": it.get("percentile"),
                     "pe": it.get("pe"), "pb": it.get("pb"), "div_yield": it.get("div_yield"),
                     "tier": it.get("tier"), "history_label": it.get("history_label"),
                     "valuation_date": it.get("valuation_date")})

    return {
        "asof": mk.get("asof"),
        "generated_at": mk.get("generated_at"),
        "sentiment_score": mk.get("score"),
        "sentiment_level": mk.get("level"),
        "n_valid_core": mk.get("n_valid_core"),
        "weight_coverage": mk.get("weight_coverage"),
        "heat_std": mk.get("heat_std"),
        "levels": mk.get("levels"),
        "weather": weather,
        "valuations": vals,
        "eq_asof": eq.get("asof"),
        "model_version": card.get("model_version"),
    }


# ---------------------------------------------------------------- 目标可达性（诚实评估）


# 三档历史证据之外的「要更高收益需要什么」——来自权益中枢扫描（docs/32 §4.3，W1/EA 静态）
# 权益中枢 30%→100%：年化 6.06%→10.62%，最大回撤 −9.51%→−37.11%，
# 修复月 21→**46**，水下月 24→54，Sharpe 0.81→0.48（越低越差）
EQUITY_SWEEP_EVIDENCE = [
    {"equity": 0.30, "cagr": 0.0606, "mdd": -0.0951, "repair_m": 21, "sharpe": 0.81},
    {"equity": 0.40, "cagr": 0.0679, "mdd": -0.1340, "repair_m": 19, "sharpe": 0.70},
    {"equity": 0.45, "cagr": 0.0715, "mdd": -0.1551, "repair_m": 20, "sharpe": 0.67},
    {"equity": 0.55, "cagr": 0.0785, "mdd": -0.1966, "repair_m": 20, "sharpe": 0.61},
    {"equity": 0.65, "cagr": 0.0852, "mdd": -0.2371, "repair_m": 22, "sharpe": 0.57},
    {"equity": 0.75, "cagr": 0.0918, "mdd": -0.2745, "repair_m": 23, "sharpe": 0.54},
    {"equity": 0.85, "cagr": 0.0980, "mdd": -0.3137, "repair_m": 23, "sharpe": 0.52},
    {"equity": 1.00, "cagr": 0.1062, "mdd": -0.3711, "repair_m": 46, "sharpe": 0.48},
]
# 同一平衡方案（B0 静态），不同入场月份的实测区间（docs/32 §4.4，10 个起点）
START_SENSITIVITY_RANGE = (0.0370, 0.0796)


def goal_assessment(profile_name: str | None, target_cagr: float = 0.08,
                    max_drawdown: float | None = None) -> dict:
    """诚实评估「目标年化 8%」在用户可投资范围内是否可达。

    返回缺口、历史上最接近的方案、以及需要付出的代价。不粉饰、不承诺。

    **2026-12-24 口径修正后的重大变化**：旧口径（中证红利+自由现金流+宽基、
    样本 2015-05~2026-11）算出年化只有 3.08%~3.42%，据此判定「8% 永远不可达」。
    修正后（红利低波+债仓含弹药+行业指数、样本 2013-12~2026-11 全程可投资）
    平衡档静态 7.85%、动态 8.19%——**8% 在样本内确实出现过**。
    因此结论从「不可达」改为「出现过，但不稳定」，必须把三个前提一起说清楚。
    """
    pname, prof = get_profile(profile_name)
    h = prof["hist"]
    hd = prof.get("hist_dyn") or h
    gap = target_cagr - h["cagr"]
    gap_dyn = target_cagr - hd["cagr"]
    lo_s, hi_s = START_SENSITIVITY_RANGE

    # 「≥8% 的 10 年滚动窗口占比」是回测脚本缓存下来的**固定统计量**（阈值就是 8%）。
    # 因此只有 target_cagr == 0.08 时才能直接回答「过半窗口是否达标」；
    # 其它目标值无法由这个统计量推出，必须返回 None 并说明原因，不能假装算得出。
    is_8pct = abs(float(target_cagr) - 0.08) < 1e-9
    reachable = (hd["share_8pct"] >= 0.5) if is_8pct else None
    reach_note = ("可直接判定（缓存的就是 ≥8% 的滚动窗口占比）" if is_8pct else
                  f"无法直接判定：工具缓存的是「≥8% 的 10 年滚动窗口占比」，"
                  f"目标 {float(target_cagr)*100:.1f}% 需要重新回测才能给出对应占比")
    # 历史上最接近目标的权益中枢
    best = max(EQUITY_SWEEP_EVIDENCE, key=lambda x: x["cagr"])

    out = {
        "profile": pname,
        "target_cagr": target_cagr,
        "hist_cagr": h["cagr"],
        "hist_cagr_dyn": hd["cagr"],
        "hist_mdd": h["mdd"],
        "hist_mdd_dyn": hd["mdd"],
        "hist_repair_m": h.get("repair_m"),
        "hist_underwater_m": h.get("underwater_m"),
        "hist_sharpe": h["sharpe"],
        "hist_share_8pct": h["share_8pct"],
        "hist_share_8pct_dyn": hd["share_8pct"],
        "gap_pp": gap * 100.0,
        "gap_pp_dyn": gap_dyn * 100.0,
        "reachable": reachable,
        "reachable_note": reach_note,
        "start_range": (lo_s, hi_s),
        "best_sweep": best,
        "verdict": "",
        "options": [],
    }
    tgt_pct = f"{float(target_cagr)*100:.0f}%"
    if reachable is True:
        out["verdict"] = (f"「{pname}」动态方案在样本内 10 年滚动窗口中有 "
                          f"{hd['share_8pct']*100:.0f}% 达到 {tgt_pct} 年化，"
                          f"过半窗口达标——但这是历史窗口占比，不是承诺。")
    else:
        # 注意：% 格式化与 * 的优先级——必须先算好字符串，不能在 f-string 里混写
        if hd["cagr"] >= target_cagr:
            reach_txt = "已达到（动态口径超出 %.2fpp）" % ((hd["cagr"] - target_cagr) * 100)
        else:
            reach_txt = "未达到（动态口径差 %.2fpp）" % ((target_cagr - hd["cagr"]) * 100)
        # 滚动窗口占比的措辞：只有 8% 目标时该占比才对应本目标
        if is_8pct:
            share_txt = (f"但 10 年滚动窗口里只有 {hd['share_8pct']*100:.0f}% 达到 {tgt_pct} 年化"
                         f"（静态 {h['share_8pct']*100:.0f}%）")
        else:
            share_txt = (f"工具缓存的滚动窗口占比只对应「≥8%」这一档（动态 "
                         f"{hd['share_8pct']*100:.0f}%、静态 {h['share_8pct']*100:.0f}%），"
                         f"要看 {tgt_pct} 的占比需重新回测")
        # 结论句：只有 target 就是 8% 时，才知道「窗口占比」这个数字，才能下「出现过≠稳定拿到」的结论；
        # 其它目标下我们没有对应的窗口占比，不能替用户断言「拿不到」或「拿得到」。
        if is_8pct:
            closing = (f"所以『历史上出现过 {tgt_pct}』是事实，『能稳定拿到 {tgt_pct}』不是"
                       f"——缺口不在比例，在稳定性。**")
        elif hd["cagr"] >= target_cagr:
            closing = (f"样本内平均年化已高于 {tgt_pct}；但『能否在多数 10 年窗口里稳定拿到 {tgt_pct}』"
                       f"要看滚动窗口占比，而工具缓存的只有「≥8%」这一档——要下结论需按 {tgt_pct} 重新回测。**")
        else:
            closing = (f"样本内平均年化本身就低于 {tgt_pct}，缺口是实打实的；"
                       f"『能否稳定拿到 {tgt_pct}』需按 {tgt_pct} 重新回测滚动窗口占比。**")
        out["verdict"] = (
            f"**在修正后的可投资口径下（红利低波+债仓含弹药+行业指数，2013-12~2026-11 全程可投资），"
            f"「{pname}」档静态年化 {h['cagr']*100:.2f}%、动态年化 {hd['cagr']*100:.2f}%，"
            f"最大回撤 {h['mdd']*100:.2f}%（修复 {h.get('repair_m')} 个月）。"
            f"{tgt_pct} 在样本内{reach_txt}，{share_txt}。"
            f"{closing}")

    opts = []
    opts.append({
        "name": "入场时点的运气（最大的单一变量）",
        "detail": (f"同一套平衡方案，不同入场月份的年化在 {lo_s*100:.2f}%~{hi_s*100:.2f}% 之间，"
                   f"差距超过 4 个百分点——**入场时点的运气比比例本身影响更大**。"
                   f"这不是可复制的优势，只是提示不要用单一历史数字做承诺。"),
        "evidence": "起点敏感性，2014-01~2023-01 十个起点，docs/32 §4.4",
    })
    opts.append({
        "name": "近 5 年的现实（必须一起看）",
        "detail": ("同一平衡方案分段：2013-12~2020-12 前半段年化 11.58%~12.06%，"
                   "**2021-01~2026-11 后半段只有 3.60%~3.77%**。"
                   "8% 的成绩主要由 2014~2020 贡献，近 5 年任何方案都只有 3.1%~3.8%/年。"
                   "用全期平均做未来预期，会系统性高估。"),
        "evidence": "分段 TWR，中点 2020-12-31，docs/32 §3.1",
    })
    opts.append({
        "name": "提高权益中枢（代价明确）",
        "detail": (f"权益中枢从 55% 提到 100%，历史年化从 7.85% 升到 10.62%（+2.77pp），"
                   f"但最大回撤从 −19.66% 恶化到 −37.11%，**修复时间从 20 个月拉长到 46 个月**，"
                   f"Sharpe 从 0.61 降到 0.48。全权益确实能让 ≥8% 的窗口占比升到 64%，"
                   f"代价是一次回撤要熬近四年。"),
        "evidence": "权益中枢扫描 30%~100%，2013-12~2026-11，TWR，docs/32 §4.3",
    })
    opts.append({
        "name": "选对行业组合（回撤时间差 3 倍）",
        "detail": ("四个行业组合最大回撤深度几乎相同（−19%~−21%），但修复时间天差地别："
                   "消费/医药/信息等权 20 个月，全指可选/医药/信息等权 **52 个月**，"
                   "真实行业基金等权 27~37 个月。**回撤深度会骗人，修复时间才是真实痛苦程度**。"),
        "evidence": "E 桶方案对照 EA/EB/EC/ED，docs/32 §4.2",
    })
    opts.append({
        "name": "扩大可投资范围（需要新增工具）",
        "detail": ("docs/21 的美国口径经典组合（1970~2026）实际年回报 4.9%~6.9%，名义更高，"
                   "但那含美股、黄金、长债等境内缺少低费工具的相关性资产。"
                   "用户已明确股票桶用行业指数（不含海外），故此路当前不在口径内。"),
        "evidence": "docs/21-经典组合调研",
    })
    opts.append({
        "name": "降低目标或延长期限（最诚实）",
        "detail": ("若目标改为『长期实际购买力不贬值、回撤可控』，三档参考比例在样本内"
                   "风险调整后表现是合理的（稳健档静态 Sharpe 0.68、Calmar 0.49，为三档最优）。"
                   "若坚持 8%，需要接受『它在样本内出现过，但换个起点或换个五年就可能没有』这一事实。"),
        "evidence": "docs/21、docs/23、docs/32",
    })
    out["options"] = opts

    if max_drawdown is not None:
        ok = abs(h["mdd"]) <= abs(max_drawdown) + 1e-9
        out["drawdown_check"] = {
            "stated": max_drawdown,
            "hist_mdd": h["mdd"],
            "hist_repair_m": h.get("repair_m"),
            "hist_underwater_m": h.get("underwater_m"),
            "ok": ok,
            "msg": (f"你设定的最大可承受回撤 {max_drawdown*100:.0f}%，「{pname}」档历史最大回撤 "
                    f"{h['mdd']*100:.2f}%（{h.get('dd_peak')}→{h.get('dd_trough')}），"
                    f"从谷底回到前高用了 {h.get('repair_m')} 个月、最长连续水下 {h.get('underwater_m')} 个月，"
                    f"{'在历史范围内' if ok else '**超出你的承受范围**'}；"
                    f"注意历史最大回撤不是未来上限，极端行情下会更深。"),
        }
    return out


def recommend_profile(max_drawdown: float | None = None,
                      target_cagr: float | None = None) -> dict:
    """按用户声明的最大可承受回撤与收益目标，给出档位建议（含诚实提示）。

    阈值按修正后口径（docs/32）的历史最大回测定：稳健 −14.99%、平衡 −19.66%、进取 −23.49%。
    """
    if max_drawdown is None:
        return {"profile": DEFAULT_PROFILE, "reason": "未提供最大可承受回撤，默认「平衡」档"}
    dd = abs(float(max_drawdown))
    if dd <= 0.16:
        name, reason = "稳健", (f"你声明最大回撤约 {dd*100:.0f}%，历史上只有「稳健」档"
                                f"（静态 −14.99%、修复 19 个月）在范围内")
    elif dd <= 0.21:
        name, reason = "平衡", (f"你声明最大回撤约 {dd*100:.0f}%，「平衡」档历史最大回撤 −19.66%、"
                                f"修复 20 个月、最长水下 28 个月，基本匹配")
    else:
        name, reason = "进取", (f"你声明最大回撤约 {dd*100:.0f}%，可承受「进取」档的 −23.49%"
                                f"（修复 20~22 个月、最长水下 39 个月），"
                                f"但注意历史最大回撤不是未来上限")
    out = {"profile": name, "reason": reason,
           "hist": PROFILES[name]["hist"], "hist_dyn": PROFILES[name].get("hist_dyn")}
    if target_cagr is not None:
        out["goal"] = goal_assessment(name, target_cagr, max_drawdown=max_drawdown)
    return out


# ---------------------------------------------------------------- 总装配


def build_advice(holdings: list[dict], *, profile: str | None = None,
                 new_money: float = 0.0, monthly_dca: float | None = None,
                 dca_code: str | None = None,
                 target_cagr: float | None = 0.08,
                 max_drawdown: float | None = None,
                 bond_min: float = BOND_FLOOR_MIN,
                 bond_max: float = BOND_FLOOR_MAX,
                 card: dict | None = None) -> dict:
    """一次性生成完整参考建议。这是 CLI 的唯一入口，也便于测试。

    card 为 `load_card_data()` 的返回值；传 None 则不读项目数据（信号项给「缺信号」）。
    bond_min/bond_max 为用户声明的债仓区间（默认 10%~20%）。
    """
    items = normalize_holdings(holdings)
    pname, prof = get_profile(profile)

    snap = market_snapshot(card, [dca_code] if dca_code else None) if card else {
        "asof": None, "sentiment_score": None, "sentiment_level": None,
        "weather": None, "valuations": [],
    }

    # 定投倍数：优先用指定标的的估值分位，缺则用红利低波，再缺则用任一可用指数，再缺则 1.0
    pct = None
    pct_src = "缺信号"
    if dca_code and snap.get("valuations"):
        for v in snap["valuations"]:
            if v["code"] == dca_code and v.get("percentile") is not None:
                pct, pct_src = v["percentile"], f"{v['name']}({dca_code})"
                break
    if pct is None and snap.get("valuations"):
        # 默认优先红利低波（用户口径的 D 桶基准），其次任一有分位的指数
        for pref in ("CSIH30269", "CSI930955", "SH000922"):
            for v in snap["valuations"]:
                if v["code"] == pref and v.get("percentile") is not None:
                    pct, pct_src = v["percentile"], f"{v['name']}({v['code']})"
                    break
            if pct is not None:
                break
    if pct is None and snap.get("valuations"):
        for v in snap["valuations"]:
            if v.get("percentile") is not None:
                pct, pct_src = v["percentile"], f"{v['name']}({v['code']})"
                break
    dca = dca_multiplier(pct)
    dca["source"] = pct_src
    dca["asof"] = snap.get("asof")
    if monthly_dca is not None:
        dca["monthly_amount"] = float(monthly_dca)
        dca["this_month_amount"] = float(monthly_dca) * dca["mult"]
        dca["budget_note"] = ("倍数是「投入强度」而非「凭空多出钱」：超出当月预算的部分，"
                              "必须来自此前少投攒下的闲置现金；若没有闲置现金，按 1.0 倍投。")

    sscore = snap.get("sentiment_score")
    wscore = (snap.get("weather") or {}).get("score")
    wadv = weather_advice(wscore)

    return {
        "profile": pname,
        "profile_info": {
            "label": pname,
            "weights": dict(prof["weights"]),
            "equity": prof["equity"],
            "fit": prof["fit"],
            "note": prof["note"],
            "hist": dict(prof["hist"]),
            "hist_dyn": dict(prof.get("hist_dyn") or prof["hist"]),
            "hist_note": ("历史证据：2013-12-19~2026-11-30（12.9 年，全程可投资），"
                          "TWR 口径（不含每月新增现金）；D=红利低波(30269) 价格指数+股息率补回、"
                          "B=中债新综合财富−0.50%/年、A=弹药 1.50%/年计息、"
                          "E=行业指数等权(000932/000933/000935)+1.5%/年股息补回；"
                          "单边成本 0.30%，季末再平衡，债仓底仓下限 15%。"
                          "⚠ 收益序列是「价格指数+股息补回」的近似全收益，不是真实全收益指数"
                          "（真实全收益代码在中证官网公开接口取不到、理杏仁免费额度已用尽）。"
                          "详见 docs/32-三仓回测v2与参考工具口径修正.md。"),
            "hist_caveats": [
                "收益序列是「价格指数+股息补回」的近似全收益，不是真实全收益指数（D 2016-01-04 前用固定 4.5%/年、E 用 1.5%/年，均含近似误差）",
                "入场时点的运气比比例本身影响更大：同一平衡方案，2014-01 起步年化 7.96%，2021-01 起步只有 3.70%",
                "近 5 年（2021-2026）任何方案都只有 3.1%~3.8%/年，高收益集中在 2014~2020",
                "三档最大回撤都发生在同一次 2015-05→2016-02 回撤，之后 10 年未再出现更深回撤",
                "8% 只在特定起点下出现：平衡档 10 年滚动窗口 ≥8% 占比，静态 17%、动态 28%",
            ],
            "dynamic_evidence": {
                "cagr_gain_pp": (prof.get("hist_dyn", {}).get("cagr", 0) - prof["hist"]["cagr"]) * 100,
                "turnover_static": prof["hist"].get("turnover"),
                "turnover_dyn": (prof.get("hist_dyn") or {}).get("turnover"),
                "sharpe_static": prof["hist"].get("sharpe"),
                "sharpe_dyn": (prof.get("hist_dyn") or {}).get("sharpe"),
                "rule_gains_pp": {
                    "弹药投放 R3": 0.20,
                    "情绪倾斜 R1": 0.10,
                    "红利天气 R2": 0.04,
                },
                # 逐条消融口径（W1/EA 平衡档，2013-12-19~2026-11-30，TWR）：
                # 「全开 − 关掉该规则」的年化差（pp），含规则间交互项。
                # 数字来自 scripts/three_bucket_backtest_v2.py 的 sentiment_scale=0.0 /
                # weather_on=False / ammo_on=False 三档对照，见 docs/32 §5。
                "rule_sharpe_delta": {
                    "弹药投放 R3": -0.0048,
                    "情绪倾斜 R1": 0.0023,
                    "红利天气 R2": 0.0053,
                },
                "rule_turnover_delta_pp": {
                    "弹药投放 R3": 1.31,
                    "情绪倾斜 R1": 2.91,
                    "红利天气 R2": 1.26,
                },
                "rule_gains_note": (
                    "逐条消融（全开 − 关掉该规则，W1/EA 平衡档）：情绪倾斜 R1 +0.10pp 年化 / "
                    "Sharpe +0.0023 / 换手 +2.91pp；红利天气 R2 +0.04pp 年化 / Sharpe +0.0053 / "
                    "换手 +1.26pp；弹药投放 R3 +0.20pp 年化 / Sharpe **−0.0048** / 换手 +1.31pp。"
                    "三条都只有零点几个百分点，且 R3 提高收益的同时**降低** Sharpe——不是免费午餐。"
                    "注意规则间有交互（三项之和 0.34pp 恰等于全开相对静态的差，因消融是逐条独立做的，"
                    "加总不必然等于整体差，此处恰好接近）。"),
                "note": ("动态调节（情绪倾斜/天气/弹药投放）合计带来约 +0.34pp/年（平衡档），"
                         "但换手从 9.31% 升到 15.58%、Sharpe 只从 0.61 到 0.62——增量有限、成本明确，"
                         "建议按提示手动执行，不自动调仓。"),
            },
        },
        "holdings": items,
        "out_of_scope": out_of_scope_items(items),
        "out_of_scope_note": (drift := drift_report(items, pname)).get("out_of_scope_note"),
        "drift": drift,
        "checks": constraint_checks(current_weights(items), bond_min=bond_min, bond_max=bond_max),
        "bond_conflict": bond_range_conflict(pname, bond_min=bond_min, bond_max=bond_max),
        "allocation": allocation_plan(items, pname, new_money),
        "signal": {
            "asof": snap.get("asof"),
            "sentiment": {"score": sscore, "level": sentiment_level(sscore),
                          "tilt_pp": sentiment_tilt(sscore),
                          "advice": (f"情绪 {sentiment_level(sscore)}（{sscore}）：权益预算提示 "
                                     f"{sentiment_tilt(sscore):+.0f}pp，单月目标变化不超过 "
                                     f"{SENTIMENT_MONTH_STEP:.0f}pp。注意：回测显示三条动态规则"
                                     f"（情绪/天气/弹药）合计只多 0.34pp/年，却让换手从 9.31% "
                                     f"升到 15.58%、Sharpe 只从 0.61 到 0.62，**建议只作提示，不自动执行**。")},
            "weather": {"score": wscore, **(snap.get("weather") or {}), **wadv},
            "ammo": ammo_advice(sscore, current_weights(items)["A"]),
        },
        "dca": dca,
        "goal": goal_assessment(pname, target_cagr if target_cagr is not None else 0.08,
                                max_drawdown=max_drawdown),
        "market": snap,
        "disclaimer": DISCLAIMER,
    }
