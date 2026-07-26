# -*- coding: utf-8 -*-
"""
ETF 轮动回测。

优先使用 etf_daily 真实 ETF 日线，无数据时使用 index_daily 指数代理。交易规则:
信号日收盘选出趋势向上且动量最强的 ETF 代理, 次日开盘买入;
每日收盘检查止损、回落止盈、跌破趋势, 次日开盘卖出。
"""

import argparse
import bisect
import sqlite3
from collections import OrderedDict

from ashare_quant.backtesting import classic as backtest
from ashare_quant.backtesting.p5 import calc_metrics
from ashare_quant.backtesting.classic import COMMISSION_RATE, MIN_COMMISSION, SLIPPAGE
from ashare_quant.strategies import etf


ETF_STAMP_TAX = 0.0


def latest_trade_date(db_path=backtest.DB_PATH):
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        try:
            latest = conn.execute("SELECT MAX(date) FROM etf_daily").fetchone()[0]
        except sqlite3.OperationalError:
            latest = None
        return latest or conn.execute("SELECT MAX(date) FROM index_daily").fetchone()[0]
    finally:
        conn.close()


def week_end_dates(dates, rebalance_weeks=1):
    weeks = OrderedDict()
    for d in dates:
        iso = __import__("datetime").datetime.strptime(d, "%Y-%m-%d").isocalendar()
        weeks[(iso[0], iso[1])] = d
    rw = max(1, int(rebalance_weeks or 1))
    if rw <= 1:
        return set(weeks.values())
    return {d for (_, w), d in weeks.items() if w % rw == 0}


def monthly_returns(nav_history, initial_capital):
    months = OrderedDict()
    prev_nav = initial_capital
    for d, nav in nav_history:
        ym = d[:7]
        if ym not in months:
            months[ym] = {"start_nav": prev_nav, "end_nav": nav}
        months[ym]["end_nav"] = nav
        prev_nav = nav
    return [(ym, (m["end_nav"] / m["start_nav"] - 1) * 100 if m["start_nav"] else 0)
            for ym, m in months.items()]


class ETFBacktester:
    def __init__(self, start, end, capital=None, params=None, db_path=backtest.DB_PATH):
        self.start = start
        self.end = end
        self.capital = float(capital or etf.ETF_PARAMS["capital"])
        self.params = dict(etf.ETF_PARAMS)
        if params:
            self.params.update(params)
        self.db_path = db_path
        warmup_year = max(2015, int(start[:4]) - 1)
        self.warmup = f"{warmup_year}-01-01"
        self.bars = {}
        self.dates = []
        self.info = etf.universe_map()

    def load(self):
        conn = sqlite3.connect(self.db_path, timeout=30)
        try:
            self.bars = etf.load_bars(
                conn, self.start, self.end, self.warmup,
                min_amount=0,
                safety_filter=self.params.get("safety_filter", True),
            )
            self.info = etf.universe_map(conn=conn, bars=self.bars)
        finally:
            conn.close()
        self.dates = etf.trade_dates(self.bars, self.start, self.end)
        return self

    def _rebalance_orders(self, ranked, positions, pending_sells, date, max_pos, market_ok=True):
        if not market_ok:
            for code in positions:
                if code not in pending_sells:
                    pending_sells[code] = "市场风控"
            return []

        targets = [r["code"] for r in ranked[:max_pos]]
        if self.params.get("rebalance_mode") != "adaptive":
            for code in positions:
                if code not in targets and code not in pending_sells:
                    pending_sells[code] = "轮动调出"
            kept = [c for c in positions if c not in pending_sells]
            slots = max(0, max_pos - len(kept))
            return [c for c in targets if c not in positions][:slots]

        rank_map = {r["code"]: i + 1 for i, r in enumerate(ranked)}
        score_map = {r["code"]: r.get("score") for r in ranked}
        best_score = ranked[0].get("score") if ranked else None
        min_hold_days = int(self.params.get("min_hold_days", 20) or 0)
        keep_top_n = max(max_pos, int(self.params.get("keep_top_n", 3) or 3))
        switch_gap = float(self.params.get("switch_score_gap", 8.0) or 0.0)

        for code, pos in positions.items():
            if code in pending_sells:
                continue
            rank = rank_map.get(code)
            current_score = score_map.get(code)
            hold_days = self._hold_days(pos["entry_date"], date)
            if rank and rank <= keep_top_n:
                continue
            if hold_days < min_hold_days:
                continue
            if best_score is not None and current_score is not None and best_score - current_score < switch_gap:
                continue
            if ranked:
                pending_sells[code] = "自适应轮动"

        kept = [c for c in positions if c not in pending_sells]
        slots = max(0, max_pos - len(kept))
        if slots <= 0:
            return []
        return [r["code"] for r in ranked if r["code"] not in positions][:slots]

    def _idx(self, code, date):
        bar = self.bars.get(code)
        if not bar:
            return -1
        i = bisect.bisect_left(bar["dates"], date)
        return i if i < len(bar["dates"]) and bar["dates"][i] == date else -1

    def _last_close(self, code, date, before=False):
        bar = self.bars.get(code)
        if not bar:
            return 0.0
        i = bisect.bisect_left(bar["dates"], date) - 1 if before else bisect.bisect_right(bar["dates"], date) - 1
        return bar["closes"][i] if i >= 0 else 0.0

    def _hold_days(self, d1, d2):
        i1 = bisect.bisect_left(self.dates, d1)
        i2 = bisect.bisect_left(self.dates, d2)
        return max(0, i2 - i1)

    def run(self):
        if not self.dates:
            self.load()
        max_pos = int(self.params.get("max_positions", 1) or 1)
        signal_dates = week_end_dates(self.dates, self.params.get("rebalance_weeks", 1))
        cash = self.capital
        positions = {}
        pending_sells = {}
        pending_buys = []
        nav_history = []
        trades = []

        for d in self.dates:
            for code in list(pending_sells.keys()):
                pos = positions.get(code)
                if not pos:
                    pending_sells.pop(code, None)
                    continue
                i = self._idx(code, d)
                if i < 0:
                    continue
                opn = self.bars[code]["opens"][i]
                if opn <= 0:
                    continue
                px = opn * (1 - SLIPPAGE)
                amount = px * pos["shares"]
                fee = max(amount * COMMISSION_RATE, MIN_COMMISSION) + amount * ETF_STAMP_TAX
                cash += amount - fee
                entry_amt = pos["entry_price"] * pos["shares"]
                pnl = amount - fee - entry_amt - pos["entry_fee"]
                trades.append({
                    "code": code,
                    "name": self.info.get(code, {}).get("name", code),
                    "entry_date": pos["entry_date"],
                    "entry_price": round(pos["entry_price"], 3),
                    "exit_date": d,
                    "exit_price": round(px, 3),
                    "shares": pos["shares"],
                    "pnl": round(pnl, 2),
                    "ret_pct": round(pnl / (entry_amt + pos["entry_fee"]) * 100, 2) if entry_amt else 0,
                    "hold_days": self._hold_days(pos["entry_date"], d),
                    "reason": pending_sells[code],
                })
                del positions[code]
                del pending_sells[code]

            if pending_buys:
                equity = cash + sum(p["shares"] * self._last_close(c, d, before=True)
                                    for c, p in positions.items())
                for code in pending_buys:
                    if len(positions) >= max_pos or code in positions:
                        continue
                    i = self._idx(code, d)
                    if i < 0:
                        continue
                    opn = self.bars[code]["opens"][i]
                    if opn <= 0:
                        continue
                    px = opn * (1 + SLIPPAGE)
                    budget = min(equity / max_pos * float(self.params.get("position_fraction", 1.0) or 1.0), cash)
                    shares = int(budget / (px * (1 + COMMISSION_RATE)) / 100) * 100
                    while shares >= 100 and shares * px + max(shares * px * COMMISSION_RATE, MIN_COMMISSION) > cash:
                        shares -= 100
                    if shares < 100:
                        continue
                    cost = shares * px
                    fee = max(cost * COMMISSION_RATE, MIN_COMMISSION)
                    cash -= cost + fee
                    positions[code] = {
                        "entry_date": d,
                        "entry_price": px,
                        "shares": shares,
                        "entry_fee": fee,
                        "peak_close": 0.0,
                    }
                pending_buys = []

            for code, pos in positions.items():
                if code in pending_sells:
                    continue
                i = self._idx(code, d)
                if i < 0:
                    continue
                close = self.bars[code]["closes"][i]
                pos["peak_close"] = max(pos["peak_close"], close)
                ind = etf.indicator_at(self.bars[code], i, self.params)
                reason = etf.sell_signal(pos["entry_price"], pos["peak_close"], close, ind, self.params)
                if reason:
                    pending_sells[code] = reason

            if d in signal_dates:
                market_ok = etf.market_ok(self.bars, d, self.params)
                ranked = etf.rank_candidates(self.bars, d, self.params) if market_ok else []
                pending_buys = self._rebalance_orders(
                    ranked, positions, pending_sells, d, max_pos,
                    market_ok=market_ok,
                )

            nav = cash + sum(p["shares"] * self._last_close(c, d) for c, p in positions.items())
            nav_history.append((d, round(nav, 2)))

        open_positions = []
        last_d = self.dates[-1] if self.dates else None
        for code, pos in positions.items():
            close = self._last_close(code, last_d) if last_d else 0
            entry_amt = pos["entry_price"] * pos["shares"]
            pnl = close * pos["shares"] - entry_amt - pos["entry_fee"]
            open_positions.append({
                "code": code,
                "name": self.info.get(code, {}).get("name", code),
                "entry_date": pos["entry_date"],
                "entry_price": round(pos["entry_price"], 3),
                "exit_date": "",
                "exit_price": round(close, 3),
                "shares": pos["shares"],
                "pnl": round(pnl, 2),
                "ret_pct": round(pnl / (entry_amt + pos["entry_fee"]) * 100, 2) if entry_amt else 0,
                "hold_days": self._hold_days(pos["entry_date"], last_d) if last_d else 0,
                "reason": "持有中",
            })

        return {
            "nav_history": nav_history,
            "trades": trades,
            "open_positions": open_positions,
            "final_cash": round(cash, 2),
            "metrics": calc_metrics(nav_history, trades, self.capital),
            "monthly": monthly_returns(nav_history, self.capital),
        }


def main():
    parser = argparse.ArgumentParser(description="ETF 轮动回测")
    parser.add_argument("--start", default="2024-01-02")
    parser.add_argument("--end", default=None)
    parser.add_argument("--capital", type=float, default=etf.ETF_PARAMS["capital"])
    parser.add_argument(
        "--pa-filter",
        choices=("off", "direction", "balanced", "strict"),
        default=etf.ETF_PARAMS["price_action_filter"],
        help="可选 Price Action 入场过滤，默认关闭",
    )
    args = parser.parse_args()

    end = args.end or latest_trade_date()
    engine = ETFBacktester(
        args.start,
        end,
        args.capital,
        params={"price_action_filter": args.pa_filter},
    ).load()
    result = engine.run()
    print("=" * 88)
    print("ETF 轮动回测")
    print("=" * 88)
    print(f"区间: {args.start} ~ {end}  本金: {args.capital:.0f}")
    print("指标:", result["metrics"])
    print("\n月度收益:")
    for ym, ret in result["monthly"]:
        print(f"  {ym}: {ret:+.2f}%")
    print("\n最近交易:")
    for t in result["trades"][-10:]:
        print(f"  {t['entry_date']} 买 {t['name']} -> {t['exit_date']} 卖, {t['ret_pct']:+.2f}%, {t['reason']}")
    if result["open_positions"]:
        print("\n持有中:")
        for p in result["open_positions"]:
            print(f"  {p['name']} {p['shares']}份, 浮动 {p['ret_pct']:+.2f}%")


if __name__ == "__main__":
    main()
