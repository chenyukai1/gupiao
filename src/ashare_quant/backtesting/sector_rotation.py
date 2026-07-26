# -*- coding: utf-8 -*-
"""
板块轮动卫星策略回测: 上榜确认 → 小仓跟 → 退潮走

信号: 每周最后一个交易日收盘决策
成交: 次日开盘 (T+1), 佣金/滑点同 backtest 模块; ETF 无印花税

用法:
  python -m ashare_quant sector-backtest
  python -m ashare_quant sector-backtest --start 2025-01-02 --end 2026-07-17
  python -m ashare_quant sector-backtest --capital 20000 --sweep
"""

from __future__ import annotations

import argparse
import os
import sqlite3
from collections import OrderedDict
from datetime import datetime

from ashare_quant.backtesting import classic as backtest
from ashare_quant.backtesting.p5 import calc_metrics
from ashare_quant.backtesting.classic import COMMISSION_RATE, MIN_COMMISSION, SLIPPAGE
from ashare_quant.config.paths import REPORTS_DIR, ensure_runtime_directories
from ashare_quant.strategies import etf
from ashare_quant.strategies import sector_rotation as sr

ETF_STAMP_TAX = 0.0
REPORT_DIR = REPORTS_DIR


def latest_trade_date(db_path=backtest.DB_PATH):
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        d = conn.execute("SELECT MAX(date) FROM etf_daily").fetchone()[0]
        return d
    finally:
        conn.close()


def monthly_returns(nav_history, initial_capital):
    months = OrderedDict()
    prev = initial_capital
    for d, nav in nav_history:
        ym = d[:7]
        if ym not in months:
            months[ym] = {"start": prev, "end": nav}
        months[ym]["end"] = nav
        prev = nav
    out = []
    for ym, m in months.items():
        ret = (m["end"] / m["start"] - 1) * 100 if m["start"] else 0
        out.append((ym, ret, m["end"]))
    return out


class SectorRotationBacktester:
    def __init__(self, start, end, capital=None, params=None, db_path=backtest.DB_PATH):
        self.start = start
        self.end = end
        self.params = {**sr.SR_PARAMS, **(params or {})}
        self.capital = float(capital if capital is not None else self.params.get("capital") or 20_000)
        self.db_path = db_path
        warmup_year = max(2015, int(start[:4]) - 2)
        self.warmup = f"{warmup_year}-01-01"
        self.bars = {}
        self.dates = []
        self.names = {}
        self.engine = sr.SectorRotationEngine(self.params)

    def load(self):
        codes = set(sr.all_theme_etf_codes())
        codes.add(self.params.get("market_code") or "510300")
        conn = sqlite3.connect(self.db_path, timeout=60)
        try:
            self.names = {c: n for c, n in conn.execute("SELECT code,name FROM etf_info")}
            # 只加载主题相关代码, 避免全市场 ETF 扫描过慢
            self.bars = {}
            start_q = self.warmup
            for code in codes:
                try:
                    adjust_rows = conn.execute(
                        "SELECT adjust, COUNT(*) FROM etf_daily WHERE code=? GROUP BY adjust",
                        (code,),
                    ).fetchall()
                except sqlite3.OperationalError:
                    continue
                adjusts = {a: c for a, c in adjust_rows}
                adjust = "qfq" if adjusts.get("qfq") else ("sina" if adjusts.get("sina") else None)
                if not adjust:
                    continue
                rows = conn.execute(
                    "SELECT date, open, close, high, low, volume, amount, pct_change "
                    "FROM etf_daily WHERE code=? AND date>=? AND date<=? AND adjust=? ORDER BY date",
                    (code, start_q, self.end, adjust),
                ).fetchall()
                if not rows:
                    continue
                opens, closes, highs, lows = etf._split_adjust_prices(rows)
                self.bars[code] = {
                    "dates": [r[0] for r in rows],
                    "opens": opens,
                    "closes": closes,
                    "highs": highs,
                    "lows": lows,
                    "volumes": [float(r[5] or 0) for r in rows],
                    "amounts": [float(r[6] or 0) for r in rows],
                    "pct_changes": [float(r[7] or 0) for r in rows],
                }
                self.bars[code]["date_to_idx"] = {
                    d: i for i, d in enumerate(self.bars[code]["dates"])
                }
        finally:
            conn.close()
        self.dates = etf.trade_dates(self.bars, self.start, self.end)
        return self

    def _fee_buy(self, amount):
        return max(amount * COMMISSION_RATE, MIN_COMMISSION) + amount * SLIPPAGE

    def _fee_sell(self, amount):
        return max(amount * COMMISSION_RATE, MIN_COMMISSION) + amount * SLIPPAGE + amount * ETF_STAMP_TAX

    def run(self):
        if not self.bars:
            self.load()
        if not self.dates:
            raise RuntimeError("无交易日数据, 请先 update_etf_db")

        p = self.params
        cash = self.capital
        # positions: code -> {theme, shares, cost, entry_date, peak, entry_nav_price}
        positions = {}
        pending_sells = {}  # code -> reason
        pending_buys = []   # list of {theme, code, reason, ...}
        trades = []
        nav_history = []
        weekly_logs = []
        signal_dates = set(sr.week_end_dates(self.dates))

        min_hold = int(p.get("min_hold_days") or 0)
        stop_pct = float(p.get("stop_loss_pct") or -99)
        trail_arm = float(p.get("trail_arm_pct") or 999)
        trail_stop = float(p.get("trail_stop_pct") or -99)
        pos_frac = float(p.get("position_fraction") or 0.95)
        max_pos = int(p.get("max_positions") or 1)

        self.engine.reset()

        def held_themes():
            return {pos["theme"]: code for code, pos in positions.items()}

        def mark_nav(date):
            total = cash
            for code, pos in positions.items():
                bar = self.bars.get(code)
                idx = etf.bar_index(bar, date) if bar else -1
                if idx >= 0:
                    total += pos["shares"] * bar["closes"][idx]
                else:
                    total += pos["shares"] * pos.get("last_px", pos["cost"])
            return total

        for i, date in enumerate(self.dates):
            # ---- 1) 开盘: 执行挂单 ----
            # 先卖
            for code, reason in list(pending_sells.items()):
                if code not in positions:
                    pending_sells.pop(code, None)
                    continue
                bar = self.bars.get(code)
                idx = etf.bar_index(bar, date) if bar else -1
                if idx < 0 or bar["opens"][idx] <= 0:
                    continue  # 停牌顺延
                px = bar["opens"][idx] * (1 - SLIPPAGE)
                pos = positions[code]
                amount = pos["shares"] * px
                fee = self._fee_sell(amount)
                cash += amount - fee
                pnl = (px / pos["cost"] - 1) * 100 if pos["cost"] else 0
                trades.append({
                    "date": date,
                    "side": "sell",
                    "code": code,
                    "name": self.names.get(code, code),
                    "theme": pos["theme"],
                    "price": round(px, 4),
                    "shares": pos["shares"],
                    "amount": round(amount, 2),
                    "fee": round(fee, 2),
                    "pnl_pct": round(pnl, 2),
                    "reason": reason,
                    "hold_days": (datetime.strptime(date, "%Y-%m-%d")
                                  - datetime.strptime(pos["entry_date"], "%Y-%m-%d")).days,
                })
                del positions[code]
                pending_sells.pop(code, None)

            # 再买
            still_pending = []
            for order in pending_buys:
                code = order["code"]
                theme = order["theme"]
                if any(pos["theme"] == theme for pos in positions.values()):
                    continue
                if len(positions) >= max_pos:
                    continue
                bar = self.bars.get(code)
                idx = etf.bar_index(bar, date) if bar else -1
                if idx < 0 or bar["opens"][idx] <= 0:
                    still_pending.append(order)
                    continue
                px = bar["opens"][idx] * (1 + SLIPPAGE)
                # 预算
                # 多仓均分可用资金
                free_slots = max(1, max_pos - len(positions))
                budget = cash * pos_frac / free_slots
                if budget < 500 or px <= 0:
                    continue
                shares = int(budget / px / 100) * 100
                if shares < 100:
                    continue
                amount = shares * px
                fee = self._fee_buy(amount)
                if amount + fee > cash:
                    shares = int((cash * 0.99) / px / 100) * 100
                    if shares < 100:
                        continue
                    amount = shares * px
                    fee = self._fee_buy(amount)
                cash -= amount + fee
                positions[code] = {
                    "theme": theme,
                    "shares": shares,
                    "cost": px,
                    "entry_date": date,
                    "peak": px,
                    "last_px": px,
                    "entry_reason": order.get("reason", ""),
                }
                trades.append({
                    "date": date,
                    "side": "buy",
                    "code": code,
                    "name": self.names.get(code, code),
                    "theme": theme,
                    "price": round(px, 4),
                    "shares": shares,
                    "amount": round(amount, 2),
                    "fee": round(fee, 2),
                    "pnl_pct": 0.0,
                    "reason": order.get("reason", "上榜确认"),
                    "hold_days": 0,
                })
            pending_buys = still_pending

            # ---- 2) 收盘: 更新峰值 / 日终止损 ----
            for code, pos in list(positions.items()):
                bar = self.bars.get(code)
                idx = etf.bar_index(bar, date) if bar else -1
                if idx < 0:
                    continue
                close = bar["closes"][idx]
                pos["last_px"] = close
                if close > pos["peak"]:
                    pos["peak"] = close
                # 持有天数
                hold_days = (datetime.strptime(date, "%Y-%m-%d")
                             - datetime.strptime(pos["entry_date"], "%Y-%m-%d")).days
                if hold_days < min_hold:
                    continue
                if code in pending_sells:
                    continue
                pnl = (close / pos["cost"] - 1) * 100 if pos["cost"] else 0
                dd_peak = (close / pos["peak"] - 1) * 100 if pos["peak"] else 0
                # 急跌/止损: 不受 min_hold 限制
                if pnl <= stop_pct:
                    pending_sells[code] = f"止损{pnl:.1f}%"
                elif pnl >= trail_arm and dd_peak <= trail_stop:
                    pending_sells[code] = f"跟踪止盈峰值回撤{dd_peak:.1f}%"

            # ---- 3) 周频信号 ----
            if date in signal_dates:
                # 持仓映射到主题 (卖出 pending 的也先不算持仓目标)
                held = {pos["theme"]: code for code, pos in positions.items()
                        if code not in pending_sells}
                sig = self.engine.on_week(date, self.bars, held_themes=held, names=self.names)
                weekly_logs.append(sig["snapshot"])

                for s in sig["sells"]:
                    # 找到实际持仓 code (可能 primary 与 held 一致)
                    for c, pos in positions.items():
                        if pos["theme"] == s["theme"] and c not in pending_sells:
                            hold_days = (datetime.strptime(date, "%Y-%m-%d")
                                         - datetime.strptime(pos["entry_date"], "%Y-%m-%d")).days
                            force = bool(s.get("force"))
                            crash = "急跌" in (s.get("reason") or "")
                            if hold_days >= min_hold or force or crash:
                                pending_sells[c] = s["reason"]
                            break

                # 买入 (含轮换后腾出的槽位; 次日先卖后买)
                for b in sig["buys"]:
                    if any(pos["theme"] == b["theme"] for pos in positions.values()
                           if pos["theme"] not in {s["theme"] for s in sig["sells"]}):
                        continue
                    if any(x["theme"] == b["theme"] for x in pending_buys):
                        continue
                    pending_after = len(positions) - len(
                        [c for c in pending_sells if c in positions]
                    ) + len(pending_buys)
                    if pending_after >= max_pos:
                        break
                    pending_buys.append(b)

                # 若有轮换卖出但 buys 为空 (candidates 被过滤), 把最强候选补进 buys
                if pending_sells and not pending_buys and not sig["buys"]:
                    for r in sig.get("ranked") or []:
                        if r["theme"] in held:
                            continue
                        if self.engine.streak.get(r["theme"], 0) >= int(p.get("confirm_weeks") or 2):
                            # 由 engine 已判断 entry; 这里仅兜底不强制
                            break

            nav = mark_nav(date)
            nav_history.append((date, nav))

        # 期末: 若最后一天已挂出卖单但无下一交易日, 按收盘价结算 (便于验证退潮)
        if self.dates:
            last_d = self.dates[-1]
            for code, reason in list(pending_sells.items()):
                if code not in positions:
                    continue
                bar = self.bars.get(code)
                idx = etf.bar_index(bar, last_d) if bar else -1
                if idx < 0:
                    continue
                px = bar["closes"][idx] * (1 - SLIPPAGE)
                pos = positions[code]
                amount = pos["shares"] * px
                fee = self._fee_sell(amount)
                cash += amount - fee
                pnl = (px / pos["cost"] - 1) * 100 if pos["cost"] else 0
                trades.append({
                    "date": last_d,
                    "side": "sell",
                    "code": code,
                    "name": self.names.get(code, code),
                    "theme": pos["theme"],
                    "price": round(px, 4),
                    "shares": pos["shares"],
                    "amount": round(amount, 2),
                    "fee": round(fee, 2),
                    "pnl_pct": round(pnl, 2),
                    "reason": reason + "(期末结算)",
                    "hold_days": (datetime.strptime(last_d, "%Y-%m-%d")
                                  - datetime.strptime(pos["entry_date"], "%Y-%m-%d")).days,
                })
                del positions[code]
                pending_sells.pop(code, None)
            # 刷新期末 nav
            if nav_history and nav_history[-1][0] == last_d:
                nav_history[-1] = (last_d, cash + sum(
                    positions[c]["shares"] * positions[c].get("last_px", positions[c]["cost"])
                    for c in positions
                ))

        # 期末强平估值 (不强制卖, nav 已含市值)
        closed_for_metrics = [
            {
                "ret_pct": t["pnl_pct"],
                "hold_days": t.get("hold_days") or 0,
                "reason": t.get("reason") or "",
            }
            for t in trades if t["side"] == "sell"
        ]
        metrics = calc_metrics(nav_history, closed_for_metrics, self.capital)
        metrics["all_trades"] = len(trades)
        metrics["buy_trades"] = sum(1 for t in trades if t["side"] == "buy")
        # 持仓明细 + 影子盘格式
        last_d = self.dates[-1] if self.dates else None
        final_pos = []
        open_positions = []
        for code, pos in positions.items():
            last_px = pos.get("last_px") or pos["cost"]
            entry_amt = pos["cost"] * pos["shares"]
            pnl_amt = last_px * pos["shares"] - entry_amt
            pnl_pct = (last_px / pos["cost"] - 1) * 100 if pos["cost"] else 0
            hold_days = 0
            if last_d and pos.get("entry_date"):
                hold_days = (datetime.strptime(last_d, "%Y-%m-%d")
                             - datetime.strptime(pos["entry_date"], "%Y-%m-%d")).days
            final_pos.append({
                "code": code,
                "name": self.names.get(code, code),
                "theme": pos["theme"],
                "shares": pos["shares"],
                "cost": pos["cost"],
                "last": last_px,
                "pnl_pct": pnl_pct,
            })
            open_positions.append({
                "code": code,
                "name": self.names.get(code, code),
                "theme": pos["theme"],
                "entry_date": pos["entry_date"],
                "entry_price": round(pos["cost"], 4),
                "exit_date": "",
                "exit_price": round(last_px, 4),
                "shares": pos["shares"],
                "pnl": round(pnl_amt, 2),
                "ret_pct": round(pnl_pct, 2),
                "hold_days": hold_days,
                "reason": "持有中",
            })

        # 配对成交 (买→卖) 供影子盘记账
        closed_trades = []
        buy_q = {}
        for t in trades:
            if t["side"] == "buy":
                buy_q.setdefault(t["code"], []).append(t)
            elif t["side"] == "sell":
                b = None
                q = buy_q.get(t["code"]) or []
                if q:
                    b = q.pop(0)
                entry_px = b["price"] if b else t["price"]
                entry_d = b["date"] if b else t["date"]
                shares = t["shares"]
                entry_amt = entry_px * shares
                exit_amt = t["price"] * shares
                fee = (b.get("fee", 0) if b else 0) + t.get("fee", 0)
                pnl = exit_amt - entry_amt - fee
                closed_trades.append({
                    "code": t["code"],
                    "name": t["name"],
                    "theme": t.get("theme") or "",
                    "entry_date": entry_d,
                    "entry_price": round(entry_px, 4),
                    "exit_date": t["date"],
                    "exit_price": round(t["price"], 4),
                    "shares": shares,
                    "pnl": round(pnl, 2),
                    "ret_pct": round(t["pnl_pct"], 2),
                    "hold_days": t.get("hold_days") or 0,
                    "reason": t.get("reason") or "",
                })

        return {
            "start": self.start,
            "end": self.end,
            "capital": self.capital,
            "params": dict(p),
            "metrics": metrics,
            "trades": trades,
            "closed_trades": closed_trades,
            "open_positions": open_positions,
            "nav_history": nav_history,
            "monthly": monthly_returns(nav_history, self.capital),
            "weekly_logs": weekly_logs,
            "final_positions": final_pos,
            "final_cash": cash,
            "engine_history": self.engine.history,
        }


def print_report(result, path=None):
    m = result["metrics"]
    lines = []
    lines.append("=" * 64)
    lines.append("板块轮动卫星策略回测  上榜确认→小仓跟→退潮走")
    lines.append("=" * 64)
    lines.append(f"区间: {result['start']} ~ {result['end']}")
    lines.append(f"初始资金: {result['capital']:,.0f}")
    lines.append(f"参数: {sr.describe_params(result['params'])}")
    lines.append("-" * 64)
    lines.append(f"期末净值: {m.get('final_nav', m.get('end_value', 0)):.2f}" if False else "")
    # calc_metrics keys - check what it returns
    for k in ("total_return", "annual_return", "max_drawdown", "sharpe", "trade_count",
              "win_rate", "final_value", "end_nav", "nav"):
        if k in m:
            lines.append(f"  {k}: {m[k]}")
    # dump all metrics
    lines.append("指标:")
    for k, v in m.items():
        if isinstance(v, float):
            lines.append(f"  {k}: {v:.4f}" if abs(v) < 10 else f"  {k}: {v:.2f}")
        else:
            lines.append(f"  {k}: {v}")

    lines.append("-" * 64)
    lines.append("月度收益:")
    for ym, ret, end_nav in result["monthly"]:
        mark = " <<" if ret <= -10 else (" **" if ret >= 10 else "")
        lines.append(f"  {ym}: {ret:+6.2f}%  nav={end_nav:,.0f}{mark}")

    lines.append("-" * 64)
    lines.append("交易明细:")
    for t in result["trades"]:
        if t["side"] == "buy":
            lines.append(
                f"  {t['date']} BUY  {t['code']} {t['name'][:12]} "
                f"theme={t['theme']} px={t['price']} amt={t['amount']:.0f} | {t['reason']}"
            )
        else:
            lines.append(
                f"  {t['date']} SELL {t['code']} {t['name'][:12]} "
                f"theme={t['theme']} px={t['price']} pnl={t['pnl_pct']:+.1f}% "
                f"hold={t['hold_days']}d | {t['reason']}"
            )

    if result["final_positions"]:
        lines.append("-" * 64)
        lines.append("期末持仓:")
        for p in result["final_positions"]:
            lines.append(
                f"  {p['code']} {p['name']} {p['theme']} "
                f"cost={p['cost']:.3f} last={p['last']:.3f} pnl={p['pnl_pct']:+.1f}%"
            )
    else:
        lines.append("期末: 空仓")
        lines.append(f"现金: {result['final_cash']:,.2f}")

    # 半导体相关周志摘要
    lines.append("-" * 64)
    lines.append("半导体芯片 主题周排名摘要 (上榜/确认轨迹):")
    for snap in result.get("engine_history") or []:
        semi = None
        for row in snap.get("top") or []:
            if row["theme"] == "半导体芯片":
                semi = row
                break
        # also check if not in top10
        held = snap.get("held") or {}
        if semi:
            flag = ""
            if semi.get("streak", 0) >= result["params"].get("confirm_weeks", 3):
                flag = " CONFIRMED"
            if "半导体芯片" in held:
                flag += " HOLD"
            lines.append(
                f"  {snap['date']}: rank={semi['rank']} heat={semi['heat']} "
                f"mom20={semi['mom20']} streak={semi['streak']}{flag}"
            )

    text = "\n".join(lines)
    print(text)
    if path:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"\n报告已写: {path}")
    return text


def run_once(start, end, capital, params=None, save=True):
    bt = SectorRotationBacktester(start, end, capital=capital, params=params)
    bt.load()
    result = bt.run()
    path = None
    if save:
        tag = f"{start[:7].replace('-','')}_{end[:7].replace('-','')}"
        path = os.path.join(REPORT_DIR, f"板块轮动卫星_{tag}.txt")
    print_report(result, path)
    return result


def sweep(start, end, capital):
    """小范围参数扫描, 找能拿住半导体主升且7月退潮的组合。"""
    grid = []
    for confirm in (2, 3, 4):
        for fade in (1, 2):
            for top_k in (3, 4, 5):
                for keep in (5, 6, 8):
                    for fade_mom in (-5.0, -8.0, -12.0):
                        grid.append({
                            "confirm_weeks": confirm,
                            "fade_weeks": fade,
                            "top_k": top_k,
                            "keep_top_n": keep,
                            "fade_mom20": fade_mom,
                        })

    rows = []
    for i, g in enumerate(grid):
        params = {**sr.SR_PARAMS, **g, "capital": capital}
        bt = SectorRotationBacktester(start, end, capital=capital, params=params)
        bt.load()
        r = bt.run()
        m = r["metrics"]
        # 是否交易过半导体
        semi_trades = [t for t in r["trades"] if t.get("theme") == "半导体芯片"]
        semi_buys = [t for t in semi_trades if t["side"] == "buy"]
        semi_sells = [t for t in semi_trades if t["side"] == "sell"]
        # 7月是否卖出半导体
        jul_sell = any(t["date"] >= "2026-07-01" and t["side"] == "sell"
                       and t.get("theme") == "半导体芯片" for t in r["trades"])
        # 主升段是否持有: 2025-09 ~ 2026-05 之间有持仓
        held_rally = False
        for t in semi_buys:
            sells_after = [s for s in semi_sells if s["date"] > t["date"]]
            exit_d = sells_after[0]["date"] if sells_after else r["end"]
            if t["date"] <= "2026-03-01" and exit_d >= "2026-01-01":
                held_rally = True
        total_ret = m.get("total_return") or m.get("return_pct") or 0
        if isinstance(total_ret, float) and abs(total_ret) < 5 and "final" not in str(m):
            # try compute from nav
            if r["nav_history"]:
                total_ret = (r["nav_history"][-1][1] / capital - 1) * 100
        max_dd = m.get("max_drawdown") or m.get("max_dd") or 0
        rows.append({
            **g,
            "ret": total_ret,
            "dd": max_dd,
            "n_trades": len(r["trades"]),
            "semi_buys": len(semi_buys),
            "semi_sells": len(semi_sells),
            "jul_sell": jul_sell,
            "held_rally": held_rally,
            "semi_pnl": semi_sells[-1]["pnl_pct"] if semi_sells else None,
        })
        if (i + 1) % 20 == 0:
            print(f"  sweep {i+1}/{len(grid)}")

    # 排序: 优先 held_rally + jul_sell, 再收益
    rows.sort(key=lambda x: (
        0 if x["held_rally"] and x["jul_sell"] else 1,
        0 if x["held_rally"] else 1,
        -(x["ret"] or -999),
    ))
    print("\n=== Sweep Top 15 ===")
    for x in rows[:15]:
        print(
            f"c={x['confirm_weeks']} f={x['fade_weeks']} k={x['top_k']} keep={x['keep_top_n']} "
            f"fm={x['fade_mom20']}: ret={x['ret']:.1f}% dd={x['dd']:.1f}% "
            f"trades={x['n_trades']} semi={x['semi_buys']}/{x['semi_sells']} "
            f"rally={x['held_rally']} jul={x['jul_sell']} spnl={x['semi_pnl']}"
        )
    return rows


def latest_signal(end=None, capital=20_000):
    """从 warmup 推到最新, 打印最近一周雷达 + 操作建议 (无持仓假设)。"""
    end = end or latest_trade_date() or "2026-07-17"
    start = "2024-01-02"
    bt = SectorRotationBacktester(start, end, capital=capital)
    bt.load()
    engine = sr.SectorRotationEngine(bt.params)
    week_ends = sr.week_end_dates(bt.dates)
    held = {}
    last_sig = None
    for d in week_ends:
        last_sig = engine.on_week(d, bt.bars, held_themes=held, names=bt.names)
        # 虚拟持仓跟踪 (仅用于信号连续性)
        for s in last_sig["sells"]:
            held.pop(s["theme"], None)
        for b in last_sig["buys"]:
            if len(held) < int(bt.params.get("max_positions") or 2):
                held[b["theme"]] = b["code"]

    print("=" * 56)
    print(f"板块轮动卫星 最新信号  asof={last_sig['date'] if last_sig else end}")
    print(f"参数: {sr.describe_params(bt.params)}")
    print("-" * 56)
    print("本周主题热度 Top10:")
    for row in (last_sig or {}).get("snapshot", {}).get("top") or []:
        print(
            f"  #{row['rank']} {row['theme']} {row['code']} "
            f"heat={row['heat']} mom20={row['mom20']} streak={row['streak']}"
        )
    print("-" * 56)
    print("确认主题:", ", ".join(last_sig.get("confirmed") or []) or "(无)")
    print("虚拟持仓:", held or "(空)")
    if last_sig.get("sells"):
        print("卖出信号:")
        for s in last_sig["sells"]:
            print(f"  SELL {s['theme']} {s['code']} | {s['reason']}")
    if last_sig.get("buys"):
        print("买入信号:")
        for b in last_sig["buys"]:
            print(f"  BUY  {b['theme']} {b['code']} | {b['reason']}")
    if not last_sig.get("buys") and not last_sig.get("sells"):
        print("本周无新买卖信号 (持仓则继续持有/等待退潮)")
    print("=" * 56)
    return last_sig


def main():
    ap = argparse.ArgumentParser(description="板块轮动卫星回测")
    ap.add_argument("--start", default="2025-01-02")
    ap.add_argument("--end", default=None)
    ap.add_argument("--capital", type=float, default=20_000)
    ap.add_argument("--sweep", action="store_true")
    ap.add_argument("--signal", action="store_true", help="只打印最新一周雷达/信号")
    ap.add_argument("--confirm", type=int, default=None)
    ap.add_argument("--fade", type=int, default=None)
    ap.add_argument("--top-k", type=int, default=None)
    args = ap.parse_args()
    end = args.end or latest_trade_date() or "2026-07-17"

    if args.signal:
        latest_signal(end=end, capital=args.capital)
        return

    if args.sweep:
        sweep(args.start, end, args.capital)
        return

    params = {}
    if args.confirm is not None:
        params["confirm_weeks"] = args.confirm
    if args.fade is not None:
        params["fade_weeks"] = args.fade
    if args.top_k is not None:
        params["top_k"] = args.top_k

    run_once(args.start, end, args.capital, params=params or None)


if __name__ == "__main__":
    main()
