"""三仓「底仓固定 + 灵活仓在股债之间自动流动」回测（用户 2026-12-24 澄清口径）

为什么要重写这一版
------------------
用户原话（m05893）：
    「我的股债比例应该会根据我的策略自动调整。如果市场很火热很多指数都历史新高，我的股票仓位
      自然就少了，历史大底到处都是低估指数我的债券的仓位也会自然降下去。我不知道你刚刚回测的
      时候给我的比例是不是底仓的比例。底仓比例是不变的，另外的一部分是灵活的在股债之间变化的」

核对 `scripts/portfolio_ratio_optimizer.py:run_portfolio` 后确认：用户的理解是对的，
**此前的表述有问题**。旧引擎的真实结构是：

    · D 红利低波：一次性买入 wD，季度再平衡维持  → 这才是「底仓」，比例确实不变 ✅
    · 债仓：初始 = 100 − wD，其中 `BOND_FLOOR = 0.10` 永不卖 → 债券底仓 ✅
    · E 股票：`budgetE = total × wE_target`，`want_list` 总和被这个 budget **封顶**
      （`portfolio_ratio_optimizer.py:265-267` 的「只压不抬」）

所以我此前报给用户的「D20/B70/E10」里的 **E10 不是底仓，而是我写死的天花板**：
    · 市场火热（所有分位 ≥70）→ `dca_mult` 全 0 → 股票清仓、钱回债仓  这半用户要的 ✅ 已做到
    · 历史大底（所有分位 ≤10）→ `dca_mult` 全 2.0，但 `want_sum` 被压到 ≤ `total×wE_target`
      → **股票仓永远超不过 E10/E20/E30**  这半用户要的 ❌ 没做到

本脚本按用户澄清的口径重构为「**底仓不变 + 灵活仓自由流动**」：

    底仓①  红利低波 D          固定比例 wD          一次性买入、季度再平衡、收股息、不择时
    底仓②  债券压舱 B_floor     固定 10%            任何情况下不卖
    灵活仓 F = 1 − wD − 10%     在股票与债券之间自动流动，总额不变

灵活仓分配规则（预登记）：
    每月月初取股票池各标的综合估值分位 p_j，目标权重 = F×total/N × mult(p_j)
    mult = dca_mult(p)（≤10%→2.0，≤20%→1.5，≤30%→1.2，≤70%→1.0，≥70%→0）
    **封顶改为「灵活仓 F 本身」**：want_sum 最多 = F×total（不再是 wE_target×total）
    → 牛市：mult 全 0，股票清仓，灵活仓全额留在债仓吃息
    → 大底：mult 全 2.0 被压到 F×total，股票仓 = 整个灵活仓，债仓只剩 10% 底仓

买卖节奏沿用用户 m05647 口径：定投式分批买入、定卖式分批卖出、弹药（债仓超出 10% 底仓的部分）用尽即停。

预登记口径（先写死再跑，不许事后改）
------------------------------------
    窗口          2013-12-19 ~ 2026-11-27（周频 673 周），与 docs/35 同窗可比
    初始资金      固定 100，中间不加钱（用户 m05597 口径）
    底仓 D        红利低波 CSIH30269，真实历史股息率序列
    底仓 B_floor  10%（`BOND_FLOOR`，沿用生产常量）
    灵活仓 F      = 1 − wD − 0.10，回测 wD ∈ {20%, 30%, 40%} → F ∈ {70%, 60%, 50%}
    股票池        V1 现行五只（沪深300/中证500/全指可选/中证医药卫生/中证信息技术）
                  另做「只投沪深300」「半导体 H30184」两个对照
    信号          综合估值分位（PE 与 PB 按 valuation_style 合成，`comp_pct`/`pct_at`）
    成本          指数持有 0.30%/年，买卖 0.00（用户指定），债仓扣 0.20%/年
    对照基准      ① 纯债（全部中债）② 固定比例持有不动（D+B+E 买入持有）
                  ③ 旧引擎（E 被 wE_target 封顶）④ 沪深300 买入持有

自检（不通过则结果不可用，直接退出）
------------------------------------
    ① 牛市极端：所有分位置为 100 → 股票仓必须为 0、灵活仓全在债仓
    ② 大底极端：所有分位置为 0   → 股票仓必须达到 F（债仓降到 10% 底仓）
    ③ 三池合计恒等 100%
    ④ 债仓永不低于 10% 底仓
    ⑤ 灵活仓总额（D 再平衡后）守恒：股票+灵活债 = F×total

用法：
    .venv/bin/python scripts/portfolio_flex_ratio.py
    .venv/bin/python scripts/portfolio_flex_ratio.py --json data/cache/portfolio_flex_ratio.json
    .venv/bin/python scripts/portfolio_flex_ratio.py --start 2016-01-01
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

import portfolio_ratio_optimizer as pro   # noqa: E402
import small_index_timing_backtest as sit  # noqa: E402
import industry_valuation_backtest as ivb  # noqa: E402

# ------------------------------------------------------------------ 预登记常量
START = "2013-12-19"
END = "2026-11-27"
BOND_FLOOR = pro.BOND_FLOOR          # 0.10 债券压舱底仓，任何情况不卖
BOND_FEE = pro.BOND_FEE_ANNUAL       # 0.0020 /年
D_CODE = pro.D_CODE                  # 红利低波
D_NAME = pro.D_NAME
E_POOL = pro.E_POOL                  # 现行五只（code, name, tag）
PACE_BUY, PACE_SELL = 0.50, 0.20     # docs/35 优化出的节奏
COST_INDEX = 0.0030                  # 指数持有成本 0.30%/年

WDS = [0.20, 0.30, 0.40]             # 底仓红利比例 → 灵活仓 F = 1 − wD − 10%
POOLS = {
    "V1 现行五只": [c for c, _n, _t in E_POOL],
    "W300 只投沪深300": ["SH000300"],
    "SEMI-A 半导体": ["H30184"],
}


# ------------------------------------------------------------------ 数据清洗
GAP_DAYS_LIMIT = 20        # 相邻两点间隔超过此天数视为数据缺口


def clean_close_guard(code: str, grid_start: pd.Timestamp):
    """返回 (清洗后的日频 close, 清洗说明, 是否可用)。

    规则（预登记，来自 docs/36 抓到的三类脏数据）：
      a) 剔除 ≤0 的坏点（H30184 半导体 2013-06-28 = 0 曾让年化算出 inf）；
      b) 按指数发布日截断，弃用回溯编制数据；
      c) 可用起点晚于窗口起点 40 天以上 → 该腿不可用；
      d) 窗口内仍有 >20 天缺口 → 该腿不可用（H30007 芯片产业 2012-12~2015-12 整 3 年无数据，
         曾造出 −57.5% 的假收益）。
    """
    notes = []
    cl = sit.load_close_clean(code)
    if cl is None or cl.empty:
        return None, [f"{code} 无 close 缓存"], False
    n0 = len(cl)
    bad = cl[cl <= 0]
    if len(bad):
        notes.append("剔除 %d 个非正坏点：%s" % (len(bad), "、".join(
            f"{t.date()}={v}" for t, v in bad.items())))
        cl = cl[cl > 0]
    if cl.empty:
        return None, notes + ["剔除非正点后为空"], False
    pub = sit.load_publish(code)
    if pub is not None and not pd.isna(pub):
        before = cl[cl.index < pub]
        if len(before):
            notes.append("按发布日 %s 截断，弃用之前 %d 个回溯编制点（%s~%s）" % (
                pub.date(), len(before), before.index.min().date(), before.index.max().date()))
            cl = cl[cl.index >= pub]
    if cl.empty:
        return None, notes + ["按发布日截断后为空"], False
    if cl.index.min() > grid_start + pd.Timedelta(days=40):
        notes.append("可用起点 %s 晚于窗口起点 %s，不可用" % (cl.index.min().date(), grid_start.date()))
        return None, notes, False
    win = cl[cl.index >= grid_start]
    if len(win) >= 2:
        gaps = win.index.to_series().diff()
        big = gaps[gaps > pd.Timedelta(days=GAP_DAYS_LIMIT)]
        if len(big):
            for t, g in big.items():
                notes.append("窗口内数据缺口 %s→%s（%d 天），该腿不可用" % ((t - g).date(), t.date(), g.days))
            return None, notes, False
    notes.append("清洗后 %d 点（原 %d），可用区间 %s~%s" % (
        len(cl), n0, cl.index.min().date(), cl.index.max().date()))
    return cl, notes, True


def build_legs(codes, div_override, grid):
    """加载股票池各腿：[(code,name,tri)] + 说明。不可用的腿剔除并打印。"""
    meta = {x["code"]: x for x in ivb.load_web_indices()}
    legs, notes = [], []
    for c in codes:
        cl, cnotes, usable = clean_close_guard(c, grid[0])
        name = (meta.get(c) or {}).get("name", c)
        notes.append(f"  {c} {name}：" + cnotes[0])
        for n in cnotes[1:]:
            notes.append("      " + n)
        if not usable or cl is None:
            notes.append(f"  ✗ {c} {name}：剔除（数据不可用）")
            continue
        if div_override is None:
            dy, dc, src = sit.load_div_yield(c)
        else:
            dy, dc, src = None, div_override, "预登记假设 %.2f%%/年" % (div_override * 100)
        legs.append((c, name, sit.build_tri(cl, dy, dc)))
        notes.append(f"  ✓ {c} {name}：股息口径 {src}")
    return legs, notes


def legs_to_ret_sig(legs, grid):
    """[(code,name,tri)] → (周度净收益列表, 综合估值分位列表)。

    收益扣指数持有成本 COST_INDEX/52 每周；分位用 PE 与 PB 按 valuation_style 合成。
    """
    meta = {x["code"]: x for x in ivb.load_web_indices()}
    rets, sigs = [], []
    for code, _name, tri in legs:
        r = pro.net_weekly_return(tri) - COST_INDEX / 52.0
        rets.append(r)
        pe, _src = sit.load_pe_clean(code)
        pb = ivb.load_pb(code) if hasattr(ivb, "load_pb") else None
        vstyle = (meta.get(code) or {}).get("valuation_style") or "broad"
        if pe is None or pe.empty:
            sigs.append(pd.Series(np.nan, index=grid))
            continue
        pe_pct = pd.Series([ivb.pct_at(pe, T) for T in grid], index=grid)
        if pb is not None and not pb.empty:
            pb_pct = pd.Series([ivb.pct_at(pb, T) for T in grid], index=grid)
        else:
            pb_pct = pd.Series(np.nan, index=grid)
        sigs.append(pd.Series([ivb.comp_pct(a, b, vstyle) for a, b in zip(pe_pct, pb_pct)],
                              index=grid))
    return rets, sigs


# ------------------------------------------------------------------ 引擎（核心）
def _alloc_want(alloc, pcts, mults, F_val, k_concentrate=3):
    """把灵活仓 F_val 分给 n 只指数，返回每只的目标市值。

    用户 m05962：「实际我也不是买入一只指数，会多支指数同时一起买入，所以会有一个资金的问题」
    四种规则对应四种现实做法；N=1 时四者结果完全相同。
    """
    nE = len(pcts)
    mults = np.asarray(mults, dtype=float)
    p = np.array([float(x) if x is not None and not np.isnan(x) else 50.0 for x in pcts])
    if alloc == "equal" or nE == 1:
        return [F_val * (mults[j] / nE) for j in range(nE)]
    if alloc == "cheap":
        # 越便宜（分位越低）给越多；用 1/max(p,1) 加权，总盘 = F_val × Σmult/nE
        w = np.array([1.0 / max(x, 1.0) for x in p]) * mults
        s = w.sum()
        if s <= 1e-12:
            return [0.0] * nE
        budget = F_val * float(mults.sum()) / nE      # 与等权口径可比的总预算
        return list(w / s * budget)
    if alloc == "concentrate":
        # 只买分位最低的 k 只（且 mult>0），其余不买
        kk = max(1, min(int(k_concentrate), nE))
        order = sorted(range(nE), key=lambda j: p[j])
        chosen = [j for j in order[:kk] if mults[j] > 0]
        if not chosen:
            return [0.0] * nE
        each = F_val / len(chosen)
        return [each if j in chosen else 0.0 for j in range(nE)]
    if alloc == "sequential":
        # 目标与等权相同，差别只在「弹药按便宜优先依次满足」（在调用处执行）
        return [F_val * (mults[j] / nE) for j in range(nE)]
    raise ValueError(f"未知资金分配规则 alloc={alloc!r}，可选 equal/cheap/sequential/concentrate")


def run_portfolio_flex(wD, grid, d_ret, e_ret, e_sig, bond_ret, *,
                       pace_buy=PACE_BUY, pace_sell=PACE_SELL,
                       bond_floor=BOND_FLOOR, band=pro.BAND, rebal_d=True,
                       mult_fn=None, flat_signal=None, gate=None,
                       alloc="equal", k_concentrate=3):
    """底仓固定 + 灵活仓在股债之间自动流动。

    alloc：多只指数同时买入时**弹药怎么分**（用户 m05962：「实际我也不是买入一只指数，
           会多支指数同时一起买入，所以会有一个资金的问题」）
           · "equal"       等权：每只目标 = F × mult_j / N（旧口径，默认）
           · "cheap"       越便宜给越多：按 1/分位 加权，归一化到 F × Σmult
           · "sequential"  弹药有限时按「分位从低到高」依次满足，先喂最便宜的，用完为止
           · "concentrate" 只买分位最低的 k_concentrate 只，其余不买
           单腿（N=1）时四种规则结果完全相同，因此单行业消融检验不受影响。

    gate：None = 逐标的独立判断（旧口径）；"median"/"linear" = **整体门控** ——
          先取股票池各标的综合分位的**中位数** q，据此决定整个灵活仓该配多少股票，
          再按各标的分位相对高低分配。这才对应「很多指数都历史新高 → 股票仓位自然少」
          的整体判断，而逐标的独立判断要 5 只同时 ≥70 才清仓（实测 13 年里仅 0.1% 的周）。
          "median" 用阶梯倍数（≥70 → 0，清仓）；"linear" 用线性过渡（≤20 → 满仓，≥70 → 0）。

    结构（用户 2026-12-24 口径）：
        vD   红利低波底仓，初始 wD×100，季度再平衡回 wD        → 比例不变
        vB   债仓 = 灵活仓的债券侧 + 10% 压舱底仓               → 随估值伸缩
        vE   股票仓，初始 0，按月定投买入 / 定卖卖出             → 随估值伸缩
        F = 1 − wD − bond_floor   灵活仓总额（占组合总值）恒定不变

    每月月初（唯一的仓位决策时点）：
        对股票池第 j 个标的，目标市值 want_j = F_val/N × mult(p_j)
        mult 默认 `pro.dca_mult`（≤10%→2.0，≤20%→1.5，≤30%→1.2，≤70%→1.0，≥70%→0）
        **唯一封顶是灵活仓本身**：Σwant_j 不得超过 F_val
          · 市场火热（p_j 全 ≥70）→ mult 全 0 → want 全 0 → 股票清仓，钱回债仓
          · 历史大底（p_j 全 ≤10）→ mult 全 2.0 → Σwant 被压到 F_val
            → 股票仓 = 整个灵活仓，债仓只剩 10% 压舱底仓
        先卖后买；买入受弹药约束：可用弹药 = max(0, vB − total×bond_floor)，用完即停

    **每周硬约束（关键：不能只在交易时点约束）**：
        股票与债券的市值会随涨跌漂移，若只在买入时检查上限，股票涨多了就会顶穿灵活仓、
        债券会被稀释到 10% 以下 —— 首跑自检正是这样失败的（股票峰值 72.73% > 70%、
        债仓最低 7.67% < 10%）。因此每周收益结算后强制执行两条：
          ① 股票市值 ≤ 灵活仓实际总额（组合总值 − 红利底仓市值 − 债券压舱底仓），超出部分卖出、钱回债仓
          ② 债券市值 ≥ 组合总值 × 10%，不足部分从股票卖出补足（极端情况下股票可清仓）
        灵活仓实际总额 = total − vD − total×bond_floor，会随红利底仓市值浮动，故不是常数。
    """
    total0 = 100.0
    nE = len(e_ret)
    F_nominal = max(0.0, 1.0 - wD - bond_floor)    # 名义灵活仓比例（仅用于打印与自检参照）

    vD = total0 * wD
    vB = total0 * (1.0 - wD)                     # 初始全在债仓（灵活仓的债券侧 + 底仓）
    vE = np.zeros(nE, dtype=float)

    values, bond_ratio, eq_ratio, d_ratio = [], [], [], []
    eq_target_hist, bond_floor_bind, eq_flex_hist = [], 0, []
    rebal_dates = set(pd.date_range(grid[0], grid[-1], freq="QE"))
    n_buy_m = n_sell_m = ammo_dry_m = 0
    stock_free_wk = 0
    F_hist = []

    for i, T in enumerate(grid):
        wk = T.to_period("W")
        if wk in d_ret.index:
            vD *= (1.0 + float(d_ret.loc[wk]))
        if wk in bond_ret.index:
            vB *= (1.0 + float(bond_ret.loc[wk]))
        for j in range(nE):
            if wk in e_ret[j].index:
                vE[j] *= (1.0 + float(e_ret[j].loc[wk]))

        # ---- 每周硬约束：股票不超灵活仓、债仓不低于底仓 ----
        total = vB + vD + float(vE.sum())
        if total > 0:
            floor_val = total * bond_floor
            # ① 股票 ≤ 灵活仓实际总额
            eqv = float(vE.sum())
            flex_val = max(0.0, total - vD - floor_val)
            if eqv > flex_val + 1e-9 and eqv > 0:
                excess = eqv - flex_val
                vE *= (1.0 - excess / eqv)
                vB += excess
                total = vB + vD + float(vE.sum())
                floor_val = total * bond_floor
            # ② 债仓 ≥ 压舱底仓
            if vB < floor_val - 1e-9:
                need = floor_val - vB
                eqv = float(vE.sum())
                if eqv >= need and eqv > 0:
                    vE *= (1.0 - need / eqv)
                    vB += need
                elif eqv > 0:
                    vB += eqv
                    vE[:] = 0.0
                total = vB + vD + float(vE.sum())

        total = vB + vD + float(vE.sum())
        if float(vE.sum()) <= 1e-9:
            stock_free_wk += 1

        # ---- 每月月初：灵活仓在股债之间流动 ----
        is_month_start = (i == 0) or (T.month != grid[i - 1].month)
        if is_month_start and nE and total > 0:
            pcts = []
            for j in range(nE):
                if flat_signal is not None:            # 自检用：强制分位
                    pcts.append(float(flat_signal))
                else:
                    pcts.append(float(e_sig[j].iloc[i]))
            if mult_fn is not None:
                mults = np.array([mult_fn(p) for p in pcts])
            elif gate in ("median", "linear"):
                # 整体门控：先看整个池贵不贵，再决定灵活仓给多少股票
                valid = [p for p in pcts if p is not None and not np.isnan(p)]
                q_med = float(np.median(valid)) if valid else np.nan
                if gate == "median":
                    g = pro.dca_mult(q_med)                  # 阶梯：≥70 → 0（清仓）
                else:
                    # 线性：分位 ≤20 → 1.0（灵活仓全进股票），≥70 → 0（清仓），中间线性过渡
                    g = float(np.clip((70.0 - q_med) / 50.0, 0.0, 1.0)) if not np.isnan(q_med) else 1.0
                if g <= 0:
                    mults = np.zeros(nE)
                else:
                    raw = np.array([1.0 / max(p, 1.0) for p in pcts])
                    mults = g * raw / raw.sum() * nE          # 归一化，使 Σmult = g×nE
            else:
                mults = np.array([pro.dca_mult(p) for p in pcts])
            # 灵活仓实际总额 = 组合总值 − 红利底仓市值 − 债券压舱底仓
            F_val = max(0.0, total - vD - total * bond_floor)
            want_list = _alloc_want(alloc, pcts, mults, F_val, k_concentrate)
            want_sum = sum(want_list)
            eq_target_hist.append(want_sum / total if total > 0 else 0.0)
            # 同一时点的「灵活仓实际总额占组合比重」，供自检核对目标仓位口径
            eq_flex_hist.append(F_val / total if total > 0 else 0.0)
            # **封顶改为灵活仓本身**（旧引擎是 wE_target，正是用户指出的缺陷）
            if want_sum > F_val + 1e-9 and want_sum > 0:
                scale = F_val / want_sum
                want_list = [w * scale for w in want_list]
            for j in range(nE):                        # 先卖后买
                gap = want_list[j] - vE[j]
                if gap < -1e-9:
                    sell = min(-gap * pace_sell, vE[j])
                    if sell > 1e-9:
                        vE[j] -= sell
                        vB += sell                     # 钱回债仓当弹药
                        n_sell_m += 1
            total = vB + vD + float(vE.sum())
            if alloc == "sequential":
                # 弹药有限：按「分位从低到高」依次满足，先喂最便宜的，用完为止
                ammo_avail = max(0.0, vB - total * bond_floor)
                order = sorted(range(nE), key=lambda j: (pcts[j] if pcts[j] is not None
                                                          and not np.isnan(pcts[j]) else 1e9))
                for j in order:
                    gap = want_list[j] - vE[j]
                    if gap > 1e-9:
                        if ammo_avail <= 1e-9:
                            ammo_dry_m += 1; bond_floor_bind += 1
                            continue
                        buy = min(gap * pace_buy, ammo_avail)
                        if buy > 1e-9:
                            vE[j] += buy * (1 - pro.TRADE_FEE)
                            vB -= buy
                            ammo_avail = max(0.0, ammo_avail - buy)
                            n_buy_m += 1
                            total = vB + vD + float(vE.sum())
            else:
                for j in range(nE):
                    gap = want_list[j] - vE[j]
                    if gap > 1e-9:
                        ammo_avail = max(0.0, vB - total * bond_floor)
                        if ammo_avail <= 1e-9:
                            ammo_dry_m += 1                # 弹药耗尽（债仓已只剩底仓），停止买入
                            bond_floor_bind += 1
                            continue
                        buy = min(gap * pace_buy, ammo_avail)
                        if buy > 1e-9:
                            vE[j] += buy * (1 - pro.TRADE_FEE)
                            vB -= buy
                            n_buy_m += 1
                            total = vB + vD + float(vE.sum())

        # ---- D 底仓季度再平衡（比例不变）----
        if rebal_d and T in rebal_dates and total > 0:
            cur = vD / total
            if abs(cur - wD) > band:
                delta = total * wD - vD
                ammo_avail = max(0.0, vB - total * bond_floor)
                if delta > 0 and ammo_avail > 0:
                    s = min(delta, ammo_avail); vD += s; vB -= s
                elif delta < 0:
                    s = min(-delta, vD); vD -= s; vB += s

        total = vB + vD + float(vE.sum())
        values.append(total)
        bond_ratio.append(vB / total if total > 0 else np.nan)
        eq_ratio.append(float(vE.sum()) / total if total > 0 else np.nan)
        d_ratio.append(vD / total if total > 0 else np.nan)
        # 灵活仓实际占比 = 股票 + 超出压舱底仓的债券
        F_hist.append((float(vE.sum()) + vB - total * bond_floor) / total if total > 0 else np.nan)

    return dict(values=np.array(values), bond_ratio=np.array(bond_ratio),
                eq_ratio=np.array(eq_ratio), d_ratio=np.array(d_ratio),
                grid=grid, n_buy_m=n_buy_m, n_sell_m=n_sell_m,
                ammo_dry_m=ammo_dry_m, stock_free_wk=stock_free_wk,
                eq_target_hist=np.array(eq_target_hist), eq_flex_hist=np.array(eq_flex_hist),
                bond_floor_bind=bond_floor_bind, F_hist=np.array(F_hist), F=F_nominal)


# ------------------------------------------------------------------ 指标
def unit_nav(values, flows=None):
    """组合总值序列 → 单位净值（剔除追加资金影响）。初始资金固定时 flows=None。"""
    v = np.asarray(values, dtype=float)
    if flows is None or not np.any(np.asarray(flows) != 0):
        return v / v[0]
    fl = np.asarray(flows, dtype=float)
    nav = np.empty_like(v); nav[0] = 1.0
    for i in range(1, len(v)):
        g = (v[i] - fl[i]) / v[i - 1] if v[i - 1] > 0 else 1.0
        nav[i] = nav[i - 1] * g
    return nav


def irr(cash, dates):
    """XIRR（月度/不规则现金流）。"""
    c = np.asarray(cash, dtype=float); d = pd.to_datetime(dates)
    if np.all(c >= 0) or np.all(c <= 0):
        return np.nan
    lo, hi = -0.95, 3.0
    def npv(r):
        return float(np.sum(c / (1.0 + r) ** ((d - d[0]).days / 365.0)))
    if npv(lo) * npv(hi) > 0:
        return np.nan
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if npv(lo) * npv(mid) <= 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2.0


def metrics(res, grid, bond_ret):
    v = res["values"]
    nav = unit_nav(v)
    yrs = (grid[-1] - grid[0]).days / 365.25
    cagr = float(v[-1] / v[0]) ** (1 / yrs) - 1.0 if yrs > 0 else np.nan
    peak = np.maximum.accumulate(nav)
    dd = float((nav / peak - 1.0).min())
    r3 = []
    w = 52 * 3
    if len(nav) > w:
        rr = nav[w:] / nav[:-w] - 1.0
        r3 = rr[np.isfinite(rr)]
    r3 = np.asarray(r3, dtype=float)
    r3_neg = int((r3 < 0).sum()) if r3.size else 0
    r3_n = int(r3.size)
    r3_min = float(r3.min()) if r3.size else np.nan
    b = bond_ret.copy()
    b = b[(b.index >= grid[0].to_period("W")) & (b.index <= grid[-1].to_period("W"))]
    bcagr = float((1.0 + b).prod()) ** (1 / yrs) - 1.0 if yrs > 0 else np.nan
    return dict(cagr=cagr, mdd=dd, calmar=(cagr / abs(dd) if dd < 0 else np.nan),
                r3_neg=r3_neg, r3_n=r3_n, r3_min=r3_min, bond_cagr=bcagr,
                excess_pp=(cagr - bcagr) * 100.0,
                eq_avg=float(np.nanmean(res["eq_ratio"])), eq_peak=float(np.nanmax(res["eq_ratio"])),
                bond_avg=float(np.nanmean(res["bond_ratio"])), bond_min=float(np.nanmin(res["bond_ratio"])),
                d_avg=float(np.nanmean(res["d_ratio"])), d_dev=float(np.nanmax(np.abs(res["d_ratio"] - res["d_ratio"][0]))),
                n_buy=res["n_buy_m"], n_sell=res["n_sell_m"], ammo_dry=res["ammo_dry_m"],
                stock_free_pct=res["stock_free_wk"] / len(grid) * 100.0,
                bond_floor_bind=res["bond_floor_bind"])


def fmt_row(m):
    return (f"{m['cagr']*100:6.2f}% {m['mdd']*100:8.2f}% {m['calmar']:6.3f} "
            f"{m['r3_neg']:>3}/{m['r3_n']:<3} {m['r3_min']*100:7.2f}% "
            f"{m['excess_pp']:+6.2f}pp {m['eq_avg']*100:5.1f}% {m['eq_peak']*100:5.1f}% "
            f"{m['bond_min']*100:5.1f}%")


HDR = ("         D底仓/灵活仓 |      年化       回撤 Calmar |       3年负     最差3年      超中债 |"
       "    均股票仓 峰股票仓 债最低")


# ------------------------------------------------------------------ 自检
def sanity_check(grid, d_ret, e_ret, e_sig, bond_ret):
    print("\n" + "=" * 108)
    print("  【自检】四道极端场景必须落在用户说的位置上（不通过则结果不可用）")
    print("=" * 108)
    ok = True
    wD = 0.20
    F = 1.0 - wD - BOND_FLOOR

    # ① 牛市极端：分位全 100 → 股票清仓，灵活仓全在债仓
    r = run_portfolio_flex(wD, grid, d_ret, e_ret, e_sig, bond_ret, flat_signal=100.0)
    eqp, eqa = float(np.nanmax(r["eq_ratio"])), float(np.nanmean(r["eq_ratio"]))
    ok &= eqp < 1e-6
    print(f"  ① 牛市（所有指数分位=100）  股票仓峰值 {eqp*100:.4f}%  均 {eqa*100:.4f}%  "
          f"债仓均 {np.nanmean(r['bond_ratio'])*100:.2f}%  → {'OK' if eqp < 1e-6 else '失败：没清仓'}")

    # ② 大底极端：分位全 0 → 股票仓 = 整个灵活仓，债仓降到 10% 底仓
    r = run_portfolio_flex(wD, grid, d_ret, e_ret, e_sig, bond_ret, flat_signal=0.0)
    eqp = float(np.nanmax(r["eq_ratio"]))
    bmin = float(np.nanmin(r["bond_ratio"]))
    # 灵活仓实际总额会随红利底仓市值漂移，故允许 ±5pp 容差
    ok &= (F - 0.05) <= eqp <= (F + 0.05)
    ok &= bmin >= BOND_FLOOR - 1e-6
    print(f"  ② 大底（所有指数分位=0）    股票仓峰值 {eqp*100:.2f}%  应在灵活仓 {F*100:.0f}%±5pp 内  "
          f"债仓最低 {bmin*100:.2f}%  应≥{BOND_FLOOR*100:.0f}%  "
          f"→ {'OK' if (F-0.05) <= eqp <= (F+0.05) and bmin >= BOND_FLOOR-1e-6 else '失败'}")

    # ③ 三池合计恒等 100%
    r = run_portfolio_flex(wD, grid, d_ret, e_ret, e_sig, bond_ret)
    s = r["d_ratio"] + r["bond_ratio"] + r["eq_ratio"]
    dev = float(np.nanmax(np.abs(s - 1.0)))
    ok &= dev < 1e-9
    print(f"  ③ 三池合计恒等 100%          最大偏离 {dev:.2e}  → {'OK' if dev < 1e-9 else '失败'}")

    # ④ 债仓永不低于底仓（含每周硬约束生效）
    bmin = float(np.nanmin(r["bond_ratio"]))
    ok &= bmin >= BOND_FLOOR - 1e-6
    print(f"  ④ 债仓不低于 {BOND_FLOOR*100:.0f}% 底仓      实测最低 {bmin*100:.2f}%  "
          f"→ {'OK' if bmin >= BOND_FLOOR - 1e-6 else '失败'}")

    # ⑤ 股票仓永不超过灵活仓实际总额（每周硬约束生效）
    eq_over = 0.0
    for i in range(len(grid)):
        tot = r["values"][i]
        flex_actual = max(0.0, tot * (1.0 - r["d_ratio"][i] - BOND_FLOOR))
        eq_over = max(eq_over, r["eq_ratio"][i] - flex_actual / tot)
    ok &= eq_over < 1e-6
    print(f"  ⑤ 股票仓不超灵活仓实际总额    最大越界 {eq_over*100:.4f}pp  "
          f"灵活仓实际占比均值 {np.nanmean(r['F_hist'])*100:.2f}%（名义 {F*100:.0f}%）  "
          f"→ {'OK' if eq_over < 1e-6 else '失败'}")

    print(f"\n  自检总体：{'全部通过' if ok else '有失败项，结果不可用'}")
    return ok


# ------------------------------------------------------------------ 主流程
def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default=START)
    ap.add_argument("--end", default=END)
    ap.add_argument("--json", default=str(ROOT / "data" / "cache" / "portfolio_flex_ratio.json"))
    args = ap.parse_args(argv)

    grid = pd.date_range(pd.Timestamp(args.start), pd.Timestamp(args.end), freq="W-FRI")
    print("=" * 108)
    print("  三仓「底仓固定 + 灵活仓在股债之间自动流动」回测（用户 2026-12-24 澄清口径）")
    print("=" * 108)
    print(f"  窗口 {grid[0].date()} ~ {grid[-1].date()}，{len(grid)} 周 / "
          f"{(grid[-1]-grid[0]).days/365.25:.1f} 年；初始资金固定 100，中间不加钱")
    print(f"  底仓① 红利低波 {D_NAME}：固定比例，一次性买入、季度再平衡、收股息、不择时")
    print(f"  底仓② 债券压舱：{BOND_FLOOR*100:.0f}%，任何情况不卖")
    print(f"  灵活仓 F = 1 − 红利底仓 − {BOND_FLOOR*100:.0f}%：在股票与债券之间自动流动，总额不变")
    print(f"  成本 指数持有 {COST_INDEX*100:.2f}%/年、买卖 {pro.TRADE_FEE*100:.2f}%、"
          f"债仓扣 {BOND_FEE*100:.2f}%/年")
    print(f"  节奏 买速 {PACE_BUY} / 卖速 {PACE_SELL}（定投式买入、定卖式卖出，弹药耗尽即停）")

    d_close = sit.load_close_clean(D_CODE)
    dy, dc, dsrc = sit.load_div_yield(D_CODE)
    d_tri = sit.build_tri(d_close, dy, dc)
    print(f"\n  红利低波 close {d_close.index.min().date()}~{d_close.index.max().date()}，股息口径 {dsrc}")
    bond_w = pro.bond_weekly_return_net()
    bond_w = bond_w[(bond_w.index >= grid[0].to_period("W")) & (bond_w.index <= grid[-1].to_period("W"))]
    d_ret = pro.net_weekly_return(d_tri)

    results = dict(window=dict(start=str(grid[0].date()), end=str(grid[-1].date()), weeks=len(grid)),
                   basis=dict(bond_floor=BOND_FLOOR, pace_buy=PACE_BUY, pace_sell=PACE_SELL,
                              cost_index=COST_INDEX, bond_fee=BOND_FEE, wds=WDS,
                              pools={k: v for k, v in POOLS.items()}),
                   sanity={}, rows={})

    # 先建 V1 池用于自检
    legs_v1, notes_v1 = build_legs(POOLS["V1 现行五只"], None, grid)
    print("\n  股票池 V1 现行五只：")
    for n in notes_v1:
        print(n)
    e_ret_v1, e_sig_v1 = legs_to_ret_sig(legs_v1, grid)
    ok = sanity_check(grid, d_ret, e_ret_v1, e_sig_v1, bond_w)
    results["sanity"] = dict(passed=bool(ok))
    if not ok:
        print("\n  自检未通过，结果不可用，终止。")
        return 1

    print("\n" + "=" * 108)
    print("  一 · 灵活仓自动流动的真实形态（V1 现行五只）")
    print("=" * 108)
    print("  读法：均股票仓/峰股票仓 是**实际持仓**，会随估值在 0 ~ 灵活仓上限 之间浮动；")
    print("        债最低 是债仓占比的最低点，用户的「历史大底债券仓位自然降下去」看这一列。")
    flex_rows = []
    for wD in WDS:
        F = 1.0 - wD - BOND_FLOOR
        res = run_portfolio_flex(wD, grid, d_ret, e_ret_v1, e_sig_v1, bond_w)
        m = metrics(res, grid, bond_w)
        m.update(wD=wD, F=F)
        flex_rows.append(m)
        print(f"  D底仓{wD*100:.0f}%/灵活仓{F*100:.0f}% | {fmt_row(m)}")
    results["flex_flow"] = flex_rows

    # ---- 一之二 · 整体门控对照（用户：很多指数都历史新高 → 股票仓位自然少）----
    print("\n" + "=" * 108)
    print("  一之二 · 股票仓「什么时候变少」：逐标的独立判断 vs 整体门控")
    print("=" * 108)
    print("  用户原话：「如果市场很火热很多指数都历史新高，我的股票仓位自然就少了，")
    print("            历史大底到处都是低估指数我的债券的仓位也会自然降下去」")
    print("  逐标的独立判断要 5 只同时分位≥70 才清仓，实测 13 年里只有 0.1% 的周空仓；")
    print("  整体门控（linear）= 全池分位中位数 ≤20 → 灵活仓全进股票，≥70 → 清仓，中间线性过渡。")
    gate_rows = {}
    for gate_name, gate_key in [("逐标的独立（现行）", None),
                                ("整体门控·阶梯", "median"),
                                ("整体门控·线性", "linear")]:
        print(f"\n  ---- {gate_name} ----")
        gate_rows[gate_name] = []
        for wD in WDS:
            F = 1.0 - wD - BOND_FLOOR
            res = run_portfolio_flex(wD, grid, d_ret, e_ret_v1, e_sig_v1, bond_w, gate=gate_key)
            m = metrics(res, grid, bond_w)
            m.update(wD=wD, F=F)
            gate_rows[gate_name].append(m)
            print(f"  D底仓{wD*100:.0f}%/灵活仓{F*100:.0f}% | {fmt_row(m)}"
                  f"  空仓周 {m['stock_free_pct']:5.1f}%")
    results["gate_compare"] = gate_rows

    # 对照：旧引擎（E 被 wE_target 封顶）
    print("\n  ---- 对照：旧引擎（E 目标仓被写死封顶，大底时股票加不上去）----")
    old_rows = []
    for wD in WDS:
        F = 1.0 - wD - BOND_FLOOR
        for wE in [0.10, 0.20, 0.30]:
            if wE > F + 1e-9:
                continue
            r = pro.run_portfolio(wD, wE, grid, d_ret, e_ret_v1, e_sig_v1, bond_w,
                                  pace_buy=PACE_BUY, pace_sell=PACE_SELL)
            m = metrics(dict(values=r["values"], bond_ratio=r["bond_ratio"],
                             eq_ratio=r["eq_ratio"], d_ratio=r["d_ratio"],
                             n_buy_m=r["n_buy_m"], n_sell_m=r["n_sell_m"],
                             ammo_dry_m=r["ammo_dry_m"], stock_free_wk=r["stock_free_wk"],
                             bond_floor_bind=0, F_hist=np.zeros(len(grid))), grid, bond_w)
            m.update(wD=wD, wE=wE)
            old_rows.append(m)
            print(f"  旧引擎 D{wD*100:.0f}/E{wE*100:.0f}/B{(1-wD-wE)*100:.0f}        | {fmt_row(m)}")
    results["old_engine"] = old_rows

    # 其它股票池
    print("\n" + "=" * 108)
    print("  二 · 换股票池：灵活仓机制不变，只换池（用户：换成半导体之类的呢？）")
    print("=" * 108)
    pool_rows = {}
    for pname in ["W300 只投沪深300", "SEMI-A 半导体"]:
        codes = POOLS[pname]
        divo = 0.0030 if "SEMI" in pname else None
        print(f"\n  ---- 池：{pname} ----")
        legs, notes = build_legs(codes, divo, grid)
        for n in notes:
            print(n)
        if not legs:
            print("    无可用标的，跳过")
            continue
        e_ret, e_sig = legs_to_ret_sig(legs, grid)
        pool_rows[pname] = []
        for wD in WDS:
            F = 1.0 - wD - BOND_FLOOR
            res = run_portfolio_flex(wD, grid, d_ret, e_ret, e_sig, bond_w)
            m = metrics(res, grid, bond_w)
            m.update(wD=wD, F=F)
            pool_rows[pname].append(m)
            print(f"  D底仓{wD*100:.0f}%/灵活仓{F*100:.0f}% | {fmt_row(m)}")
    results["pools"] = pool_rows

    # 固定比例买入持有 & 纯债 & 沪深300 三个基准
    print("\n" + "=" * 108)
    print("  三 · 基准对照：灵活仓机制 vs 固定比例买入持有 vs 纯债 vs 沪深300")
    print("=" * 108)
    bh_rows = {}
    for wD in WDS:
        F = 1.0 - wD - BOND_FLOOR
        # 固定比例买入持有：期初按 wD / F / 债 买好，之后永不调整
        n = len(grid)
        v = np.empty(n); v[0] = 100.0
        vD = 100.0 * wD; vB = 100.0 * F; vE = np.array([100.0 * F / len(e_ret_v1)] * len(e_ret_v1))
        vD0, vB0 = vD, vB
        for i, T in enumerate(grid):
            wk = T.to_period("W")
            if wk in d_ret.index:
                vD *= (1.0 + float(d_ret.loc[wk]))
            if wk in bond_w.index:
                vB *= (1.0 + float(bond_w.loc[wk]))
            for j in range(len(vE)):
                if wk in e_ret_v1[j].index:
                    vE[j] *= (1.0 + float(e_ret_v1[j].loc[wk]))
            v[i] = vD + vB + float(vE.sum())
        nav = unit_nav(v); yrs = (grid[-1] - grid[0]).days / 365.25
        cagr = float(v[-1] / v[0]) ** (1 / yrs) - 1.0
        dd = float((nav / np.maximum.accumulate(nav) - 1.0).min())
        bcagr = float((1.0 + bond_w).prod()) ** (1 / yrs) - 1.0
        bh_rows[f"D{wD*100:.0f}/E{F*100:.0f}/B10"] = dict(cagr=cagr, mdd=dd, excess_pp=(cagr - bcagr) * 100)
        print(f"  买入持有 D{wD*100:.0f}/E{F*100:.0f}/B{BOND_FLOOR*100:.0f}        | "
              f"年化 {cagr*100:6.2f}%  回撤 {dd*100:7.2f}%  超中债 {(cagr-bcagr)*100:+6.2f}pp")
    results["buy_hold"] = bh_rows

    yrs = (grid[-1] - grid[0]).days / 365.25
    bcagr = float((1.0 + bond_w).prod()) ** (1 / yrs) - 1.0
    bnav = np.cumprod(1.0 + bond_w.values); bnav = bnav / bnav[0]
    bdd = float((bnav / np.maximum.accumulate(bnav) - 1.0).min())
    print(f"  纯债（全部中债，扣费后）           | 年化 {bcagr*100:6.2f}%  回撤 {bdd*100:7.2f}%")

    hs = pro.net_weekly_return(sit.build_tri(sit.load_close_clean("SH000300"), None, 0.02)) \
        - COST_INDEX / 52.0
    hs = hs[(hs.index >= grid[0].to_period("W")) & (hs.index <= grid[-1].to_period("W"))]
    hv = np.cumprod(1.0 + hs.values)
    hcagr = float(hv[-1]) ** (1 / yrs) - 1.0
    hdd = float((hv / np.maximum.accumulate(hv) - 1.0).min())
    print(f"  沪深300 买入持有（含股息补回）     | 年化 {hcagr*100:6.2f}%  回撤 {hdd*100:7.2f}%")

    Path(args.json).parent.mkdir(parents=True, exist_ok=True)
    Path(args.json).write_text(json.dumps(results, ensure_ascii=False, indent=1, default=str),
                               encoding="utf-8")
    print(f"\n  JSON 已存 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
