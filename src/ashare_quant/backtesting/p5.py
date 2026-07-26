"""
P5 组合策略回测 — 逐日事件驱动引擎

与现有 vectorbt 周频引擎的区别 (回测方法重新规划):
  1. 逐日循环: 持仓每天收盘检查卖点 (止损/跟踪止盈/破位), 次日开盘执行
     —— 周频引擎持仓一周内无风控, 无法表达"买卖点"
  2. 挂单机制: 卖单遇跌停/停牌自动顺延到下一可交易日; 买单只在信号次日有效 (不追旧信号)
  3. 交易明细带卖出原因 (止损/回落止盈/破位MA20/调出名单), 可分析各卖点贡献
  4. 内置对照组: P4基准 (同选股、纯周调仓、无买卖点) + 全市场等权基准
     —— 分离"选股收益"与"买卖点增益"

A股规则与现有引擎一致: T+1次日开盘执行 / 开盘涨停不买跌停不卖 /
佣金万2.5 + 印花税万5(卖) + 滑点千1 / 等权分仓 / 最多持仓10只

用法:
  python -m ashare_quant p5-backtest                      # 双周期: 2025年至今 + 2026年至今
  python -m ashare_quant p5-backtest --start 2025-01-02 --end 2026-06-30
"""

import os
import sys
import copy
import time
import bisect
import sqlite3
import argparse
from datetime import datetime
from collections import defaultdict

try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass

from ashare_quant.backtesting import classic as backtest
from ashare_quant.backtesting.classic import (
    DataLoader, IndicatorEngine,
    COMMISSION_RATE, MIN_COMMISSION, STAMP_TAX, SLIPPAGE, INITIAL_CAPITAL,
)
from ashare_quant.config.paths import REPORTS_DIR, ensure_runtime_directories
from ashare_quant.core import trading_rules as tr
from ashare_quant.strategies import p5
from ashare_quant.strategies.p5 import P5_PARAMS


# ==================== 事件驱动引擎 ====================

# 信号日快照缓存: {(date, signal_param_key): (ranked_rows, {code: (ok, reason)})}
# P5 与 P4基准 共用同一选股结果, 避免重复计算全市场指标 (内存只存排名+买点结论)
_SIGNAL_CACHE = {}


def _signal_param_key(params, equity=None):
    # equity 分桶: 小账户/大账户流动性门槛不同, 影响候选集
    eq = float(equity or 0)
    eq_bucket = "small" if 0 < eq < float(
        (params or {}).get("small_account_equity_threshold") or 50_000) else "std"
    return tuple(params.get(k) for k in (
        "max_per_industry",
        "exclude_chinext",
        "exclude_star",
        "buy_max_chg_pct",
        "buy_max_dev_ma5",
        "buy_max_3d_chg_pct",
        "buy_max_5d_chg_pct",
        "buy_max_recent_day_chg_pct",
        "min_avg_amount",
        "small_account_min_avg_amount",
        "theme_track",
        "theme_top_k",
        "theme_boost_max",
        "theme_out_penalty",
        "theme_max_per_industry",
        "skip_top_n",
    )) + (eq_bucket,)
_INDEX_MOM = None   # {date: 沪深300 60日动量%}


def load_index_momentum(db_path, index_code="sh.000300", window=60):
    """预载指数逐日60日动量 (相对强度基准), 无指数数据返回 {}"""
    global _INDEX_MOM
    if _INDEX_MOM is not None:
        return _INDEX_MOM
    conn = sqlite3.connect(db_path, timeout=10)
    try:
        rows = conn.execute(
            "SELECT date, close FROM index_daily WHERE code=? ORDER BY date",
            (index_code,)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    finally:
        conn.close()
    mom = {}
    for i in range(window, len(rows)):
        past = rows[i - window][1]
        if past and past > 0:
            mom[rows[i][0]] = (rows[i][1] / past - 1) * 100
    _INDEX_MOM = mom
    return mom


def signal_snapshot(ie, dl, d, params=None, equity=None):
    """某信号日的 P4 排名 + 每个候选的买点结论 (带缓存)

    相对强度按 沪深300 60日动量 口径 (无指数数据自动退回行业中位数)。
    equity: 账户权益, 影响小账户流动性门槛 (A6)。
    """
    params = params or P5_PARAMS
    cache_key = (d, _signal_param_key(params, equity=equity))
    if cache_key in _SIGNAL_CACHE:
        return _SIGNAL_CACHE[cache_key]
    index_mom = load_index_momentum(backtest.DB_PATH)
    indicators = ie.get_indicators(d)
    ranked = p5.p5_candidates(
        indicators, dl.name_map, dl.ind_map,
        benchmark_mom=index_mom.get(d), params=params, equity=equity)
    trigger = {row["代码"]: p5.buy_trigger(indicators.get(row["代码"], {}), params)
               for row in ranked}
    _SIGNAL_CACHE[cache_key] = (ranked, trigger)
    return ranked, trigger


# ==================== 大盘择时 ====================

def load_market_filter(db_path, index_code="sh.000300", ma_window=60):
    """大盘多空过滤: 指数收盘 >= MA60 → 允许开新仓

    返回 {date: bool}; 无指数数据返回 None (不启用过滤)。
    数据来源: index_daily 表 (python -m ashare_quant update-db --index)
    """
    conn = sqlite3.connect(db_path, timeout=10)
    try:
        rows = conn.execute(
            "SELECT date, close FROM index_daily WHERE code=? ORDER BY date",
            (index_code,)).fetchall()
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()
    if len(rows) < ma_window:
        return None
    ok = {}
    closes = []
    for d, c in rows:
        closes.append(c)
        if len(closes) < ma_window:
            ok[d] = True
        else:
            ma = sum(closes[-ma_window:]) / ma_window
            ok[d] = c >= ma
    return ok


class P5Backtester:
    """逐日事件驱动回测

    use_stops=False + use_buy_trigger=False 即为 "P4基准" 对照组:
    同样的选股与排名缓冲, 但没有任何买卖点 —— 用于分离买卖点的贡献。
    """

    def __init__(self, dl, ie, capital=INITIAL_CAPITAL, params=P5_PARAMS,
                 use_stops=True, use_buy_trigger=True, label="P5", market_ok=None,
                 eq_nav=None, signal_provider=None, cost_multiplier=1.0):
        self.dl = dl
        self.ie = ie
        self.capital = capital
        self.params = params
        self.use_stops = use_stops
        self.use_buy_trigger = use_buy_trigger
        self.label = label
        self.market_ok = market_ok   # {date: bool} 大盘多空; None=不启用
        self.eq_nav = eq_nav         # {date: 等权基准净值} 风格失效检测; None=不启用
        self.signal_provider = signal_provider
        multiplier = max(0.0, float(cost_multiplier or 0.0))
        self.commission_rate = COMMISSION_RATE * multiplier
        self.min_commission = MIN_COMMISSION * multiplier
        self.stamp_tax = STAMP_TAX * multiplier
        self.slippage = SLIPPAGE * multiplier

    # ---- 基础工具 ----

    def _limit_pct(self, code):
        num = code.split(".")[-1]
        return 0.20 if (num.startswith("3") or num.startswith("68")) else 0.10

    def _signal_snapshot(self, date):
        """研究可注入其他点时候选排名；未注入时保持P5默认行为。"""
        provider = self.signal_provider or signal_snapshot
        if provider is signal_snapshot:
            return signal_snapshot(
                self.ie, self.dl, date, self.params, equity=self.capital)
        return provider(self.ie, self.dl, date, self.params)

    def _bar_idx(self, code, d):
        """某股某日的K线索引 (精确匹配), 无该日返回 -1 (停牌/未上市)"""
        k = self.dl.kline.get(code)
        if not k:
            return -1
        i = bisect.bisect_left(k["dates"], d)
        if i < len(k["dates"]) and k["dates"][i] == d:
            return i
        return -1

    def _last_close(self, code, d, before=False):
        """<=d (before=True 时严格 <d) 的最近收盘价 (估值用)"""
        k = self.dl.kline.get(code)
        if not k:
            return 0.0
        if before:
            i = bisect.bisect_left(k["dates"], d) - 1
        else:
            i = bisect.bisect_right(k["dates"], d) - 1
        return k["closes"][i] if i >= 0 else 0.0

    def _signal_dates(self, period_weeks=None):
        """信号日: 每 rebalance_weeks 周的最后一个交易日
        rebalance_weeks=None 自动: 每周, 持仓上限<=3时双周 (与影子盘一致)"""
        weeks = self._week_buckets()
        rw = int(period_weeks or p5.regular_rebalance_weeks(self.params))
        if rw <= 1:
            return {days[-1] for days in weeks.values()}
        return {days[-1] for (_, w), days in weeks.items() if w % rw == 0}

    def _week_buckets(self):
        weeks = defaultdict(list)
        for d in self.dl.trade_dates:
            iso = datetime.strptime(d, "%Y-%m-%d").isocalendar()
            weeks[(iso[0], iso[1])].append(d)
        return weeks

    def _weekly_signal_dates(self):
        """每周最后一个交易日, 供自适应调仓判断候选日。"""
        return {days[-1] for days in self._week_buckets().values()}

    # ---- 主循环 ----

    def run(self):
        params = self.params
        max_pos = params["max_positions"]
        # 持仓层行业上限: 规则 A5 默认1; 小持仓强制1
        if params.get("theme_cap_force_one", True) or max_pos <= 3:
            per_industry = 1
        else:
            per_industry = params["max_per_industry"]
        trade_dates = self.dl.trade_dates
        signal_dates = self._signal_dates()
        weekly_signal_dates = self._weekly_signal_dates()

        cash = self.capital
        positions = {}      # code -> {entry_price, entry_date, shares, peak_close, rank}
        pending_sells = {}  # code -> reason (跌停/停牌自动顺延)
        pending_buys = []   # [(code, rank)] 仅信号次日有效
        nav_history = []
        trades = []         # 已平仓交易明细
        style_fail_weeks = 0  # 风格失效降仓的信号周数
        last_rebalance_date = None
        day_open_nav = self.capital  # 日初净值 (用于日亏停买)

        for d in trade_dates:
            # 日初净值: 用昨日收盘权益
            if nav_history:
                day_open_nav = nav_history[-1][1]
            else:
                day_open_nav = cash + sum(
                    p["shares"] * self._last_close(c, d, before=True)
                    for c, p in positions.items())

            # ===== 1. 开盘执行卖单 (先卖后买, 卖出资金当日可用) =====
            for code in list(pending_sells.keys()):
                pos = positions.get(code)
                if not pos:
                    pending_sells.pop(code, None)
                    continue
                # A1 T+1
                if not tr.t1_can_sell(pos.get("entry_date"), d):
                    continue
                i = self._bar_idx(code, d)
                if i < 0:
                    continue                    # 停牌, 顺延
                k = self.dl.kline[code]
                o = k["opens"][i]
                prev_c = k["closes"][i - 1] if i > 0 else o
                if o <= 0 or prev_c <= 0:
                    continue
                lp = self._limit_pct(code)
                if o <= prev_c * (1 - lp) + 0.01:
                    continue                    # 开盘跌停卖不出, 顺延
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
                # 用开盘时点权益估算目标仓位 (持仓按前收估值, 避免用到当日收盘)
                equity = cash + sum(p["shares"] * self._last_close(c, d, before=True)
                                    for c, p in positions.items())
                consec = tr.count_consecutive_losses([t["ret_pct"] for t in trades])
                stop_new = tr.daily_loss_hit(
                    day_open_nav, equity,
                    daily_loss_stop=float(params.get("daily_loss_stop") or 0.03))
                for code, rank in pending_buys:
                    if stop_new:
                        break
                    if len(positions) >= max_pos:
                        break
                    if code in positions:
                        continue
                    i = self._bar_idx(code, d)
                    if i < 0:
                        continue                # 停牌, 放弃 (下周再看)
                    k = self.dl.kline[code]
                    o = k["opens"][i]
                    prev_c = k["closes"][i - 1] if i > 0 else 0
                    if o <= 0 or prev_c <= 0:
                        continue
                    lp = self._limit_pct(code)
                    if o >= prev_c * (1 + lp) - 0.01:
                        continue                # 开盘涨停买不进, 放弃
                    px = o * (1 + self.slippage)
                    pos_notional = sum(
                        p["shares"] * self._last_close(c, d, before=True)
                        for c, p in positions.items())
                    if params.get("use_risk_sizing", True):
                        shares, size_st, _ = tr.compute_buy_shares(
                            equity, cash, px, params,
                            stop_loss_pct=params.get("stop_loss_pct", -12.0),
                            max_positions=max_pos,
                            positions_notional=pos_notional,
                            consecutive_losses=consec,
                            regime_label="UNKNOWN",  # 回测逐日体制可选扩展; 大盘闸门见 market_ok
                            commission_rate=self.commission_rate,
                            min_commission=self.min_commission,
                        )
                        if size_st != tr.OK:
                            continue
                    else:
                        pos_fraction = float(params.get("position_fraction", 1.0) or 1.0)
                        budget = min(equity / max_pos * pos_fraction, cash)
                        shares = int(budget / (px * (1 + self.commission_rate)) / 100) * 100
                        while shares >= 100 and shares * px + max(
                                shares * px * self.commission_rate, self.min_commission) > cash:
                            shares -= 100
                        if shares < 100:
                            tol = params.get("budget_tolerance", 1.0)
                            lot = px * 100
                            if (tol > 1.0 and lot <= equity / max_pos * tol
                                    and lot + max(lot * self.commission_rate, self.min_commission) <= cash):
                                shares = 100
                        if shares < 100:
                            continue
                    cost = shares * px
                    fee = max(cost * self.commission_rate, self.min_commission)
                    cash -= cost + fee
                    positions[code] = {
                        "entry_price": px, "entry_date": d, "shares": shares,
                        "entry_fee": fee, "peak_close": 0.0, "rank": rank,
                    }
                pending_buys = []               # 买单仅当日有效

            # ===== 3. 收盘: 更新持仓高点 + 检查卖点 =====
            for code, pos in positions.items():
                i = self._bar_idx(code, d)
                if i < 0:
                    continue                    # 停牌日不判卖点
                k = self.dl.kline[code]
                c = k["closes"][i]
                if c <= 0:
                    continue
                pos["peak_close"] = max(pos["peak_close"], c)
                if not self.use_stops or code in pending_sells:
                    continue
                ma20 = None
                p = self.ie.precomputed.get(code)
                if p:
                    ma20 = p["ma20"][i] if i < len(p["ma20"]) else None
                vol_today = k["volumes"][i] if i < len(k["volumes"]) else None
                vol_ma5 = (sum(k["volumes"][i - 5:i]) / 5) if i >= 5 else None
                reason = p5.sell_signal(pos["entry_price"], pos["peak_close"], c, ma20,
                                        params, vol_today=vol_today, vol_ma5=vol_ma5)
                if reason:
                    pending_sells[code] = reason

            # ===== 4. 周信号日: 选股 + 调仓决策 (收盘后) =====
            market_allows_buy = self.market_ok is None or self.market_ok.get(d, True)
            if params.get("market_exit") and not market_allows_buy:
                for code in positions:
                    if code not in pending_sells:
                        pending_sells[code] = "大盘弱势"
            if params.get("rebalance_mode") == "adaptive":
                regular_due = d in signal_dates
                special_due, _ = p5.rebalance_due(
                    d, last_rebalance_date, bool(positions),
                    market_ok=market_allows_buy, params=params)
                is_signal_day = d in weekly_signal_dates and (regular_due or special_due)
                if regular_due and not market_allows_buy and not positions:
                    is_signal_day = False
            else:
                is_signal_day = d in signal_dates

            if is_signal_day:
                last_rebalance_date = d
                ranked, trigger = self._signal_snapshot(d)
                rank_map = {row["代码"]: idx for idx, row in enumerate(ranked)}

                # 4a. 调出名单: 排名跌出缓冲带后, 再确认趋势是否转弱
                for code in positions:
                    if code in pending_sells:
                        continue
                    i = self._bar_idx(code, d)
                    if i < 0:
                        continue
                    k = self.dl.kline[code]
                    close_d = k["closes"][i]
                    ma20 = None
                    p = self.ie.precomputed.get(code)
                    if p:
                        ma20 = p["ma20"][i] if i < len(p["ma20"]) else None
                    reason = p5.rank_exit_signal(
                        rank_map.get(code, 10 ** 9), close_d, ma20,
                        entry_price=positions[code]["entry_price"], params=params)
                    if reason:
                        pending_sells[code] = reason

                # 4b. 风格失效检测: 等权基准60日跑赢超阈值 且 本策略自身在亏 → 降仓
                #     (只跑输不亏钱是"少赚", 不是失效; 加自身亏损条件避免牛市误触发)
                effective_max = max_pos
                if self.eq_nav and len(nav_history) >= 60:
                    d60, nav60 = nav_history[-60]
                    nav_now = cash + sum(p["shares"] * self._last_close(c, d)
                                         for c, p in positions.items())
                    eq_then, eq_now = self.eq_nav.get(d60), self.eq_nav.get(d)
                    if eq_then and eq_now and nav60 > 0:
                        p5_60d = (nav_now / nav60 - 1) * 100
                        gap = (eq_now / eq_then - 1) * 100 - p5_60d
                        if gap > params.get("style_fail_gap", 15.0) and p5_60d < 0:
                            effective_max = min(max_pos, params.get("style_fail_max_pos", 5))
                            style_fail_weeks += 1

                # 4c. 大盘择时: 指数弱势时不开新仓 (已有持仓照常按卖点管理)
                if not market_allows_buy:
                    pending_buys = []
                    nav = cash + sum(p["shares"] * self._last_close(c, d)
                                     for c, p in positions.items())
                    nav_history.append((d, round(nav, 2)))
                    continue

                # 4d. 补仓: 保留仓 + 新候选, 行业上限约束
                kept = [c for c in positions if c not in pending_sells]
                industry_counts = defaultdict(int)
                for c in kept:
                    industry_counts[self.dl.ind_map.get(c, "")] += 1
                slots = max(0, effective_max - len(kept))
                buys = []
                skip_top = int(params.get("skip_top_n", 0) or 0)
                # 一手可负担预筛: 买不起1手的候选直接跳过, 排名顺延到买得起的票
                # (否则小资金下高价票占住买单, 次日 shares<100 失败, 仓位空转一周)
                nav_est = cash + sum(p["shares"] * self._last_close(c, d)
                                     for c, p in positions.items())
                pos_fraction = float(params.get("position_fraction", 1.0) or 1.0)
                slot_budget = (nav_est / max_pos * pos_fraction * params.get("budget_tolerance", 1.0)
                               if max_pos else 0)
                stop_pct = abs(float(params.get("stop_loss_pct") or 12.0)) / 100.0
                consec = tr.count_consecutive_losses([t["ret_pct"] for t in trades])
                R_eff = tr.effective_R(
                    float(params.get("risk_per_trade_R") or 0.015), consec,
                    cut_n=int(params.get("consecutive_loss_cut_N") or 4),
                    mult=float(params.get("consecutive_loss_R_multiplier") or 0.5),
                    max_R=float(params.get("max_R") or 0.02),
                )
                r_cap = (nav_est * R_eff / stop_pct) if stop_pct > 0 else slot_budget
                afford_cap = max(slot_budget, r_cap) if params.get("use_risk_sizing", True) \
                    else slot_budget
                for idx, row in enumerate(ranked):
                    if slots <= 0:
                        break
                    if idx < skip_top:
                        continue          # 跳过最前排名 (动量过热反转区)
                    code = row["代码"]
                    if code in positions or any(code == b[0] for b in buys):
                        continue
                    close_d = self._last_close(code, d)
                    if close_d <= 0 or close_d * 100 > afford_cap:
                        continue
                    industry = self.dl.ind_map.get(code, "")
                    if industry_counts[industry] >= per_industry:
                        continue
                    if self.use_buy_trigger:
                        ok, _ = trigger.get(code, (False, ""))
                        if not ok:
                            continue
                    buys.append((code, idx))
                    industry_counts[industry] += 1
                    slots -= 1
                pending_buys = buys

            # ===== 5. 收盘估值 =====
            nav = cash + sum(p["shares"] * self._last_close(c, d) for c, p in positions.items())
            nav_history.append((d, round(nav, 2)))

        # ===== 期末未平仓: 按最后收盘估值入交易表 (标记未平仓, 不计胜率) =====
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
                "ret_pct": round(pnl / (entry_amt + pos["entry_fee"]) * 100, 2) if entry_amt > 0 else 0,
                "hold_days": self._hold_days(pos["entry_date"], last_d) if last_d else 0,
                "reason": "持有中",
                "entry_fee": round(pos["entry_fee"], 2),
                "peak_close": round(pos["peak_close"], 3),
            })

        metrics = calc_metrics(nav_history, trades, self.capital)
        metrics["style_fail_weeks"] = style_fail_weeks
        return {
            "label": self.label,
            "nav_history": nav_history,
            "trades": trades,
            "open_positions": open_positions,
            "final_cash": round(cash, 2),
            "pending_buys": [c for c, _ in pending_buys],
            "pending_sells": dict(pending_sells),
            "metrics": metrics,
        }

    def _hold_days(self, d1, d2):
        td = self.dl.trade_dates
        i1 = bisect.bisect_left(td, d1)
        i2 = bisect.bisect_left(td, d2)
        return max(0, i2 - i1)


# ==================== 指标计算 ====================

def calc_metrics(nav_history, trades, capital):
    navs = [v for _, v in nav_history]
    if not navs:
        return {}
    final = navs[-1]
    n = len(navs)
    total_return = (final / capital - 1) * 100
    ann_return = ((final / capital) ** (252.0 / n) - 1) * 100 if n > 0 else 0

    rets = [(navs[i] / navs[i - 1] - 1) for i in range(1, n) if navs[i - 1] > 0]
    if rets:
        mean_r = sum(rets) / len(rets)
        var_r = sum((r - mean_r) ** 2 for r in rets) / len(rets)
        std_r = var_r ** 0.5
        rf_daily = (1 + 0.02) ** (1 / 252) - 1
        sharpe = (mean_r - rf_daily) / std_r * (252 ** 0.5) if std_r > 0 else 0
        downside = [r for r in rets if r < 0]
        if len(downside) > 1:
            dmean = sum(downside) / len(downside)
            dstd = (sum((r - dmean) ** 2 for r in downside) / len(downside)) ** 0.5
            sortino = (mean_r - rf_daily) / dstd * (252 ** 0.5) if dstd > 0 else 0
        else:
            sortino = 0
    else:
        sharpe = sortino = 0

    peak = navs[0]
    max_dd = 0.0
    for v in navs:
        peak = max(peak, v)
        if peak > 0:
            max_dd = min(max_dd, (v / peak - 1) * 100)
    calmar = ann_return / abs(max_dd) if max_dd != 0 else 0

    closed = [t for t in trades]
    wins = [t for t in closed if t["ret_pct"] > 0]
    losses = [t for t in closed if t["ret_pct"] <= 0]
    win_rate = len(wins) / len(closed) * 100 if closed else 0
    avg_win = sum(t["ret_pct"] for t in wins) / len(wins) if wins else 0
    avg_loss = abs(sum(t["ret_pct"] for t in losses) / len(losses)) if losses else 0
    plr = avg_win / avg_loss if avg_loss > 0 else 0
    avg_hold = sum(t["hold_days"] for t in closed) / len(closed) if closed else 0

    reason_stat = defaultdict(lambda: [0, 0.0])   # reason -> [次数, 平均收益%]
    for t in closed:
        reason_stat[t["reason"]][0] += 1
        reason_stat[t["reason"]][1] += t["ret_pct"]
    reasons = {r: {"count": c, "avg_ret": round(s / c, 2)} for r, (c, s) in reason_stat.items()}

    return {
        "final_nav": round(final, 0),
        "total_return": round(total_return, 2),
        "ann_return": round(ann_return, 2),
        "sharpe": round(sharpe, 2),
        "sortino": round(sortino, 2),
        "max_drawdown": round(max_dd, 2),
        "calmar": round(calmar, 2),
        "win_rate": round(win_rate, 2),
        "profit_loss_ratio": round(plr, 2),
        "trades": len(closed),
        "avg_hold_days": round(avg_hold, 1),
        "reasons": reasons,
    }


# ==================== 等权基准 ====================

def equal_weight_benchmark(dl, capital):
    """全市场等权日收益累积 (估算选股/择时的超额来源)"""
    trade_dates = dl.trade_dates
    # 预构建 {code: (dates, closes)} 游标, 逐日算全市场平均收益
    nav = capital
    nav_history = []
    cursors = {}
    for code, k in dl.kline.items():
        cursors[code] = (k["dates"], k["closes"])
    prev_close_cache = {}
    for d in trade_dates:
        rets = []
        for code, (dates, closes) in cursors.items():
            i = bisect.bisect_left(dates, d)
            if i >= len(dates) or dates[i] != d or i == 0:
                continue
            pc, c = closes[i - 1], closes[i]
            if pc > 0 and c > 0:
                rets.append(c / pc - 1)
        day_ret = sum(rets) / len(rets) if rets else 0.0
        nav *= (1 + day_ret)
        nav_history.append((d, round(nav, 2)))
    return {
        "label": "等权基准",
        "nav_history": nav_history,
        "trades": [], "open_positions": [],
        "metrics": calc_metrics(nav_history, [], capital),
    }


# ==================== 报告 ====================

def print_result(period_label, results):
    print(f"\n{'=' * 96}")
    print(f"  {period_label}")
    print("=" * 96)
    print(f"  {'方案':<22} {'期末净值':>10} {'收益率':>9} {'年化':>9} {'回撤':>8} "
          f"{'夏普':>6} {'胜率':>7} {'盈亏比':>7} {'交易':>5} {'均持仓日':>7}")
    print("  " + "-" * 94)
    for r in results:
        m = r["metrics"]
        print(f"  {r['label']:<22} {m['final_nav']:>10,.0f} {m['total_return']:>+8.2f}% "
              f"{m['ann_return']:>+8.2f}% {m['max_drawdown']:>+7.2f}% {m['sharpe']:>6.2f} "
              f"{m.get('win_rate', 0):>6.1f}% {m.get('profit_loss_ratio', 0):>7.2f} "
              f"{m.get('trades', 0):>5} {m.get('avg_hold_days', 0):>7.1f}")

    # 卖出原因分解 (仅 P5)
    for r in results:
        reasons = r["metrics"].get("reasons")
        if reasons and r["label"].startswith("P5"):
            print(f"\n  [{r['label']}] 卖出原因分解:")
            for reason, s in sorted(reasons.items(), key=lambda x: -x[1]["count"]):
                print(f"    {reason:<10} {s['count']:>4} 笔, 平均收益 {s['avg_ret']:>+7.2f}%")
            sfw = r["metrics"].get("style_fail_weeks", 0)
            if sfw:
                print(f"    [风格失效降仓] 触发 {sfw} 个信号周 (等权60日跑赢超15点 → 上限降至5只)")


def save_excel(all_results, out_path):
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

    # Sheet 1: 指标对比
    ws = wb.active
    ws.title = "指标对比"
    ws.append(["周期", "方案", "期末净值", "总收益%", "年化%", "夏普", "Sortino",
               "最大回撤%", "Calmar", "胜率%", "盈亏比", "交易数", "平均持仓日"])
    style_hdr(ws, "C00000")
    for period_label, results in all_results:
        for r in results:
            m = r["metrics"]
            ws.append([period_label, r["label"], m.get("final_nav"), m.get("total_return"),
                       m.get("ann_return"), m.get("sharpe"), m.get("sortino"),
                       m.get("max_drawdown"), m.get("calmar"), m.get("win_rate"),
                       m.get("profit_loss_ratio"), m.get("trades"), m.get("avg_hold_days")])
    for i, w in enumerate([16, 22, 12, 10, 10, 8, 8, 11, 8, 8, 8, 8, 11], 1):
        ws.column_dimensions[chr(64 + i)].width = w

    # Sheet 2+: 每周期 P5 交易明细
    for period_label, results in all_results:
        p5r = next((r for r in results if r["label"].startswith("P5")), None)
        if not p5r:
            continue
        ws2 = wb.create_sheet(f"交易-{period_label[:12]}")
        ws2.append(["代码", "名称", "买入日", "买入价", "卖出日", "卖出价",
                    "股数", "盈亏", "收益%", "持仓日", "卖出原因"])
        style_hdr(ws2, "4472C4")
        for t in p5r["trades"] + p5r["open_positions"]:
            ws2.append([t["code"], t["name"], t["entry_date"], t["entry_price"],
                        t["exit_date"], t["exit_price"], t["shares"], t["pnl"],
                        t["ret_pct"], t["hold_days"], t["reason"]])
        for i, w in enumerate([12, 10, 11, 9, 11, 9, 8, 11, 9, 8, 11], 1):
            ws2.column_dimensions[chr(64 + i)].width = w

    # Sheet: 净值曲线
    for period_label, results in all_results:
        ws3 = wb.create_sheet(f"净值-{period_label[:12]}")
        ws3.append(["日期"] + [r["label"] for r in results])
        style_hdr(ws3, "548235")
        if results:
            dates = [d for d, _ in results[0]["nav_history"]]
            nav_maps = [dict(r["nav_history"]) for r in results]
            for d in dates:
                ws3.append([d] + [nm.get(d, "") for nm in nav_maps])
        ws3.column_dimensions["A"].width = 12
        for i in range(2, 2 + len(results)):
            ws3.column_dimensions[chr(64 + i)].width = 16

    wb.save(out_path)
    print(f"\nExcel 报告已保存: {out_path}")


# ==================== 参数扫描 ====================

def sweep_configs():
    """候选参数组: 验证卖点松紧对动量组合的影响, 防止拍脑袋定参"""
    base = dict(P5_PARAMS)

    def cfg(label, trigger=True, **over):
        p = dict(base)
        p.update(over)
        return {"label": label, "params": p, "use_stops": True, "use_buy_trigger": trigger}

    return [
        {"label": "P4基准(无买卖点)", "params": dict(base), "use_stops": False, "use_buy_trigger": False},
        cfg("v1原始(紧): SL-8/T-12/破位-3", stop_loss_pct=-8, trail_stop_pct=-12,
            trail_arm_pct=0, ma20_break_pct=-3, buy_max_dev_ma5=7),
        cfg("SL-12 T-12@10 +破位-8 (默认)"),
        cfg("SL-12 T-12@10 无触发", trigger=False),
        cfg("SL-12 T-12@10 无破位", ma20_break_pct=None),
        cfg("SL-12 T-15@15 (旧默认)", trail_arm_pct=15, trail_stop_pct=-15),
        cfg("SL-15 T-20@20 (更宽)", stop_loss_pct=-15, trail_stop_pct=-20, trail_arm_pct=20),
        cfg("SL-15 仅灾难止损", stop_loss_pct=-15, trail_stop_pct=-99, trail_arm_pct=999),
        cfg("SL-10 T-12@10 (偏紧)", stop_loss_pct=-10, trail_stop_pct=-12, trail_arm_pct=10),
    ]


def run_sweep(dl, ie, capital, periods, base_dl):
    print("\n[参数扫描] 共 %d 个配置 × %d 个周期" % (len(sweep_configs()), len(periods)))
    for start, pend in periods:
        label = f"{start[:7]}~{pend[:7]}"
        pdl = make_period_loader(base_dl, start, pend)
        results = []
        for c in sweep_configs():
            eng = P5Backtester(pdl, ie, capital, params=c["params"],
                               use_stops=c["use_stops"], use_buy_trigger=c["use_buy_trigger"],
                               label=c["label"])
            results.append(eng.run())
        results.append(equal_weight_benchmark(pdl, capital))
        print_result(f"参数扫描: {label}", results)


# ==================== 月度再校准 (机器提议, 人拍板) ====================

def run_recalibrate(capital):
    """再校准流程:
      1. 训练期 (2025-01-02 ~ 3个月前) 上跑全部 sweep 配置
      2. 验证期 (最近3个月, 未参与选参) 上复核
      3. 输出报告到 reports/, 给出建议 —— 不自动修改 P5_PARAMS

    防过拟合纪律: 只信验证期表现; 交易数<15 的配置不采纳。
    """
    from datetime import timedelta
    end = latest_trade_date()
    end_d = datetime.strptime(end, "%Y-%m-%d")
    val_start = (end_d - timedelta(days=92)).strftime("%Y-%m-%d")
    train_start, train_end = "2025-01-02", (
        datetime.strptime(val_start, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")

    print("=" * 96)
    print("  P5 参数再校准 (walk-forward)")
    print("=" * 96)
    print(f"  训练期: {train_start} ~ {train_end}  (选参)")
    print(f"  验证期: {val_start} ~ {end}  (样本外复核)")

    warmup = f"{int(train_start[:4]) - 1}-07-01"
    dl = DataLoader(backtest.DB_PATH, train_start, end, warmup)
    dl.load()
    ie = IndicatorEngine(dl)
    ie.precompute_all()

    train_dl = make_period_loader(dl, train_start, train_end)
    val_dl = make_period_loader(dl, val_start, end)

    rows = []
    configs = sweep_configs()
    for i, c in enumerate(configs, 1):
        print(f"  [{i}/{len(configs)}] {c['label']}")
        tr = P5Backtester(train_dl, ie, capital, params=c["params"],
                          use_stops=c["use_stops"], use_buy_trigger=c["use_buy_trigger"],
                          label=c["label"]).run()["metrics"]
        va = P5Backtester(val_dl, ie, capital, params=c["params"],
                          use_stops=c["use_stops"], use_buy_trigger=c["use_buy_trigger"],
                          label=c["label"]).run()["metrics"]
        rows.append((c["label"], tr, va))

    # 当前默认配置 = "SL-12 T-12@10 +破位-8 (默认)"
    cur = next((r for r in rows if "默认" in r[0]), None)
    # 候选: 验证期夏普最高且交易数>=15 的配置
    valid = [r for r in rows if r[2].get("trades", 0) >= 15]
    best = max(valid, key=lambda r: r[2].get("sharpe", -9)) if valid else None

    lines = []
    lines.append(f"P5 参数再校准报告  (生成: {end})")
    lines.append(f"训练期: {train_start} ~ {train_end}   验证期: {val_start} ~ {end}")
    lines.append("")
    lines.append(f"{'配置':<28} {'训练收益%':>9} {'训练夏普':>8} | {'验证收益%':>9} {'验证夏普':>8} {'验证回撤%':>9} {'验证交易':>7}")
    lines.append("-" * 92)
    for label, tr, va in rows:
        lines.append(f"{label:<28} {tr.get('total_return', 0):>+9.2f} {tr.get('sharpe', 0):>8.2f} | "
                     f"{va.get('total_return', 0):>+9.2f} {va.get('sharpe', 0):>8.2f} "
                     f"{va.get('max_drawdown', 0):>+9.2f} {va.get('trades', 0):>7}")
    lines.append("")
    if cur and best:
        if best[0] == cur[0]:
            lines.append(f"结论: 当前默认参数在验证期仍是最优 (夏普 {cur[2].get('sharpe')}), 无需调整。")
        else:
            lines.append(f"提示: 验证期最优为 [{best[0]}] (夏普 {best[2].get('sharpe')} vs 当前 {cur[2].get('sharpe')})。")
            lines.append(f"      如连续两次再校准都指向同一配置, 再考虑修改 strategy_p5.P5_PARAMS —— 单次领先可能是噪音。")
    lines.append("")
    lines.append("纪律: 本报告仅提示, 不自动修改参数; 交易数<15 的配置不采纳。")

    report = "\n".join(lines)
    print("\n" + report)
    ensure_runtime_directories()
    reports_dir = REPORTS_DIR
    out = os.path.join(reports_dir, f"P5参数再校准_{end.replace('-', '')}.txt")
    with open(out, "w", encoding="utf-8") as f:
        f.write(report)
    print(f"\n报告已保存: {out}")


# ==================== Web 调用入口 ====================

def run_web_backtest(start, end, capital=INITIAL_CAPITAL, progress_cb=None):
    """供 Web 服务调用: 指定区间跑 P5 事件驱动回测, 返回结构化结果 + 逐笔交易流水

    返回格式与 backtest.run_backtest 兼容 (strategies 列表含 nav/dates),
    额外带 trades: 按时间排序的交易事件流 (买入/卖出/原因/盈亏)。
    """
    def cb(phase, pct, msg):
        if progress_cb:
            progress_cb(phase, pct, msg)

    t0 = time.time()
    warmup = f"{int(start[:4]) - 1}-07-01"
    cb("load", 5, f"加载数据 {start} ~ {end}")
    dl = DataLoader(backtest.DB_PATH, start, end, warmup)
    dl.load()

    cb("indicator", 30, "预计算指标")
    ie = IndicatorEngine(dl)
    ie.precompute_all()
    _SIGNAL_CACHE.clear()   # web 常驻进程: 每次回放重算信号, 避免陈旧缓存

    cb("backtest", 60, "逐日回放 P5 策略 (含大盘择时/P4基准/等权对照)")
    params = p5.effective_params()
    market_ok = load_market_filter(
        backtest.DB_PATH,
        ma_window=int(params.get("market_ma_window", 60) or 60),
    )
    pdl = make_period_loader(dl, start, end)
    results = run_period(pdl, ie, capital, market_ok=market_ok, params=params)

    cb("report", 90, "整理结果")
    id_map = {"P5 组合(买卖点)": "P5", "P5+大盘择时": "P5T",
              "P4基准(纯周调仓)": "P4B", "等权基准": "等权"}
    strategies = []
    for r in results:
        m = r["metrics"]
        navs = r["nav_history"]
        strategies.append({
            "id": id_map.get(r["label"], r["label"]), "name": r["label"], "category": "P5回放",
            "final_nav": m.get("final_nav", capital),
            "total_return": m.get("total_return", 0),
            "sharpe": m.get("sharpe", 0), "sortino": m.get("sortino", 0),
            "max_drawdown": m.get("max_drawdown", 0), "calmar": m.get("calmar", 0),
            "win_rate": m.get("win_rate", 0),
            "profit_loss_ratio": m.get("profit_loss_ratio", 0),
            "trades": m.get("trades", 0),
            "nav": [round(v / capital, 4) for _, v in navs],
            "dates": [d for d, _ in navs],
        })

    # 交易事件流: 取 P5+大盘择时 (推荐模式); 无指数数据时回退 P5
    tv = next((r for r in results if r["label"] == "P5+大盘择时"), results[0])
    events = []
    for t in tv["trades"] + tv["open_positions"]:
        events.append({
            "date": t["entry_date"], "action": "买入", "code": t["code"], "name": t["name"],
            "price": t["entry_price"], "shares": t["shares"], "reason": "P5信号",
            "pnl": None, "ret_pct": None,
        })
        events.append({
            "date": t["exit_date"] or "(持有中)", "action": "卖出" if t["exit_date"] else "持有中",
            "code": t["code"], "name": t["name"],
            "price": t["exit_price"], "shares": t["shares"], "reason": t["reason"],
            "pnl": t["pnl"], "ret_pct": t["ret_pct"],
        })
    events.sort(key=lambda e: (e["date"] if e["date"] != "(持有中)" else "9999", e["action"]))

    cb("done", 100, f"完成, 耗时 {time.time()-t0:.1f}s")
    return {
        "strategies": strategies,
        "nav_dates": strategies[0]["dates"] if strategies else [],
        "start": start, "end": end, "capital": capital,
        "elapsed": round(time.time() - t0, 1),
        "trades": events,
        "trades_source": tv["label"],
    }


# ==================== 主入口 ====================

def make_period_loader(base_dl, start, end):
    dl = copy.copy(base_dl)
    dl.backtest_start = start
    dl.backtest_end = end
    dl.trade_dates = [d for d in base_dl.trade_dates if start <= d <= end]
    return dl


def run_period(dl, ie, capital, market_ok=None, params=None):
    results = []
    params = params or p5.effective_params()
    t0 = time.time()
    print("  计算全市场等权基准 (兼作风格失效检测基准)...")
    bench = equal_weight_benchmark(dl, capital)
    eq_nav = dict(bench["nav_history"])

    print("  运行 P5 组合策略 (买卖点+风格检测)...")
    engine = P5Backtester(dl, ie, capital, use_stops=True, use_buy_trigger=True,
                          label="P5 组合(买卖点)", eq_nav=eq_nav, params=params)
    results.append(engine.run())
    print(f"    完成 ({time.time()-t0:.0f}s)")

    if market_ok is not None:
        print(f"  运行 P5+大盘择时 (指数<MA{int(params.get('market_ma_window', 60) or 60)}停开新仓)...")
        timing = P5Backtester(dl, ie, capital, use_stops=True, use_buy_trigger=True,
                              label="P5+大盘择时", market_ok=market_ok, eq_nav=eq_nav,
                              params=params)
        results.append(timing.run())

    print("  运行 P4基准 (纯周调仓, 无买卖点)...")
    base = P5Backtester(dl, ie, capital, use_stops=False, use_buy_trigger=False,
                        label="P4基准(纯周调仓)", params=params)
    results.append(base.run())

    results.append(bench)
    return results


def latest_trade_date():
    import sqlite3
    conn = sqlite3.connect(backtest.DB_PATH, timeout=30)
    try:
        return conn.execute("SELECT MAX(date) FROM kline_daily").fetchone()[0]
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="P5 组合策略回测 (事件驱动)")
    parser.add_argument("--start", default=None, help="单周期模式: 起始日期")
    parser.add_argument("--end", default=None, help="单周期模式: 结束日期")
    parser.add_argument("--capital", type=float, default=INITIAL_CAPITAL)
    parser.add_argument("--sweep", action="store_true", help="参数扫描模式")
    parser.add_argument("--recalibrate", action="store_true",
                        help="再校准模式: 训练期选参 + 近3月样本外验证, 出报告(不自动改参数)")
    args = parser.parse_args()

    if args.recalibrate:
        run_recalibrate(args.capital)
        return

    end = args.end or latest_trade_date()
    if args.start:
        periods = [(args.start, end)]
    else:
        periods = [("2025-01-02", end), ("2026-01-02", end)]

    load_start = min(p[0] for p in periods)
    warmup = f"{int(load_start[:4]) - 1}-07-01"

    print("=" * 96)
    print("  P5 组合策略回测 — 逐日事件驱动引擎")
    print("=" * 96)
    print(f"  选股: P4多因子排名 (行业上限{P5_PARAMS['max_per_industry']}只, 前{P5_PARAMS['hold_rank_buffer']}名缓冲)")
    print(f"  买点: 站上MA20 + 当日涨幅<{P5_PARAMS['buy_max_chg_pct']}% + 偏离MA5<{P5_PARAMS['buy_max_dev_ma5']}%")
    print(f"  卖点: 止损{P5_PARAMS['stop_loss_pct']}% / 高点回撤{P5_PARAMS['trail_stop_pct']}% / "
          f"破位MA20{P5_PARAMS['ma20_break_pct']}% / "
          f"调出名单(盈利>{P5_PARAMS['rank_exit_keep_min_profit_pct']}%且MA20上方豁免)")
    print(f"  规则: T+1开盘执行, 涨停不买跌停顺延卖, 佣金万2.5+印花税万5+滑点千1")
    print(f"  周期: {', '.join(f'{s}~{e}' for s, e in periods)}")
    print()

    t0 = time.time()
    print("[Phase 1] 数据加载")
    dl = DataLoader(backtest.DB_PATH, load_start, end, warmup)
    dl.load()

    print("\n[Phase 2] 指标预计算")
    ie = IndicatorEngine(dl)
    ie.precompute_all()

    if args.sweep:
        run_sweep(dl, ie, args.capital, periods, dl)
        print(f"\n扫描完成! 总耗时 {(time.time()-t0)/60:.1f} 分钟")
        return

    print("\n[Phase 3] 回测执行")
    params = p5.effective_params()
    market_ok = load_market_filter(
        backtest.DB_PATH,
        ma_window=int(params.get("market_ma_window", 60) or 60),
    )
    if market_ok is None:
        print("  [提示] 无指数数据, 大盘择时变体跳过 "
              "(python -m ashare_quant update-db --index 可补)")
    all_results = []
    for start, pend in periods:
        label = f"{start[:7]}~{pend[:7]}"
        print(f"\n── 周期 {label} ──")
        pdl = make_period_loader(dl, start, pend)
        results = run_period(pdl, ie, args.capital, market_ok=market_ok, params=params)
        all_results.append((label, results))

    for label, results in all_results:
        print_result(f"回测结果: {label}", results)

    ensure_runtime_directories()
    reports_dir = REPORTS_DIR
    tag = f"{periods[0][0][:7]}_{periods[-1][1][:7]}".replace("-", "")
    out_path = os.path.join(reports_dir, f"P5组合策略回测报告_{tag}.xlsx")
    save_excel(all_results, out_path)
    print(f"\n完成! 总耗时 {(time.time()-t0)/60:.1f} 分钟")


if __name__ == "__main__":
    main()
