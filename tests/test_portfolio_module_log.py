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
