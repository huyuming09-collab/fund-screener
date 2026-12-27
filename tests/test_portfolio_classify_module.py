# -*- coding: utf-8 -*-
"""持仓模块：批量识别接口的回归测试（不启动 HTTP 服务、不联网）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import portfolio_module as pm  # noqa: E402


def test_handle_classify_uses_fund_meta_and_market(monkeypatch):
    market = {"indices": {"IDX1": {"code": "IDX1", "name": "中证500", "funds": [{"code": "025497"}]}}}
    monkeypatch.setattr(pm, "get_market", lambda: market)

    def fake_meta(code):
        return {"name": "某某中证500指数A", "type": "指数型-股票"} if code == "025497" else None

    monkeypatch.setattr(pm, "load_fund_meta", fake_meta)
    out = pm.handle_classify({"items": [
        {"id": "h1", "code": "025497"},
        {"id": "h2", "code": "bad"},
        {"id": "h3", "code": "110017", "name": "某某纯债债券A"},
    ]})
    assert out["ok"] is True
    by_id = {x["id"]: x for x in out["items"]}
    assert set(by_id) == {"h1", "h3"}
    assert by_id["h1"]["bucket"] == "ammo_index" and by_id["h1"]["index_code"] == "IDX1"
    assert by_id["h3"]["bucket"] == "bond"


def test_handle_classify_empty_payload():
    out = pm.handle_classify({})
    assert out == {"ok": True, "items": []}
