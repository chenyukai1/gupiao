# -*- coding: utf-8 -*-
"""
P5 月度收益门槛检查。

用途:
  python -m ashare_quant p5-monthly-check --target 10

按当前 p5_settings.json + 影子盘账户参数运行 P5 事件驱动回测,
再把连续 NAV 拆成自然月收益, 检查每个月是否达到目标收益。
"""

import argparse
import sqlite3
from collections import OrderedDict
from statistics import mean

from ashare_quant.backtesting import classic as backtest
from ashare_quant.backtesting import p5 as p5bt
from ashare_quant.backtesting.classic import DataLoader, IndicatorEngine
from ashare_quant.portfolios import p5_shadow as sp
from ashare_quant.strategies import p5


def load_equal_weight_nav(start, end):
    conn = sqlite3.connect(backtest.DB_PATH)
    try:
        rows = conn.execute(
            "SELECT date, AVG(pct_change) FROM kline_daily "
            "WHERE date>=? AND date<=? GROUP BY date ORDER BY date",
            (start, end),
        ).fetchall()
    finally:
        conn.close()
    nav = 1.0
    out = {}
    for d, pct in rows:
        nav *= 1 + (pct or 0) / 100
        out[d] = nav
    return out


def monthly_returns(nav_history, initial_capital):
    months = OrderedDict()
    prev_nav = initial_capital
    for d, nav in nav_history:
        ym = d[:7]
        if ym not in months:
            months[ym] = {
                "start_date": d,
                "start_nav": prev_nav,
                "end_date": d,
                "end_nav": nav,
            }
        months[ym]["end_date"] = d
        months[ym]["end_nav"] = nav
        prev_nav = nav

    rows = []
    for ym, m in months.items():
        ret = (m["end_nav"] / m["start_nav"] - 1) * 100 if m["start_nav"] else 0
        rows.append((ym, ret, m))
    return rows


def main():
    parser = argparse.ArgumentParser(description="P5 月度收益门槛检查")
    parser.add_argument("--start", default="2024-01-02")
    parser.add_argument("--end", default=None)
    parser.add_argument("--target", type=float, default=10.0)
    args = parser.parse_args()

    end = args.end or p5bt.latest_trade_date()
    warmup = f"{int(args.start[:4]) - 1}-01-01"
    capital = sp.configured_capital()
    params = dict(p5.effective_params(), max_positions=sp.configured_max_positions())

    print("=" * 88)
    print("P5 月度收益门槛检查")
    print("=" * 88)
    print(f"区间: {args.start} ~ {end}")
    print(f"目标: 每月收益 >= {args.target:.2f}%")
    print(f"本金: {capital:.2f}  最大持仓: {params['max_positions']}")
    print(
        "参数: "
        f"position_fraction={params.get('position_fraction')} "
        f"market_exit={params.get('market_exit')} "
        f"market_ma_window={params.get('market_ma_window')} "
        f"rebalance_mode={params.get('rebalance_mode')}"
    )

    dl = DataLoader(backtest.DB_PATH, args.start, end, warmup)
    dl.load()
    ie = IndicatorEngine(dl)
    ie.precompute_all()

    market_ok = p5bt.load_market_filter(
        backtest.DB_PATH,
        ma_window=int(params.get("market_ma_window", 60) or 60),
    )
    eq_nav = load_equal_weight_nav(warmup, end)
    result = p5bt.P5Backtester(
        dl,
        ie,
        capital,
        params=params,
        use_stops=True,
        use_buy_trigger=True,
        market_ok=market_ok,
        eq_nav=eq_nav,
        label="monthly-goal",
    ).run()

    rows = monthly_returns(result["nav_history"], capital)
    failures = []
    print("\n月度收益:")
    for ym, ret, m in rows:
        ok = ret >= args.target
        if not ok:
            failures.append((ym, ret))
        print(
            f"{ym}: {ret:+7.2f}% {'OK' if ok else 'FAIL'} "
            f"({m['start_date']}->{m['end_date']} "
            f"{m['start_nav']:.2f}->{m['end_nav']:.2f})"
        )

    rets = [x[1] for x in rows]
    print("\n汇总:")
    print(f"月份数: {len(rows)}")
    print(f"最低月收益: {min(rets):+.2f}%")
    print(f"平均月收益: {mean(rets):+.2f}%")
    print(f"失败月份: {len(failures)}")
    print(f"全部达标: {not failures}")
    print(f"总收益: {result['metrics'].get('total_return'):+.2f}%")
    print(f"最大回撤: {result['metrics'].get('max_drawdown'):+.2f}%")
    print(f"交易笔数: {result['metrics'].get('trades')}")


if __name__ == "__main__":
    main()
