"""策略有效性检验：剥掉「行业涨跌」与「时段运气」，只问 —— 你的择时规则本身有没有用

用户原话（m05962）：
    「卖速既然是两个极端，那肯定能得到一个中间相对优值。另外实际我也不是买入一只指数，会多支指数
      同时一起买入，所以会有一个资金的问题。举半导体的例子是因为这个半导体刚刚走过牛市，所以把它
      放进来自然就高。但是医药目前是底部，等医药走起来了到达牛市了也会跟半导体差不多。或者说比
      单导体低一些但是肯定会比现在好很多。相当于一个刚过收获期一个还在埋伏期。而我要的是一个稳定
      可执行的科学的策略，所以你要自己去判断这个带来的影响，平衡掉不同时期的一个影响。最终来验证
      我的策略是不是有效。不能只是局部有效的策略」

为什么不能直接比「半导体年化 13.49% vs 医药 5.66%」
----------------------------------------------------
那测的是**行业本身的涨跌**，不是策略。半导体刚走完牛市（收获期）、医药还在底部（埋伏期），
两者天然不可比。要判断策略是否稳定有效，必须把行业涨跌**消掉**。

做法：**消融**。同一标的、同一结构、同一底仓、同一成本，唯一变量是「估值信号是否驱动仓位」：

    A 组 · 择时      灵活仓按估值信号在股债之间流动 —— 用户的规则
    B 组 · 不择时    结构完全相同，但估值信号不参与，灵活仓目标恒定全额持有该标的

A−B 的差额就**只剩择时本身的贡献**，行业涨跌被抵消。在几十个行业、多个子时段、多个多指数组合上
各做一遍，看这个差额是否**普遍**为正 —— 这才叫「不是局部有效」。

预登记判据（先写死，再跑；不跑完不许改）
----------------------------------------
「策略普遍有效」需同时满足：
    P1 跨行业   A−B 年化中位 > 0，且 A 胜率 > 50%
    P2 跨行业   A 的最大回撤中位浅于 B（择时应当降风险）
    P3 跨时段   把 13 年切成子窗口，多数子窗口 A−B 年化 ≥ 0 或 A 回撤更浅
    P4 跨组合   多个不同的多指数组合上，A 的 Calmar 多数不低于 B
    P5 资金分配 弹药有限时，存在一种分配规则使 A 稳定优于 B
结论分三档：普遍有效 / 有条件有效（说明条件）/ 局部有效（说明只在哪成立）。
**任何一条不成立就如实写「不成立」，不许挑好的说。**

预登记口径
----------
    窗口        2013-12-19 ~ 2026-11-27（周频）
    初始资金    固定 100，中间不加钱
    底仓        红利低波 CSIH30269 固定 20%，季度再平衡
    债券压舱    10%，任何情况不卖
    灵活仓      F = 1 − 底仓市值 − 压舱底仓，在股票与债券之间流动（随市值浮动，不是固定比例）
    A 组        mult = dca_mult(综合估值分位)：≤10%→2.0，≤20%→1.5，≤30%→1.2，≤70%→1.0，≥70→0
    B 组        mult ≡ 1.0（估值信号不参与）
    节奏        买速 0.50；卖速扫 {0.10,0.20,0.30,0.40,0.50,0.70,1.00}
    成本        指数持有 0.30%/年，买卖 0.00，债仓扣 0.20%/年
    纳入门槛    publish 后 close≥750 点且跨度≥8 年、PE≥500 点、窗口内无 >20 天缺口
    统计口径    主看**中位数**与**为正比例**，不看均值（均值会被个别极端行业带偏）

资金分配规则（回应「多支指数同时买入，会有一个资金的问题」）
    equal       等权：每只目标 = F × mult_j / N
    cheap       越便宜给越多：按 1/分位 加权，再归一化到 F × Σmult
    sequential  弹药按「分位从低到高」依次分配，先满足最便宜的，用完为止
    concentrate 只买分位最低的 K 只（K=3），其余不碰

自检（不通过则结果不可用）
--------------------------
    ① B 组与估值信号完全无关：分位强制 0 与强制 100，结果必须逐点相同
    ② B 的目标股票仓恒等于「灵活仓实际总额」（不是固定比例）
    ③ 分位恒为 50（dca_mult=1.0）时 A 与 B 逐点相同 —— 证明两条代码路径只差信号
    ④ 三池合计恒等 100%，债仓不低于 10%

用法：
    .venv/bin/python scripts/strategy_validity_test.py
    .venv/bin/python scripts/strategy_validity_test.py --json data/cache/strategy_validity.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import portfolio_ratio_optimizer as pro    # noqa: E402
import small_index_timing_backtest as sit  # noqa: E402
import industry_valuation_backtest as ivb  # noqa: E402
import portfolio_flex_ratio as fx          # noqa: E402

START = "2013-12-19"
END = "2026-11-27"
WD = 0.20                       # 红利低波底仓 20%
BOND_FLOOR = pro.BOND_FLOOR     # 0.10 债券压舱
COST_INDEX = 0.0030
PACE_BUY = 0.50
PACE_SELL_GRID = [0.10, 0.20, 0.30, 0.40, 0.50, 0.70, 1.00]
MIN_CLOSE_PTS = 750
MIN_PE_PTS = 500
MIN_SPAN_Y = 8.0
GAP_DAYS_LIMIT = 20
K_CONCENTRATE = 3

# 预登记：把 13 年切成 4 个子窗口，检验结论是否只靠某一段
SUB_WINDOWS = [
    ("W1 2013-12~2016-12", "2013-12-19", "2016-12-30"),
    ("W2 2017-01~2019-12", "2017-01-01", "2019-12-31"),
    ("W3 2020-01~2022-12", "2020-01-01", "2022-12-30"),
    ("W4 2023-01~2026-11", "2023-01-01", "2026-11-27"),
]

# 预登记：多指数组合（按行业分散原则手工指定，不挑事后表现好的）
COMBOS = {
    "C1 分散五只（消费/医药/科技/金融/军工）": ["SZ399997", "CSI000933", "CSI000935", "SZ399986", "SZ399967"],
    "C2 分散五只（白酒/医药/半导体/煤炭/银行）": ["SZ399997", "CSI000933", "H30184", "SZ399998", "SZ399986"],
    "C3 行业龙头五只（医药/电子/证券/军工/地产）": ["CSI000933", "CSI930652", "CSI399975", "SZ399967", "SZ399965"],
    "C4 红利+成长混合五只（红利低波/医药/白酒/软件/新能源）": ["CSIH30269", "CSI000933", "SZ399997", "H30202", "CSI399808"],
    "C5 纯行业五只（医药/电子/计算机/通信/传媒）": ["CSI000933", "CSI930652", "CSI399997" if False else "CSI930651",
                                                    "CSI931140" if False else "SZ399989", "SZ399971"],
    "C6 大盘宽基+行业（沪深300/中证500/医药/白酒/银行）": ["SH000300", "SH000905", "CSI000933", "SZ399997", "SZ399986"],
    "C7 三只集中（医药/白酒/半导体）": ["CSI000933", "SZ399997", "H30184"],
    "C8 八只宽分散": ["SH000300", "CSI000933", "SZ399997", "SZ399986", "SZ399967", "H30184", "SZ399998", "CSI399808"],
}


# ------------------------------------------------------------------ 数据清洗
def sector_universe(grid_start: pd.Timestamp, extra_codes=None):
    """可用行业/策略指数 [(code,name,vstyle,cl,pe,pb)]，逐只清洗并记录剔除原因。

    extra_codes：组合检验额外需要的代码（含宽基），不受「行业/策略」类型限制。
    """
    meta = {x["code"]: x for x in ivb.load_web_indices()}
    extra = set(extra_codes or ())
    out, dropped = [], []
    for code, x in meta.items():
        if x.get("type") not in ("行业", "策略") and code not in extra:
            continue
        try:
            cl = sit.load_close_clean(code)
            pe, _ = sit.load_pe_clean(code)
            pub = sit.load_publish(code)
        except Exception:
            dropped.append((code, x.get("name"), "读取缓存异常")); continue
        if cl is None or pe is None or cl.empty or pe.empty:
            dropped.append((code, x.get("name"), "缺 close/PE 缓存")); continue
        if pub is None or pd.isna(pub):
            dropped.append((code, x.get("name"), "无发布日，无法剔除回溯编制")); continue
        cl = cl[cl > 0]; pe = pe[pe > 0]
        cl = cl[cl.index >= pub]; pe = pe[pe.index >= pub]
        if len(cl) < MIN_CLOSE_PTS or len(pe) < MIN_PE_PTS:
            dropped.append((code, x.get("name"), f"发布后历史太短 close{len(cl)}/PE{len(pe)}")); continue
        span = (cl.index.max() - cl.index.min()).days / 365.25
        if span < MIN_SPAN_Y:
            dropped.append((code, x.get("name"), f"跨度仅 {span:.1f} 年")); continue
        w = cl[cl.index >= grid_start]
        if len(w) < 100:
            dropped.append((code, x.get("name"), "窗口内数据点不足")); continue
        gaps = w.index.to_series().diff()
        big = gaps[gaps > pd.Timedelta(days=GAP_DAYS_LIMIT)]
        if len(big):
            t = big.index[0]
            dropped.append((code, x.get("name"), f"窗口内数据缺口 {(t-big.iloc[0]).date()}→{t.date()}"))
            continue
        pb = None
        try:
            pb = ivb.load_pb(code) if hasattr(ivb, "load_pb") else None
        except Exception:
            pb = None
        if pb is not None and not pb.empty:
            pb = pb[pb > 0]; pb = pb[pb.index >= pub]
            if len(pb) < 250:
                pb = None
        out.append((code, x.get("name"), x.get("valuation_style") or "broad", cl, pe, pb))
    return out, dropped


def build_leg(code, name, vstyle, cl, pe, pb, grid):
    """单腿：周度净收益（扣持有成本）+ 逐周综合估值分位。"""
    dy, dc, src = sit.load_div_yield(code)
    tri = sit.build_tri(cl, dy, dc)
    r = pro.net_weekly_return(tri) - COST_INDEX / 52.0
    pe_pct = pd.Series([ivb.pct_at(pe, T) for T in grid], index=grid)
    if pb is not None and not pb.empty:
        pb_pct = pd.Series([ivb.pct_at(pb, T) for T in grid], index=grid)
    else:
        pb_pct = pd.Series(np.nan, index=grid)
    sig = pd.Series([ivb.comp_pct(a, b, vstyle) for a, b in zip(pe_pct, pb_pct)], index=grid)
    return dict(code=code, name=name, vstyle=vstyle, ret=r, sig=sig, div_src=src)


def bond_weekly(grid):
    b = pro.bond_weekly_return_net()
    return b[(b.index >= grid[0].to_period("W")) & (b.index <= grid[-1].to_period("W"))]


def dividend_leg(grid):
    d_close = sit.load_close_clean(fx.D_CODE)
    dy, dc, dsrc = sit.load_div_yield(fx.D_CODE)
    return pro.net_weekly_return(sit.build_tri(d_close, dy, dc)), dsrc


# ------------------------------------------------------------------ 运行
def run_ab(legs, grid, d_ret, bond_ret, *, pace_sell=0.20, alloc="equal", mult_fn=None):
    """跑一组标的的 A(择时) / B(不择时)。alloc 决定多腿之间怎么分钱。"""
    e_ret = [l["ret"] for l in legs]
    e_sig = [l["sig"] for l in legs]
    kw = dict(pace_buy=PACE_BUY, pace_sell=pace_sell, alloc=alloc)
    if mult_fn is None:
        rA = fx.run_portfolio_flex(WD, grid, d_ret, e_ret, e_sig, bond_ret, **kw)
    else:
        rA = fx.run_portfolio_flex(WD, grid, d_ret, e_ret, e_sig, bond_ret, mult_fn=mult_fn, **kw)
    rB = fx.run_portfolio_flex(WD, grid, d_ret, e_ret, e_sig, bond_ret,
                               mult_fn=lambda p: 1.0, **kw)
    return rA, rB


def excess_stats(rows, key_a="A", key_b="B"):
    """A−B 分布统计（主看中位数与为正比例）。"""
    d_cagr = np.array([(r[key_a]["cagr"] - r[key_b]["cagr"]) * 100 for r in rows])
    d_calmar = np.array([(r[key_a]["calmar"] - r[key_b]["calmar"]) for r in rows])
    d_mdd = np.array([(r[key_a]["mdd"] - r[key_b]["mdd"]) * 100 for r in rows])
    return dict(
        n=len(rows),
        cagr_med=float(np.median(d_cagr)), cagr_mean=float(np.mean(d_cagr)),
        cagr_pos=int((d_cagr > 0).sum()), cagr_pos_pct=float((d_cagr > 0).mean() * 100),
        cagr_min=float(d_cagr.min()), cagr_max=float(d_cagr.max()),
        calmar_med=float(np.median(d_calmar)), calmar_pos=int((d_calmar > 0).sum()),
        calmar_pos_pct=float((d_calmar > 0).mean() * 100),
        mdd_med=float(np.median(d_mdd)), mdd_better=int((d_mdd > 0).sum()),
        mdd_better_pct=float((d_mdd > 0).mean() * 100),
    )


# ------------------------------------------------------------------ 自检
def sanity_check(grid, d_ret, bond_ret, leg0):
    print("\n" + "=" * 108)
    print("  【自检】确认 A/B 两组除「估值信号」外无其它差异（不通过则结果不可用）")
    print("=" * 108)
    ok = True
    e_ret, e_sig = [leg0["ret"]], [leg0["sig"]]

    rB0 = fx.run_portfolio_flex(WD, grid, d_ret, e_ret, e_sig, bond_ret,
                                pace_buy=PACE_BUY, pace_sell=0.20, mult_fn=lambda p: 1.0,
                                flat_signal=0.0)
    rB1 = fx.run_portfolio_flex(WD, grid, d_ret, e_ret, e_sig, bond_ret,
                                pace_buy=PACE_BUY, pace_sell=0.20, mult_fn=lambda p: 1.0,
                                flat_signal=100.0)
    dev = float(np.nanmax(np.abs(rB0["values"] - rB1["values"]) / rB1["values"]))
    ok &= dev < 1e-9
    print(f"  ① B 组估值信号完全不参与    分位=0 与分位=100 结果最大相对差 {dev:.2e}  "
          f"→ {'OK' if dev < 1e-9 else '失败'}")

    rB = fx.run_portfolio_flex(WD, grid, d_ret, e_ret, e_sig, bond_ret,
                               pace_buy=PACE_BUY, pace_sell=0.20, mult_fn=lambda p: 1.0)
    dev2 = float(np.nanmax(np.abs(rB["eq_target_hist"] - rB["eq_flex_hist"])))
    ok &= dev2 < 1e-9
    print(f"  ② B 目标股票仓=灵活仓实际总额  最大偏离 {dev2:.2e}  → {'OK' if dev2 < 1e-9 else '失败'}")

    const_sig = pd.Series(50.0, index=grid)
    rA = fx.run_portfolio_flex(WD, grid, d_ret, e_ret, [const_sig], bond_ret,
                               pace_buy=PACE_BUY, pace_sell=0.20)
    rB2 = fx.run_portfolio_flex(WD, grid, d_ret, e_ret, [const_sig], bond_ret,
                                pace_buy=PACE_BUY, pace_sell=0.20, mult_fn=lambda p: 1.0)
    d = float(np.nanmax(np.abs(rA["values"] - rB2["values"]) / rB2["values"]))
    ok &= d < 1e-9
    print(f"  ③ 分位恒 50 时 A 与 B 相同    最大相对差 {d:.2e}  → {'OK' if d < 1e-9 else '失败'}")

    r = fx.run_portfolio_flex(WD, grid, d_ret, e_ret, e_sig, bond_ret, pace_buy=PACE_BUY)
    s = r["d_ratio"] + r["bond_ratio"] + r["eq_ratio"]
    dev3 = float(np.nanmax(np.abs(s - 1.0)))
    bmin = float(np.nanmin(r["bond_ratio"]))
    ok &= dev3 < 1e-9 and bmin >= BOND_FLOOR - 1e-6
    print(f"  ④ 三池合计 100% / 债仓≥10%   偏离 {dev3:.2e} / 债最低 {bmin*100:.2f}%  "
          f"→ {'OK' if dev3 < 1e-9 and bmin >= BOND_FLOOR-1e-6 else '失败'}")

    print(f"\n  自检总体：{'全部通过' if ok else '有失败项，结果不可用'}")
    return ok


# ------------------------------------------------------------------ 主流程
def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default=START)
    ap.add_argument("--end", default=END)
    ap.add_argument("--json", default=str(ROOT / "data" / "cache" / "strategy_validity.json"))
    ap.add_argument("--max-sectors", type=int, default=0, help="0=全部（调试用）")
    args = ap.parse_args(argv)

    grid = pd.date_range(pd.Timestamp(args.start), pd.Timestamp(args.end), freq="W-FRI")
    print("=" * 108)
    print("  策略有效性检验：剥掉行业涨跌与时段运气，只测「低估买高估卖」本身有没有用")
    print("=" * 108)
    print(f"  窗口 {grid[0].date()} ~ {grid[-1].date()}，{len(grid)} 周 / "
          f"{(grid[-1]-grid[0]).days/365.25:.1f} 年；初始资金固定 100，中间不加钱")
    print(f"  底仓 红利低波 {WD*100:.0f}%（季度再平衡）；债券压舱 {BOND_FLOOR*100:.0f}%（任何情况不卖）")
    print("  A 组 择时 ：mult = dca_mult(综合估值分位) —— 用户的规则")
    print("  B 组 不择时：mult ≡ 1.0，估值信号不参与 —— 唯一差别就是「择时」")
    print(f"  节奏 买速 {PACE_BUY} / 卖速扫 {PACE_SELL_GRID}")
    print(f"  成本 指数 {COST_INDEX*100:.2f}%/年，买卖 {pro.TRADE_FEE*100:.2f}%，债扣 {pro.BOND_FEE_ANNUAL*100:.2f}%/年")
    print("\n  预登记判据：P1 跨行业年化 A−B 中位>0 且胜率>50%；P2 跨行业 A 回撤更浅；")
    print("              P3 多数子窗口 A−B≥0 或 A 回撤更浅；P4 多数组合 A 的 Calmar≥B；")
    print("              P5 存在一种资金分配规则使 A 稳定优于 B。跑完不许改。")

    d_ret, dsrc = dividend_leg(grid)
    bond_w = bond_weekly(grid)
    print(f"\n  红利低波股息口径 {dsrc}")

    only = set(sum(COMBOS.values(), []))
    universe, dropped = sector_universe(grid[0], extra_codes=only)
    if args.max_sectors:
        universe = universe[:args.max_sectors]
    print(f"  可用标的 {len(universe)} 只（含组合所需的宽基）；剔除 {len(dropped)} 只"
          f"（历史太短/缺发布日/有数据缺口）")
    results = dict(window=dict(start=str(grid[0].date()), end=str(grid[-1].date()), weeks=len(grid)),
                   basis=dict(wD=WD, bond_floor=BOND_FLOOR, pace_buy=PACE_BUY,
                              pace_sell_grid=PACE_SELL_GRID, cost_index=COST_INDEX,
                              dca_mult=pro.DCA_MULT, alloc_rules=["equal", "cheap", "sequential", "concentrate"],
                              k_concentrate=K_CONCENTRATE),
                   prereg=dict(
                       P1="跨行业：A−B 年化中位>0 且 A 胜率>50%",
                       P2="跨行业：A 的最大回撤中位浅于 B",
                       P3="跨时段：多数子窗口 A−B 年化≥0 或 A 回撤更浅",
                       P4="跨组合：多数多指数组合上 A 的 Calmar ≥ B",
                       P5="资金分配：存在一种分配规则使 A 稳定优于 B"),
                   universe=[dict(code=c, name=n, vstyle=v, pe_start=str(pe.index.min().date()),
                                  close_start=str(cl.index.min().date()), pb=bool(pb is not None))
                             for c, n, v, cl, pe, pb in universe],
                   dropped=[dict(code=c, name=n, why=w) for c, n, w in dropped],
                   sanity={})

    # 行业/策略类指数（跨行业检验只用这一类，宽基只用于组合检验）
    meta_all = {x["code"]: x for x in ivb.load_web_indices()}
    sector_type_codes = {c for c, x in meta_all.items() if x.get("type") in ("行业", "策略")}
    sector_list = [u for u in universe if u[0] in sector_type_codes]

    leg0 = build_leg(*universe[0], grid)
    if not sanity_check(grid, d_ret, bond_w, leg0):
        print("\n  自检未通过，结果不可用，终止。")
        return 1
    results["sanity"] = dict(passed=True)

    legs_all = {}
    for code, name, vstyle, cl, pe, pb in sector_list:
        legs_all[code] = build_leg(code, name, vstyle, cl, pe, pb, grid)

    # ================= 一 · 跨行业：择时 vs 不择时 =================
    print("\n" + "=" * 108)
    print("  一 · 跨行业检验：同一行业上，A(择时) 与 B(不择时) 差多少")
    print("=" * 108)
    print("  读法：每行是同一个行业指数。A 与 B 的底仓、债仓、节奏、成本完全相同，唯一差别是")
    print("        估值信号驱不驱动仓位。「A−B年化」为正 = 择时有用；为负 = 择时反而拖累。")
    print()
    print(f"  {'指数':<20}{'风格':<9} | {'A年化':>8}{'B年化':>8}{'A−B':>8} | "
          f"{'A回撤':>8}{'B回撤':>8}{'A−B':>8} | {'A空仓周':>8}{'A股均':>7}{'B股均':>7}")
    print("  " + "-" * 102)
    rows = []
    for code, name, vstyle, cl, pe, pb in sector_list:
        rA, rB = run_ab([legs_all[code]], grid, d_ret, bond_w, pace_sell=0.20)
        mA, mB = fx.metrics(rA, grid, bond_w), fx.metrics(rB, grid, bond_w)
        rows.append(dict(code=code, name=name, vstyle=vstyle, A=mA, B=mB))
        print(f"  {name:<20}{vstyle:<9} | {mA['cagr']*100:7.2f}%{mB['cagr']*100:7.2f}%"
              f"{(mA['cagr']-mB['cagr'])*100:+7.2f}pp | {mA['mdd']*100:7.2f}%{mB['mdd']*100:7.2f}%"
              f"{(mA['mdd']-mB['mdd'])*100:+7.2f}pp | {mA['stock_free_pct']:7.1f}%"
              f"{mA['eq_avg']*100:6.1f}%{mB['eq_avg']*100:6.1f}%")
    results["cross_sector"] = rows

    st = excess_stats(rows)
    results["cross_sector_stats"] = st
    print("  " + "-" * 102)
    print(f"\n  ★ 择时贡献分布（{st['n']} 个行业，卖速 0.20）：")
    print(f"     A−B 年化   中位数 {st['cagr_med']:+.2f}pp   均值 {st['cagr_mean']:+.2f}pp   "
          f"范围 {st['cagr_min']:+.2f}pp ~ {st['cagr_max']:+.2f}pp")
    print(f"     A 跑赢 B   {st['cagr_pos']}/{st['n']} 个（{st['cagr_pos_pct']:.1f}%）")
    print(f"     A−B Calmar 中位数 {st['calmar_med']:+.3f}   A 更优 {st['calmar_pos']}/{st['n']} 个"
          f"（{st['calmar_pos_pct']:.1f}%）")
    print(f"     A−B 回撤   中位数 {st['mdd_med']:+.2f}pp   A 更浅 {st['mdd_better']}/{st['n']} 个"
          f"（{st['mdd_better_pct']:.1f}%）")
    p1 = st["cagr_med"] > 0 and st["cagr_pos_pct"] > 50
    p2 = st["mdd_med"] > 0
    print(f"\n  ▶ P1 跨行业年化：{'成立' if p1 else '不成立'}（中位 {st['cagr_med']:+.2f}pp，胜率 "
          f"{st['cagr_pos_pct']:.1f}%）")
    print(f"  ▶ P2 跨行业回撤：{'成立' if p2 else '不成立'}（中位浅 {st['mdd_med']:+.2f}pp）")

    # ================= 二 · 卖速网格 =================
    print("\n" + "=" * 108)
    print("  二 · 卖速网格：找中间相对优值（回应「两个极端之间肯定有中间优值」）")
    print("=" * 108)
    print("  在全部行业上扫卖速，看「择时相对不择时的增量」随卖速怎么变。")
    print()
    print(f"  {'卖速':>6} | {'A年化中位':>10}{'B年化中位':>10}{'A−B中位':>9}{'A胜率':>8} | "
          f"{'A回撤中位':>10}{'B回撤中位':>10}{'A−B':>8} | {'A空仓周中位':>11}{'A股均中位':>10}")
    print("  " + "-" * 100)
    grid_rows = []
    for ps in PACE_SELL_GRID:
        rr = []
        for code, name, vstyle, cl, pe, pb in sector_list:
            rA, rB = run_ab([legs_all[code]], grid, d_ret, bond_w, pace_sell=ps)
            rr.append(dict(A=fx.metrics(rA, grid, bond_w), B=fx.metrics(rB, grid, bond_w)))
        s = excess_stats(rr)
        a_med = float(np.median([x["A"]["cagr"] * 100 for x in rr]))
        b_med = float(np.median([x["B"]["cagr"] * 100 for x in rr]))
        am = float(np.median([x["A"]["mdd"] * 100 for x in rr]))
        bm = float(np.median([x["B"]["mdd"] * 100 for x in rr]))
        sf = float(np.median([x["A"]["stock_free_pct"] for x in rr]))
        eq = float(np.median([x["A"]["eq_avg"] * 100 for x in rr]))
        print(f"  {ps:6.2f} | {a_med:9.2f}%{b_med:9.2f}%{s['cagr_med']:+8.2f}pp"
              f"{s['cagr_pos_pct']:7.1f}% | {am:9.2f}%{bm:9.2f}%{s['mdd_med']:+7.2f}pp | "
              f"{sf:10.1f}%{eq:9.1f}%")
        grid_rows.append(dict(pace_sell=ps, stats=s, a_cagr_med=a_med, b_cagr_med=b_med,
                              a_mdd_med=am, b_mdd_med=bm, a_stock_free_med=sf, a_eq_avg_med=eq))
    results["pace_grid"] = grid_rows
    best = max(grid_rows, key=lambda x: x["stats"]["calmar_med"])
    best_cagr = max(grid_rows, key=lambda x: x["stats"]["cagr_med"])
    print(f"\n  ★ 按「A−B Calmar 增量中位」最优：卖速 {best['pace_sell']:.2f}"
          f"（Calmar 增量 {best['stats']['calmar_med']:+.3f}、A 胜率 {best['stats']['cagr_pos_pct']:.1f}%）")
    print(f"  ★ 按「A−B 年化增量中位」最优：卖速 {best_cagr['pace_sell']:.2f}"
          f"（年化增量 {best_cagr['stats']['cagr_med']:+.2f}pp、A 胜率 {best_cagr['stats']['cagr_pos_pct']:.1f}%）")
    results["pace_best"] = dict(by_calmar=best, by_cagr=best_cagr)

    # ================= 三 · 跨时段：结论是不是只靠某一段 =================
    print("\n" + "=" * 108)
    print("  三 · 跨时段检验：把 13 年切成 4 段，看 A−B 是否稳定（平衡「不同时期的影响」）")
    print("=" * 108)
    print("  每段独立起算（各自重置为 100）。若只有某一段为正、其余为负，说明是时段运气而非策略。")
    print()
    print(f"  {'子窗口':<22} | {'行业数':>6} | {'A年化中位':>10}{'B年化中位':>10}{'A−B中位':>9}{'A胜率':>8} | "
          f"{'A回撤中位':>10}{'B回撤中位':>10}{'A更浅':>8}")
    print("  " + "-" * 104)
    win_rows = []
    for label, s0, s1 in SUB_WINDOWS:
        g = pd.date_range(pd.Timestamp(s0), pd.Timestamp(s1), freq="W-FRI")
        if len(g) < 100:
            print(f"  {label:<22} | 周数不足，跳过"); continue
        dr, _ = dividend_leg(g)
        bw = bond_weekly(g)
        rr = []
        for code, name, vstyle, cl, pe, pb in sector_list:
            leg = build_leg(code, name, vstyle, cl, pe, pb, g)
            rA, rB = run_ab([leg], g, dr, bw, pace_sell=0.20)
            rr.append(dict(A=fx.metrics(rA, g, bw), B=fx.metrics(rB, g, bw)))
        s = excess_stats(rr)
        a_med = float(np.median([x["A"]["cagr"] * 100 for x in rr]))
        b_med = float(np.median([x["B"]["cagr"] * 100 for x in rr]))
        am = float(np.median([x["A"]["mdd"] * 100 for x in rr]))
        bm = float(np.median([x["B"]["mdd"] * 100 for x in rr]))
        print(f"  {label:<22} | {s['n']:6d} | {a_med:9.2f}%{b_med:9.2f}%{s['cagr_med']:+8.2f}pp"
              f"{s['cagr_pos_pct']:7.1f}% | {am:9.2f}%{bm:9.2f}%{s['mdd_better_pct']:7.1f}%")
        win_rows.append(dict(label=label, start=s0, end=s1, weeks=len(g), stats=s,
                             a_cagr_med=a_med, b_cagr_med=b_med, a_mdd_med=am, b_mdd_med=bm))
    results["sub_windows"] = win_rows
    n_pos = sum(1 for w in win_rows if w["stats"]["cagr_med"] >= 0 or w["stats"]["mdd_med"] > 0)
    p3 = n_pos > len(win_rows) / 2
    print(f"\n  ▶ P3 跨时段：{n_pos}/{len(win_rows)} 个子窗口满足「A−B 年化≥0 或 A 回撤更浅」 → "
          f"{'成立' if p3 else '不成立'}")
    print("     ⚠ 但这条判据是「或」，门槛偏松 —— 只满足其一就算过。因此下面补一列**更严口径**：")
    print("       「A−B 年化>0 且 A 回撤更浅」两者同时成立才算 A 真的更好。")
    print()
    print(f"  {'子窗口':<22} | {'A−B年化中位':>12}{'A回撤更浅':>10}{'更严口径判定':>16}")
    print("  " + "-" * 68)
    n_strict = 0
    for w in win_rows:
        strict = (w["stats"]["cagr_med"] > 0) and (w["stats"]["mdd_med"] > 0)
        n_strict += int(strict)
        print(f"  {w['label']:<22} | {w['stats']['cagr_med']:+11.2f}pp"
              f"{w['stats']['mdd_better_pct']:9.1f}%{'A 更好' if strict else 'A 并不更好':>16}")
    print(f"\n  ▶ 更严口径：{n_strict}/{len(win_rows)} 个子窗口 A 确实更好 → "
          f"{'跨时段稳定' if n_strict > len(win_rows)/2 else '跨时段不稳定（只在部分时段成立）'}")
    results["sub_windows_strict"] = dict(n_strict=n_strict, n=len(win_rows),
                                         passed=bool(n_strict > len(win_rows) / 2),
                                         note="「A−B 年化>0 且 A 回撤更浅」同时成立才算 A 更好；"
                                              "预登记的 P3 用「或」门槛偏松，此处并列更严口径以免美化")

    # ================= 四 · 多指数组合 + 资金分配 =================
    print("\n" + "=" * 108)
    print("  四 · 多指数组合与资金分配（回应「多支指数同时买入，会有一个资金的问题」）")
    print("=" * 108)
    print("  同一组合、同一批指数，只换「弹药怎么分给多只指数」。A/B 仍只差估值信号。")
    print()
    combo_rows = []
    for label, codes in COMBOS.items():
        missing = [c for c in codes if c not in legs_all]
        if missing:
            print(f"  {label}：缺 {', '.join(missing)}，跳过")
            continue
        legs = [legs_all[c] for c in codes]
        print(f"\n  ── {label}（{len(codes)} 只：{'、'.join(legs_all[c]['name'] for c in codes)}）")
        print(f"  {'分配规则':<12} | {'A年化':>8}{'B年化':>8}{'A−B':>8} | {'A回撤':>8}{'B回撤':>8}{'A−B':>8} | "
              f"{'A Calmar':>9}{'B Calmar':>9}{'A空仓周':>8}{'A股均':>7}")
        for alloc in ["equal", "cheap", "sequential", "concentrate"]:
            try:
                rA, rB = run_ab(legs, grid, d_ret, bond_w, pace_sell=0.20, alloc=alloc)
            except TypeError as e:
                print(f"  {alloc:<12} | 引擎未实现该分配规则：{e}"); continue
            mA, mB = fx.metrics(rA, grid, bond_w), fx.metrics(rB, grid, bond_w)
            print(f"  {alloc:<12} | {mA['cagr']*100:7.2f}%{mB['cagr']*100:7.2f}%"
                  f"{(mA['cagr']-mB['cagr'])*100:+7.2f}pp | {mA['mdd']*100:7.2f}%{mB['mdd']*100:7.2f}%"
                  f"{(mA['mdd']-mB['mdd'])*100:+7.2f}pp | {mA['calmar']:9.3f}{mB['calmar']:9.3f}"
                  f"{mA['stock_free_pct']:7.1f}%{mA['eq_avg']*100:6.1f}%")
            combo_rows.append(dict(combo=label, alloc=alloc, codes=codes, A=mA, B=mB))
    results["combos"] = combo_rows

    # P4：组合层面 A 的 Calmar 是否多数不低于 B
    by_combo = {}
    for r in combo_rows:
        by_combo.setdefault(r["combo"], []).append(r)
    n_ok = sum(1 for c, rs in by_combo.items()
               if np.mean([x["A"]["calmar"] >= x["B"]["calmar"] for x in rs]) >= 0.5)
    p4 = len(by_combo) > 0 and n_ok > len(by_combo) / 2
    print(f"\n  ▶ P4 跨组合：{n_ok}/{len(by_combo)} 个组合上 A 的 Calmar 多数不低于 B → "
          f"{'成立' if p4 else '不成立'}")

    # P5：是否存在一种分配规则使 A 稳定优于 B
    by_alloc = {}
    for r in combo_rows:
        by_alloc.setdefault(r["alloc"], []).append(r)
    alloc_stat = {}
    print("\n  ★ 资金分配规则横向对比（跨所有组合）：")
    for alloc, rs in by_alloc.items():
        s = excess_stats(rs)
        alloc_stat[alloc] = s
        print(f"     {alloc:<12} A−B 年化中位 {s['cagr_med']:+.2f}pp（A 胜 {s['cagr_pos_pct']:.0f}%）｜"
              f"Calmar 增量中位 {s['calmar_med']:+.3f}（A 更优 {s['calmar_pos_pct']:.0f}%）｜"
              f"回撤增量中位 {s['mdd_med']:+.2f}pp（A 更浅 {s['mdd_better_pct']:.0f}%）")
    p5 = any(s["calmar_med"] > 0 and s["calmar_pos_pct"] >= 50 for s in alloc_stat.values())
    print(f"\n  ▶ P5 资金分配：{'存在' if p5 else '不存在'}一种分配规则使 A 稳定优于 B")
    results["alloc_stats"] = alloc_stat

    # ================= 五 · 裁定 =================
    print("\n" + "=" * 108)
    print("  五 · 按预登记判据裁定（跑完不许改）")
    print("=" * 108)
    verdict = dict(P1=bool(p1), P2=bool(p2), P3=bool(p3), P4=bool(p4), P5=bool(p5))
    for k, v in verdict.items():
        print(f"    {k}：{'成立' if v else '不成立'}")
    n_ok = sum(verdict.values())
    if n_ok == 5:
        v = "普遍有效"
    elif n_ok >= 3:
        v = "有条件有效"
    else:
        v = "局部有效"
    print(f"\n  ★ 综合裁定：{v}（{n_ok}/5 条判据成立）")
    results["verdict"] = dict(criteria=verdict, n_ok=n_ok, verdict=v)

    Path(args.json).parent.mkdir(parents=True, exist_ok=True)
    Path(args.json).write_text(json.dumps(results, ensure_ascii=False, indent=1, default=str),
                               encoding="utf-8")
    print(f"\n  JSON 已存 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
