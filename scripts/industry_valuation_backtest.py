"""行业卫星「低估定投高估定卖」回测（预登记口径）。

设计稿：docs/26-行业估值择时回测设计.md（运行前写定规则与判定门槛，跑完不改）。

信号：生产复合估值分位（点位无前视）。按 web/data.js valuation_style 选口径：
  周期/红利 → PB 分位优先（PE 周期失真），PB 缺退 PE；
  成长     → PE 分位优先，PE 缺退 PB；
  blend/broad → PE+PB 各 50% 平均。
  窗口：滚动 10 年；历史不足 10 年用扩展窗口（全部可得历史）。

规则（用户铁律，原样编码）：
  买入分档：分位 ≤1%→5倍、≤10%→3倍、≤30%→1倍、>30%→不买
  卖出分档：分位 ≥80%→清仓、≥70%→减半、其余持有
  无标的不买：无指数分位 ≤30% 时不建仓不加仓，资金留现金（宁愿错过也不追高）

数据：PE = data/cache/eqcs_v2_{数字码}.pe（中证日频，2005 起）；
      PB = data/cache/lxpb_v1_{code}.pkl（理杏仁，2016-01 起）优先，
           退 data/cache/eqidx_v1_{code}.pb_hist（蛋卷，2016-12 起）；
      收盘 = data/cache/eqcs_v2_{数字码}.close（日频）。
      代理为指数价格指数（不含分红），近似扣 0.5%/年持续费率 + 0.30% 单边成本。
"""
from __future__ import annotations

import json
import pickle
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "cache"

# 预登记参数（跑完不改；如需改另开一轮）
START = "2018-01-01"          # 回测起点（起点前已有 ~2 年估值历史）
END = "2026-11-27"            # 回测终点（数据最新）
COST_BUY = 0.0030             # 单边交易成本 0.30%
COST_SELL = 0.0030
FEE_ANNUAL = 0.0050           # 基金持续费率近似 0.5%/年（费后口径）
DEPLOY_FRAC = 1.0             # 每个决策周投入当期可用现金的比例（1.0=全部投入）

# 买入分档（分位上限 → 倍数）
BUY_TIERS = [(1, 5.0), (10, 3.0), (30, 1.0)]
SELL_HALF = 70                # ≥70% 减半
SELL_ALL = 80                 # ≥80% 清仓
WIN_YEARS = 10                # 估值分位滚动窗口（年）


def strip_prefix(code: str) -> str:
    for p in ("SH", "SZ", "CSI"):
        if code.startswith(p):
            return code[len(p):]
    return code


def load_web_indices() -> list[dict]:
    s = (ROOT / "web" / "data.js").read_text(encoding="utf-8")
    i = s.find('"indices"')
    j = s.find("[", i)
    obj, _ = json.JSONDecoder().raw_decode(s[j:])
    return obj


def _series(rows: list) -> pd.Series | None:
    if not rows:
        return None
    s = pd.Series([v for _, v in rows], index=[d for d, _ in rows]).sort_index()
    return s[~s.index.duplicated(keep="last")]


def load_pe(code: str) -> pd.Series | None:
    f = CACHE / f"eqcs_v2_{strip_prefix(code)}.pkl"
    if not f.exists():
        return None
    try:
        d = pickle.load(open(f, "rb"))
    except Exception:
        return None
    arr = d.get("pe") or []
    rows = []
    for x in arr:
        if len(x) < 2 or x[1] is None:
            continue
        rows.append((pd.Timestamp(str(x[0])), float(x[1])))
    return _series(rows)


def load_pb(code: str) -> pd.Series | None:
    # 1) 理杏仁 PB
    f = CACHE / f"lxpb_v1_{code}.pkl"
    if f.exists():
        try:
            d = pickle.load(open(f, "rb"))
            rows = []
            for x in d:
                if len(x) < 2 or x[1] is None:
                    continue
                rows.append((pd.Timestamp(str(x[0])), float(x[1])))
            s = _series(rows)
            if s is not None and not s.empty:
                return s
        except Exception:
            pass
    # 2) 蛋卷 PB
    f2 = CACHE / f"eqidx_v1_{code}.pkl"
    if f2.exists():
        try:
            d2 = pickle.load(open(f2, "rb"))
            arr = d2.get("pb_hist") or []
            rows = []
            for r in arr:
                v = r.get("pb")
                ts = r.get("ts")
                if v is None or ts is None:
                    continue
                rows.append((pd.Timestamp(int(ts), unit="ms"), float(v)))
            return _series(rows)
        except Exception:
            pass
    return None


def load_close(code: str) -> pd.Series | None:
    f = CACHE / f"eqcs_v2_{strip_prefix(code)}.pkl"
    if not f.exists():
        return None
    try:
        d = pickle.load(open(f, "rb"))
    except Exception:
        return None
    arr = d.get("close") or []
    rows = []
    for x in arr:
        if len(x) < 2 or x[1] is None:
            continue
        rows.append((pd.Timestamp(str(x[0])), float(x[1])))
    return _series(rows)


def pct_at(series: pd.Series | None, T: pd.Timestamp) -> float:
    """截至 T 的滚动 WIN_YEARS 分位（0-100）；历史不足用扩展窗口。"""
    if series is None or series.empty:
        return np.nan
    hist = series[series.index <= T]
    if hist.empty:
        return np.nan
    cur = hist.iloc[-1]
    win = hist[hist.index > T - pd.DateOffset(years=WIN_YEARS)]
    use = win if len(win) >= 52 else hist
    return float((use <= cur).mean() * 100)


def comp_pct(pe_pct: float, pb_pct: float, vstyle: str) -> float:
    """生产复合口径：周期/红利→PB优先、成长→PE优先、blend/broad→PE+PB各50%。"""
    if vstyle in ("cyclical", "dividend"):
        return pb_pct if not np.isnan(pb_pct) else pe_pct
    if vstyle == "growth":
        return pe_pct if not np.isnan(pe_pct) else pb_pct
    vals = [p for p in (pe_pct, pb_pct) if not np.isnan(p)]
    return float(np.mean(vals)) if vals else np.nan


def tier_mult(pct: float) -> float:
    for hi, mult in BUY_TIERS:
        if pct <= hi:
            return mult
    return 0.0


def build_universe(indices: list[dict]):
    """返回 [(code, name, type, vstyle, pe_s, pb_s, close_s)]，卫星指数（起点前已有收盘）。"""
    uni = []
    for x in indices:
        if x.get("type") not in ("行业", "策略", "海外"):
            continue
        code = x["code"]
        close = load_close(code)
        if close is None or close.empty:
            continue
        if close.index.min() > pd.Timestamp(START):
            continue
        pe = load_pe(code)
        pb = load_pb(code)
        vstyle = x.get("valuation_style") or "broad"
        uni.append((code, x.get("name", code), x.get("type"), vstyle, pe, pb, close))
    return uni


def simulate(uni, comp_pct_s, close_at, grid):
    """跑一次组合模拟（现金+份额），返回净值序列与动作计数。"""
    cash = 1.0
    shares = {code: 0.0 for code, *_ in uni}
    nav = []
    buys, sells = 0, 0
    buy_weeks, no_buy_weeks = 0, 0
    for idx, T in enumerate(grid):
        # 卖出：≥80% 清仓、≥70% 减半
        for code, *_ in uni:
            p = comp_pct_s[code].iloc[idx]
            if np.isnan(p):
                continue
            sh = shares[code]
            if sh <= 0:
                continue
            cl = close_at[code].iloc[idx]
            if np.isnan(cl) or cl <= 0:
                continue
            if p >= SELL_ALL:
                cash += sh * cl * (1 - COST_SELL)
                shares[code] = 0.0
                sells += 1
            elif p >= SELL_HALF:
                cash += sh * 0.5 * cl * (1 - COST_SELL)
                shares[code] = sh * 0.5
                sells += 1
        # 买入：分位 ≤30% 的标的，按分位档倍数分配当期现金
        cands = []
        for code, *_ in uni:
            p = comp_pct_s[code].iloc[idx]
            if np.isnan(p) or p > 30:
                continue
            cands.append((code, p, tier_mult(p)))
        if cands and cash > 1e-6:
            total_w = sum(m for _, _, m in cands)
            avail = cash * DEPLOY_FRAC
            for code, p, mult in cands:
                amt = avail * mult / total_w
                cl = close_at[code].iloc[idx]
                if np.isnan(cl) or cl <= 0:
                    continue
                shares[code] += amt / cl
                cash -= amt
                buys += 1
            buy_weeks += 1
        else:
            no_buy_weeks += 1
        # 净值
        total = cash
        for code, *_ in uni:
            if shares[code] > 0:
                cl = close_at[code].iloc[idx]
                if not np.isnan(cl):
                    total += shares[code] * cl
        total *= (1 - FEE_ANNUAL / 52)
        nav.append((T, total))
    nav = pd.Series([v for _, v in nav], index=[d for d, _ in nav])
    return {"nav": nav, "buys": buys, "sells": sells,
            "buy_weeks": buy_weeks, "no_buy_weeks": no_buy_weeks, "cash": cash}


def benchmark(uni, close_at, grid):
    """等权买入持有（同一宇宙，起点每只 1/N 资金，持有到终点）。"""
    n = len(uni)
    shares_bench = {}
    for code, *_ in uni:
        c0 = close_at[code].iloc[0]
        shares_bench[code] = (1.0 / n / c0) if (not np.isnan(c0) and c0 > 0) else 0.0
    bench_nav = []
    for T in grid:
        total = 0.0
        for code, *_ in uni:
            cl = close_at[code].loc[T]
            if not np.isnan(cl):
                total += shares_bench[code] * cl
        bench_nav.append(total)
    return pd.Series(bench_nav, index=grid)


def stats(nav_s: pd.Series):
    years = (nav_s.index[-1] - nav_s.index[0]).days / 365.25
    cagr = (nav_s.iloc[-1] / nav_s.iloc[0]) ** (1 / years) - 1
    peak = nav_s.cummax()
    dd = (nav_s / peak - 1).min()
    return cagr, dd


def main() -> None:
    indices = load_web_indices()
    uni = build_universe(indices)
    print(f"[宇宙] 卫星指数 {len(uni)} 只（行业/策略/海外，起点前已有收盘）")
    n_pe = sum(1 for *_, pe, pb, cl in uni if pe is not None and not pe.empty)
    n_pb = sum(1 for *_, pe, pb, cl in uni if pb is not None and not pb.empty)
    print(f"       有 PE {n_pe} / 有 PB {n_pb}（口径缺失按生产回退规则处理）")
    if not uni:
        print("空宇宙，退出")
        return

    grid = pd.date_range(START, END, freq="W-FRI")
    print(f"[网格] {len(grid)} 个决策周 {grid[0].date()} → {grid[-1].date()}")

    # 预计算每个指数的复合分位序列 + 收盘对齐（点位无前视）
    comp_pct_s = {}
    close_at = {}
    for code, name, typ, vstyle, pe, pb, close in uni:
        close_at[code] = close.asof(grid)
        pcts = []
        for T in grid:
            pe_p = pct_at(pe, T)
            pb_p = pct_at(pb, T)
            pcts.append(comp_pct(pe_p, pb_p, vstyle))
        comp_pct_s[code] = pd.Series(pcts, index=grid)

    # 组合模拟 + 基准（复用 helper，点位无前视）
    res = simulate(uni, comp_pct_s, close_at, grid)
    nav = res["nav"]
    buys, sells = res["buys"], res["sells"]
    buy_weeks, no_buy_weeks = res["buy_weeks"], res["no_buy_weeks"]
    bench_nav = benchmark(uni, close_at, grid)

    s_cagr, s_dd = stats(nav)
    b_cagr, b_dd = stats(bench_nav)
    print("\n[结果]")
    print(f"  低估定投高估定卖: 期末 {nav.iloc[-1]:.3f} | CAGR {s_cagr*100:.2f}% | 最大回撤 {s_dd*100:.1f}%")
    print(f"  等权持有不动  : 期末 {bench_nav.iloc[-1]:.3f} | CAGR {b_cagr*100:.2f}% | 最大回撤 {b_dd*100:.1f}%")
    print(f"\n  相对基准：CAGR {(s_cagr-b_cagr)*100:+.2f}pp | 回撤差 {(s_dd-b_dd)*100:+.1f}pp（正=策略更浅）")
    print(f"  买入动作 {buys} 次 / 卖出动作 {sells} 次")
    print(f"  有买入的周 {buy_weeks} / 无标的空仓的周 {no_buy_weeks}（共 {len(grid)} 周）")
    print(f"  现金期末占比 {res['cash']/nav.iloc[-1]*100:.1f}%")

    # 按类型拆解：谁在贡献优势（A股行业 / 策略 / 海外）
    print("\n[按类型拆解（谁在贡献优势）]")
    print(f"  {'类型':<6} {'n':>4}  {'策略CAGR':>8} {'基准CAGR':>8} {'优势':>9}  {'策略MDD':>8} {'基准MDD':>8}")
    for typ in ("行业", "策略", "海外"):
        sub = [x for x in uni if x[2] == typ]
        if not sub:
            continue
        r = simulate(sub, comp_pct_s, close_at, grid)
        b = benchmark(sub, close_at, grid)
        sc, sd = stats(r["nav"])
        bc, bd = stats(b)
        print(f"  {typ:<6} {len(sub):>4}  {sc*100:>7.2f}% {bc*100:>7.2f}% {(sc-bc)*100:>+8.2f}pp  {sd*100:>7.1f}% {bd*100:>7.1f}%")

    # 判定（预登记门槛 + 子集诚实标注）
    print("\n[判定（预登记门槛）]")
    if s_cagr > b_cagr and abs(s_dd) <= abs(b_dd):
        verdict = "整体跑赢且回撤不更深"
    elif s_cagr > b_cagr:
        verdict = "整体收益有效但回撤更深，需权衡"
    else:
        verdict = "整体未跑赢持有不动，不建议接实盘"
    print(f"  整体：{verdict}")
    a_sub = [x for x in uni if x[2] in ("行业", "策略")]
    o_sub = [x for x in uni if x[2] == "海外"]
    a_edge = o_edge = None
    if a_sub:
        r = simulate(a_sub, comp_pct_s, close_at, grid)
        b = benchmark(a_sub, close_at, grid)
        sc, _ = stats(r["nav"]); bc, _ = stats(b)
        a_edge = (sc - bc) * 100
        print(f"  A股(行业+策略 n={len(a_sub)})：策略 {sc*100:.2f}% vs 基准 {bc*100:.2f}% → {a_edge:+.2f}pp")
    if o_sub:
        r = simulate(o_sub, comp_pct_s, close_at, grid)
        b = benchmark(o_sub, close_at, grid)
        sc, _ = stats(r["nav"]); bc, _ = stats(b)
        o_edge = (sc - bc) * 100
        print(f"  海外(港股通 n={len(o_sub)})：策略 {sc*100:.2f}% vs 基准 {bc*100:.2f}% → {o_edge:+.2f}pp")
    if a_edge is not None and o_edge is not None and o_edge > 1.0 and a_edge < 0.5:
        print("  ⚠ 整体优势主要由海外(港股熊市规避)贡献、A股几乎无优势 → 不可外推为长期择时能力")
    print("  提示：'>80%清仓'卖在动量上（>80%档前瞻收益反弹），是下一轮预登记应重点修正处")

    # ---- 信号价值检验：估值分位档 → 前瞻 12 个月收益 ----
    # 比组合回测更根本：便宜的分位档是否预测更高前瞻收益？
    print("\n[信号价值：复合分位档 → 前瞻 12 个月收益（指数层面，跨指数跨日期）]")
    zones = [(0, 1), (1, 10), (10, 30), (30, 70), (70, 80), (80, 100)]
    zone_rets: dict[tuple[int, int], list[float]] = {z: [] for z in zones}
    for code, name, typ, vstyle, pe, pb, close in uni:
        cs = comp_pct_s[code]
        cl = close_at[code]
        for idx, T in enumerate(grid):
            p = cs.iloc[idx]
            if np.isnan(p):
                continue
            j = idx + 52                      # 52 周 ≈ 12 个月
            if j >= len(grid):
                continue
            c0 = cl.iloc[idx]
            c1 = cl.iloc[j]
            if np.isnan(c0) or np.isnan(c1) or c0 <= 0:
                continue
            ret = c1 / c0 - 1
            for lo, hi in zones:
                if lo <= p < hi or (hi == 100 and p <= 100):
                    zone_rets[(lo, hi)].append(ret)
                    break
    for (lo, hi), rets in zone_rets.items():
        if rets:
            arr = np.array(rets)
            label = f"≤{hi}%" if lo == 0 else (f">{lo}%" if hi == 100 else f"{lo}-{hi}%")
            print(f"  {label:>8}: n={len(arr):6d} | 均值 {arr.mean()*100:+.2f}% | "
                  f"中位 {np.median(arr)*100:+.2f}% | 正收益占比 {(arr>0).mean()*100:.0f}%")
        else:
            print(f"  {lo}-{hi}%: n=0")


if __name__ == "__main__":
    main()
