# -*- coding: utf-8 -*-
"""
紫金：低位加仓 / 高位减仓 仓位策略
- 用「位置指标」判定高低位
- 网格搜索阈值，使全样本收益最大（并报告稳健性）
- 次日开盘调仓，含成本，整手
"""
from __future__ import annotations

import itertools
import math
import os
import sqlite3
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

DB = os.path.join(os.path.dirname(os.path.dirname(__file__)), "a_stock.db")
CODE = "sh.601899"
NAME = "紫金矿业"
CAPITAL = 100_000.0
BUY_COST = 0.0015
SELL_COST = 0.0020  # 含印花税近似

# 全样本回测起点：指标预热后
BT_START = "2010-01-04"  # 库内从2008，留足 MA120/分位预热


def load_kline(code: str) -> pd.DataFrame:
    conn = sqlite3.connect(DB)
    df = pd.read_sql_query(
        """
        SELECT date, open, high, low, close, volume, amount
        FROM kline_daily WHERE code = ? ORDER BY date
        """,
        conn,
        params=(code,),
    )
    conn.close()
    for c in ["open", "high", "low", "close", "volume", "amount"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["date"] = pd.to_datetime(df["date"])
    return df.dropna(subset=["close"]).reset_index(drop=True)


def _rolling_percentile_rank(arr: np.ndarray, window: int) -> np.ndarray:
    """当前值在窗口内的分位 (0~1)，向量化滑窗。"""
    n = len(arr)
    out = np.full(n, np.nan)
    if n < window:
        return out
    # 用累积思路：对每个位置比较窗口内更小个数
    # 纯 numpy 循环窗口足够快 (n~4000, w=250)
    for i in range(window - 1, n):
        w = arr[i - window + 1 : i + 1]
        x = arr[i]
        # 分位 rank: 严格小于的比例
        out[i] = (w < x).mean() + 0.5 * (w == x).mean()
    return out


def add_features(df: pd.DataFrame) -> pd.DataFrame:
    c, h, l = df["close"], df["high"], df["low"]
    for w in (20, 60, 120, 250):
        df[f"ma{w}"] = c.rolling(w).mean()
        df[f"hh{w}"] = h.rolling(w).max()
        df[f"ll{w}"] = l.rolling(w).min()
        span = df[f"hh{w}"] - df[f"ll{w}"]
        df[f"rp{w}"] = np.where(span > 0, (c - df[f"ll{w}"]) / span, 0.5)

    close_a = c.to_numpy(dtype=float)
    df["pct120"] = _rolling_percentile_rank(close_a, 120)
    df["pct250"] = _rolling_percentile_rank(close_a, 250)

    df["bias60"] = (c / df["ma60"] - 1) * 100
    df["bias120"] = (c / df["ma120"] - 1) * 100
    # 综合位置分 score ∈ [0,1]：越高越「高位」
    bias_norm = ((df["bias60"] + 20) / 40).clip(0, 1)  # -20%~+20% → 0~1
    df["pos_score"] = (
        0.40 * df["rp60"].clip(0, 1)
        + 0.35 * pd.Series(df["pct250"]).clip(0, 1)
        + 0.25 * bias_norm
    )
    return df


def target_weight_piecewise(
    score: float,
    low: float,
    high: float,
    w_low: float,
    w_mid: float,
    w_high: float,
) -> float:
    """
    score 越低越低位。
    score <= low  → w_low（满仓附近）
    score >= high → w_high（轻仓/空仓）
    中间线性插值到 w_mid 再插到两端（两段线性）
    简化：low 以下 w_low，high 以上 w_high，中间线性
    """
    if np.isnan(score):
        return w_mid
    if score <= low:
        return w_low
    if score >= high:
        return w_high
    # 中间线性：low→high 映射 w_low→w_high
    t = (score - low) / max(high - low, 1e-9)
    return w_low + t * (w_high - w_low)


def target_weight_zones(
    score: float,
    low: float,
    high: float,
    w_floor: float,
    w_ceil: float,
    steps: int,
) -> float:
    """
    分档仓位：按 score 在 [low, high] 外内外分档。
    score 从 0→1，仓位从 w_ceil → w_floor（低位重仓高位轻仓）
    """
    if np.isnan(score):
        return 0.5 * (w_floor + w_ceil)
    # 将 score 映射到仓位：score=0 → w_ceil, score=1 → w_floor
    # 但用 low/high 做「加仓区/减仓区」非线性：
    # score < low:  接近满仓 w_ceil
    # score > high: 接近轻仓 w_floor
    # 中间: 线性
    if score <= low:
        # 越低越满：score=0 → w_ceil, score=low → 略减
        if low <= 0:
            return w_ceil
        t = score / low  # 0~1
        # 低位区内也分档：从 w_ceil 降到 w_ceil*0.85+w_mid*0.15
        w_edge = w_ceil * 0.9 + (w_floor + w_ceil) / 2 * 0.1
        return w_ceil + t * (w_edge - w_ceil)
    if score >= high:
        if high >= 1:
            return w_floor
        t = (score - high) / max(1 - high, 1e-9)
        w_edge = w_floor * 0.9 + (w_floor + w_ceil) / 2 * 0.1
        return w_edge + t * (w_floor - w_edge)
    # 中间带
    t = (score - low) / max(high - low, 1e-9)
    w_low_edge = w_ceil * 0.9 + (w_floor + w_ceil) / 2 * 0.1
    w_high_edge = w_floor * 0.9 + (w_floor + w_ceil) / 2 * 0.1
    return w_low_edge + t * (w_high_edge - w_low_edge)


@dataclass
class BTResult:
    label: str
    params: dict
    equity: np.ndarray
    dates: List[str]
    final: float
    total_ret: float
    ann_ret: float
    max_dd: float
    sharpe: float
    turnover: float  # 累计双边换手约
    n_rebalance: int
    avg_weight: float
    buyhold_ret: float
    weights: np.ndarray
    scores: np.ndarray


def run_scale_backtest(
    df: pd.DataFrame,
    start: str,
    end: Optional[str],
    low: float,
    high: float,
    w_low: float,
    w_high: float,
    rebalance: str = "daily",  # daily | weekly
    band: float = 0.05,  # 目标仓位变化小于 band 不调
    capital: float = CAPITAL,
    score_col: str = "pos_score",
    label: str = "",
) -> BTResult:
    """
    目标仓位 = f(score): score<=low → w_low, score>=high → w_high, 中间线性
    每日用昨收算目标，次日开盘调仓到目标（用开盘价）。
    """
    d = df[df["date"] >= start].copy()
    if end:
        d = d[d["date"] <= end]
    d = d.reset_index(drop=True)

    cash = capital
    shares = 0
    eq = []
    dates = []
    weights = []
    scores = []
    turnover = 0.0
    n_reb = 0
    last_target = None

    # 预计算每日目标（用当日收盘 score → 次日执行）
    targets = []
    for i in range(len(d)):
        sc = float(d.iloc[i][score_col]) if pd.notna(d.iloc[i][score_col]) else np.nan
        tw = target_weight_piecewise(sc, low, high, w_low, (w_low + w_high) / 2, w_high)
        # 上面中间参数未用 w_mid 的两端线性已在 piecewise 实现
        targets.append(tw)

    for i in range(len(d)):
        row = d.iloc[i]
        o = float(row["open"])
        c = float(row["close"])
        date = row["date"]

        # 周频：仅周一调仓（或区间第一天）
        do_reb = True
        if rebalance == "weekly":
            do_reb = (i == 0) or (date.dayofweek == 0)

        # 用「前一日目标」在今日开盘执行（i=0 无前值则跳过）
        if i >= 1 and do_reb and pd.notna(d.iloc[i - 1][score_col]):
            target_w = targets[i - 1]
            nav_open = cash + shares * o
            if nav_open > 0 and o > 0:
                # 死区：目标变化小则不动
                if last_target is None or abs(target_w - last_target) >= band or shares == 0:
                    target_val = nav_open * target_w
                    target_sh = int(target_val / o / 100) * 100
                    target_sh = max(target_sh, 0)
                    # 留一点现金缓冲防成本
                    max_sh = int(cash / (o * (1 + BUY_COST)) / 100) * 100 + shares
                    target_sh = min(target_sh, max_sh)

                    delta = target_sh - shares
                    if delta >= 100:
                        cost = delta * o * (1 + BUY_COST)
                        if cost <= cash + 1e-6:
                            cash -= cost
                            shares += delta
                            turnover += abs(delta) * o / nav_open
                            n_reb += 1
                            last_target = target_w
                    elif delta <= -100:
                        sell = min(-delta, shares)
                        # 整百
                        sell = (sell // 100) * 100
                        if sell >= 100:
                            cash += sell * o * (1 - SELL_COST)
                            shares -= sell
                            turnover += sell * o / nav_open
                            n_reb += 1
                            last_target = target_w

        nav = cash + shares * c
        eq.append(nav)
        dates.append(str(date.date()))
        w_now = (shares * c / nav) if nav > 0 else 0
        weights.append(w_now)
        sc = float(row[score_col]) if pd.notna(row[score_col]) else np.nan
        scores.append(sc)

    eq_a = np.array(eq, dtype=float)
    final = float(eq_a[-1])
    total = final / capital - 1
    d0, d1 = pd.Timestamp(dates[0]), pd.Timestamp(dates[-1])
    years = max((d1 - d0).days / 365.25, 1e-6)
    ann = (1 + total) ** (1 / years) - 1
    peak = np.maximum.accumulate(eq_a)
    max_dd = float((eq_a / peak - 1).min())
    rets = pd.Series(eq_a).pct_change().dropna()
    sharpe = float(rets.mean() / rets.std() * math.sqrt(252)) if rets.std() > 0 else 0.0

    # 死拿
    o0 = float(d["open"].iloc[0])
    sh0 = max(int(capital / (o0 * (1 + BUY_COST)) / 100) * 100, 0)
    cash0 = capital - sh0 * o0 * (1 + BUY_COST)
    bh = (cash0 + sh0 * float(d["close"].iloc[-1]) * (1 - SELL_COST)) / capital - 1

    return BTResult(
        label=label or f"L{low:.2f}-H{high:.2f}-Wl{w_low:.0f}-Wh{w_high:.0f}",
        params={
            "low": low,
            "high": high,
            "w_low": w_low,
            "w_high": w_high,
            "rebalance": rebalance,
            "band": band,
            "score_col": score_col,
        },
        equity=eq_a,
        dates=dates,
        final=final,
        total_ret=total,
        ann_ret=ann,
        max_dd=max_dd,
        sharpe=sharpe,
        turnover=turnover,
        n_rebalance=n_reb,
        avg_weight=float(np.nanmean(weights)),
        buyhold_ret=bh,
        weights=np.array(weights),
        scores=np.array(scores),
    )


def grid_search(df: pd.DataFrame, start: str, end: Optional[str] = None) -> List[BTResult]:
    """搜索低/高位阈值与仓位上下限"""
    lows = [0.15, 0.20, 0.25, 0.30, 0.35]
    highs = [0.65, 0.70, 0.75, 0.80, 0.85]
    w_lows = [0.90, 1.00]       # 低位目标仓位
    w_highs = [0.00, 0.15, 0.25, 0.40]  # 高位目标仓位
    bands = [0.05, 0.10]
    rebalances = ["weekly"]  # 日频太磨，主搜周频；后再对最优补日频

    results = []
    combos = []
    for low, high, wl, wh, band, reb in itertools.product(
        lows, highs, w_lows, w_highs, bands, rebalances
    ):
        if high - low < 0.25:  # 中间过渡带太窄跳过
            continue
        if wl <= wh:
            continue
        combos.append((low, high, wl, wh, band, reb))

    print(f"  网格组合数: {len(combos)}")
    for i, (low, high, wl, wh, band, reb) in enumerate(combos, 1):
        r = run_scale_backtest(
            df, start, end,
            low=low, high=high, w_low=wl, w_high=wh,
            rebalance=reb, band=band,
            label=f"low≤{low:.2f}→{wl:.0%} high≥{high:.2f}→{wh:.0%} band{band} {reb}",
        )
        results.append(r)
        if i % 40 == 0:
            print(f"    ... {i}/{len(combos)}")

    results.sort(key=lambda x: x.total_ret, reverse=True)
    return results


def period_slice(df, start, end=None):
    return start, end


def print_result(r: BTResult, title: str = ""):
    if title:
        print(f"\n  【{title}】")
    print(f"  参数: low={r.params['low']:.2f} high={r.params['high']:.2f} "
          f"低位仓={r.params['w_low']:.0%} 高位仓={r.params['w_high']:.0%} "
          f"死区={r.params['band']:.0%} {r.params['rebalance']}")
    print(f"  收益 {r.total_ret*100:+.1f}%  年化 {r.ann_ret*100:+.1f}%  "
          f"回撤 {r.max_dd*100:.1f}%  夏普 {r.sharpe:.2f}")
    print(f"  调仓 {r.n_rebalance} 次  累计换手约 {r.turnover:.1f}  平均仓位 {r.avg_weight*100:.0f}%")
    print(f"  死拿 {r.buyhold_ret*100:+.1f}%  相对死拿 {r.total_ret - r.buyhold_ret:+.1%}")


def monthly_table(r: BTResult) -> None:
    s = pd.Series(r.equity, index=pd.to_datetime(r.dates))
    m = s.resample("ME").last().pct_change()
    # 年份×月份
    dfm = m.to_frame("ret")
    dfm["y"] = dfm.index.year
    dfm["m"] = dfm.index.month
    pivot = dfm.pivot(index="y", columns="m", values="ret")
    print("  月度收益%:")
    hdr = "      " + "".join(f"{m:>7}" for m in range(1, 13)) + f"{'年':>8}"
    print(hdr)
    for y, row in pivot.iterrows():
        parts = []
        for m in range(1, 13):
            v = row.get(m, np.nan)
            parts.append(f"{v*100:>+6.1f}%" if pd.notna(v) else "     -")
        # 年收益
        yr = s[s.index.year == y]
        if len(yr) >= 2:
            yret = yr.iloc[-1] / yr.iloc[0] - 1
            ystr = f"{yret*100:>+7.1f}%"
        else:
            ystr = "      -"
        print(f"  {y} " + "".join(parts) + " " + ystr)


def score_distribution(df: pd.DataFrame, start: str):
    d = df[df["date"] >= start]
    sc = d["pos_score"].dropna()
    print("  位置分 pos_score 分布 (0=极低位, 1=极高位):")
    for q in [0.1, 0.2, 0.25, 0.3, 0.5, 0.7, 0.75, 0.8, 0.9]:
        print(f"    P{int(q*100):02d} = {sc.quantile(q):.3f}")
    print(f"    最新 {str(d['date'].iloc[-1].date())} score={d['pos_score'].iloc[-1]:.3f} "
          f"收盘={d['close'].iloc[-1]:.2f}")


def main():
    print("=" * 84)
    print(f"  {NAME} ({CODE})  低位加仓 / 高位减仓  — 全样本参数优化")
    print("=" * 84)

    df = load_kline(CODE)
    df = add_features(df)
    end = str(df["date"].iloc[-1].date())
    print(f"  原始K线: {df['date'].iloc[0].date()} ~ {end}  n={len(df)}")
    print(f"  回测起点: {BT_START} (预热均线/分位)")
    print(f"  位置指标: pos_score = 0.4×60日箱体位置 + 0.35×250日价格分位 + 0.25×BIAS60映射")

    # 有效样本
    valid = df.dropna(subset=["pos_score", "ma120"])
    print(f"  指标有效起: {valid['date'].iloc[0].date()}")

    score_distribution(df, BT_START)

    print("\n" + "=" * 84)
    print("  Phase 1: 全样本网格搜索 (周频调仓)")
    print("=" * 84)
    results = grid_search(df, BT_START, end)

    print("\n  Top 15 按总收益:")
    print(f"  {'#':>3} {'收益':>8} {'年化':>7} {'回撤':>8} {'夏普':>6} {'均仓':>5} {'调仓':>5}  参数")
    for i, r in enumerate(results[:15], 1):
        print(
            f"  {i:>3} {r.total_ret*100:>+7.1f}% {r.ann_ret*100:>+6.1f}% {r.max_dd*100:>7.1f}% "
            f"{r.sharpe:>6.2f} {r.avg_weight*100:>4.0f}% {r.n_rebalance:>5}  "
            f"L{r.params['low']:.2f}/H{r.params['high']:.2f} "
            f"仓{r.params['w_low']:.0%}/{r.params['w_high']:.0%} band{r.params['band']}"
        )

    # 综合评分：收益 - 惩罚回撤
    def score_fn(r: BTResult):
        return r.total_ret * 100 - 0.4 * abs(r.max_dd) * 100 + 3 * r.sharpe

    by_score = sorted(results, key=score_fn, reverse=True)
    print("\n  Top 10 按综合分 (收益 - 0.4|回撤| + 3×夏普):")
    for i, r in enumerate(by_score[:10], 1):
        print(
            f"  {i:>3} 分{score_fn(r):>6.1f}  收益{r.total_ret*100:+.1f}% 回撤{r.max_dd*100:.1f}% "
            f"夏普{r.sharpe:.2f}  L{r.params['low']:.2f}/H{r.params['high']:.2f} "
            f"仓{r.params['w_low']:.0%}/{r.params['w_high']:.0%}"
        )

    best_ret = results[0]
    best_bal = by_score[0]

    # 对最优再跑日频对比
    print("\n" + "=" * 84)
    print("  Phase 2: 最优参数细评 + 日频对照 + 子区间")
    print("=" * 84)

    variants = []
    for tag, base, reb in [
        ("收益最优-周频", best_ret, "weekly"),
        ("收益最优-日频", best_ret, "daily"),
        ("综合最优-周频", best_bal, "weekly"),
        ("综合最优-日频", best_bal, "daily"),
    ]:
        r = run_scale_backtest(
            df, BT_START, end,
            low=base.params["low"], high=base.params["high"],
            w_low=base.params["w_low"], w_high=base.params["w_high"],
            rebalance=reb, band=base.params["band"],
            label=tag,
        )
        variants.append(r)
        print_result(r, tag)

    # 固定几组「直观规则」对照
    print("\n  直观规则对照:")
    intuitive = [
        ("经典四分位 低≤0.25满/高≥0.75空", 0.25, 0.75, 1.0, 0.0, 0.05),
        ("宽低位 低≤0.35满/高≥0.70两成", 0.35, 0.70, 1.0, 0.20, 0.05),
        ("紧低位 低≤0.20满/高≥0.80一成", 0.20, 0.80, 1.0, 0.10, 0.08),
        ("始终半仓以上 低≤0.30满/高≥0.70半仓", 0.30, 0.70, 1.0, 0.50, 0.05),
    ]
    for name, lo, hi, wl, wh, band in intuitive:
        r = run_scale_backtest(
            df, BT_START, end, low=lo, high=hi, w_low=wl, w_high=wh,
            rebalance="weekly", band=band, label=name,
        )
        variants.append(r)
        print(f"  {name}: 收益{r.total_ret*100:+.1f}% 年化{r.ann_ret*100:+.1f}% "
              f"回撤{r.max_dd*100:.1f}% 夏普{r.sharpe:.2f} 均仓{r.avg_weight*100:.0f}%")

    # 死拿全样本
    bh = run_scale_backtest(
        df, BT_START, end, low=0, high=1, w_low=1, w_high=1,
        rebalance="weekly", band=1.0, label="死拿近似",
    )
    # 真正死拿
    d = df[df["date"] >= BT_START]
    o0 = float(d["open"].iloc[0])
    sh0 = max(int(CAPITAL / (o0 * (1 + BUY_COST)) / 100) * 100, 0)
    cash0 = CAPITAL - sh0 * o0 * (1 + BUY_COST)
    bh_ret = (cash0 + sh0 * float(d["close"].iloc[-1]) * (1 - SELL_COST)) / CAPITAL - 1
    print(f"\n  全样本死拿: {bh_ret*100:+.1f}%  (起点价{o0:.2f} → 终点{float(d['close'].iloc[-1]):.2f})")

    # 子区间验证
    print("\n" + "=" * 84)
    print("  Phase 3: 子区间验证（用全样本最优参数，防过拟合参考）")
    print("=" * 84)
    periods = [
        ("2010-2014", "2010-01-04", "2014-12-31"),
        ("2015-2019", "2015-01-05", "2019-12-31"),
        ("2020-2024", "2020-01-02", "2024-12-31"),
        ("2025至今", "2025-01-02", end),
        ("2023至今", "2023-01-03", end),
    ]
    champions = [
        ("收益最优", best_ret),
        ("综合最优", best_bal),
    ]
    for pname, base in champions:
        print(f"\n  --- {pname}: L{base.params['low']:.2f}/H{base.params['high']:.2f} "
              f"仓{base.params['w_low']:.0%}/{base.params['w_high']:.0%} ---")
        print(f"  {'区间':<12} {'策略':>8} {'死拿':>8} {'回撤':>8} {'夏普':>6} {'均仓':>5}")
        for label, s, e in periods:
            r = run_scale_backtest(
                df, s, e,
                low=base.params["low"], high=base.params["high"],
                w_low=base.params["w_low"], w_high=base.params["w_high"],
                rebalance="weekly", band=base.params["band"],
            )
            print(
                f"  {label:<12} {r.total_ret*100:>+7.1f}% {r.buyhold_ret*100:>+7.1f}% "
                f"{r.max_dd*100:>7.1f}% {r.sharpe:>6.2f} {r.avg_weight*100:>4.0f}%"
            )

    # 详细展示综合最优 / 收益最优 全样本月度与仓位分布
    for title, base in [("收益最优", best_ret), ("综合最优", best_bal)]:
        r = run_scale_backtest(
            df, BT_START, end,
            low=base.params["low"], high=base.params["high"],
            w_low=base.params["w_low"], w_high=base.params["w_high"],
            rebalance="weekly", band=base.params["band"],
            label=title,
        )
        print("\n" + "=" * 84)
        print(f"  全样本轨迹: {title}")
        print("=" * 84)
        print_result(r)
        # 仓位 vs 位置
        sc = r.scores
        wt = r.weights
        mask = ~np.isnan(sc)
        print("  分位位置上的平均实际仓位:")
        for lo_b, hi_b, name in [
            (0, 0.25, "低位区 score<0.25"),
            (0.25, 0.50, "中低 0.25-0.5"),
            (0.50, 0.75, "中高 0.5-0.75"),
            (0.75, 1.01, "高位区 >0.75"),
        ]:
            m = mask & (sc >= lo_b) & (sc < hi_b)
            if m.sum():
                print(f"    {name}: 均仓 {wt[m].mean()*100:.0f}%  天数 {m.sum()}")
        monthly_table(r)

    # 最终推荐规则
    rec = best_bal  # 综合优先，若收益最优明显更好且回撤可接受则说明
    if best_ret.total_ret > best_bal.total_ret + 0.15 and abs(best_ret.max_dd) < abs(best_bal.max_dd) + 0.05:
        rec = best_ret

    print("\n" + "=" * 84)
    print("  推荐规则（基于全样本优化）")
    print("=" * 84)
    print(f"""
  位置分 score = 0.40×(60日高低点箱体位置)
               + 0.35×(250日收盘分位)
               + 0.25×(BIAS60 映射到0~1)

  判定阈值（优化结果）:
    · 低位: score ≤ {rec.params['low']:.2f}  → 目标仓位 {rec.params['w_low']:.0%}
    · 高位: score ≥ {rec.params['high']:.2f}  → 目标仓位 {rec.params['w_high']:.0%}
    · 中间: 线性过渡
    · 调仓: 每周一开盘，目标仓位变化 < {rec.params['band']:.0%} 不动（减少磨损）

  全样本表现 ({BT_START} ~ {end}):
    策略收益 {rec.total_ret*100:+.1f}%  年化 {rec.ann_ret*100:+.1f}%
    最大回撤 {rec.max_dd*100:.1f}%  夏普 {rec.sharpe:.2f}
    死拿对照 {rec.buyhold_ret*100:+.1f}%

  操作含义:
    · 低位逐渐加到重仓/满仓
    · 升高过程中线性降仓
    · 高位减到轻仓（不是一次性拍脑袋，由 score 驱动）
""")
    # 当前建议
    last = df.iloc[-1]
    sc = float(last["pos_score"])
    tw = target_weight_piecewise(
        sc, rec.params["low"], rec.params["high"],
        rec.params["w_low"], 0.5, rec.params["w_high"],
    )
    print(f"  当前 {str(last['date'].date())} 收盘 {last['close']:.2f}")
    print(f"  score={sc:.3f}  (60日箱体位={last['rp60']:.2f}, 250日分位={last['pct250']:.2f}, BIAS60={last['bias60']:+.1f}%)")
    print(f"  → 建议目标仓位约 {tw*100:.0f}%")
    print()


if __name__ == "__main__":
    main()
