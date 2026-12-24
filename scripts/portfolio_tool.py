# -*- coding: utf-8 -*-
"""投资组合比例参考工具（命令行）。

输入你的持仓与定投计划，输出：当前比例 vs 参考比例、该调整多少钱、
新增资金按「结余优先进债仓」怎么投、市场情绪与红利天气读数、定投倍数、
以及「年化 8%」在你可投资范围内的诚实可达性评估。

    # 1) 生成输入模板（写到 data/portfolio_input.json，已被 .gitignore 忽略）
    .venv\\Scripts\\python.exe scripts\\portfolio_tool.py --init

    # 2) 编辑 data/portfolio_input.json 填自己的持仓与计划，然后：
    .venv\\Scripts\\python.exe scripts\\portfolio_tool.py

    # 常用参数
    .venv\\Scripts\\python.exe scripts\\portfolio_tool.py --profile 稳健 --new-money 3000
    .venv\\Scripts\\python.exe scripts\\portfolio_tool.py --monthly-dca 2000 --dca-code CSIH30269
    .venv\\Scripts\\python.exe scripts\\portfolio_tool.py --json out.json

这是**研究参考工具**：只读现有项目产出的 web/data.js，不改任何评分权重、
筛选阈值、红线参数，不写回数据文件。输出不构成投资建议。
设计与证据见 docs/32-三仓回测v2与参考工具口径修正.md（口径与数字）、
docs/31-三仓组合回测与参考工具.md（第一版设计，部分结论已作废，见该文档顶部 §0-A）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fundscorer import portfolio as pf   # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_INPUT = os.path.join(ROOT, "data", "portfolio_input.json")

TEMPLATE = {
    "_说明": [
        "这是你的输入文件，放在 data/ 下，已被 .gitignore 忽略，不会进仓库。",
        "holdings 每笔：name 名称、amount 金额（元）、bucket 可选（D/B/A/E），",
        "  bucket 不填时按名称关键词自动推断，推断结果会在输出里列出供你核对。",
        "  D=红利低波  B=债仓·纯债  A=债仓·弹药/现金  E=行业指数股票",
        "  名称含「固收+」的会按 50/50 自动拆成 B 与 E 两条。",
        "  口径说明（2026-12-24 用户修正）：D 只用红利低波/红利低波100（不用中证红利、不含自由现金流）；",
        "  E 用行业指数（不用宽基、不用海外）。口径外的持仓仍会计入总资产并单独列出，不会被静默剔除。",
        "plan：monthly_dca 每月定投额；new_money 这个月可投的新增结余；",
        "  dca_code 用哪个指数的估值分位决定定投倍数（如 CSIH30269 红利低波、CSI930955 红利低波100）。",
        "profile：稳健 / 平衡 / 进取；target_cagr 目标年化；max_drawdown 最大可承受回撤（0.20 表示 20%）。",
    ],
    "profile": "平衡",
    "target_cagr": 0.08,
    "max_drawdown": 0.20,
    "plan": {"monthly_dca": 2000, "new_money": 3000, "dca_code": "CSIH30269"},
    "holdings": [
        {"name": "中短债基金A", "amount": 30000, "bucket": "B"},
        {"name": "货币基金（弹药）", "amount": 10000, "bucket": "A"},
        {"name": "中证红利低波ETF联接A", "amount": 20000, "bucket": "D"},
        {"name": "中证红利低波动100ETF联接A", "amount": 10000, "bucket": "D"},
        {"name": "中证消费指数基金", "amount": 20000, "bucket": "E"},
        {"name": "中证医药指数基金", "amount": 10000, "bucket": "E"},
    ],
}


def _pct(x, d=1):
    if x is None:
        return "—"
    try:
        if x != x:
            return "—"
    except Exception:
        return "—"
    return f"{float(x) * 100:.{d}f}%"


def _money(x):
    return f"{float(x):,.0f} 元"


def _plain(s: str) -> str:
    """去掉 Markdown 强调符号。

    advice 里的结论文案是给文档/JSON 用的，带 `**加粗**`；终端里直接打印会看到
    字面的星号（2026-12-24 实测发现）。渲染成纯文本时统一剥掉。
    """
    if not isinstance(s, str):
        return s
    out = s.replace("**", "")
    # 剥掉行内代码反引号，保留内容
    out = out.replace("`", "")
    return out


def render(advice: dict) -> str:
    L = []
    a = advice
    pi = a["profile_info"]
    d = a["drift"]
    L.append("=" * 92)
    L.append("投资组合比例参考（研究参考工具 · 非生产规则 · 不构成投资建议）")
    L.append("=" * 92)

    # --- 档位与历史
    L.append("")
    L.append(f"【1】参考档位：{pi['label']}（总权益 {pi['equity']*100:.0f}%）")
    L.append(f"     适合：{pi['fit']}")
    L.append(f"     参考比例：" + "  ".join(
        f"{pf.BUCKET_LABEL[b]} {pi['weights'][b]*100:.0f}%" for b in pf.BUCKETS))
    L.append(f"     三仓口径：D={pf.BUCKET_DESC['D']}｜B={pf.BUCKET_DESC['B']}｜"
             f"A={pf.BUCKET_DESC['A']}｜E={pf.BUCKET_DESC['E']}")
    h = pi["hist"]
    hd = pi.get("hist_dyn") or h
    L.append(f"     历史表现（2013-12~2026-11，12.9 年，TWR，全程可投资）：")
    L.append(f"       静态不调节：年化 {_pct(h['cagr'],2)}｜最大回撤 {_pct(h['mdd'],2)}"
             f"（修复 {h.get('repair_m')} 个月、最长水下 {h.get('underwater_m')} 个月）｜"
             f"Sharpe {h['sharpe']:.2f}｜最差10年 {_pct(h['worst_10y'],2)}｜"
             f"10年窗口达成年化≥8%的占比 {_pct(h['share_8pct'],0)}")
    L.append(f"       动态全开(R1~R5)：年化 {_pct(hd['cagr'],2)}｜最大回撤 {_pct(hd['mdd'],2)}"
             f"（修复 {hd.get('repair_m')} 个月）｜Sharpe {hd['sharpe']:.2f}｜"
             f"最差10年 {_pct(hd['worst_10y'],2)}｜10年窗口达成年化≥8%的占比 {_pct(hd['share_8pct'],0)}")
    dyn = pi.get("dynamic_evidence") or {}
    if dyn:
        L.append(f"       动态规则的代价：年化多 {dyn['cagr_gain_pp']:+.2f}pp，但换手 "
                 f"{_pct(dyn['turnover_static'])}→{_pct(dyn['turnover_dyn'])}，Sharpe "
                 f"{dyn['sharpe_static']:.2f}→{dyn['sharpe_dyn']:.2f}——增量有限、成本明确")
        rg = dyn.get("rule_gains_pp") or {}
        if rg:
            L.append("       单条规则增量（平衡档，W1/EA）：" + "  ".join(
                f"{k} {v:+.2f}pp/年" for k, v in rg.items()))
    for c in pi.get("hist_caveats") or []:
        L.append(f"     ⚠ {c}")
    L.append(f"     注：{pi['hist_note']}")

    # --- 持仓与偏离
    L.append("")
    L.append(f"【2】你的持仓：合计 {_money(d['total'])}｜债仓(纯债+弹药) "
             f"{_pct(d['bond_weight'])}｜总权益 {_pct(d['equity_weight'])}")
    for dev in d["deviations"]:
        if abs(dev["diff_pp"]) < 0.05:
            arrow, act = "持平", "无需调整"
        else:
            arrow = f"偏多 {dev['diff_pp']:+.1f}pp" if dev["diff_pp"] > 0 else f"偏少 {dev['diff_pp']:+.1f}pp"
            act = f"需{'买入' if dev['gap_amount']>0 else '卖出'} {_money(abs(dev['gap_amount']))}"
        L.append(f"     {dev['label']:<16} 现 {_pct(dev['current']):>7} "
                 f"参考 {_pct(dev['target']):>7}  {arrow:<16} {act}")
    if d["inferred_items"]:
        L.append(f"     ⚠ 以下持仓的桶是按名称关键词推断的，请核对：{'、'.join(d['inferred_items'])}")

    # --- 口径外持仓（2026-12-24 新增）
    oos = a.get("out_of_scope") or []
    if oos:
        L.append("")
        L.append("【2b】口径外持仓（仍计入上方总资产与比例，是否替换由你决定）")
        for o in oos:
            L.append(f"     · {o['name']}（{_money(o['amount'])}）→ {o['bucket']} 桶：{o['reason']}")
        if a.get("out_of_scope_note"):
            L.append(f"     {a['out_of_scope_note']}")

    # --- 规则体检
    L.append("")
    L.append("【3】你的既定规则体检")
    for c in a["checks"]:
        L.append(f"     {'✓' if c['ok'] else '✗'} {c['rule']}：{c['msg']}")
    bc = a.get("bond_conflict")
    if bc:
        L.append("")
        L.append(f"     {bc['msg']}")

    # --- 调整计划
    al = a["allocation"]
    L.append("")
    L.append(f"【4】这个月怎么投（新增资金 {_money(al['new_money'])}，按你『结余优先进债仓』的规则）")
    if a.get("bond_conflict"):
        L.append("     ⚠ 注意：下面的金额是按「"
                 + a["profile"] + "」参考比例算的，与上面【3】的口径冲突；"
                 "请先决定债仓按 10%~20% 还是按参考比例，再执行下面任何一笔。")
    if not al["steps"]:
        L.append("     本月无新增资金，不涉及投放；只看下面的存量偏离。")
    for i, s in enumerate(al["steps"], 1):
        L.append(f"     {i}. {s['action']} {s['label']:<16} {_money(s['amount']):>12}  ← {s['why']}")
    if al["rebalance"]:
        L.append("     存量偏离调整（与新增资金分开算）：")
        for s in al["rebalance"]:
            L.append(f"       · {s['action']} {s['label']:<16} {_money(s['amount']):>12}  ← {s['why']}")
    L.append(f"     {al['note']}")
    L.append("     投完后比例：" + "  ".join(
        f"{pf.BUCKET_LABEL[b]} {_pct(al['post_weights'][b])}" for b in pf.BUCKETS))

    # --- 信号
    sg = a["signal"]
    L.append("")
    L.append(f"【5】市场读数（数据截至 {sg['asof'] or '未读取'}）")
    se = sg["sentiment"]
    L.append(f"     市场情绪综合分：{se['score'] if se['score'] is not None else '缺信号'}"
             f"（{se['level']}）→ 权益预算提示 {se['tilt_pp']:+.0f}pp")
    L.append(f"       {se['advice']}")
    w = sg["weather"]
    if w.get("level") and w["level"] != "缺信号":
        L.append(f"     红利天气：{w.get('name') or ''} {w.get('weather') or ''} 分 "
                 f"{w.get('score')} → {w['level']}")
    L.append(f"       {w['msg']}")
    if w.get("caution"):
        L.append(f"       ⚠ {w['caution']}")
    L.append(f"     弹药：{sg['ammo']['msg']}")

    # --- 定投倍数
    dc = a["dca"]
    L.append("")
    L.append(f"【6】定投倍数（{dc['rule']}｜信号来源：{dc['source']}｜数据截至 {dc['asof'] or '—'}）")
    L.append(f"     本月建议倍数：{dc['mult']:.1f} 倍")
    L.append(f"     {dc['msg']}")
    if dc.get("monthly_amount") is not None:
        L.append(f"     你计划每月 {_money(dc['monthly_amount'])} → 本月 {_money(dc['this_month_amount'])}")
        L.append(f"     {dc['budget_note']}")
    L.append("     证据：docs/30 回测——方向对但增量 ≤0.7pp/年；持续牛市里『高估停投』明确为负贡献，故下限 0.5 而非 0。")

    # --- 目标可达性
    g = a["goal"]
    L.append("")
    L.append(f"【7】年化 {g['target_cagr']*100:.0f}% 的目标：诚实可达性评估")
    L.append(f"     {g['verdict']}")
    L.append(f"     起点敏感性：同一方案不同入场月份，年化在 "
             f"{_pct(g['start_range'][0],2)}~{_pct(g['start_range'][1],2)} 之间")
    if g.get("reachable_note"):
        L.append(f"     可达性判定说明：{g['reachable_note']}")
    for o in g["options"]:
        L.append(f"     · {o['name']}：{o['detail']}（依据：{o['evidence']}）")
    if g.get("drawdown_check"):
        L.append(f"     回撤核对：{g['drawdown_check']['msg']}")

    L.append("")
    L.append("—" * 46)
    L.append(a["disclaimer"])
    return "\n".join(_plain(x) for x in L)


def main():
    ap = argparse.ArgumentParser(description="投资组合比例参考工具（研究参考，不构成投资建议）")
    ap.add_argument("--init", action="store_true", help=f"生成输入模板到 {DEFAULT_INPUT}")
    ap.add_argument("--input", default=DEFAULT_INPUT, help="输入 JSON 路径")
    ap.add_argument("--profile", choices=list(pf.PROFILES), help="覆盖档位：稳健/平衡/进取")
    ap.add_argument("--new-money", type=float, default=None, help="本月可投新增资金（元）")
    ap.add_argument("--monthly-dca", type=float, default=None, help="每月定投额（元）")
    ap.add_argument("--dca-code", default=None, help="用哪个指数的估值分位决定定投倍数，如 CSIH30269")
    ap.add_argument("--target-cagr", type=float, default=None, help="目标年化，默认 0.08")
    ap.add_argument("--max-drawdown", type=float, default=None, help="最大可承受回撤，如 0.18")
    ap.add_argument("--bond-min", type=float, default=None, help="你声明的债仓下限，默认 0.10")
    ap.add_argument("--bond-max", type=float, default=None, help="你声明的债仓上限，默认 0.20")
    ap.add_argument("--data", default=None, help="web/data.js 路径（默认项目内）")
    ap.add_argument("--no-market", action="store_true", help="不读 web/data.js（信号项显示缺信号）")
    ap.add_argument("--json", dest="json_path", default=None, help="把完整建议写成 JSON")
    args = ap.parse_args()

    if args.init:
        os.makedirs(os.path.dirname(DEFAULT_INPUT), exist_ok=True)
        if os.path.exists(DEFAULT_INPUT):
            print(f"已存在，未覆盖：{DEFAULT_INPUT}")
        else:
            with open(DEFAULT_INPUT, "w", encoding="utf-8") as f:
                json.dump(TEMPLATE, f, ensure_ascii=False, indent=2)
            print(f"已生成模板：{DEFAULT_INPUT}\n请填入你的持仓与计划，再运行本工具。")
        return

    if not os.path.exists(args.input):
        print(f"找不到输入文件：{args.input}\n先运行：.venv\\Scripts\\python.exe scripts\\portfolio_tool.py --init")
        sys.exit(2)
    # 用 utf-8-sig：Windows 记事本 / PowerShell Set-Content -Encoding UTF8 都会写 BOM，
    # 用普通 utf-8 读会直接 JSONDecodeError: Unexpected UTF-8 BOM（2026-12-24 实测踩到）
    try:
        with open(args.input, encoding="utf-8-sig") as f:
            cfg = json.load(f)
    except json.JSONDecodeError as e:
        print(f"输入文件不是合法 JSON：{args.input}\n原因：{e}\n"
              f"提示：若刚用记事本改过，请确认没有多余的逗号、引号是英文的。")
        sys.exit(2)

    plan = cfg.get("plan") or {}
    try:
        card = None if args.no_market else pf.load_card_data(args.data)
    except Exception as e:                     # 数据缺失不应让工具完全不可用
        print(f"[提示] 未读到市场数据：{e}\n[提示] 信号与定投倍数将按缺信号处理。\n")
        card = None

    advice = pf.build_advice(
        cfg.get("holdings") or [],
        profile=args.profile or cfg.get("profile"),
        new_money=(args.new_money if args.new_money is not None else plan.get("new_money", 0.0)) or 0.0,
        monthly_dca=(args.monthly_dca if args.monthly_dca is not None else plan.get("monthly_dca")),
        dca_code=args.dca_code or plan.get("dca_code"),
        target_cagr=(args.target_cagr if args.target_cagr is not None else cfg.get("target_cagr", 0.08)),
        max_drawdown=(args.max_drawdown if args.max_drawdown is not None else cfg.get("max_drawdown")),
        bond_min=(args.bond_min if args.bond_min is not None
                  else cfg.get("bond_min", pf.BOND_FLOOR_MIN)),
        bond_max=(args.bond_max if args.bond_max is not None
                  else cfg.get("bond_max", pf.BOND_FLOOR_MAX)),
        card=card,
    )
    print(render(advice))
    if args.json_path:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_path)), exist_ok=True)
        with open(args.json_path, "w", encoding="utf-8") as f:
            json.dump(advice, f, ensure_ascii=False, indent=1, default=str)
        print(f"\n机器可读结果：{args.json_path}")


if __name__ == "__main__":
    main()
