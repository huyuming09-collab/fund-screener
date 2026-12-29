# -*- coding: utf-8 -*-
"""持仓与定投参考模块 · 核心计算（纯逻辑，不做文件/网络 I/O）。

用户 2026-12-25 定档（全部来自用户口述，未经回测的新规则单独标注）：
- 页面总览分三桶（各桶再列二级明细）：红利 30%（红利低波100 20%、自由现金流 5%、
  国证价值100 5%，季度再平衡）；债券（底仓 10% 下限、只补不卖；灵活仓=弹药·债券基金）；
  指数（主动=弹药·主动权益；被动=弹药·已投指数）。弹药合计（指数主动+被动+债券灵活仓）
  仍参考 60%、不参与再平衡。**没有独立现金仓**——弹药就是放在债券基金和股票基金里的钱。
- 弹药·已投指数基金沿用 docs/45 回测规则：
  p<=5/10/15/20 → 本周买 5/3/2/1 份；p>=80 首次记该指数当前市值 S，
  之后每周卖 S/6 共 6 周；跌破 80 暂停、不重置；再次触发买入则卖出计划清零。
- SQ40 为页面默认/实际使用的规则：每只每月 1 份基数 b = 0.4% × A0 ÷ √N，周每份
  U = b × 12 / 52；A0 = 每季首个数据周按当时总资产锁定一次（季内不变、跨季重锁，不手填；
  classic auto 同规则），N 为参与指数只数（3–8，月锁）；
- classic 旧公式（U = A0 × 0.5% × 12 / 52，可固定 A0/自定义 U）仅保留兼容旧备份与测试；
  每周金额四舍五入到 10 元（10 元一档）。
- 固定仓（红利低波/自由现金流/国证价值100）不需要估值数据也能执行；
  同一大类别只保留 1 只基金。

本模块是**研究/记账参考工具**，不改生产评分、权重、阈值与红线。
"""
from __future__ import annotations

import calendar
import copy
import datetime as _dt
import json
import math
import re
import uuid
from typing import Any

# --------------------------------------------------------------------------- 常量

BUCKETS = ("bond", "dividend", "fcf", "value100", "ammo_index", "ammo_active", "ammo_cash")

BUCKET_LABELS = {
    "bond": "债券底仓",
    "dividend": "红利低波100",
    "fcf": "自由现金流",
    "value100": "国证价值100",
    "ammo_index": "弹药·已投指数",
    "ammo_active": "弹药·主动权益",
    "ammo_cash": "弹药·债券基金",
}

BUCKET_ROLES = {
    "bond": "floor",
    "dividend": "rebalance",
    "fcf": "rebalance",
    "value100": "rebalance",
    "ammo_index": "flex",
    "ammo_active": "flex",
    "ammo_cash": "flex",
}

FIXED_REBALANCE_WEIGHTS = {"dividend": 0.20, "fcf": 0.05, "value100": 0.05}
BOND_FLOOR_WEIGHT = 0.10
AMMO_REFERENCE_WEIGHT = 0.60
FIXED_TOTAL_WEIGHT = 0.40

# 页面顶层三桶（只用于展示/汇总，不改变 holdings.bucket 的 7 个内部代码与买卖规则）
# 红利=目标30%；债券=底仓(10%下限)+灵活仓；指数=主动+被动（均不设顶层目标，不参与再平衡）
TOP_GROUPS = (
    {"group": "dividend", "label": "红利", "role": "target",
     "target_weight": 0.30, "children": ("dividend", "fcf", "value100")},
    {"group": "bond", "label": "债券", "role": "mixed",
     "target_weight": None, "children": ("bond", "ammo_cash")},
    {"group": "index", "label": "指数", "role": "flex",
     "target_weight": None, "children": ("ammo_active", "ammo_index")},
)
TOP_GROUP_BY_ID = {g["group"]: g for g in TOP_GROUPS}
BUCKET_TO_TOP_GROUP = {b: g["group"] for g in TOP_GROUPS for b in g["children"]}
TOP_CHILD_LABELS = {
    "bond": "底仓",
    "dividend": "红利低波100",
    "fcf": "自由现金流",
    "value100": "国证价值100",
    "ammo_active": "主动",
    "ammo_index": "被动",
    "ammo_cash": "灵活仓",
}

UNIT_RATIO_PER_YEAR = 0.005          # 每份 = A0 × 0.5% / 年
WEEKS_PER_YEAR = 52
UNIT_ROUND = 10.0                    # 10 元一档
# SQ40（按参与只数 N 定每只每份基数；docs/51 §7.5–7.6）
SQ40_ALPHA = 0.004                   # 每只每月每份基数 = A0 × 0.4% ÷ √N
SQ40_N_MIN = 3
SQ40_N_MAX = 8
# 自定义定投计划（2026-12-29 用户定）：档位/基数/参考金额只展示，实际按计划自己的周期和金额自动记账。
# 2026-12-29 晚用户再定：周期=每日 / 每周（选周几）/ 每月（选几号），去掉「每两周」。
CUSTOM_FREQS = ("daily", "weekly", "monthly")
CUSTOM_FREQ_LABELS = {"daily": "每日", "weekly": "每周", "monthly": "每月"}
CUSTOM_WEEKDAY_LABELS = {1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 7: "周日"}
CUSTOM_WEEKDAY_DEFAULT = 5            # 旧 weekly 记录没有周几：沿用原来每周五数据周的节奏
CUSTOM_MONTHDAY_DEFAULT = 1           # 旧 monthly 记录没有几号：默认每月 1 号
CUSTOM_AMOUNT_MIN = 1.0
CUSTOM_AMOUNT_MAX = 10000000.0
MAX_STALE_DAYS = 10                  # 估值数据超过 10 天不出信号
SELL_TRIGGER = 80.0
SELL_WEEKS = 6
EPS = 1.0                            # 忽略 1 元以内的再平衡零头

DISCLAIMER = "历史业绩不代表未来，以上为本地记账与研究参考，不构成投资建议。"


# --------------------------------------------------------------------------- 小工具

def now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _as_date(value: Any) -> _dt.date | None:
    if value is None:
        return None
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value
    s = str(value).strip()[:10]
    if not s:
        return None
    try:
        return _dt.date.fromisoformat(s)
    except ValueError:
        return None


def _clean_date(value: Any) -> str:
    d = _as_date(value)
    return d.isoformat() if d else ""


def _num(value: Any, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(v) or math.isinf(v):
        return default
    return v


# --------------------------------------------------------------------------- 数据解析

def parse_web_data(raw: str) -> dict:
    """解析 web/data.js → {asof, generated_at, indices:{code: {...}}}。

    只保留参考模块需要的字段（不保留 series，内存小）。
    """
    i = raw.find("{")
    j = raw.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("data.js 中找不到 JSON 对象")
    data = json.loads(raw[i:j + 1])
    eq = data.get("eq_index") or {}
    asof = _clean_date(eq.get("asof") or data.get("asof"))
    out: dict[str, dict] = {}
    for x in eq.get("indices") or []:
        code = str(x.get("code") or "")
        if not code:
            continue
        windows = x.get("windows") or {}
        w10 = windows.get("10y") or {}
        try:
            comp = float(w10.get("comp_pct")) if w10.get("comp_pct") is not None else None
        except (TypeError, ValueError):
            comp = None
        funds = []
        for f in x.get("funds") or []:
            funds.append({
                "code": f.get("code"),
                "name": f.get("name"),
                "cls": f.get("cls"),
                "fee_total": f.get("fee_total"),
                "mgmt_fee": f.get("mgmt_fee"),
                "custody_fee": f.get("custody_fee"),
                "sales_fee": f.get("sales_fee"),
                "purchase_fee": f.get("purchase_fee"),
                "purchase_fee_disc": f.get("purchase_fee_disc"),
                "scale_yi": f.get("scale_yi"),
                "company": f.get("company"),
                "company_scale": f.get("company_scale"),
                "ret_1y": f.get("ret_1y"),
                "ret_3y": f.get("ret_3y"),
                "purchase_status": f.get("purchase_status"),
                "suspended": f.get("suspended"),
            })
        out[code] = {
            "code": code,
            "cs": x.get("cs"),
            "name": x.get("name") or code,
            "type": x.get("type") or "",
            "group": x.get("group") or "",
            "history_label": x.get("history_label") or "",
            "method_label": x.get("method_label") or "",
            "comp_pct": comp,
            "valuation_date": _clean_date(x.get("valuation_date")),
            "percentile": x.get("percentile"),
            "ret_1y": x.get("ret_1y"),
            "ret_3y": x.get("ret_3y"),
            "funds": funds,
        }
    return {"asof": asof, "generated_at": str(data.get("generated_at") or ""), "indices": out}


def parse_fund_js(raw: str, code: str) -> dict:
    """解析天天基金 pingzhongdata → {code, name, navs:[[date, unit_nav], ...]}。

    Data_netWorthTrend[].y 是**单位净值**，x 是毫秒时间戳；equityReturn 是复权日增长率。
    本模块按「份额 × 单位净值」估值，所以取单位净值。
    """
    m = re.search(r"""fS_name\s*=\s*["']([^"']*)["']""", raw)
    name = m.group(1).strip() if m else ""
    m = re.search(r"Data_netWorthTrend\s*=\s*(\[.*?\]);", raw, re.S)
    if not m:
        raise ValueError(f"{code} 未取到净值序列")
    arr = json.loads(m.group(1))
    navs: list[list] = []
    tz = _dt.timezone(_dt.timedelta(hours=8))
    for item in arr:
        try:
            x = float(item.get("x"))
            y = float(item.get("y"))
        except (TypeError, ValueError):
            continue
        if x > 1e11:
            ts = x / 1000.0
        else:
            ts = x
        d = _dt.datetime.fromtimestamp(ts, tz=tz).date().isoformat()
        if y > 0:
            navs.append([d, y])
    # 按日期去重（保留最后一条）
    dedup: dict[str, float] = {}
    for d, y in navs:
        dedup[d] = y
    navs = [[d, dedup[d]] for d in sorted(dedup)]
    if not navs:
        raise ValueError(f"{code} 净值序列为空")
    return {"code": str(code), "name": name, "navs": navs}


def is_fresh(idx: dict | None, asof: str, max_days: int = MAX_STALE_DAYS) -> bool:
    """指数估值日期是否在 asof 的 max_days 天内。"""
    if not idx:
        return False
    d_asof = _as_date(asof)
    d_val = _as_date(idx.get("valuation_date"))
    if not d_asof or not d_val:
        return False
    return abs((d_asof - d_val).days) <= max_days


# --------------------------------------------------------------------------- 定投基数与档位

def a0_mode(settings: dict | None) -> str:
    """A0 口径：默认 auto（当前总资产）；显式 fixed 才使用固定基数。"""
    return "fixed" if (settings or {}).get("a0_mode") == "fixed" else "auto"


def unit_amount(settings: dict | None, total: float | None = None) -> float:
    """每份基准 U：优先自定义覆盖，否则 A0 × 0.5% × 12/52。

    auto 模式下 A0 取传入的当前总资产 total（未传时退回 settings.initial_asset）；
    fixed 模式始终取 settings.initial_asset。
    """
    s = settings or {}
    ov = s.get("unit_override")
    if ov is not None and str(ov).strip() != "":
        v = _num(ov, 0.0)
        if v > 0:
            return v
    if a0_mode(s) == "auto" and total is not None:
        a0 = _num(total, 0.0)
    else:
        a0 = _num(s.get("initial_asset"), 0.0)
    if a0 <= 0:
        return 0.0
    # 每份 = A0 × 0.5%/月 × 12 个月 ÷ 52 周
    return a0 * UNIT_RATIO_PER_YEAR * 12 / WEEKS_PER_YEAR


def unit_info(settings: dict | None, total: float | None = None) -> dict:
    s = settings or {}
    mode = a0_mode(s)
    if mode == "auto" and total is not None:
        a0 = _num(total, 0.0)
    else:
        a0 = _num(s.get("initial_asset"), 0.0)
    ov = s.get("unit_override")
    has_ov = ov is not None and str(ov).strip() != "" and _num(ov, 0.0) > 0
    unit = unit_amount(s, total=total)
    tiers = []
    for k, label in ((5, "p ≤ 5"), (3, "5 < p ≤ 10"), (2, "10 < p ≤ 15"), (1, "15 < p ≤ 20")):
        raw = unit * k
        tiers.append({"k": k, "label": label, "raw": round(raw, 2), "amount": dca_round(raw)})
    return {
        "a0": a0,
        "a0_mode": mode,
        "unit": round(unit, 4),
        "unit_display": round(unit, 2),
        "source": "override" if has_ov else "formula",
        "override": _num(ov, 0.0) if has_ov else None,
        "formula": "A0 × 0.5% × 12 / 52",
        "tiers": tiers,
    }


def _a0_lock_snapshot(state: dict, asof: str | None) -> dict:
    """A0 季度锁定快照：只认同一季度的锁定值，未锁定返回 a0=0。

    季度用数据基准日（年月日）的 Q1–Q4，与 N 的自然月锁定相互独立。
    """
    q = quarter_key(asof or "")
    rec = state.get("a0_lock") if isinstance(state.get("a0_lock"), dict) else {}
    a0 = _num(rec.get("a0"), 0.0) if q and rec.get("quarter") == q else 0.0
    if a0 > 0:
        return {"quarter": q, "a0": round(a0, 2), "locked": True}
    return {"quarter": q, "a0": 0.0, "locked": False}


def _ensure_a0_lock(state: dict, asof: str | None, total_before: float) -> dict:
    """每季首个数据周按当时总资产锁定 A0；同季沿用，跨季重锁。0 不锁定。"""
    snap = _a0_lock_snapshot(state, asof)
    if snap["locked"]:
        return snap
    q = snap["quarter"]
    a0 = _num(total_before, 0.0)
    if q and a0 > 0:
        state["a0_lock"] = {"quarter": q, "a0": round(a0, 2)}
        return {"quarter": q, "a0": round(a0, 2), "locked": True}
    return snap


def round_to_10(value: float) -> float:
    """四舍五入到 10 元（10 元一档）。"""
    v = _num(value, 0.0)
    if v <= 0:
        return 0.0
    return float(math.floor(v / UNIT_ROUND + 0.5) * UNIT_ROUND)


def dca_round(raw: float) -> float:
    """周定投额：四舍五入到 10 元；A0 极小时圆整为 0 表示本周不买。"""
    return round_to_10(raw)


def buy_tier(p: float | None) -> int:
    """估值分位 → 本周份数（沿用 docs/45 回测档位）。"""
    if p is None or isinstance(p, bool):
        return 0
    v = _num(p, 999.0)
    if v <= 5.0:
        return 5
    if v <= 10.0:
        return 3
    if v <= 15.0:
        return 2
    if v <= 20.0:
        return 1
    return 0


def dca_amount(k: int, unit: float) -> dict:
    raw = max(0.0, _num(unit, 0.0)) * max(0, int(k))
    return {"raw": round(raw, 2), "amount": dca_round(raw)}


# --------------------------------------------------------------------------- 自定义定投计划

def _plan_is_custom(plan: dict) -> bool:
    """缺省/旧记录按自定义计划处理（金额未设置时只展示参考值，不自动买）；显式 legacy 才走旧 SQ40 自动。"""
    return plan.get("exec_mode") != "legacy"


def _custom_freq(plan: dict) -> str:
    freq = str(plan.get("custom_freq") or "weekly")
    return freq if freq in CUSTOM_FREQS else "weekly"


def _custom_amount(plan: dict) -> float:
    amount = _num(plan.get("custom_amount"), 0.0)
    return round(amount, 2) if amount > 0 else 0.0


def _custom_configured(plan: dict) -> bool:
    return _plan_is_custom(plan) and _custom_amount(plan) > 0


def _custom_weekday(plan: dict) -> int:
    try:
        wd = int(plan.get("custom_weekday"))
    except (TypeError, ValueError):
        wd = CUSTOM_WEEKDAY_DEFAULT
    return wd if 1 <= wd <= 7 else CUSTOM_WEEKDAY_DEFAULT


def _custom_monthday(plan: dict) -> int:
    try:
        md = int(plan.get("custom_monthday"))
    except (TypeError, ValueError):
        md = CUSTOM_MONTHDAY_DEFAULT
    return md if 1 <= md <= 31 else CUSTOM_MONTHDAY_DEFAULT


def _custom_schedule_label(plan: dict) -> str:
    """页面/消息里展示的完整周期：每日 / 每周四 / 每月15号。"""
    freq = _custom_freq(plan)
    if freq == "daily":
        return "每日"
    if freq == "weekly":
        return "每" + CUSTOM_WEEKDAY_LABELS[_custom_weekday(plan)]
    return f"每月{_custom_monthday(plan)}号"


def _custom_occurrence(plan: dict, run_date: str | _dt.date | None) -> _dt.date | None:
    """最近一个已到的定投日（不超过 run_date，且必须晚于开始日 start_asof）。

    daily=run_date 当天；weekly=最近一个选定的星期几；monthly=本月选定几号（没有则算月末），
    若本月几号还没到就取上月几号。计划创建当天（start_asof）即使是定投日也不投，下一次才生效。
    """
    if not _custom_configured(plan):
        return None
    d_start = _as_date(plan.get("start_asof"))
    d_run = _as_date(run_date)
    if not d_start or not d_run or d_run <= d_start:
        return None
    freq = _custom_freq(plan)
    if freq == "daily":
        occ = d_run
    elif freq == "weekly":
        occ = d_run - _dt.timedelta(days=(d_run.isoweekday() - _custom_weekday(plan)) % 7)
    else:
        md = _custom_monthday(plan)
        y, m = d_run.year, d_run.month
        occ = _dt.date(y, m, min(md, calendar.monthrange(y, m)[1]))
        if occ > d_run:
            if m == 1:
                y, m = y - 1, 12
            else:
                m -= 1
            occ = _dt.date(y, m, min(md, calendar.monthrange(y, m)[1]))
    return occ if occ > d_start else None


def _custom_next_due(plan: dict, after_date: str | _dt.date | None) -> _dt.date | None:
    """严格晚于 after_date 的下一个定投日（仅用于未到期/尚未生效时的提示）。"""
    if not _custom_configured(plan):
        return None
    d_after = _as_date(after_date)
    d_start = _as_date(plan.get("start_asof")) or d_after
    if not d_after or not d_start:
        return None
    freq = _custom_freq(plan)
    if freq == "daily":
        return max(d_after, d_start) + _dt.timedelta(days=1)
    if freq == "weekly":
        base = max(d_after, d_start) + _dt.timedelta(days=1)
        return base + _dt.timedelta(days=(_custom_weekday(plan) - base.isoweekday()) % 7)
    md = _custom_monthday(plan)
    y, m = d_after.year, d_after.month
    for _ in range(24):
        occ = _dt.date(y, m, min(md, calendar.monthrange(y, m)[1]))
        if occ > d_after and occ > d_start:
            return occ
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return None


def _custom_due(plan: dict, run_date: str | _dt.date | None,
                processed: dict | None = None) -> bool:
    """run_date 时这一期是否还没处理过（同一期只买一次，补记/失败按 occurrence 键幂等）。

    每个已到定投日存一条 processed[pid][YYYY-MM-DD]（YYYY-MM-DD=定投日，不一定是数据周 asof）；
    自然月内若旧记录已按 data-week 买过（升级前遗留），也不再买。
    """
    occ = _custom_occurrence(plan, run_date)
    if occ is None:
        return False
    p_proc = processed or {}
    if occ.isoformat() in p_proc:
        return False
    if _custom_freq(plan) == "monthly":
        for key, detail in p_proc.items():
            if not isinstance(detail, dict) or detail.get("action") != "bought":
                continue
            dk = _as_date(key)
            if dk and (dk.year, dk.month) == (occ.year, occ.month):
                return False
    return True


def _custom_period_detail(plan: dict, processed: dict | None,
                          run_date: str | _dt.date | None) -> tuple[str | None, dict | None]:
    """返回（本期键，处理记录）。含旧 monthly 按数据周存键的兼容读取。"""
    occ = _custom_occurrence(plan, run_date)
    if occ is None:
        return None, None
    key = occ.isoformat()
    p_proc = processed or {}
    detail = p_proc.get(key)
    if detail is not None:
        return key, detail
    if _custom_freq(plan) == "monthly":
        for k, dd in p_proc.items():
            if not isinstance(dd, dict) or dd.get("action") != "bought":
                continue
            dk = _as_date(k)
            if dk and (dk.year, dk.month) == (occ.year, occ.month):
                return str(k), dd
    return key, None


# --------------------------------------------------------------------------- SQ40：按参与只数 N 定基数

def dca_mode(settings: dict | None) -> str:
    """定投基数规则：sq40（默认；按参与只数 N 定每份基数）或 classic（仅旧备份兼容）。"""
    return "classic" if (settings or {}).get("dca_mode") == "classic" else "sq40"


def _sq40_participants(state: dict, asof: str | None = None) -> tuple[int, int]:
    """SQ40 的 N：参与中（active、已过 start_asof、持仓仍在）的去重指数只数。

    原始只数用于页面提示是否超出 3–8；生效 N 钳在 [3, 8]。暂停（active=False）的
    计划不计入 N；持仓留在桶里等回本或高估卖出不影响计数。
    """
    hids = {h.get("id") for h in state.get("holdings") or []
            if h.get("id") and h.get("bucket") == "ammo_index"}
    d_asof = _as_date(asof)
    codes: set[str] = set()
    for p in state.get("plans") or []:
        if not p.get("active", True):
            continue
        if p.get("holding_id") not in hids:
            continue
        code = str(p.get("index_code") or "")
        if not code:
            continue
        d_start = _as_date(p.get("start_asof"))
        if d_asof and d_start and d_asof <= d_start:
            continue
        codes.add(code)
    raw = len(codes)
    eff = max(SQ40_N_MIN, min(SQ40_N_MAX, raw if raw > 0 else SQ40_N_MIN))
    return eff, raw


def _sq40_snapshot(state: dict, asof: str | None) -> dict:
    """某数据周的 SQ40 月度快照。

    同一自然月沿用当月首次锁定的 N（月中进出、暂停不立刻改基数）；新月若未处理过，
    按当前参与只数给预览（locked=False），等 process_week 时落盘。
    """
    month = str(asof or "")[:7]
    stored = state.get("sq40") if isinstance(state.get("sq40"), dict) else {}
    if month and stored.get("month") == month and stored.get("n") is not None:
        n_eff = max(SQ40_N_MIN, min(SQ40_N_MAX, int(_num(stored.get("n"), SQ40_N_MIN))))
        # n 锁定当月不变；n_raw 显示当前参与只数（月中新进/暂停也能在页面看出来）
        _, n_raw = _sq40_participants(state, asof)
        return {"month": month, "n": n_eff, "n_raw": n_raw, "locked": True}
    n_eff, n_raw = _sq40_participants(state, asof)
    return {"month": month, "n": n_eff, "n_raw": n_raw, "locked": False}


def _sq40_unit(a0: float, n_eff: int) -> tuple[float, float, float]:
    """SQ40：每只每月 1 份基数 b = 0.4%×A0÷√N，周每份 U = b×12/52。

    返回 (a0, 月基数 b, 周每份 U)。A0 为当季锁定的总资产（未锁定时预览用当前总资产）；
    不大于 0 时返回全 0。
    """
    a0 = _num(a0, 0.0)
    if a0 <= 0:
        return 0.0, 0.0, 0.0
    n = max(SQ40_N_MIN, min(SQ40_N_MAX, int(n_eff)))
    base = a0 * SQ40_ALPHA / math.sqrt(n)
    return a0, base, base * 12 / WEEKS_PER_YEAR


def effective_unit_info(state: dict, settings: dict | None, asof: str | None,
                        total: float | None = None) -> dict:
    """页面/记账共用的本周每份金额口径。

    classic：fixed 用固定 A0 / override；auto 用当季锁定的 A0（未锁定时预览用当前总资产）。
    sq40：用当月锁定的 N 与当季锁定的 A0（未锁定时预览用当前总资产）。
    """
    s = settings or {}
    lock = _a0_lock_snapshot(state, asof)
    if dca_mode(s) != "sq40":
        if a0_mode(s) == "auto":
            a0_use = lock["a0"] if lock["locked"] else _num(total, 0.0)
            out = unit_info(s, total=a0_use)
        else:
            out = unit_info(s, total=None)
        out["dca_mode"] = "classic"
        out["a0_locked"] = lock["locked"]
        out["a0_quarter"] = lock["quarter"]
        return out
    snap = _sq40_snapshot(state, asof)
    a0_use = lock["a0"] if lock["locked"] else _num(total, 0.0)
    a0, base, unit = _sq40_unit(a0_use, snap["n"])
    tiers = []
    for k, label in ((5, "p ≤ 5"), (3, "5 < p ≤ 10"), (2, "10 < p ≤ 15"), (1, "15 < p ≤ 20")):
        raw = unit * k
        tiers.append({"k": k, "label": label, "raw": round(raw, 2), "amount": dca_round(raw)})
    return {
        "a0": a0,
        "a0_mode": "auto",
        "unit": round(unit, 4),
        "unit_display": round(unit, 2),
        "source": "sq40",
        "override": None,
        "formula": "A0 × 0.4% ÷ √N × 12 / 52",
        "tiers": tiers,
        "dca_mode": "sq40",
        "a0_locked": lock["locked"],
        "a0_quarter": lock["quarter"],
        "sq40": dict(snap, a0=round(a0, 2), base_monthly=round(base, 2)),
    }


# --------------------------------------------------------------------------- 默认状态

def default_settings() -> dict:
    return {
        "initial_asset": 0.0,
        "a0_mode": "auto",
        "unit_override": None,
        "dca_mode": "sq40",      # sq40=默认（按参与只数 N 定基数）；classic=仅旧备份兼容
        "sq40_a0": 0.0,          # 已废弃：仅为旧备份兼容保留，不再作为 SQ40 的金额来源
        "quarter_done": "",
        "sell_proceeds_holding_id": None,
        "nav_ttl_hours": 3,
    }


def default_state() -> dict:
    return {
        "version": 1,
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "settings": default_settings(),
        "holdings": [],
        "plans": [],
        "sell_plans": {},
        "processed": {},
        "sq40": {},   # SQ40 当月锁定快照 {"month":"YYYY-MM","n":生效N,"n_raw":参与只数}
        "a0_lock": {},  # A0 当季锁定快照 {"quarter":"YYYYQn","a0":总资产}
        "trades": [],
        "last_events": None,
    }


# --------------------------------------------------------------------------- 持仓估值与比例

def is_cash_holding(h: dict) -> bool:
    return (h.get("kind") == "cash") or (not str(h.get("code") or "").strip())


def _latest_nav(quote: dict | None) -> tuple[str | None, float | None]:
    if not quote:
        return None, None
    navs = quote.get("navs") or []
    if not navs:
        return None, None
    d, nav = navs[-1]
    return str(d), _num(nav, 0.0)


def get_exec_nav(quote: dict | None, signal_date: str) -> tuple[str, float] | None:
    """取信号日之后第一条可用净值：严格晚于信号日，避免用周五当天净值回填周五信号。"""
    if not quote:
        return None
    d_sig = _as_date(signal_date)
    if not d_sig:
        return None
    for d, nav in quote.get("navs") or []:
        dd = _as_date(d)
        if dd and dd > d_sig and _num(nav, 0.0) > 0:
            return str(d), float(nav)
    return None


def holding_value(h: dict, quotes: dict | None) -> float | None:
    """持仓市值（元）。基金按份额×最新单位净值；缺净值返回 None。旧现金占位返回 amount。"""
    if is_cash_holding(h):
        return round(_num(h.get("amount"), 0.0), 2)
    code = str(h.get("code") or "")
    shares = _num(h.get("shares"), 0.0)
    q = (quotes or {}).get(code)
    _, nav = _latest_nav(q)
    if nav is None or nav <= 0:
        return 0.0 if abs(shares) < 1e-12 else None
    return round(shares * nav, 2)


def compute_allocation(state: dict, quotes: dict | None) -> dict:
    """按 7 个桶汇总持仓，给出权重、固定仓目标偏离与权益占比。"""
    holdings = state.get("holdings") or []
    bucket_amount = {b: 0.0 for b in BUCKETS}
    bucket_count = {b: 0 for b in BUCKETS}
    views: list[dict] = []
    missing: list[dict] = []
    for h in holdings:
        b = h.get("bucket") if h.get("bucket") in bucket_amount else "ammo_cash"
        val = holding_value(h, quotes)
        q = None if is_cash_holding(h) else (quotes or {}).get(str(h.get("code") or ""))
        nd, nav = _latest_nav(q)
        gid = BUCKET_TO_TOP_GROUP[b]
        hv = {
            "id": h.get("id"),
            "kind": "cash" if is_cash_holding(h) else "fund",
            "code": h.get("code") or "",
            "name": h.get("name") or h.get("code") or "未命名",
            "bucket": b,
            "bucket_label": BUCKET_LABELS.get(b, b),
            "child_label": TOP_CHILD_LABELS.get(b, BUCKET_LABELS.get(b, b)),
            "group": gid,
            "group_label": TOP_GROUP_BY_ID[gid]["label"],
            "index_code": h.get("index_code"),
            "shares": h.get("shares") if not is_cash_holding(h) else None,
            "amount": h.get("amount") if is_cash_holding(h) else None,
            "value": val,
            "nav": nav,
            "nav_date": nd,
            "note": h.get("note") or "",
        }
        views.append(hv)
        if val is None:
            missing.append({"id": h.get("id"), "name": hv["name"], "code": hv["code"]})
            continue
        bucket_amount[b] += val
        bucket_count[b] += 1

    total = sum(bucket_amount.values())
    for hv in views:
        hv["weight"] = (hv["value"] / total) if (hv["value"] is not None and total > 0) else None

    rows: list[dict] = []
    for b in BUCKETS:
        amt = bucket_amount[b]
        w = (amt / total) if total > 0 else 0.0
        role = BUCKET_ROLES[b]
        tw = FIXED_REBALANCE_WEIGHTS.get(b)
        if b == "bond":
            tw = BOND_FLOOR_WEIGHT
        row = {
            "bucket": b,
            "label": TOP_CHILD_LABELS.get(b, BUCKET_LABELS[b]),
            "bucket_label": BUCKET_LABELS[b],
            "child_label": TOP_CHILD_LABELS.get(b, BUCKET_LABELS[b]),
            "group": BUCKET_TO_TOP_GROUP[b],
            "group_label": TOP_GROUP_BY_ID[BUCKET_TO_TOP_GROUP[b]]["label"],
            "role": role,
            "amount": round(amt, 2),
            "weight": w,
            "count": bucket_count[b],
            "target_weight": tw,
            "target_amount": round(tw * total, 2) if tw is not None else None,
            "deviation_pp": ((w - tw) * 100.0) if (tw is not None and total > 0) else None,
            "diff_amount": round(amt - tw * total, 2) if (tw is not None and total > 0) else None,
        }
        rows.append(row)

    groups: list[dict] = []
    for gmeta in TOP_GROUPS:
        gid = gmeta["group"]
        by_bucket = {r["bucket"]: r for r in rows}
        children = [by_bucket[b] for b in gmeta["children"]]
        g_amt = sum(bucket_amount[b] for b in gmeta["children"])
        g_w = (g_amt / total) if total > 0 else 0.0
        g_tw = gmeta["target_weight"]
        is_reference = bool(gmeta.get("reference"))
        has_target = g_tw is not None and total > 0
        groups.append({
            "group": gid,
            "label": gmeta["label"],
            "role": gmeta["role"],
            "amount": round(g_amt, 2),
            "weight": g_w,
            "count": sum(bucket_count[b] for b in gmeta["children"]),
            "target_weight": g_tw,
            "target_amount": round(g_tw * total, 2) if has_target else None,
            "deviation_pp": ((g_w - g_tw) * 100.0) if has_target else None,
            "diff_amount": (round(g_amt - g_tw * total, 2) if has_target else None),
            "reference": is_reference,
            "children": children,
        })

    fixed_amt = sum(bucket_amount[b] for b in ("bond", "dividend", "fcf", "value100"))
    ammo_amount = sum(bucket_amount[b] for b in ("ammo_index", "ammo_active", "ammo_cash"))
    equity_amount = sum(bucket_amount[b] for b in ("dividend", "fcf", "value100", "ammo_index", "ammo_active"))
    defensive_amount = sum(bucket_amount[b] for b in ("bond", "ammo_cash"))
    ammo_row = {
        "bucket": "ammo",
        "label": "弹药合计",
        "role": "flex",
        "amount": round(ammo_amount, 2),
        "weight": (ammo_amount / total) if total > 0 else 0.0,
        "count": sum(bucket_count[b] for b in ("ammo_index", "ammo_active", "ammo_cash")),
        "target_weight": AMMO_REFERENCE_WEIGHT,
        "target_amount": None,
        "deviation_pp": ((ammo_amount / total - AMMO_REFERENCE_WEIGHT) * 100.0) if total > 0 else None,
        "diff_amount": None,
        "reference": True,
        "components": {
            "index": round(bucket_amount["ammo_index"], 2),
            "active": round(bucket_amount["ammo_active"], 2),
            "cash": round(bucket_amount["ammo_cash"], 2),
        },
    }
    bond_short = max(0.0, BOND_FLOOR_WEIGHT * total - bucket_amount["bond"])
    return {
        "total": round(total, 2),
        "holdings": views,
        "missing": missing,
        "rows": rows,
        "groups": groups,
        "ammo": ammo_row,
        "fixed_amount": round(fixed_amt, 2),
        "fixed_weight": (fixed_amt / total) if total > 0 else 0.0,
        "fixed_target_weight": FIXED_TOTAL_WEIGHT,
        "equity_amount": round(equity_amount, 2),
        "equity_weight": (equity_amount / total) if total > 0 else 0.0,
        "defensive_amount": round(defensive_amount, 2),
        "defensive_weight": (defensive_amount / total) if total > 0 else 0.0,
        "bond": {
            "amount": round(bucket_amount["bond"], 2),
            "weight": (bucket_amount["bond"] / total) if total > 0 else 0.0,
            "floor": BOND_FLOOR_WEIGHT,
            "deficit": round(bond_short, 2),
            "above_floor": bucket_amount["bond"] >= BOND_FLOOR_WEIGHT * total - 0.005 if total > 0 else False,
        },
    }


# --------------------------------------------------------------------------- 季度再平衡

def quarter_key(d: _dt.date | str) -> str:
    dd = _as_date(d)
    if not dd:
        return ""
    return f"{dd.year}Q{(dd.month - 1) // 3 + 1}"


def quarter_end(d: _dt.date | str) -> _dt.date | None:
    dd = _as_date(d)
    if not dd:
        return None
    month = ((dd.month - 1) // 3 + 1) * 3
    return dd.replace(month=month, day=calendar.monthrange(dd.year, month)[1])


def quarter_start(d: _dt.date | str) -> _dt.date | None:
    dd = _as_date(d)
    if not dd:
        return None
    month = ((dd.month - 1) // 3) * 3 + 1
    return dd.replace(month=month, day=1)


def rebalance_window(asof: str, today: _dt.date | str | None = None) -> dict:
    """季度再平衡提醒窗口：按今天判断（季末最后 14 天 / 新季前 10 天）。

    asof 只是数据基准日；不能用它给"今天还剩几天"做倒计时。
    """
    d = _as_date(today) if today is not None else _dt.date.today()
    if not d:
        d = _as_date(asof)
    if not d:
        return {"due": False, "quarter": None, "note": "无数据日期"}
    qend = quarter_end(d)
    if qend and 0 <= (qend - d).days <= 14:
        return {"due": True, "quarter": quarter_key(d), "days_to_end": (qend - d).days,
                "today": d.isoformat(),
                "window": f"季末窗口（距 {qend.isoformat()} 还有 {(qend - d).days} 天）"}
    prev_end = quarter_end(d.replace(day=1) - _dt.timedelta(days=1))
    if prev_end and 0 <= (d - prev_end).days <= 10:
        return {"due": True, "quarter": quarter_key(prev_end), "days_to_end": -(d - prev_end).days,
                "today": d.isoformat(),
                "window": f"新季窗口（{prev_end.isoformat()} 后第 {(d - prev_end).days} 天）"}
    nxt = qend.isoformat() if qend else "季末"
    return {"due": False, "quarter": None, "days_to_end": (qend - d).days if qend else None,
            "today": d.isoformat(),
            "window": f"当前不在再平衡窗口（本季季末 {nxt}）"}


def rebalance_plan(state: dict, allocation: dict, quotes: dict | None = None) -> dict:
    """季度再平衡调仓参考。

    - 红利低波 20% / 自由现金流 5% / 国证价值100 5%：调回目标（超配卖、低配买）。
    - 债券底仓 10%：只保下限，只补不卖。
    - 弹药：不参与平衡；弹药·债券基金 是买入资金来源，固定仓卖出款也回到弹药债券基金。
    """
    total = _num(allocation.get("total"), 0.0)
    result = {
        "total": round(total, 2),
        "rows": [],
        "sells": [],
        "buys": [],
        "cash_available": 0.0,
        "funding_total": 0.0,
        "sells_total": 0.0,
        "buys_total": 0.0,
        "unfunded_total": 0.0,
        "cash_remaining": 0.0,
        "targets": {},
        "note": "红利低波/自由现金流/国证价值100 季度调回目标；债券底仓只补不卖；弹药不参与平衡。",
    }
    if total <= 0:
        return result
    amounts = {r["bucket"]: _num(r.get("amount"), 0.0) for r in allocation.get("rows") or []}
    holdings_by_bucket: dict[str, list] = {b: [] for b in BUCKETS}
    for h in state.get("holdings") or []:
        b = h.get("bucket")
        if b in holdings_by_bucket:
            holdings_by_bucket[b].append(h)

    targets = {}
    for b in ("bond", "dividend", "fcf", "value100"):
        w = BOND_FLOOR_WEIGHT if b == "bond" else FIXED_REBALANCE_WEIGHTS[b]
        targets[b] = round(w * total, 2)
    result["targets"] = targets

    sells = []
    for b in ("dividend", "fcf", "value100"):
        diff = amounts[b] - targets[b]
        if diff > EPS:
            sells.append({"side": "sell", "bucket": b, "label": BUCKET_LABELS[b],
                          "amount": round(diff, 2), "holding_ids": [h["id"] for h in holdings_by_bucket[b]],
                          "reason": f"高于目标 {FIXED_REBALANCE_WEIGHTS[b] * 100:.0f}%，调回目标"})
    sells_total = sum(x["amount"] for x in sells)

    needs = []
    bond_short = max(0.0, BOND_FLOOR_WEIGHT * total - amounts["bond"])
    if bond_short > EPS:
        needs.append({"side": "buy", "bucket": "bond", "label": BUCKET_LABELS["bond"],
                      "need": round(bond_short, 2), "holding_ids": [h["id"] for h in holdings_by_bucket["bond"]],
                      "reason": "债券底仓低于 10% 下限，只补不卖"})
    for b in ("dividend", "fcf", "value100"):
        short = targets[b] - amounts[b]
        if short > EPS:
            needs.append({"side": "buy", "bucket": b, "label": BUCKET_LABELS[b],
                          "need": round(short, 2), "holding_ids": [h["id"] for h in holdings_by_bucket[b]],
                          "reason": f"低于目标 {FIXED_REBALANCE_WEIGHTS[b] * 100:.0f}%，补回目标"})

    cash_available = amounts.get("ammo_cash", 0.0)
    funding = cash_available + sells_total
    available = funding
    buys = []
    for n in needs:
        paid = min(n["need"], max(0.0, available))
        available -= paid
        unfilled = round(n["need"] - paid, 2)
        buys.append({
            "side": "buy", "bucket": n["bucket"], "label": n["label"],
            "amount": round(paid, 2), "unfilled": unfilled,
            "holding_ids": n["holding_ids"], "reason": n["reason"],
            "funded": paid > 0,
        })
    buys_total = sum(x["amount"] for x in buys)
    result.update({
        "sells": sells,
        "buys": buys,
        "rows": sells + buys,
        "cash_available": round(cash_available, 2),
        "funding_total": round(funding, 2),
        "sells_total": round(sells_total, 2),
        "buys_total": round(buys_total, 2),
        "unfunded_total": round(sum(x["unfilled"] for x in buys), 2),
        "cash_remaining": round(funding - buys_total, 2),
    })
    return result


# --------------------------------------------------------------------------- 自动分类 / 指数匹配

_FUND_INDEX_PREFIXES = (
    "中证全指", "中证800", "中证500", "中证1000", "中证2000", "中证A500", "中证A50", "中证A800",
    "中证100", "中证", "国证", "上证", "深证", "沪深", "沪港深", "恒生", "创业板", "科创50",
    "科创100", "科创板", "北证50", "北证",
)
_BOND_NAME_WORDS = ("债券", "纯债", "利率债", "信用债", "中短债", "政金债", "可转债")
_CASH_NAME_WORDS = ("货币", "现金", "同业存单")


def _index_core_name(name: str) -> str:
    """去掉指数名里的常见编制前缀，供「基金名含指数核心词」的兜底匹配。"""
    nm = re.sub(r"\s+", "", str(name or ""))
    for p in _FUND_INDEX_PREFIXES:
        if nm.startswith(p) and len(nm) > len(p):
            nm = nm[len(p):]
            break
    if nm and not re.fullmatch(r"[A-Za-z]?\d+", nm):
        return nm
    return ""


def _match_index(code: str, name: str, indices: dict) -> tuple[dict | None, str]:
    """先用指数估值数据里的候选基金代码直接匹配，再用基金名包含指数名/核心词匹配。"""
    norm = re.sub(r"\s+", "", str(name or ""))
    for idx in indices.values():
        for f in idx.get("funds") or []:
            if str(f.get("code") or "") == str(code or ""):
                return idx, "candidate"
    if not norm:
        return None, ""
    cands: list[tuple[int, dict]] = []
    for idx in indices.values():
        full = re.sub(r"\s+", "", str(idx.get("name") or ""))
        if len(full) < 2:
            continue
        score = 0
        if full in norm:
            score = 1000 + len(full)
        else:
            core = _index_core_name(full)
            if core and len(core) >= 2 and core in norm:
                score = len(core)
        if score:
            cands.append((score, idx))
    cands.sort(key=lambda t: (-t[0], str(t[1].get("code") or "")))
    if not cands:
        return None, ""
    if len(cands) > 1 and cands[0][0] == cands[1][0]:
        return None, "ambiguous"
    return cands[0][1], "name"


def classify_fund(code: str, name: str, fund_type: str, market: dict | None) -> dict:
    """按基金名和基金类型推断分类；指数型基金再按名称/候选清单匹配跟踪指数。

    返回 bucket / index_code / fund_type / reason。识别结果只作表单预填，用户可手动改。
    """
    name = str(name or "").strip()
    ft = str(fund_type or "").strip()
    nm = re.sub(r"\s+", "", name)
    matched: dict | None = None
    via = ""
    if nm:
        matched, via = _match_index(code, name, (market or {}).get("indices") or {})

    if "自由现金流" in nm:
        bucket, why = "fcf", "名称含「自由现金流」→ 自由现金流底仓"
    elif "红利低波" in nm:
        bucket, why = "dividend", "名称含「红利低波」→ 红利低波底仓"
    elif "价值100" in nm:
        bucket, why = "value100", "名称含「价值100」→ 国证价值100底仓"
    elif ft:
        if ft.startswith("货币型"):
            bucket, why = "ammo_cash", f"基金类型「{ft}」→ 弹药·债券基金"
        elif ft.startswith("债券型") or ft == "指数型-固收":
            bucket, why = "bond", f"基金类型「{ft}」→ 债券底仓"
        elif ft.startswith("指数型"):
            bucket, why = "ammo_index", f"基金类型「{ft}」→ 弹药·已投指数"
        else:
            bucket, why = "ammo_active", f"基金类型「{ft}」→ 弹药·主动权益"
    elif any(w in nm for w in _BOND_NAME_WORDS):
        bucket, why = "bond", "名称含债券关键词 → 债券底仓（无类型信息）"
    elif any(w in nm for w in _CASH_NAME_WORDS):
        bucket, why = "ammo_cash", "名称含货币/现金关键词 → 弹药·债券基金（无类型信息）"
    elif any(w in nm.upper() for w in ("指数", "ETF", "联接")):
        bucket, why = "ammo_index", "名称含指数/ETF关键词 → 弹药·已投指数（无类型信息）"
    else:
        bucket, why = "ammo_active", "无类型信息，默认归入弹药·主动权益，请手动确认"

    index_code = None
    index_name = None
    if bucket == "ammo_index":
        if matched:
            index_code = matched.get("code")
            index_name = matched.get("name") or index_code
            why += f"；匹配指数「{index_name}」（{'候选基金清单' if via == 'candidate' else '名称匹配'}）"
        elif via == "ambiguous":
            why += "；指数名匹配到多个候选，请手动选择跟踪指数"
        else:
            why += "；指数库未匹配到，请手动选择跟踪指数"
    return {
        "fund_type": ft,
        "bucket": bucket,
        "bucket_label": BUCKET_LABELS.get(bucket, bucket),
        "child_label": TOP_CHILD_LABELS.get(bucket, BUCKET_LABELS.get(bucket, bucket)),
        "index_code": index_code,
        "index_name": index_name,
        "matched_by": via if bucket == "ammo_index" and matched else "",
        "reason": why,
    }


# --------------------------------------------------------------------------- 交易变更

def _apply_changes(state: dict, changes: list[dict]) -> None:
    hmap = {h.get("id"): h for h in state.get("holdings") or []}
    for ch in changes:
        h = hmap.get(ch.get("holding_id"))
        if h is None:
            continue
        if "amount_delta" in ch and ch["amount_delta"] is not None:
            v = round(_num(h.get("amount"), 0.0) + _num(ch["amount_delta"]), 2)
            h["amount"] = 0.0 if -0.005 < v < 0 else v
        if "shares_delta" in ch and ch["shares_delta"] is not None:
            v = round(_num(h.get("shares"), 0.0) + _num(ch["shares_delta"]), 6)
            h["shares"] = 0.0 if -0.00001 < v < 0 else v


def _bucket_amount(state: dict, quotes: dict | None, bucket: str) -> float:
    total = 0.0
    for h in state.get("holdings") or []:
        if h.get("bucket") != bucket:
            continue
        v = holding_value(h, quotes)
        if v is not None:
            total += v
    return total


def _plan_ammo_deduction(state: dict, quotes: dict | None, amount: float, preferred_id: str | None) -> list[dict]:
    """从弹药·债券基金持仓里按金额扣款（优先指定持仓，不足按市值比例分摊其余）。"""
    holdings = [h for h in (state.get("holdings") or []) if h.get("bucket") == "ammo_cash"]
    vals: dict[str, float] = {}
    for h in holdings:
        v = holding_value(h, quotes)
        if v is None or v <= 0:
            continue
        if not is_cash_holding(h):
            _, nav = _latest_nav((quotes or {}).get(str(h.get("code") or "")))
            if nav is None or nav <= 0:
                continue
        vals[h["id"]] = v
    if not vals or amount <= 0:
        return []
    takes: dict[str, float] = {hid: 0.0 for hid in vals}
    remaining = amount
    if preferred_id and preferred_id in vals:
        take = min(vals[preferred_id], remaining)
        takes[preferred_id] += take
        remaining -= take
    if remaining > 1e-9:
        pool = [hid for hid in vals if hid != preferred_id] if (preferred_id in vals) else list(vals)
        pool_total = sum(vals[hid] for hid in pool)
        if pool_total > 0:
            for hid in pool:
                takes[hid] += remaining * vals[hid] / pool_total
    # 按金额四舍五入，最后一笔补差（不改动超过可用值）
    changes: list[dict] = []
    hmap = {h["id"]: h for h in holdings}
    for hid, take in takes.items():
        if take <= 1e-9:
            continue
        h = hmap[hid]
        if is_cash_holding(h):
            changes.append({"holding_id": hid, "amount_delta": -round(take, 2), "kind": "cash"})
        else:
            code = str(h.get("code") or "")
            _, nav = _latest_nav((quotes or {}).get(code))
            if nav is None or nav <= 0:
                continue
            changes.append({
                "holding_id": hid,
                "shares_delta": -round(take / nav, 6),
                "amount": round(take, 2),
                "code": code,
                "kind": "fund",
            })
    return changes


# --------------------------------------------------------------------------- 每周信号 / 自动定投 / 卖出计划

def _buy_trigger_or_sell_trigger_updates(state: dict, market: dict, quotes: dict | None, events: list[str]) -> None:
    """每次同步：p≤20 清空卖出计划；p≥80 首次建立卖出计划（基数=该指数当前市值）。"""
    asof = market.get("asof") or ""
    indices = market.get("indices") or {}
    sell_plans = state.setdefault("sell_plans", {})
    holdings = state.get("holdings") or []

    by_index: dict[str, list[dict]] = {}
    for h in holdings:
        if h.get("bucket") == "ammo_index" and h.get("index_code"):
            by_index.setdefault(str(h["index_code"]), []).append(h)

    for code, hs in by_index.items():
        idx = indices.get(code)
        if not idx:
            continue
        p = idx.get("comp_pct")
        if p is None or not is_fresh(idx, asof):
            continue
        pv = _num(p)
        if pv <= 20.0:
            if code in sell_plans:
                old = sell_plans.pop(code)
                if int(old.get("left", 0)) > 0:
                    events.append(f"{idx.get('name', code)} 触发买入档（p={pv:.1f}），卖出计划清零")
            continue
        if pv >= SELL_TRIGGER:
            if code not in sell_plans:
                vals = [holding_value(h, quotes) for h in hs]
                if any(v is None for v in vals) or not vals:
                    continue
                basis = sum(vals)  # type: ignore[arg-type]
                if basis <= 0:
                    continue
                sell_plans[code] = {
                    "index_code": code,
                    "basis": round(basis, 2),
                    "left": SELL_WEEKS,
                    "started": asof,
                    "started_at": now_iso(),
                    "done_at": None,
                    "note": "首次 p≥80：记该指数当前市值 S 为基数，之后每周卖 S/6，共 6 周",
                }
                events.append(
                    f"{idx.get('name', code)} 首次进入高估（p={pv:.1f}≥80）：记该指数市值 {basis:.2f} 元为基数，"
                    f"未来 6 周每周参考卖出 {basis / SELL_WEEKS:.2f} 元"
                )


def process_week(state: dict, market: dict, quotes: dict | None = None,
                 today: _dt.date | str | None = None) -> tuple[dict, list[str]]:
    """同步一周数据时调用：更新卖出计划状态 + 定投计划自动加仓（每周只记一次，可撤销）。

    幂等：同一数据基准日（market['asof']）下已处理过的计划不会重复记账。
    today：自定义日历周期（每日/每周几/每月几号）用的运行日；不传时退回数据周 asof（兼容旧测试/脚本）。
    旧 SQ40 按数据周的逻辑仍只看 asof。
    """
    events: list[str] = []
    if not market or not market.get("asof"):
        return state, events
    asof = market["asof"]
    run_date = _as_date(today) or _as_date(asof)
    indices = market.get("indices") or {}
    state.setdefault("holdings", [])
    state.setdefault("plans", [])
    state.setdefault("sell_plans", {})
    state.setdefault("processed", {})
    state.setdefault("trades", [])
    state.setdefault("settings", default_settings())
    settings = state["settings"]
    settings.setdefault("a0_mode", "auto")
    if settings.get("dca_mode") not in ("classic", "sq40"):
        settings["dca_mode"] = "sq40"   # 缺失/旧值：落盘为默认 SQ40

    _buy_trigger_or_sell_trigger_updates(state, market, quotes, events)

    hmap = {h["id"]: h for h in state["holdings"]}
    # 本周 U 以本季锁定的 A0 计（同一季内各计划同基数；买入后不复算造成顺序依赖）。
    # A0 每季首个处理的周按同步开始时总资产锁定；同季净值/买卖变化不改基数。
    mode = dca_mode(settings)
    sq40_n = None
    sq40_base = None
    total_before = _num(compute_allocation(state, quotes).get("total"), 0.0)
    state.setdefault("a0_lock", {})
    lock = {"quarter": "", "a0": 0.0, "locked": False}
    if mode == "sq40" or a0_mode(settings) == "auto":
        lock = _ensure_a0_lock(state, asof, total_before)
    if a0_mode(settings) == "auto":
        settings["initial_asset"] = round(_num(lock.get("a0"), 0.0), 2)
    trade_a0 = _num(lock.get("a0"), 0.0) if lock.get("locked") else 0.0
    if mode == "sq40":
        # SQ40：本月首个处理的周锁定 N（月中进出不立刻改基数）；A0 用当季锁定值。
        snap = _sq40_snapshot(state, asof)
        state["sq40"] = {"month": snap["month"], "n": snap["n"], "n_raw": snap["n_raw"]}
        sq40_n = snap["n"]
        _, sq40_base, unit = _sq40_unit(trade_a0, sq40_n)
    else:
        if a0_mode(settings) == "auto":
            unit = unit_amount(settings, total=trade_a0)
        else:
            unit = unit_amount(settings, total=None)
            trade_a0 = _num(unit_info(settings, total=None).get("a0"), 0.0)
    processed = state["processed"]

    plan_list = list(state["plans"])
    if mode == "sq40":
        # SQ40 推荐口径：弹药有限时按当周 p 升序买（classic 保持原顺序不动）。
        def _sq40_sort_key(item):
            pos, pl = item
            ix = indices.get(str(pl.get("index_code") or ""))
            val = ix.get("comp_pct") if ix else None
            if val is None or not is_fresh(ix, asof):
                return (2, 999.0, pos)
            return (0, _num(val), pos)
        plan_list = [pl for _, pl in sorted(enumerate(plan_list), key=_sq40_sort_key)]

    for plan in plan_list:
        if not plan.get("active", True):
            continue
        pid = str(plan.get("id") or "")
        if not pid:
            continue
        hid = plan.get("holding_id")
        h = hmap.get(hid)
        if h is None:
            continue
        code = str(plan.get("index_code") or h.get("index_code") or "")
        idx = indices.get(code)
        if _plan_is_custom(plan):
            # 自定义计划：档位/基数/参考金额只展示，实际按用户设置的周期和固定金额自动记账。
            if not _custom_configured(plan):
                continue
            p_proc = processed.setdefault(pid, {})
            occ = _custom_occurrence(plan, run_date)
            if occ is None:
                continue
            period_key = occ.isoformat()
            if period_key in p_proc:
                continue
            if not _custom_due(plan, run_date, p_proc):
                continue
            freq = _custom_freq(plan)
            freq_label = _custom_schedule_label(plan)
            requested_amount = _custom_amount(plan)
            amount = requested_amount
            source = plan.get("source") if plan.get("source") in ("ammo", "external") else "external"
            idx_name = (idx or {}).get("name") or h.get("name") or code
            p_ref = idx.get("comp_pct") if idx and is_fresh(idx, asof) else None
            pv_ref = _num(p_ref) if p_ref is not None else None
            k_ref = buy_tier(pv_ref) if pv_ref is not None else 0
            partial = False
            ammo_changes: list[dict] = []
            if source == "ammo":
                cash_total = _bucket_amount(state, quotes, "ammo_cash")
                if cash_total <= 0:
                    p_proc[period_key] = {
                        "action": "skipped_no_ammo", "custom": True, "k": k_ref,
                        "p": round(pv_ref, 2) if pv_ref is not None else None,
                        "raw": requested_amount, "custom_amount": requested_amount,
                        "custom_freq": freq, "schedule_date": period_key,
                        "amount": round(requested_amount, 2), "at": now_iso(),
                    }
                    events.append(f"{h.get('name', hid)} 自定义定投：弹药·债券基金不足，本期（{period_key}）未自动买入")
                    continue
                if amount > cash_total + 1e-9:
                    amount = round(cash_total, 2)
                    partial = True
                ammo_changes = _plan_ammo_deduction(state, quotes, amount, plan.get("ammo_holding_id"))
                if not ammo_changes:
                    p_proc[period_key] = {
                        "action": "skipped_no_ammo", "custom": True, "k": k_ref,
                        "p": round(pv_ref, 2) if pv_ref is not None else None,
                        "raw": requested_amount, "custom_amount": requested_amount,
                        "custom_freq": freq, "schedule_date": period_key,
                        "amount": round(requested_amount, 2), "at": now_iso(),
                    }
                    events.append(f"{h.get('name', hid)} 自定义定投：没有可扣款的弹药·债券基金持仓，本期（{period_key}）未自动买入")
                    continue
            # 自定义计划按「定投日当天（节假日顺延到下一净值日）」成交；SQ40 仍按信号日下一净值日。
            exec_ref = (occ - _dt.timedelta(days=1)).isoformat()
            exec_pair = get_exec_nav((quotes or {}).get(str(h.get("code") or "")), exec_ref)
            if exec_pair is None:
                continue  # 等这一期第一条净值公布后再记账；重新同步仍可处理同一期
            nav_date, nav = exec_pair
            shares_buy = amount / nav
            changes: list[dict] = [{
                "holding_id": hid, "shares_delta": round(shares_buy, 6),
                "amount": round(amount, 2), "code": h.get("code"), "kind": "fund",
            }]
            if source == "ammo":
                changes += ammo_changes
            _apply_changes(state, changes)
            tid = new_id("t")
            trade = {
                "id": tid,
                "at": now_iso(),
                "date": nav_date,
                "kind": "dca_custom",
                "amount": round(amount, 2),
                "nav": nav,
                "nav_date": nav_date,
                "description": f"自定义定投 · {idx_name} · {freq_label}",
                "changes": changes,
                "meta": {
                    "plan_id": pid,
                    "week": asof,
                    "schedule_date": period_key,
                    "index_code": code,
                    "exec_mode": "custom",
                    "custom_freq": freq,
                    "custom_amount": round(requested_amount, 2),
                    "k": k_ref,
                    "p": round(pv_ref, 2) if pv_ref is not None else None,
                    "source": source,
                    "raw_amount": requested_amount,
                    "rounded_amount": requested_amount,
                    "partial": partial,
                    "dca_mode": mode,
                    "sq40_n": sq40_n,
                    "a0": round(trade_a0, 2),
                    "a0_quarter": lock.get("quarter") or "",
                    "a0_locked": bool(lock.get("locked")),
                    "base_monthly": round(sq40_base, 2) if sq40_base is not None else None,
                    "unit": round(unit, 4),
                    "fund_code": h.get("code"),
                    "fund_name": h.get("name"),
                },
                "reverted": False,
                "reverted_at": None,
            }
            state["trades"].append(trade)
            p_proc[period_key] = {
                "action": "bought",
                "custom": True,
                "custom_freq": freq,
                "schedule_date": period_key,
                "custom_amount": round(requested_amount, 2),
                "k": k_ref,
                "p": round(pv_ref, 2) if pv_ref is not None else None,
                "raw": requested_amount,
                "amount": round(amount, 2),
                "trade_id": tid,
                "nav_date": nav_date,
                "partial": partial,
                "at": now_iso(),
            }
            part_txt = "（弹药不足，按可用金额部分买入）" if partial else ""
            src_txt = "弹药·债券基金" if source == "ammo" else "外部资金"
            events.append(
                f"自定义定投记账：{h.get('name', hid)} 买入 {amount:.2f} 元（{freq_label}，定投日 {period_key}，"
                f"源：{src_txt}）@净值 {nav_date} {nav:.4f}{part_txt}"
            )
            continue
        if not idx:
            continue
        p = idx.get("comp_pct")
        if p is None or not is_fresh(idx, asof):
            continue  # 无数据/过期：不出信号、不标记已处理（数据恢复后还能处理）
        pv = _num(p)
        p_proc = processed.setdefault(pid, {})
        if asof in p_proc:
            continue
        d_start = _as_date(plan.get("start_asof"))
        d_asof = _as_date(asof)
        if d_start and d_asof and d_asof <= d_start:
            continue  # 新计划从下一数据周开始生效，不追溯创建当周信号
        k = buy_tier(pv)
        idx_name = idx.get("name") or code
        if k == 0:
            p_proc[asof] = {"action": "none", "k": 0, "p": round(pv, 2), "at": now_iso()}
            # 不写入 events：未到买入档是常态，避免噪声
            continue
        if unit <= 0:
            continue  # 未设置 A0/U：页面会提示，不标记已处理
        amt_info = dca_amount(k, unit)
        amount = float(amt_info["amount"])
        if amount <= 0:
            p_proc[asof] = {"action": "rounded_zero", "k": k, "p": round(pv, 2),
                            "raw": amt_info["raw"], "at": now_iso()}
            continue
        source = plan.get("source") if plan.get("source") in ("ammo", "external") else "external"
        partial = False
        ammo_changes: list[dict] = []
        if source == "ammo":
            cash_total = _bucket_amount(state, quotes, "ammo_cash")
            if cash_total <= 0:
                p_proc[asof] = {"action": "skipped_no_ammo", "k": k, "p": round(pv, 2),
                                "raw": amt_info["raw"], "amount": round(amount, 2), "at": now_iso()}
                events.append(f"{h.get('name', hid)} 定投计划：弹药·债券基金 不足，本周（{asof}）未自动买入")
                continue
            if amount > cash_total + 1e-9:
                amount = round(cash_total, 2)
                partial = True
            ammo_changes = _plan_ammo_deduction(state, quotes, amount, plan.get("ammo_holding_id"))
            if not ammo_changes:
                p_proc[asof] = {"action": "skipped_no_ammo", "k": k, "p": round(pv, 2),
                                "raw": amt_info["raw"], "amount": round(amount, 2), "at": now_iso()}
                events.append(f"{h.get('name', hid)} 定投计划：没有可扣款的弹药·债券基金持仓，本周未自动买入")
                continue
        exec_pair = get_exec_nav((quotes or {}).get(str(h.get("code") or "")), asof)
        if exec_pair is None:
            continue  # 等信号日之后的第一条净值公布后再记账；下周/重新同步仍可处理
        nav_date, nav = exec_pair
        shares_buy = amount / nav
        changes: list[dict] = [{
            "holding_id": hid, "shares_delta": round(shares_buy, 6),
            "amount": round(amount, 2), "code": h.get("code"), "kind": "fund",
        }]
        if source == "ammo":
            changes += ammo_changes
        _apply_changes(state, changes)
        tid = new_id("t")
        trade = {
            "id": tid,
            "at": now_iso(),
            "date": nav_date,
            "kind": "dca_auto",
            "amount": round(amount, 2),
            "nav": nav,
            "nav_date": nav_date,
            "description": f"自动定投 · {idx_name} · {k}份",
            "changes": changes,
            "meta": {
                "plan_id": pid,
                "week": asof,
                "index_code": code,
                "k": k,
                "p": round(pv, 2),
                "source": source,
                "raw_amount": amt_info["raw"],
                "rounded_amount": amt_info["amount"],
                "partial": partial,
                "dca_mode": mode,
                "sq40_n": sq40_n,
                "a0": round(trade_a0, 2),
                "a0_quarter": lock.get("quarter") or "",
                "a0_locked": bool(lock.get("locked")),
                "base_monthly": round(sq40_base, 2) if sq40_base is not None else None,
                "unit": round(unit, 4),
                "fund_code": h.get("code"),
                "fund_name": h.get("name"),
            },
            "reverted": False,
            "reverted_at": None,
        }
        state["trades"].append(trade)
        p_proc[asof] = {
            "action": "bought",
            "k": k,
            "p": round(pv, 2),
            "raw": amt_info["raw"],
            "amount": round(amount, 2),
            "trade_id": tid,
            "nav_date": nav_date,
            "partial": partial,
            "at": now_iso(),
        }
        part_txt = "（弹药不足，按可用金额部分买入）" if partial else ""
        src_txt = "弹药·债券基金" if source == "ammo" else "外部资金"
        events.append(
            f"自动定投记账：{h.get('name', hid)} 买入 {amount:.2f} 元（{idx_name} p={pv:.1f}，{k}份，"
            f"源：{src_txt}）@净值 {nav_date} {nav:.4f}{part_txt}"
        )

    if events:
        state["last_events"] = {"at": now_iso(), "asof": asof, "items": events}
    # auto A0 = 当季锁定总资产（上面已写入 settings.initial_asset 作为兼容展示）；
    # 不再在同步结束后用最新总资产覆盖，fixed 模式不动 initial_asset。
    return state, events


def _sell_destination(state: dict, quotes: dict | None) -> tuple[dict | None, float | None]:
    """卖出回款入账的「弹药·债券基金」持仓：优先设置指定，其次第一只有可用净值的 ammo_cash 持仓。

    没有弹药债券基金时返回 (None, None)——本模块没有独立现金仓，不再自动新建现金占位；
    旧状态里遗留的现金占位持仓仍可接收回款。
    """
    holdings = state.get("holdings") or []
    cash_hs = [h for h in holdings if h.get("bucket") == "ammo_cash"]
    sid = (state.get("settings") or {}).get("sell_proceeds_holding_id")
    ordered = sorted(cash_hs, key=lambda h: (0 if h.get("id") == sid else 1))
    for h in ordered:
        if is_cash_holding(h):
            return h, None
        _, nav = _latest_nav((quotes or {}).get(str(h.get("code") or "")))
        if nav is not None and nav > 0:
            return h, nav
    return None, None


def confirm_sell(state: dict, market: dict, quotes: dict | None, index_code: str) -> tuple[dict, dict | None, str | None]:
    """记录本周执行一次高估卖出（S/6）：按该指数下各持仓当前市值比例卖出，回款入弹药·债券基金。"""
    idx = (market.get("indices") or {}).get(index_code)
    if not idx:
        return state, None, "找不到该指数的估值数据"
    p = idx.get("comp_pct")
    asof = market.get("asof") or ""
    if p is None or not is_fresh(idx, asof):
        return state, None, "估值数据缺失或过期，不能记录卖出"
    if _num(p) < SELL_TRIGGER:
        return state, None, f"当前分位 {_num(p):.1f} 低于 80，卖出已暂停，不记录"
    sp = (state.get("sell_plans") or {}).get(index_code)
    if not sp or int(sp.get("left", 0)) <= 0:
        return state, None, "当前没有进行中的卖出计划（或已卖完 6 周）"
    hs = [h for h in state.get("holdings") or [] if h.get("bucket") == "ammo_index" and h.get("index_code") == index_code]
    rows = []
    for h in hs:
        q = (quotes or {}).get(str(h.get("code") or ""))
        nd, nav = _latest_nav(q)
        sh = _num(h.get("shares"), 0.0)
        if nav is None or nav <= 0:
            if sh > 1e-12:
                return state, None, f"{h.get('name') or h.get('code')} 缺少最新净值，不能记录卖出"
            continue
        val = sh * nav
        if val <= 0:
            continue
        rows.append((h, nav, nd, val))
    total_val = sum(r[3] for r in rows)
    if total_val <= 0:
        return state, None, "该指数下没有可卖出的持仓"
    slice_amt = round(min(_num(sp.get("basis"), 0.0) / SELL_WEEKS, total_val), 2)
    if slice_amt <= 0:
        return state, None, "卖出基数无效，无法计算本周卖出额"

    changes: list[dict] = []
    details = []
    for h, nav, nd, val in rows:
        part = slice_amt * val / total_val
        sd = -round(part / nav, 6)
        changes.append({"holding_id": h["id"], "shares_delta": sd, "amount": round(part, 2),
                        "code": h.get("code"), "kind": "fund"})
        details.append({"holding_id": h["id"], "code": h.get("code"), "name": h.get("name"),
                        "amount": round(part, 2), "shares_delta": sd, "nav": nav, "nav_date": nd})
    dest, dest_nav = _sell_destination(state, quotes)
    if dest is None:
        return state, None, ("还没有可接收卖出回款的「弹药·债券基金」持仓：请先添加一只场外债券基金"
                             "（份额可填 0，等回款自动按净值折算），再记录卖出。")
    if is_cash_holding(dest):
        changes.append({"holding_id": dest["id"], "amount_delta": round(slice_amt, 2), "kind": "cash"})
        dest_desc = dest.get("name")
    else:
        if dest_nav is None or dest_nav <= 0:
            return state, None, "回款目标持仓缺少净值"
        changes.append({"holding_id": dest["id"], "shares_delta": round(slice_amt / dest_nav, 6),
                        "amount": round(slice_amt, 2), "code": dest.get("code"), "kind": "fund"})
        dest_desc = f"{dest.get('name')}（按净值 {dest_nav:.4f} 折算份额）"
    _apply_changes(state, changes)
    sp["left"] = int(sp.get("left", 0)) - 1
    sp["last_sell"] = {"at": now_iso(), "asof": asof, "amount": round(slice_amt, 2),
                       "week_no": SELL_WEEKS - int(sp["left"])}
    if sp["left"] <= 0:
        sp["done_at"] = now_iso()
    tid = new_id("t")
    week_no = SELL_WEEKS - int(sp["left"])  # 1..6
    trade = {
        "id": tid,
        "at": now_iso(),
        "date": max([d for _, _, d, _ in rows if d] or [asof]),
        "kind": "sell_confirm",
        "amount": round(slice_amt, 2),
        "nav": None,
        "nav_date": None,
        "description": f"高估卖出 · {idx.get('name', index_code)} · 第 {week_no}/{SELL_WEEKS} 周",
        "details": details,
        "changes": changes,
        "meta": {
            "index_code": index_code,
            "index_name": idx.get("name") or index_code,
            "week": asof,
            "week_no": week_no,
            "slice": round(slice_amt, 2),
            "basis": sp.get("basis"),
            "p": round(_num(p), 2),
            "proceeds_to": dest_desc,
        },
        "reverted": False,
        "reverted_at": None,
    }
    state["trades"].append(trade)
    return state, trade, None


def undo_trade(state: dict, trade_id: str) -> tuple[dict, dict | None, str | None]:
    """撤销一笔交易（自动定投或高估卖出确认）：反向变更持仓；已处理周不回滚，不会再次自动买入。"""
    trades = state.get("trades") or []
    trade = next((t for t in trades if t.get("id") == trade_id), None)
    if trade is None:
        return state, None, "找不到该交易记录"
    if trade.get("reverted"):
        return state, None, "该交易已撤销"
    inverse = []
    for ch in trade.get("changes") or []:
        inv = {"holding_id": ch.get("holding_id")}
        if "shares_delta" in ch:
            inv["shares_delta"] = -_num(ch.get("shares_delta"), 0.0)
        if "amount_delta" in ch:
            inv["amount_delta"] = -_num(ch.get("amount_delta"), 0.0)
        inverse.append(inv)
    _apply_changes(state, inverse)
    meta = trade.get("meta") or {}
    idx_code = meta.get("index_code")
    if trade.get("kind") == "sell_confirm" and idx_code:
        sp = (state.get("sell_plans") or {}).get(idx_code)
        if sp and int(sp.get("left", 0)) < SELL_WEEKS:
            sp["left"] = int(sp.get("left", 0)) + 1
            sp["done_at"] = None
    trade["reverted"] = True
    trade["reverted_at"] = now_iso()
    return state, trade, None


# --------------------------------------------------------------------------- 汇总视图

def _signal_for_index(state: dict, market: dict, quotes: dict | None, code: str,
                      unit: float, alloc_views: list[dict]) -> dict:
    idx = (market.get("indices") or {}).get(code)
    asof = market.get("asof") or ""
    hs = [h for h in state.get("holdings") or [] if h.get("bucket") == "ammo_index" and h.get("index_code") == code]
    held = []
    for h in hs:
        hv = next((v for v in alloc_views if v.get("id") == h.get("id")), None)
        if hv is None:
            v = holding_value(h, quotes)
            hv = {"id": h.get("id"), "name": h.get("name"), "code": h.get("code"), "value": v,
                  "shares": h.get("shares"), "nav": None, "nav_date": None}
        held.append({"holding_id": hv.get("id"), "name": hv.get("name"), "code": hv.get("code"),
                     "value": hv.get("value"), "shares": hv.get("shares"),
                     "nav": hv.get("nav"), "nav_date": hv.get("nav_date")})
    group_value = sum((x["value"] for x in held if x["value"] is not None), 0.0)
    out = {
        "index_code": code,
        "index_name": (idx or {}).get("name") or code,
        "type": (idx or {}).get("type") or "",
        "valuation_date": (idx or {}).get("valuation_date") or "",
        "comp_pct": (idx or {}).get("comp_pct"),
        "fresh": is_fresh(idx, asof) if idx else False,
        "group_value": round(group_value, 2),
        "holdings": held,
        "status": "no_data",
        "status_label": "无数据",
        "message": "估值数据缺失或过期，本周不出信号。",
        "k": 0,
        "raw_amount": 0.0,
        "amount": 0.0,
        "has_plan": any(p.get("active", True) and p.get("index_code") == code for p in state.get("plans") or []),
    }
    if not idx:
        return out
    p = idx.get("comp_pct")
    if p is None:
        out["message"] = "该指数没有 10 年综合估值分位，本周不出信号。"
        return out
    pv = _num(p)
    if not is_fresh(idx, asof):
        out["status"] = "stale"
        out["status_label"] = "数据过期"
        out["message"] = f"估值日期 {idx.get('valuation_date') or '—'} 已超过 {MAX_STALE_DAYS} 天，本周不出信号。"
        return out
    # 只有低估买入档需要金额换算；p>20 的持有/高估卖出不依赖 U。
    if unit <= 0 and pv <= 20.0:
        k = buy_tier(pv)
        if dca_mode(state.get("settings")) == "sq40":
            tail = "补全后下次同步会自动记账。" if out["has_plan"] else "补全后每份金额会自动算出。"
            out.update({
                "status": "wait_unit", "status_label": "待算每份基数",
                "k": k, "raw_amount": 0.0, "amount": 0.0,
                "message": (f"p={pv:.1f} ≤20：本周参考买 {k} 份；SQ40 的 A0 每季度首个数据周按当时总资产锁定"
                            f"（三桶全部持仓合计），但当前总资产为 0 或持仓缺少净值，暂未锁定 A0，每份金额暂时算不出。"
                            f"请检查持仓（净值是否缺失）。{tail}"),
            })
            return out
        auto = a0_mode(state.get("settings")) == "auto"
        out.update({
            "status": "wait_unit", "status_label": "待算每份基数" if auto else "待设每份基数",
            "k": k, "raw_amount": 0.0, "amount": 0.0,
        })
        if auto:
            tail = "补全后下次同步会自动记账。" if out["has_plan"] else "补全后每份金额会自动算出。"
            out["message"] = (f"p={pv:.1f} ≤20：本周参考买 {k} 份；当前总资产为 0 或持仓缺少净值，"
                              f"每份金额暂时算不出（A0 每季度按当时总资产锁定）。{tail}")
        elif out["has_plan"]:
            out["message"] = (f"p={pv:.1f} ≤20：本周参考买 {k} 份；还没设置每份基数 U（A0 / 自定义 U），"
                              f"金额未算，本周暂不自动记账。去「更多」设置后从下一数据周生效。")
        else:
            out["message"] = (f"p={pv:.1f} ≤20：本周参考买 {k} 份；先到「更多」设置每份基数 U（A0 / 自定义 U），"
                              f"金额才可换算。")
        return out
    if pv <= 20.0:
        k = buy_tier(pv)
        amt = dca_amount(k, unit)
        out.update({
            "status": "buy", "status_label": "低估·可买",
            "k": k, "raw_amount": amt["raw"], "amount": amt["amount"],
        })
        if out["has_plan"]:
            out["message"] = (f"p={pv:.1f} ≤20：本周参考买入 {k} 份 ≈ {amt['amount']:.0f} 元（{amt['raw']:.2f} 元圆整）；"
                              f"已设定投计划，由上方自动记账。")
        else:
            out["message"] = (f"p={pv:.1f} ≤20：本周参考买入 {k} 份 ≈ {amt['amount']:.0f} 元"
                              f"（{amt['raw']:.2f} 元圆整）；还没有定投计划，可新建计划或手动买入。")
        return out
    if pv >= SELL_TRIGGER:
        sp = (state.get("sell_plans") or {}).get(code)
        if sp and int(sp.get("left", 0)) > 0:
            left = int(sp["left"])
            week_no = SELL_WEEKS - left + 1
            basis = _num(sp.get("basis"), 0.0)
            sl = round(basis / SELL_WEEKS, 2)
            out.update({
                "status": "sell_pending", "status_label": "高估·卖出",
                "left": left, "week_no": week_no, "basis": round(basis, 2), "slice": sl,
                "message": (f"p={pv:.1f} ≥80：卖出计划第 {week_no}/{SELL_WEEKS} 周，本周参考卖出 {sl:.2f} 元"
                            f"（基数 S={basis:.2f}，每周 S/6）。点「记录本周已卖」入账。"),
            })
        elif sp and int(sp.get("left", 0)) == 0:
            out.update({
                "status": "sell_done", "status_label": "已卖完 6 周",
                "left": 0, "basis": round(_num(sp.get("basis"), 0.0), 2),
                "message": (f"p={pv:.1f} ≥80：6 周卖出计划已执行完；当前该指数持仓市值还剩 {group_value:.2f} 元"
                            f"（价格波动/取整所致），可手动调整或继续观察。"),
            })
        else:
            out.update({
                "status": "sell_start", "status_label": "高估·待建计划",
                "message": f"p={pv:.1f} ≥80：下次同步将首次建立 6 周卖出计划（记当前市值 S 为基数）。",
            })
        return out
    sp = (state.get("sell_plans") or {}).get(code)
    if sp and int(sp.get("left", 0)) > 0:
        left = int(sp["left"])
        out.update({
            "status": "sell_paused", "status_label": "暂停卖出",
            "left": left, "basis": round(_num(sp.get("basis"), 0.0), 2),
            "slice": round(_num(sp.get("basis"), 0.0) / SELL_WEEKS, 2),
            "message": (f"p={pv:.1f} 已回落到 80 以下：卖出暂停，剩余 {left} 次，不重置；"
                        f"再回到 ≥80 时继续每周卖 S/6。"),
        })
        return out
    if sp and int(sp.get("left", 0)) == 0:
        out.update({"status": "sell_done", "status_label": "已卖完 6 周",
                    "message": f"p={pv:.1f}：6 周卖出计划已完成，当前持仓市值 {group_value:.2f} 元。"})
        return out
    out.update({
        "status": "hold", "status_label": "持有不动",
        "message": f"p={pv:.1f} 在 20–80 之间：未到买入档，也未触发高估，持有不动。",
    })
    return out


def _plan_view(plan: dict, state: dict, market: dict, quotes: dict | None, unit: float,
               today: _dt.date | str | None = None) -> dict:
    asof = market.get("asof") or ""
    run_date = _as_date(today) or _as_date(asof)
    indices = market.get("indices") or {}
    holdings = state.get("holdings") or []
    h = next((x for x in holdings if x.get("id") == plan.get("holding_id")), None)
    code = str(plan.get("index_code") or (h or {}).get("index_code") or "")
    idx = indices.get(code)
    p = (idx or {}).get("comp_pct")
    fresh = bool(idx) and p is not None and is_fresh(idx, asof)
    k = buy_tier(_num(p)) if fresh else 0
    amt = dca_amount(k, unit) if fresh else {"raw": 0.0, "amount": 0.0}
    is_custom = _plan_is_custom(plan)
    freq = _custom_freq(plan) if is_custom else ""
    custom_amt = _custom_amount(plan) if is_custom else 0.0
    nextd = _custom_next_due(plan, run_date) if is_custom else None
    p_proc = (state.get("processed") or {}).get(str(plan.get("id"))) or {}
    occ = _custom_occurrence(plan, run_date) if is_custom else None
    detail_key = occ.isoformat() if occ else None
    detail = None
    if is_custom:
        if _custom_configured(plan):
            detail_key, detail = _custom_period_detail(plan, p_proc, run_date)
    else:
        detail = p_proc.get(asof)
    trade = None
    reverted = False
    if detail and detail.get("trade_id"):
        trade = next((t for t in state.get("trades") or [] if t.get("id") == detail["trade_id"]), None)
        reverted = bool(trade and trade.get("reverted"))
    holding_bucket = (h or {}).get("bucket") or ""
    schedule_label = _custom_schedule_label(plan) if is_custom else ""
    out = {
        "id": plan.get("id"),
        "holding_id": plan.get("holding_id"),
        "fund_name": (h or {}).get("name") or "（持仓已删除）",
        "fund_code": (h or {}).get("code") or "",
        "holding_bucket": holding_bucket,
        "index_code": code,
        "index_name": ((idx or {}).get("name") or code
                       or ("主动权益·无估值信号" if holding_bucket == "ammo_active" else "未绑定")),
        "p": round(_num(p), 2) if p is not None else None,
        "valuation_date": (idx or {}).get("valuation_date") or "",
        "fresh": fresh,
        "k": k,
        "raw_amount": amt["raw"],
        "amount": amt["amount"],
        "unit": round(unit, 2),
        "source": plan.get("source") if plan.get("source") in ("ammo", "external") else "external",
        "ammo_holding_id": plan.get("ammo_holding_id"),
        "active": bool(plan.get("active", True)),
        "start_asof": plan.get("start_asof") or "",
        "week": asof,
        "period": detail_key or "",
        "processed": detail,
        "week_status": "",
        "week_label": "",
        "message": "",
        "exec_mode": "custom" if is_custom else "legacy",
        "custom_freq": freq,
        "custom_freq_label": CUSTOM_FREQ_LABELS.get(freq, "") if is_custom else "",
        "custom_schedule_label": schedule_label,
        "custom_weekday": _custom_weekday(plan) if (is_custom and freq == "weekly") else 0,
        "custom_monthday": _custom_monthday(plan) if (is_custom and freq == "monthly") else 0,
        "custom_amount": custom_amt,
        "custom_configured": (not is_custom) or custom_amt > 0,
        "next_due": nextd.isoformat() if nextd else "",
        "due": False,
    }
    if not out["active"]:
        out["week_status"] = "paused"
        out["week_label"] = "已暂停"
        out["message"] = "计划已暂停；启用后才会自动检查/记账。"
        return out
    d_start = _as_date(plan.get("start_asof"))
    d_asof = _as_date(asof)
    if is_custom:
        if d_start and run_date and run_date <= d_start:
            out["week_status"] = "pending_start"
            out["week_label"] = "尚未到首个定投日"
            if custom_amt > 0:
                out["message"] = (f"计划开始于 {plan.get('start_asof')}；按自定义{schedule_label}定投（¥{custom_amt:g}/期），"
                                  f"下一期 {out['next_due'] or '—'} 才开始自动检查/记账；档位、基数与参考金额只展示。")
            else:
                out["message"] = (f"计划开始于 {plan.get('start_asof')}；请点「修改」设置定投周期和每期金额，"
                                  f"保存后从下一期（{out['next_due'] or '—'} 左右）开始自动检查。")
            return out
    elif d_start and d_asof and d_asof <= d_start:
        out["week_status"] = "pending_start"
        out["week_label"] = "下周生效"
        out["message"] = (f"计划创建于 {plan.get('start_asof')}，不追溯创建当周信号；"
                          f"从下一数据周开始按估值分位自动检查。")
        return out
    if is_custom:
        if custom_amt <= 0:
            out["week_status"] = "needs_setup"
            out["week_label"] = "待设置周期/金额"
            out["message"] = ("自定义计划尚未设置定投周期和每期金额；档位、基数与参考金额仍照常展示，"
                              "但不会自动买入。点「修改」设置后按新周期生效。")
            return out
        if detail:
            act = detail.get("action")
            period_txt = detail.get("schedule_date") or detail_key or asof
            if act == "bought":
                actual_amt = _num(detail.get("amount"), custom_amt)
                if reverted:
                    out["week_status"] = "undone"
                    out["week_label"] = "已撤销"
                    out["message"] = (f"本期（{period_txt}）原本已按自定义计划买入 {actual_amt:.2f} 元"
                                      f"（{schedule_label}），后被撤销，不会再次自动买入。")
                else:
                    out["week_status"] = "bought"
                    out["week_label"] = "已自动记账"
                    out["message"] = (f"本期（{period_txt}）已按自定义计划自动记账：买入 {actual_amt:.2f} 元"
                                      f"（{schedule_label}）@净值日 {detail.get('nav_date')}；"
                                      f"参考档位 p={detail.get('p')}、{detail.get('k')} 份只展示。")
            elif act == "skipped_no_ammo":
                out["week_status"] = "no_ammo"
                out["week_label"] = "弹药不足未买"
                out["message"] = (f"本期（{period_txt}）自定义定投 {custom_amt:.2f} 元（{schedule_label}）触发，"
                                  f"但弹药·债券基金不足，未自动买入。")
            else:
                out["week_status"] = "other"
                out["week_label"] = "已处理"
                out["message"] = str(detail)
            return out
        due = _custom_due(plan, run_date, p_proc)
        out["due"] = due
        if not due:
            out["week_status"] = "not_due"
            out["week_label"] = "未到定投日"
            out["message"] = (f"自定义计划为{schedule_label}定投（¥{custom_amt:g}/期），下一期 {out['next_due'] or '—'}；"
                              f"今天（{run_date.isoformat() if run_date else '—'}）未到定投日，不自动买入。")
            return out
        period_txt = occ.isoformat() if occ else asof
        if out["source"] == "ammo" and _bucket_amount(state, quotes, "ammo_cash") <= 0:
            out["week_status"] = "no_ammo"
            out["week_label"] = "弹药不足"
            out["message"] = (f"本期（{period_txt}）按自定义{schedule_label}定投应投 ¥{custom_amt:g}，"
                              f"但弹药·债券基金不足；本期不再自动重试，下一期再检查。")
            return out
        exec_ref = (occ - _dt.timedelta(days=1)).isoformat() if occ else asof
        exec_pair = get_exec_nav((quotes or {}).get(str(out["fund_code"])), exec_ref)
        if exec_pair is None:
            out["week_status"] = "pending_nav"
            out["week_label"] = "待净值"
            out["message"] = (f"本期（{period_txt}）按自定义{schedule_label}定投 ¥{custom_amt:g}，"
                              f"等待定投日之后的基金净值公布后自动记账（档位、基数只展示）。")
        else:
            out["week_status"] = "pending"
            out["week_label"] = "待记账"
            out["message"] = (f"本期（{period_txt}）按自定义{schedule_label}定投 ¥{custom_amt:g}，"
                              f"下次同步会自动记账（档位、基数只展示）。")
        return out
    if not idx:
        out["week_status"] = "no_data"
        out["week_label"] = "无指数数据"
        out["message"] = f"估值库中没有指数 {code or '（未绑定）'} 的数据，无法出信号。"
        return out
    if p is None or not fresh:
        out["week_status"] = "no_data"
        out["week_label"] = "数据缺失/过期"
        out["message"] = f"估值日期 {(idx or {}).get('valuation_date') or '—'} 过期或无分位，本周不出信号。"
        return out
    if detail:
        act = detail.get("action")
        if act == "bought":
            if reverted:
                out["week_status"] = "undone"
                out["week_label"] = "已撤销"
                out["message"] = (f"本周（{asof}）原本已自动记账买入 {detail.get('amount', 0):.2f} 元"
                                  f"（{detail.get('k')}份），后被撤销，不会再次自动买入。")
            else:
                out["week_status"] = "bought"
                out["week_label"] = "已自动记账"
                out["message"] = (f"本周（{asof}）已自动记账：买入 {detail.get('amount', 0):.2f} 元"
                                  f"（{detail.get('k')} 份，p={detail.get('p')}）@净值日 {detail.get('nav_date')}。")
        elif act == "none":
            out["week_status"] = "none"
            out["week_label"] = "不买"
            out["message"] = f"本周（{asof}）p={detail.get('p')} 不在买入档（>20），不买。"
        elif act == "skipped_no_ammo":
            out["week_status"] = "no_ammo"
            out["week_label"] = "弹药不足未买"
            out["message"] = (f"本周（{asof}）触发 {detail.get('k')} 份买入（约 {detail.get('amount', 0):.2f} 元），"
                              f"但弹药·债券基金不足，未自动买入。")
        elif act == "rounded_zero":
            out["week_status"] = "rounded_zero"
            out["week_label"] = "金额圆整为 0"
            out["message"] = f"本周原始金额 {detail.get('raw')} 元四舍五入到 10 元后为 0，本周不买。"
        else:
            out["week_status"] = "other"
            out["week_label"] = "已处理"
            out["message"] = str(detail)
        return out
    if k == 0:
        out["week_status"] = "none"
        out["week_label"] = "不买"
        out["message"] = f"p={_num(p):.1f} 不在买入档（>20），不买。"
        return out
    if unit <= 0:
        auto = a0_mode(state.get("settings")) == "auto"
        out["week_status"] = "wait_unit"
        if dca_mode(state.get("settings")) == "sq40":
            out["week_label"] = "待算每份基数"
            out["message"] = (f"本周（{asof}）p={_num(p):.1f} 在买入档（{k} 份），"
                              f"但 SQ40 的 A0 每季度按当时总资产锁定，当前总资产为 0 或持仓缺少净值，暂未锁定 A0，"
                              f"每份金额暂时算不出，不会自动记账。请检查持仓（净值是否缺失）后下次同步会自动检查。")
        elif auto:
            out["week_label"] = "待算每份基数"
            out["message"] = (f"本周（{asof}）p={_num(p):.1f} 在买入档（{k} 份），"
                              f"但当前总资产为 0 或持仓缺少净值，每份金额暂时算不出（A0 每季度按当时总资产锁定），"
                              f"补全后下次同步会自动检查。")
        else:
            out["week_label"] = "待设每份基数"
            out["message"] = (f"本周（{asof}）p={_num(p):.1f} 在买入档（{k} 份），"
                              f"但还没设置每份基数 U，金额未算，不会自动记账。去「更多」设置后从下一数据周生效。")
        return out
    if out["source"] == "ammo" and _bucket_amount(state, quotes, "ammo_cash") <= 0:
        out["week_status"] = "no_ammo"
        out["week_label"] = "弹药不足"
        out["message"] = "本周触发买入但弹药·债券基金不足，待补足后下次同步再试。"
        return out
    exec_pair = get_exec_nav((quotes or {}).get(str(out["fund_code"])), asof)
    if exec_pair is None:
        out["week_status"] = "pending_nav"
        out["week_label"] = "待净值"
        out["message"] = (f"本周（{asof}）触发 {k} 份 ≈ {amt['amount']:.0f} 元，等待信号日之后的基金净值公布后自动记账。")
    else:
        out["week_status"] = "pending"
        out["week_label"] = "待记账"
        out["message"] = f"本周触发 {k} 份 ≈ {amt['amount']:.0f} 元，下次同步会自动记账。"
    return out


def build_view(state: dict, market: dict, quotes: dict | None,
               today: _dt.date | str | None = None) -> dict:
    """生成页面所需全部视图（不改 state）。today 用于再平衡窗口与自定义定投周期；SQ40 信号仍用数据基准日。"""
    market = market or {"asof": "", "indices": {}, "generated_at": ""}
    asof = market.get("asof") or ""
    run_date = _as_date(today) or _as_date(asof)
    indices = market.get("indices") or {}
    settings = default_settings()
    settings.update(state.get("settings") or {})
    allocation = compute_allocation(state, quotes)
    uinfo = effective_unit_info(state, settings, asof, total=allocation.get("total"))
    unit = float(uinfo["unit"])
    rebal = rebalance_plan(state, allocation, quotes)
    qwin = rebalance_window(asof, today=run_date or today)

    warnings: list[str] = []
    # 缺净值
    for m in allocation.get("missing") or []:
        warnings.append(f"缺少最新净值，暂未计入总资产：{m.get('name')}（{m.get('code')}）")
    # 同一大类/同一指数下多只基金都可以（按金额合计），不当作警告刷屏。
    by_bucket: dict[str, list] = {b: [] for b in BUCKETS}
    for h in state.get("holdings") or []:
        if h.get("bucket") in by_bucket:
            by_bucket[h["bucket"]].append(h)
    # 未绑定指数合并成一条可操作的提示，避免逐只刷屏
    unbound = [h for h in by_bucket["ammo_index"] if not h.get("index_code")]
    if unbound:
        warnings.append(f"有 {len(unbound)} 条「弹药·已投指数」持仓未绑定跟踪指数，已跳过买卖信号；可在「持仓」页点「识别未绑定」。")
    if unit <= 0:
        if uinfo.get("dca_mode") == "sq40":
            warnings.append("SQ40 的 A0 每季度按当时总资产锁定，但当前总资产为 0 或持仓缺少净值，暂未锁定 A0、算不出每份金额 U。请检查持仓。")
        elif a0_mode(settings) == "fixed":
            warnings.append("还没设置每份基数 U（到「更多」填固定的总资产 A0，或自定义 U），金额暂时无法换算。")
        else:
            warnings.append("A0 每季度按当时总资产锁定，但当前总资产为 0 或持仓缺少净值，暂未锁定 A0、算不出每份金额 U。请检查持仓。")
    if uinfo.get("dca_mode") == "sq40":
        sqraw = int(_num((uinfo.get("sq40") or {}).get("n_raw"), 0))
        if sqraw < SQ40_N_MIN:
            warnings.append(f"SQ40 当前参与中的定投指数只有 {sqraw} 只，N 按 {SQ40_N_MIN} 算；计划请在 3 只以上效果更稳。")
        elif sqraw > SQ40_N_MAX:
            warnings.append(f"SQ40 当前参与中的定投指数有 {sqraw} 只，N 按 {SQ40_N_MAX} 封顶（再多也只按 8 只算）。")
    if not asof:
        warnings.append("未读到估值数据（web/data.js 缺失或格式异常）。")
    # 同一指数重复 active 计划（理论上保存校验会拦住）
    active_by_idx: dict[str, int] = {}
    for p in state.get("plans") or []:
        if p.get("active", True):
            active_by_idx[str(p.get("index_code"))] = active_by_idx.get(str(p.get("index_code")), 0) + 1
    for ic, cnt in active_by_idx.items():
        if cnt > 1:
            warnings.append(f"同一指数 {ic} 有 {cnt} 个进行中的定投计划，会重复按份买入；建议只保留 1 个。")

    # 信号：持仓里的指数 + 卖出计划里的指数 + 计划里的指数
    codes: set[str] = set()
    for h in by_bucket["ammo_index"]:
        if h.get("index_code"):
            codes.add(str(h["index_code"]))
    for p in state.get("plans") or []:
        if p.get("index_code"):
            codes.add(str(p["index_code"]))
    for c in (state.get("sell_plans") or {}):
        codes.add(str(c))
    signals = []
    for code in codes:
        s = _signal_for_index(state, market, quotes, code, unit, allocation["holdings"])
        signals.append(s)
    signals.sort(key=lambda s: (
        0 if s["status"] in ("buy", "wait_unit", "sell_pending", "sell_paused", "sell_start", "hold") else 1,
        _num(s.get("comp_pct"), 999) if s.get("comp_pct") is not None else 999,
        s.get("index_name") or "",
    ))

    plan_views = [_plan_view(p, state, market, quotes, unit, today=run_date)
                  for p in state.get("plans") or []]
    held_index_codes = {str(h.get("index_code")) for h in state.get("holdings") or [] if h.get("index_code")}
    universe = [{
        "code": idx["code"], "name": idx.get("name") or idx["code"],
        "type": idx.get("type") or "", "group": idx.get("group") or "",
        "comp_pct": idx.get("comp_pct"), "history_label": idx.get("history_label") or "",
        "valuation_date": idx.get("valuation_date") or "",
        "fresh": is_fresh(idx, asof),
        "held": idx["code"] in held_index_codes,
    } for idx in indices.values()]
    universe.sort(key=lambda x: (x["type"] or "", x["name"]))

    trades = list(reversed((state.get("trades") or [])[-100:]))
    return {
        "data": {
            "asof": asof,
            "today": run_date.isoformat() if run_date else "",
            "generated_at": market.get("generated_at") or "",
            "n_indices": len(indices),
        },
        "disclaimer": DISCLAIMER,
        "unit": uinfo,
        "allocation": allocation,
        "rebalance": rebal,
        "quarter": qwin,
        "warnings": warnings,
        "signals": signals,
        "plans": plan_views,
        "universe": universe,
        "trades": trades,
        "sell_plans": state.get("sell_plans") or {},
        "last_events": state.get("last_events"),
        "buckets": [
            {"bucket": b, "label": BUCKET_LABELS[b], "role": BUCKET_ROLES[b],
             "child_label": TOP_CHILD_LABELS.get(b, BUCKET_LABELS[b]),
             "group": BUCKET_TO_TOP_GROUP[b], "group_label": TOP_GROUP_BY_ID[BUCKET_TO_TOP_GROUP[b]]["label"]}
            for b in BUCKETS
        ],
        "settings": settings,
    }


# --------------------------------------------------------------------------- 保存前的归一化/校验

def _clean_holdings(raw_items: list) -> tuple[list[dict], list[str]]:
    out: list[dict] = []
    errs: list[str] = []
    seen: set[str] = set()
    for item in raw_items or []:
        if not isinstance(item, dict):
            errs.append("持仓数据格式错误")
            continue
        hid = str(item.get("id") or new_id("h"))
        if hid in seen:
            errs.append(f"持仓 id 重复：{hid}")
            continue
        seen.add(hid)
        bucket = item.get("bucket")
        if bucket not in BUCKETS:
            errs.append(f"未知分类：{bucket}")
            continue
        kind = item.get("kind") or ("cash" if not str(item.get("code") or "").strip() else "fund")
        if kind == "cash":
            name = str(item.get("name") or "现金/手工金额").strip()[:60] or "现金/手工金额"
            amount = _num(item.get("amount"), 0.0)
            if amount < 0:
                errs.append(f"「{name}」金额不能为负")
                continue
            out.append({
                "id": hid, "kind": "cash", "code": "", "name": name, "bucket": bucket,
                "shares": None, "amount": round(amount, 2), "index_code": None,
                "note": str(item.get("note") or "")[:200],
            })
        else:
            code = str(item.get("code") or "").strip()
            if not re.fullmatch(r"\d{6}", code):
                errs.append(f"基金代码需为 6 位数字：{code or '（空）'}")
                continue
            shares = _num(item.get("shares"), 0.0)
            if shares < 0:
                errs.append(f"基金 {code} 份额不能为负")
                continue
            name = str(item.get("name") or "").strip()[:80] or code
            ic = item.get("index_code") if bucket == "ammo_index" else None
            ic = str(ic).strip() if ic else None
            out.append({
                "id": hid, "kind": "fund", "code": code, "name": name, "bucket": bucket,
                "shares": round(shares, 6), "amount": None, "index_code": ic or None,
                "note": str(item.get("note") or "")[:200],
            })
    return out, errs


def _clean_plans(raw_items: list, holdings: list[dict]) -> tuple[list[dict], list[str]]:
    hmap = {h["id"]: h for h in holdings}
    out: list[dict] = []
    errs: list[str] = []
    seen_active_keys: set[tuple[str, str]] = set()
    seen_ids: set[str] = set()
    for item in raw_items or []:
        if not isinstance(item, dict):
            errs.append("定投计划数据格式错误")
            continue
        pid = str(item.get("id") or new_id("p"))
        if pid in seen_ids:
            continue
        seen_ids.add(pid)
        h = hmap.get(item.get("holding_id"))
        if h is None:
            continue  # 持仓被删 → 静默清理该计划
        bucket = h.get("bucket")
        if bucket not in ("ammo_index", "ammo_active"):
            errs.append(f"定投计划只能绑定「弹药·已投指数」或「弹药·主动权益」持仓：{h.get('name')}")
            continue
        is_active_fund = bucket == "ammo_active"
        ic = ""
        if is_active_fund:
            fcode = str(h.get("code") or "").strip()
            active_key = ("a", fcode or ("h:" + str(h["id"])))   # 同一基金代码只允许一个进行中计划
        else:
            ic = str(item.get("index_code") or h.get("index_code") or "").strip()
            if not ic:
                errs.append(f"定投计划需要绑定跟踪指数：{h.get('name')}")
                continue
            if h.get("index_code") and h.get("index_code") != ic:
                errs.append(f"计划指数 {ic} 与持仓绑定指数 {h.get('index_code')} 不一致，请先修改持仓的跟踪指数")
                continue
            active_key = ("i", ic)
        active = bool(item.get("active", True))
        if active:
            if active_key in seen_active_keys:
                if is_active_fund:
                    errs.append(f"同一只主动权益基金「{h.get('name')}」只能有一个进行中的定投计划；请先暂停/删除重复计划")
                else:
                    errs.append(f"同一指数 {ic} 只能有一个进行中的定投计划；请先暂停/删除重复计划")
                continue
            seen_active_keys.add(active_key)
        if not is_active_fund:
            h["index_code"] = ic
        source = item.get("source") if item.get("source") in ("ammo", "external") else "external"
        ammo_id = item.get("ammo_holding_id") or None
        if ammo_id:
            ah = hmap.get(ammo_id)
            if ah is None or ah.get("bucket") != "ammo_cash":
                ammo_id = None
        exec_mode = "legacy" if str(item.get("exec_mode") or "") == "legacy" else "custom"
        if is_active_fund and exec_mode == "legacy":
            errs.append(f"主动权益基金只能设自定义定投：{h.get('name')}")
            continue
        custom_freq = ""
        custom_amount = 0.0
        custom_weekday = 0
        custom_monthday = 0
        if exec_mode == "custom":
            raw_freq = str(item.get("custom_freq") or "weekly").strip()
            if raw_freq == "biweekly":
                raw_freq = "weekly"   # 旧备份兼容：不再支持每两周，落盘为每周
            if raw_freq not in CUSTOM_FREQS:
                errs.append(f"定投计划周期无效：{h.get('name')}（只能选每日、每周或每月）")
                raw_freq = "weekly"
            custom_freq = raw_freq
            if custom_freq == "weekly":
                raw_wd = item.get("custom_weekday")
                if raw_wd is None or (isinstance(raw_wd, str) and not raw_wd.strip()):
                    custom_weekday = CUSTOM_WEEKDAY_DEFAULT
                else:
                    try:
                        custom_weekday = int(raw_wd)
                    except (TypeError, ValueError):
                        custom_weekday = 0
                    if not 1 <= custom_weekday <= 7:
                        errs.append(f"定投计划每周几无效：{h.get('name')}（需为 1–7，周一到周日）")
                        custom_weekday = CUSTOM_WEEKDAY_DEFAULT
            elif custom_freq == "monthly":
                raw_md = item.get("custom_monthday")
                if raw_md is None or (isinstance(raw_md, str) and not raw_md.strip()):
                    custom_monthday = CUSTOM_MONTHDAY_DEFAULT
                else:
                    try:
                        custom_monthday = int(raw_md)
                    except (TypeError, ValueError):
                        custom_monthday = 0
                    if not 1 <= custom_monthday <= 31:
                        errs.append(f"定投计划每月几号无效：{h.get('name')}（需为 1–31）")
                        custom_monthday = CUSTOM_MONTHDAY_DEFAULT
            raw_amount = item.get("custom_amount")
            if raw_amount is None or (isinstance(raw_amount, str) and not raw_amount.strip()):
                custom_amount = 0.0  # 旧计划/只建计划未设置金额：只展示参考值，不自动买
            else:
                try:
                    custom_amount = float(raw_amount)
                except (TypeError, ValueError):
                    custom_amount = -1.0
                if isinstance(raw_amount, bool) or not math.isfinite(custom_amount) or custom_amount < 0:
                    errs.append(f"定投计划每期金额无效：{h.get('name')}（需为不小于 0 的数字）")
                    custom_amount = 0.0
                elif custom_amount > 0 and custom_amount < CUSTOM_AMOUNT_MIN:
                    errs.append(f"定投计划每期金额至少 {CUSTOM_AMOUNT_MIN:g} 元：{h.get('name')}")
                    custom_amount = 0.0
                elif custom_amount > CUSTOM_AMOUNT_MAX:
                    errs.append(f"定投计划每期金额过大：{h.get('name')}（上限 {CUSTOM_AMOUNT_MAX:g} 元）")
                    custom_amount = 0.0
                else:
                    custom_amount = round(custom_amount, 2)
        out.append({
            "id": pid,
            "holding_id": h["id"],
            "index_code": ic,
            "source": source,
            "ammo_holding_id": ammo_id,
            "active": active,
            "start_asof": str(item.get("start_asof") or ""),
            "created_at": item.get("created_at") or now_iso(),
            "note": str(item.get("note") or "")[:200],
            "exec_mode": exec_mode,
            "custom_freq": custom_freq,
            "custom_weekday": custom_weekday,
            "custom_monthday": custom_monthday,
            "custom_amount": custom_amount,
        })
    return out, errs


def merge_editable(existing: dict, payload: dict) -> tuple[dict, list[str]]:
    """把前端提交的 holdings/plans/settings 合并进现有 state；返回 (new_state, errors)。

    保留 trades / processed / sell_plans / last_events；清理被删除持仓相关的计划与卖出计划。
    """
    st = copy.deepcopy(existing) if existing else default_state()
    errs: list[str] = []
    st.setdefault("settings", default_settings())
    for k, v in default_settings().items():
        st["settings"].setdefault(k, v)

    if "settings" in payload and isinstance(payload["settings"], dict):
        new = payload["settings"]
        old = st["settings"]
        if "a0_mode" in new:
            mode = str(new.get("a0_mode") or "auto")
            if mode not in ("auto", "fixed"):
                errs.append("A0 口径只能是 auto（当前总资产）或 fixed（固定基数）")
            else:
                old["a0_mode"] = mode
        if "initial_asset" in new:
            a0 = _num(new.get("initial_asset"), -1.0)
            if a0 < 0:
                errs.append("总资产基数 A0 不能为负")
            else:
                old["initial_asset"] = round(a0, 2)
        if "unit_override" in new:
            ov = new.get("unit_override")
            if ov is None or str(ov).strip() == "":
                old["unit_override"] = None
            else:
                v = _num(ov, -1.0)
                if v <= 0:
                    errs.append("自定义每份基数 U 必须大于 0，或留空使用公式")
                else:
                    old["unit_override"] = round(v, 4)
        if "dca_mode" in new:
            dm = str(new.get("dca_mode") or "sq40")
            if dm not in ("classic", "sq40"):
                errs.append("定投基数规则只能是 classic（现行）或 sq40（按参与只数 N 定基数）")
            else:
                old["dca_mode"] = dm
        # sq40_a0 已废弃：旧备份里的值仅保留加载兼容，不再读取、校验或作为 SQ40 金额来源。
        if "quarter_done" in new:
            old["quarter_done"] = str(new.get("quarter_done") or "")[:16]
        if "sell_proceeds_holding_id" in new:
            sid = new.get("sell_proceeds_holding_id") or None
            old["sell_proceeds_holding_id"] = str(sid) if sid else None
        if "nav_ttl_hours" in new:
            ttl = _num(new.get("nav_ttl_hours"), 3.0)
            old["nav_ttl_hours"] = min(24.0, max(0.25, ttl))

    if "holdings" in payload:
        holdings, herrs = _clean_holdings(payload.get("holdings") or [])
        errs += herrs
        st["holdings"] = holdings
    if "plans" in payload:
        plans, perrs = _clean_plans(payload.get("plans") or [], st.get("holdings") or [])
        errs += perrs
        st["plans"] = plans

    # 清理孤立/不一致的派生状态
    hmap = {h["id"]: h for h in st.get("holdings") or []}
    live_idx = {h.get("index_code") for h in st.get("holdings") or []
                if h.get("bucket") == "ammo_index" and h.get("index_code")}
    st["sell_plans"] = {k: v for k, v in (st.get("sell_plans") or {}).items() if k in live_idx}
    plan_ids = {p["id"] for p in st.get("plans") or []}
    st["processed"] = {k: v for k, v in (st.get("processed") or {}).items() if k in plan_ids}
    # 卖出回款目标/计划扣款来源 id 失效时清空
    sid = st["settings"].get("sell_proceeds_holding_id")
    if sid:
        sh = hmap.get(sid)
        if sh is None or sh.get("bucket") != "ammo_cash":
            st["settings"]["sell_proceeds_holding_id"] = None
    for p in st.get("plans") or []:
        aid = p.get("ammo_holding_id")
        if aid:
            ah = hmap.get(aid)
            if ah is None or ah.get("bucket") != "ammo_cash":
                p["ammo_holding_id"] = None
    # 添加「弹药·已投指数」持仓时，可一并创建定投计划（前端传 auto_plan_holding_id）。
    auto_hid = str(payload.get("auto_plan_holding_id") or "")
    if auto_hid:
        ah = hmap.get(auto_hid)
        ic = str((ah or {}).get("index_code") or "")
        if ah and ah.get("bucket") == "ammo_index" and ic:
            has_same = any(p.get("holding_id") == auto_hid and p.get("index_code") == ic
                           for p in st.get("plans") or [])
            has_active = any(p.get("active", True) and p.get("index_code") == ic
                             for p in st.get("plans") or [])
            if not has_same and not has_active:
                st.setdefault("plans", []).append({
                    "id": new_id("p"), "holding_id": auto_hid, "index_code": ic,
                    "source": "external", "ammo_holding_id": None, "active": True,
                    "start_asof": str(payload.get("auto_plan_asof") or "")[:10],
                    "created_at": now_iso(), "note": "",
                    "exec_mode": "custom", "custom_freq": "weekly",
                    "custom_weekday": CUSTOM_WEEKDAY_DEFAULT,
                    "custom_monthday": 0, "custom_amount": 0.0,
                })
    st["updated_at"] = now_iso()
    return st, errs


def quote_status(quotes: dict | None, code: str) -> dict:
    q = (quotes or {}).get(str(code))
    nd, nav = _latest_nav(q)
    if nav is None:
        return {"ok": False, "nav": None, "nav_date": None, "name": None}
    return {"ok": True, "nav": nav, "nav_date": nd, "name": (q or {}).get("name") or ""}
