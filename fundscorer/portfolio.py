# -*- coding: utf-8 -*-
"""投资组合比例参考工具（研究参考，不是生产规则，不构成投资建议）。

这个模块解决什么问题
--------------------
用户要的是「输入我的持仓和定投计划 → 输出我该怎么配、这个月该投几倍」。
本模块只做**参考计算与诊断**，读的是现有项目已经产出的数据（`web/data.js`
的 market 与 eq_index 节），**不改任何评分权重、筛选阈值、红线参数**，
也不写回 `web/data.js`。输出必须带口径与免责。

三仓口径（用户提出，本模块按用户口径实现）
------------------------------------------
  D  红利+自由现金流：红利类与自由现金流类基金合计
  B  债仓·纯债：中短债 / 长债 / 利率信用债等
  A  债仓·弹药：货币基金 / 现金 / 存单（债仓的常备弹药，兼作再平衡弹药库）
  E  低估定投股票：宽基 / 行业卫星 / 海外等权益部分

用户既定规则：债仓有固定底仓 10%~20% 并兼作弹药库；结余优先进债仓；
低估定投股票按估值给定投倍数。

参考比例从哪来（必须可追溯）
----------------------------
三档参考比例 = `scripts/three_bucket_backtest.py` 的预登记 B1/B0/B2，
历史证据来自 2015-05-31 ~ 2026-11-30 的 TWR 回测（单边成本 0.30%、季末再平衡）。
**这些是研究参考值，不是生产参数**；改动它们需要用户确认并另行说明。
详见 `docs/31-三仓组合回测与参考工具.md`。

历史可达性的诚实结论（不得粉饰）
--------------------------------
按本地可投资代理与 2015-05~2026-11 样本，三档参考比例的历史年化
只有 3.08%~3.42%，10 年滚动窗口里**没有一个达到 8% 年化**。
权益中枢扫到 100%（全权益）历史年化也只有 3.69%，最大回撤 −35.11%。
起点敏感性显示同一方案不同入场月份的年化在 3.02%~5.53% 之间——
**入场时点的运气，比比例本身影响更大**。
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
    "D": "红利+自由现金流",
    "B": "债仓·纯债",
    "A": "债仓·弹药/现金",
    "E": "低估定投股票",
}

BUCKET_DESC = {
    "D": "红利类与自由现金流类基金合计（权益里的现金流风格，不是独立资产）",
    "B": "中短债 / 长债 / 利率债 / 信用债等纯债，组合的压舱石",
    "A": "货币基金 / 现金 / 存单，债仓内常备弹药，再平衡与恐慌时补仓用",
    "E": "宽基 / 行业卫星 / 海外等权益，长期收益的主要来源，也是回撤的主要来源",
}

# 债仓 = B + A；用户要求底仓 10%~20% 且兼作弹药库
BOND_FLOOR_MIN = 0.10
BOND_FLOOR_MAX = 0.20
AMMO_TARGET = 0.10          # 弹药常备目标（占总资产）
AMMO_MIN = 0.05             # 投放下限（docs/28 滞回 H1 口径）

EQUITY_RANGE = (0.30, 0.80)   # 总权益合理区间（含 D）

# 三档参考比例：与 scripts/three_bucket_backtest.py 的 PROFILES 完全一致
# hist 字段 = 2015-05-31~2026-11-30 TWR 回测结果（股仓 E2、弹药 1.5%/年、单边成本 0.30%）
PROFILES = {
    "稳健": {
        "weights": {"D": 0.20, "B": 0.45, "A": 0.10, "E": 0.25},
        "equity": 0.45,
        "hist": {"cagr": 0.0308, "vol": 0.0746, "mdd": -0.1459, "sharpe": 0.21,
                 "calmar": 0.21, "worst_10y": 0.0308, "share_8pct": 0.0, "turnover": 0.0697},
        "hist_alt_starts": (0.0302, 0.0553),   # 起点敏感性区间（同一 B0 平衡方案实测）
        "fit": "可接受最大回撤约 15%、优先控制亏损的人",
        "note": "三档里风险调整后最好（Sharpe 0.21），但绝对收益最低",
    },
    "平衡": {
        "weights": {"D": 0.25, "B": 0.35, "A": 0.10, "E": 0.30},
        "equity": 0.55,
        "hist": {"cagr": 0.0323, "vol": 0.0917, "mdd": -0.1853, "sharpe": 0.19,
                 "calmar": 0.17, "worst_10y": 0.0318, "share_8pct": 0.0, "turnover": 0.0733},
        "hist_alt_starts": (0.0302, 0.0553),
        "fit": "能承受约 18%~20% 回撤、希望收益与风险折中的人（默认）",
        "note": "用户所述『风险和收益结合』最接近这一档",
    },
    "进取": {
        "weights": {"D": 0.30, "B": 0.25, "A": 0.10, "E": 0.35},
        "equity": 0.65,
        "hist": {"cagr": 0.0342, "vol": 0.1086, "mdd": -0.2188, "sharpe": 0.18,
                 "calmar": 0.16, "worst_10y": 0.0332, "share_8pct": 0.0, "turnover": 0.0730},
        "hist_alt_starts": (0.0302, 0.0553),
        "fit": "能承受 20% 以上回撤、投资期限 10 年以上的人",
        "note": "历史只比平衡多 0.19pp/年，回撤却多 3.4pp——性价比最差",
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
# 被判成 A（现金/弹药）——用户整个自由现金流桶被错分。故 D（自由现金流/红利）
# 必须先于 A（现金）匹配。
_INFER_RULES = [
    ("D", ("自由现金流", "现金流", "红利", "股息", "高股息", "红利低波", "中证红利", "上证红利")),
    ("A", ("货币", "货基", "现金", "活期", "存单", "同业存单", "现金管理", "理财")),
    ("B", ("纯债", "中短债", "短债", "长债", "利率债", "信用债", "债券", "中债", "国债",
           "政金债", "金融债", "定开债", "债基", "双债")),
    ("E", ("宽基", "沪深300", "中证500", "中证1000", "上证50", "创业板", "科创",
           "行业", "消费", "医药", "科技", "新能源", "海外", "纳指", "标普", "恒生",
           "美股", "港股", "偏股", "股票", "指数")),
]

# 固收+：股债混合，按 50/50 拆分（docs/25 口径），显式披露
FIXED_PLUS_KEYWORDS = ("固收+", "固收＋", "固收加", "二级债", "偏债混合")


def infer_bucket(name: str) -> tuple[str, bool]:
    """按名称关键词推断桶，返回 (桶, 是否为推断)。推断结果必须在输出里显式列出供核对。"""
    s = str(name or "")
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
                            "split_from": name})
                out.append({"name": name + "（固收+·股半）", "amount": amount * 0.5,
                            "bucket": "E", "inferred": True, "code": it.get("code"),
                            "split_from": name})
                continue
            bucket, inferred = infer_bucket(name)
        out.append({"name": name, "amount": amount, "bucket": bucket,
                    "inferred": inferred, "code": it.get("code")})
    return out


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
    """总权益 = D（红利+自由现金流）+ E（低估定投股票）。"""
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
                    "msg": f"总权益（红利+自由现金流+股票）{ew*100:.1f}%，低于 {lo*100:.0f}%，"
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

    # 用户区间隐含的权益中枢与历史证据（来自权益中枢扫描，docs/31）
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
            f"最大回撤 {prof['hist']['mdd']*100:.2f}%）；"
            f"而你此前声明的是「债仓固定 {bond_min*100:.0f}%~{bond_max*100:.0f}%」，"
            f"对应总权益 {eq_lo*100:.0f}%~{eq_hi*100:.0f}%。"
            f"按你的债仓区间，权益要拉到 {eq_lo*100:.0f}%~{eq_hi*100:.0f}%，"
            f"历史年化约 {best['cagr']*100:.2f}%（样本内最高的一档），"
            f"但最大回撤要到 {worst['mdd']*100:.2f}%。"
            f"**两者不相容，工具不替你选**——要么接受更大回撤换略高收益，"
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
    """红利天气分 → 红利+自由现金流桶与股票桶之间的提示（±2pp）。

    **重要证据（docs/31 §3.1、§10）**：三仓回测显示**关掉这条规则反而更好**
    （关 R2 的 D2 年化 3.39% > 全开的 D1 3.33%），即天气在这个口径下是**负贡献**。
    故本函数只输出「观察提示」，`caution` 字段必须随提示一起展示；
    **不建议据此自动调仓**，建议降级为观察项。这也与 docs/22 的旧判断不一致，已如实记录。
    """
    caution = ("回测证据（docs/31）：关掉这条天气规则后年化反而更高（3.39% > 3.33%），"
               "即天气在三仓口径下是负贡献——**建议只作观察提示，不要据此自动调仓**。")
    if score is None or score != score:
        return {"tilt_pp": 0.0, "level": "缺信号", "caution": caution,
                "msg": "红利天气缺信号，不给权重提示（不补造）"}
    s = float(score)
    if s >= 70:
        return {"tilt_pp": 2.0, "level": "晴", "caution": caution,
                "msg": "红利天气 ≥70：红利+自由现金流桶 +2pp，股票桶 −2pp（总权益不变）"}
    if s < 30:
        return {"tilt_pp": -2.0, "level": "雨", "caution": caution,
                "msg": "红利天气 <30：红利+自由现金流桶 −2pp，股票桶 +2pp（总权益不变）"}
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


def ammo_advice(score, current_ammo_weight: float) -> dict:
    """弹药投放提示（docs/28 滞回 H1）。

    **只给提示，不建议自动执行**：本次三仓回测显示自动调仓 +0.10pp/年却让换手翻倍、
    Sharpe 未改善（见 docs/31）。
    """
    if score is None or score != score:
        return {"action": "无信号", "msg": "情绪缺信号，不给弹药提示"}
    s = float(score)
    if s <= AMMO_DEPLOY_SCORE and current_ammo_weight > AMMO_MIN + 1e-9:
        return {"action": "可考虑分批投放",
                "msg": f"情绪分 {s:.1f} ≤ {AMMO_DEPLOY_SCORE:.0f}（偏冷/寒冷）："
                       f"可按你自定节奏分批把部分弹药投入权益，"
                       f"弹药下限 {AMMO_MIN*100:.0f}%，单次不超过 {AMMO_STEP_PP:.0f}pp"}
    if s > AMMO_STOP_SCORE:
        return {"action": "停止投放并回补",
                "msg": f"情绪分 {s:.1f} > {AMMO_STOP_SCORE:.0f}：停止投放，"
                       f"把弹药回补到 {AMMO_TARGET*100:.0f}% 常备水平"}
    return {"action": "持有弹药", "msg": f"情绪分 {s:.1f}：持有常备弹药，不动作"}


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
    """从 data.js 抽出情绪、红利天气、可投指数估值分位。字段缺失一律 None，不补造。"""
    mk = card.get("market") or {}
    eq = card.get("eq_index") or {}
    idx = {it.get("code"): it for it in (eq.get("indices") or [])}

    weather = None
    for code in ("SH000922", "CSIH30269", "CSI930955"):
        it = idx.get(code)
        if it and it.get("weather"):
            weather = {"code": code, "name": it.get("name"), "weather": it.get("weather"),
                       "score": it.get("score"), "div_yield": it.get("div_yield"),
                       "dyr_pct": it.get("dyr_pct")}
            break

    codes = dca_codes or ["SH000300", "SH000905", "SH000922", "CSIH30269", "CSI932365"]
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


# 三档历史证据之外的「要更高收益需要什么」——来自权益中枢扫描（docs/31）
# 权益中枢 30%→100%：年化 2.80%→3.69%，最大回撤 −8.40%→−35.11%
EQUITY_SWEEP_EVIDENCE = [
    {"equity": 0.30, "cagr": 0.0280, "mdd": -0.0840},
    {"equity": 0.45, "cagr": 0.0306, "mdd": -0.1466},
    {"equity": 0.55, "cagr": 0.0323, "mdd": -0.1853},
    {"equity": 0.65, "cagr": 0.0338, "mdd": -0.2236},
    {"equity": 0.75, "cagr": 0.0355, "mdd": -0.2566},
    {"equity": 0.85, "cagr": 0.0363, "mdd": -0.2947},
    {"equity": 1.00, "cagr": 0.0369, "mdd": -0.3511},
]
START_SENSITIVITY_RANGE = (0.0302, 0.0553)   # 同一平衡方案，不同入场月份


def goal_assessment(profile_name: str | None, target_cagr: float = 0.08,
                    max_drawdown: float | None = None) -> dict:
    """诚实评估「目标年化 8%」在用户可投资范围内是否可达。

    返回缺口、历史上最接近的方案、以及需要付出的代价。不粉饰、不承诺。
    """
    pname, prof = get_profile(profile_name)
    h = prof["hist"]
    gap = target_cagr - h["cagr"]
    lo_s, hi_s = START_SENSITIVITY_RANGE

    reachable = h["share_8pct"] >= 0.5
    # 历史上最接近目标的权益中枢
    best = max(EQUITY_SWEEP_EVIDENCE, key=lambda x: x["cagr"])

    out = {
        "profile": pname,
        "target_cagr": target_cagr,
        "hist_cagr": h["cagr"],
        "hist_mdd": h["mdd"],
        "hist_sharpe": h["sharpe"],
        "hist_share_8pct": h["share_8pct"],
        "gap_pp": gap * 100.0,
        "reachable": reachable,
        "start_range": (lo_s, hi_s),
        "best_sweep": best,
        "verdict": "",
        "options": [],
    }
    if reachable:
        out["verdict"] = (f"「{pname}」在样本内 10 年滚动窗口中有 "
                          f"{h['share_8pct']*100:.0f}% 达到 {target_cagr*100:.0f}% 年化，"
                          f"但这只是历史窗口占比，不是承诺。")
    else:
        out["verdict"] = (
            f"**在你可投资的境内范围内、2015-05~2026-11 的历史样本里，"
            f"「{pname}」档的年化为 {h['cagr']*100:.2f}%，10 年滚动窗口没有一个达到 "
            f"{target_cagr*100:.0f}% 年化（占比 0%）。缺口约 {gap*100:.2f} 个百分点/年。**")

    opts = []
    opts.append({
        "name": "提高权益中枢（代价明确）",
        "detail": (f"权益中枢从 55% 提到 100%，历史年化只从 3.23% 升到 3.69%（+0.46pp），"
                   f"但最大回撤从 −18.53% 恶化到 −35.11%，Sharpe 从 0.19 降到 0.13。"
                   f"**即使 100% 全权益，历史年化仍只有 3.69%，够不到 8%。**"),
        "evidence": "权益中枢扫描，2015-05~2026-11，TWR",
    })
    opts.append({
        "name": "换起点（入场时点运气）",
        "detail": (f"同一套平衡方案，不同入场月份的年化在 {lo_s*100:.2f}%~{hi_s*100:.2f}% 之间，"
                   f"差距 2.5pp 以上——**入场时点的运气比比例本身影响更大**。"
                   f"这不是可复制的优势，只是提示不要用单一历史数字做承诺。"),
        "evidence": "起点敏感性 2015-05~2023-01 十个起点",
    })
    opts.append({
        "name": "扩大可投资范围（需要新增工具）",
        "detail": ("docs/21 的美国口径经典组合（1970~2026）实际年回报 4.9%~6.9%，名义更高，"
                   "但那含美股、黄金、长债等境内缺少低费工具的相关性资产。"
                   "若接受引入海外与黄金类工具，历史区间会更接近目标，但会带来汇率、额度、"
                   "溢价与跟踪误差风险，需要先解决可投工具问题。"),
        "evidence": "docs/21-经典组合调研",
    })
    opts.append({
        "name": "降低目标或延长期限（最诚实）",
        "detail": ("若目标改为『长期实际购买力不贬值、回撤可控』，三档参考比例在样本内"
                   "风险调整后表现是合理的（稳健档 Sharpe 0.21）。"
                   "若坚持 8%，需要接受『历史上从未在境内实现过』这一事实。"),
        "evidence": "docs/21、docs/23、docs/31",
    })
    out["options"] = opts

    if max_drawdown is not None:
        ok = abs(h["mdd"]) <= abs(max_drawdown) + 1e-9
        out["drawdown_check"] = {
            "stated": max_drawdown,
            "hist_mdd": h["mdd"],
            "ok": ok,
            "msg": (f"你设定的最大可承受回撤 {max_drawdown*100:.0f}%，「{pname}」档历史最大回撤 "
                    f"{h['mdd']*100:.2f}%，{'在历史范围内' if ok else '**超出你的承受范围**'}；"
                    f"注意历史最大回撤不是未来上限，极端行情下会更深。"),
        }
    return out


def recommend_profile(max_drawdown: float | None = None,
                      target_cagr: float | None = None) -> dict:
    """按用户声明的最大可承受回撤与收益目标，给出档位建议（含诚实提示）。"""
    if max_drawdown is None:
        return {"profile": DEFAULT_PROFILE, "reason": "未提供最大可承受回撤，默认「平衡」档"}
    dd = abs(float(max_drawdown))
    if dd <= 0.16:
        name, reason = "稳健", f"你声明最大回撤约 {dd*100:.0f}%，历史上只有「稳健」档（−14.59%）在范围内"
    elif dd <= 0.20:
        name, reason = "平衡", f"你声明最大回撤约 {dd*100:.0f}%，「平衡」档历史最大回撤 −18.53%，基本匹配"
    else:
        name, reason = "进取", (f"你声明最大回撤约 {dd*100:.0f}%，可承受「进取」档的 −21.88%，"
                                f"但注意历史最大回撤不是未来上限")
    out = {"profile": name, "reason": reason, "hist": PROFILES[name]["hist"]}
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

    # 定投倍数：优先用指定标的的估值分位，缺则用沪深300，再缺则 1.0
    pct = None
    pct_src = "缺信号"
    if dca_code and snap.get("valuations"):
        for v in snap["valuations"]:
            if v["code"] == dca_code and v.get("percentile") is not None:
                pct, pct_src = v["percentile"], f"{v['name']}({dca_code})"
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
            "hist_note": ("历史证据：2015-05-31~2026-11-30，TWR 口径（不含每月新增现金），"
                          "股仓为宽基+行业卫星+海外，弹药按 1.5%/年计息，单边成本 0.30%，"
                          "季末再平衡。详见 docs/31。"),
        },
        "holdings": items,
        "drift": drift_report(items, pname),
        "checks": constraint_checks(current_weights(items), bond_min=bond_min, bond_max=bond_max),
        "bond_conflict": bond_range_conflict(pname, bond_min=bond_min, bond_max=bond_max),
        "allocation": allocation_plan(items, pname, new_money),
        "signal": {
            "asof": snap.get("asof"),
            "sentiment": {"score": sscore, "level": sentiment_level(sscore),
                          "tilt_pp": sentiment_tilt(sscore),
                          "advice": (f"情绪 {sentiment_level(sscore)}（{sscore}）：权益预算提示 "
                                     f"{sentiment_tilt(sscore):+.0f}pp，单月目标变化不超过 "
                                     f"{SENTIMENT_MONTH_STEP:.0f}pp。注意：回测显示自动按此调仓"
                                     f"只多 0.10pp/年却让换手翻倍、Sharpe 未改善，**建议只作提示，不自动执行**。")},
            "weather": {"score": wscore, **(snap.get("weather") or {}), **wadv},
            "ammo": ammo_advice(sscore, current_weights(items)["A"]),
        },
        "dca": dca,
        "goal": goal_assessment(pname, target_cagr if target_cagr is not None else 0.08,
                                max_drawdown=max_drawdown),
        "market": snap,
        "disclaimer": DISCLAIMER,
    }
