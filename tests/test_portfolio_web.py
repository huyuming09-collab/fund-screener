# -*- coding: utf-8 -*-
"""持仓/定投参考页前端持久 smoke：用真实 build_view 夹具驱动 Node 假 DOM。"""
from __future__ import annotations

import copy
import datetime as dt
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from fundscorer import portfolio_account as pa

ROOT = Path(__file__).resolve().parents[1]
ASOF = "2026-12-25"


def _idx(code, name, p, *, type_, hist="近10年", vdate=ASOF):
    return {
        "code": code, "cs": code, "name": name, "type": type_, "group": type_,
        "history_label": hist, "method_label": "", "comp_pct": p,
        "valuation_date": vdate, "percentile": None, "ret_1y": None, "ret_3y": None,
        "funds": [],
    }


def _fund(hid, code, name, bucket, index_code, shares):
    return {
        "id": hid, "kind": "fund", "code": code, "name": name, "bucket": bucket,
        "shares": shares, "amount": None, "index_code": index_code, "note": "",
    }


def _cash(hid, name, bucket, amount):
    return {
        "id": hid, "kind": "cash", "code": "", "name": name, "bucket": bucket,
        "shares": None, "amount": amount, "index_code": None, "note": "",
    }


def _plan(pid, hid, index_code, start_asof="2026-12-18", *, exec_mode="legacy",
          custom_freq=None, custom_amount=0.0):
    p = {
        "id": pid, "holding_id": hid, "index_code": index_code, "source": "external",
        "ammo_holding_id": None, "active": True, "start_asof": start_asof,
        "created_at": "2026-12-18T00:00:00+00:00", "note": "",
    }
    if exec_mode == "legacy":
        p["exec_mode"] = "legacy"
    else:
        p["exec_mode"] = "custom"
        p["custom_freq"] = custom_freq or "weekly"
        p["custom_amount"] = custom_amount
    return p


def _quote(code, day, nav=1.0):
    return {
        "code": code, "name": f"基金{code}", "navs": [[day, nav]],
        "fetched_at": "2026-12-25T12:00:00+00:00",
    }


def _fixture():
    indices = []
    for i in range(40):
        code = f"IDX{i:02d}"
        # IDX00 估值早已过时；奇数编号为行业，便于测试类型过滤 20 条。
        vdate = "2024-01-01" if i == 0 else ASOF
        hist = "近10年" if i % 3 == 0 else ("近5年" if i % 3 == 1 else "上市以来")
        indices.append(_idx(code, f"测试指数{i:02d}", float(i),
                            type_="行业" if i % 2 else "宽基", hist=hist, vdate=vdate))
    market = {
        "asof": ASOF, "generated_at": ASOF + "T18:10:00+08:00",
        "indices": {x["code"]: x for x in indices},
    }
    holdings = [
        _fund("h1", "025497", "红利测试基金", "dividend", "IDX05", 100.0),
        _fund("h2", "110020", "陈旧净值债基", "bond", None, 100.0),
        _fund("h4", "025498", "指数定投测试", "ammo_index", "IDX10", 100.0),
        _fund("h5", "025499", "新计划测试", "fcf", "IDX07", 10.0),
        _fund("h6", "025500", "持有不动测试", "value100", "IDX30", 100.0),
        _cash("hc", "弹药现金测试", "ammo_cash", 5000.0),
    ]
    plans = [
        _plan("p1", "h1", "IDX05"),
        _plan("p2", "h4", "IDX10"),
        _plan("p3", "h5", "IDX07", start_asof=ASOF),
        _plan("p4", "h6", "IDX30"),
    ]
    quotes = {
        "025497": _quote("025497", ASOF, 1.0),
        # 故意用很早的净值日，让“净值较旧”提醒不受运行当天日期影响。
        "110020": _quote("110020", "2020-01-01", 1.0),
        "025498": _quote("025498", ASOF, 1.0),
        "025499": _quote("025499", ASOF, 1.0),
        "025500": _quote("025500", ASOF, 1.0),
    }
    st = pa.default_state()
    st["settings"]["a0_mode"] = "fixed"
    st["settings"]["dca_mode"] = "classic"   # 旧页面行为用 classic 夹具覆盖；新默认 SQ40 见下方夹具
    st["settings"]["initial_asset"] = 100000.0
    st["holdings"] = holdings
    st["plans"] = plans
    main = {
        "state": st,
        "view": pa.build_view(st, market, quotes, today=ASOF),
    }
    st2 = copy.deepcopy(st)
    st2["settings"]["initial_asset"] = 0.0
    wait = {
        "state": st2,
        "view": pa.build_view(st2, market, quotes, today=ASOF),
    }
    # SQ40 夹具：在经典夹具上补 4 只 ammo_index 计划 → 参与 N=5（h4/IDX10 + 4 只新计划）
    sq_state = copy.deepcopy(st)
    for i, (hid, code, idx) in enumerate([
        ("h7", "025501", "IDX03"),
        ("h8", "025502", "IDX04"),
        ("h9", "025503", "IDX12"),
        ("h10", "025504", "IDX14"),
    ], start=5):
        sq_state["holdings"].append(_fund(hid, code, f"SQ40定投{i}", "ammo_index", idx, 10.0))
        sq_state["plans"].append(_plan(f"p{i}", hid, idx))
        quotes[code] = _quote(code, ASOF, 1.0)
    sq_state["settings"]["dca_mode"] = "sq40"
    sq_state["settings"]["a0_mode"] = "auto"
    sq_state["settings"]["sq40_a0"] = 56993.0  # 旧字段，应被忽略
    sq40 = {"state": sq_state, "view": pa.build_view(sq_state, market, quotes, today=ASOF)}

    sq_wait_state = copy.deepcopy(sq_state)
# SQ40 未锁定：本季无锁定值时按当前总资产预览；把全部持仓市值归零触发“待算每份基数”
    for h in sq_wait_state["holdings"]:
        if h["kind"] == "cash":
            h["amount"] = 0.0
        else:
            h["shares"] = 0.0
    sq40wait = {"state": sq_wait_state, "view": pa.build_view(sq_wait_state, market, quotes, today=ASOF)}
    # 已锁定夹具：当季 A0 锁定为 5450（SQ40 夹具总资产），季内即使总资产变化也不改写
    sq_locked_state = copy.deepcopy(sq_state)
    sq_locked_state["a0_lock"] = {"quarter": "2026Q4", "a0": 5450.0}
    sq_locked_state["settings"]["initial_asset"] = 5450.0
    sq40locked = {"state": sq_locked_state, "view": pa.build_view(sq_locked_state, market, quotes, today=ASOF)}

    # 自定义定投夹具：已设置每月 500 元，处于待净值状态；参考档位/参考金额照常展示。
    custom_state = copy.deepcopy(st)
    custom_state["holdings"].append(_fund("h11", "025505", "自定义定投测试", "ammo_index", "IDX20", 10.0))
    custom_state["plans"].append(_plan("p11", "h11", "IDX20", start_asof="2026-11-27",
                                       exec_mode="custom", custom_freq="monthly",
                                       custom_amount=500.0))
    custom_quotes = copy.deepcopy(quotes)
    custom_quotes["025505"] = _quote("025505", ASOF, 1.0)
    custom = {"state": custom_state, "view": pa.build_view(custom_state, market, custom_quotes, today=ASOF)}
    # 未设置自定义定投的夹具：新增一只自定义计划，还没有填周期与金额。
    unsetup_state = copy.deepcopy(custom_state)
    unsetup_state["holdings"].append(_fund("h12", "025506", "待设置定投测试", "ammo_index", "IDX21", 10.0))
    unsetup_state["plans"].append(_plan("p12", "h12", "IDX21", start_asof=ASOF,
                                        exec_mode="custom", custom_freq="weekly", custom_amount=0.0))
    unsetup_quotes = copy.deepcopy(custom_quotes)
    unsetup_quotes["025506"] = _quote("025506", ASOF, 1.0)
    unsetup = {"state": unsetup_state,
               "view": pa.build_view(unsetup_state, market, unsetup_quotes, today=ASOF)}
    return {"main": main, "wait": wait, "sq40": sq40, "sq40wait": sq40wait,
            "sq40locked": sq40locked, "custom": custom, "unsetup": unsetup}


def test_portfolio_frontend_smoke(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node 不可用，跳过前端 smoke")
    fx = _fixture()
    # 夹具经确认可 JSON 序列化（真实 view 里不应有 date 对象）。
    path = tmp_path / "portfolio_fixture.json"
    path.write_text(json.dumps(fx, ensure_ascii=False), encoding="utf-8")
    proc = subprocess.run(
        [node, str(ROOT / "tests" / "smoke_portfolio.js"), str(path)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "SMOKE PASS" in proc.stdout
