# -*- coding: utf-8 -*-
"""新阶梯提案回测：降低「开始买入分位」T、1x 基础仓位 B 变小、更低分位再放大。

用户 2026-12-24 提案（m06222）：
  · 开始买入的分位值从 70 降到 T（30 / 40）；
  · 1x 基础比例 B 变小（35%），给更低分位留弹药；
  · 更低分位再放大：μ = 1.0 / 1.5 / 2.0（阶梯可锚定 T，或固定 10/20/30）。

三种语义（同一引擎，唯一差异是「目标仓位」怎么定）：
  old    — 现行 A：每月目标 = 灵活仓 × dca_mult(p)，不设持有带；
  hold   — p ≤ T 才买（1x = B）；T < p < 70 持有不动；p ≥ 70 目标 0（卖出）；
  target — p ≤ T 同 hold；p > T 直接目标 0（把 T 以上全卖掉）。

输出（写 data/strategy_ladder_v2.json，data/*.json 不入库）：
  ① 89 只行业/策略指数单只独立运行：年化/回撤/Calmar/平均持股/满仓周占比
  ② 7 个多指数组合（等权）：逐组合，hold 家族 vs A
  ③ 同平均股票暴露的「固定目标混合」对照：校准常数 c 使平均持股相等
  ④ 4 个子窗口（单只指数，中位）
自检：mode='old' 与生产引擎 portfolio_flex_ratio.run_portfolio_flex 逐点对比。

用法：.venv\\Scripts\\python.exe scripts\\strategy_ladder_v2.py
"""
from __future__ import annotations

import json
import pickle
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import portfolio_flex_ratio as fx          # noqa: E402
import strategy_validity_test as svt       # noqa: E402
import portfolio_ratio_optimizer as pro    # noqa: E402

CACHE = ROOT / "data" / "cache"
F_NOM = 0.70
BASE_TIERS = ((10.0, 2.0), (20.0, 1.5), (30.0, 1.2))


def run_ladder(wD, grid, d_ret, e_rets, e_sigs, bond_w, *, mode="hold", T=40.0, B=0.35,
               tiers=None, base=BASE_TIERS, pace_buy=0.50, pace_sell=0.20,
               bond_floor=0.10, wD_band=0.05):
    """多腿（n≥1）组合阶梯引擎；n=1 即单只指数。持有带 = (T, 70)。"""
    nE = len(e_rets)
    tiers = tiers if tiers is not None else base
    total0 = 100.0
    vD = total0 * wD
    vB = total0 * (1.0 - wD)
    vE = np.zeros(nE)
    values, eqr, bondr, dr = [], [], [], []
    stock_free = 0
    n_buy = n_sell = 0
    rebal_dates = set(pd.date_range(grid[0], grid[-1], freq="QE"))
    for i, Td in enumerate(grid):
        wk = Td.to_period("W")
        if wk in d_ret.index:
            vD *= 1.0 + float(d_ret.loc[wk])
        if wk in bond_w.index:
            vB *= 1.0 + float(bond_w.loc[wk])
        for j in range(nE):
            if wk in e_rets[j].index:
                vE[j] *= 1.0 + float(e_rets[j].loc[wk])
        total = vB + vD + float(vE.sum())
        if total > 0:
            # 周硬约束：股票 ≤ 灵活仓实际额；债 ≥ bond_floor
            floor_val = total * bond_floor
            flex_val = max(0.0, total - vD - floor_val)
            eqv = float(vE.sum())
            if eqv > flex_val + 1e-9 and eqv > 0:
                excess = eqv - flex_val
                vE *= (1.0 - excess / eqv); vB += excess
                total = vB + vD + float(vE.sum()); floor_val = total * bond_floor
            if vB < floor_val - 1e-9:
                need = floor_val - vB
                eqv = float(vE.sum())
                if eqv >= need and eqv > 0:
                    vE *= (1.0 - need / eqv); vB += need
                elif eqv > 0:
                    vB += eqv; vE[:] = 0.0
                total = vB + vD + float(vE.sum())
        total = vB + vD + float(vE.sum())
        is_ms = (i == 0) or (Td.month != grid[i - 1].month)
        if is_ms and total > 0:
            pcts = [float(s.iloc[i]) for s in e_sigs]
            F_val = max(0.0, total - vD - total * bond_floor)
            want = np.zeros(nE)
            for j, p in enumerate(pcts):
                if mode == "old":
                    # 与 fx 引擎一致：mult 不逐腿截断，只把总和压回 F_val
                    want[j] = F_val * pro.dca_mult(p) / nE
                elif np.isnan(p):
                    want[j] = vE[j] if mode == "hold" else F_val * (B / 0.70) / nE
                elif p >= 70.0:
                    want[j] = 0.0
                elif mode == "target" and p > T:
                    want[j] = 0.0
                elif p > T:
                    want[j] = vE[j]
                else:
                    mu = 1.0
                    for hi, mm in tiers:
                        if p <= hi:
                            mu = mm
                            break   # 阶梯按阈值升序，命中第一档即停（缺 break 会被更高档覆盖）
                    want[j] = F_val / nE * min(1.0, B * mu / 0.70)
            if want.sum() > F_val + 1e-9 and want.sum() > 0:
                want *= F_val / want.sum()
            for j in range(nE):
                gap = want[j] - vE[j]
                if gap < -1e-9:
                    sell = min(-gap * pace_sell, vE[j])
                    if sell > 1e-9:
                        vE[j] -= sell; vB += sell; n_sell += 1
            total = vB + vD + float(vE.sum())
            for j in range(nE):
                gap = want[j] - vE[j]
                if gap > 1e-9:
                    ammo = max(0.0, vB - total * bond_floor)
                    if ammo <= 1e-9:
                        continue
                    buy = min(gap * pace_buy, ammo)
                    if buy > 1e-9:
                        vE[j] += buy * (1 - pro.TRADE_FEE); vB -= buy; n_buy += 1
                        total = vB + vD + float(vE.sum())
        total = vB + vD + float(vE.sum())
        if Td in rebal_dates and total > 0:
            cur = vD / total
            if abs(cur - wD) > wD_band:
                delta = total * wD - vD
                ammo = max(0.0, vB - total * bond_floor)
                if delta > 0 and ammo > 0:
                    s = min(delta, ammo); vD += s; vB -= s
                elif delta < 0:
                    s = min(-delta, vD); vD -= s; vB += s
        total = vB + vD + float(vE.sum())
        values.append(total)
        eqr.append(float(vE.sum()) / total if total > 0 else np.nan)
        bondr.append(vB / total if total > 0 else np.nan)
        dr.append(vD / total if total > 0 else np.nan)
        if float(vE.sum()) <= 1e-9:
            stock_free += 1
    return dict(values=np.array(values), eq_ratio=np.array(eqr), n_buy_m=n_buy, n_sell_m=n_sell,
                bond_ratio=np.array(bondr), d_ratio=np.array(dr), ammo_dry_m=0,
                stock_free_wk=stock_free, bond_floor_bind=0)


CFG = [
    ("A_old", "old", 40.0, 0.35, None),
    ("hold_T30_B35", "hold", 30.0, 0.35, BASE_TIERS),
    ("hold_T40_B35", "hold", 40.0, 0.35, BASE_TIERS),
    ("anchor_T30_B35", "hold", 30.0, 0.35, ((10.0, 2.0), (20.0, 1.5), (30.0, 1.0))),
    ("anchor_T40_B35", "hold", 40.0, 0.35, ((20.0, 2.0), (30.0, 1.5), (40.0, 1.0))),
    ("target_T40_B35", "target", 40.0, 0.35, BASE_TIERS),
]
SINGLE_CFG = [c for c in CFG if c[0] != "target_T40_B35"]
CTL_CFG = ["hold_T30_B35", "hold_T40_B35", "anchor_T30_B35", "anchor_T40_B35"]
SUB_CFG = ["A_old", "hold_T30_B35", "anchor_T30_B35"]


def build_cache(grid):
    """建/读 legs 缓存：19 只行业 + 8 只策略 + 组合额外宽基（type 非行业/策略）。"""
    import industry_valuation_backtest as ivb
    cache = CACHE / "_ladder_v2_legs.pkl"
    meta = {x["code"]: x for x in ivb.load_web_indices()}
    only = set(sum(svt.COMBOS.values(), []))
    universe, dropped = svt.sector_universe(grid[0], extra_codes=only)
    codes = sorted(u[0] for u in universe)
    if cache.exists():
        saved = pickle.loads(cache.read_bytes())
        if saved.get("codes") == codes:
            return saved
    legs = {}
    for code, name, vstyle, cl, pe, pb in universe:
        legs[code] = svt.build_leg(code, name, vstyle, cl, pe, pb, grid)
    out = dict(codes=codes, legs=legs,
               sectors=[c for c in codes if meta[c].get("type") in ("行业", "策略")],
               dropped=[list(x) for x in dropped])
    CACHE.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(pickle.dumps(out, protocol=4))
    return out


def _run(legs, grid, d_ret, bond_w, cfg, alloc_equal=True):
    name, mode, T, B, tiers = cfg
    es = [l["ret"] for l in legs]
    ss = [l["sig"] for l in legs]
    return run_ladder(svt.WD, grid, d_ret, es, ss, bond_w, mode=mode, T=T, B=B, tiers=tiers)


def main():
    t0 = time.time()
    grid = pd.date_range(pd.Timestamp(svt.START), pd.Timestamp(svt.END), freq="W-FRI")
    d_ret, _ = svt.dividend_leg(grid)
    bond_w = svt.bond_weekly(grid)
    ds = build_cache(grid)
    legs, sectors = ds["legs"], ds["sectors"]
    print(f"legs={len(legs)} sectors={len(sectors)} dropped={len(ds['dropped'])}", flush=True)

    # ① 自检：mode=old 必须逐点复现生产引擎（eqaul 分配）
    for label, codes in list(svt.COMBOS.items())[:3]:
        if any(c not in legs for c in codes):
            continue
        ls = [legs[c] for c in codes]
        r1 = _run(ls, grid, d_ret, bond_w, CFG[0])
        r2 = fx.run_portfolio_flex(svt.WD, grid, d_ret, [l["ret"] for l in ls], [l["sig"] for l in ls],
                                   bond_w, pace_buy=svt.PACE_BUY, pace_sell=0.20, alloc="equal",
                                   mult_fn=None)
        dv = float(np.max(np.abs(r1["values"] - r2["values"])))
        print(f"selfcheck {label[:4]}: max|Δvalue|={dv:.2e} n_buy {r1['n_buy_m']} vs {r2['n_buy_m']}", flush=True)
        assert dv < 1e-8, label

    res = {"selfcheck": "ok", "configs": [c[0] for c in CFG], "single": {}, "combos": {},
           "control_single": {}, "control_combo": {}, "subwindows": {}}

    # ② 单只指数
    print("\n=== 单只指数（89 行业/策略）===", flush=True)
    for cfg in SINGLE_CFG:
        name = cfg[0]
        rows = []
        for c in sectors:
            lg = legs[c]
            r = _run([lg], grid, d_ret, bond_w, cfg)
            m = fx.metrics(r, grid, bond_w)
            sig = np.asarray(lg["sig"], dtype=float)
            rows.append(dict(code=c, cagr=m["cagr"], mdd=m["mdd"], calmar=m["calmar"], eq_avg=m["eq_avg"],
                             cap_share=float(np.mean(r["eq_ratio"] >= 0.7 - 0.005)),
                             stock_free=m["stock_free_pct"],
                             eq_cheap=float(np.nanmean(r["eq_ratio"][sig <= 10])),
                             n_buy=r["n_buy_m"], n_sell=r["n_sell_m"]))
        res["single"][name] = rows
        a = np.array([x["cagr"] for x in rows]) * 100
        md = np.array([x["mdd"] for x in rows]) * 100
        cl = np.array([x["calmar"] for x in rows])
        print(f"{name:<15} cagr {np.median(a):5.2f}%  mdd {np.median(md):6.1f}%  calmar {np.median(cl):.3f}"
              f"  eq {np.mean([x['eq_avg'] for x in rows])*100:4.1f}%"
              f"  cap {np.mean([x['cap_share'] for x in rows])*100:4.1f}%  ({time.time()-t0:.0f}s)", flush=True)
    base = {x["code"]: x for x in res["single"]["A_old"]}
    print("\nsingle vs A: 年化差中位 / 胜率 / Calmar差中位 / 回撤改善中位")
    for cfg in SINGLE_CFG[1:]:
        name = cfg[0]
        rows = res["single"][name]
        dc = np.median([(r["cagr"] - base[r["code"]]["cagr"]) * 100 for r in rows])
        wr = np.mean([r["cagr"] > base[r["code"]]["cagr"] for r in rows]) * 100
        dcal = np.median([r["calmar"] - base[r["code"]]["calmar"] for r in rows])
        ddd = np.median([(r["mdd"] - base[r["code"]]["mdd"]) * 100 for r in rows])
        print(f"{name:<15} {dc:+.2f}pp / {wr:.0f}% / {dcal:+.3f} / {ddd:+.1f}pp", flush=True)

    # ③ 组合（等权）
    print("\n=== 多指数组合（等权）===", flush=True)
    for label, codes in svt.COMBOS.items():
        if any(c not in legs for c in codes):
            print("skip", label); continue
        ls = [legs[c] for c in codes]
        for cfg in CFG:
            r = _run(ls, grid, d_ret, bond_w, cfg)
            m = fx.metrics(r, grid, bond_w)
            res["combos"].setdefault(label, {})[cfg[0]] = dict(
                cagr=m["cagr"], mdd=m["mdd"], calmar=m["calmar"], eq_avg=m["eq_avg"],
                stock_free=m["stock_free_pct"], n_buy=r["n_buy_m"], n_sell=r["n_sell_m"])
        print(f"{label[:2]} " + " | ".join(
            f"{n}:{res['combos'][label][n]['cagr']*100:.2f}/{res['combos'][label][n]['mdd']*100:.1f}/"
            f"{res['combos'][label][n]['calmar']:.2f}/eq{res['combos'][label][n]['eq_avg']*100:.0f}%"
            for n, *_ in CFG), flush=True)
    print("\ncombos vs A:")
    for cfg in CFG[1:]:
        name = cfg[0]
        rs = [(v[name]["cagr"] - v["A_old"]["cagr"]) * 100 for v in res["combos"].values()]
        ds_ = [(v[name]["mdd"] - v["A_old"]["mdd"]) * 100 for v in res["combos"].values()]
        cals = [(v[name]["calmar"] - v["A_old"]["calmar"]) for v in res["combos"].values()]
        print(f"{name:<15} cagr {np.median(rs):+.2f}pp (win {np.mean(np.array(rs)>0)*100:.0f}%)"
              f"  mdd {np.median(ds_):+.1f}pp  calmar {np.median(cals):+.3f}", flush=True)

    # ④ 同平均股票暴露的固定目标对照
    print("\n=== 同平均股票暴露的固定目标混合（校准常数 c）===", flush=True)

    def ctl_run(ls, grid, d_ret, bond_w, target_eq):
        c = max(target_eq / F_NOM, 0.01)
        r = None
        for _ in range(4):
            r = fx.run_portfolio_flex(svt.WD, grid, d_ret, [l["ret"] for l in ls], [l["sig"] for l in ls],
                                      bond_w, pace_buy=svt.PACE_BUY, pace_sell=0.20, alloc="equal",
                                      mult_fn=lambda p, c=c: c)
            got = float(np.nanmean(r["eq_ratio"]))
            if abs(got - target_eq) < 0.002 or got <= 0:
                break
            c *= target_eq / got
        return fx.metrics(r, grid, bond_w)

    for name in CTL_CFG:
        dc, dd, dcal = [], [], []
        for r in res["single"][name]:
            m = ctl_run([legs[r["code"]]], grid, d_ret, bond_w, r["eq_avg"])
            dc.append((r["cagr"] - m["cagr"]) * 100); dd.append((r["mdd"] - m["mdd"]) * 100)
            dcal.append(r["calmar"] - m["calmar"])
        res["control_single"][name] = dict(dcagr=float(np.median(dc)), dmdd=float(np.median(dd)),
                                           dcalmar=float(np.median(dcal)))
        print(f"single {name:<15} Δcagr {np.median(dc):+.2f}pp  Δmdd {np.median(dd):+.1f}pp  Δcalmar {np.median(dcal):+.3f}", flush=True)
    for name in CTL_CFG:
        dc, dd, dcal = [], [], []
        for label, v in res["combos"].items():
            ls = [legs[c] for c in svt.COMBOS[label] if c in legs]
            m = ctl_run(ls, grid, d_ret, bond_w, v[name]["eq_avg"])
            dc.append((v[name]["cagr"] - m["cagr"]) * 100); dd.append((v[name]["mdd"] - m["mdd"]) * 100)
            dcal.append(v[name]["calmar"] - m["calmar"])
        res["control_combo"][name] = dict(dcagr=float(np.median(dc)), dmdd=float(np.median(dd)),
                                          dcalmar=float(np.median(dcal)))
        print(f"combo  {name:<15} Δcagr {np.median(dc):+.2f}pp  Δmdd {np.median(dd):+.1f}pp  Δcalmar {np.median(dcal):+.3f}", flush=True)

    # ⑤ 4 个子窗口（单只指数，独立起算）
    print("\n=== 子窗口（单只指数中位）===", flush=True)
    for label, s0, s1 in svt.SUB_WINDOWS:
        g = pd.date_range(pd.Timestamp(s0), pd.Timestamp(s1), freq="W-FRI")
        dr, _ = svt.dividend_leg(g); bw = svt.bond_weekly(g)
        for name in SUB_CFG:
            cfg = next(c for c in CFG if c[0] == name)
            ca, md = [], []
            for c in sectors:
                lg = legs[c]
                r = _run([lg], g, dr, bw, cfg)
                m = fx.metrics(r, g, bw)
                ca.append(m["cagr"]); md.append(m["mdd"])
            res["subwindows"].setdefault(label, {})[name] = dict(cagr=float(np.median(ca)),
                                                                mdd=float(np.median(md)))
        print(label, {n: (round(v["cagr"]*100, 1), round(v["mdd"]*100, 0))
                      for n, v in res["subwindows"][label].items()}, flush=True)

    out = ROOT / "data" / "strategy_ladder_v2.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(f"\nwritten {out}  ({time.time()-t0:.0f}s)")


if __name__ == "__main__":
    main()
