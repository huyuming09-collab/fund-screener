# -*- coding: utf-8 -*-
"""回补上交所官方 50ETF 近月 ATM 隐含波动率历史（2015-02-09 起）。

背景：原 iVIX 源（期权论坛 QVIX）2026-11-18 后停更；市场情绪核心第 4 项改用
上交所官方期权风险指标（`option_risk_indicator_sse`）计算的近月平值 ATM IV。
周更自动补新日期（节假日无数据会被跳过）；**新机器/缓存丢失时运行本脚本一次**，建立 5 年分位底座。

运行（仓库根）：
    .venv/Scripts/python -X utf8 scripts/backfill_atm_iv.py
    .venv/Scripts/python -X utf8 scripts/backfill_atm_iv.py --start 2021-12-01 --workers 6

输出：
    data/cache/atm_iv_hist.pkl  官方历史（生产优先读取）
    data/cache/ivix.pkl         同步为官方历史，下一轮直接生效
"""
from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

import akshare as ak  # noqa: E402

from fundscorer import market as MK  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "cache"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2015-02-09")
    ap.add_argument("--end", default=pd.Timestamp.today().strftime("%Y-%m-%d"))
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    hist_path = CACHE / "atm_iv_hist.pkl"
    ivix_path = CACHE / "ivix.pkl"
    CACHE.mkdir(parents=True, exist_ok=True)
    if hist_path.exists():
        s = pd.read_pickle(hist_path)
        s = s[~s.index.duplicated(keep="last")].sort_index()
    else:
        s = pd.Series(dtype=float)
    have = set(s.index)
    dates = [d for d in pd.bdate_range(args.start, args.end) if d not in have]
    print(f"已有 {len(s)} 个交易日；待补 {len(dates)} 个工作日", flush=True)
    if not dates:
        print("无需回补", flush=True)
        return 0

    def one(d):
        ds = d.strftime("%Y%m%d")
        try:
            df = ak.option_risk_indicator_sse(date=ds)
            v = MK._atm_iv_from_risk(df, ds)
            return (pd.Timestamp(d), v) if v is not None else None
        except Exception:  # noqa: BLE001
            return None

    buf: dict = {}
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futs = [ex.submit(one, d) for d in dates]
        for i, fut in enumerate(as_completed(futs), 1):
            r = fut.result()
            if r is not None:
                buf[r[0]] = r[1]
            if i % 100 == 0:
                if buf:
                    s = pd.concat([s, pd.Series(buf)]).sort_index()
                    s = s[~s.index.duplicated(keep="last")]
                    pd.to_pickle(s, hist_path)
                    buf = {}
                print(f"done {i}/{len(dates)} kept={len(s)} "
                      f"elapsed={time.time() - t0:.0f}s", flush=True)
    if buf:
        s = pd.concat([s, pd.Series(buf)]).sort_index()
        s = s[~s.index.duplicated(keep="last")]
    pd.to_pickle(s, hist_path)
    pd.to_pickle(s, ivix_path)
    print(f"FINAL {len(s)} 条：{s.index.min().date()} ~ {s.index.max().date()}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
