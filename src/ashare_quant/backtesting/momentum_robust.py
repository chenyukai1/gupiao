# -*- coding: utf-8 -*-
"""抗磨损动量 · 事件驱动回测 / 影子盘口径历史回放

规则对齐 strategy_momentum_robust.MR_PARAMS 与
  D:\\grok\\optimize_results\\抗磨损动量选股策略.md:
  - 每 rebalance_days(默认20) 交易日再平衡
  - 买入目标 top_n / max_positions=5; 缓冲 hold_buffer 名单防磨损
  - 沪深300 ≥ MA20 才开新仓; liquidate_on_bear 时弱势清仓
  - 卖点: 持仓最高收盘回撤 16%、成本硬止损 -18% (收盘触发, 次日开盘执行)
  - A股: T+1、整手、涨跌停、佣金万2.5 + 最低5元 + 印花税万5 + 滑点千1

用法:
  python -m ashare_quant momentum-backtest
  python -m ashare_quant momentum-backtest --start 2024-01-02 --capitals 20000,100000,1000000
  python -m ashare_quant momentum-backtest --start 2016-01-04 --end 2026-07-10 --capital 100000
"""

from __future__ import annotations

import argparse
import bisect
import copy
import os
import sys
import time
from collections import defaultdict
from datetime import datetime

try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass

from ashare_quant.backtesting import classic as backtest
from ashare_quant.backtesting.classic import (
    DataLoader, IndicatorEngine,
    COMMISSION_RATE, MIN_COMMISSION, STAMP_TAX, SLIPPAGE,
)
from ashare_quant.backtesting.p5 import (
    calc_metrics,
    latest_trade_date,
    load_market_filter,
    make_period_loader,
)
from ashare_quant.config.paths import REPORTS_DIR, ensure_runtime_directories
from ashare_quant.strategies import momentum_robust as mr
from ashare_quant.strategies.momentum_robust import MR_PARAMS

ensure_runtime_directories()

_SIGNAL_CACHE = {}


def _signal_key(params):
    return tuple(params.get(k) for k in (
        "top_n", "hold_buffer", "exclude_5d_max", "require_above_ma",
        "min_avg_amount", "vol_quantile", "short_weight",
        "exclude_chinext", "exclude_star", "min_ret_short", "min_ret_long",
    ))


def signal_snapshot(ie, dl, d, params=None):
    params = params or MR_PARAMS
    key = (d, _signal_key(params))
    if key in _SIGNAL_CACHE:
        return _SIGNAL_CACHE[key]
    indicators = ie.get_indicators(d)
    ranked = mr.mr_candidates(indicators, dl.name_map, dl.ind_map, params)
    _SIGNAL_CACHE[key] = ranked
    return ranked


class MRBacktester:
    """抗磨损动量逐日事件驱动引擎 (影子盘同口径)。"""

    def __init__(self, dl, ie, capital, params=None, label="抗磨损动量", market_ok=None):
        self.dl = dl
        self.ie = ie
        self.capital = float(capital)
        self.params = mr.effective_params(params)
        self.label = label
        self.market_ok = market_ok  # {date: bool}; None=不启用
        self.commission_rate = COMMISSION_RATE
        self.min_commission = MIN_COMMISSION
        self.stamp_tax = STAMP_TAX
        self.slippage = SLIPPAGE

    def _limit_pct(self, code):
        num = code.split(".")[-1]
        return 0.20 if (num.startswith("3") or num.startswith("68")) else 0.10

    def _bar_idx(self, code, d):
        k = self.dl.kline.get(code)
        if not k:
            return -1
        i = bisect.bisect_left(k["dates"], d)
        if i < len(k["dates"]) and k["dates"][i] == d:
            return i
        return -1

    def _last_close(self, code, d, before=False):
        k = self.dl.kline.get(code)
        if not k:
            return 0.0
        if before:
            i = bisect.bisect_left(k["dates"], d) - 1
        else:
            i = bisect.bisect_right(k["dates"], d) - 1
        return k["closes"][i] if i >= 0 else 0.0

    def _hold_days(self, d1, d2):
        td = self.dl.trade_dates
        i1 = bisect.bisect_left(td, d1)
        i2 = bisect.bisect_left(td, d2)
        return max(0, i2 - i1)

    def _rebalance_dates(self):
        """每 rebalance_days 个交易日取一天作为信号日 (锚定交易日序列相位)。"""
        rb = max(1, int(self.params.get("rebalance_days") or 20))
        dates = self.dl.trade_dates
        if not dates:
            return set()
        # 每隔 rb 天: 0, rb, 2rb, ... 以及序列末尾可选
        return {dates[i] for i in range(0, len(dates), rb)}

    def run(self):
        params = self.params
        max_pos = int(params.get("max_positions") or params.get("top_n") or 5)
        top_n = mr.buy_target_count(params)
        keep_n = mr.keep_count(params)
        single_pct = float(params.get("single_position_pct") or 0.20)
        pos_fraction = float(params.get("position_fraction") or 1.0)
        trade_dates = self.dl.trade_dates
        rebalance_dates = self._rebalance_dates()
        market_timing = bool(params.get("market_timing", True))
        liquidate = bool(params.get("liquidate_on_bear", True))

        cash = self.capital
        positions = {}      # code -> dict
        pending_sells = {}  # code -> reason
        pending_buys = []   # [code]
        nav_history = []
        trades = []

        for d in trade_dates:
            # ===== 1. 开盘执行卖单 =====
            for code in list(pending_sells.keys()):
                pos = positions.get(code)
                if not pos:
                    pending_sells.pop(code, None)
                    continue
                i = self._bar_idx(code, d)
                if i < 0:
                    continue
                k = self.dl.kline[code]
                o = k["opens"][i]
                prev_c = k["closes"][i - 1] if i > 0 else o
                if o <= 0 or prev_c <= 0:
                    continue
                if o <= prev_c * (1 - self._limit_pct(code)) + 0.01:
                    continue  # 跌停顺延
                if pos["entry_date"] == d:
                    continue  # T+1
                px = o * (1 - self.slippage)
                amount = px * pos["shares"]
                fee = max(amount * self.commission_rate, self.min_commission) + amount * self.stamp_tax
                cash += amount - fee
                entry_amt = pos["entry_price"] * pos["shares"]
                pnl = amount - fee - entry_amt - pos["entry_fee"]
                trades.append({
                    "code": code, "name": self.dl.name_map.get(code, ""),
                    "entry_date": pos["entry_date"], "entry_price": round(pos["entry_price"], 3),
                    "exit_date": d, "exit_price": round(px, 3),
                    "shares": pos["shares"],
                    "pnl": round(pnl, 2),
                    "ret_pct": round(pnl / (entry_amt + pos["entry_fee"]) * 100, 2) if entry_amt > 0 else 0,
                    "hold_days": self._hold_days(pos["entry_date"], d),
                    "reason": pending_sells[code],
                })
                del positions[code]
                del pending_sells[code]

            # ===== 2. 开盘执行买单 =====
            if pending_buys:
                equity = cash + sum(
                    p["shares"] * self._last_close(c, d, before=True)
                    for c, p in positions.items()
                )
                for code in pending_buys:
                    if len(positions) >= max_pos or code in positions:
                        continue
                    i = self._bar_idx(code, d)
                    if i < 0:
                        continue
                    k = self.dl.kline[code]
                    o = k["opens"][i]
                    prev_c = k["closes"][i - 1] if i > 0 else 0
                    if o <= 0 or prev_c <= 0:
                        continue
                    if o >= prev_c * (1 + self._limit_pct(code)) - 0.01:
                        continue  # 涨停放弃
                    px = o * (1 + self.slippage)
                    budget = min(equity / max_pos * pos_fraction, equity * single_pct, cash)
                    shares = int(budget / (px * (1 + self.commission_rate)) / 100) * 100
                    while shares >= 100 and shares * px + max(
                            shares * px * self.commission_rate, self.min_commission) > cash:
                        shares -= 100
                    if shares < 100:
                        continue
                    cost = shares * px
                    fee = max(cost * self.commission_rate, self.min_commission)
                    cash -= cost + fee
                    positions[code] = {
                        "entry_price": px, "entry_date": d, "shares": shares,
                        "entry_fee": fee, "peak_close": 0.0,
                    }
                pending_buys = []

            # ===== 3. 收盘: 高点 + 止损 =====
            for code, pos in positions.items():
                i = self._bar_idx(code, d)
                if i < 0:
                    continue
                c = self.dl.kline[code]["closes"][i]
                if c <= 0:
                    continue
                pos["peak_close"] = max(pos["peak_close"] or 0, c)
                if code in pending_sells:
                    continue
                reason = mr.sell_signal(pos["entry_price"], pos["peak_close"], c, params)
                if reason:
                    pending_sells[code] = reason

            # ===== 4. 大盘择时清仓 (收盘后挂卖) =====
            market_allows = True
            if market_timing and self.market_ok is not None:
                market_allows = self.market_ok.get(d, True)
            if market_timing and liquidate and not market_allows:
                for code in positions:
                    if code not in pending_sells:
                        pending_sells[code] = "熊市清仓"

            # ===== 5. 再平衡日选股 =====
            if d in rebalance_dates:
                ranked = signal_snapshot(self.ie, self.dl, d, params)
                rank_map = {row["代码"]: idx for idx, row in enumerate(ranked)}
                keep_codes = set(row["代码"] for row in ranked[:keep_n])

                for code in positions:
                    if code in pending_sells:
                        continue
                    if code not in keep_codes:
                        pending_sells[code] = "调出缓冲名单"

                if market_timing and not market_allows:
                    pending_buys = []
                else:
                    kept = [c for c in positions if c not in pending_sells]
                    slots = max(0, max_pos - len(kept))
                    buys = []
                    nav_est = cash + sum(
                        p["shares"] * self._last_close(c, d) for c, p in positions.items()
                    )
                    slot_budget = (nav_est / max_pos * pos_fraction
                                   * float(params.get("budget_tolerance") or 1.0)
                                   if max_pos else 0)
                    for row in ranked[:top_n]:
                        if slots <= 0:
                            break
                        code = row["代码"]
                        if code in positions or code in buys:
                            continue
                        close_d = self._last_close(code, d)
                        if close_d <= 0 or close_d * 100 > slot_budget:
                            continue
                        buys.append(code)
                        slots -= 1
                    pending_buys = buys

            # ===== 6. 收盘估值 =====
            nav = cash + sum(
                p["shares"] * self._last_close(c, d) for c, p in positions.items()
            )
            nav_history.append((d, round(nav, 2)))

        open_positions = []
        last_d = trade_dates[-1] if trade_dates else None
        for code, pos in positions.items():
            c = self._last_close(code, last_d) if last_d else 0
            entry_amt = pos["entry_price"] * pos["shares"]
            pnl = c * pos["shares"] - entry_amt - pos["entry_fee"]
            open_positions.append({
                "code": code, "name": self.dl.name_map.get(code, ""),
                "entry_date": pos["entry_date"], "entry_price": round(pos["entry_price"], 3),
                "exit_date": "", "exit_price": round(c, 3),
                "shares": pos["shares"],
                "pnl": round(pnl, 2),
                "ret_pct": round(pnl / (entry_amt + pos["entry_fee"]) * 100, 2) if entry_amt else 0,
                "hold_days": self._hold_days(pos["entry_date"], last_d) if last_d else 0,
                "reason": "持有中",
                "entry_fee": round(pos["entry_fee"], 2),
                "peak_close": round(pos["peak_close"], 3),
            })

        metrics = calc_metrics(nav_history, trades, self.capital)
        return {
            "label": self.label,
            "capital": self.capital,
            "nav_history": nav_history,
            "trades": trades,
            "open_positions": open_positions,
            "final_cash": round(cash, 2),
            "pending_buys": list(pending_buys),
            "pending_sells": dict(pending_sells),
            "metrics": metrics,
        }


def print_result(period_label, results):
    print(f"\n{'=' * 100}")
    print(f"  {period_label}")
    print("=" * 100)
    print(f"  {'方案':<22} {'本金':>10} {'期末净值':>12} {'收益率':>9} {'年化':>9} "
          f"{'回撤':>8} {'夏普':>6} {'胜率':>7} {'交易':>5} {'均持仓日':>7}")
    print("  " + "-" * 98)
    for r in results:
        m = r["metrics"]
        cap = r.get("capital", 0)
        print(f"  {r['label']:<22} {cap:>10,.0f} {m.get('final_nav', 0):>12,.0f} "
              f"{m.get('total_return', 0):>+8.2f}% {m.get('ann_return', 0):>+8.2f}% "
              f"{m.get('max_drawdown', 0):>+7.2f}% {m.get('sharpe', 0):>6.2f} "
              f"{m.get('win_rate', 0):>6.1f}% {m.get('trades', 0):>5} "
              f"{m.get('avg_hold_days', 0):>7.1f}")
        reasons = m.get("reasons") or {}
        if reasons:
            parts = [f"{k}:{v['count']}笔/{v['avg_ret']:+.1f}%" for k, v in
                     sorted(reasons.items(), key=lambda x: -x[1]["count"])]
            print(f"    卖出原因: {'; '.join(parts)}")


def save_report(results, start, end, out_path):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment

    wb = Workbook()
    hdr_font = Font(bold=True, color="FFFFFF")
    ct = Alignment(horizontal="center")

    def style_hdr(ws, color):
        fill = PatternFill("solid", fgColor=color)
        for cell in ws[1]:
            cell.font = hdr_font
            cell.fill = fill
            cell.alignment = ct
        ws.freeze_panes = "A2"

    ws = wb.active
    ws.title = "资金对比"
    ws.append(["区间", "本金", "期末净值", "总收益%", "年化%", "最大回撤%",
               "夏普", "胜率%", "盈亏比", "交易数", "平均持仓日", "持仓中"])
    style_hdr(ws, "C00000")
    for r in results:
        m = r["metrics"]
        ws.append([
            f"{start}~{end}", r["capital"], m.get("final_nav"), m.get("total_return"),
            m.get("ann_return"), m.get("max_drawdown"), m.get("sharpe"),
            m.get("win_rate"), m.get("profit_loss_ratio"), m.get("trades"),
            m.get("avg_hold_days"), len(r.get("open_positions") or []),
        ])
    for i, w in enumerate([22, 12, 12, 10, 10, 11, 8, 8, 8, 8, 11, 8], 1):
        ws.column_dimensions[chr(64 + i)].width = w

    for r in results:
        cap = int(r["capital"])
        label = f"{cap // 10000}万" if cap >= 10000 else str(cap)
        ws2 = wb.create_sheet(f"交易-{label}")
        ws2.append(["代码", "名称", "买入日", "买入价", "卖出日", "卖出价",
                    "股数", "盈亏", "收益%", "持仓日", "卖出原因"])
        style_hdr(ws2, "4472C4")
        for t in r["trades"] + r["open_positions"]:
            ws2.append([t["code"], t["name"], t["entry_date"], t["entry_price"],
                        t["exit_date"], t["exit_price"], t["shares"], t["pnl"],
                        t["ret_pct"], t["hold_days"], t["reason"]])
        for i, w in enumerate([12, 10, 11, 9, 11, 9, 8, 11, 9, 8, 12], 1):
            ws2.column_dimensions[chr(64 + i)].width = w

        ws3 = wb.create_sheet(f"净值-{label}")
        ws3.append(["日期", "净值", "相对净值"])
        style_hdr(ws3, "548235")
        cap_f = r["capital"]
        for d, v in r["nav_history"]:
            ws3.append([d, v, round(v / cap_f, 4) if cap_f else None])
        ws3.column_dimensions["A"].width = 12
        ws3.column_dimensions["B"].width = 12
        ws3.column_dimensions["C"].width = 10

    wb.save(out_path)
    print(f"\nExcel 报告已保存: {out_path}")


def main():
    parser = argparse.ArgumentParser(description="抗磨损动量 影子盘口径回测")
    parser.add_argument("--start", default="2024-01-02", help="回测起始日")
    parser.add_argument("--end", default=None, help="回测结束日 (默认库内最新)")
    parser.add_argument("--capital", type=float, default=None, help="单一本金")
    parser.add_argument("--capitals", default="20000,100000,1000000",
                        help="多本金逗号分隔, 默认 2万/10万/100万")
    parser.add_argument("--exclude-chinext", action="store_true", help="排除创业板")
    parser.add_argument("--exclude-star", action="store_true", help="排除科创板")
    args = parser.parse_args()

    end = args.end or latest_trade_date()
    start = args.start
    if args.capital:
        capitals = [float(args.capital)]
    else:
        capitals = [float(x.strip()) for x in args.capitals.split(",") if x.strip()]

    params = mr.effective_params({
        "exclude_chinext": bool(args.exclude_chinext),
        "exclude_star": bool(args.exclude_star),
    })

    print("=" * 100)
    print("  抗磨损动量 · 影子盘口径回测")
    print("=" * 100)
    print(f"  区间: {start} ~ {end}")
    print(f"  本金: {', '.join(f'{c:,.0f}' for c in capitals)}")
    print(f"  参数: top_n={params['top_n']} rebalance={params['rebalance_days']}d "
          f"trail={params['trail_stop_pct']} hard={params['hard_stop_pct']} "
          f"market_ma={params['market_ma']} buffer={params['hold_buffer']}")
    print(f"  板块: 创业板排除={params['exclude_chinext']} 科创板排除={params['exclude_star']}")

    t0 = time.time()
    warmup = f"{int(start[:4]) - 1}-07-01"
    print(f"\n[1/3] 加载数据 (warmup={warmup})...")
    dl = DataLoader(backtest.DB_PATH, start, end, warmup)
    dl.load()
    print(f"[2/3] 预计算指标...")
    ie = IndicatorEngine(dl)
    ie.precompute_all()
    _SIGNAL_CACHE.clear()

    print(f"[3/3] 加载大盘择时 (沪深300 MA{params['market_ma']})...")
    market_ok = load_market_filter(
        backtest.DB_PATH, ma_window=int(params.get("market_ma") or 20)
    )
    if market_ok is None:
        print("  警告: 无 index_daily 数据, 关闭大盘择时")
    else:
        print(f"  择时日历: {len(market_ok)} 日")

    results = []
    for cap in capitals:
        label = f"抗磨损动量 {cap/10000:.0f}万" if cap >= 10000 else f"抗磨损动量 {cap:.0f}"
        print(f"\n  运行 {label} ...")
        t1 = time.time()
        # 每档本金独立缓存? 信号与资金无关, 共用 _SIGNAL_CACHE
        engine = MRBacktester(dl, ie, cap, params=params, label=label, market_ok=market_ok)
        r = engine.run()
        results.append(r)
        m = r["metrics"]
        print(f"    完成 {time.time()-t1:.0f}s | 收益 {m.get('total_return', 0):+.2f}% "
              f"回撤 {m.get('max_drawdown', 0):+.2f}% 交易 {m.get('trades', 0)}")

    print_result(f"抗磨损动量 {start[:7]}~{end[:7]}", results)

    stamp = datetime.now().strftime("%Y%m%d")
    out = os.path.join(REPORTS_DIR, f"抗磨损动量回测_{start[:7]}_{end[:7]}_{stamp}.xlsx")
    save_report(results, start, end, out)
    print(f"\n总耗时 {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
