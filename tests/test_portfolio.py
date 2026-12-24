# -*- coding: utf-8 -*-
"""组合比例参考工具的单元测试。

为什么需要这个文件
------------------
这个工具要直接告诉用户「你该买多少、这个月投几倍钱」，算错一个数就是真金白银的错。
本测试钉死四类不变量：

1. **权重恒等式**：参考比例与投后比例必须严格合计为 1，不为负；
2. **现金守恒**：新增资金必须恰好投完（或明确留在 leftover），不得凭空多投或少投；
3. **用户规则**：结余优先进债仓必须真的优先；债仓下限、弹药下限必须被体检抓到；
4. **诚实性**：定投倍数永不为 0（趋势市里停投已被证伪）；8% 目标在样本内必须被判为不可达；
   口径冲突必须被检出而不是被静默改掉。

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


# ---------------------------------------------------------------- 归类与校验


def test_infer_bucket_keywords():
    assert pf.infer_bucket("中证红利基金")[0] == "D"
    assert pf.infer_bucket("自由现金流指数基金")[0] == "D"
    assert pf.infer_bucket("中短债基金")[0] == "B"
    assert pf.infer_bucket("长债纯债")[0] == "B"
    assert pf.infer_bucket("货币基金")[0] == "A"
    assert pf.infer_bucket("沪深300联接")[0] == "E"
    assert pf.infer_bucket("纳指100联接")[0] == "E"
    # 认不出来时归 E，但必须标记为推断
    b, inferred = pf.infer_bucket("某某优选")
    assert b == "E" and inferred is True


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


def test_weather_advice_carries_negative_evidence_caution():
    """天气规则的负贡献证据必须随提示一起给出（docs/31：关掉反而更好）。"""
    for score in (75, 26.3, 50, None):
        adv = pf.weather_advice(score)
        assert adv.get("caution"), f"天气提示缺少证据 caution：{score}"
        assert "3.39" in adv["caution"] and "3.33" in adv["caution"]
        assert "不要据此自动调仓" in adv["caution"]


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


def test_goal_8pct_reported_unreachable():
    """样本内 8% 必须被判为不可达，且缺口为正。"""
    g = pf.goal_assessment("平衡", 0.08)
    assert g["reachable"] is False
    assert g["gap_pp"] == pytest.approx((0.08 - 0.0323) * 100, abs=1e-6)
    assert g["hist_share_8pct"] == 0.0
    assert "没有一个达到" in g["verdict"] or "没有达到" in g["verdict"]


def test_goal_assessment_honest_about_full_equity():
    g = pf.goal_assessment("平衡", 0.08)
    text = " ".join(o["detail"] for o in g["options"])
    assert "100%" in text and "3.69%" in text, "必须说明 100% 全权益也只有 3.69%"
    assert "35.11%" in text or "-35.11%" in text or "−35.11%" in text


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
    assert pf.recommend_profile(0.15)["profile"] == "稳健"
    assert pf.recommend_profile(0.18)["profile"] == "平衡"
    assert pf.recommend_profile(0.30)["profile"] == "进取"
    assert pf.recommend_profile(None)["profile"] == pf.DEFAULT_PROFILE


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
    assert a["goal"]["reachable"] is False
    assert a["disclaimer"]


def test_build_advice_uses_real_signal_for_dca():
    a = pf.build_advice(BASE_HOLDINGS, profile="平衡", monthly_dca=2000,
                        dca_code="SH000922", card=_card(pct=20.0))
    assert a["dca"]["mult"] == 1.5
    assert a["dca"]["this_month_amount"] == pytest.approx(3000.0)
    assert a["dca"]["source"].startswith("中证红利")


def test_disclaimer_present_everywhere():
    a = pf.build_advice(BASE_HOLDINGS, card=_card())
    assert "不构成任何投资建议" in a["disclaimer"]
