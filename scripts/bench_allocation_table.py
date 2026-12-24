# -*- coding: utf-8 -*-
"""配置对照表：在同一口径下横向比较各种静态配置。

为什么需要这个脚本
------------------
用户要一份「方便看和理解的回测数据对比表」。`docs/32` 里已有三档参考比例、
E 桶敏感性、权益中枢扫描、起点敏感性、动态规则消融，但**缺一张「把各种
常见配置摆在同一张表里」的横向对照**——纯债、纯红利、股债二八到八二、
两仓 60/40 等。

问题在于：这些数字此前散落在 v1 与 v2 两套口径里。v1（docs/31 §0-A）用的是
**真实基金复权净值**、窗口 2015-05 起、无股息补回；v2（docs/32）用的是
**价格指数 + 股息补回的近似全收益**、窗口 2013-12-19 起。两者直接并列会
得出错误结论，所以这里**全部在 v2 的 W1/EA 口径下重算一遍**，保证表中每一行
的窗口、资产序列、成本、再平衡、Sharpe 无风险利率假设完全一致。

口径（与 `three_bucket_backtest_v2.py` 逐项相同）
  - 窗口 W1：2013-12-19 ~ 2026-11-30（12.9 年），全程可投资
  - 资产：D=30269 价格指数+股息率补回，E=000932/000933/000935 等权+1.5%/年补回，
          B=中债新综合财富指数−0.50%/年，A=1.50%/年计息
  - 成本：单边 0.30%；季末再平衡或漂移≥5pp 触发
  - 绩效一律用 TWR 线（不含每月新增现金）；每月新增现金 = 初始资产的 1%/12
  - Sharpe 无风险利率 1.50%

用法
    .venv/Scripts/python.exe scripts/bench_allocation_table.py
输出
    docs/bench_allocation_table_result.json + 终端 Markdown 表格
"""
from __future__ import annotations

import json
import os
import sys

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import three_bucket_backtest_v2 as bt  # noqa: E402

OUT_JSON = os.path.join(ROOT, "docs", "bench_allocation_table_result.json")


# 静态配置清单：(显示名, D, B, A, E)
# D=红利低波 E=行业指数（消费/医药/信息等权） B=纯债 A=弹药/现金
ALLOCATIONS = [
    ("纯现金/弹药（100% A）", 0.00, 0.00, 1.00, 0.00),
    ("纯中债（100% B）", 0.00, 1.00, 0.00, 0.00),
    ("纯红利低波（100% D）", 1.00, 0.00, 0.00, 0.00),
    ("纯行业指数（100% E）", 0.00, 0.00, 0.00, 1.00),
    ("债90 / 股10（D5+E5）", 0.05, 0.90, 0.00, 0.05),
    ("债80 / 股20（D10+E10）", 0.10, 0.80, 0.00, 0.10),
    ("债70 / 股30（D15+E15）", 0.15, 0.70, 0.00, 0.15),
    ("债60 / 股40（两仓 60/40）", 0.00, 0.60, 0.00, 0.40),
    ("债50 / 股50（D25+E25）", 0.25, 0.50, 0.00, 0.25),
    ("债40 / 股60（两仓 40/60）", 0.00, 0.40, 0.00, 0.60),
    ("债30 / 股70（两仓 30/70）", 0.00, 0.30, 0.00, 0.70),
    ("红利50 / 中债50（两仓）", 0.50, 0.50, 0.00, 0.00),
    ("红利30 / 中债70（两仓）", 0.30, 0.70, 0.00, 0.00),
    ("三仓 稳健（D20/B45/A10/E25）", 0.20, 0.45, 0.10, 0.25),
    ("三仓 平衡（D25/B35/A10/E30）", 0.25, 0.35, 0.10, 0.30),
    ("三仓 进取（D30/B25/A10/E35）", 0.30, 0.25, 0.10, 0.35),
    ("债15 / 股85（用户声明口径）", 0.30, 0.15, 0.00, 0.55),
]


def _weights_df(rets: pd.DataFrame, d, b, a, e) -> pd.DataFrame:
    return pd.DataFrame({"D": d, "B": b, "A": a, "E": e}, index=rets.index)


# 第二个窗口：2018-04-26 起。为什么必须加这一列——
# 红利低波 30269 指数 2013-12-19 才发布，2013-12~2018-04 这段没有任何真实基金可买，
# 且恰好是该指数表现最强的一段。只用 W1 全程会把「发布初期风格延续」算进可投资业绩。
# 2018-04-26 起既有真实基金 005561 的复权净值可交叉验证（见 sanity_check），
# 又能回答「近 8 年半的钱实际上赚了多少」。
W_REAL = pd.Timestamp("2018-04-26")


def run(window: str = "W1", equity_key: str = "EA",
        override_start: pd.Timestamp | None = None) -> list[dict]:
    wstart, wdesc, _ = bt.WINDOWS[window]
    if override_start is not None:
        wstart = override_start
    rets, _notes = bt.load_asset_returns(window=window, equity_key=equity_key)
    out = []
    for name, d, b, a, e in ALLOCATIONS:
        tg = _weights_df(rets, d, b, a, e)
        try:
            res = bt.simulate(rets, tg, start=wstart, ammo_rate=bt.AMMO_RATE,
                              monthly_inflow=bt.MONTHLY_INFLOW)
            m = bt.metrics(res["nav_twr"], wstart, bt.END)
            if not m:
                out.append({"name": name, "error": "样本太短"})
                continue
            m["name"] = name
            m["weights"] = {"D": d, "B": b, "A": a, "E": e}
            m["turnover_oneway_annual"] = res["turnover_oneway_annual"]
            out.append(m)
        except Exception as exc:  # 单项失败不阻断整表
            out.append({"name": name, "error": f"{type(exc).__name__}: {exc}"[:120]})
    return out


def sanity_check() -> list[dict]:
    """交叉验证：指数+股息补回 与 真实基金复权净值 在同一窗口的年化差。

    为什么必须做：本表 D 桶用「价格指数 + 股息率补回」近似全收益。若这个近似
    系统性高估，整张表都不可信。实测 2018-04-26~2026-11-30，真实基金 005561
    年化 9.67% **高于**指数补回口径的 8.49%（差 −1.18pp），说明补回近似没有高估，
    反而略保守。这一条是本表可用性的前提，写进结果文件。
    """
    rows = []
    w0, w1 = W_REAL, bt.END
    try:
        m = bt._price_monthly_return("30269", bt.DIV_YIELD_DEFAULT,
                                     bt._dyr_series("30269"), bt.DIV_YIELD_DEFAULT)
        m = m[(m.index >= w0) & (m.index <= w1)]
        nav = (1 + m).cumprod()
        idx_cagr = float(nav.iloc[-1] ** (12 / len(m)) - 1.0)
        rows.append({"item": "红利低波30269 指数+股息补回", "code": "30269",
                     "start": str(nav.index[0].date()), "end": str(nav.index[-1].date()),
                     "cagr": idx_cagr})
    except Exception as exc:
        rows.append({"item": "红利低波30269 指数+股息补回", "error": str(exc)[:100]})
    for code, name in [("005561", "创金合信中证红利低波动指数A"),
                       ("090010", "大成中证红利指数A")]:
        try:
            s = bt._nav_series(code)
            s = s[(s.index >= w0) & (s.index <= w1)]
            if len(s) > 24:
                yrs = (s.index[-1] - s.index[0]).days / 365.25
                rows.append({"item": f"{name}（真实基金复权净值）", "code": code,
                             "start": str(s.index[0].date()), "end": str(s.index[-1].date()),
                             "cagr": float((s.iloc[-1] / s.iloc[0]) ** (1 / yrs) - 1.0)})
            else:
                rows.append({"item": f"{name}（真实基金复权净值）", "code": code,
                             "error": f"净值缓存不足（n={len(s)}）"})
        except Exception as exc:
            rows.append({"item": name, "code": code, "error": str(exc)[:100]})
    return rows


def _p(x, d=2):
    return "—" if x is None else f"{x*100:.{d}f}%"


def _f(x, d=2):
    return "—" if x is None else f"{x:.{d}f}"


def _m(x):
    return "—" if x is None else f"{x:.0f}"


def render(rows: list[dict]) -> str:
    L = []
    L.append("| 配置 | 年化 | 波动 | 最大回撤 | 修复(月) | 水下(月) | Sharpe | Calmar | 最差10年 | 10年窗口≥8%占比 |")
    L.append("|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        if "error" in r:
            L.append(f"| {r['name']} | {r['error']} | | | | | | | | |")
            continue
        L.append("| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
            r["name"], _p(r["cagr"]), _p(r["vol"]), _p(r["mdd"]),
            _m(r.get("repair_m")), _m(r.get("dd_underwater_max_m")),
            _f(r.get("sharpe")), _f(r.get("calmar")),
            _p(r.get("worst_10y")), _p(r.get("share_8pct"), 1)))
    return "\n".join(L)


def grid_scan(window: str = "W1", equity_key: str = "EA",
               override_start: pd.Timestamp | None = None,
               step: int = 10) -> list[dict]:
    """D/B/E 权重网格扫描（B = 100−D−E，A = 0），给出「推荐区间」而非单点。

    为什么用网格而不是优化器：优化器会挑出样本内最优点，那正是「按历史收益挑组合」
    的做法，换个起点就失效（docs/32 §4.4 已证同一方案换入场月年化差 4.3pp）。
    网格的作用是看**一整片区域**的表现是否都还行——如果最优点周围一片都差，
    那个最优点就是噪声；如果一片都好，才是可用的稳健区间。
    """
    wstart, _, _ = bt.WINDOWS[window]
    if override_start is not None:
        wstart = override_start
    rets, _notes = bt.load_asset_returns(window=window, equity_key=equity_key)
    out = []
    for d in range(0, 101, step):
        for e in range(0, 101 - d, step):
            b = 100 - d - e
            tg = _weights_df(rets, d / 100.0, b / 100.0, 0.0, e / 100.0)
            try:
                res = bt.simulate(rets, tg, start=wstart, ammo_rate=bt.AMMO_RATE,
                                  monthly_inflow=bt.MONTHLY_INFLOW)
                m = bt.metrics(res["nav_twr"], wstart, bt.END)
                if not m:
                    continue
                m["D"], m["B"], m["E"] = d, b, e
                out.append(m)
            except Exception:
                continue
    return out


def _top(rows: list[dict], key: str, n: int = 8, reverse: bool = True) -> list[dict]:
    ok = [r for r in rows if r.get(key) is not None and r.get("sharpe") == r.get("sharpe")]
    return sorted(ok, key=lambda r: r[key], reverse=reverse)[:n]


def render_grid(rows: list[dict], title: str) -> str:
    L = [f"\n【{title}】\n",
         "| 排名 | D红利低波 | B纯债 | E行业指数 | 年化 | 波动 | 最大回撤 | 修复(月) | Sharpe | Calmar |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for i, r in enumerate(rows, 1):
        L.append("| {} | {}% | {}% | {}% | {} | {} | {} | {} | {} | {} |".format(
            i, r["D"], r["B"], r["E"], _p(r["cagr"]), _p(r["vol"]), _p(r["mdd"]),
            _m(r.get("repair_m")), _f(r.get("sharpe")), _f(r.get("calmar"))))
    return "\n".join(L)


def main():
    rows_full = run()
    rows_real = run(override_start=W_REAL)
    wstart, wdesc, _ = bt.WINDOWS["W1"]
    grid_full = grid_scan()
    grid_real = grid_scan(override_start=W_REAL)
    payload = {
        "window": "W1", "window_desc": wdesc,
        "start": str(wstart.date()), "end": str(bt.END.date()),
        "real_start": str(W_REAL.date()),
        "equity_key": "EA", "equity_name": bt.EQUITY_VARIANTS["EA"]["name"],
        "cost_oneway": bt.COST_ONEWAY, "ammo_rate": bt.AMMO_RATE,
        "bond_fee": bt.BOND_FEE, "rf_for_sharpe": 0.015,
        "rows_full": rows_full, "rows_real": rows_real,
        "sanity_check": sanity_check(),
        "grid_full": grid_full, "grid_real": grid_real,
        "caliber_note": ("全部在 v2 的 W1/EA 口径下重算：D=30269 价格指数+股息率补回，"
                         "E=000932/000933/000935 等权+1.5%/年补回，B=中债新综合财富−0.50%/年，"
                         "A=1.50%/年计息；单边成本 0.30%，季末再平衡；绩效用 TWR 线。"
                         "这是「近似全收益」口径，不是真实全收益指数，详见 docs/32 §9。"),
    }
    os.makedirs(os.path.dirname(OUT_JSON), exist_ok=True)
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    print(f"已写入 {OUT_JSON}")
    print(f"\n【表 A】全程窗口：{payload['window_desc']}"
          f"（{payload['start']} ~ {payload['end']}，{payload['equity_name']}）\n")
    print(render(rows_full))
    print(f"\n【表 B】真实基金可验证段：{payload['real_start']} ~ {payload['end']}\n")
    print(render(rows_real))
    print(render_grid(_top(grid_full, "sharpe"), "表 C1 · 全程 Sharpe 前 8（网格）"))
    print(render_grid(_top(grid_full, "calmar"), "表 C2 · 全程 Calmar 前 8（网格）"))
    print(render_grid(_top(grid_real, "sharpe"), "表 C3 · 近8.6年 Sharpe 前 8（网格）"))
    print(render_grid(_top(grid_real, "calmar"), "表 C4 · 近8.6年 Calmar 前 8（网格）"))
    print("\n【口径交叉验证】\n")
    for r in payload["sanity_check"]:
        if "error" in r:
            print(f"  {r.get('item')}（{r.get('code','')}）：{r['error']}")
        else:
            print(f"  {r['item']}：{r['start']}~{r['end']} 年化 {r['cagr']*100:.2f}%")


if __name__ == "__main__":
    main()
