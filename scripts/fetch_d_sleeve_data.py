#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""抓取「30% 红利低波」桶的三条真实指数序列（研究用，不接周更管线）。

口径（用户 2026-12-29 明确）：总分配 30% 红利低波 = 20% 红利低波100 + 5% 自由现金流 + 5% 价值100，
10% 债券底仓，60% 流动仓位。指数用全收益口径，尽量贴近实际基金的含分红表现：

  - 中证红利低波动100：930955 价格 × 真实股息率（用 scripts/portfolio_ratio_optimizer.build_tri 近似）
    → data/cache/tr_930955.pkl（中证官网 index-perf，2017 起）
  - 国证自由现金流：980092 的价格指数，官方全收益版本 480092（CNI 名称「自由现金流R」）
    → data/cache/cni_tr_480092.pkl
  - 国证价值100：980081 的价格指数，官方全收益版本 480081（CNI 名称「价值100R」）
    → data/cache/cni_tr_480081.pkl

为什么不用 docs/48 里的 932365：该指数 2024-12 才发布（之前是回填），真实可投资期太短；
用户实际持仓的华夏国证自由现金流联接跟踪的是国证自由现金流 980092，故此处改用官方全收益 480092。

用法： .venv\\Scripts\\python.exe scripts/fetch_d_sleeve_data.py
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import pandas as pd

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
CACHE = ROOT / "data" / "cache"
sys.path.insert(0, str(SCRIPTS))

import fetch_tr_series as fts  # noqa: E402

CNI_URL = "http://hq.cnindex.com.cn/market/market/getIndexDailyDataWithDataFormat"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"


def fetch_cni_tr(code: str, start: str = "2012-01-01", end: str = "2026-12-31") -> pd.DataFrame:
    """国证指数官方日频行情（全收益代码 480xxx）。返回 index=日期、列 close 的 DataFrame。"""
    params = urllib.parse.urlencode({
        "indexCode": code, "startDate": start, "endDate": end, "frequency": "day",
    })
    req = urllib.request.Request(f"{CNI_URL}?{params}", headers={
        "User-Agent": UA, "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.cnindex.com.cn/",
    })
    last_err = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                d = json.loads(resp.read().decode("utf-8", "ignore"))
            payload = d.get("data") or {}
            rows = payload.get("data") or []
            if not rows:
                raise ValueError(f"空数据: {str(d)[:160]}")
            item = payload.get("item") or []
            i_date = item.index("timestamp") if "timestamp" in item else 0
            i_close = item.index("close") if "close" in item else 5
            out = {}
            for r in rows:
                try:
                    out[pd.Timestamp(str(r[i_date]))] = float(r[i_close])
                except Exception:
                    continue
            s = pd.Series(out).sort_index()
            s = s[~s.index.duplicated(keep="last")]
            if s.empty:
                raise ValueError("解析后无有效收盘数据")
            df = s.to_frame("close")
            df.attrs["index_name"] = payload.get("indexName", "")
            print(f"    CNI {code} {payload.get('indexName', '')}: {len(df)} 行 {df.index.min().date()} ~ {df.index.max().date()}")
            return df
        except Exception as e:
            last_err = e
            if attempt < 2:
                time.sleep(1.5 + attempt)
    raise RuntimeError(f"CNI {code} 抓取失败: {type(last_err).__name__}: {last_err}")


def main() -> int:
    ap = argparse.ArgumentParser(description="抓取 30% 红利低波桶三指数（研究用）")
    ap.add_argument("--start", default="2012-01-01", help="CNI 起始日期 YYYY-MM-DD")
    ap.add_argument("--end", default=pd.Timestamp.today().strftime("%Y-%m-%d"), help="结束日期 YYYY-MM-DD")
    args = ap.parse_args()
    CACHE.mkdir(parents=True, exist_ok=True)

    # 1) 中证 930955 价格
    csi = fts.fetch_perf("930955", start="20170101", end=args.end.replace("-", ""))
    if csi is None or csi.empty:
        raise SystemExit("中证 930955 抓取失败")
    csi.to_pickle(CACHE / "tr_930955.pkl")
    print(f"    CSI 930955 价格: {len(csi)} 行 {csi.index.min().date()} ~ {csi.index.max().date()} -> tr_930955.pkl")

    # 2) 国证全收益：480092 自由现金流、480081 价值100
    for code, label in (("480092", "国证自由现金流全收益（自由现金流R）"),
                        ("480081", "国证价值100全收益（价值100R）")):
        df = fetch_cni_tr(code, start=args.start, end=args.end)
        df.to_pickle(CACHE / f"cni_tr_{code}.pkl")
        print(f"    {code} {label}: 最新 {df['close'].iloc[-1]:.4f} ({df.index.max().date()}) -> cni_tr_{code}.pkl")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
