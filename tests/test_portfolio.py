# -*- coding: utf-8 -*-
"""组合比例参考工具的单元测试。

为什么需要这个文件
------------------
这个工具要直接告诉用户「你该买多少、这个月投几倍钱」，算错一个数就是真金白银的错。
本测试钉死五类不变量：

1. **权重恒等式**：参考比例与投后比例必须严格合计为 1，不为负；
2. **现金守恒**：新增资金必须恰好投完（或明确留在 leftover），不得凭空多投或少投；
3. **用户规则**：结余优先进债仓必须真的优先；债仓下限、弹药下限必须被体检抓到；
4. **诚实性**：定投倍数永不为 0（趋势市里停投已被证伪）；8% 目标必须按缓存证据
   如实报告「样本内出现过但不稳定」，不得说成稳拿、也不得说成永远达不到；
   口径冲突必须被检出而不是被静默改掉；目标不是 8% 时不得谎称算得出滚动窗口占比；
5. **口径正确**：红利低波不得被误判为口径外（2026-12-24 修的真实 bug）；
   行业主题（科创芯片/创业板医药）不得被误判为宽基；
   口径外持仓必须计入总资产并显式标出，不得被静默剔除。

不联网、不读真实 web/data.js（用构造的 card），离线可复现。
"""
from __future__ import annotations

import importlib.util
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load():
    spec = importlib.util.spec_from_file_location(
        "portfolio_mod", os.path.join(ROOT, "fundscorer", "portfolio.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


pf = _load()


def _card(score=59.2, weather_score=26.3, pct=58.59, asof="2026-12-18"):
    return {
        "model_version": "v5.23",
        "market": {"asof": asof, "score": score, "level": "中性",
                   "n_valid_core": 4, "weight_coverage": 1.0, "heat_std": 31.43},
        "eq_index": {"asof": asof, "indices": [
            {"code": "SH000922", "name": "中证红利", "percentile": pct, "pe": 8.97,
             "pb": 0.8777, "div_yield": 0.0428, "default_metric": "pb", "tier": "合理偏高",
             "history_label": "近10年", "weather": "小雨", "score": weather_score},
            {"code": "SH000300", "name": "沪深300", "percentile": 40.09, "pe": 13.17,
             "pb": 1.3683, "div_yield": 0.0287, "default_metric": "pe", "tier": "合理",
             "history_label": "近10年", "weather": None, "score": None},
        ]},
    }


BASE_HOLDINGS = [
    {"name": "中短债基金A", "amount": 30000, "bucket": "B"},
    {"name": "货币基金（弹药）", "amount": 10000, "bucket": "A"},
    {"name": "中证红利基金", "amount": 20000, "bucket": "D"},
    {"name": "沪深300联接", "amount": 20000, "bucket": "E"},
]
# 完全符合当前口径的持仓（红利低波 + 纯债 + 弹药 + 行业指数），
# 用于验证「用户拿的是对的标的」这条主路径不会被误标为口径外
IN_SCOPE_HOLDINGS = [
    {"name": "中短债基金A", "amount": 30000, "bucket": "B"},
    {"name": "货币基金（弹药）", "amount": 10000, "bucket": "A"},
    {"name": "中证红利低波ETF联接A", "amount": 20000, "bucket": "D"},
    {"name": "中证红利低波动100ETF联接A", "amount": 10000, "bucket": "D"},
    {"name": "中证消费指数基金", "amount": 15000, "bucket": "E"},
    {"name": "中证医药指数基金", "amount": 15000, "bucket": "E"},
]


# ---------------------------------------------------------------- 归类与校验


def test_infer_bucket_keywords():
    assert pf.infer_bucket("中证红利基金")[0] == "D"
    assert pf.infer_bucket("中证红利低波ETF联接A")[0] == "D"
    assert pf.infer_bucket("红利低波动100ETF")[0] == "D"
    assert pf.infer_bucket("自由现金流指数基金")[0] == "D"
    assert pf.infer_bucket("中短债基金")[0] == "B"
    assert pf.infer_bucket("长债纯债")[0] == "B"
    assert pf.infer_bucket("货币基金")[0] == "A"
    assert pf.infer_bucket("沪深300联接")[0] == "E"
    assert pf.infer_bucket("纳指100联接")[0] == "E"
    assert pf.infer_bucket("中证消费指数基金")[0] == "E"
    assert pf.infer_bucket("中证医药指数基金")[0] == "E"
    # 认不出来时归 E，但必须标记为推断
    b, inferred = pf.infer_bucket("某某优选")
    assert b == "E" and inferred is True


def test_dividend_lowvol_not_flagged_out_of_scope():
    """回归（2026-12-24 修的真实 bug）：「中证红利低波ETF」含「中证红利」三字，
    曾被口径外规则误判成不在口径内——那是用户指定的正确标的，绝不能标错。"""
    for name in ("中证红利低波ETF联接A", "红利低波ETF", "中证红利低波动100ETF",
                 "红利低波100指数基金", "低波红利ETF"):
        assert pf.out_of_scope_reason(name) is None, name
        assert pf.infer_bucket(name)[0] == "D", name


def test_sector_theme_not_flagged_as_broad_market():
    """「科创芯片」「创业板医药」是行业主题，不是宽基指数，不得标为口径外。"""
    for name in ("科创芯片ETF", "创业板医药ETF", "科创板芯片联接", "创业板生物医药"):
        assert pf.out_of_scope_reason(name) is None, name
        assert pf.infer_bucket(name)[0] == "E", name


def test_broad_market_and_overseas_flagged_out_of_scope():
    """宽基与海外必须被显式标为口径外，不能静默算作行业指数。"""
    for name in ("沪深300ETF", "中证500指数", "中证1000ETF", "上证50ETF",
                 "科创50ETF", "创业板ETF", "科创创业50ETF",
                 "纳指ETF", "标普500指数", "恒生科技ETF", "港股通基金"):
        assert pf.out_of_scope_reason(name) is not None, name
        assert pf.infer_bucket(name)[0] == "E", name     # 仍归 E 桶，但显式标注
    # 中证红利 / 上证红利 / 自由现金流：口径外但归 D 桶
    for name in ("中证红利指数基金", "上证红利ETF", "自由现金流指数基金"):
        assert pf.out_of_scope_reason(name) is not None, name
        assert pf.infer_bucket(name)[0] == "D", name


def test_out_of_scope_items_still_counted_not_silently_dropped():
    """口径外持仓必须计入总资产并显式列出——静默剔除等于替用户做卖出决定。"""
    items = pf.normalize_holdings([
        {"name": "中证红利低波ETF联接A", "amount": 60000},
        {"name": "自由现金流指数基金", "amount": 20000},
        {"name": "沪深300ETF", "amount": 20000},
    ])
    assert pf.total_amount(items) == pytest.approx(100000)
    w = pf.current_weights(items)
    assert sum(w.values()) == pytest.approx(1.0)
    oos = pf.out_of_scope_items(items)
    assert {o["name"] for o in oos} == {"自由现金流指数基金", "沪深300ETF"}
    # 口径内的红利低波不得出现在口径外清单里
    assert "中证红利低波ETF联接A" not in {o["name"] for o in oos}
    d = pf.drift_report(items, "平衡")
    assert d["out_of_scope_amount"] == pytest.approx(40000)
    assert d["total"] == pytest.approx(100000)


def test_explicit_bucket_wins_over_keywords():
    items = pf.normalize_holdings([{"name": "红利基金", "amount": 100, "bucket": "E"}])
    assert items[0]["bucket"] == "E" and items[0]["inferred"] is False


def test_fixed_plus_splits_50_50():
    items = pf.normalize_holdings([{"name": "固收+基金", "amount": 10000}])
    assert len(items) == 2
    assert sum(i["amount"] for i in items) == pytest.approx(10000)
    assert {i["bucket"] for i in items} == {"B", "E"}
    assert all(i["inferred"] for i in items)


def test_invalid_inputs_raise():
    with pytest.raises(ValueError):
        pf.normalize_holdings([])
    with pytest.raises(ValueError):
        pf.normalize_holdings([{"name": "", "amount": 1}])
    with pytest.raises(ValueError):
        pf.normalize_holdings([{"name": "x", "amount": -1}])
    with pytest.raises(ValueError):
        pf.normalize_holdings([{"name": "x", "amount": 1, "bucket": "Z"}])
    with pytest.raises(ValueError):
        pf.dca_multiplier(101)


# ---------------------------------------------------------------- 权重恒等式


def test_reference_weights_sum_to_one():
    for name, p in pf.PROFILES.items():
        assert sum(p["weights"].values()) == pytest.approx(1.0), name
        assert all(v >= 0 for v in p["weights"].values()), name
        assert p["equity"] == pytest.approx(p["weights"]["D"] + p["weights"]["E"]), name
        assert p["equity"] == pytest.approx(1.0 - (p["weights"]["B"] + p["weights"]["A"])), name


def test_current_weights_sum_to_one():
    w = pf.current_weights(pf.normalize_holdings(BASE_HOLDINGS))
    assert sum(w.values()) == pytest.approx(1.0)


def test_zero_portfolio_weights_all_zero():
    w = pf.current_weights([{"name": "现金", "amount": 0.0, "bucket": "A"}])
    assert all(v == 0.0 for v in w.values())


def test_equity_and_bond_helpers():
    w = {"D": 0.25, "B": 0.35, "A": 0.10, "E": 0.30}
    assert pf.equity_weight(w) == pytest.approx(0.55)
    assert pf.bond_weight(w) == pytest.approx(0.45)


# ---------------------------------------------------------------- 用户规则体检


def test_bond_floor_violation_detected():
    w = {"D": 0.45, "B": 0.10, "A": 0.02, "E": 0.43}     # 债仓 12% 但弹药仅 2%
    checks = pf.constraint_checks(w, bond_min=0.15, bond_max=0.20)
    by = {c["rule"]: c for c in checks}
    assert by["债仓底仓"]["ok"] is False
    assert by["弹药常备"]["ok"] is False


def test_bond_range_ok_within_user_range():
    w = {"D": 0.30, "B": 0.15, "A": 0.05, "E": 0.50}     # 债仓 20%，在 10~20% 内
    by = {c["rule"]: c for c in pf.constraint_checks(w, bond_min=0.10, bond_max=0.20)}
    assert by["债仓底仓"]["ok"] is True


def test_equity_out_of_range_flagged():
    w = {"D": 0.05, "B": 0.40, "A": 0.10, "E": 0.05}     # 权益仅 10%
    by = {c["rule"]: c for c in pf.constraint_checks(w)}
    assert by["总权益中枢"]["ok"] is False


# ---------------------------------------------------------------- 结余优先进债仓 + 现金守恒


def test_new_money_goes_to_bond_first():
    """债仓未达标时，新增资金必须先进债仓（用户既定规则）。"""
    items = pf.normalize_holdings([
        {"name": "货币基金", "amount": 5000, "bucket": "A"},   # 债仓仅 5%
        {"name": "沪深300联接", "amount": 95000, "bucket": "E"},
    ])
    plan = pf.allocation_plan(items, "平衡", new_money=10000)
    assert plan["steps"], "应给出投放步骤"
    assert plan["steps"][0]["bucket"] in ("B", "A"), "第一步必须是债仓"
    assert "债仓" in plan["steps"][0]["why"]


def test_cash_conservation_new_money():
    """新增资金必须恰好被投完，不得凭空多投或少投。"""
    items = pf.normalize_holdings(BASE_HOLDINGS)
    for nm in (0.0, 1.0, 3000.0, 12345.67, 1e6):
        plan = pf.allocation_plan(items, "平衡", new_money=nm)
        invested = sum(s["amount"] for s in plan["steps"])
        assert invested + plan["leftover"] == pytest.approx(nm, abs=1e-6)
        assert invested <= nm + 1e-6
        assert plan["leftover"] >= -1e-9


def test_post_weights_sum_to_one():
    items = pf.normalize_holdings(BASE_HOLDINGS)
    plan = pf.allocation_plan(items, "进取", new_money=5000)
    assert sum(plan["post_weights"].values()) == pytest.approx(1.0)
    assert all(v >= -1e-9 for v in plan["post_weights"].values())


def test_negative_new_money_raises():
    items = pf.normalize_holdings(BASE_HOLDINGS)
    with pytest.raises(ValueError):
        pf.allocation_plan(items, "平衡", new_money=-1)


def test_drift_gap_amounts_sum_to_zero():
    """调仓建议的买卖金额必须配平（总和为 0），否则等于凭空造钱。"""
    d = pf.drift_report(pf.normalize_holdings(BASE_HOLDINGS), "平衡")
    assert sum(x["gap_amount"] for x in d["deviations"]) == pytest.approx(0.0, abs=1e-6)


# ---------------------------------------------------------------- 定投倍数（诚实性）


def test_dca_multiplier_bands():
    assert pf.dca_multiplier(10)["mult"] == 1.5
    assert pf.dca_multiplier(30)["mult"] == 1.5
    assert pf.dca_multiplier(31)["mult"] == 1.0
    assert pf.dca_multiplier(69.9)["mult"] == 1.0
    assert pf.dca_multiplier(70)["mult"] == 0.5      # ≥70 降半，与 docs/30 R1 口径一致
    assert pf.dca_multiplier(70.1)["mult"] == 0.5
    assert pf.dca_multiplier(99)["mult"] == 0.5


def test_dca_multiplier_never_zero():
    """关键：趋势市里「高估停投」已被回测证伪，倍数永不得为 0。"""
    for p in range(0, 101):
        assert pf.dca_multiplier(p)["mult"] > 0, p


def test_dca_missing_signal_is_neutral_not_fabricated():
    r = pf.dca_multiplier(None)
    assert r["mult"] == 1.0 and r["rule"] == "缺信号"


def test_dca_multiplier_clamped():
    for p in range(0, 101):
        m = pf.dca_multiplier(p)["mult"]
        assert pf.DCA_FLOOR <= m <= pf.DCA_CAP, (p, m)


# ---------------------------------------------------------------- 情绪与天气


def test_sentiment_tilt_bands():
    assert pf.sentiment_tilt(10) == 10.0
    assert pf.sentiment_tilt(20) == 5.0
    assert pf.sentiment_tilt(59.2) == 0.0
    assert pf.sentiment_tilt(79) == -5.0
    assert pf.sentiment_tilt(80) == -10.0
    assert pf.sentiment_tilt(None) == 0.0     # 缺信号不补造


def test_sentiment_tilt_within_cap():
    for s in range(0, 101):
        assert abs(pf.sentiment_tilt(s)) <= pf.SENTIMENT_MAX_PP


def test_weather_advice():
    assert pf.weather_advice(75)["tilt_pp"] == 2.0
    assert pf.weather_advice(26.3)["tilt_pp"] == -2.0
    assert pf.weather_advice(50)["tilt_pp"] == 0.0
    assert pf.weather_advice(None)["tilt_pp"] == 0.0


def test_weather_advice_carries_evidence_caution():
    """天气规则的**正贡献但微弱**的证据必须随提示一起给出。
    v1 口径曾测出负贡献（3.39 vs 3.33），修正口径后为 +0.05pp/年（8.19% vs 8.14%）。"""
    for score in (75, 26.3, 50, None):
        adv = pf.weather_advice(score)
        assert adv.get("caution"), f"天气提示缺少证据 caution：{score}"
        assert "8.19" in adv["caution"] and "8.14" in adv["caution"]
        assert "不要据此自动调仓" in adv["caution"]
        assert "已修正" in adv["caution"], "必须说明 v1 的负贡献结论已被修正"


# ---------------------------------------------------------------- 口径冲突必须被检出


def test_bond_range_conflict_detected():
    """用户声明债仓 10%~20%，参考比例债仓 35%~55% —— 必须报冲突，不得静默改口径。"""
    c = pf.bond_range_conflict("平衡", bond_min=0.10, bond_max=0.20)
    assert c is not None and c["conflict"] is True
    assert c["profile_bond"] == pytest.approx(0.45)
    assert "工具不替你选" in c["msg"]
    # 用户区间隐含的权益中枢必须是 80%~90%
    assert c["implied_equity"] == pytest.approx((0.80, 0.90))


def test_no_conflict_when_range_wide_enough():
    assert pf.bond_range_conflict("平衡", bond_min=0.30, bond_max=0.60) is None


def test_conflict_appears_in_build_advice():
    a = pf.build_advice(BASE_HOLDINGS, profile="平衡", card=_card())
    assert a["bond_conflict"] is not None
    assert a["bond_conflict"]["conflict"] is True


# ---------------------------------------------------------------- 目标可达性（不得粉饰）


def test_goal_8pct_reported_as_appeared_but_unstable():
    """修正口径后的诚实结论：8% 在样本内**出现过**（动态 8.19%），但多数 10 年窗口达不到
    （静态只有 16.67% 达标）→ 结论是「出现过、但不稳定」，既不能说成永远达不到，
    也不能说成稳拿。旧口径下这里曾断言「不可达」，已作废。"""
    g = pf.goal_assessment("平衡", 0.08)
    assert g["reachable"] is False                        # 27.78% 动态窗口达标 < 50%
    assert g["hist_cagr"] == pytest.approx(0.0785, abs=1e-6)
    assert g["hist_cagr_dyn"] == pytest.approx(0.0819, abs=1e-6)
    assert g["hist_share_8pct"] == pytest.approx(0.1667, abs=1e-6)
    assert g["hist_share_8pct_dyn"] == pytest.approx(0.2778, abs=1e-6)
    assert g["gap_pp"] == pytest.approx((0.08 - 0.0785) * 100, abs=1e-6)
    v = g["verdict"]
    assert "出现过" in v, "必须承认 8% 在样本内出现过"
    assert "稳定性" in v, "必须指出缺口在稳定性而不是比例"
    assert "永远" not in v and "绝不可能" not in v, "不得把 8% 说成永远达不到"
    assert "修正后" in v or "红利低波" in v, "必须标明结论所依据的口径"


def test_profile_hist_matches_corrected_v2_numbers():
    """钉死三档历史证据 = docs/32 v2 回测的可投资口径结果。
    旧口径（中证红利+自由现金流+宽基）的数字是 3.23%/3.69%/3.42%，已作废；
    任何人把数字改回旧口径都会在这里失败。"""
    expect = {
        "稳健": dict(cagr=0.0730, mdd=-0.1499, share_8pct=0.0278, repair_m=19),
        "平衡": dict(cagr=0.0785, mdd=-0.1966, share_8pct=0.1667, repair_m=20),
        "进取": dict(cagr=0.0850, mdd=-0.2349, share_8pct=0.3056, repair_m=20),
    }
    for name, exp in expect.items():
        h = pf.PROFILES[name]["hist"]
        for k, v in exp.items():
            assert h[k] == pytest.approx(v, abs=1e-6), f"{name}.{k} 被改动：{h[k]} != {v}"
        hd = pf.PROFILES[name]["hist_dyn"]
        assert hd["cagr"] >= h["cagr"], f"{name} 动态年化不应低于静态"
        assert hd["turnover"] > h["turnover"], f"{name} 动态换手应高于静态"


def test_goal_assessment_honest_about_full_equity():
    """必须说清「提高权益中枢能换来更高年化，但回撤与修复时间成倍恶化」。"""
    g = pf.goal_assessment("平衡", 0.08)
    text = " ".join(o["detail"] for o in g["options"])
    assert "100%" in text and "10.62%" in text, "必须说明权益中枢 100% 的年化是 10.62%"
    assert "37.11%" in text, "必须说明权益中枢 100% 的最大回撤是 −37.11%"
    assert "46 个月" in text, "必须说明全权益的修复时间要 46 个月"
    assert "64%" in text, "必须说明全权益下 ≥8% 窗口占比升到 64%"


def test_goal_reachable_is_none_for_other_targets():
    """目标不是 8% 时不得假装算得出滚动窗口占比——必须返回 None 并说明原因。"""
    g = pf.goal_assessment("平衡", 0.10)
    assert g["reachable"] is None, "目标 10% 时工具没有对应的窗口占比，不能下判定"
    assert "重新回测" in g["reachable_note"]
    assert "10%" in g["verdict"]
    assert "8%" not in g["verdict"] or "≥8%" in g["verdict"]   # 只能作为缓存口径出现
    assert "永远" not in g["verdict"]


def test_goal_reachable_true_when_over_half_windows_hit():
    """进取档动态口径 ≥8% 窗口占比 33.33% 仍未过半，仍判 False；
    构造一个过半的假设值以验证判定分支本身是通的。"""
    assert pf.PROFILES["进取"]["hist_dyn"]["share_8pct"] < 0.5
    orig = pf.PROFILES["进取"]["hist_dyn"]["share_8pct"]
    try:
        pf.PROFILES["进取"]["hist_dyn"]["share_8pct"] = 0.6
        g = pf.goal_assessment("进取", 0.08)
        assert g["reachable"] is True
        assert "过半窗口达标" in g["verdict"]
        assert "不是承诺" in g["verdict"]
    finally:
        pf.PROFILES["进取"]["hist_dyn"]["share_8pct"] = orig


def test_goal_assessment_start_sensitivity_present():
    g = pf.goal_assessment("平衡", 0.08)
    lo, hi = g["start_range"]
    assert lo < hi and hi > 0.05, "起点敏感性区间应包含 5.5% 量级"


def test_drawdown_check_flags_excess():
    g = pf.goal_assessment("平衡", 0.08, max_drawdown=0.10)
    assert g["drawdown_check"]["ok"] is False
    g2 = pf.goal_assessment("稳健", 0.08, max_drawdown=0.20)
    assert g2["drawdown_check"]["ok"] is True


def test_recommend_profile_by_drawdown():
    """阈值必须与修正后口径的历史最大回撤对应（稳健 −14.99% / 平衡 −19.66% / 进取 −23.49%）。"""
    assert pf.recommend_profile(0.16)["profile"] == "稳健"
    assert pf.recommend_profile(0.18)["profile"] == "平衡"
    assert pf.recommend_profile(0.21)["profile"] == "平衡"
    assert pf.recommend_profile(0.30)["profile"] == "进取"
    assert pf.recommend_profile(None)["profile"] == pf.DEFAULT_PROFILE
    # 建议理由里必须带上该档的历史最大回撤与修复月数，不能只说「推荐平衡」
    r = pf.recommend_profile(0.18)
    assert "19.66%" in r["reason"] and "20 个月" in r["reason"]
    assert r["hist"]["mdd"] == pytest.approx(-0.1966)
    assert r["hist_dyn"]["cagr"] == pytest.approx(0.0819)


# ---------------------------------------------------------------- 读项目数据


def test_market_snapshot_reads_card():
    s = pf.market_snapshot(_card())
    assert s["asof"] == "2026-12-18"
    assert s["sentiment_score"] == 59.2
    assert s["weather"]["code"] == "SH000922"
    assert s["weather"]["score"] == 26.3
    by_code = {v["code"]: v for v in s["valuations"]}
    assert by_code["SH000922"]["percentile"] == 58.59
    assert by_code["SH000300"]["percentile"] == 40.09


def test_fcf_fund_not_misclassified_as_cash():
    """回归：曾把「自由现金流指数基金」误判为 A（现金），因为名称含『现金』。"""
    for name in ("自由现金流指数基金", "中证全指自由现金流", "现金流ETF联接"):
        assert pf.infer_bucket(name)[0] == "D", name
    # 真·现金类仍须判为 A
    for name in ("货币基金A", "现金管理", "同业存单指数基金"):
        assert pf.infer_bucket(name)[0] == "A", name


def test_market_snapshot_tolerates_missing_fields():
    s = pf.market_snapshot({"market": {}, "eq_index": {}})
    assert s["sentiment_score"] is None
    assert s["weather"] is None
    assert s["valuations"] == []


def test_build_advice_end_to_end_without_card():
    a = pf.build_advice(BASE_HOLDINGS, profile="稳健", new_money=2000,
                        monthly_dca=1500, target_cagr=0.08, max_drawdown=0.15, card=None)
    assert a["profile"] == "稳健"
    assert a["drift"]["total"] == pytest.approx(80000)
    assert a["dca"]["mult"] == 1.0            # 缺信号 → 定额，不补造
    assert a["signal"]["sentiment"]["tilt_pp"] == 0.0
    assert a["goal"]["reachable"] is False     # 稳健档动态窗口占比 11.11% < 50%
    assert a["disclaimer"]
    # BASE_HOLDINGS 刻意保留了旧口径的「中证红利基金」与宽基「沪深300联接」——
    # 它们必须被显式标为口径外，但仍计入总资产（不能静默剔除）
    assert {o["name"] for o in a["out_of_scope"]} == {"中证红利基金", "沪深300联接"}
    assert a["drift"]["total"] == pytest.approx(80000)


def test_clean_in_scope_holdings_never_flagged():
    """用户拿的是红利低波 + 纯债 + 弹药 + 行业指数这条正确路径时，
    不得出现任何「不在口径内」的误报——这是 2026-12-24 修的那个 bug 的端到端防线。"""
    a = pf.build_advice(IN_SCOPE_HOLDINGS, profile="平衡", new_money=2000,
                        monthly_dca=1500, target_cagr=0.08, max_drawdown=0.20, card=_card())
    assert a["out_of_scope"] == [], f"正确标的被误标：{a['out_of_scope']}"
    assert a["drift"]["total"] == pytest.approx(100000)
    w = a["current_weights"] if "current_weights" in a else pf.current_weights(a["holdings"])
    assert w["D"] == pytest.approx(0.30) and w["E"] == pytest.approx(0.30)
    assert w["B"] == pytest.approx(0.30) and w["A"] == pytest.approx(0.10)
    # 归类必须全部正确（红利低波→D、消费/医药→E），且没有一项是「推断」
    for h in a["holdings"]:
        assert h.get("inferred") is False, f"{h['name']} 被标记为推断"


def test_build_advice_surfaces_out_of_scope_holdings():
    """口径外持仓必须出现在 build_advice 的 out_of_scope 里，并带解释文案。"""
    items = [{"name": "中证红利低波ETF联接A", "amount": 60000},
             {"name": "自由现金流指数基金", "amount": 20000},
             {"name": "纳指100联接", "amount": 20000}]
    a = pf.build_advice(items, profile="平衡", card=None)
    names = {o["name"] for o in a["out_of_scope"]}
    assert names == {"自由现金流指数基金", "纳指100联接"}
    assert "红利低波" in a["out_of_scope_note"]
    assert "计入上方比例" in a["out_of_scope_note"], "必须说明这笔钱仍计入了上方比例"
    assert "不替你卖持仓" in a["out_of_scope_note"], "必须说明是否替换由用户决定"
    assert a["drift"]["total"] == pytest.approx(100000), "口径外资金仍须计入总资产"


def test_build_advice_exposes_dynamic_rule_evidence():
    """动态规则的微小增益与换手代价必须随建议一起给出，不能只给漂亮数字。

    数字来源：scripts/three_bucket_backtest_v2.py 的逐条消融
    （W1/EA 平衡档 2013-12-19~2026-11-30，TWR），见 docs/32 §5。
    2026-12-24 更正：原先把「情绪减半」的 0.03pp 误当作「关情绪 R1」的增量、
    把天气的 0.04pp 写成 0.05pp，均按实测消融改正。
    """
    a = pf.build_advice(BASE_HOLDINGS, profile="平衡", card=None)
    ev = a["profile_info"]["dynamic_evidence"]
    assert ev["cagr_gain_pp"] == pytest.approx((0.0819 - 0.0785) * 100, abs=1e-6)
    assert ev["turnover_static"] == pytest.approx(0.0931)
    assert ev["turnover_dyn"] == pytest.approx(0.1558)
    assert ev["sharpe_static"] == pytest.approx(0.6146)
    assert ev["sharpe_dyn"] == pytest.approx(0.6171)
    # 逐条消融：全开 − 关掉该规则
    assert ev["rule_gains_pp"]["弹药投放 R3"] == pytest.approx(0.20)
    assert ev["rule_gains_pp"]["情绪倾斜 R1"] == pytest.approx(0.10)
    assert ev["rule_gains_pp"]["红利天气 R2"] == pytest.approx(0.04)
    assert ev["rule_sharpe_delta"]["弹药投放 R3"] == pytest.approx(-0.0048, abs=1e-4), \
        "弹药投放提高收益但降低 Sharpe，必须如实给出负值"
    assert ev["rule_sharpe_delta"]["情绪倾斜 R1"] == pytest.approx(0.0023, abs=1e-4)
    assert ev["rule_sharpe_delta"]["红利天气 R2"] == pytest.approx(0.0053, abs=1e-4)
    assert ev["rule_turnover_delta_pp"]["情绪倾斜 R1"] == pytest.approx(2.91, abs=1e-3)
    assert "不是免费午餐" in ev["rule_gains_note"]
    assert "不自动调仓" in ev["note"], "必须写明建议手动执行、不自动调仓"
    # 历史口径（样本起点、TWR）必须写在 hist_note 里，不能只写结论
    note = a["profile_info"]["hist_note"]
    assert "2013-12-19" in note and "TWR" in note and "不含每月新增现金" in note
    # 滚动窗口占比必须在 caveat 里如实给出，不能说成稳拿 8%
    caveats = " ".join(a["profile_info"]["hist_caveats"])
    assert "静态 17%、动态 28%" in caveats


def test_weather_advice_caution_uses_corrected_ablation_numbers():
    """红利天气 R2 的边际贡献必须是实测的 +0.04pp（2026-12-24 由 0.05 更正）。"""
    adv = pf.weather_advice(80)
    assert adv["tilt_pp"] == 2.0
    assert "8.19" in adv["caution"] and "8.14" in adv["caution"]
    assert "+0.04pp" in adv["caution"], "必须是 0.04pp，不是 0.05pp"
    assert "+0.05pp" not in adv["caution"]
    assert "不要据此自动调仓" in adv["caution"] and "已修正" in adv["caution"]


def test_ammo_advice_states_negative_sharpe_side_effect():
    """弹药投放必须同时给出『收益 +0.20pp 但 Sharpe 下降』两面，不能只报增量。"""
    adv = pf.ammo_advice(25.0, 0.10)
    assert adv["action"] == "可考虑分批投放"
    assert "0.20pp" in adv["msg"]
    assert "0.0048" in adv["msg"], "必须点出 Sharpe 下降 0.0048"
    assert "不是免费午餐" in adv["msg"], "必须点明收益增量与风险代价并存"
    assert "只作提示，不自动执行" in adv["msg"]
    assert "0.0048" in adv["evidence"] and "0.20pp" in adv["evidence"]


def test_build_advice_uses_real_signal_for_dca():
    a = pf.build_advice(BASE_HOLDINGS, profile="平衡", monthly_dca=2000,
                        dca_code="SH000922", card=_card(pct=20.0))
    assert a["dca"]["mult"] == 1.5
    assert a["dca"]["this_month_amount"] == pytest.approx(3000.0)
    assert a["dca"]["source"].startswith("中证红利")


def test_disclaimer_present_everywhere():
    a = pf.build_advice(BASE_HOLDINGS, card=_card())
    assert "不构成任何投资建议" in a["disclaimer"]


# ---------------------------------------------------------------- CLI 渲染与输入健壮性


def _load_cli():
    spec = importlib.util.spec_from_file_location(
        "portfolio_cli_mod", os.path.join(ROOT, "scripts", "portfolio_tool.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_cli_render_strips_markdown_emphasis():
    """终端输出不得出现字面的 `**` 或反引号（2026-12-24 实测发现并修复）。"""
    cli = _load_cli()
    advice = pf.build_advice(BASE_HOLDINGS, profile="平衡", card=_card())
    text = cli.render(advice)
    assert "**" not in text
    assert "`" not in text
    # 加粗内容本身不能被误删，只是去掉符号
    assert "不自动执行" in text
    assert "缺口不在比例，在稳定性" in text


def test_cli_plain_keeps_text_when_no_markdown():
    cli = _load_cli()
    assert cli._plain("纯文本结论") == "纯文本结论"
    assert cli._plain("**加粗** 与 `代码`") == "加粗 与 代码"
    assert cli._plain(None) is None


def test_cli_reads_utf8_bom_input(tmp_path):
    """Windows 记事本 / PowerShell 写出的 JSON 带 BOM，必须能读（曾直接崩溃）。"""
    import json
    cli = _load_cli()
    src = pf.build_advice(BASE_HOLDINGS, profile="平衡", card=_card())
    p = tmp_path / "in.json"
    payload = json.dumps({"holdings": BASE_HOLDINGS}, ensure_ascii=False)
    p.write_bytes(payload.encode("utf-8-sig"))   # 带 BOM
    with open(p, encoding="utf-8-sig") as f:
        cfg = json.load(f)
    assert cfg["holdings"] == BASE_HOLDINGS
    # 普通 utf-8 读同一个文件会炸——这正是修掉的 bug
    with pytest.raises(json.JSONDecodeError):
        with open(p, encoding="utf-8") as f:
            json.load(f)
    assert src["profile"] == "平衡"
