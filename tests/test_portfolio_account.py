# -*- coding: utf-8 -*-
"""持仓与定投参考模块（fundscorer/portfolio_account.py）纯逻辑测试。"""
from __future__ import annotations

import copy
import datetime as dt
import json
import math

import pytest

from fundscorer import portfolio_account as pa

ASOF = "2026-12-25"


# --------------------------------------------------------------------------- 构造器

def mk_idx(code, name="测试指数", p=10.0, *, type_="行业", group="行业",
           hist="近10年", vdate=ASOF, funds=None):
    return {"code": code, "cs": code, "name": name, "type": type_, "group": group,
            "history_label": hist, "method_label": "", "comp_pct": p,
            "valuation_date": vdate, "percentile": None, "ret_1y": None, "ret_3y": None,
            "funds": funds or []}


def mk_market(*indices, asof=ASOF):
    return {"asof": asof, "generated_at": asof + "T18:10:00+08:00",
            "indices": {i["code"]: i for i in indices}}


def quote(code, pairs, name=None):
    return {"code": code, "name": name or f"基金{code}",
            "navs": [[d, float(v)] for d, v in pairs],
            "fetched_at": "2026-12-25T12:00:00+00:00"}


def fund_h(hid, code, bucket, shares, index_code=None, name=None):
    return {"id": hid, "kind": "fund", "code": code, "name": name or f"基金{code}",
            "bucket": bucket, "shares": shares, "amount": None,
            "index_code": index_code, "note": ""}


def cash_h(hid, name, bucket, amount):
    return {"id": hid, "kind": "cash", "code": "", "name": name, "bucket": bucket,
            "shares": None, "amount": amount, "index_code": None, "note": ""}


def mk_state(holdings, plans=None, *, a0=100000.0, **settings):
    s = pa.default_state()
    s["settings"]["a0_mode"] = "fixed"   # 旧测试沿用固定 A0 口径；auto 行为单独测试
    s["settings"]["dca_mode"] = "classic"  # 旧用例都是 classic 口径；SQ40 用例显式传入
    s["settings"]["initial_asset"] = a0
    s["settings"].update(settings)
    s["holdings"] = holdings
    s["plans"] = plans or []
    return s


def mk_plan(pid, hid, idx, source="external", ammo=None, active=True, start_asof="2026-12-18",
            exec_mode="legacy", custom_freq=None, custom_amount=None,
            custom_weekday=None, custom_monthday=None):
    p = {"id": pid, "holding_id": hid, "index_code": idx, "source": source,
         "ammo_holding_id": ammo, "active": active, "start_asof": start_asof,
         "created_at": "2026-12-25T00:00:00+00:00", "note": ""}
    if exec_mode == "legacy":
        p["exec_mode"] = "legacy"
    else:
        p["exec_mode"] = "custom"
        p["custom_freq"] = custom_freq or "weekly"
        p["custom_amount"] = custom_amount if custom_amount is not None else 0.0
        if custom_weekday is not None:
            p["custom_weekday"] = custom_weekday
        if custom_monthday is not None:
            p["custom_monthday"] = custom_monthday
    return p


# --------------------------------------------------------------------------- 档位 / 金额

def test_buy_tier_boundaries():
    assert pa.buy_tier(0) == 5
    assert pa.buy_tier(5.0) == 5
    assert pa.buy_tier(5.01) == 3
    assert pa.buy_tier(10.0) == 3
    assert pa.buy_tier(10.01) == 2
    assert pa.buy_tier(15.0) == 2
    assert pa.buy_tier(15.01) == 1
    assert pa.buy_tier(20.0) == 1
    assert pa.buy_tier(20.01) == 0
    assert pa.buy_tier(79.99) == 0
    assert pa.buy_tier(None) == 0


def test_round_to_10_and_unit_formula():
    assert pa.round_to_10(54.99) == 50.0
    assert pa.round_to_10(55.0) == 60.0
    assert pa.round_to_10(64.9) == 60.0
    assert pa.round_to_10(65.0) == 70.0
    assert pa.round_to_10(4.9) == 0.0
    assert pa.round_to_10(5.0) == 10.0
    assert pa.round_to_10(-3) == 0.0
    # 每份 = A0 × 0.5% × 12 / 52
    s = {"initial_asset": 100000.0, "unit_override": None}
    unit = pa.unit_amount(s)
    assert unit == pytest.approx(100000 * 0.005 * 12 / 52)
    info = pa.unit_info(s)
    assert info["source"] == "formula"
    tiers = {t["k"]: (t["raw"], t["amount"]) for t in info["tiers"]}
    assert tiers[5] == (576.92, 580.0)
    assert tiers[3] == (346.15, 350.0)
    assert tiers[2] == (230.77, 230.0)
    assert tiers[1] == (115.38, 120.0)
    # 自定义 U 覆盖公式
    s2 = {"initial_asset": 100000.0, "unit_override": 60.0}
    info2 = pa.unit_info(s2)
    assert info2["source"] == "override"
    assert info2["unit"] == 60.0
    assert {t["k"]: t["amount"] for t in info2["tiers"]} == {5: 300.0, 3: 180.0, 2: 120.0, 1: 60.0}
    # A0 未设置 → U=0 → 金额 0（不会误买）
    assert pa.unit_amount({"initial_asset": 0.0, "unit_override": None}) == 0.0
    assert pa.unit_info({"initial_asset": 0.0})["tiers"][0]["amount"] == 0.0


def test_a0_auto_uses_current_total_and_fixed_keeps_base():
    s = pa.default_settings()
    assert s["a0_mode"] == "auto"
    s["initial_asset"] = 999.0  # 旧缓存值不作数
    info = pa.unit_info(s, total=56993.24)
    assert info["a0_mode"] == "auto"
    assert info["a0"] == 56993.24
    assert info["unit"] == pytest.approx(56993.24 * 0.005 * 12 / 52, abs=1e-4)
    # 自动模式下总资产为 0 → U=0（不会退回旧 initial_asset）
    assert pa.unit_info(s, total=0.0)["unit"] == 0.0
    # fixed 模式始终使用固定基数，忽略当前总资产
    s2 = dict(s, a0_mode="fixed", initial_asset=100000.0)
    info2 = pa.unit_info(s2, total=56993.24)
    assert info2["a0_mode"] == "fixed" and info2["a0"] == 100000.0
    assert info2["unit"] == pytest.approx(100000 * 0.005 * 12 / 52)
    # 自定义 U 仍优先
    info3 = pa.unit_info(dict(s, unit_override=60.0), total=56993.24)
    assert info3["source"] == "override" and info3["unit"] == 60.0


# --------------------------------------------------------------------------- 解析

def test_parse_web_data_minimal():
    raw_obj = {
        "generated_at": "2026-12-25T18:10:00+08:00",
        "eq_index": {"asof": "2026-12-25T18:10:00+08:00", "indices": [{
            "code": "CSI930955", "name": "中证红利低波动100", "type": "策略", "group": "策略",
            "history_label": "近10年", "method_label": "m", "valuation_date": "2026-12-25",
            "windows": {"10y": {"comp_pct": 30.25}}, "series": {"a": [1, 2, 3]},
            "funds": [{"code": "021550", "name": "博时联接A", "cls": "A", "fee_total": 0.002,
                       "purchase_status": "开放申购", "suspended": False, "scale_yi": 29.78}],
        }, {
            "code": "CSI_NOWIN", "name": "无十年", "type": "行业", "group": "行业",
            "windows": {}, "valuation_date": "2026-12-25",
        }]},
    }
    raw = "window.CARD_DATA = " + json.dumps(raw_obj, ensure_ascii=False) + ";"
    m = pa.parse_web_data(raw)
    assert m["asof"] == "2026-12-25"
    assert m["generated_at"] == "2026-12-25T18:10:00+08:00"
    ix = m["indices"]["CSI930955"]
    assert ix["name"] == "中证红利低波动100"
    assert ix["comp_pct"] == 30.25
    assert ix["history_label"] == "近10年"
    assert ix["valuation_date"] == "2026-12-25"
    assert "series" not in ix
    assert ix["funds"][0]["code"] == "021550" and ix["funds"][0]["fee_total"] == 0.002
    assert m["indices"]["CSI_NOWIN"]["comp_pct"] is None


def test_parse_fund_js_navs():
    raw = ('var fS_name = "测试基金A"; var fS_code = "000001"; '
           'var Data_netWorthTrend = ['
           '{"x":1758556800000,"y":1.0,"equityReturn":0,"unitMoney":""},'
           '{"x":1798041600000,"y":1.0783,"equityReturn":-0.77,"unitMoney":""},'
           '{"x":1798041600000,"y":1.0800,"equityReturn":0,"unitMoney":""}'
           ']; var Data_ACWorthTrend = [[1,2]];')
    d = pa.parse_fund_js(raw, "025497")
    assert d["code"] == "025497" and d["name"] == "测试基金A"
    assert len(d["navs"]) == 2
    assert d["navs"][0][1] == 1.0
    # 相同日期保留最后一条
    assert d["navs"][-1] == ["2026-12-24", 1.08]
    assert d["navs"][0][0] < d["navs"][1][0]
    with pytest.raises(ValueError):
        pa.parse_fund_js('var fS_name = "x";', "000000")


def test_is_fresh():
    idx = {"valuation_date": "2026-12-18"}
    assert pa.is_fresh(idx, "2026-12-25") is True
    assert pa.is_fresh(idx, "2026-12-28") is True
    assert pa.is_fresh(idx, "2026-12-29") is False
    assert pa.is_fresh({"valuation_date": ""}, "2026-12-25") is False
    assert pa.is_fresh(None, "2026-12-25") is False


# --------------------------------------------------------------------------- 比例与再平衡

def test_allocation_and_rebalance_plan():
    # 总资产 100000：bond 8000 (8%)、dividend 22000 (22%)、fcf 4000 (4%)、value100 5000 (5%)、
    # ammo_index 10000、ammo_active 6000、ammo_cash 45000
    sig = [["2026-12-25", 1.0]]
    quotes = {c: {"code": c, "name": c, "navs": sig} for c in
              ("B1", "D1", "F1", "V1", "I1", "A1", "C1")}
    holdings = [
        fund_h("hb", "B1", "bond", 8000), fund_h("hd", "D1", "dividend", 22000),
        fund_h("hf", "F1", "fcf", 4000), fund_h("hv", "V1", "value100", 5000),
        fund_h("hi", "I1", "ammo_index", 10000, "IDX1"), fund_h("ha", "A1", "ammo_active", 6000),
        cash_h("hc", "弹药现金", "ammo_cash", 45000),
    ]
    st = mk_state(holdings)
    alloc = pa.compute_allocation(st, quotes)
    assert alloc["total"] == 100000.0
    assert alloc["missing"] == []
    rows = {r["bucket"]: r for r in alloc["rows"]}
    assert rows["bond"]["weight"] == pytest.approx(0.08)
    assert rows["bond"]["deviation_pp"] == pytest.approx(-2.0)
    assert rows["dividend"]["weight"] == pytest.approx(0.22)
    assert rows["fcf"]["deviation_pp"] == pytest.approx(-1.0)
    assert alloc["equity_amount"] == 47000.0
    assert alloc["equity_weight"] == pytest.approx(0.47)
    assert alloc["defensive_amount"] == 53000.0
    assert alloc["fixed_amount"] == 39000.0
    assert alloc["ammo"]["amount"] == 61000.0
    assert alloc["ammo"]["components"] == {"index": 10000.0, "active": 6000.0, "cash": 45000.0}
    assert alloc["bond"]["deficit"] == 2000.0
    assert alloc["bond"]["above_floor"] is False
    # 子桶显示名：固定仓/债券/指数用短名；完整 bucket_label 保留给信号与识别
    assert rows["dividend"]["label"] == "红利低波100" and rows["dividend"]["bucket_label"] == "红利低波100"
    assert rows["fcf"]["label"] == "自由现金流" and rows["value100"]["label"] == "国证价值100"
    assert rows["bond"]["label"] == "底仓" and rows["bond"]["bucket_label"] == "债券底仓"
    assert rows["ammo_cash"]["label"] == "灵活仓" and rows["ammo_cash"]["bucket_label"] == "弹药·债券基金"
    assert rows["ammo_active"]["label"] == "主动" and rows["ammo_active"]["bucket_label"] == "弹药·主动权益"
    assert rows["ammo_index"]["label"] == "被动" and rows["ammo_index"]["bucket_label"] == "弹药·已投指数"
    # 每笔持仓也带短名，供持仓卡片与添加表单显示；完整名只留作识别/规则文案
    hv = {h["id"]: h for h in alloc["holdings"]}
    assert hv["hb"]["child_label"] == "底仓" and hv["hb"]["bucket_label"] == "债券底仓"
    assert hv["hc"]["child_label"] == "灵活仓" and hv["hc"]["bucket_label"] == "弹药·债券基金"
    assert hv["hi"]["child_label"] == "被动" and hv["hi"]["bucket_label"] == "弹药·已投指数"
    assert hv["ha"]["child_label"] == "主动" and hv["ha"]["bucket_label"] == "弹药·主动权益"
    assert hv["hd"]["child_label"] == "红利低波100"
    assert rows["bond"]["child_label"] == "底仓" and rows["ammo_cash"]["child_label"] == "灵活仓"
    # 顶部分类三桶：红利（三子桶合并，目标30%）、债券（底仓+灵活仓，不设顶层目标）、
    # 指数（主动+被动，不设顶层目标）；弹药合计仍参考60%
    groups = {g["group"]: g for g in alloc["groups"]}
    assert [g["group"] for g in alloc["groups"]] == ["dividend", "bond", "index"]
    assert [g["label"] for g in alloc["groups"]] == ["红利", "债券", "指数"]
    gdiv = groups["dividend"]
    assert gdiv["label"] == "红利" and gdiv["role"] == "target"
    assert [c["bucket"] for c in gdiv["children"]] == ["dividend", "fcf", "value100"]
    assert [c["label"] for c in gdiv["children"]] == ["红利低波100", "自由现金流", "国证价值100"]
    assert gdiv["amount"] == 31000.0 and gdiv["weight"] == pytest.approx(0.31)
    assert gdiv["target_weight"] == pytest.approx(0.30) and gdiv["diff_amount"] == 1000.0
    assert gdiv["deviation_pp"] == pytest.approx(1.0)
    gbond = groups["bond"]
    assert gbond["label"] == "债券" and gbond["role"] == "mixed"
    assert [c["bucket"] for c in gbond["children"]] == ["bond", "ammo_cash"]
    assert [c["label"] for c in gbond["children"]] == ["底仓", "灵活仓"]
    assert gbond["amount"] == 53000.0 and gbond["weight"] == pytest.approx(0.53)
    assert gbond["target_weight"] is None and gbond["reference"] is False
    assert gbond["target_amount"] is None and gbond["deviation_pp"] is None and gbond["diff_amount"] is None
    gidx = groups["index"]
    assert gidx["label"] == "指数" and gidx["role"] == "flex"
    assert [c["bucket"] for c in gidx["children"]] == ["ammo_active", "ammo_index"]
    assert [c["label"] for c in gidx["children"]] == ["主动", "被动"]
    assert gidx["amount"] == 16000.0 and gidx["weight"] == pytest.approx(0.16)
    assert gidx["target_weight"] is None and gidx["reference"] is False
    assert gidx["target_amount"] is None and gidx["deviation_pp"] is None and gidx["diff_amount"] is None
    assert alloc["ammo"]["target_weight"] == pytest.approx(0.60) and alloc["ammo"]["reference"] is True
    assert sum(g["amount"] for g in alloc["groups"]) == pytest.approx(alloc["total"])
    assert sum(g["weight"] for g in alloc["groups"]) == pytest.approx(1.0)

    plan = pa.rebalance_plan(st, alloc, quotes)
    assert [s["bucket"] for s in plan["sells"]] == ["dividend"]
    assert plan["sells_total"] == 2000.0
    buys = {b["bucket"]: b for b in plan["buys"]}
    assert buys["bond"]["amount"] == 2000.0 and buys["bond"]["unfilled"] == 0.0
    assert buys["fcf"]["amount"] == 1000.0 and buys["fcf"]["unfilled"] == 0.0
    assert "dividend" not in buys and "value100" not in buys
    assert plan["buys_total"] == 3000.0
    assert plan["funding_total"] == 47000.0
    assert plan["unfunded_total"] == 0.0
    assert plan["cash_remaining"] == 44000.0
    assert plan["targets"] == {"bond": 10000.0, "dividend": 20000.0, "fcf": 5000.0, "value100": 5000.0}

    # 债券高于下限：不卖
    st2 = mk_state([fund_h("hb", "B1", "bond", 15000), fund_h("hd", "D1", "dividend", 20000),
                    fund_h("hf", "F1", "fcf", 5000), fund_h("hv", "V1", "value100", 5000),
                    cash_h("hc", "弹药现金", "ammo_cash", 55000)])
    alloc2 = pa.compute_allocation(st2, quotes)
    plan2 = pa.rebalance_plan(st2, alloc2, quotes)
    assert plan2["sells"] == [] and plan2["buys"] == []
    assert alloc2["bond"]["above_floor"] is True


def test_rebalance_priority_bond_then_others_with_limited_cash():
    # 固定仓：bond 7000(需3000)、dividend 18000(需2000)、fcf 4000(需1000)、value100 8000(卖3000)
    # 弹药现金仅 1000 → 可用 4000：先补债券 3000，再补红利 1000，现金流 1000 补自由现金流
    sig = [["2026-12-25", 1.0]]
    quotes = {c: {"code": c, "name": c, "navs": sig} for c in ("B1", "D1", "F1", "V1", "I1")}
    holdings = [fund_h("hb", "B1", "bond", 7000), fund_h("hd", "D1", "dividend", 18000),
                fund_h("hf", "F1", "fcf", 4000), fund_h("hv", "V1", "value100", 8000),
                cash_h("hc", "弹药现金", "ammo_cash", 1000),
                fund_h("hi", "I1", "ammo_index", 62000)]
    st = mk_state(holdings)
    alloc = pa.compute_allocation(st, quotes)
    assert alloc["total"] == 100000.0
    plan = pa.rebalance_plan(st, alloc, quotes)
    assert [s["bucket"] for s in plan["sells"]] == ["value100"]
    assert plan["sells_total"] == 3000.0
    buys = {b["bucket"]: b for b in plan["buys"]}
    assert buys["bond"]["amount"] == 3000.0 and buys["bond"]["unfilled"] == 0.0
    assert buys["dividend"]["amount"] == 1000.0 and buys["dividend"]["unfilled"] == 1000.0
    assert buys["fcf"]["amount"] == 0.0 and buys["fcf"]["unfilled"] == 1000.0
    assert plan["funding_total"] == 4000.0 and plan["buys_total"] == 4000.0
    assert plan["unfunded_total"] == 2000.0 and plan["cash_remaining"] == 0.0


def test_rebalance_window_quarters():
    assert pa.quarter_key("2026-12-25") == "2026Q4"
    assert pa.quarter_end("2026-12-25") == dt.date(2026, 12, 31)
    w = pa.rebalance_window("2026-12-25", today="2026-12-25")
    assert w["due"] is True and w["quarter"] == "2026Q4"
    assert w["days_to_end"] == 6
    w2 = pa.rebalance_window("2026-12-10", today="2026-12-10")
    assert w2["due"] is False and w2["quarter"] is None
    w3 = pa.rebalance_window("2027-01-03", today="2027-01-03")
    assert w3["due"] is True and w3["quarter"] == "2026Q4"
    w4 = pa.rebalance_window("2027-01-20", today="2027-01-20")
    assert w4["due"] is False
    w5 = pa.rebalance_window("2026-03-31", today="2026-03-31")
    assert w5["due"] is True and w5["quarter"] == "2026Q1"


def test_rebalance_window_uses_today_not_data_asof():
    # 数据基准日 12-11 不在窗口；但今天 12-25 已进入季末窗口，应按今天提醒。
    w = pa.rebalance_window("2026-12-11", today="2026-12-25")
    assert w["due"] is True and w["quarter"] == "2026Q4"
    assert w["days_to_end"] == 6 and w["today"] == "2026-12-25"


# --------------------------------------------------------------------------- 基金自动识别

def test_classify_fund_by_name_and_type():
    market = mk_market(
        mk_idx("IDX_B", "中证500", 20.0, funds=[{"code": "025497", "name": "候选基金"}]),
        mk_idx("CSI930955", "中证红利低波动100", 20.0, type_="策略", group="策略"),
    )
    # 名称优先：即使类型是指数型，红利低波/自由现金流也归固定底仓
    d = pa.classify_fund("016043", "某某中证红利低波动100指数发起式A", "指数型-股票", market)
    assert d["bucket"] == "dividend" and d["index_code"] is None
    d = pa.classify_fund("023917", "某某中证自由现金流指数A", "指数型-股票", market)
    assert d["bucket"] == "fcf"
    # 候选基金清单直接绑定指数
    d = pa.classify_fund("025497", "某某中证A500指数A", "指数型-股票", market)
    assert d["bucket"] == "ammo_index" and d["index_code"] == "IDX_B" and d["matched_by"] == "candidate"
    assert d["child_label"] == "被动" and d["bucket_label"] == "弹药·已投指数"
    # 类型兜底
    d = pa.classify_fund("110017", "某某债券A", "债券型-长债", market)
    assert d["bucket"] == "bond" and d["child_label"] == "底仓"
    assert pa.classify_fund("110015", "某某新兴成长混合A", "混合型-偏股", market)["bucket"] == "ammo_active"
    assert pa.classify_fund("000009", "某某货币A", "货币型-普通货币", market)["bucket"] == "ammo_cash"
    # 没有匹配指数时让用户手选，不猜
    d = pa.classify_fund("000001", "某某中证A500指数A", "指数型-股票", mk_market())
    assert d["bucket"] == "ammo_index" and d["index_code"] is None
    # 无类型信息时按名称关键词判断
    d = pa.classify_fund("110017", "某某纯债债券A", "", market)
    assert d["bucket"] == "bond"


def test_classify_fund_ambiguous_index_is_not_guessed():
    market = mk_market(
        mk_idx("IDX_A", "中证A500", 20.0), mk_idx("IDX_B", "国证A500", 20.0))
    d = pa.classify_fund("000001", "某某A500指数A", "指数型-股票", market)
    assert d["bucket"] == "ammo_index" and d["index_code"] is None
    assert "手动" in d["reason"]


# --------------------------------------------------------------------------- 定投自动记账

def test_dca_external_buy_idempotent_and_pending_nav():
    idx = mk_idx("IDX1", "低估行业", 8.0)
    market = mk_market(idx)
    st = mk_state([fund_h("h1", "025497", "ammo_index", 0.0, "IDX1")],
                  [mk_plan("p1", "h1", "IDX1", "external")])
    # 只有信号日及之前净值 → 待净值，不记账、不标记已处理（严格用信号日之后净值）
    quotes = {"025497": quote("025497", [("2026-12-24", 1.05)])}
    st, events = pa.process_week(st, market, quotes)
    assert st["trades"] == [] and events == []
    assert "p1" not in st["processed"] or ASOF not in st["processed"]["p1"]
    view = pa.build_view(st, market, quotes)
    pv = view["plans"][0]
    assert pv["week_status"] == "pending_nav" and pv["k"] == 3 and pv["amount"] == 350.0

    # 信号日当天净值仍不能用 → 继续待净值
    quotes = {"025497": quote("025497", [("2026-12-24", 1.05), ("2026-12-25", 1.05)])}
    st, events = pa.process_week(st, market, quotes)
    assert st["trades"] == [] and events == []
    assert pa.build_view(st, market, quotes)["plans"][0]["week_status"] == "pending_nav"

    # 信号日之后净值出现 → 买 k=3 份 → 350 元 / 1.10
    quotes = {"025497": quote("025497", [("2026-12-24", 1.05), ("2026-12-25", 1.05),
                                           ("2026-12-28", 1.10)])}
    st, events = pa.process_week(st, market, quotes)
    h = st["holdings"][0]
    assert h["shares"] == pytest.approx(350.0 / 1.10, abs=1e-6)
    assert len(st["trades"]) == 1
    t = st["trades"][0]
    assert t["kind"] == "dca_auto" and t["amount"] == 350.0 and t["nav"] == 1.10
    assert t["date"] == "2026-12-28" and t["meta"]["k"] == 3 and t["meta"]["source"] == "external"
    assert t["meta"]["raw_amount"] == pytest.approx(346.15)
    assert st["processed"]["p1"][ASOF]["action"] == "bought"
    assert any("自动定投记账" in e for e in events)
    assert st["last_events"]["asof"] == ASOF

    # 同一 asof 重复同步 → 不重复买
    shares_before = h["shares"]
    st, events2 = pa.process_week(st, market, quotes)
    assert st["holdings"][0]["shares"] == shares_before
    assert len(st["trades"]) == 1 and events2 == []

    view = pa.build_view(st, market, quotes)
    pv = view["plans"][0]
    assert pv["week_status"] == "bought"
    assert "已自动记账" in pv["message"]

    # 撤销 → 份额回滚；不再次自动买
    undo_st, undone, err = pa.undo_trade(st, t["id"])
    assert err is None and undone["reverted"] is True
    assert undo_st["holdings"][0]["shares"] == pytest.approx(0.0, abs=1e-6)
    undo_st, events3 = pa.process_week(undo_st, market, quotes)
    assert len(undo_st["trades"]) == 1 and events3 == []
    pv2 = pa.build_view(undo_st, market, quotes)["plans"][0]
    assert pv2["week_status"] == "undone"
    _, _, err2 = pa.undo_trade(undo_st, t["id"])
    assert err2 is not None


def test_dca_no_buy_and_stale_and_paused():
    # p=25 → 不买，记为 none 且不产生交易
    market = mk_market(mk_idx("IDX1", "行业", 25.0))
    st = mk_state([fund_h("h1", "025497", "ammo_index", 0.0, "IDX1")],
                  [mk_plan("p1", "h1", "IDX1")])
    quotes = {"025497": quote("025497", [("2026-12-25", 1.0)])}
    st, events = pa.process_week(st, market, quotes)
    assert st["trades"] == [] and events == []
    assert st["processed"]["p1"][ASOF]["action"] == "none"
    assert pa.build_view(st, market, quotes)["plans"][0]["week_status"] == "none"

    # 估值日期过旧 → 不出信号、不标记；计划视图 no_data
    stale_market = mk_market(mk_idx("IDX1", "行业", 5.0, vdate="2026-12-01"))
    st2 = mk_state([fund_h("h1", "025497", "ammo_index", 0.0, "IDX1")],
                   [mk_plan("p1", "h1", "IDX1")])
    st2, _ = pa.process_week(st2, stale_market, quotes)
    assert st2["trades"] == [] and not st2["processed"].get("p1")
    pv = pa.build_view(st2, stale_market, quotes)["plans"][0]
    assert pv["week_status"] == "no_data" and pv["fresh"] is False

    # 暂停的计划不自动买，也不写入 processed
    st3 = mk_state([fund_h("h1", "025497", "ammo_index", 0.0, "IDX1")],
                   [mk_plan("p1", "h1", "IDX1", active=False)])
    st3, _ = pa.process_week(st3, market, quotes)
    assert st3["trades"] == [] and not st3["processed"].get("p1")
    assert pa.build_view(st3, market, quotes)["plans"][0]["week_status"] == "paused"


def test_new_plan_starts_next_data_week_not_retroactive():
    idx = mk_idx("IDX1", "低估行业", 8.0)
    market = mk_market(idx)
    quotes = {"025497": quote("025497", [("2026-12-24", 1.05), ("2026-12-25", 1.05),
                                           ("2026-12-28", 1.10), ("2027-01-04", 1.20)])}
    st = mk_state([fund_h("h1", "025497", "ammo_index", 0.0, "IDX1")],
                  [mk_plan("p1", "h1", "IDX1", start_asof=ASOF)])
    # 创建当周（asof == start_asof）不追溯：不买、不写 processed
    st, events = pa.process_week(st, market, quotes)
    assert st["trades"] == [] and events == [] and not st["processed"].get("p1")
    pv = pa.build_view(st, market, quotes)["plans"][0]
    assert pv["week_status"] == "pending_start" and pv["week_label"] == "下周生效"
    assert "不追溯" in pv["message"]

    # 下一数据周才生效：2027-01-01 的信号用之后第一条净值 2027-01-04 记账
    next_market = mk_market(mk_idx("IDX1", "低估行业", 8.0, vdate="2027-01-01"),
                            asof="2027-01-01")
    st, events = pa.process_week(st, next_market, quotes)
    assert len(st["trades"]) == 1
    t = st["trades"][0]
    assert t["date"] == "2027-01-04" and t["meta"]["week"] == "2027-01-01"
    assert t["amount"] == 350.0 and any("自动定投记账" in e for e in events)


def test_wait_unit_when_a0_missing_never_shows_zero_yuan_buy():
    market = mk_market(mk_idx("IDX1", "低估行业", 8.0))
    quotes = {"025497": quote("025497", [("2026-12-28", 1.10)])}
    st = mk_state([fund_h("h1", "025497", "ammo_index", 0.0, "IDX1")],
                  [mk_plan("p1", "h1", "IDX1")], a0=0.0)
    st, events = pa.process_week(st, market, quotes)
    assert st["trades"] == [] and events == [] and not st["processed"].get("p1")
    view = pa.build_view(st, market, quotes)
    pv = view["plans"][0]
    assert pv["week_status"] == "wait_unit" and pv["week_label"] == "待设每份基数"
    assert pv["k"] == 3 and pv["amount"] == 0.0
    assert "0 元" not in pv["message"] and "设置每份基数" in pv["message"]
    sig = view["signals"][0]
    assert sig["status"] == "wait_unit" and sig["status_label"] == "待设每份基数"
    assert sig["k"] == 3 and sig["amount"] == 0.0
    assert "还没设置每份基数" in sig["message"] and "≈ 0" not in sig["message"]
    # 未设 U 只影响低估买入档；p>20 的持有/卖出不依赖金额换算，不能误显示“待设基数”。
    hold_st = mk_state([fund_h("h2", "025498", "ammo_index", 100.0, "IDX2")],
                       [mk_plan("p2", "h2", "IDX2")], a0=0.0)
    hold_view = pa.build_view(hold_st, mk_market(mk_idx("IDX2", "正常持有", 30.0)),
                              {"025498": quote("025498", [("2026-12-25", 1.0)])})
    hold_sig = hold_view["signals"][0]
    assert hold_sig["status"] == "hold" and hold_sig["status_label"] == "持有不动"
    assert hold_sig["k"] == 0 and hold_sig["amount"] == 0.0
    assert hold_view["plans"][0]["week_status"] != "wait_unit"
    # 页面估值池带 fresh 标记，过期指数用于前端警示
    stale = pa.build_view(
        pa.default_state(),
        mk_market(mk_idx("OLD", "旧指数", 9.4, type_="行业", hist="近10年",
                         vdate="2024-09-06")),
        {})["universe"][0]
    assert stale["fresh"] is False and stale["history_label"] == "近10年"


def test_a0_auto_locks_quarterly_then_relocks_next_quarter():
    idx = mk_idx("IDX1", "低估行业", 8.0)  # k=3
    market = mk_market(idx)
    # 最新净值 12-28 为 1.10 × 100000 份 = 当前总资产 110000；旧 initial_asset=999 应被忽略
    st = mk_state([fund_h("h1", "025497", "ammo_index", 100000.0, "IDX1")],
                  [mk_plan("p1", "h1", "IDX1")], a0=999.0, a0_mode="auto")
    quotes = {"025497": quote("025497", [("2026-12-25", 1.0), ("2026-12-28", 1.10)])}
    # 视图先按当前总资产 110000 算 U≈126.92 → 3份 380.77 → 380 元
    view0 = pa.build_view(st, market, quotes)
    assert view0["unit"]["a0_mode"] == "auto" and view0["unit"]["a0"] == 110000.0
    assert view0["plans"][0]["amount"] == 380.0
    assert view0["unit"]["a0_locked"] is False and view0["unit"]["a0_quarter"] == "2026Q4"
    # 本季首个处理的周按当时总资产锁定 A0；买入 380 元 / 1.10 份后季内不改基数
    st, events = pa.process_week(st, market, quotes)
    t = st["trades"][0]
    assert t["amount"] == 380.0 and t["date"] == "2026-12-28"
    assert st["settings"]["a0_mode"] == "auto"
    assert st["a0_lock"] == {"quarter": "2026Q4", "a0": 110000.0}
    assert st["settings"]["initial_asset"] == pytest.approx(110000.0, abs=0.02)
    assert t["meta"]["a0"] == pytest.approx(110000.0) and t["meta"]["a0_locked"] is True
    assert t["meta"]["a0_quarter"] == "2026Q4"
    # 同季总资产变成 110380（含买入），仍用锁定的 110000，不随净值/买入复算
    view1 = pa.build_view(st, market, quotes)
    assert view1["unit"]["a0"] == pytest.approx(110000.0, abs=0.02)
    assert view1["unit"]["a0_locked"] is True
    assert view1["unit"]["unit"] == pytest.approx(110000.0 * 0.005 * 12 / 52, abs=0.01)
    # 下一季首个数据周：按当时总资产 110380 重锁，第二周视情况使用新 A0
    market2 = mk_market(mk_idx("IDX1", "低估行业", 30.0, vdate="2027-01-08"), asof="2027-01-08")
    preview2 = pa.build_view(st, market2, quotes)
    assert preview2["unit"]["a0"] == pytest.approx(110380.0, abs=0.02)
    assert preview2["unit"]["a0_locked"] is False and preview2["unit"]["a0_quarter"] == "2027Q1"
    st, _ = pa.process_week(st, market2, quotes)
    assert st["a0_lock"] == {"quarter": "2027Q1", "a0": 110380.0}
    assert st["settings"]["initial_asset"] == pytest.approx(110380.0, abs=0.02)
    view2 = pa.build_view(st, market2, quotes)
    assert view2["unit"]["a0"] == pytest.approx(110380.0, abs=0.02)
    assert view2["unit"]["a0_locked"] is True and view2["unit"]["a0_quarter"] == "2027Q1"


def test_a0_auto_zero_total_warns_without_asking_for_old_fixed_a0():
    market = mk_market(mk_idx("IDX1", "低估行业", 8.0))
    st = pa.default_state()
    view = pa.build_view(st, market, {})
    assert view["unit"]["a0_mode"] == "auto" and view["unit"]["unit"] == 0.0
    assert any("A0 每季度按当时总资产锁定" in x for x in view["warnings"])
    assert not any("还没设置每份基数" in x for x in view["warnings"])


def test_dca_ammo_source_partial_and_no_ammo():
    idx = mk_idx("IDX1", "低估行业", 8.0)  # k=3 → 350 元
    market = mk_market(idx)
    quotes = {
        "025497": quote("025497", [("2026-12-28", 1.10)]),
        "020001": quote("020001", [("2026-12-28", 1.00)]),
    }
    # 弹药现金只有 300 元 < 350 → 部分买入 300 元；弹药份额扣 300
    holdings = [fund_h("ha", "020001", "ammo_cash", 300.0),
                fund_h("h1", "025497", "ammo_index", 0.0, "IDX1")]
    st = mk_state(holdings, [mk_plan("p1", "h1", "IDX1", "ammo", ammo="ha")])
    st, events = pa.process_week(st, market, quotes)
    hmap = {h["id"]: h for h in st["holdings"]}
    assert hmap["ha"]["shares"] == pytest.approx(0.0, abs=1e-6)
    assert hmap["h1"]["shares"] == pytest.approx(300.0 / 1.10, abs=1e-6)
    t = st["trades"][0]
    assert t["amount"] == 300.0 and t["meta"]["partial"] is True and t["meta"]["source"] == "ammo"
    assert st["processed"]["p1"][ASOF]["partial"] is True
    assert any("部分买入" in e for e in events)
    # 撤销同时回滚弹药与买入
    st_undo, _, err = pa.undo_trade(st, t["id"])
    assert err is None
    hmap2 = {h["id"]: h for h in st_undo["holdings"]}
    assert hmap2["ha"]["shares"] == pytest.approx(300.0, abs=1e-6)
    assert hmap2["h1"]["shares"] == pytest.approx(0.0, abs=1e-6)

    # 完全没有弹药现金 → skipped_no_ammo，记录后本周不再重复尝试
    st2 = mk_state([fund_h("h1", "025497", "ammo_index", 0.0, "IDX1")],
                   [mk_plan("p1", "h1", "IDX1", "ammo")])
    st2, events2 = pa.process_week(st2, market, quotes)
    assert st2["trades"] == []
    assert st2["processed"]["p1"][ASOF]["action"] == "skipped_no_ammo"
    pv = pa.build_view(st2, market, quotes)["plans"][0]
    assert pv["week_status"] == "no_ammo"


def test_dca_ammo_pro_rata_across_cash_holdings():
    idx = mk_idx("IDX1", "低估行业", 3.0)  # k=5 → 580 元
    market = mk_market(idx)
    quotes = {"025497": quote("025497", [("2026-12-28", 1.0)]),
              "020001": quote("020001", [("2026-12-28", 1.0)]),
              "020002": quote("020002", [("2026-12-28", 1.0)])}
    holdings = [fund_h("ha", "020001", "ammo_cash", 600.0),
                fund_h("hb", "020002", "ammo_cash", 400.0),
                cash_h("hc", "手头现金", "ammo_cash", 0.0),
                fund_h("h1", "025497", "ammo_index", 0.0, "IDX1")]
    st = mk_state(holdings, [mk_plan("p1", "h1", "IDX1", "ammo")])  # 不指定 ammo_holding_id → 按比例
    st, _ = pa.process_week(st, market, quotes)
    hmap = {h["id"]: h for h in st["holdings"]}
    # 总弹药 1000，需要 580 → 按市值比例从 600/400 扣 348/232
    assert hmap["ha"]["shares"] == pytest.approx(252.0, abs=1e-4)
    assert hmap["hb"]["shares"] == pytest.approx(168.0, abs=1e-4)
    assert hmap["hc"]["amount"] == 0.0
    assert hmap["h1"]["shares"] == pytest.approx(580.0, abs=1e-4)


# --------------------------------------------------------------------------- 高估卖出计划

def test_sell_plan_flow_pause_clear_and_undo():
    quotes = {"110020": quote("110020", [("2026-12-25", 1.20)])}
    holdings = [fund_h("h1", "110020", "ammo_index", 1000.0, "IDX1"),
                cash_h("hc", "弹药现金", "ammo_cash", 500.0)]
    st = mk_state(holdings)
    market = mk_market(mk_idx("IDX1", "高估行业", 85.0))
    st, events = pa.process_week(st, market, quotes)
    sp = st["sell_plans"]["IDX1"]
    assert sp["basis"] == 1200.0 and sp["left"] == 6 and sp["started"] == ASOF
    assert any("首次进入高估" in e for e in events)
    # 同周重复同步不再新建/不改基数
    st, _ = pa.process_week(st, market, quotes)
    assert st["sell_plans"]["IDX1"]["basis"] == 1200.0 and st["sell_plans"]["IDX1"]["left"] == 6
    sig = pa.build_view(st, market, quotes)["signals"][0]
    assert sig["status"] == "sell_pending"
    assert sig["week_no"] == 1 and sig["left"] == 6 and sig["slice"] == 200.0

    # 记录本周卖出 S/6=200 元：卖 200/1.2 份；回款入现金 500→700；left 6→5
    st, trade, err = pa.confirm_sell(st, market, quotes, "IDX1")
    assert err is None and trade["kind"] == "sell_confirm" and trade["amount"] == 200.0
    hmap = {h["id"]: h for h in st["holdings"]}
    assert hmap["h1"]["shares"] == pytest.approx(1000 - 200 / 1.2, abs=1e-4)
    assert hmap["hc"]["amount"] == 700.0
    assert st["sell_plans"]["IDX1"]["left"] == 5
    assert trade["meta"]["week_no"] == 1
    sig = pa.build_view(st, market, quotes)["signals"][0]
    assert sig["status"] == "sell_pending" and sig["week_no"] == 2 and sig["left"] == 5

    # p 落到 80 以下 → 暂停，不重置；不能确认卖出；计划视图也暂停
    market2 = mk_market(mk_idx("IDX1", "高估行业", 70.0))
    st, events2 = pa.process_week(st, market2, quotes)
    assert events2 == []
    assert st["sell_plans"]["IDX1"]["left"] == 5
    sig2 = pa.build_view(st, market2, quotes)["signals"][0]
    assert sig2["status"] == "sell_paused" and sig2["left"] == 5
    _, _, err2 = pa.confirm_sell(st, market2, quotes, "IDX1")
    assert err2 is not None

    # 回到 ≥80 → 继续卖，直到 6 周卖完
    st, _ = pa.process_week(st, market, quotes)
    assert st["sell_plans"]["IDX1"]["left"] == 5
    for _ in range(5):
        st, t, err = pa.confirm_sell(st, market, quotes, "IDX1")
        assert err is None and t is not None
    assert st["sell_plans"]["IDX1"]["left"] == 0
    hmap = {h["id"]: h for h in st["holdings"]}
    assert hmap["h1"]["shares"] == pytest.approx(0.0, abs=1e-4)
    sig3 = pa.build_view(st, market, quotes)["signals"][0]
    assert sig3["status"] == "sell_done"
    _, _, err3 = pa.confirm_sell(st, market, quotes, "IDX1")
    assert err3 is not None

    # 撤销最后一笔卖出：left 0→1，份额/回款还原，状态回到 sell_pending
    last_trade = st["trades"][-1]
    st, undone, err = pa.undo_trade(st, last_trade["id"])
    assert err is None and undone["reverted"]
    assert st["sell_plans"]["IDX1"]["left"] == 1
    hmap = {h["id"]: h for h in st["holdings"]}
    assert hmap["h1"]["shares"] > 0
    assert hmap["hc"]["amount"] == pytest.approx(1500.0, abs=1e-4)
    assert pa.build_view(st, market, quotes)["signals"][0]["status"] == "sell_pending"

    # 买入档触发 → 卖出计划清零
    market3 = mk_market(mk_idx("IDX1", "高估行业", 15.0))
    st, events3 = pa.process_week(st, market3, quotes)
    assert "IDX1" not in st["sell_plans"]
    assert any("卖出计划清零" in e for e in events3)


def test_sell_confirm_requires_ammo_bond_fund_when_none():
    """没有「弹药·债券基金」时不再自动建现金占位：卖出回款必须有场外债基接收。"""
    quotes = {"110020": quote("110020", [("2026-12-25", 1.20)])}
    st = mk_state([fund_h("h1", "110020", "ammo_index", 1000.0, "IDX1")])
    market = mk_market(mk_idx("IDX1", "高估行业", 85.0))
    st, _ = pa.process_week(st, market, quotes)
    before = copy.deepcopy(st)
    st2, trade, err = pa.confirm_sell(st, market, quotes, "IDX1")
    assert err is not None and "弹药·债券基金" in err
    assert trade is None
    assert st2["holdings"] == before["holdings"]
    assert not any(h["kind"] == "cash" for h in st2["holdings"])
    assert [t for t in st2["trades"]] == [t for t in before["trades"]]


def test_sell_confirm_goes_to_ammo_bond_fund():
    """有弹药·债券基金时：按最新净值把回款折算成该基金份额。"""
    quotes = {"110020": quote("110020", [("2026-12-25", 1.20)]),
              "110021": quote("110021", [("2026-12-25", 2.00)])}
    st = mk_state([fund_h("h1", "110020", "ammo_index", 1000.0, "IDX1"),
                   fund_h("hb", "110021", "ammo_cash", 800.0)])
    market = mk_market(mk_idx("IDX1", "高估行业", 85.0))
    st, _ = pa.process_week(st, market, quotes)
    st, trade, err = pa.confirm_sell(st, market, quotes, "IDX1")
    assert err is None and trade is not None
    hmap = {h["id"]: h for h in st["holdings"]}
    assert hmap["h1"]["shares"] == pytest.approx(1000 - 200 / 1.2, abs=1e-4)
    assert hmap["hb"]["shares"] == pytest.approx(800 + 200 / 2.0, abs=1e-4)
    assert {h["bucket"] for h in st["holdings"]} == {"ammo_index", "ammo_cash"}
    assert not any(h["kind"] == "cash" for h in st["holdings"])
    assert "基金110021" in trade["meta"]["proceeds_to"]


# --------------------------------------------------------------------------- 保存校验 / 视图

def test_merge_editable_validation_and_cleanup():
    existing = pa.default_state()
    holdings = [fund_h("h1", "025497", "ammo_index", 0.0, "IDX1"),
                cash_h("hc", "现金", "ammo_cash", 100.0),
                fund_h("hb", "110020", "bond", 500.0)]
    plans = [mk_plan("p1", "h1", "IDX1", "ammo", ammo="hc")]
    merged, errs = pa.merge_editable(existing, {
        "holdings": holdings, "plans": plans,
        "settings": {"initial_asset": 100000, "unit_override": "", "quarter_done": "2026Q4"},
    })
    assert errs == []
    assert len(merged["holdings"]) == 3 and merged["plans"][0]["ammo_holding_id"] == "hc"
    assert merged["settings"]["initial_asset"] == 100000.0 and merged["settings"]["unit_override"] is None
    assert merged["settings"]["quarter_done"] == "2026Q4"

    # 非法输入
    bad, errs2 = pa.merge_editable(existing, {
        "holdings": [{"id": "h1", "kind": "fund", "code": "abc", "bucket": "ammo_index", "shares": 1}],
        "settings": {"initial_asset": -5, "unit_override": -1},
    })
    assert any("6 位数字" in e for e in errs2)
    assert any("A0" in e for e in errs2)
    assert any("自定义每份基数" in e for e in errs2)

    # 同一指数两个进行中计划 → 报错（第二个被跳过）
    plans_dup = [mk_plan("p1", "h1", "IDX1"), mk_plan("p2", "h1", "IDX1")]
    _, errs3 = pa.merge_editable(existing, {"holdings": holdings[:1], "plans": plans_dup})
    assert any("同一指数" in e for e in errs3)

    # 计划绑定非 ammo_index 持仓 → 报错
    _, errs4 = pa.merge_editable(existing, {"holdings": holdings, "plans": [mk_plan("p9", "hb", "IDX1")]})
    assert any("弹药·已投指数" in e for e in errs4)

    # 持仓删除后，旧计划/卖出计划/processed 自动清理
    prev = copy.deepcopy(merged)
    prev["sell_plans"] = {"IDX1": {"basis": 1000, "left": 2}}
    prev["processed"] = {"p1": {ASOF: {"action": "none"}}}
    merged2, errs5 = pa.merge_editable(prev, {"holdings": [holdings[1], holdings[2]], "plans": plans})
    assert errs5 == []
    assert merged2["plans"] == [] and merged2["sell_plans"] == {} and merged2["processed"] == {}
    assert merged2["trades"] == prev["trades"]  # 交易历史保留

    # 持仓缺省 index，但计划带 index → 自动回填到持仓
    merged3, errs6 = pa.merge_editable(existing, {
        "holdings": [fund_h("h1", "025497", "ammo_index", 0.0, None)],
        "plans": [mk_plan("p1", "h1", "IDX1")],
    })
    assert errs6 == [] and merged3["holdings"][0]["index_code"] == "IDX1"


def test_merge_editable_a0_mode_validation():
    st = pa.default_state()
    assert st["settings"]["a0_mode"] == "auto"
    st2, errs = pa.merge_editable(st, {"settings": {"a0_mode": "fixed", "initial_asset": 50000}})
    assert errs == [] and st2["settings"]["a0_mode"] == "fixed"
    assert st2["settings"]["initial_asset"] == 50000.0
    st3, errs = pa.merge_editable(st2, {"settings": {"a0_mode": "weird"}})
    assert any("A0 口径" in e for e in errs)
    assert st3["settings"]["a0_mode"] == "fixed"
    st4, errs = pa.merge_editable(st2, {"settings": {"a0_mode": "auto"}})
    assert errs == [] and st4["settings"]["a0_mode"] == "auto"


def test_build_view_warnings_and_empty():
    market = mk_market(
        mk_idx("IDX1", "低估行业", 8.0),
        mk_idx("IDX2", "无信号指数", 50.0),
    )
    st = mk_state([fund_h("h1", "025497", "ammo_index", 100.0, "IDX1"),
                   fund_h("h2", "110020", "bond", 100.0),
                   fund_h("h3", "110021", "bond", 100.0),
                   fund_h("h4", "110022", "ammo_index", 100.0, None)])
    # 025497 缺净值、110020/110021/110022 有净值
    quotes = {c: quote(c, [("2026-12-25", 1.0)]) for c in ("110020", "110021", "110022")}
    view = pa.build_view(st, market, quotes)
    w = view["warnings"]
    assert any("缺少最新净值" in x and "025497" in x for x in w)
    # 同一大类多只基金不告警（按金额合计即可），避免提示刷屏
    assert not any("只基金" in x or "只保留 1 只" in x for x in w)
    assert any("未绑定跟踪指数" in x for x in w)
    assert not any("每份基数" in x for x in w)  # A0 已设
    assert view["allocation"]["missing"][0]["code"] == "025497"
    # 空状态不应报错
    empty_view = pa.build_view(pa.default_state(), market, {})
    assert empty_view["allocation"]["total"] == 0.0
    assert empty_view["signals"] == [] and empty_view["plans"] == []
    assert any("每份金额 U" in x for x in empty_view["warnings"])
    ulist = {u["code"]: u["held"] for u in empty_view["universe"]}
    assert ulist == {"IDX1": False, "IDX2": False}
    assert {u["code"]: u["fresh"] for u in empty_view["universe"]} == {"IDX1": True, "IDX2": True}


def test_unit_tiers_and_view_quarter_metadata():
    market = mk_market(mk_idx("IDX1", "低估行业", 8.0),
                       asof="2026-12-25")
    st = mk_state([fund_h("h1", "025497", "ammo_index", 100.0, "IDX1")],
                  [mk_plan("p1", "h1", "IDX1")])
    view = pa.build_view(st, market, {"025497": quote("025497", [("2026-12-25", 1.0)])},
                         today=ASOF)
    assert view["unit"]["unit"] == pytest.approx(115.3846, abs=1e-3)
    assert {t["k"]: t["amount"] for t in view["unit"]["tiers"]} == {5: 580.0, 3: 350.0, 2: 230.0, 1: 120.0}
    assert view["quarter"]["due"] is True and view["quarter"]["quarter"] == "2026Q4"
    # 信号为 buy，已设计划提示
    sig = view["signals"][0]
    assert sig["status"] == "buy" and sig["k"] == 3 and sig["amount"] == 350.0
    assert "已设定投计划" in sig["message"]
    # universe 包含所有指数，并标出已添加；不再给未添加指数出买卖建议
    assert {u["code"] for u in view["universe"]} == {"IDX1"}
    assert view["universe"][0]["held"] is True
    assert "recommendations" not in view


def test_merge_editable_auto_plan_when_adding_index_holding():
    existing = pa.default_state()
    holdings = [fund_h("h1", "025497", "ammo_index", 10.0, "IDX1")]
    merged, errs = pa.merge_editable(existing, {
        "holdings": holdings, "plans": [],
        "auto_plan_holding_id": "h1", "auto_plan_asof": "2026-12-25T00:00:00",
    })
    assert errs == []
    assert len(merged["plans"]) == 1
    p = merged["plans"][0]
    assert p["holding_id"] == "h1" and p["index_code"] == "IDX1"
    assert p["source"] == "external" and p["active"] is True
    assert p["start_asof"] == "2026-12-25"
    assert p["exec_mode"] == "custom" and p["custom_freq"] == "weekly" and p["custom_amount"] == 0.0

    # 同一指数已有活跃计划 → 不重复创建
    merged2, errs2 = pa.merge_editable(merged, {
        "holdings": holdings, "plans": merged["plans"],
        "auto_plan_holding_id": "h1", "auto_plan_asof": "2026-12-25",
    })
    assert errs2 == [] and len(merged2["plans"]) == 1

    # 非指数基金不建计划
    merged3, errs3 = pa.merge_editable(existing, {
        "holdings": [fund_h("hb", "110020", "bond", 100.0)],
        "plans": [], "auto_plan_holding_id": "hb", "auto_plan_asof": "2026-12-25",
    })
    assert errs3 == [] and merged3["plans"] == []


# --------------------------------------------------------------------------- SQ40：按参与只数 N 定每只每份基数

def _sq40_state(n_plans, *, a0=56993.0, p=30.0, start_asof="2026-12-18"):
    hs = [fund_h(f"h{i}", f"02549{i}", "ammo_index", 0.0, f"IDX{i}") for i in range(1, n_plans + 1)]
    # 新口径 A0 = 当前总资产：用一笔基准资产占位，使 total_before == a0（不参与定投、不占弹药）
    hs.append(cash_h("hA0", "基准资产", "ammo_active", a0))
    plans = [mk_plan(f"p{i}", f"h{i}", f"IDX{i}", start_asof=start_asof) for i in range(1, n_plans + 1)]
    st = mk_state(hs, plans, a0=100000.0, a0_mode="auto", dca_mode="sq40")
    market = mk_market(*[mk_idx(f"IDX{i}", f"测试{i}", p) for i in range(1, n_plans + 1)])
    return st, market


def test_sq40_unit_formula_scales_sublinearly_and_clamps():
    a0 = 56993.0
    totals = []
    for n in range(1, 10):
        st, _ = _sq40_state(n, a0=a0)
        u = pa.effective_unit_info(st, st["settings"], ASOF, total=a0)
        eff = max(3, min(8, n))
        base = a0 * 0.004 / math.sqrt(eff)
        weekly = base * 12 / 52
        assert u["dca_mode"] == "sq40" and u["a0"] == pytest.approx(a0)
        assert u["formula"] == "A0 × 0.4% ÷ √N × 12 / 52"
        assert u["unit"] == pytest.approx(weekly, abs=1e-3)
        assert u["sq40"]["n"] == eff and u["sq40"]["n_raw"] == n
        assert u["sq40"]["base_monthly"] == pytest.approx(base, abs=0.01)
        tiers = {t["k"]: t["amount"] for t in u["tiers"]}
        assert tiers == {k: pa.round_to_10(weekly * k) for k in (5, 3, 2, 1)}
        # 每只月基数随 N 下降（√N 分母）；总盘子（全 1 份）= N×b ∝ √N，严格次线性
        totals.append(n * base)
    for n in (3, 4, 5, 6, 7, 8):
        assert totals[n - 1] < totals[n], "N 增加时总投入应增加（不是减少）"
    assert totals[7] / totals[2] == pytest.approx(math.sqrt(8 / 3), rel=1e-9)
    assert totals[7] / totals[2] < 8 / 3, "总投入随 N 增长必须低于线性"
    # N 个 1 份合计 ÷ N = 每只 1 份，随 N 递减
    per = [totals[n - 1] / n for n in range(3, 9)]
    assert all(per[i] > per[i + 1] for i in range(5))


def test_sq40_participants_only_count_active_started_ammo_plans():
    st, _ = _sq40_state(6, a0=56993.0)
    st["plans"][0]["active"] = False          # 暂停 → 不计 N
    st["plans"][1]["start_asof"] = ASOF        # 刚创建/未过生效周 → 不计 N
    st["holdings"][2]["bucket"] = "ammo_active"  # 非 ammo_index 持仓不计（真实状态不允许）
    assert pa._sq40_participants(st, ASOF) == (3, 3)
    st["plans"][3]["active"] = False
    st["plans"][4]["active"] = False
    n_eff, n_raw = pa._sq40_participants(st, ASOF)
    assert n_raw == 1 and n_eff == 3, "参与只数少于 3 时按 N=3 保底，原始只数留给页面提示"


def test_sq40_is_default_and_classic_still_supported():
    assert pa.default_settings()["dca_mode"] == "sq40"
    assert pa.default_settings()["sq40_a0"] == 0.0
    st, _ = _sq40_state(4, a0=56993.0)
    u = pa.effective_unit_info(st, st["settings"], ASOF, total=56993.0)
    assert u["dca_mode"] == "sq40" and u["a0"] == pytest.approx(56993.0)
    assert u["sq40"]["base_monthly"] == pytest.approx(56993.0 * 0.004 / 2, abs=0.01)
    # 旧版 classic 仍可显式选择：沿用现行 U 公式与 override
    st["settings"]["dca_mode"] = "classic"
    st["settings"]["a0_mode"] = "fixed"
    u = pa.effective_unit_info(st, st["settings"], ASOF, total=999999.0)
    assert u["dca_mode"] == "classic" and "sq40" not in u
    assert u["unit"] == pytest.approx(100000 * 0.005 * 12 / 52, abs=1e-4)
    # classic override 可用；SQ40 忽略 unit_override，只按“当前总资产×0.4%÷√N”
    st["settings"]["unit_override"] = 500.0
    assert pa.effective_unit_info(st, st["settings"], ASOF)["unit"] == pytest.approx(500.0, abs=0.01)
    st["settings"]["dca_mode"] = "sq40"
    assert pa.effective_unit_info(st, st["settings"], ASOF, total=56993.0)["unit"] == pytest.approx(
        56993.0 * 0.004 / 2 * 12 / 52, abs=1e-3)


def test_sq40_a0_previews_current_total_then_locks_quarter_and_ignores_legacy_inputs():
    st, market = _sq40_state(4, a0=56993.0)
    st["settings"]["a0_mode"] = "fixed"
    st["settings"]["initial_asset"] = 12345.0
    st["settings"]["sq40_a0"] = 777.0
    st["settings"]["unit_override"] = 500.0
    u = pa.effective_unit_info(st, st["settings"], ASOF, total=999999.0)
    assert u["a0"] == pytest.approx(999999.0) and u["a0_mode"] == "auto"
    assert u["a0_locked"] is False and u["a0_quarter"] == "2026Q4"
    assert u["source"] == "sq40" and u["override"] is None
    assert u["unit"] == pytest.approx(999999.0 * 0.004 / 2 * 12 / 52, abs=1e-3)
    assert u["sq40"]["n"] == 4
    # 未锁定前是预览：可随当前总资产变化（旧 sq40_a0/initial_asset 仍不生效）
    u2 = pa.effective_unit_info(st, st["settings"], ASOF, total=50000.0)
    assert u2["a0"] == pytest.approx(50000.0)
    assert u2["unit"] == pytest.approx(50000.0 * 0.004 / 2 * 12 / 52, abs=1e-3)
    assert u2["unit"] < u["unit"] and u2["sq40"]["base_monthly"] < u["sq40"]["base_monthly"]
    # 首个处理周按当时总资产 56993 锁定，之后同季即使总资产变 999999 也沿用锁定值
    st, _ = pa.process_week(st, market, {})
    assert st["a0_lock"] == {"quarter": "2026Q4", "a0": 56993.0}
    u3 = pa.effective_unit_info(st, st["settings"], ASOF, total=999999.0)
    assert u3["a0"] == pytest.approx(56993.0) and u3["a0_locked"] is True
    assert u3["unit"] == pytest.approx(56993.0 * 0.004 / 2 * 12 / 52, abs=1e-3)
    assert u3["a0_mode"] == "auto" and u3["source"] == "sq40" and u3["override"] is None


def test_sq40_process_week_monthly_n_lock_and_new_month():
    w1, w2, w3 = "2026-12-04", "2026-12-11", "2027-01-08"
    st, _ = _sq40_state(4, a0=56993.0, p=30.0, start_asof="2026-11-27")
    m1 = mk_market(mk_idx("IDX1", "测试1", 8.0, vdate=w1),
                   *[mk_idx(f"IDX{i}", f"测试{i}", 30.0, vdate=w1) for i in range(2, 5)], asof=w1)
    q = {"025491": quote("025491", [("2026-12-07", 1.0)])}
    st, events = pa.process_week(st, m1, q)
    base4 = 56993.0 * 0.004 / math.sqrt(4)
    raw = base4 * 12 / 52 * 3                     # k=3 @ p=8
    weekly4 = base4 * 12 / 52
    assert raw == pytest.approx(78.913, abs=0.01)
    assert st["trades"][-1]["amount"] == pa.round_to_10(raw) == 80.0
    t = st["trades"][-1]
    assert t["meta"]["dca_mode"] == "sq40" and t["meta"]["sq40_n"] == 4
    assert t["meta"]["a0"] == pytest.approx(56993.0)
    assert t["meta"]["base_monthly"] == pytest.approx(base4, abs=0.01)
    assert t["meta"]["unit"] == pytest.approx(weekly4, abs=1e-3)
    assert st["sq40"] == {"month": "2026-12", "n": 4, "n_raw": 4}
    total_after_1 = 56993.0 + 80.0                 # 外部资金买入后总资产增加
    assert st["a0_lock"] == {"quarter": "2026Q4", "a0": 56993.0}
    assert st["settings"]["initial_asset"] == pytest.approx(56993.0, abs=0.01)
    assert t["meta"]["a0_quarter"] == "2026Q4" and t["meta"]["a0_locked"] is True

    # 月中新进第 5 只（计划生效），N 按月初锁定的 4 算，不立刻改基数
    st["holdings"].append(fund_h("h5", "025495", "ammo_index", 0.0, "IDX5"))
    st["plans"].append(mk_plan("p5", "h5", "IDX5", start_asof="2026-12-04"))
    m2 = mk_market(*[mk_idx(f"IDX{i}", f"测试{i}", 30.0, vdate=w2) for i in range(1, 6)], asof=w2)
    q2 = {"025491": quote("025491", [("2026-12-14", 1.0)])}
    st, _ = pa.process_week(st, m2, q2)
    assert st["trades"] == [t], "p=30 不买，只有第一周那一笔"
    assert st["sq40"]["n"] == 4 and st["sq40"]["n_raw"] == 5  # N 锁 4；参与只数实时 5
    u_mid = pa.effective_unit_info(st, st["settings"], w2, total=total_after_1)
    assert u_mid["sq40"]["n"] == 4 and u_mid["sq40"]["n_raw"] == 5 and u_mid["sq40"]["locked"] is True
    assert u_mid["a0"] == pytest.approx(56993.0) and u_mid["a0_locked"] is True
    assert u_mid["a0_quarter"] == "2026Q4"
    assert st["settings"]["initial_asset"] == pytest.approx(56993.0, abs=0.01)
    assert st["processed"]["p5"][w2]["action"] == "none"

    # 新月首个数据周：按当前 5 只重算 N，下一周每只基数上调
    m3 = mk_market(mk_idx("IDX5", "测试5", 8.0, vdate=w3),
                   *[mk_idx(f"IDX{i}", f"测试{i}", 30.0, vdate=w3) for i in range(1, 5)], asof=w3)
    q3 = {"025491": quote("025491", [("2027-01-11", 1.0)]),
          "025495": quote("025495", [("2027-01-11", 1.0)])}
    st, _ = pa.process_week(st, m3, q3)
    assert st["sq40"] == {"month": "2027-01", "n": 5, "n_raw": 5}
    # 跨入新季：A0 按新季首个数据周的总资产（含第一笔 80 元买入）重锁，不是旧 fixed sq40_a0
    assert st["a0_lock"] == {"quarter": "2027Q1", "a0": total_after_1}
    base5 = total_after_1 * 0.004 / math.sqrt(5)
    assert st["trades"][-1]["amount"] == pa.round_to_10(base5 * 12 / 52 * 3)
    t3 = st["trades"][-1]
    assert t3["meta"]["sq40_n"] == 5 and t3["meta"]["a0"] == pytest.approx(total_after_1)
    assert t3["meta"]["a0_quarter"] == "2027Q1" and t3["meta"]["a0_locked"] is True
    assert t3["meta"]["base_monthly"] == pytest.approx(base5, abs=0.01)
    total_after_3 = total_after_1 + t3["amount"]
    assert st["settings"]["initial_asset"] == pytest.approx(total_after_1, abs=0.01)
    # 同季买入后总资产略增到 total_after_3，页面仍用新季锁定的 total_after_1
    assert pa.effective_unit_info(st, st["settings"], w3, total=total_after_3)["unit"] == pytest.approx(
        total_after_1 * 0.004 / math.sqrt(5) * 12 / 52, abs=1e-3)
    assert pa.effective_unit_info(st, st["settings"], w3, total=total_after_3)["a0"] == pytest.approx(total_after_1)


def test_sq40_process_week_uses_total_and_records_trade_meta():
    st, _ = _sq40_state(4, a0=56993.0, p=30.0)
    st["settings"]["initial_asset"] = 100000.0
    m = mk_market(mk_idx("IDX1", "测试1", 8.0),
                  *[mk_idx(f"IDX{i}", f"测试{i}", 30.0) for i in range(2, 5)])
    q = {"025491": quote("025491", [("2026-12-28", 1.0)])}
    st, _ = pa.process_week(st, m, q)
    assert st["trades"] and st["trades"][0]["amount"] == 80.0
    t = st["trades"][0]
    base4 = 56993.0 * 0.004 / math.sqrt(4)
    assert t["meta"]["a0"] == pytest.approx(56993.0)
    assert t["meta"]["base_monthly"] == pytest.approx(base4, abs=0.01)
    assert t["meta"]["unit"] == pytest.approx(base4 * 12 / 52, abs=1e-3)
    assert st["settings"]["sq40_a0"] == 0.0        # 旧字段不再写入
    # 当季 A0 保持锁定值 56993，买入后不再用最新总资产覆盖
    total_after = 56993.0 + 80.0
    assert st["settings"]["initial_asset"] == pytest.approx(56993.0, abs=0.01)
    assert st["a0_lock"] == {"quarter": "2026Q4", "a0": 56993.0}
    assert t["meta"]["a0_quarter"] == "2026Q4" and t["meta"]["a0_locked"] is True
    u_after = pa.effective_unit_info(st, st["settings"], ASOF, total=total_after)
    assert u_after["a0"] == pytest.approx(56993.0) and u_after["a0_locked"] is True


def test_sq40_buys_lowest_p_first_and_respects_ammo_cap():
    holdings = [
        fund_h("hH", "025491", "ammo_index", 0.0, "IDXH"),
        fund_h("hL", "025492", "ammo_index", 0.0, "IDXL"),
        cash_h("hc", "弹药现金", "ammo_cash", 100.0),
        cash_h("hE", "其他仓位的资金", "ammo_active", 99900.0),
    ]
    plans = [mk_plan("pH", "hH", "IDXH", "ammo"), mk_plan("pL", "hL", "IDXL", "ammo")]
    # 计划列表刻意把高分位放前面：SQ40 按 p 升序，低分位先拿弹药
    st = mk_state(holdings, plans, a0=100000.0, dca_mode="sq40")
    market = mk_market(mk_idx("IDXH", "较高分位", 18.0), mk_idx("IDXL", "较低分位", 4.0))
    quotes = {"025491": quote("025491", [("2026-12-28", 1.0)]),
              "025492": quote("025492", [("2026-12-28", 1.0)])}
    st, events = pa.process_week(st, market, quotes)
    weekly = 100000.0 * 0.004 / math.sqrt(3) * 12 / 52
    assert weekly * 5 == pytest.approx(266.47, abs=0.05)
    assert len(st["trades"]) == 1
    t = st["trades"][0]
    assert t["meta"]["index_code"] == "IDXL" and t["meta"]["k"] == 5 and t["meta"]["sq40_n"] == 3
    assert t["meta"]["a0"] == pytest.approx(100000.0)
    assert t["meta"]["base_monthly"] == pytest.approx(100000.0 * 0.004 / math.sqrt(3), abs=0.01)
    assert t["amount"] == pytest.approx(100.0) and t["meta"]["partial"] is True
    assert st["processed"]["pL"][ASOF]["action"] == "bought"
    assert st["processed"]["pH"][ASOF]["action"] == "skipped_no_ammo"
    assert pa._bucket_amount(st, quotes, "ammo_cash") == pytest.approx(0.0, abs=0.01)
    assert any("自动定投记账" in e for e in events)


def test_sq40_missing_a0_waits_and_view_exposes_fields():
    st, market = _sq40_state(4, a0=0.0, p=8.0)
    v = pa.build_view(st, market, {})
    assert v["unit"]["dca_mode"] == "sq40" and v["unit"]["unit"] == 0.0
    assert v["unit"]["a0_locked"] is False and v["unit"]["a0_quarter"] == "2026Q4"
    assert any("SQ40" in w for w in v["warnings"])
    pv = v["plans"][0]
    assert pv["week_status"] == "wait_unit" and pv["week_label"] == "待算每份基数"
    assert pv["amount"] == 0.0
    sig = next(s for s in v["signals"] if s["index_code"] == "IDX1")
    assert sig["status"] == "wait_unit" and sig["status_label"] == "待算每份基数"
    st2, events = pa.process_week(st, market, {})
    assert st2["trades"] == [] and events == []
    assert st2.get("a0_lock", {}) == {}, "总资产为 0 时不锁定 A0，等补齐后再锁"

    st3, market3 = _sq40_state(6, a0=56993.0, p=8.0)
    v3 = pa.build_view(st3, market3, {})
    u = v3["unit"]
    assert u["sq40"]["n"] == 6 and u["sq40"]["n_raw"] == 6 and u["sq40"]["locked"] is False
    assert u["sq40"]["a0"] == pytest.approx(56993.0) and u["sq40"]["base_monthly"] == pytest.approx(93.07, abs=0.01)
    tiers = {t["k"]: t["amount"] for t in u["tiers"]}
    assert tiers == {5: 110.0, 3: 60.0, 2: 40.0, 1: 20.0}
    assert v3["plans"][0]["amount"] == 60.0  # p=8 → k=3 → 60 元


def test_sq40_merge_editable_validation_and_switch():
    base = pa.default_state()
    assert base["settings"]["dca_mode"] == "sq40"
    # 旧备份里的 sq40_a0 / unit_override 不再被保存逻辑改写，也不再是错误/必填
    base["settings"]["sq40_a0"] = 12345.0
    base["settings"]["unit_override"] = 500.0
    st, errs = pa.merge_editable(base, {"settings": {"dca_mode": "sq40", "sq40_a0": 56993.0}})
    assert errs == [] and st["settings"]["dca_mode"] == "sq40"
    assert st["settings"]["sq40_a0"] == pytest.approx(12345.0)  # payload 的旧字段被忽略
    assert st["settings"]["unit_override"] == pytest.approx(500.0)

    # 旧字段留空/负数也不再报错（完全不参与 SQ40 计算）
    for bad in ("", -1, None):
        _, errs_b = pa.merge_editable(base, {"settings": {"dca_mode": "sq40", "sq40_a0": bad}})
        assert errs_b == []
    # 非法模式仍报错，提示里保留两种可选模式
    _, errs5 = pa.merge_editable(base, {"settings": {"dca_mode": "unknown"}})
    assert errs5 and "classic" in errs5[0] and "sq40" in errs5[0]
    # 切回 classic（旧备份兼容）：一次保存只有该字段变化，旧配置不被破坏
    st6, errs6 = pa.merge_editable(st, {"settings": {"dca_mode": "classic"}})
    assert errs6 == [] and st6["settings"]["dca_mode"] == "classic"
    assert st6["settings"]["sq40_a0"] == pytest.approx(12345.0)
    assert pa.dca_mode(st6["settings"]) == "classic"
    # 保存不会吞掉已有 SQ40 月度快照（payload 不带 sq40 时沿用 existing）
    st7 = copy.deepcopy(st)
    st7["sq40"] = {"month": "2026-12", "n": 4, "n_raw": 4}
    st8, _ = pa.merge_editable(st7, {"settings": {"dca_mode": "sq40"}})
    assert st8["sq40"] == {"month": "2026-12", "n": 4, "n_raw": 4}
    # 保存设置/持仓也不会清掉已有的 A0 季度锁定
    st9 = copy.deepcopy(st7)
    st9["a0_lock"] = {"quarter": "2026Q4", "a0": 56993.0}
    st10, errs10 = pa.merge_editable(st9, {"settings": {"dca_mode": "sq40"}})
    assert errs10 == [] and st10["a0_lock"] == {"quarter": "2026Q4", "a0": 56993.0}


# --------------------------------------------------------------------------- 自定义定投计划

def test_custom_weekly_amount_is_used_instead_of_reference_and_ignores_tier():
    start = "2026-12-18"
    st = mk_state(
        [fund_h("h1", "025497", "ammo_index", 0.0, "IDX1")],
        [mk_plan("p1", "h1", "IDX1", start_asof=start, exec_mode="custom",
                 custom_freq="weekly", custom_amount=500)],
    )
    quotes = {"025497": quote("025497", [("2026-12-28", 1.25), ("2027-01-04", 1.0)])}
    market = mk_market(mk_idx("IDX1", "低估行业", 8.0))
    st, events = pa.process_week(st, market, quotes)
    assert len(st["trades"]) == 1
    t = st["trades"][0]
    assert t["kind"] == "dca_custom" and t["amount"] == 500.0 and t["nav"] == 1.25
    assert t["date"] == "2026-12-28"
    assert st["holdings"][0]["shares"] == pytest.approx(400.0, abs=1e-6)
    assert t["meta"]["exec_mode"] == "custom" and t["meta"]["custom_freq"] == "weekly"
    assert t["meta"]["custom_amount"] == 500.0 and t["meta"]["k"] == 3
    assert st["processed"]["p1"][ASOF]["custom"] is True
    assert any("自定义定投记账" in e for e in events)
    # 参考档位/基数照常算出（350 元），但实际买的是自定义 500 元
    pv = pa.build_view(st, market, quotes)["plans"][0]
    assert pv["k"] == 3 and pv["amount"] == 350.0
    assert pv["custom_amount"] == 500.0 and pv["custom_configured"] is True
    assert pv["week_status"] == "bought" and pv["week_label"] == "已自动记账"
    # 同一 asof 重复同步不重复买
    st, events2 = pa.process_week(st, market, quotes)
    assert len(st["trades"]) == 1 and events2 == []

    # 第二周 p=60 不在买入档，自定义计划仍按约定金额买
    m2 = mk_market(mk_idx("IDX1", "偏高行业", 60.0, vdate="2027-01-01"), asof="2027-01-01")
    st, _ = pa.process_week(st, m2, quotes)
    assert len(st["trades"]) == 2 and st["trades"][-1]["amount"] == 500.0
    pv2 = pa.build_view(st, m2, quotes)["plans"][0]
    assert pv2["k"] == 0 and pv2["amount"] == 0.0
    assert pv2["custom_amount"] == 500.0 and pv2["week_status"] == "bought"


def test_custom_daily_schedule_and_idempotency():
    st = mk_state(
        [fund_h("hd", "025497", "ammo_index", 0.0, "IDX1")],
        [mk_plan("pd", "hd", "IDX1", start_asof="2026-12-17", exec_mode="custom",
                 custom_freq="daily", custom_amount=100)],
    )
    q = {"025497": quote("025497", [("2026-12-18", 1.0), ("2026-12-21", 1.0)])}
    m = mk_market(mk_idx("IDX1", "行业", 50.0), asof=ASOF)
    # 开始日当天不买；之后每个自然日触发一次
    st, _ = pa.process_week(st, m, q, today="2026-12-17")
    assert st["trades"] == []
    st, _ = pa.process_week(st, m, q, today="2026-12-18")
    assert len(st["trades"]) == 1
    assert st["trades"][0]["meta"]["schedule_date"] == "2026-12-18"
    st, events2 = pa.process_week(st, m, q, today="2026-12-18")
    assert len(st["trades"]) == 1 and events2 == []
    pv = pa.build_view(st, m, q, today="2026-12-18")["plans"][0]
    assert pv["custom_schedule_label"] == "每日" and pv["week_status"] == "bought"
    assert pv["next_due"] == "2026-12-19"
    st, _ = pa.process_week(st, m, q, today="2026-12-21")
    assert len(st["trades"]) == 2
    assert st["trades"][-1]["meta"]["schedule_date"] == "2026-12-21"
    assert all(t["amount"] == 100.0 for t in st["trades"])


def test_custom_weekly_weekday_and_monthly_day_schedule():
    # 每周选周几：2026-12-17 是周四；开始日当天不投，12-24 才第一次
    pwk = mk_plan("pwk", "hwk", "IDX1", start_asof="2026-12-17", exec_mode="custom",
                  custom_freq="weekly", custom_amount=300, custom_weekday=4)
    st = mk_state([fund_h("hwk", "025497", "ammo_index", 0.0, "IDX1")], [pwk])
    q = {"025497": quote("025497", [("2026-12-18", 1.0), ("2026-12-25", 1.0)])}
    m = mk_market(mk_idx("IDX1", "行业", 50.0), asof=ASOF)
    st, _ = pa.process_week(st, m, q, today="2026-12-17")
    st, _ = pa.process_week(st, m, q, today="2026-12-23")
    assert st["trades"] == []
    pv = pa.build_view(st, m, q, today="2026-12-23")["plans"][0]
    assert pv["custom_schedule_label"] == "每周四" and pv["week_status"] == "not_due"
    assert pv["next_due"] == "2026-12-24"
    st, _ = pa.process_week(st, m, q, today="2026-12-24")
    assert len(st["trades"]) == 1
    assert st["trades"][0]["meta"]["schedule_date"] == "2026-12-24"
    assert st["trades"][0]["date"] == "2026-12-25" and st["trades"][0]["amount"] == 300.0
    pv = pa.build_view(st, m, q, today="2026-12-24")["plans"][0]
    assert pv["week_status"] == "bought" and pv["next_due"] == "2026-12-31"

    # 每月选几号：12-15 投一次；2027-01-10 仍显示上期已投、下一期 01-15；01-15 再投
    pm = mk_plan("pm", "hm", "IDX2", start_asof="2026-12-10", exec_mode="custom",
                 custom_freq="monthly", custom_amount=800, custom_monthday=15)
    stm = mk_state([fund_h("hm", "025498", "ammo_index", 0.0, "IDX2")], [pm])
    qm = {"025498": quote("025498", [("2026-12-16", 1.0), ("2027-01-18", 1.0)])}
    mm = mk_market(mk_idx("IDX2", "行业", 50.0), asof=ASOF)
    stm, _ = pa.process_week(stm, mm, qm, today="2026-12-14")
    assert stm["trades"] == []
    pv = pa.build_view(stm, mm, qm, today="2026-12-14")["plans"][0]
    assert pv["custom_schedule_label"] == "每月15号" and pv["week_status"] == "not_due"
    assert pv["next_due"] == "2026-12-15"
    stm, _ = pa.process_week(stm, mm, qm, today="2026-12-15")
    assert len(stm["trades"]) == 1
    assert stm["trades"][0]["meta"]["schedule_date"] == "2026-12-15"
    assert stm["trades"][0]["date"] == "2026-12-16"
    pv = pa.build_view(stm, mm, qm, today="2027-01-10")["plans"][0]
    assert pv["week_status"] == "bought" and pv["next_due"] == "2027-01-15"
    stm, _ = pa.process_week(stm, mm, qm, today="2027-01-15")
    assert len(stm["trades"]) == 2
    assert stm["trades"][-1]["meta"]["schedule_date"] == "2027-01-15"
    assert stm["trades"][-1]["date"] == "2027-01-18"

    # 29/30/31 号：没有该日的月份顺延到月末
    pe = mk_plan("pe", "hm", "IDX2", start_asof="2026-12-10", exec_mode="custom",
                 custom_freq="monthly", custom_amount=100, custom_monthday=31)
    assert pa._custom_occurrence(pe, "2027-02-28").isoformat() == "2027-02-28"
    assert pa._custom_occurrence(pe, "2027-02-27").isoformat() == "2027-01-31"
    assert pa._custom_schedule_label(pe) == "每月31号"
    # 旧每两周：落盘为每周，缺省周五
    legacy = {"exec_mode": "custom", "custom_freq": "biweekly", "custom_amount": 100,
              "start_asof": "2026-12-18"}
    assert pa._custom_freq(legacy) == "weekly" and pa._custom_schedule_label(legacy) == "每周五"


def test_custom_missing_config_waits_for_setup_and_stale_valuation_still_buys():
    # 旧记录无自定义字段：默认按自定义未设置处理，只展示参考值，不自动买
    raw_plan = {"id": "pold", "holding_id": "h1", "index_code": "IDX1", "source": "external",
                "ammo_holding_id": None, "active": True, "start_asof": "2026-12-18",
                "created_at": "2026-12-18T00:00:00+00:00", "note": ""}
    quotes = {"025497": quote("025497", [("2026-12-28", 1.0)])}
    market = mk_market(mk_idx("IDX1", "低估行业", 8.0))
    st = mk_state([fund_h("h1", "025497", "ammo_index", 0.0, "IDX1")], [raw_plan])
    st, events = pa.process_week(st, market, quotes)
    assert st["trades"] == [] and events == []
    assert not st["processed"].get("pold")
    pv = pa.build_view(st, market, quotes)["plans"][0]
    assert pv["exec_mode"] == "custom" and pv["week_status"] == "needs_setup"
    assert pv["week_label"] == "待设置周期/金额"
    assert pv["k"] == 3 and pv["amount"] == 350.0 and pv["custom_amount"] == 0.0

    # 自定义计划不依赖估值分位：估值过期/无数据时仍按周期金额和净值自动记账，只是参考区显示 —
    stale_market = mk_market(mk_idx("IDX1", "行业", 5.0, vdate="2026-12-01"), asof=ASOF)
    st2 = mk_state(
        [fund_h("h2", "025497", "ammo_index", 0.0, "IDX1")],
        [mk_plan("p2", "h2", "IDX1", exec_mode="custom", custom_freq="weekly", custom_amount=500)],
    )
    st2, events2 = pa.process_week(st2, stale_market, quotes)
    assert len(st2["trades"]) == 1 and st2["trades"][0]["amount"] == 500.0
    assert st2["trades"][0]["meta"]["p"] is None and st2["trades"][0]["meta"]["k"] == 0
    pv2 = pa.build_view(st2, stale_market, quotes)["plans"][0]
    assert pv2["fresh"] is False and pv2["week_status"] == "bought"
    assert pv2["amount"] == 0.0 and pv2["custom_amount"] == 500.0
    assert any("自定义定投记账" in e for e in events2)


def test_custom_ammo_source_partial_and_no_ammo():
    holdings = [
        fund_h("h1", "025497", "ammo_index", 0.0, "IDX1"),
        cash_h("hc", "弹药现金", "ammo_cash", 200.0),
    ]
    st = mk_state(holdings, [mk_plan("p1", "h1", "IDX1", "ammo", ammo="hc",
                                     exec_mode="custom", custom_freq="monthly",
                                     custom_amount=500)])
    market = mk_market(mk_idx("IDX1", "行业", 30.0, vdate="2027-01-01"), asof="2027-01-01")
    quotes = {"025497": quote("025497", [("2027-01-04", 1.0)])}
    st, _ = pa.process_week(st, market, quotes)
    t = st["trades"][0]
    assert t["amount"] == 200.0 and t["meta"]["partial"] is True
    assert t["meta"]["custom_amount"] == 500.0 and t["meta"]["source"] == "ammo"
    assert pa._bucket_amount(st, quotes, "ammo_cash") == pytest.approx(0.0, abs=0.01)

    st2 = mk_state(
        [fund_h("h2", "025498", "ammo_index", 0.0, "IDX2"),
         cash_h("hc2", "弹药现金", "ammo_cash", 0.0)],
        [mk_plan("p2", "h2", "IDX2", "ammo", ammo="hc2", exec_mode="custom",
                 custom_freq="weekly", custom_amount=300)],
    )
    market2 = mk_market(mk_idx("IDX2", "行业", 30.0))
    q2 = {"025498": quote("025498", [("2026-12-28", 1.0)])}
    st2, events = pa.process_week(st2, market2, q2)
    assert st2["trades"] == [] and events
    assert st2["processed"]["p2"][ASOF]["action"] == "skipped_no_ammo"
    pv = pa.build_view(st2, market2, q2)["plans"][0]
    assert pv["week_status"] == "no_ammo" and pv["week_label"] == "弹药不足未买"


def test_merge_editable_custom_plan_validation():
    holdings = [fund_h("h1", "025497", "ammo_index", 0.0, "IDX1")]
    base = pa.default_state()
    good = mk_plan("p1", "h1", "IDX1", exec_mode="custom", custom_freq="monthly",
                   custom_amount=1234.56)
    merged, errs = pa.merge_editable(base, {"holdings": holdings, "plans": [good]})
    assert errs == []
    p = merged["plans"][0]
    assert p["exec_mode"] == "custom" and p["custom_freq"] == "monthly"
    assert p["custom_amount"] == 1234.56

    bad_freq = mk_plan("p2", "h1", "IDX1", exec_mode="custom", custom_freq="yearly",
                       custom_amount=100)
    _, errs_f = pa.merge_editable(base, {"holdings": holdings, "plans": [bad_freq]})
    assert any("周期无效" in e and "每日" in e and "每周" in e for e in errs_f)
    bad_amt = mk_plan("p3", "h1", "IDX1", exec_mode="custom", custom_freq="weekly",
                      custom_amount=-1)
    _, errs_a = pa.merge_editable(base, {"holdings": holdings, "plans": [bad_amt]})
    assert any("每期金额无效" in e for e in errs_a)
    tiny = mk_plan("p4", "h1", "IDX1", exec_mode="custom", custom_freq="weekly",
                   custom_amount=0.5)
    _, errs_t = pa.merge_editable(base, {"holdings": holdings, "plans": [tiny]})
    assert any("至少 1 元" in e for e in errs_t)
    # 缺省金额（None）是旧记录/只建计划状态：不报错，落盘为 0（待设置）
    blank = mk_plan("p5", "h1", "IDX1", exec_mode="custom", custom_freq="weekly", custom_amount=None)
    merged_b, errs_b = pa.merge_editable(base, {"holdings": holdings, "plans": [blank]})
    assert errs_b == [] and merged_b["plans"][0]["custom_amount"] == 0.0


def test_custom_plan_for_active_fund_and_schedule_validation():
    holdings = [fund_h("ha", "110015", "ammo_active", 0.0, None, name="主动权益A")]
    base = mk_state(holdings, [])
    good = mk_plan("pa", "ha", "", start_asof="2026-12-10", exec_mode="custom",
                   custom_freq="monthly", custom_amount=200, custom_monthday=15)
    merged, errs = pa.merge_editable(base, {"holdings": holdings, "plans": [good]})
    assert errs == []
    assert merged["plans"][0]["holding_id"] == "ha"
    assert merged["plans"][0]["index_code"] == ""
    assert merged["plans"][0]["custom_monthday"] == 15
    q = {"110015": quote("110015", [("2026-12-16", 2.0)])}
    m = {"asof": ASOF, "generated_at": ASOF + "T18:00:00+08:00", "indices": {}}
    st, events = pa.process_week(merged, m, q, today="2026-12-15")
    assert len(st["trades"]) == 1
    t = st["trades"][0]
    assert t["kind"] == "dca_custom" and t["amount"] == 200.0 and t["nav"] == 2.0
    assert t["meta"]["index_code"] == "" and t["meta"]["schedule_date"] == "2026-12-15"
    pv = pa.build_view(st, m, q, today="2026-12-15")["plans"][0]
    assert pv["holding_bucket"] == "ammo_active"
    assert pv["index_name"] == "主动权益·无估值信号"
    assert pv["week_status"] == "bought" and pv["next_due"] == "2027-01-15"

    # 主动权益不能走旧的估值分位定投；旧档位/参考金额仍展示
    bad_legacy = mk_plan("pl", "ha", "", exec_mode="legacy")
    _, errs_l = pa.merge_editable(base, {"holdings": holdings, "plans": [bad_legacy]})
    assert any("主动权益基金只能设自定义定投" in e for e in errs_l)
    bad_wd = mk_plan("pw", "ha", "", exec_mode="custom", custom_freq="weekly",
                     custom_amount=100, custom_weekday=8)
    _, errs_w = pa.merge_editable(base, {"holdings": holdings, "plans": [bad_wd]})
    assert any("每周几无效" in e for e in errs_w)
    bad_md = mk_plan("pm", "ha", "", exec_mode="custom", custom_freq="monthly",
                     custom_amount=100, custom_monthday=32)
    _, errs_m = pa.merge_editable(base, {"holdings": holdings, "plans": [bad_md]})
    assert any("每月几号无效" in e for e in errs_m)
    # 同一只主动基金只能有一个进行中计划
    good2 = mk_plan("pa2", "ha", "", start_asof="2026-12-10", exec_mode="custom",
                    custom_freq="weekly", custom_amount=100, custom_weekday=5)
    _, errs_dup = pa.merge_editable(base, {"holdings": holdings, "plans": [good, good2]})
    assert any("同一只主动权益基金" in e for e in errs_dup)
    # 同一基金代码即使录成了两条持仓（历史上出现过重复行），也不能各建一个计划
    holdings_same_code = [
        fund_h("ha", "110015", "ammo_active", 0.0, None, name="主动权益A"),
        fund_h("ha_other", "110015", "ammo_active", 0.0, None, name="主动权益A"),
    ]
    base_same_code = mk_state(holdings_same_code, [])
    good_other = mk_plan("pa3", "ha_other", "", start_asof="2026-12-10", exec_mode="custom",
                         custom_freq="weekly", custom_amount=100, custom_weekday=5)
    _, errs_dup_code = pa.merge_editable(base_same_code, {"holdings": holdings_same_code, "plans": [good, good_other]})
    assert any("同一只主动权益基金" in e for e in errs_dup_code)
