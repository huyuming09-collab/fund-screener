# -*- coding: utf-8 -*-
"""抓取并缓存指数长历史序列（研究工具，**当前 v2 回测并未使用**）。

⚠ 先读这段，不要被文件名误导
------------------------------
本脚本是 2026-12-24 探索阶段写的，初衷是「抓中证全收益指数序列，把回测窗口拉长到
2006-01（约 21 年）」。**这个初衷没有实现，v2 回测也没有使用本脚本**：

  · 中证官网 `index-perf` 对价格指数与全收益代码都返回数据，但**红利低波 / 红利低波100
    的全收益代码在公开接口里找不到**（`index_csindex_all()` 2411 条里含「全收益」字样的
    只有 1 条），实测 `H30269TR`、`H00269`、`H00952~H00959` 等 71 个候选码**命中 0**；
  · 因此 `scripts/three_bucket_backtest_v2.py` 改为**全部读本地缓存、不联网**：
    D 用 `30269` 价格指数 + 股息率补回，E 用 `000932/000933/000935` 价格指数 + 1.50%/年
    股息补回，窗口起点按**官方发布日**截断为 2013-12-19（不是 2006-01）。
    口径局限已写进 `docs/32 §9`。

本脚本保留的价值只有两件事：① 下面这组**实测核实的发布日铁律**；② 若日后拿到可用的
全收益代码，可用它抓进 `data/cache/tr_<code>.pkl` 再改回测口径。

已核实的日期铁律（2026-12-24 实测，见 docs/32 §2.2）：
  · 红利低波 H30269 价格指数历史 2005-12-30 起，但官方发布日 **2013-12-19**
    → 2013-12-19 之前为回溯编制，不可投资
  · 红利低波100 930955 官方发布日 **2017-05-26** → 该日前不可投资
  · 中证红利 000922 / H00922 官方发布日 2008-05-26
  · 800消费/800医卫/800信息 发布 2009-07-03，但指数基日 2004-12-31
    → **2009-07-03 之前同样是回溯编制，不可投资**
  · 中证全指 000985 发布 2011-08-02；中证1000 000852 发布 2014-10-17

因此本脚本**如实记录每个序列的「历史起点」与「可投资起点（发布日）」两个日期**，
回测脚本按后者截断，绝不把回溯编制段当成可投资历史。

用法
----
    .venv\\Scripts\\python.exe scripts\\fetch_tr_series.py            # 抓全部并缓存
    .venv\\Scripts\\python.exe scripts\\fetch_tr_series.py --list     # 只看清单与缓存状态

只写 data/cache/tr_<code>.pkl，不改任何生产文件、不接周更。**当前没有任何脚本读取这些缓存。**
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
import time
import urllib.request

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "data", "cache")

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
HDRS = {
    "User-Agent": UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Encoding": "gzip",
    "Referer": "https://www.csindex.com.cn/",
    "Accept-Language": "zh-CN,zh;q=0.9",
}
PERF = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
BASIC = "https://www.csindex.com.cn/csindex-home/indexInfo/index-basic-info"

# (中证代码, 说明, 用途)
SERIES = [
    # ---- D 红利桶候选（用户要求：红利低波 / 红利低波100，不用中证红利）
    ("H30269", "中证红利低波动指数（价格指数）", "D 主候选"),
    ("930955", "中证红利低波动100指数（价格指数）", "D 候选"),
    # ---- 验证用（不作为持仓，仅用于「分红因子近似」的误差校验）
    ("000922", "中证红利指数（价格指数）", "验证用"),
    ("H00922", "中证红利全收益指数", "验证用"),
    # ---- E 行业桶（用户要求：股票用行业指数）
    ("H00932", "中证主要消费全收益指数（800消费全收益）", "E 行业"),
    ("H00933", "中证医药卫生全收益指数（800医卫全收益）", "E 行业"),
    ("H00935", "中证信息技术全收益指数（800信息全收益）", "E 行业"),
    ("H00949", "中证农业主题全收益指数", "E 行业"),
    ("H00827", "中证环保产业全收益指数", "E 行业"),
    ("H00989", "中证全指可选消费全收益指数", "E 行业"),
    ("H00991", "中证全指医药卫生全收益指数", "E 行业"),
    ("H00993", "中证全指信息技术全收益指数", "E 行业"),
    ("H00813", "中证细分化工产业主题全收益指数", "E 行业"),
    ("H00811", "中证细分有色金属产业主题全收益指数", "E 行业"),
    # ---- 宽基对照 / 可选
    ("H00300", "沪深300全收益指数", "对照"),
    ("H00985", "中证全指全收益指数", "对照"),
    ("H00852", "中证1000全收益指数", "对照"),
    ("H00906", "中证800全收益指数", "对照"),
    # ---- 尝试命中的行业全收益码（银行/证券，用于行业桶扩充）
    ("H00986", "中证银行全收益指数（待验证）", "E 行业·探测"),
    ("H00975", "中证证券公司全收益指数（待验证）", "E 行业·探测"),
    ("H00967", "中证军工全收益指数（待验证）", "E 行业·探测"),
]

START_DATE = "20011231"
END_DATE = "20261231"


def _get_json(url: str, timeout: int = 30):
    req = urllib.request.Request(url, headers=HDRS)
    resp = urllib.request.urlopen(req, timeout=timeout)
    raw = resp.read()
    if "gzip" in (resp.headers.get("Content-Encoding") or ""):
        raw = gzip.decompress(raw)
    txt = raw.decode("utf-8", "ignore")
    try:
        return json.loads(txt)
    except Exception:
        return None


def fetch_basic(code: str) -> dict:
    """中证 index-basic-info：取权威名称/基日/发布日。"""
    try:
        d = _get_json(f"{BASIC}/{code}")
        if isinstance(d, dict) and isinstance(d.get("data"), dict):
            return d["data"]
    except Exception as e:
        return {"_err": f"{type(e).__name__}: {str(e)[:120]}"}
    return {}


def fetch_perf(code: str, start: str = START_DATE, end: str = END_DATE) -> pd.DataFrame | None:
    """中证 index-perf：日频收盘序列（价格指数与全收益指数同样适用）。"""
    url = f"{PERF}?indexCode={code}&startDate={start}&endDate={end}"
    for attempt in range(3):
        try:
            d = _get_json(url)
            if not isinstance(d, dict) or not d.get("data"):
                return None
            rows = d["data"]
            out = {}
            for r in rows:
                try:
                    ts = pd.Timestamp(str(r.get("tradeDate")))
                    v = float(r.get("close"))
                    out[ts] = v
                except Exception:
                    continue
            if not out:
                return None
            s = pd.Series(out).sort_index()
            s = s[~s.index.duplicated(keep="last")]
            return s.to_frame("close")
        except Exception as e:
            if attempt == 2:
                print(f"    ! {code} 抓取失败：{type(e).__name__}: {str(e)[:110]}")
                return None
            time.sleep(1.2 + attempt)
    return None


def cache_path(code: str) -> str:
    return os.path.join(CACHE, f"tr_{code}.pkl")


def main():
    ap = argparse.ArgumentParser(description="抓取并缓存中证指数长历史序列（研究用）")
    ap.add_argument("--list", action="store_true", help="只打印清单与缓存状态")
    ap.add_argument("--only", nargs="*", default=None, help="只抓指定代码")
    args = ap.parse_args()

    os.makedirs(CACHE, exist_ok=True)
    print(f"{'代码':<10}{'说明':<44}{'用途':<12}{'缓存':<6}")
    print("-" * 92)
    todo = []
    for code, desc, use in SERIES:
        p = cache_path(code)
        has = os.path.exists(p)
        print(f"{code:<10}{desc:<44}{use:<12}{'有' if has else '无':<6}")
        if args.list:
            continue
        if args.only and code not in args.only:
            continue
        todo.append((code, desc, use))

    if args.list:
        print("\n--list 模式，未抓取。")
        return

    print()
    print("=" * 92)
    print("开始抓取（每个序列都如实记录「历史起点」与「可投资起点/发布日」）")
    print("=" * 92)
    manifest = {}
    for code, desc, use in todo:
        print(f"\n[{code}] {desc}")
        basic = fetch_basic(code)
        time.sleep(0.5)
        df = fetch_perf(code)
        time.sleep(0.5)
        if df is None:
            print("   ✗ 无数据（代码可能不存在或接口拒绝）")
            continue
        pub = basic.get("publishDate") or ""
        base = basic.get("basicDate") or ""
        name = basic.get("indexFullNameCn") or basic.get("indexShortNameCn") or ""
        # 发布日不可信判据：publish < 基日 → 该 publish 不可信（中证官网自身存在此类错误）
        pub_suspect = False
        try:
            if pub and base and pd.Timestamp(pub) < pd.Timestamp(base):
                pub_suspect = True
        except Exception:
            pass
        rec = {
            "code": code,
            "desc": desc,
            "use": use,
            "name_cn": name,
            "basic_date": base,
            "publish_date": pub,
            "publish_suspect": pub_suspect,
            "hist_start": str(df.index.min().date()),
            "hist_end": str(df.index.max().date()),
            "n": int(len(df)),
            "last": float(df["close"].iloc[-1]),
            "fetched_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M"),
        }
        df.to_pickle(cache_path(code))
        manifest[code] = rec
        print(f"   ✓ {name}")
        print(f"     历史 {rec['hist_start']} ~ {rec['hist_end']}｜{rec['n']} 行｜末值 {rec['last']:.2f}")
        print(f"     基日 {base or '—'}｜发布日 {pub or '—'}"
              + ("（**发布日早于基日，不可信**）" if pub_suspect else ""))
        time.sleep(0.4)

    mp = os.path.join(CACHE, "tr_manifest.json")
    old = {}
    if os.path.exists(mp):
        try:
            old = json.load(open(mp, encoding="utf-8"))
        except Exception:
            old = {}
    old.update(manifest)
    with open(mp, "w", encoding="utf-8") as f:
        json.dump(old, f, ensure_ascii=False, indent=1)
    print(f"\n缓存清单：{mp}（共 {len(old)} 个序列）")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
