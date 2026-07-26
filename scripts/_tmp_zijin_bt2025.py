# -*- coding: utf-8 -*-
"""紫金矿业 2025 起单票差价回测"""
from __future__ import annotations

import math
import os
import sqlite3
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import numpy as np
import pandas as pd

DB = os.path.join(os.path.dirname(os.path.dirname(__file__)), "a_stock.db")
CODE = "sh.601899"
NAME = "紫金矿业"
START = "2025-01-02"
END = None  # 到最新
CAPITAL = 100_000.0  # 10万本金
BUY_COST = 0.0015
SELL_COST = 0.0020  # 含印花税约万5 + 佣金滑点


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


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    c = df["close"]
    for w in (5, 10, 20, 60, 120):
        df[f"ma{w}"] = c.rolling(w).mean()
    df["ret1"] = c.pct_change()
    df["bb_mid"] = c.rolling(20).mean()
    df["bb_std"] = c.rolling(20).std()
    df["bb_up"] = df["bb_mid"] + 2 * df["bb_std"]
    df["bb_dn"] = df["bb_mid"] - 2 * df["bb_std"]
    df["bias20"] = (c / df["ma20"] - 1) * 100
    df["bias60"] = (c / df["ma60"] - 1) * 100
    delta = c.diff()
    up = delta.clip(lower=0).rolling(14).mean()
    down = (-delta.clip(upper=0)).rolling(14).mean()
    rs = up / down.replace(0, np.nan)
    df["rsi14"] = 100 - 100 / (1 + rs)
    df["hh60"] = df["high"].rolling(60).max()
    df["ll60"] = df["low"].rolling(60).min()
    df["range_pos60"] = (c - df["ll60"]) / (df["hh60"] - df["ll60"])
    df["atr14"] = (
        pd.concat(
            [
                df["high"] - df["low"],
                (df["high"] - c.shift(1)).abs(),
                (df["low"] - c.shift(1)).abs(),
            ],
            axis=1,
        )
        .max(axis=1)
        .rolling(14)
        .mean()
    )
    return df


@dataclass
class Trade:
    buy_date: str
    buy_px: float
    sell_date: str
    sell_px: float
    shares: int
    reason_buy: str
    reason_sell: str
    hold_days: int

    @property
    def ret(self) -> float:
        return (self.sell_px * (1 - SELL_COST)) / (self.buy_px * (1 + BUY_COST)) - 1

    @property
    def pnl(self) -> float:
        cost = self.buy_px * self.shares * (1 + BUY_COST)
        proceeds = self.sell_px * self.shares * (1 - SELL_COST)
        return proceeds - cost


@dataclass
class Result:
    name: str
    trades: List[Trade] = field(default_factory=list)
    equity_dates: List[str] = field(default_factory=list)
    equity: List[float] = field(default_factory=list)
    final_cash: float = 0.0
    buyhold_ret: float = 0.0


def _lot_shares(cash: float, price: float) -> int:
    if price <= 0:
        return 0
    raw = int(cash / (price * (1 + BUY_COST)) / 100) * 100
    return max(raw, 0)


def run_strategy(
    df: pd.DataFrame,
    name: str,
    start: str,
    end: Optional[str],
    mode: str,
    stop_loss: float = -0.12,
    max_hold: int = 40,
    capital: float = CAPITAL,
) -> Result:
    """信号收盘确认，次日开盘成交；全仓进出，100股整数手。"""
    full = df.copy()
    d = full[full["date"] >= start].copy()
    if end:
        d = d[d["date"] <= end]
    d = d.reset_index(drop=True)

    hist = full[full["date"] < start]
    if len(hist) < 120:
        hist = full.iloc[: max(120, len(full) // 5)]
    p10 = float(hist["bias20"].quantile(0.10))
    p90 = float(hist["bias20"].quantile(0.90))

    cash = capital
    pos = None  # dict: entry_i, entry_px, shares, reason_buy
    pending_buy = None
    pending_sell = None
    trades: List[Trade] = []
    eq_dates, eq_vals = [], []

    def mark_equity(i: int):
        row = d.iloc[i]
        nav = cash
        if pos is not None:
            nav += pos["shares"] * float(row["close"])
        eq_dates.append(str(row["date"].date()))
        eq_vals.append(nav)

    for i in range(len(d)):
        row = d.iloc[i]
        o = float(row["open"])
        c = float(row["close"])

        # 执行买单
        if pending_buy is not None and pos is None:
            sh = _lot_shares(cash, o)
            if sh >= 100:
                cost = o * sh * (1 + BUY_COST)
                cash -= cost
                pos = {
                    "entry_i": i,
                    "entry_px": o,
                    "shares": sh,
                    "reason_buy": pending_buy,
                }
            pending_buy = None

        # 执行卖单
        if pending_sell is not None and pos is not None and i > pos["entry_i"]:
            proceeds = o * pos["shares"] * (1 - SELL_COST)
            cash += proceeds
            trades.append(
                Trade(
                    buy_date=str(d.iloc[pos["entry_i"]]["date"].date()),
                    buy_px=pos["entry_px"],
                    sell_date=str(row["date"].date()),
                    sell_px=o,
                    shares=pos["shares"],
                    reason_buy=pos["reason_buy"],
                    reason_sell=pending_sell,
                    hold_days=i - pos["entry_i"],
                )
            )
            pos = None
            pending_sell = None

        # 指标缺失跳过信号
        need = ["bb_dn", "bb_up", "bias20", "ma20", "ma60", "range_pos60", "rsi14"]
        if any(pd.isna(row[k]) for k in need):
            mark_equity(i)
            continue

        # 持仓风控信号
        if pos is not None and pending_sell is None:
            entry_px = pos["entry_px"]
            if c / entry_px - 1 <= stop_loss:
                pending_sell = f"止损{int(stop_loss*100)}%"
            elif max_hold and i - pos["entry_i"] >= max_hold:
                pending_sell = f"持仓超{max_hold}日"

        # 策略信号（收盘）
        if pos is None and pending_buy is None and pending_sell is None:
            buy, reason = False, ""
            if mode == "bb":
                if c <= float(row["bb_dn"]):
                    buy, reason = True, "布林下轨"
            elif mode == "bias":
                if float(row["bias20"]) <= p10:
                    buy, reason = True, f"BIAS≤{p10:.1f}"
            elif mode == "range":
                if float(row["range_pos60"]) <= 0.20:
                    buy, reason = True, "箱体下20%"
            elif mode == "trend_pb":
                if (
                    float(row["ma20"]) > float(row["ma60"])
                    and c <= float(row["ma20"]) * 1.01
                    and float(row["bias20"]) > -10
                ):
                    buy, reason = True, "趋势回踩MA20"
            elif mode == "hybrid":
                # 趋势过滤 + 低吸：多头或缠绕时，下轨/箱体低位买
                uptrend = c > float(row["ma60"]) or float(row["ma20"]) > float(row["ma60"]) * 0.98
                low = c <= float(row["bb_dn"]) or float(row["range_pos60"]) <= 0.25
                if uptrend and low and float(row["rsi14"]) < 45:
                    buy, reason = True, "混合低吸"
            if buy:
                pending_buy = reason

        elif pos is not None and pending_sell is None:
            sell, reason = False, ""
            if mode == "bb":
                if c >= float(row["bb_up"]):
                    sell, reason = True, "布林上轨"
            elif mode == "bias":
                if float(row["bias20"]) >= p90:
                    sell, reason = True, f"BIAS≥{p90:.1f}"
            elif mode == "range":
                if float(row["range_pos60"]) >= 0.80:
                    sell, reason = True, "箱体上20%"
            elif mode == "trend_pb":
                if float(row["bias20"]) >= 8:
                    sell, reason = True, "BIAS过热"
                elif c < float(row["ma60"]):
                    sell, reason = True, "破MA60"
            elif mode == "hybrid":
                if c >= float(row["bb_up"]) or float(row["range_pos60"]) >= 0.85:
                    sell, reason = True, "高位减仓"
                elif float(row["bias20"]) >= 10:
                    sell, reason = True, "BIAS过热"
                elif c < float(row["ma60"]) * 0.97:
                    sell, reason = True, "跌破MA60"
            if sell:
                pending_sell = reason

        mark_equity(i)

    # 期末强平
    if pos is not None:
        last = d.iloc[-1]
        px = float(last["close"])
        cash += px * pos["shares"] * (1 - SELL_COST)
        trades.append(
            Trade(
                buy_date=str(d.iloc[pos["entry_i"]]["date"].date()),
                buy_px=pos["entry_px"],
                sell_date=str(last["date"].date()),
                sell_px=px,
                shares=pos["shares"],
                reason_buy=pos["reason_buy"],
                reason_sell="期末强平",
                hold_days=len(d) - 1 - pos["entry_i"],
            )
        )
        pos = None
        if eq_vals:
            eq_vals[-1] = cash

    bh0 = float(d["close"].iloc[0])
    bh1 = float(d["close"].iloc[-1])
    # 死拿：首日开盘买入持有到期末
    o0 = float(d["open"].iloc[0])
    sh0 = _lot_shares(capital, o0)
    cash_bh = capital - o0 * sh0 * (1 + BUY_COST)
    final_bh = cash_bh + bh1 * sh0 * (1 - SELL_COST)
    bh_ret = final_bh / capital - 1

    return Result(
        name=name,
        trades=trades,
        equity_dates=eq_dates,
        equity=eq_vals,
        final_cash=cash if not pos else eq_vals[-1],
        buyhold_ret=bh_ret,
    )


def metrics(res: Result, capital: float = CAPITAL) -> dict:
    eq = np.array(res.equity, dtype=float) if res.equity else np.array([capital])
    if len(eq) == 0:
        eq = np.array([capital])
    # 用最终资金（含强平后）
    final = res.final_cash if res.final_cash else eq[-1]
    # 重建含交易后的净值序列：用 daily mark
    peak = np.maximum.accumulate(eq)
    dd = (eq / peak - 1).min() * 100 if len(eq) else 0
    rets = [t.ret for t in res.trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    # 年化
    if len(res.equity_dates) >= 2:
        d0 = pd.Timestamp(res.equity_dates[0])
        d1 = pd.Timestamp(res.equity_dates[-1])
        years = max((d1 - d0).days / 365.25, 1 / 365.25)
    else:
        years = 1.0
    total = final / capital - 1
    ann = (1 + total) ** (1 / years) - 1 if years > 0 else total
    # 日收益夏普
    re = pd.Series(eq).pct_change().dropna()
    sharpe = (re.mean() / re.std() * math.sqrt(252)) if len(re) > 5 and re.std() > 0 else 0.0
    return {
        "final": final,
        "total_pct": total * 100,
        "ann_pct": ann * 100,
        "max_dd_pct": dd,
        "sharpe": sharpe,
        "n": len(res.trades),
        "win_pct": (len(wins) / len(rets) * 100) if rets else 0,
        "avg_pct": (np.mean(rets) * 100) if rets else 0,
        "avg_win": (np.mean(wins) * 100) if wins else 0,
        "avg_loss": (np.mean(losses) * 100) if losses else 0,
        "avg_hold": np.mean([t.hold_days for t in res.trades]) if res.trades else 0,
        "pl_ratio": (abs(np.mean(wins) / np.mean(losses)) if wins and losses and np.mean(losses) != 0 else 0),
        "bh_pct": res.buyhold_ret * 100,
    }


def monthly_returns(res: Result, capital: float = CAPITAL) -> pd.Series:
    if not res.equity_dates:
        return pd.Series(dtype=float)
    s = pd.Series(res.equity, index=pd.to_datetime(res.equity_dates))
    m = s.resample("ME").last()
    # 补上月初
    m_ret = m.pct_change()
    # 第一个月相对本金
    if len(m) >= 1:
        m_ret.iloc[0] = m.iloc[0] / capital - 1
    return m_ret


def main():
    print("=" * 78)
    print(f"  {NAME} ({CODE}) 单票回测  |  起点 {START}  |  本金 {CAPITAL:,.0f}")
    print("  规则: 信号日收盘确认 → 次日开盘成交 | 全仓进出 | 100股整手")
    print(f"  成本: 买侧{BUY_COST*100:.2f}%  卖侧{SELL_COST*100:.2f}%  止损-12%  最长持仓40日")
    print("=" * 78)

    df = load_kline(CODE)
    df = add_indicators(df)
    end = str(df["date"].iloc[-1].date())
    print(f"  数据截止: {end}  回测交易日: {((df['date']>=START)&(df['date']<=end)).sum()}")

    strategies = [
        ("布林带回归", "bb"),
        ("BIAS分位回归", "bias"),
        ("60日箱体", "range"),
        ("趋势回踩MA20", "trend_pb"),
        ("混合低吸(趋势过滤)", "hybrid"),
    ]

    results = []
    for name, mode in strategies:
        res = run_strategy(df, name, START, end, mode=mode)
        results.append(res)

    # 汇总表
    print()
    print("-" * 78)
    print("  汇总对比")
    print("-" * 78)
    hdr = (
        f"  {'策略':<18} {'期末资金':>10} {'总收益':>8} {'年化':>7} {'最大回撤':>8} "
        f"{'夏普':>6} {'交易':>4} {'胜率':>6} {'笔均':>7} {'均持仓':>6} {'死拿':>8}"
    )
    print(hdr)
    print("  " + "-" * 74)
    for res in results:
        m = metrics(res)
        print(
            f"  {res.name:<18} {m['final']:>10,.0f} {m['total_pct']:>+7.1f}% {m['ann_pct']:>+6.1f}% "
            f"{m['max_dd_pct']:>7.1f}% {m['sharpe']:>6.2f} {m['n']:>4} {m['win_pct']:>5.1f}% "
            f"{m['avg_pct']:>+6.2f}% {m['avg_hold']:>5.1f}日 {m['bh_pct']:>+7.1f}%"
        )

    # 死拿对照行
    bh = results[0].buyhold_ret * 100
    print(f"  {'【死拿对照】':<18} {CAPITAL*(1+results[0].buyhold_ret):>10,.0f} {bh:>+7.1f}%")

    # 各策略明细
    for res in results:
        m = metrics(res)
        print()
        print("=" * 78)
        print(f"  {res.name}  |  收益 {m['total_pct']:+.1f}%  回撤 {m['max_dd_pct']:.1f}%  "
              f"胜率 {m['win_pct']:.0f}%  盈亏比 {m['pl_ratio']:.2f}")
        print("=" * 78)
        if not res.trades:
            print("  (无成交)")
            continue
        print(f"  {'买入日':<12} {'买价':>7} {'卖出日':<12} {'卖价':>7} {'股数':>6} "
              f"{'收益':>8} {'盈亏额':>10} {'持仓':>4}  原因")
        print("  " + "-" * 74)
        for t in res.trades:
            print(
                f"  {t.buy_date:<12} {t.buy_px:>7.2f} {t.sell_date:<12} {t.sell_px:>7.2f} "
                f"{t.shares:>6} {t.ret*100:>+7.2f}% {t.pnl:>+10,.0f} {t.hold_days:>3}日  "
                f"{t.reason_buy}→{t.reason_sell}"
            )
        # 月度
        mr = monthly_returns(res)
        if len(mr):
            print()
            print("  月度收益:")
            parts = []
            for dt, v in mr.items():
                if pd.isna(v):
                    continue
                parts.append(f"{dt.strftime('%Y-%m')}:{v*100:+.1f}%")
            # 每行4个
            for i in range(0, len(parts), 4):
                print("    " + "  ".join(parts[i : i + 4]))

    # 价格路径摘要
    d = df[df["date"] >= START]
    print()
    print("=" * 78)
    print("  价格路径摘要")
    print("=" * 78)
    print(f"  起点收盘 {d['close'].iloc[0]:.2f}  →  终点收盘 {d['close'].iloc[-1]:.2f}  "
          f"区间最高 {d['high'].max():.2f}  最低 {d['low'].min():.2f}")
    print(f"  收盘涨跌 {d['close'].iloc[-1]/d['close'].iloc[0]-1:+.1%}  "
          f"(死拿含成本约 {bh:+.1f}%)")

    # 推荐
    best = max(results, key=lambda r: metrics(r)["total_pct"])
    bm = metrics(best)
    print()
    print("=" * 78)
    print("  结论")
    print("=" * 78)
    print(f"  · 2025至今死拿约 {bh:+.1f}%（周期股大牛），任何全仓差价都很难跑赢。")
    print(f"  · 差价里收益最好: 【{best.name}】 {bm['total_pct']:+.1f}% / 回撤 {bm['max_dd_pct']:.1f}% / {bm['n']}笔")
    print(f"  · 若目标是「赚差价控回撤」而非「博最大收益」，看回撤与夏普，不必只看总收益。")
    print(f"  · 2026 高波动段多数策略会回吐，止损与趋势过滤必要。")
    print()


if __name__ == "__main__":
    main()
