# -*- coding: utf-8 -*-
"""紫金矿业单票性格画像 + 高抛低吸差价规则回测（研究用，非生产策略）"""
from __future__ import annotations

import math
import os
import sqlite3
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np
import pandas as pd

DB = os.path.join(os.path.dirname(os.path.dirname(__file__)), "a_stock.db")
CODE = "sh.601899"
NAME = "紫金矿业"

# 成本：佣金万2.5*2 + 印花税万5 + 滑点千1*2 ≈ 0.25% 往返粗估，单边各记 0.15%
BUY_COST = 0.0015
SELL_COST = 0.0015 + 0.0005  # 卖含印花税


def load_kline(code: str) -> pd.DataFrame:
    conn = sqlite3.connect(DB)
    df = pd.read_sql_query(
        """
        SELECT date, open, high, low, close, volume, amount, turnover, pct_change
        FROM kline_daily
        WHERE code = ?
        ORDER BY date
        """,
        conn,
        params=(code,),
    )
    conn.close()
    for c in ["open", "high", "low", "close", "volume", "amount", "turnover", "pct_change"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["date"] = pd.to_datetime(df["date"])
    return df.dropna(subset=["close"]).reset_index(drop=True)


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    c = df["close"]
    for w in (5, 10, 20, 60, 120):
        df[f"ma{w}"] = c.rolling(w).mean()
    df["ret1"] = c.pct_change()
    df["ret5"] = c.pct_change(5)
    df["ret20"] = c.pct_change(20)
    df["ret60"] = c.pct_change(60)
    df["vol20"] = df["ret1"].rolling(20).std() * math.sqrt(252)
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
    df["atr_pct"] = df["atr14"] / c * 100
    # 布林
    df["bb_mid"] = c.rolling(20).mean()
    df["bb_std"] = c.rolling(20).std()
    df["bb_up"] = df["bb_mid"] + 2 * df["bb_std"]
    df["bb_dn"] = df["bb_mid"] - 2 * df["bb_std"]
    df["bb_pct"] = (c - df["bb_dn"]) / (df["bb_up"] - df["bb_dn"])
    # BIAS
    df["bias20"] = (c / df["ma20"] - 1) * 100
    df["bias60"] = (c / df["ma60"] - 1) * 100
    # RSI14
    delta = c.diff()
    up = delta.clip(lower=0).rolling(14).mean()
    down = (-delta.clip(upper=0)).rolling(14).mean()
    rs = up / down.replace(0, np.nan)
    df["rsi14"] = 100 - 100 / (1 + rs)
    # 趋势：价格相对MA60位置 + ADX 简化用 |MA20-MA60|/MA60
    df["trend_strength"] = (df["ma20"] - df["ma60"]).abs() / df["ma60"] * 100
    df["above_ma60"] = (c > df["ma60"]).astype(int)
    # 滚动高低点（箱体）
    df["hh60"] = df["high"].rolling(60).max()
    df["ll60"] = df["low"].rolling(60).min()
    df["range_pos60"] = (c - df["ll60"]) / (df["hh60"] - df["ll60"])
    return df


def regime_stats(df: pd.DataFrame, start: str) -> dict:
    d = df[df["date"] >= start].copy()
    if len(d) < 60:
        return {}
    c0, c1 = d["close"].iloc[0], d["close"].iloc[-1]
    total_ret = c1 / c0 - 1
    days = (d["date"].iloc[-1] - d["date"].iloc[0]).days
    ann = (1 + total_ret) ** (365.25 / max(days, 1)) - 1 if days > 0 else np.nan
    dd = (d["close"] / d["close"].cummax() - 1).min()
    # 均值回归倾向：1日收益与过去5日收益相关（负=反转）
    rev5 = d["ret1"].corr(d["ret5"].shift(1))
    # 趋势占比：收盘在MA60上方天数
    trend_up_pct = d["above_ma60"].mean() * 100
    # 箱体友好：range 中位振幅相对趋势
    daily_amp = ((d["high"] - d["low"]) / d["close"]).mean() * 100
    # 触及布林上下轨后5日收益
    touch_dn = d[d["close"] <= d["bb_dn"]]
    touch_up = d[d["close"] >= d["bb_up"]]
    fwd5 = d["close"].shift(-5) / d["close"] - 1
    mr_dn = fwd5.loc[touch_dn.index].mean() * 100 if len(touch_dn) else np.nan
    mr_up = fwd5.loc[touch_up.index].mean() * 100 if len(touch_up) else np.nan
    return {
        "start": str(d["date"].iloc[0].date()),
        "end": str(d["date"].iloc[-1].date()),
        "n": len(d),
        "price0": c0,
        "price1": c1,
        "total_ret_pct": total_ret * 100,
        "ann_ret_pct": ann * 100 if ann == ann else np.nan,
        "max_dd_pct": dd * 100,
        "vol20_med_pct": d["vol20"].median() * 100,
        "atr_pct_med": d["atr_pct"].median(),
        "daily_amp_pct": daily_amp,
        "rev5_corr": rev5,
        "trend_up_pct": trend_up_pct,
        "bias20_med": d["bias20"].median(),
        "bias20_p10": d["bias20"].quantile(0.10),
        "bias20_p90": d["bias20"].quantile(0.90),
        "bb_touch_dn_n": len(touch_dn),
        "bb_touch_up_n": len(touch_up),
        "fwd5_after_bb_dn_pct": mr_dn,
        "fwd5_after_bb_up_pct": mr_up,
        "rsi_med": d["rsi14"].median(),
    }


@dataclass
class Trade:
    buy_date: str
    buy_px: float
    sell_date: str
    sell_px: float
    reason: str
    hold_days: int

    @property
    def ret(self) -> float:
        return (self.sell_px * (1 - SELL_COST)) / (self.buy_px * (1 + BUY_COST)) - 1


def backtest_rules(
    df: pd.DataFrame,
    start: str,
    end: Optional[str] = None,
    mode: str = "bb",
) -> Tuple[List[Trade], dict]:
    """
    全仓进出、T+1：信号日收盘确认，次日开盘成交。
    mode:
      bb  - 收盘触及/跌破下轨买入；触及/突破上轨卖出；另止损-12%
      bias - BIAS20 < p10 买；> p90 卖
      range - range_pos60 < 0.2 买；> 0.8 卖
      trend_pullback - 仅 MA20>MA60 时，回调到 MA20 附近买；BIAS20>8 或破 MA60 卖
    """
    d = df[df["date"] >= start].copy()
    if end:
        d = d[d["date"] <= end]
    d = d.reset_index(drop=True)
    # 用全样本分位（到 start 之前）定 threshold，减少前视
    hist = df[df["date"] < start]
    if len(hist) < 120:
        hist = df.iloc[: max(120, len(df) // 5)]
    p10 = hist["bias20"].quantile(0.10)
    p90 = hist["bias20"].quantile(0.90)

    trades: List[Trade] = []
    pos = None  # (entry_i, entry_px, reason_buy)
    pending_buy = None  # (signal_i, reason)
    pending_sell = None  # reason

    for i in range(1, len(d)):
        row, prev = d.iloc[i], d.iloc[i - 1]
        # 执行挂单（次日开盘）
        if pending_buy is not None and pos is None:
            px = float(row["open"])
            if px > 0 and not math.isnan(px):
                pos = (i, px, pending_buy[1])
            pending_buy = None
        if pending_sell is not None and pos is not None:
            # T+1: 至少持有到次日
            if i > pos[0]:
                px = float(row["open"])
                entry_i, entry_px, _ = pos
                trades.append(
                    Trade(
                        buy_date=str(d.iloc[entry_i]["date"].date()),
                        buy_px=entry_px,
                        sell_date=str(row["date"].date()),
                        sell_px=px,
                        reason=pending_sell,
                        hold_days=i - entry_i,
                    )
                )
                pos = None
            pending_sell = None

        # 信号用当日收盘（prev 完整 bar 已走完；这里用 row 收盘在日终产生信号）
        # 为避免同 bar 买卖，信号在 bar 结束后生成，下根执行 → 用 row 指标
        if any(math.isnan(float(row[k])) for k in ["bb_dn", "bb_up", "bias20", "ma20", "ma60", "range_pos60"]):
            continue

        close = float(row["close"])
        # 止损检查（持仓中，收盘跌破 -12% 则次日开盘卖）
        if pos is not None and pending_sell is None:
            entry_px = pos[1]
            if close / entry_px - 1 <= -0.12:
                pending_sell = "止损-12%"
                continue

        if pos is None and pending_buy is None:
            buy = False
            reason = ""
            if mode == "bb":
                if close <= float(row["bb_dn"]):
                    buy, reason = True, "布林下轨"
            elif mode == "bias":
                if float(row["bias20"]) <= p10:
                    buy, reason = True, f"BIAS20<={p10:.1f}"
            elif mode == "range":
                if float(row["range_pos60"]) <= 0.20:
                    buy, reason = True, "60日箱体下20%"
            elif mode == "trend_pullback":
                if float(row["ma20"]) > float(row["ma60"]) and close <= float(row["ma20"]) * 1.01:
                    if float(row["bias20"]) > -8:  # 别接自由落体
                        buy, reason = True, "趋势回调MA20"
            if buy:
                pending_buy = (i, reason)
        elif pos is not None and pending_sell is None:
            sell = False
            reason = ""
            if mode == "bb":
                if close >= float(row["bb_up"]):
                    sell, reason = True, "布林上轨"
            elif mode == "bias":
                if float(row["bias20"]) >= p90:
                    sell, reason = True, f"BIAS20>={p90:.1f}"
            elif mode == "range":
                if float(row["range_pos60"]) >= 0.80:
                    sell, reason = True, "60日箱体上20%"
            elif mode == "trend_pullback":
                if float(row["bias20"]) >= 8:
                    sell, reason = True, "BIAS过热"
                elif close < float(row["ma60"]):
                    sell, reason = True, "破MA60"
            # 超时：持仓超过 40 交易日强制平
            if not sell and i - pos[0] >= 40:
                sell, reason = True, "持仓超40日"
            if sell:
                pending_sell = reason

    # 期末强平
    if pos is not None:
        entry_i, entry_px, _ = pos
        last = d.iloc[-1]
        trades.append(
            Trade(
                buy_date=str(d.iloc[entry_i]["date"].date()),
                buy_px=entry_px,
                sell_date=str(last["date"].date()),
                sell_px=float(last["close"]),
                reason="期末强平",
                hold_days=len(d) - 1 - entry_i,
            )
        )

    rets = [t.ret for t in trades]
    if not rets:
        summary = {
            "mode": mode,
            "n_trades": 0,
            "total_ret_pct": 0.0,
            "win_rate": 0.0,
            "avg_ret_pct": 0.0,
            "avg_hold": 0.0,
            "max_dd_pct": 0.0,
            "buyhold_pct": float(d["close"].iloc[-1] / d["close"].iloc[0] - 1) * 100,
        }
        return trades, summary

    # 复利净值
    equity = [1.0]
    for r in rets:
        equity.append(equity[-1] * (1 + r))
    # 简化回撤：按交易后净值
    eq = np.array(equity)
    dd = (eq / np.maximum.accumulate(eq) - 1).min() * 100
    wins = sum(1 for r in rets if r > 0)
    summary = {
        "mode": mode,
        "n_trades": len(trades),
        "total_ret_pct": (eq[-1] - 1) * 100,
        "win_rate": wins / len(rets) * 100,
        "avg_ret_pct": np.mean(rets) * 100,
        "avg_hold": np.mean([t.hold_days for t in trades]),
        "max_dd_pct": dd,
        "buyhold_pct": float(d["close"].iloc[-1] / d["close"].iloc[0] - 1) * 100,
        "p10_bias": p10,
        "p90_bias": p90,
    }
    return trades, summary


def recent_levels(df: pd.DataFrame) -> dict:
    d = df.dropna(subset=["ma20", "ma60", "bb_up", "bb_dn"]).iloc[-1]
    last20 = df.tail(20)
    last60 = df.tail(60)
    return {
        "date": str(d["date"].date()),
        "close": float(d["close"]),
        "ma5": float(d["ma5"]),
        "ma20": float(d["ma20"]),
        "ma60": float(d["ma60"]),
        "bb_up": float(d["bb_up"]),
        "bb_dn": float(d["bb_dn"]),
        "bias20": float(d["bias20"]),
        "bias60": float(d["bias60"]),
        "rsi14": float(d["rsi14"]),
        "atr_pct": float(d["atr_pct"]),
        "range_pos60": float(d["range_pos60"]),
        "hh60": float(d["hh60"]),
        "ll60": float(d["ll60"]),
        "ret5_pct": float(d["ret5"] * 100) if pd.notna(d["ret5"]) else np.nan,
        "ret20_pct": float(d["ret20"] * 100) if pd.notna(d["ret20"]) else np.nan,
        "ret60_pct": float(d["ret60"] * 100) if pd.notna(d["ret60"]) else np.nan,
        "high20": float(last20["high"].max()),
        "low20": float(last20["low"].min()),
        "high60": float(last60["high"].max()),
        "low60": float(last60["low"].min()),
        "vol_ratio": float(d["volume"] / df["volume"].tail(5).mean()) if df["volume"].tail(5).mean() else np.nan,
    }


def print_section(title: str):
    print()
    print("=" * 72)
    print(f"  {title}")
    print("=" * 72)


def main():
    print_section(f"{NAME} ({CODE}) 单票研究")
    df = load_kline(CODE)
    print(f"  数据: {df['date'].iloc[0].date()} ~ {df['date'].iloc[-1].date()}  共 {len(df)} 根日K")
    df = add_indicators(df)

    # 性格画像多窗口
    print_section("一、性格画像（多窗口）")
    for start in ["2020-01-02", "2023-01-03", "2025-01-02", "2026-01-02"]:
        s = regime_stats(df, start)
        if not s:
            continue
        print(f"\n  [{s['start']} ~ {s['end']}]  n={s['n']}")
        print(
            f"    涨跌: {s['total_ret_pct']:+.1f}%  年化约 {s['ann_ret_pct']:+.1f}%  最大回撤 {s['max_dd_pct']:.1f}%"
        )
        print(
            f"    波动(年化中位): {s['vol20_med_pct']:.1f}%  日均振幅: {s['daily_amp_pct']:.2f}%  ATR%: {s['atr_pct_med']:.2f}%"
        )
        print(
            f"    站上MA60天数: {s['trend_up_pct']:.0f}%  反转相关(ret1 vs 前5日): {s['rev5_corr']:+.3f}"
        )
        print(
            f"    BIAS20 中位/10分位/90分位: {s['bias20_med']:+.1f}% / {s['bias20_p10']:+.1f}% / {s['bias20_p90']:+.1f}%"
        )
        print(
            f"    触布林下轨后5日均收益: {s['fwd5_after_bb_dn_pct']:+.2f}% (n={s['bb_touch_dn_n']})  "
            f"上轨后: {s['fwd5_after_bb_up_pct']:+.2f}% (n={s['bb_touch_up_n']})"
        )

    # 当前位置
    print_section("二、当前位置（最新收盘）")
    lv = recent_levels(df)
    print(f"  日期 {lv['date']}  收盘 {lv['close']:.2f}")
    print(
        f"  MA5 {lv['ma5']:.2f}  MA20 {lv['ma20']:.2f}  MA60 {lv['ma60']:.2f}"
    )
    print(
        f"  布林 上{lv['bb_up']:.2f} / 下{lv['bb_dn']:.2f}  "
        f"BIAS20 {lv['bias20']:+.1f}%  BIAS60 {lv['bias60']:+.1f}%  RSI {lv['rsi14']:.1f}"
    )
    print(
        f"  60日箱体 {lv['ll60']:.2f} ~ {lv['hh60']:.2f}  位置 {lv['range_pos60']*100:.0f}%  "
        f"(0%=下沿 100%=上沿)"
    )
    print(
        f"  近5/20/60日涨跌: {lv['ret5_pct']:+.1f}% / {lv['ret20_pct']:+.1f}% / {lv['ret60_pct']:+.1f}%"
    )
    # 位置解读
    if lv["range_pos60"] <= 0.25:
        pos_txt = "靠近60日下沿，偏「低位区」"
    elif lv["range_pos60"] >= 0.75:
        pos_txt = "靠近60日上沿，偏「高位区」"
    else:
        pos_txt = "在60日箱体中部"
    if lv["close"] > lv["ma60"] and lv["ma20"] > lv["ma60"]:
        trend_txt = "中期趋势偏多（价与MA20在MA60上方）"
    elif lv["close"] < lv["ma60"] and lv["ma20"] < lv["ma60"]:
        trend_txt = "中期趋势偏空"
    else:
        trend_txt = "中期趋势纠缠/转换中"
    print(f"  解读: {pos_txt}；{trend_txt}")

    # 规则回测
    print_section("三、差价规则回测（信号收盘→次日开盘，含成本，全仓进出）")
    modes = [
        ("bb", "布林带回归（下轨买/上轨卖）"),
        ("bias", "BIAS20 分位回归（历史10%/90%）"),
        ("range", "60日箱体（下20%买/上20%卖）"),
        ("trend_pullback", "趋势回调（MA20>MA60时接回撤）"),
    ]
    periods = [
        ("2023-01-03", "2026-07-23", "2023至今"),
        ("2025-01-02", "2026-07-23", "2025至今"),
        ("2026-01-02", "2026-07-23", "2026至今"),
    ]
    all_best_trades = None
    for start, end, label in periods:
        print(f"\n  —— {label} ({start} ~ {end}) ——")
        print(
            f"  {'规则':<28} {'交易':>4} {'策略收益':>9} {'胜率':>7} {'笔均':>8} {'均持仓':>6} {'回撤':>8} {'死拿':>9}"
        )
        for mode, name in modes:
            trades, sm = backtest_rules(df, start, end, mode=mode)
            print(
                f"  {name:<28} {sm['n_trades']:>4} {sm['total_ret_pct']:>+8.1f}% "
                f"{sm['win_rate']:>6.1f}% {sm['avg_ret_pct']:>+7.2f}% "
                f"{sm['avg_hold']:>5.1f}日 {sm['max_dd_pct']:>7.1f}% {sm['buyhold_pct']:>+8.1f}%"
            )
            if label == "2025至今" and mode == "bb":
                all_best_trades = trades

    # 列出近年布林交易
    print_section("四、示例成交明细：布林回归 2025至今")
    if all_best_trades:
        for t in all_best_trades[-12:]:
            print(
                f"  {t.buy_date} 买 {t.buy_px:.2f} → {t.sell_date} 卖 {t.sell_px:.2f}  "
                f"{t.ret*100:+.2f}%  {t.hold_days}日  {t.reason}"
            )
        if len(all_best_trades) > 12:
            print(f"  ... 共 {len(all_best_trades)} 笔")
    else:
        print("  无成交")

    # 操作建议框架（非投资建议）
    print_section("五、可操作框架（研究结论，非投资建议）")
    print(
        """
  紫金矿业是「有色/黄金+铜」周期龙头，长期趋势由金属价格与风险偏好驱动，
  不是典型的窄幅箱体股。差价策略要分层：

  1) 大趋势过滤（先看该不该做差价）
     - 收盘 > MA60 且 MA20 > MA60：只做「回调低吸」，不做裸空高抛后空仓太久
     - 收盘 < MA60 且 MA20 < MA60：趋势偏空，高抛低吸容易变成「接下落刀子」
     - MA20 与 MA60 缠绕：才更适合纯箱体高抛低吸

  2) 低吸区（同时满足越多越好）
     - 靠近 60 日箱体下 20%~30%，或触及布林下轨
     - BIAS20 进入历史偏低区（约低于 -5%~-8%，以滚动分位为准）
     - RSI14 回落到 40 附近或以下
     - 跌幅收窄、缩量更佳（避免单日暴跌追接）

  3) 高抛区
     - 触及布林上轨 / 60 日箱体上 20%
     - BIAS20 进入历史偏高区（约 +6%~+10%+）
     - 或单笔浮盈达 1.0~1.5 个 ATR 波段后减仓

  4) 风控
     - 硬止损：-8%~-12% 或跌破前低/MA60（趋势单）
     - T+1 + 印花税：单笔预期波段至少覆盖 ~0.3%~0.4% 成本，目标 3%~8% 更现实
     - 仓位：单票研究可 30%~50% 波段仓，留子弹加/减

  5) 和「死拿」的比较
     - 若策略收益长期跑不赢死拿且回撤也不更优，说明这只股更适合趋势持有
       而非频繁差价——研究回测会直接告诉你。
"""
    )
    print("研究完成。")


if __name__ == "__main__":
    main()
