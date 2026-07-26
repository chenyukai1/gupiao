# -*- coding: utf-8 -*-
"""
紫金优化策略回测（2025起）：重点「涨的时候能拿住」

核心改动 vs 旧版纯差价：
1. 上涨趋势中不再因布林上轨 / BIAS 过热而清仓
2. 卖出改为：趋势破位 + 高点回撤移动止盈 + 硬止损
3. 可选底仓模式：趋势内只减波段仓、保留核心仓
"""
from __future__ import annotations

import math
import os
import sqlite3
from dataclasses import dataclass, field
from typing import List, Optional

import numpy as np
import pandas as pd

DB = os.path.join(os.path.dirname(os.path.dirname(__file__)), "a_stock.db")
CODE = "sh.601899"
NAME = "紫金矿业"
START = "2025-01-02"
CAPITAL = 100_000.0
BUY_COST = 0.0015
SELL_COST = 0.0020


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
    h, l = df["high"], df["low"]
    for w in (5, 10, 20, 60, 120):
        df[f"ma{w}"] = c.rolling(w).mean()
    df["bb_mid"] = c.rolling(20).mean()
    df["bb_std"] = c.rolling(20).std()
    df["bb_up"] = df["bb_mid"] + 2 * df["bb_std"]
    df["bb_dn"] = df["bb_mid"] - 2 * df["bb_std"]
    df["bias20"] = (c / df["ma20"] - 1) * 100
    df["bias60"] = (c / df["ma60"] - 1) * 100
    tr = pd.concat(
        [h - l, (h - c.shift(1)).abs(), (l - c.shift(1)).abs()],
        axis=1,
    ).max(axis=1)
    df["atr14"] = tr.rolling(14).mean()
    df["hh60"] = h.rolling(60).max()
    df["ll60"] = l.rolling(60).min()
    df["range_pos60"] = (c - df["ll60"]) / (df["hh60"] - df["ll60"])
    # 动量
    df["mom20"] = c.pct_change(20)
    df["mom60"] = c.pct_change(60)
    # 趋势状态
    df["uptrend"] = (c > df["ma60"]) & (df["ma20"] > df["ma60"])
    df["downtrend"] = (c < df["ma60"]) & (df["ma20"] < df["ma60"])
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
        return self.sell_px * self.shares * (1 - SELL_COST) - self.buy_px * self.shares * (1 + BUY_COST)


@dataclass
class Result:
    name: str
    trades: List[Trade] = field(default_factory=list)
    equity_dates: List[str] = field(default_factory=list)
    equity: List[float] = field(default_factory=list)
    final_cash: float = 0.0
    buyhold_ret: float = 0.0
    note: str = ""


def _lot_shares(cash: float, price: float) -> int:
    if price <= 0:
        return 0
    return max(int(cash / (price * (1 + BUY_COST)) / 100) * 100, 0)


def _buyhold_ret(d: pd.DataFrame, capital: float) -> float:
    o0 = float(d["open"].iloc[0])
    sh = _lot_shares(capital, o0)
    cash = capital - o0 * sh * (1 + BUY_COST)
    final = cash + float(d["close"].iloc[-1]) * sh * (1 - SELL_COST)
    return final / capital - 1


# ─────────────────────────────────────────────────────────────
# 策略实现：统一用「仓位对象」支持部分卖出 / 移动止盈
# ─────────────────────────────────────────────────────────────

def run_engine(
    df: pd.DataFrame,
    name: str,
    start: str,
    end: str,
    capital: float,
    note: str,
    on_bar_signal,
) -> Result:
    """
    on_bar_signal(i, row, state) -> 可修改 state:
      state keys:
        cash, pos(None|{entry_i, entry_px, shares, reason_buy, peak, ...}),
        pending_buy(None|reason|/dict), pending_sell(None|reason|dict),
        trades, d
    pending 在下一根 bar 开盘执行。
    """
    full = df
    d = full[(full["date"] >= start) & (full["date"] <= end)].reset_index(drop=True)

    state = {
        "cash": capital,
        "pos": None,
        "pending_buy": None,
        "pending_sell": None,
        "trades": [],
        "d": d,
        "capital": capital,
    }
    eq_dates, eq_vals = [], []

    def mark(i):
        row = d.iloc[i]
        nav = state["cash"]
        if state["pos"] is not None:
            nav += state["pos"]["shares"] * float(row["close"])
        eq_dates.append(str(row["date"].date()))
        eq_vals.append(nav)

    for i in range(len(d)):
        row = d.iloc[i]
        o = float(row["open"])
        c = float(row["close"])
        hi = float(row["high"])

        # ── 开盘执行挂单 ──
        pb = state["pending_buy"]
        if pb is not None and state["pos"] is None:
            reason = pb if isinstance(pb, str) else pb.get("reason", "买")
            frac = 1.0 if isinstance(pb, str) else float(pb.get("frac", 1.0))
            budget = state["cash"] * frac
            sh = _lot_shares(budget, o)
            if sh >= 100:
                cost = o * sh * (1 + BUY_COST)
                state["cash"] -= cost
                state["pos"] = {
                    "entry_i": i,
                    "entry_px": o,
                    "shares": sh,
                    "reason_buy": reason,
                    "peak": hi,
                    "extra": {} if isinstance(pb, str) else dict(pb.get("extra", {})),
                }
            state["pending_buy"] = None

        ps = state["pending_sell"]
        if ps is not None and state["pos"] is not None and i > state["pos"]["entry_i"]:
            reason = ps if isinstance(ps, str) else ps.get("reason", "卖")
            frac = 1.0 if isinstance(ps, str) else float(ps.get("frac", 1.0))
            pos = state["pos"]
            sell_sh = int(pos["shares"] * frac / 100) * 100
            if sell_sh < 100 and frac >= 0.99:
                sell_sh = pos["shares"]
            sell_sh = min(sell_sh, pos["shares"])
            if sell_sh >= 100:
                state["cash"] += o * sell_sh * (1 - SELL_COST)
                # 按比例分摊成本价记一笔
                state["trades"].append(
                    Trade(
                        buy_date=str(d.iloc[pos["entry_i"]]["date"].date()),
                        buy_px=pos["entry_px"],
                        sell_date=str(row["date"].date()),
                        sell_px=o,
                        shares=sell_sh,
                        reason_buy=pos["reason_buy"],
                        reason_sell=reason,
                        hold_days=i - pos["entry_i"],
                    )
                )
                pos["shares"] -= sell_sh
                if pos["shares"] < 100:
                    state["pos"] = None
            state["pending_sell"] = None

        # 持仓更新峰值
        if state["pos"] is not None:
            state["pos"]["peak"] = max(state["pos"]["peak"], hi)

        # 策略信号
        on_bar_signal(i, row, state)
        mark(i)

    # 期末强平
    if state["pos"] is not None:
        last = d.iloc[-1]
        px = float(last["close"])
        pos = state["pos"]
        state["cash"] += px * pos["shares"] * (1 - SELL_COST)
        state["trades"].append(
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
        state["pos"] = None
        if eq_vals:
            eq_vals[-1] = state["cash"]

    return Result(
        name=name,
        trades=state["trades"],
        equity_dates=eq_dates,
        equity=eq_vals,
        final_cash=state["cash"],
        buyhold_ret=_buyhold_ret(d, capital),
        note=note,
    )


def signal_old_bb(i, row, state):
    """旧版对照：布林下买上卖"""
    if any(pd.isna(row[k]) for k in ["bb_dn", "bb_up", "ma60"]):
        return
    c = float(row["close"])
    pos = state["pos"]
    if pos is not None and state["pending_sell"] is None:
        if c / pos["entry_px"] - 1 <= -0.12:
            state["pending_sell"] = "止损-12%"
            return
        if i - pos["entry_i"] >= 40:
            state["pending_sell"] = "持仓超40日"
            return
        if c >= float(row["bb_up"]):
            state["pending_sell"] = "布林上轨"
            return
    if pos is None and state["pending_buy"] is None:
        if c <= float(row["bb_dn"]):
            state["pending_buy"] = "布林下轨"


def signal_trend_hold(i, row, state):
    """
    优化A: 趋势持有 + 移动止盈
    买: 多头中回踩 MA20 附近，或刚站上 MA60 确认
    卖: 仅 ①收盘跌破MA60 ②高点回撤≥18% ③硬止损-12%
    不在上轨/超买卖出 → 涨的时候拿住
    """
    need = ["ma20", "ma60", "bb_dn", "bias20", "atr14"]
    if any(pd.isna(row[k]) for k in need):
        return
    c = float(row["close"])
    ma20, ma60 = float(row["ma20"]), float(row["ma60"])
    atr = float(row["atr14"])
    pos = state["pos"]

    if pos is not None and state["pending_sell"] is None:
        peak = pos["peak"]
        dd_from_peak = c / peak - 1
        # 硬止损
        if c / pos["entry_px"] - 1 <= -0.12:
            state["pending_sell"] = "硬止损-12%"
            return
        # 趋势破位：收盘跌破 MA60（拿住主升的关键）
        if c < ma60:
            state["pending_sell"] = "跌破MA60"
            return
        # 移动止盈：只有从高点大幅回撤才走（给趋势空间）
        # 浮盈越大，止盈越松：浮盈>30%时用-20%，否则-15%
        profit = c / pos["entry_px"] - 1
        trail = -0.20 if profit >= 0.30 else (-0.18 if profit >= 0.10 else -0.15)
        if dd_from_peak <= trail:
            state["pending_sell"] = f"移动止盈{int(trail*100)}%"
            return
        return

    if pos is None and state["pending_buy"] is None:
        uptrend = c > ma60 and ma20 >= ma60 * 0.98
        # 回踩低吸：多头中价格回到 MA20 附近（±2%）或触及布林下轨
        pullback = c <= ma20 * 1.02 and c >= ma20 * 0.92
        deep = c <= float(row["bb_dn"]) * 1.01
        # 突破回踩确认：前弱后站上
        reclaim = c > ma60 and float(row["bias20"]) > -2 and float(row["bias20"]) < 8
        if uptrend and (pullback or deep):
            state["pending_buy"] = "趋势回踩"
        elif (not uptrend) and c > ma60 and ma20 > ma60 and reclaim:
            # 由空转多，首次站稳可进
            state["pending_buy"] = "趋势转多"


def signal_trail_atr(i, row, state):
    """
    优化B: ATR 海龟式持有
    买: 20日新高突破 或 多头回踩MA20
    卖: 收盘 < 峰值 - 3*ATR  或 跌破MA60
    """
    need = ["ma20", "ma60", "atr14", "hh60"]
    if any(pd.isna(row[k]) for k in need):
        return
    c = float(row["close"])
    ma20, ma60 = float(row["ma20"]), float(row["ma60"])
    atr = float(row["atr14"])
    pos = state["pos"]
    d = state["d"]

    if pos is not None and state["pending_sell"] is None:
        peak = pos["peak"]
        if c / pos["entry_px"] - 1 <= -0.12:
            state["pending_sell"] = "硬止损-12%"
            return
        if c < ma60:
            state["pending_sell"] = "跌破MA60"
            return
        # ATR 通道移动止损
        if atr > 0 and c < peak - 3.0 * atr:
            state["pending_sell"] = "ATR3倍回撤"
            return
        return

    if pos is None and state["pending_buy"] is None:
        # 近20日最高（不含当日更严谨，这里用 shift）
        if i >= 20:
            hh20 = float(d["high"].iloc[i - 20 : i].max())
        else:
            hh20 = float(row["hh60"])
        breakout = c >= hh20 * 0.995 and c > ma60
        pullback = c > ma60 and ma20 > ma60 and c <= ma20 * 1.02 and c >= ma20 * 0.93
        if breakout:
            state["pending_buy"] = "突破20日高"
        elif pullback:
            state["pending_buy"] = "多头回踩"


def signal_core_swing(i, row, state):
    """
    优化C: 底仓 + 波段仓（涨的时候底仓拿住）
    - 首次趋势信号用 60% 建底仓，只在跌破MA60 或 高点回撤-25% 清底仓
    - 另 40% 资金做波段：低吸高抛（布林/箱体），不影响底仓
    实现方式：用 pos.extra 区分 core_shares / swing 逻辑较复杂，
    简化为单一仓位但「分批卖」：
      超买时最多卖 40%（波段止盈），剩余 60% 底仓继续拿
      底仓只在跌破MA60 / 移动止盈-22% / 硬止损 清掉
    """
    need = ["ma20", "ma60", "bb_up", "bb_dn", "bias20", "range_pos60"]
    if any(pd.isna(row[k]) for k in need):
        return
    c = float(row["close"])
    ma20, ma60 = float(row["ma20"]), float(row["ma60"])
    pos = state["pos"]

    if pos is not None and state["pending_sell"] is None:
        peak = pos["peak"]
        profit = c / pos["entry_px"] - 1
        dd_from_peak = c / peak - 1
        swung = pos["extra"].get("swung", False)  # 本轮是否已做过波段减仓

        if c / pos["entry_px"] - 1 <= -0.12:
            state["pending_sell"] = {"reason": "硬止损-12%", "frac": 1.0}
            return
        if c < ma60:
            state["pending_sell"] = {"reason": "跌破MA60清仓", "frac": 1.0}
            return
        trail = -0.22 if profit >= 0.25 else -0.18
        if dd_from_peak <= trail:
            state["pending_sell"] = {"reason": f"移动止盈{int(trail*100)}%", "frac": 1.0}
            return
        # 波段减仓：仅一次，卖约 40%，底仓留下
        overheat = c >= float(row["bb_up"]) or float(row["bias20"]) >= 10 or float(row["range_pos60"]) >= 0.85
        if overheat and not swung and profit > 0.05 and pos["shares"] >= 200:
            state["pending_sell"] = {"reason": "波段减仓40%", "frac": 0.40}
            pos["extra"]["swung"] = True
            return
        return

    if pos is None and state["pending_buy"] is None:
        uptrend = c > ma60 and ma20 >= ma60 * 0.97
        pullback = c <= ma20 * 1.02 and float(row["bias20"]) < 3
        deep = c <= float(row["bb_dn"]) * 1.02 or float(row["range_pos60"]) <= 0.25
        if uptrend and (pullback or deep):
            state["pending_buy"] = "趋势低吸建仓"
        elif c > ma60 and ma20 > ma60 and float(row["bias20"]) < 5:
            # 允许趋势中首次入场（不必等深跌）
            if float(row["range_pos60"]) <= 0.55:
                state["pending_buy"] = "趋势中轴建仓"


def signal_pyramid_hold(i, row, state):
    """
    优化D: 趋势持有加强版
    - 买点更宽松：多头且 BIAS20 < 5 即可（不只等深回踩），避免踏空
    - 卖点更严：必须 跌破MA60 且 收盘 < MA20，或 高点回撤-20%
    - 去掉最长持仓限制，真正拿住主升
    """
    need = ["ma20", "ma60", "bias20", "bb_dn"]
    if any(pd.isna(row[k]) for k in need):
        return
    c = float(row["close"])
    ma20, ma60 = float(row["ma20"]), float(row["ma60"])
    pos = state["pos"]

    if pos is not None and state["pending_sell"] is None:
        peak = pos["peak"]
        profit = c / pos["entry_px"] - 1
        dd = c / peak - 1
        if c / pos["entry_px"] - 1 <= -0.10:
            state["pending_sell"] = "硬止损-10%"
            return
        # 双重破位才走，减少假突破洗出
        if c < ma60 and c < ma20:
            state["pending_sell"] = "破MA20+MA60"
            return
        # 大幅回撤移动止盈；浮盈大时更松
        if profit >= 0.50:
            trail = -0.25
        elif profit >= 0.25:
            trail = -0.20
        elif profit >= 0.10:
            trail = -0.16
        else:
            trail = -0.14
        if dd <= trail:
            state["pending_sell"] = f"移动止盈{int(trail*100)}%"
            return
        return

    if pos is None and state["pending_buy"] is None:
        bull = c > ma60 and ma20 > ma60
        # 宽松入场：多头 + 未极度超买
        mild = float(row["bias20"]) < 6
        # 或深跌反抽站上 MA60
        reclaim = c > ma60 and float(row["bias20"]) > -8
        if bull and mild:
            state["pending_buy"] = "多头持有入场"
        elif (not bull) and reclaim and ma20 > ma60 * 0.99:
            state["pending_buy"] = "收复均线"


def metrics(res: Result, capital: float = CAPITAL) -> dict:
    eq = np.array(res.equity, dtype=float) if res.equity else np.array([capital])
    final = res.final_cash if res.final_cash else float(eq[-1])
    peak = np.maximum.accumulate(eq)
    dd = float((eq / peak - 1).min() * 100) if len(eq) else 0
    rets = [t.ret for t in res.trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    if len(res.equity_dates) >= 2:
        years = max(
            (pd.Timestamp(res.equity_dates[-1]) - pd.Timestamp(res.equity_dates[0])).days / 365.25,
            1 / 365,
        )
    else:
        years = 1.0
    total = final / capital - 1
    ann = (1 + total) ** (1 / years) - 1
    re = pd.Series(eq).pct_change().dropna()
    sharpe = float(re.mean() / re.std() * math.sqrt(252)) if len(re) > 5 and re.std() > 0 else 0.0
    # 持仓天数占比
    in_pos_days = 0
    if res.equity and res.trades:
        # 近似：equity 变化且非纯现金——用交易占用估算
        pass
    avg_hold = float(np.mean([t.hold_days for t in res.trades])) if res.trades else 0
    max_hold = max([t.hold_days for t in res.trades]) if res.trades else 0
    return {
        "final": final,
        "total_pct": total * 100,
        "ann_pct": ann * 100,
        "max_dd_pct": dd,
        "sharpe": sharpe,
        "n": len(res.trades),
        "win_pct": (len(wins) / len(rets) * 100) if rets else 0,
        "avg_pct": (float(np.mean(rets)) * 100) if rets else 0,
        "pl_ratio": (
            abs(float(np.mean(wins) / np.mean(losses)))
            if wins and losses and np.mean(losses) != 0
            else 0
        ),
        "avg_hold": avg_hold,
        "max_hold": max_hold,
        "bh_pct": res.buyhold_ret * 100,
        "capture": (total / res.buyhold_ret * 100) if res.buyhold_ret > 0.01 else 0,
    }


def monthly_returns(res: Result, capital: float = CAPITAL) -> pd.Series:
    if not res.equity_dates:
        return pd.Series(dtype=float)
    s = pd.Series(res.equity, index=pd.to_datetime(res.equity_dates))
    m = s.resample("ME").last()
    m_ret = m.pct_change()
    if len(m):
        m_ret.iloc[0] = m.iloc[0] / capital - 1
    return m_ret


def main():
    print("=" * 80)
    print(f"  {NAME} 优化策略回测 | {START} 起 | 本金 {CAPITAL:,.0f}")
    print("  目标: 涨的时候能拿住（趋势持有 / 移动止盈 / 底仓+波段）")
    print("=" * 80)

    df = load_kline(CODE)
    df = add_indicators(df)
    end = str(df["date"].iloc[-1].date())
    n_days = int(((df["date"] >= START) & (df["date"] <= end)).sum())
    print(f"  区间: {START} ~ {end}  ({n_days} 交易日)")

    specs = [
        ("旧版布林差价(对照)", signal_old_bb, "下轨买上轨卖，涨时易下车"),
        ("A-趋势持有+移动止盈", signal_trend_hold, "不因超买卖；破MA60/移动止盈才走"),
        ("B-ATR海龟持有", signal_trail_atr, "突破或回踩进；ATR3倍/破MA60出"),
        ("C-底仓60%+波段减仓", signal_core_swing, "超买只减40%，底仓拿趋势"),
        ("D-宽松入场+双重破位", signal_pyramid_hold, "多头即可进；MA20+MA60双破才清"),
    ]

    results = []
    for name, fn, note in specs:
        res = run_engine(df, name, START, end, CAPITAL, note, fn)
        results.append(res)

    print()
    print("-" * 80)
    print("  汇总（capture=策略收益/死拿收益，衡量「涨时拿住」程度）")
    print("-" * 80)
    print(
        f"  {'策略':<22} {'期末':>10} {'收益':>8} {'回撤':>8} {'夏普':>6} "
        f"{'交易':>4} {'胜率':>6} {'最长持仓':>8} {'捕获率':>7}"
    )
    print("  " + "-" * 76)
    for res in results:
        m = metrics(res)
        print(
            f"  {res.name:<22} {m['final']:>10,.0f} {m['total_pct']:>+7.1f}% "
            f"{m['max_dd_pct']:>7.1f}% {m['sharpe']:>6.2f} {m['n']:>4} "
            f"{m['win_pct']:>5.1f}% {m['max_hold']:>6.0f}日 {m['capture']:>6.0f}%"
        )
    bh = results[0].buyhold_ret * 100
    print(f"  {'【死拿】':<22} {CAPITAL*(1+results[0].buyhold_ret):>10,.0f} {bh:>+7.1f}%")

    for res in results:
        m = metrics(res)
        print()
        print("=" * 80)
        print(f"  {res.name}")
        print(f"  {res.note}")
        print(
            f"  收益 {m['total_pct']:+.1f}% | 回撤 {m['max_dd_pct']:.1f}% | "
            f"夏普 {m['sharpe']:.2f} | 捕获死拿 {m['capture']:.0f}% | "
            f"{m['n']}笔 胜率{m['win_pct']:.0f}% 均持{m['avg_hold']:.0f}日 最长{m['max_hold']:.0f}日"
        )
        print("=" * 80)
        if not res.trades:
            print("  (无成交)")
            continue
        print(
            f"  {'买入':<12} {'买价':>7} {'卖出':<12} {'卖价':>7} {'股数':>6} "
            f"{'收益':>8} {'盈亏':>10} {'天':>4}  路径"
        )
        print("  " + "-" * 76)
        for t in res.trades:
            print(
                f"  {t.buy_date:<12} {t.buy_px:>7.2f} {t.sell_date:<12} {t.sell_px:>7.2f} "
                f"{t.shares:>6} {t.ret*100:>+7.2f}% {t.pnl:>+10,.0f} {t.hold_days:>3}  "
                f"{t.reason_buy} → {t.reason_sell}"
            )
        mr = monthly_returns(res)
        if len(mr):
            print("  月度:", end=" ")
            parts = [
                f"{dt.strftime('%Y-%m')}:{v*100:+.1f}%"
                for dt, v in mr.items()
                if not pd.isna(v)
            ]
            print(" ".join(parts))

    # 选优
    ranked = sorted(results, key=lambda r: metrics(r)["total_pct"], reverse=True)
    best = ranked[0]
    # 综合：收益与回撤平衡分
    def score(r):
        m = metrics(r)
        # 收益 - 0.5*|回撤| + 小幅夏普
        return m["total_pct"] - 0.35 * abs(m["max_dd_pct"]) + 5 * m["sharpe"]

    balanced = max(results, key=score)
    print()
    print("=" * 80)
    print("  优化结论")
    print("=" * 80)
    print(f"  死拿基准: {bh:+.1f}%")
    print(
        f"  收益最高: {best.name} → {metrics(best)['total_pct']:+.1f}% "
        f"(捕获 {metrics(best)['capture']:.0f}%)"
    )
    print(
        f"  综合较好: {balanced.name} → {metrics(balanced)['total_pct']:+.1f}% "
        f"/ 回撤 {metrics(balanced)['max_dd_pct']:.1f}% / 夏普 {metrics(balanced)['sharpe']:.2f}"
    )
    print(
        f"  旧版布林: {metrics(results[0])['total_pct']:+.1f}% → 优化后提升 "
        f"{metrics(best)['total_pct'] - metrics(results[0])['total_pct']:+.1f} 个百分点"
    )
    print()
    print("  规则要点（拿住涨）：")
    print("  1. 去掉「触上轨/BIAS过热就清仓」")
    print("  2. 主升只用移动止盈或均线破位离场")
    print("  3. 可选底仓：超买只减波段仓，核心仓继续持有")
    print()


if __name__ == "__main__":
    main()
