# -*- coding: utf-8 -*-
"""持仓与定投参考模块 · 本地网页服务（独立模块，不接生产周更/网页构建）。

用法（在仓库根目录）：
    .venv\\Scripts\\python.exe scripts\\portfolio_module.py
    # 浏览器打开 http://127.0.0.1:8765/ （自动尝试打开；--no-browser 可关闭）

说明：
- 状态保存在 data/portfolio_account.json（.gitignore 已忽略，仅本机），另有 .bak 备份。
- 数据读取 web/data.js（eq_index 的 10 年综合估值分位 / 基金候选）。
- 基金净值来自天天基金 pingzhongdata（单位净值），缓存在 data/cache/portfolio_nav/<code>.json。
- 页面打开与每 5 分钟调用 /api/sync：数据更新时重新计算，并按定投计划自动记账（可撤销）。
- 仅标准库 + 现有 .venv；不修改 fundscorer 生产逻辑、评分权重与阈值。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import pickle
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fundscorer import portfolio_account as pa  # noqa: E402

WEB_DIR = ROOT / "web"
DATA_JS = WEB_DIR / "data.js"
STATE_FILE = Path(os.environ.get("PORTFOLIO_STATE_FILE") or (ROOT / "data" / "portfolio_account.json"))
NAV_DIR = Path(os.environ.get("PORTFOLIO_NAV_DIR") or (ROOT / "data" / "cache" / "portfolio_nav"))
NAV_URL = "http://fund.eastmoney.com/pingzhongdata/{code}.js"
NAV_ERR_COOLDOWN_SEC = 300.0
FUND_LIST_FILE = ROOT / "data" / "cache" / "fund_list_all.pkl"
_LOCK = threading.RLock()
_MARKET_CACHE: dict = {"mtime": None, "market": None, "mtime_iso": ""}
_NAV_ERRS: dict[str, tuple[float, str]] = {}
_FUND_META: dict = {"mtime": None, "map": {}}
_STATIC = {
    "/": ("portfolio.html", "text/html; charset=utf-8"),
    "/portfolio.html": ("portfolio.html", "text/html; charset=utf-8"),
    "/portfolio.css": ("portfolio.css", "text/css; charset=utf-8"),
    "/portfolio.js": ("portfolio.js", "application/javascript; charset=utf-8"),
}


# --------------------------------------------------------------------------- 基础
def now_iso() -> str:
    return pa.now_iso()


def _fix_state(st: dict) -> dict:
    d = pa.default_state()
    if not isinstance(st, dict):
        return d
    for k, v in d.items():
        st.setdefault(k, v)
    if not isinstance(st.get("settings"), dict):
        st["settings"] = {}
    # 旧状态没有 a0_mode：已填过固定 A0 的按 fixed 保留旧口径；
    # 从未填过 A0（0/空）的按新默认 auto 处理。
    s = st["settings"]
    if "a0_mode" not in s:
        try:
            old_a0 = float(s.get("initial_asset") or 0)
        except (TypeError, ValueError):
            old_a0 = 0.0
        s["a0_mode"] = "fixed" if old_a0 > 0 else "auto"
    for k, v in pa.default_settings().items():
        s.setdefault(k, v)
    for k in ("holdings", "plans", "trades"):
        if not isinstance(st.get(k), list):
            st[k] = []
    for k in ("sell_plans", "processed"):
        if not isinstance(st.get(k), dict):
            st[k] = {}
    if not isinstance(st.get("a0_lock"), dict):
        st["a0_lock"] = {}
    return st


def load_state() -> dict:
    for path in (STATE_FILE, STATE_FILE.with_name(STATE_FILE.name + ".bak")):
        if path.exists():
            try:
                return _fix_state(json.loads(path.read_text(encoding="utf-8")))
            except Exception as exc:  # 损坏则尝试备份
                print(f"[portfolio] 读取 {path.name} 失败：{exc}", flush=True)
    return pa.default_state()


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(state, ensure_ascii=False, indent=2)
    tmp = STATE_FILE.with_name(STATE_FILE.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    if STATE_FILE.exists():
        try:
            STATE_FILE.with_name(STATE_FILE.name + ".bak").write_text(
                STATE_FILE.read_text(encoding="utf-8"), encoding="utf-8")
        except OSError:
            pass
    os.replace(tmp, STATE_FILE)


# --------------------------------------------------------------------------- 估值数据
def get_market() -> dict:
    """读取 web/data.js（按 mtime 缓存）。"""
    with _LOCK:
        if not DATA_JS.exists():
            raise FileNotFoundError(f"找不到 {DATA_JS}")
        mt = DATA_JS.stat().st_mtime
        if _MARKET_CACHE.get("market") is not None and _MARKET_CACHE.get("mtime") == mt:
            return _MARKET_CACHE["market"]
        raw = DATA_JS.read_text(encoding="utf-8")
        market = pa.parse_web_data(raw)
        market["mtime_iso"] = _dt.datetime.fromtimestamp(mt).astimezone().isoformat(timespec="seconds")
        _MARKET_CACHE.update({"mtime": mt, "market": market, "mtime_iso": market["mtime_iso"]})
        return market


def load_fund_meta(code: str) -> dict | None:
    """从本地全量基金清单取基金名称与类型（pkl 按 mtime 缓存；不联网）。"""
    code = str(code or "").strip()
    try:
        mt = FUND_LIST_FILE.stat().st_mtime
        if _FUND_META.get("mtime") != mt:
            raw = pickle.loads(FUND_LIST_FILE.read_bytes())
            mp = {}
            for row in raw or []:
                try:
                    c = str(row[0])
                    mp[c] = {"name": str(row[2] or ""), "type": str(row[3] or "") if len(row) > 3 else ""}
                except Exception:
                    continue
            _FUND_META.update({"mtime": mt, "map": mp})
    except Exception:
        return None
    return (_FUND_META.get("map") or {}).get(code)


# --------------------------------------------------------------------------- 基金净值
def _age_hours(iso_value) -> float:
    if not iso_value:
        return 1e9
    try:
        s = str(iso_value).replace("Z", "+00:00")
        t = _dt.datetime.fromisoformat(s)
        if t.tzinfo is None:
            t = t.replace(tzinfo=_dt.timezone.utc)
        return (_dt.datetime.now(_dt.timezone.utc) - t).total_seconds() / 3600.0
    except Exception:
        return 1e9


def _nav_path(code: str) -> Path:
    return NAV_DIR / f"{code}.json"


def load_nav_cache(code: str) -> dict | None:
    p = _nav_path(code)
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if d.get("navs"):
            return d
    except Exception:
        return None
    return None


def save_nav_cache(data: dict) -> None:
    NAV_DIR.mkdir(parents=True, exist_ok=True)
    code = str(data.get("code") or "")
    p = _nav_path(code)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def _http_get(url: str, timeout: float = 15.0) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
        "Referer": "http://fund.eastmoney.com/",
        "Accept": "*/*",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return raw.decode("utf-8", "ignore")


def fetch_nav(code: str, current: dict | None = None, force: bool = False) -> tuple[dict | None, str | None]:
    """抓取单只基金净值；失败时返回旧缓存（若有）和错误文本。"""
    code = str(code or "").strip()
    now_m = time.monotonic()
    if not force:
        last = _NAV_ERRS.get(code)
        if last and now_m - last[0] < NAV_ERR_COOLDOWN_SEC:
            return current, last[1]
    try:
        raw = _http_get(NAV_URL.format(code=code))
        data = pa.parse_fund_js(raw, code)
        data["fetched_at"] = now_iso()
        data["source"] = "eastmoney-pingzhongdata"
        save_nav_cache(data)
        _NAV_ERRS.pop(code, None)
        return data, None
    except Exception as exc:
        msg = f"{type(exc).__name__}: {exc}"
        _NAV_ERRS[code] = (now_m, msg)
        print(f"[portfolio] 取 {code} 净值失败：{msg}", flush=True)
        return current, msg


def ensure_quotes(state: dict, force: bool = False, fetch: bool = True) -> tuple[dict, dict]:
    """读取持仓涉及的基金净值；fetch=True 时对过期/缺失缓存联网刷新。"""
    codes = sorted({str(h.get("code") or "") for h in state.get("holdings") or []
                    if not pa.is_cash_holding(h) and str(h.get("code") or "").strip()})
    ttl = float((state.get("settings") or {}).get("nav_ttl_hours") or 3.0)
    quotes: dict = {}
    errors: dict = {}
    for code in codes:
        cache = load_nav_cache(code)
        if fetch:
            need = force or cache is None or _age_hours(cache.get("fetched_at")) >= ttl
            if need:
                new_cache, err = fetch_nav(code, cache, force=force)
                if new_cache:
                    cache = new_cache
                if err:
                    errors[code] = err
        if cache and cache.get("navs"):
            quotes[code] = cache
    return quotes, errors


def lookup_fund(code: str, force: bool = False, ttl_hours: float = 3.0) -> dict:
    code = str(code or "").strip()
    if not (len(code) == 6 and code.isdigit()):
        return {"ok": False, "error": "基金代码需为 6 位数字"}
    cache = load_nav_cache(code)
    err = None
    if force or cache is None or _age_hours(cache.get("fetched_at")) >= ttl_hours:
        cache, err = fetch_nav(code, cache, force=force)
    if not cache:
        return {"ok": False, "error": f"未取到 {code} 的净值：{err or '无缓存'}"}
    nd, nav = pa._latest_nav(cache)
    meta = load_fund_meta(code) or {}
    name = cache.get("name") or meta.get("name") or code
    try:
        market = get_market()
    except Exception:
        market = {}
    det = pa.classify_fund(code, name, meta.get("type") or "", market)
    return {
        "ok": True, "code": code, "name": name,
        "nav": nav, "nav_date": nd, "fetched_at": cache.get("fetched_at"),
        "refresh_error": err,
        "fund_type": det["fund_type"], "bucket": det["bucket"], "bucket_label": det["bucket_label"],
        "child_label": det.get("child_label") or det["bucket_label"],
        "index_code": det["index_code"], "index_name": det["index_name"], "reason": det["reason"],
    }


def handle_classify(payload: dict) -> dict:
    """批量识别：用本地基金清单的类型/名称和估值库指数（不联网、不写状态）。"""
    market = get_market()
    items = (payload or {}).get("items") or []
    out = []
    for it in items[:200]:
        if not isinstance(it, dict):
            continue
        code = str(it.get("code") or "").strip()
        if not (len(code) == 6 and code.isdigit()):
            continue
        meta = load_fund_meta(code) or {}
        name = str(it.get("name") or meta.get("name") or "")
        ft = meta.get("type") or ""
        det = pa.classify_fund(code, name, ft, market)
        row = {"id": it.get("id"), "code": code, "name": name or code}
        row.update(det)
        out.append(row)
    return {"ok": True, "items": out}


# --------------------------------------------------------------------------- 业务服务
def _decorate_view(view: dict, market: dict, nav_errors: dict | None = None) -> dict:
    data = view.setdefault("data", {})
    data["mtime"] = market.get("mtime_iso") or ""
    data["asof"] = market.get("asof") or ""
    errs = nav_errors or {}
    if errs:
        brief = "；".join(f"{c}: {str(e)[:60]}" for c, e in list(errs.items())[:6])
        view.setdefault("warnings", []).append(f"部分基金净值刷新失败（使用已有缓存）：{brief}")
    return view


def sync_state(force_nav: bool = False) -> dict:
    """读取最新 data.js/净值 → 同步卖出计划状态、执行定投自动记账（幂等）→ 保存 → 返回视图。"""
    with _LOCK:
        state = _fix_state(load_state())
        market = get_market()
        quotes, nav_errors = ensure_quotes(state, force=force_nav, fetch=True)
        # 自动补全空名称
        for h in state.get("holdings") or []:
            if pa.is_cash_holding(h):
                continue
            q = quotes.get(str(h.get("code") or ""))
            if q and (not h.get("name") or h.get("name") == h.get("code")):
                h["name"] = q.get("name") or h.get("name")
        today = _dt.date.today().isoformat()
        state, events = pa.process_week(state, market, quotes, today=today)
        save_state(state)
        view = pa.build_view(state, market, quotes, today=today)
        _decorate_view(view, market, nav_errors)
        for ev in events:
            print(f"[portfolio] {ev}", flush=True)
        return {"ok": True, "state": state, "view": view, "events": events, "nav_errors": nav_errors}


def get_state_view() -> dict:
    """只读 cached 净值与估值，不联网、不记账（页面先用 /api/sync）。"""
    with _LOCK:
        state = _fix_state(load_state())
        market = get_market()
        quotes, nav_errors = ensure_quotes(state, force=False, fetch=False)
        view = pa.build_view(state, market, quotes, today=_dt.date.today().isoformat())
        _decorate_view(view, market, nav_errors)
        return {"ok": True, "state": state, "view": view, "events": []}


def handle_save(payload: dict) -> dict:
    with _LOCK:
        existing = _fix_state(load_state())
        st, errs = pa.merge_editable(existing, payload if isinstance(payload, dict) else {})
        if errs:
            return {"ok": False, "error": "；".join(errs), "errors": errs}
        save_state(st)
        return sync_state(force_nav=False)


def handle_sell_confirm(payload: dict) -> dict:
    with _LOCK:
        index_code = str((payload or {}).get("index_code") or "")
        state = _fix_state(load_state())
        market = get_market()
        quotes, nav_errors = ensure_quotes(state, force=False, fetch=True)
        state, trade, err = pa.confirm_sell(state, market, quotes, index_code)
        if err:
            return {"ok": False, "error": err}
        events = [f"已记录卖出：{trade.get('description')} {trade.get('amount', 0):.2f} 元（回款入弹药·债券基金）"]
        state["last_events"] = {"at": now_iso(), "asof": market.get("asof"), "items": events}
        save_state(state)
        view = pa.build_view(state, market, quotes, today=_dt.date.today().isoformat())
        _decorate_view(view, market, nav_errors)
        print(f"[portfolio] {events[0]}", flush=True)
        return {"ok": True, "state": state, "view": view, "events": events, "trade": trade}


def handle_undo(payload: dict) -> dict:
    with _LOCK:
        trade_id = str((payload or {}).get("trade_id") or "")
        state = _fix_state(load_state())
        market = get_market()
        quotes, nav_errors = ensure_quotes(state, force=False, fetch=False)
        state, trade, err = pa.undo_trade(state, trade_id)
        if err:
            return {"ok": False, "error": err}
        events = [f"已撤销交易：{trade.get('description')}（{trade.get('amount', 0):.2f} 元）"]
        state["last_events"] = {"at": now_iso(), "asof": market.get("asof"), "items": events}
        save_state(state)
        view = pa.build_view(state, market, quotes, today=_dt.date.today().isoformat())
        _decorate_view(view, market, nav_errors)
        return {"ok": True, "state": state, "view": view, "events": events, "trade": trade}


def handle_import(payload: dict) -> dict:
    with _LOCK:
        incoming = payload.get("state") if isinstance(payload, dict) and isinstance(payload.get("state"), dict) else payload
        if not isinstance(incoming, dict):
            return {"ok": False, "error": "导入内容不是有效的备份 JSON"}
        base = pa.default_state()
        merged, errs = pa.merge_editable(base, {
            "holdings": incoming.get("holdings") or [],
            "plans": incoming.get("plans") or [],
            "settings": incoming.get("settings") or {},
        })
        if errs:
            return {"ok": False, "error": "导入数据校验失败：" + "；".join(errs), "errors": errs}
        # 还原交易与状态（只保留与当前计划/指数相关的部分）
        if isinstance(incoming.get("trades"), list):
            merged["trades"] = [t for t in incoming["trades"] if isinstance(t, dict)]
        live_idx = {h.get("index_code") for h in merged.get("holdings") or []
                    if h.get("bucket") == "ammo_index" and h.get("index_code")}
        if isinstance(incoming.get("sell_plans"), dict):
            merged["sell_plans"] = {k: v for k, v in incoming["sell_plans"].items()
                                    if k in live_idx and isinstance(v, dict)}
        if isinstance(incoming.get("processed"), dict):
            plan_ids = {p["id"] for p in merged.get("plans") or []}
            merged["processed"] = {k: v for k, v in incoming["processed"].items() if k in plan_ids}
        if isinstance(incoming.get("last_events"), dict):
            merged["last_events"] = incoming["last_events"]
        save_state(merged)
        return sync_state(force_nav=False)


# --------------------------------------------------------------------------- HTTP
def _read_json(handler: BaseHTTPRequestHandler) -> dict:
    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0:
        return {}
    if length > 8 * 1024 * 1024:
        raise ValueError("请求体过大")
    raw = handler.rfile.read(length)
    return json.loads(raw.decode("utf-8") or "{}")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "PortfolioLocal/1.0"

    def log_message(self, fmt, *args):  # 安静一点，只打印 API 错误/同步事件
        try:
            text = fmt % args if args else str(fmt)
        except Exception:  # send_error 可能传 HTTPStatus/非字符串，日志不能再抛异常
            text = f"{fmt} {args!r}"
        if "/api/" in text:
            print(f"[portfolio] {self.address_string()} {text}", flush=True)

    def _send_json(self, obj: dict, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, filename: str, content_type: str) -> None:
        path = (WEB_DIR / filename).resolve()
        if not path.exists() or path.parent != WEB_DIR.resolve():
            self._send_json({"ok": False, "error": "not found"}, 404)
            return
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _handle(self, method: str) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        try:
            if path in ("/", "/portfolio.html", "/portfolio.css", "/portfolio.js"):
                fn, ct = _STATIC[path]
                return self._send_file(fn, ct)
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path == "/api/state" and method == "GET":
                return self._send_json(get_state_view())
            if path == "/api/sync":
                force = str((qs.get("force") or [""])[0]).lower() in ("1", "true", "yes")
                return self._send_json(sync_state(force_nav=force))
            if path == "/api/fund" and method == "GET":
                code = str((qs.get("code") or [""])[0])
                force = str((qs.get("force") or [""])[0]).lower() in ("1", "true", "yes")
                return self._send_json(lookup_fund(code, force=force))
            if path == "/api/export" and method == "GET":
                with _LOCK:
                    return self._send_json({"ok": True, "state": _fix_state(load_state())})
            if method == "POST":
                payload = _read_json(self)
                if path == "/api/save":
                    return self._send_json(handle_save(payload))
                if path == "/api/classify":
                    return self._send_json(handle_classify(payload))
                if path == "/api/sell_confirm":
                    return self._send_json(handle_sell_confirm(payload))
                if path == "/api/trade_undo":
                    return self._send_json(handle_undo(payload))
                if path == "/api/import":
                    return self._send_json(handle_import(payload))
                if path == "/api/sync":
                    force = str((payload or {}).get("force") or "").lower() in ("1", "true", "yes")
                    return self._send_json(sync_state(force_nav=force))
            self._send_json({"ok": False, "error": f"未知接口：{method} {path}"}, 404)
        except Exception as exc:
            traceback.print_exc()
            try:
                self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)
            except Exception:
                pass

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="持仓与定投参考 · 本地网页模块")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORTFOLIO_PORT") or 8765))
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}/portfolio.html"
    print(f"[portfolio] 已启动：{url}", flush=True)
    print(f"[portfolio] 状态文件：{STATE_FILE}", flush=True)
    print("[portfolio] 关闭本窗口或 Ctrl+C 停止；状态只保存在本机。", flush=True)
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[portfolio] 已停止", flush=True)
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
