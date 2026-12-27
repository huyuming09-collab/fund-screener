# -*- coding: utf-8 -*-
"""本地持仓模块 HTTP 日志的回归测试（不启动服务）。"""
from __future__ import annotations

import sys
from http import HTTPStatus
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import portfolio_module as pm  # noqa: E402


class _Dummy:
    def address_string(self):
        return "127.0.0.1"


def test_log_message_prints_api_request_line(capsys):
    pm.Handler.log_message(_Dummy(), '%s', "POST /api/sync HTTP/1.1\" 200 -")
    out = capsys.readouterr().out
    assert "[portfolio] 127.0.0.1 POST /api/sync HTTP/1.1" in out


def test_log_message_does_not_crash_on_httpstatus_args(capsys):
    """旧实现把 args[0] 当字符串做 'in'，send_error 传 HTTPStatus 时抛 TypeError。"""
    pm.Handler.log_message(_Dummy(), "code %s, message %s", HTTPStatus.BAD_REQUEST, "Bad Request")
    assert capsys.readouterr().out == ""


def test_log_message_ignores_non_api(capsys):
    pm.Handler.log_message(_Dummy(), '"GET /portfolio.html HTTP/1.1" 200 -')
    assert capsys.readouterr().out == ""


def test_fix_state_migrates_legacy_a0_mode_only_when_missing():
    # 旧状态从未填过 A0 → 新默认 auto
    assert pm._fix_state({"settings": {"initial_asset": 0.0}})["settings"]["a0_mode"] == "auto"
    # 旧状态填过固定 A0 → 保留 fixed 旧口径
    assert pm._fix_state({"settings": {"initial_asset": 50000.0}})["settings"]["a0_mode"] == "fixed"
    # 已显式声明 auto 的不因 initial_asset 被改回 fixed
    st = pm._fix_state({"settings": {"initial_asset": 50000.0, "a0_mode": "auto"}})
    assert st["settings"]["a0_mode"] == "auto"
