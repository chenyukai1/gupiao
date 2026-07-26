"""
P5 影子盘 — 全自动模拟账户

作用: 每天数据更新后, 系统按 P5 信号自动维护一个虚拟账户
     (初始资金默认100万, 可在 Web 设置里改成实际本金如1万, 重置/回放后生效),
     形成「前向的真实样本外记录」—— 回测都是事后验证, 影子盘是事前记录,
     积累 3-6 个月即可知道策略真实水平, 也是健康度自检的数据来源。

规则与 p5_backtest.P5Backtester 对齐, 并叠加 TRADING_RULES_MODULE 护栏:
  - 挂单次日开盘执行 (T+1), 开盘涨停不买/跌停顺延卖
  - 每日收盘检查卖点 (止损/回落止盈/破位MA20), 周五收盘生成调仓信号
  - 成本: 佣金万2.5 + 印花税万5(卖) + 滑点千1
  - M3: R 风险仓位 ∩ 等权槽位 ∩ 总曝光/现金缓冲 ∩ 最低佣金成本门控
  - 连亏 N 笔降 R; 单日亏 daily_loss_stop 停开新仓
  - 体制 (牛/熊/震荡) 压缩 max_gross_exposure; 持仓层同行业默认 1 只

状态持久化在 a_stock.db 的 shadow_* 表, 增量处理:
  - 补处理期间的卖点检查用历史收盘价精确回放
  - 错过的历史信号日不补选股 (选股需当日全市场指标, 只在最新交易日生成)

入口: shadow_step(conn, indicators, name_map, ind_map, max_date)
     由 Web 扫描服务在每次策略扫描完成后调用。
"""

import json
import bisect
import datetime
from collections import defaultdict

from ashare_quant.backtesting.classic import (
    COMMISSION_RATE,
    MIN_COMMISSION,
    SLIPPAGE,
    STAMP_TAX,
)
from ashare_quant.core import trading_rules as tr
from ashare_quant.strategies import p5
from ashare_quant.strategies.p5 import P5_PARAMS

SHADOW_CAPITAL = 1_000_000   # 默认初始资金 (可被 p5_settings.json 的 shadow_capital 覆盖)


def configured_capital():
    """用户设置的初始资金 (p5_settings.json: shadow_capital), 未设置或非法时用默认值"""
    try:
        v = float(p5.load_settings().get("shadow_capital") or 0)
    except (TypeError, ValueError):
        v = 0.0
    return v if v > 0 else SHADOW_CAPITAL


def recommended_max_positions(capital=None):
    """按小资金验证结果给出默认持仓数建议。

    经验结论来自本地多起点回放:
      - 1.2万量级更适合 3 只
      - 2万量级在 4 只时最稳定
    更大资金仍保留原有 10 只默认, 避免无证据地改动主口径。
    """
    if capital is None:
        capital = configured_capital()
    try:
        capital = float(capital or 0)
    except (TypeError, ValueError):
        capital = 0.0
    if capital <= 0:
        return P5_PARAMS["max_positions"]
    if capital <= 8_000:
        return 2
    if capital <= 15_000:
        return 3
    if capital <= 25_000:
        return 4
    return P5_PARAMS["max_positions"]


def configured_max_positions():
    """用户设置的最大持仓数 (p5_settings.json: shadow_max_positions)

    小资金必须调低: 1万本金按10只拆每只仅1000元, 高于10元的股票连1手都买不起。
    """
    try:
        v = int(p5.load_settings().get("shadow_max_positions") or 0)
    except (TypeError, ValueError):
        v = 0
    return v if v > 0 else recommended_max_positions()


# ==================== 表结构 ====================

def ensure_tables(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS shadow_state (
            key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS shadow_positions (
            code TEXT PRIMARY KEY, entry_date TEXT, entry_price REAL,
            shares INTEGER, entry_fee REAL, peak_close REAL);
        CREATE TABLE IF NOT EXISTS shadow_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            otype TEXT, code TEXT, reason TEXT, signal_date TEXT);
        CREATE TABLE IF NOT EXISTS shadow_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT, name TEXT, entry_date TEXT, entry_price REAL,
            exit_date TEXT, exit_price REAL, shares INTEGER,
            pnl REAL, ret_pct REAL, hold_days INTEGER, reason TEXT);
        CREATE TABLE IF NOT EXISTS shadow_nav (
            date TEXT PRIMARY KEY, nav REAL, cash REAL, n_positions INTEGER);
    """)
    conn.commit()


def _get_state(conn, key, default=None):
    row = conn.execute("SELECT value FROM shadow_state WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def _set_state(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO shadow_state (key, value) VALUES (?,?)",
                 (key, str(value)))


# ==================== 工具 ====================

def _limit_pct(code):
    num = code.split(".")[-1]
    return 0.20 if (num.startswith("3") or num.startswith("68")) else 0.10


def _bars(conn, code, start, end):
    """[start, end] 区间K线 {date: (open, close, prev_close, vol, vol_ma5, ma20)}"""
    rows = conn.execute(
        "SELECT date, open, close, volume FROM kline_daily "
        "WHERE code=? AND date>=date(?, '-35 day') AND date<=? ORDER BY date",
        (code, start, end)).fetchall()
    out = {}
    for i, (d, o, c, v) in enumerate(rows):
        if d >= start:
            pc = rows[i - 1][2] if i > 0 else 0
            vols = [rows[j][3] or 0 for j in range(max(0, i - 5), i)]
            vma5 = sum(vols) / len(vols) if vols else None
            closes = [rows[j][2] or 0 for j in range(max(0, i - 19), i + 1)]
            ma20 = sum(closes) / 20 if len(closes) == 20 and all(x > 0 for x in closes) else None
            out[d] = (o or 0, c or 0, pc or 0, v or 0, vma5, ma20)
    return out


def _hold_days(conn, entry_date, exit_date):
    """交易日持仓天数, 与回测引擎口径一致。"""
    if not entry_date or not exit_date:
        return 0
    return conn.execute(
        "SELECT COUNT(DISTINCT date) FROM kline_daily WHERE date>? AND date<=?",
        (entry_date, exit_date),
    ).fetchone()[0]


def _week_end_dates(conn, start, end):
    """返回区间内每周最后一个交易日集合。"""
    rows = conn.execute(
        "SELECT date FROM kline_daily WHERE date>=? AND date<=? "
        "GROUP BY date ORDER BY date",
        (start, end),
    ).fetchall()
    weeks = {}
    for (d,) in rows:
        iso = datetime.datetime.strptime(d, "%Y-%m-%d").isocalendar()
        weeks[(iso[0], iso[1])] = d
    return set(weeks.values())


def _market_ok_today(conn, index_code="sh.000300", ma_window=60):
    """大盘择时: 指数最新收盘 >= MA60"""
    try:
        rows = conn.execute(
            "SELECT close FROM index_daily WHERE code=? ORDER BY date DESC LIMIT ?",
            (index_code, ma_window)).fetchall()
    except Exception:
        return True
    if len(rows) < ma_window:
        return True
    closes = [r[0] for r in rows]
    return closes[0] >= sum(closes) / len(closes)


def _regime_today(conn, index_code="sh.000300", ma_window=60):
    """体制分类 (供仓位曝光与开仓闸门)。"""
    try:
        rows = conn.execute(
            "SELECT close FROM index_daily WHERE code=? ORDER BY date DESC LIMIT ?",
            (index_code, max(ma_window + 5, 65))).fetchall()
        closes = [r[0] for r in rows if r and r[0]]
        return tr.classify_regime_from_index_rows(closes, ma_window=ma_window)
    except Exception:
        return {"label": "UNKNOWN", "confidence": 0.2,
                "notes": "指数查询失败", "max_gross_exposure": 0.60}


def _consecutive_losses(conn) -> int:
    """最近已平仓交易的连续亏损笔数。"""
    rows = conn.execute(
        "SELECT ret_pct FROM shadow_trades ORDER BY id DESC LIMIT 20"
    ).fetchall()
    # count_consecutive_losses 要升序, 末尾最新
    rets = [r[0] for r in reversed(rows)]
    return tr.count_consecutive_losses(rets)


def _day_open_nav(conn, capital, cash, positions, bars, d):
    """估算日初净值: 优先取上一日 shadow_nav, 否则用当前持仓前收。"""
    row = conn.execute(
        "SELECT nav FROM shadow_nav WHERE date<? ORDER BY date DESC LIMIT 1", (d,)
    ).fetchone()
    if row and row[0]:
        return float(row[0])
    # 无历史: 用开盘前权益近似
    return cash + sum(
        p["shares"] * _last_close_before(bars, c, d, p["entry_price"], inclusive=False)
        for c, p in positions.items()
    ) if positions else (cash or capital)


def _positions_notional(positions, bars, d, inclusive=True):
    return sum(
        p["shares"] * _last_close_before(bars, c, d, p["entry_price"], inclusive=inclusive)
        for c, p in positions.items()
    )


def _per_industry_cap(params, max_pos):
    """持仓层行业上限: 规则 A5 默认 1; 小持仓强制 1。"""
    if params.get("theme_cap_force_one", True) or max_pos <= 3:
        return 1
    return int(params.get("max_per_industry") or 2)


# ==================== 每日步进 ====================

def shadow_step(conn, indicators, name_map, ind_map, max_date):
    """处理从上次进度到 max_date 的所有交易日, 返回处理摘要"""
    ensure_tables(conn)
    params = p5.effective_params()
    max_pos = configured_max_positions()
    params = dict(params, max_positions=max_pos)
    per_industry = _per_industry_cap(params, max_pos)

    # 初始资金: 已运行的账户沿用启动时锁定的值, 新账户读用户设置
    capital = float(_get_state(conn, "initial_capital", 0) or 0) or configured_capital()
    cash = float(_get_state(conn, "cash", capital))
    start_date = _get_state(conn, "start_date")
    last = _get_state(conn, "last_processed_date", "")

    # 待处理交易日 (从全市场日历取)
    dates = [r[0] for r in conn.execute(
        "SELECT DISTINCT date FROM kline_daily WHERE date>? AND date<=? ORDER BY date",
        (last, max_date)).fetchall()]
    if not dates:
        return {"processed": 0, "last": last}

    if not start_date:
        # 首次启动: 只从最新交易日开始记录 (不回放全部历史)
        dates = dates[-1:]
        _set_state(conn, "start_date", dates[0])
        _set_state(conn, "initial_capital", capital)
    week_end_dates = _week_end_dates(conn, dates[0], max_date)
    last_rebalance_date = _get_state(conn, "last_rebalance_date", "")

    positions = {r[0]: {"entry_date": r[1], "entry_price": r[2], "shares": r[3],
                        "entry_fee": r[4], "peak_close": r[5]}
                 for r in conn.execute(
                     "SELECT code, entry_date, entry_price, shares, entry_fee, peak_close "
                     "FROM shadow_positions"
                 ).fetchall()}
    orders = [{"id": r[0], "otype": r[1], "code": r[2], "reason": r[3], "signal_date": r[4]}
              for r in conn.execute("SELECT * FROM shadow_orders ORDER BY id").fetchall()]

    # 预取涉及股票的K线
    need_codes = set(positions) | {o["code"] for o in orders}
    bars = {c: _bars(conn, c, dates[0], max_date) for c in need_codes}

    trades_done = 0
    last_regime = "UNKNOWN"
    for d in dates:
        consec_loss = _consecutive_losses(conn)
        regime = _regime_today(
            conn, ma_window=int(params.get("market_ma_window", 60) or 60))
        last_regime = regime.get("label") or "UNKNOWN"
        # 体制曝光写入 params 副本, 供 compute_buy_shares 使用
        day_params = dict(params)
        reg_cap = regime.get("max_gross_exposure")
        if reg_cap is not None:
            day_params["max_gross_exposure"] = min(
                float(params.get("max_gross_exposure") or 0.8), float(reg_cap))

        # ── 1. 开盘执行卖单 ──
        for o in [x for x in orders if x["otype"] == "sell"]:
            code = o["code"]
            pos = positions.get(code)
            if not pos:
                orders.remove(o)
                continue
            # A1 T+1: 买入当日不可卖
            if not tr.t1_can_sell(pos.get("entry_date"), d):
                continue
            bar = bars.get(code, {}).get(d)
            if not bar or bar[0] <= 0 or bar[2] <= 0:
                continue                      # 停牌顺延
            opn, _, prev_c = bar[:3]
            if opn <= prev_c * (1 - _limit_pct(code)) + 0.01:
                continue                      # 跌停顺延
            px = opn * (1 - SLIPPAGE)
            amount = px * pos["shares"]
            fee = max(amount * COMMISSION_RATE, MIN_COMMISSION) + amount * STAMP_TAX
            cash += amount - fee
            entry_amt = pos["entry_price"] * pos["shares"]
            pnl = amount - fee - entry_amt - pos["entry_fee"]
            ret_pct = round(pnl / (entry_amt + pos["entry_fee"]) * 100, 2) if entry_amt else 0
            conn.execute(
                "INSERT INTO shadow_trades (code,name,entry_date,entry_price,exit_date,"
                "exit_price,shares,pnl,ret_pct,hold_days,reason) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (code, name_map.get(code, ""), pos["entry_date"], round(pos["entry_price"], 3),
                 d, round(px, 3), pos["shares"], round(pnl, 2),
                 ret_pct,
                 _hold_days(conn, pos["entry_date"], d), o["reason"]))
            del positions[code]
            orders.remove(o)
            trades_done += 1

        # ── 2. 开盘执行买单 (仅信号次日有效) ──
        buy_orders = [x for x in orders if x["otype"] == "buy"]
        if buy_orders:
            equity = cash + sum(
                p["shares"] * _last_close_before(bars, c, d, p["entry_price"])
                for c, p in positions.items())
            day_open = _day_open_nav(conn, capital, cash, positions, bars, d)
            stop_new = tr.daily_loss_hit(
                day_open, equity,
                daily_loss_stop=float(params.get("daily_loss_stop") or 0.03))
            # 高波动体制默认不开新仓
            allow_reg, _ = tr.regime_allows_new_entries(last_regime, score_weak=False)
            if last_regime == "HIGH_VOL_EVENT":
                allow_reg = False

            for o in buy_orders:
                code = o["code"]
                if stop_new or not allow_reg:
                    orders.remove(o)
                    continue
                if len(positions) >= max_pos or code in positions:
                    orders.remove(o)
                    continue
                bar = bars.get(code, {}).get(d)
                if not bar or bar[0] <= 0 or bar[2] <= 0:
                    orders.remove(o)          # 停牌放弃
                    continue
                opn, _, prev_c = bar[:3]
                if opn >= prev_c * (1 + _limit_pct(code)) - 0.01:
                    orders.remove(o)          # 涨停放弃
                    continue
                px = opn * (1 + SLIPPAGE)
                pos_notional = _positions_notional(positions, bars, d, inclusive=False)
                if params.get("use_risk_sizing", True):
                    shares, size_st, _detail = tr.compute_buy_shares(
                        equity, cash, px, day_params,
                        stop_loss_pct=params.get("stop_loss_pct", -12.0),
                        max_positions=max_pos,
                        positions_notional=pos_notional,
                        consecutive_losses=consec_loss,
                        regime_label=last_regime,
                        commission_rate=COMMISSION_RATE,
                        min_commission=MIN_COMMISSION,
                    )
                    if size_st != tr.OK:
                        orders.remove(o)
                        continue
                else:
                    # 旧等权口径 (可设置 use_risk_sizing=false 回退)
                    pos_fraction = float(params.get("position_fraction", 1.0) or 1.0)
                    budget = min(equity / max_pos * pos_fraction, cash)
                    shares = int(budget / (px * (1 + COMMISSION_RATE)) / 100) * 100
                    while shares >= 100 and shares * px + max(
                            shares * px * COMMISSION_RATE, MIN_COMMISSION) > cash:
                        shares -= 100
                    if shares < 100:
                        orders.remove(o)
                        continue
                if shares >= 100:
                    cost = shares * px
                    fee = max(cost * COMMISSION_RATE, MIN_COMMISSION)
                    cash -= cost + fee
                    positions[code] = {"entry_date": d, "entry_price": px,
                                       "shares": shares, "entry_fee": fee, "peak_close": 0.0}
                    trades_done += 1
                orders.remove(o)
            # 未成交买单一律作废 (不追旧信号)
            orders = [x for x in orders if x["otype"] != "buy"]

        # ── 3. 收盘: 更新高点 + 卖点检查 ──
        pending_sell_codes = {x["code"] for x in orders if x["otype"] == "sell"}
        for code, pos in positions.items():
            bar = bars.get(code, {}).get(d)
            if not bar or bar[1] <= 0:
                continue
            close = bar[1]
            vol_today = bar[3] if len(bar) > 3 else None
            vol_ma5 = bar[4] if len(bar) > 4 else None
            ma20 = bar[5] if len(bar) > 5 else None
            pos["peak_close"] = max(pos["peak_close"] or 0, close)
            if code in pending_sell_codes:
                continue
            reason = p5.sell_signal(pos["entry_price"], pos["peak_close"], close, ma20,
                                    params, vol_today=vol_today, vol_ma5=vol_ma5)
            if reason:
                orders.append({"otype": "sell", "code": code, "reason": reason,
                               "signal_date": d})
                pending_sell_codes.add(code)

        market_ok = _market_ok_today(
            conn, ma_window=int(params.get("market_ma_window", 60) or 60))
        # 熊市体制也视为 market 偏弱 (停开新仓; market_exit 仍只看均线)
        if last_regime in ("BEAR_TREND", "HIGH_VOL_EVENT"):
            market_ok_for_entries = False
        else:
            market_ok_for_entries = market_ok
        if params.get("market_exit") and not market_ok:
            for code in positions:
                if code not in pending_sell_codes:
                    orders.append({"otype": "sell", "code": code,
                                   "reason": "大盘弱势", "signal_date": d})
                    pending_sell_codes.add(code)

        # ── 4. 信号日选股: 仅最新交易日 (历史补跑没有当日全市场指标) ──
        # 自适应调仓: 常规窗口按固定ISO周锚定, 特殊触发只在周末交易日额外评估。
        if params.get("rebalance_mode") == "adaptive":
            rw = p5.regular_rebalance_weeks(params)
            iso = datetime.datetime.strptime(d, "%Y-%m-%d").isocalendar()
            regular_due = d in week_end_dates and (rw <= 1 or iso[1] % rw == 0)
            special_due, _ = p5.rebalance_due(
                d, last_rebalance_date, bool(positions),
                market_ok=market_ok_for_entries, params=params)
            is_signal_day = d in week_end_dates and (regular_due or special_due)
            if regular_due and not market_ok_for_entries and not positions:
                is_signal_day = False
        else:
            rw = p5.regular_rebalance_weeks(params)
            iso = datetime.datetime.strptime(d, "%Y-%m-%d").isocalendar()
            is_signal_day = d in week_end_dates and (rw <= 1 or iso[1] % rw == 0)
        if d == max_date and is_signal_day and indicators:
            last_rebalance_date = d
            bench_mom = p5.latest_index_momentum(conn)
            nav_est = cash + sum(
                p["shares"] * _last_close_before(bars, c, d, p["entry_price"], inclusive=True)
                for c, p in positions.items())
            ranked = p5.p5_candidates(
                indicators, name_map, ind_map,
                benchmark_mom=bench_mom, params=params, equity=nav_est or capital)
            rank_map = {row["代码"]: i for i, row in enumerate(ranked)}
            for code in positions:
                if code in pending_sell_codes:
                    continue
                ind = indicators.get(code, {})
                reason = p5.rank_exit_signal(
                    rank_map.get(code, 10 ** 9),
                    p5.safe_num(ind.get("price")),
                    p5.safe_num(ind.get("ma20")),
                    entry_price=positions[code].get("entry_price"),
                    params=params,
                )
                if reason:
                    orders.append({"otype": "sell", "code": code,
                                   "reason": reason, "signal_date": d})
                    pending_sell_codes.add(code)
            if market_ok_for_entries:
                # 风格失效检测: 小票行情降仓 (上限降至 style_fail_max_pos)
                effective_max = max_pos
                ss = style_status(conn)
                if ss["checked"] and ss["fail"]:
                    effective_max = min(max_pos, params.get("style_fail_max_pos", 5))
                # 熊/高波动已在 market_ok_for_entries 挡住; 震荡降有效仓位数
                if last_regime == "RANGE":
                    effective_max = min(effective_max, max(2, max_pos - 1))
                kept = [c for c in positions if c not in pending_sell_codes]
                ind_counts = defaultdict(int)
                for c in kept:
                    ind_counts[ind_map.get(c, "")] += 1
                slots = max(0, effective_max - len(kept))
                skip_top = int(params.get("skip_top_n", 0) or 0)
                # 一手可负担预筛: 结合 R 预算与等权槽位
                pos_fraction = float(params.get("position_fraction", 1.0) or 1.0)
                slot_budget = (nav_est / max_pos * pos_fraction * params.get("budget_tolerance", 1.0)
                               if max_pos else 0)
                # R 预算 notional 上界 (用于过滤买不起/风险过大的高价股)
                stop_pct = abs(float(params.get("stop_loss_pct") or 12.0)) / 100.0
                R_eff = tr.effective_R(
                    float(params.get("risk_per_trade_R") or 0.015),
                    consec_loss,
                    cut_n=int(params.get("consecutive_loss_cut_N") or 4),
                    mult=float(params.get("consecutive_loss_R_multiplier") or 0.5),
                    max_R=float(params.get("max_R") or 0.02),
                )
                r_notional_cap = (nav_est * R_eff / stop_pct) if stop_pct > 0 else slot_budget
                afford_cap = max(slot_budget, r_notional_cap) if params.get("use_risk_sizing", True) \
                    else slot_budget
                for rank_i, row in enumerate(ranked):
                    if slots <= 0:
                        break
                    if rank_i < skip_top:
                        continue          # 跳过最前排名 (动量过热反转区)
                    code = row["代码"]
                    if code in positions:
                        continue
                    px_now = p5.safe_num(indicators.get(code, {}).get("price"))
                    if px_now <= 0 or px_now * 100 > afford_cap:
                        continue
                    industry = ind_map.get(code, "")
                    if ind_counts[industry] >= per_industry:
                        continue
                    ok, _ = p5.buy_trigger(indicators.get(code, {}), params)
                    if not ok:
                        continue
                    orders.append({"otype": "buy", "code": code, "reason": "P5信号",
                                   "signal_date": d})
                    ind_counts[industry] += 1
                    slots -= 1

        # ── 5. 收盘估值 ──
        nav = cash + sum(
            p["shares"] * _last_close_before(bars, c, d, p["entry_price"], inclusive=True)
            for c, p in positions.items())
        conn.execute("INSERT OR REPLACE INTO shadow_nav (date, nav, cash, n_positions) "
                     "VALUES (?,?,?,?)", (d, round(nav, 2), round(cash, 2), len(positions)))

        # 新买单涉及的股票补K线缓存
        for o in orders:
            if o["code"] not in bars:
                bars[o["code"]] = _bars(conn, o["code"], d, max_date)

    # ── 持久化 ──
    conn.execute("DELETE FROM shadow_positions")
    for code, pos in positions.items():
        conn.execute("INSERT INTO shadow_positions "
                     "(code, entry_date, entry_price, shares, entry_fee, peak_close) "
                     "VALUES (?,?,?,?,?,?)",
                     (code, pos["entry_date"], pos["entry_price"], pos["shares"],
                      pos["entry_fee"], pos["peak_close"]))
    conn.execute("DELETE FROM shadow_orders")
    for o in orders:
        conn.execute("INSERT INTO shadow_orders (otype, code, reason, signal_date) "
                     "VALUES (?,?,?,?)", (o["otype"], o["code"], o["reason"], o["signal_date"]))
    _set_state(conn, "cash", cash)
    _set_state(conn, "last_processed_date", dates[-1])
    _set_state(conn, "last_regime", last_regime)
    if last_rebalance_date:
        _set_state(conn, "last_rebalance_date", last_rebalance_date)
    conn.commit()
    return {"processed": len(dates), "last": dates[-1], "trades": trades_done,
            "regime": last_regime}


def _last_close_before(bars, code, d, fallback, inclusive=True):
    """从预取K线里找 <=d 的最近收盘 (估值用), 找不到用 fallback"""
    cb = bars.get(code, {})
    best = None
    for bd, bar in cb.items():
        c = bar[1]
        if (bd <= d if inclusive else bd < d) and c > 0:
            if best is None or bd > best[0]:
                best = (bd, c)
    return best[1] if best else fallback


def style_status(conn, window=60, gap_threshold=None):
    """风格失效检测: 60日等权基准收益 vs 影子盘(P5代理)收益

    返回 {checked, fail, gap, eq_ret, p5_ret}; 影子盘净值不足60天时 checked=False。
    """
    from ashare_quant.strategies.p5 import P5_PARAMS as _P
    if gap_threshold is None:
        gap_threshold = _P.get("style_fail_gap", 15.0)
    ensure_tables(conn)
    navs = conn.execute(
        "SELECT date, nav FROM shadow_nav ORDER BY date DESC LIMIT ?", (window + 1,)
    ).fetchall()
    if len(navs) < window + 1:
        return {"checked": False, "fail": False, "gap": None}
    navs = navs[::-1]
    start_d, end_d = navs[0][0], navs[-1][0]
    p5_ret = (navs[-1][1] / navs[0][1] - 1) * 100 if navs[0][1] > 0 else 0

    rows = conn.execute(
        "SELECT date, AVG(pct_change) FROM kline_daily "
        "WHERE date > ? AND date <= ? GROUP BY date ORDER BY date",
        (start_d, end_d)).fetchall()
    eq = 1.0
    for _, avg_pct in rows:
        eq *= (1 + (avg_pct or 0) / 100)
    eq_ret = (eq - 1) * 100
    gap = eq_ret - p5_ret
    # 失效定义 = 跑输超阈值 且 自身在亏 (只跑输不亏是"少赚", 牛市不误触发)
    fail = gap > gap_threshold and p5_ret < 0
    return {"checked": True, "fail": fail, "gap": round(gap, 2),
            "eq_ret": round(eq_ret, 2), "p5_ret": round(p5_ret, 2)}


# ==================== 摘要 + 健康度 ====================

def shadow_summary(conn):
    """影子盘概览 + 健康度自检, 供 Web 展示"""
    ensure_tables(conn)
    navs = conn.execute("SELECT date, nav FROM shadow_nav ORDER BY date").fetchall()
    if not navs:
        return {"active": False, "message": "影子盘尚未启动, 首次数据更新后自动开始记录"}

    capital = float(_get_state(conn, "initial_capital", 0) or 0) or SHADOW_CAPITAL
    nav_vals = [v for _, v in navs]
    latest_nav = nav_vals[-1]
    total_ret = (latest_nav / capital - 1) * 100
    peak = max(nav_vals)
    dd_now = (latest_nav / peak - 1) * 100 if peak > 0 else 0
    max_dd = 0.0
    pk = nav_vals[0]
    for v in nav_vals:
        pk = max(pk, v)
        max_dd = min(max_dd, (v / pk - 1) * 100 if pk > 0 else 0)

    trades = conn.execute(
        "SELECT COUNT(*), SUM(CASE WHEN ret_pct>0 THEN 1 ELSE 0 END) FROM shadow_trades"
    ).fetchone()
    n_trades = trades[0] or 0
    win_rate = round((trades[1] or 0) / n_trades * 100, 1) if n_trades else 0

    positions = [{"代码": r[0], "买入日": r[1], "买入价": round(r[2], 2),
                  "股数": r[3], "持仓高点": round(r[5], 2)}
                 for r in conn.execute("SELECT * FROM shadow_positions").fetchall()]

    recent_trades = [
        {"代码": r[0], "名称": r[1], "买入日": r[2], "买入价": r[3],
         "卖出日": r[4], "卖出价": r[5], "股数": r[6],
         "盈亏": r[7], "收益%": r[8], "原因": r[10]}
        for r in conn.execute(
            "SELECT code,name,entry_date,entry_price,exit_date,exit_price,shares,"
            "pnl,ret_pct,hold_days,reason FROM shadow_trades ORDER BY id DESC LIMIT 30"
        ).fetchall()]

    pending = [{"类型": r[0], "代码": r[1], "原因": r[2]}
               for r in conn.execute(
                   "SELECT otype, code, reason FROM shadow_orders").fetchall()]

    # ── 健康度: 样本不足提示 / 回撤告警 / 近20日滑坡告警 / 连亏 ──
    consec = _consecutive_losses(conn)
    regime_label = _get_state(conn, "last_regime", "UNKNOWN") or "UNKNOWN"
    cash_now = float(_get_state(conn, "cash", 0) or 0)
    invested = max(0.0, latest_nav - cash_now)
    gross = (invested / latest_nav) if latest_nav > 0 else 0.0
    health = {"level": "ok", "message": "正常"}
    if len(navs) < 20:
        health = {"level": "info", "message": f"样本积累中 ({len(navs)}/20 交易日), 暂不评估"}
    else:
        recent20 = (nav_vals[-1] / nav_vals[-20] - 1) * 100
        if max_dd <= -20:
            health = {"level": "warn",
                      "message": f"影子盘最大回撤 {max_dd:.1f}% 超过 -20%, 显著差于回测预期(-15%), 建议降仓观察"}
        elif recent20 <= -10:
            health = {"level": "warn",
                      "message": f"近20日 {recent20:+.1f}%, 策略可能进入不适应期, 谨慎开新仓"}
        elif consec >= int(p5.effective_params().get("consecutive_loss_cut_N") or 4):
            health = {"level": "warn",
                      "message": f"连续亏损 {consec} 笔, 已按规则降低单笔风险R"}
        else:
            health = {"level": "ok",
                      "message": f"正常 (近20日 {recent20:+.1f}%, 当前回撤 {dd_now:.1f}%)"}

    return {
        "active": True,
        "start_date": navs[0][0], "last_date": navs[-1][0],
        "days": len(navs),
        "initial_capital": capital,
        "nav": round(latest_nav, 0),
        "cash": round(cash_now, 2),
        "gross_exposure": round(gross, 4),
        "total_return": round(total_ret, 2),
        "max_drawdown": round(max_dd, 2),
        "current_drawdown": round(dd_now, 2),
        "trades": n_trades, "win_rate": win_rate,
        "consecutive_losses": consec,
        "regime": regime_label,
        "positions": positions,
        "recent_trades": recent_trades,
        "pending_orders": pending,
        "nav_series": [(d, round(v / capital, 4)) for d, v in navs[-120:]],
        "health": health,
        "replay_until": _get_state(conn, "replay_until"),
    }


def shadow_reset(conn):
    """清空影子盘重新开始"""
    ensure_tables(conn)
    for t in ["shadow_state", "shadow_positions", "shadow_orders",
              "shadow_trades", "shadow_nav"]:
        conn.execute(f"DELETE FROM {t}")
    conn.commit()


# ==================== 历史回放初始化 ====================

def shadow_replay_init(db_path, start_date, progress_cb=None, capital=None):
    """用 P5 回测引擎 (P5+大盘择时口径) 回放 start_date 至今的历史,
    导入影子盘作为初始状态, 之后由每日增量步进无缝接管。

    capital 为空时读用户设置 (shadow_capital); 最大持仓同样读设置。
    注意: 回放段本质是回测数据 (事后), 会以 replay_until 标记与实时段区分,
    健康度/展示会注明。返回摘要 dict。
    """
    def cb(pct, msg):
        if progress_cb:
            progress_cb(pct, msg)

    from ashare_quant.backtesting import classic as bt
    from ashare_quant.backtesting import p5 as p5bt
    from ashare_quant.backtesting.classic import DataLoader, IndicatorEngine
    import sqlite3

    capital = float(capital or 0) or configured_capital()
    max_pos = configured_max_positions()
    bt_params = dict(p5.effective_params(), max_positions=max_pos)

    cb(5, f"加载数据 {start_date} 至今")
    conn0 = sqlite3.connect(db_path, timeout=30)
    end = conn0.execute("SELECT MAX(date) FROM kline_daily").fetchone()[0]
    conn0.close()

    warmup = f"{int(start_date[:4]) - 1}-07-01"
    dl = DataLoader(db_path, start_date, end, warmup)
    dl.load()
    cb(35, "预计算指标")
    ie = IndicatorEngine(dl)
    ie.precompute_all()
    p5bt._SIGNAL_CACHE.clear()

    cb(65, "逐日回放 P5+大盘择时")
    market_ok = p5bt.load_market_filter(
        db_path,
        ma_window=int(bt_params.get("market_ma_window", 60) or 60),
    )
    engine = p5bt.P5Backtester(dl, ie, capital, params=bt_params,
                               use_stops=True, use_buy_trigger=True,
                               label="影子盘回放", market_ok=market_ok)
    result = engine.run()

    cb(90, "导入影子盘")
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        shadow_reset(conn)
        for t in result["trades"]:
            conn.execute(
                "INSERT INTO shadow_trades (code,name,entry_date,entry_price,exit_date,"
                "exit_price,shares,pnl,ret_pct,hold_days,reason) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (t["code"], t["name"], t["entry_date"], t["entry_price"], t["exit_date"],
                 t["exit_price"], t["shares"], t["pnl"], t["ret_pct"], t["hold_days"],
                 t["reason"]))
        for p in result["open_positions"]:
            conn.execute(
                "INSERT INTO shadow_positions "
                "(code, entry_date, entry_price, shares, entry_fee, peak_close) "
                "VALUES (?,?,?,?,?,?)",
                (p["code"], p["entry_date"], p["entry_price"], p["shares"],
                 p.get("entry_fee", 0.0), p.get("peak_close", p["entry_price"])))
        conn.executemany(
            "INSERT OR REPLACE INTO shadow_nav (date, nav, cash, n_positions) VALUES (?,?,?,?)",
            [(d, v, 0, 0) for d, v in result["nav_history"]])
        # 回放结束日挂着的调仓单 (如末日恰为信号日), 交给增量步进继续执行
        for code in result.get("pending_buys", []):
            conn.execute("INSERT INTO shadow_orders (otype, code, reason, signal_date) "
                         "VALUES ('buy', ?, 'P5信号', ?)", (code, end))
        for code, reason in result.get("pending_sells", {}).items():
            conn.execute("INSERT INTO shadow_orders (otype, code, reason, signal_date) "
                         "VALUES ('sell', ?, ?, ?)", (code, reason, end))
        _set_state(conn, "cash", result["final_cash"])
        _set_state(conn, "initial_capital", capital)
        _set_state(conn, "start_date", start_date)
        _set_state(conn, "last_processed_date", end)
        _set_state(conn, "replay_until", end)
        conn.commit()
    finally:
        conn.close()

    m = result["metrics"]
    cb(100, "完成")
    return {"start": start_date, "end": end,
            "total_return": m.get("total_return"), "trades": m.get("trades"),
            "positions": len(result["open_positions"])}
