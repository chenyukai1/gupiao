# -*- coding: utf-8 -*-
"""
ETF 代理轮动策略。

优先使用 data.update_etf_db 写入的 etf_daily / etf_info 真实 ETF 日线。
如果数据库还没有 ETF 日线, 自动回退到 index_daily 的指数代理。
"""

import sqlite3

from ashare_quant.strategies import etf_price_action as pa

ETF_UNIVERSE = [
    {"code": "sh.000300", "trade_code": "510300.SH", "name": "沪深300ETF代理", "price_scale": 1000.0},
    {"code": "sh.000001", "trade_code": "510210.SH", "name": "上证ETF代理", "price_scale": 1000.0},
    {"code": "sz.399006", "trade_code": "159915.SZ", "name": "创业板ETF代理", "price_scale": 1000.0},
]

MIN_AMOUNT = 20_000_000

SAFETY_EXCLUDE_KEYWORDS = (
    "货币", "现金", "保证金", "添益", "快线", "日利", "短融",
    "债", "国债", "政金债", "地方债", "信用债", "可转债", "转债",
    "REIT", "黄金", "金ETF", "上海金", "白银", "豆粕", "商品", "原油", "油气", "能源化工",
    "纳指", "纳斯达克", "标普", "道琼", "德国", "法国", "日本", "日经", "东京",
    "韩国", "中韩", "亚太", "东南亚", "恒生", "港股", "香港", "中概",
    "海外", "美股", "QDII", "沙特", "印度", "越南", "反向", "做空", "杠杆",
)


ETF_PARAMS = {
    "capital": 20_000.0,
    "max_positions": 1,
    "position_fraction": 0.90,
    # 低频: 双周检查 + 更长最短持有 + 更高切换门槛
    "rebalance_weeks": 2,
    "rebalance_mode": "adaptive",
    "min_hold_days": 45,
    "keep_top_n": 5,
    "switch_score_gap": 12.0,
    "ma_window": 70,
    "momentum_window": 60,
    "short_momentum_window": 20,
    "vol_window": 20,
    "liquidity_window": 20,
    "min_average_amount": MIN_AMOUNT,
    "min_history_days": 120,
    "min_score": 0.0,
    "min_momentum": 0.0,
    "min_short_momentum": -5.0,
    "max_volatility": 85.0,
    "volatility_penalty": 0.6,
    "price_action_filter": "off",
    "safety_filter": True,
    "market_filter": True,
    "market_code": "510300",
    "market_filter_mode": "strict",
    "market_ma_window": 120,
    "market_momentum_window": 20,
    "market_min_momentum": 0.0,
    # 止损略放宽, 减少来回打止损的交易次数
    "stop_loss_pct": -8.0,
    "trail_arm_pct": 10.0,
    "trail_stop_pct": -8.0,
}


def universe_map(conn=None, bars=None):
    if conn is not None:
        try:
            rows = conn.execute("SELECT code,name FROM etf_info").fetchall()
            if rows:
                return {code: {"code": code, "trade_code": code, "name": name} for code, name in rows}
        except Exception:
            pass
    if bars:
        return {code: {"code": code, "trade_code": code, "name": code} for code in bars}
    return {x["code"]: x for x in ETF_UNIVERSE}


def is_safe_etf(name, code=None):
    text = (name or "").upper()
    if any(k.upper() in text for k in SAFETY_EXCLUDE_KEYWORDS):
        return False
    # 511/513/518/520 主要是货币债券、跨境或商品 ETF，名称不总含识别词。
    return not (code or "").startswith(("511", "513", "518", "520"))


def _split_adjust_prices(rows):
    """Sina ETF 日线未复权; 对明显份额折算断点做前复权修正。"""
    opens = [float(r[1] or 0) for r in rows]
    closes = [float(r[2] or 0) for r in rows]
    highs = [float(r[3] or 0) for r in rows]
    lows = [float(r[4] or 0) for r in rows]
    raw_closes = list(closes)
    for i in range(1, len(rows)):
        prev_close = raw_closes[i - 1]
        close = raw_closes[i]
        if prev_close <= 0 or close <= 0:
            continue
        ratio = close / prev_close
        if 0.55 <= ratio <= 1.8:
            continue
        for j in range(i):
            opens[j] *= ratio
            closes[j] *= ratio
            highs[j] *= ratio
            lows[j] *= ratio
    return opens, closes, highs, lows


def _load_real_etf_bars(conn, start, end, warmup=None, min_amount=MIN_AMOUNT, safety_filter=True):
    start_q = warmup or start
    names = {code: name for code, name in conn.execute("SELECT code,name FROM etf_info").fetchall()}
    codes = [r[0] for r in conn.execute(
        "SELECT DISTINCT code FROM etf_daily WHERE date>=? AND date<=?",
        (start_q, end),
    ).fetchall()]
    bars = {}
    for code in codes:
        if safety_filter and not is_safe_etf(names.get(code, code), code):
            continue
        adjust_rows = conn.execute(
            "SELECT adjust, COUNT(*) FROM etf_daily WHERE code=? GROUP BY adjust",
            (code,),
        ).fetchall()
        adjusts = {a: c for a, c in adjust_rows}
        adjust = "qfq" if adjusts.get("qfq") else ("sina" if adjusts.get("sina") else None)
        if not adjust:
            continue
        rows = conn.execute(
            "SELECT date, open, close, high, low, volume, amount, pct_change "
            "FROM etf_daily WHERE code=? AND date>=? AND date<=? AND adjust=? ORDER BY date",
            (code, start_q, end, adjust),
        ).fetchall()
        if not rows:
            continue
        avg_amount = sum(float(r[6] or 0) for r in rows[-60:]) / min(len(rows), 60)
        if min_amount and avg_amount < min_amount:
            continue
        opens, closes, highs, lows = _split_adjust_prices(rows)
        bars[code] = {
            "dates": [r[0] for r in rows],
            "opens": opens,
            "closes": closes,
            "highs": highs,
            "lows": lows,
            "volumes": [float(r[5] or 0) for r in rows],
            "amounts": [float(r[6] or 0) for r in rows],
            "pct_changes": [float(r[7] or 0) for r in rows],
        }
        bars[code]["date_to_idx"] = {
            d: i for i, d in enumerate(bars[code]["dates"])
        }
    return bars


def _load_proxy_bars(conn, start, end, warmup=None):
    """从 index_daily 读取 ETF 代理K线。"""
    start_q = warmup or start
    bars = {}
    for item in ETF_UNIVERSE:
        scale = float(item.get("price_scale") or 1.0)
        rows = conn.execute(
            "SELECT date, open, close, high, low, volume, pct_change "
            "FROM index_daily WHERE code=? AND date>=? AND date<=? ORDER BY date",
            (item["code"], start_q, end),
        ).fetchall()
        bars[item["code"]] = {
            "dates": [r[0] for r in rows],
            "opens": [float(r[1] or 0) / scale for r in rows],
            "closes": [float(r[2] or 0) / scale for r in rows],
            "highs": [float(r[3] or 0) / scale for r in rows],
            "lows": [float(r[4] or 0) / scale for r in rows],
            "volumes": [float(r[5] or 0) for r in rows],
            "pct_changes": [float(r[6] or 0) for r in rows],
        }
        bars[item["code"]]["date_to_idx"] = {
            d: i for i, d in enumerate(bars[item["code"]]["dates"])
        }
    return bars


def load_bars(conn, start, end, warmup=None, min_amount=MIN_AMOUNT, safety_filter=None):
    """读取 ETF K线; 优先真实 ETF, 无数据时回退指数代理。"""
    if safety_filter is None:
        safety_filter = bool(ETF_PARAMS.get("safety_filter", True))
    try:
        real = _load_real_etf_bars(
            conn, start, end, warmup,
            min_amount=min_amount,
            safety_filter=safety_filter,
        )
    except sqlite3.OperationalError:
        real = {}
    if real:
        return real
    return _load_proxy_bars(conn, start, end, warmup)


def trade_dates(bars, start, end):
    """用可用数据最多的标的生成交易日历。"""
    if not bars:
        return []
    base = max(bars.values(), key=lambda x: len(x["dates"]))
    return [d for d in base["dates"] if start <= d <= end]


def bar_index(bar, date):
    date_to_idx = bar.get("date_to_idx")
    if date_to_idx is not None:
        return date_to_idx.get(date, -1)
    try:
        return bar["dates"].index(date)
    except ValueError:
        return -1


def _avg(xs):
    return sum(xs) / len(xs) if xs else None


def indicator_at(bar, idx, params=None):
    params = params or ETF_PARAMS
    if idx < 0 or idx >= len(bar["dates"]):
        return None
    close = bar["closes"][idx]
    ma_n = int(params.get("ma_window", 60) or 60)
    mom_n = int(params.get("momentum_window", 60) or 60)
    short_n = int(params.get("short_momentum_window", 20) or 20)
    vol_n = int(params.get("vol_window", 20) or 20)
    ma = _avg(bar["closes"][idx - ma_n + 1:idx + 1]) if idx >= ma_n - 1 else None
    mom = ((close / bar["closes"][idx - mom_n] - 1) * 100
           if idx >= mom_n and bar["closes"][idx - mom_n] > 0 else None)
    short_mom = ((close / bar["closes"][idx - short_n] - 1) * 100
                 if idx >= short_n and bar["closes"][idx - short_n] > 0 else None)
    rets = []
    for j in range(max(1, idx - vol_n + 1), idx + 1):
        prev = bar["closes"][j - 1]
        if prev > 0:
            rets.append(bar["closes"][j] / prev - 1)
    vol = (sum((x - _avg(rets)) ** 2 for x in rets) / len(rets)) ** 0.5 * (252 ** 0.5) * 100 if rets else None
    trend_ok = bool(ma and close > ma)
    if mom is None or short_mom is None:
        score = None
    else:
        score = (mom + 0.5 * short_mom
                 - float(params.get("volatility_penalty", 0.2) or 0.0) * (vol or 0))
    result = {
        "date": bar["dates"][idx],
        "close": close,
        "ma": ma,
        "momentum": mom,
        "short_momentum": short_mom,
        "volatility": vol,
        "trend_ok": trend_ok,
        "score": score,
    }
    if params.get("price_action_filter", "off") != "off":
        result["price_action"] = pa.analyze(bar, idx)
    return result


def market_ok(bars, date, params=None):
    params = params or ETF_PARAMS
    if not params.get("market_filter", True):
        return True
    bar = bars.get(params.get("market_code", "510300"))
    if not bar:
        return True
    ma_n = int(params.get("market_ma_window", 120) or 120)
    mom_n = int(params.get("market_momentum_window", 20) or 20)
    mode = params.get("market_filter_mode", "flexible")
    idx = bar_index(bar, date)
    if idx < max(ma_n - 1, mom_n):
        return True
    close = bar["closes"][idx]
    ma = _avg(bar["closes"][idx - ma_n + 1:idx + 1])
    prev = bar["closes"][idx - mom_n]
    momentum = (close / prev - 1) * 100 if prev > 0 else 0.0
    if not ma:
        return False
    if mode == "strict":
        return close > ma
    if mode == "confirmed":
        return close > ma and momentum >= params.get("market_min_momentum", 0.0)
    return close > ma or momentum >= params.get("market_min_momentum", 0.0)


def rank_candidates(bars, date, params=None):
    params = params or ETF_PARAMS
    info = universe_map(bars=bars)
    out = []
    for code, bar in bars.items():
        idx = bar_index(bar, date)
        if idx + 1 < int(params.get("min_history_days", 0) or 0):
            continue
        ind = indicator_at(bar, idx, params)
        if not ind or ind["score"] is None:
            continue
        amounts = bar.get("amounts")
        liquidity_n = int(params.get("liquidity_window", 20) or 20)
        if amounts and idx >= liquidity_n - 1:
            avg_amount = _avg(amounts[idx - liquidity_n + 1:idx + 1])
            if avg_amount < float(params.get("min_average_amount", MIN_AMOUNT) or 0):
                continue
        if ind["momentum"] is not None and ind["momentum"] < params.get("min_momentum", 0.0):
            continue
        if ind["short_momentum"] is not None and ind["short_momentum"] < params.get("min_short_momentum", -5.0):
            continue
        max_vol = params.get("max_volatility")
        if max_vol is not None and ind["volatility"] is not None and ind["volatility"] > max_vol:
            continue
        if not ind["trend_ok"] or ind["score"] < params.get("min_score", 0.0):
            continue
        pa_mode = params.get("price_action_filter", "off")
        if pa_mode != "off" and not pa.entry_ok(ind.get("price_action"), pa_mode):
            continue
        item = info.get(code, {})
        row = {
            "code": code,
            "trade_code": item.get("trade_code", code),
            "name": item.get("name", code),
            **ind,
        }
        out.append(row)
    out.sort(key=lambda x: x["score"], reverse=True)
    return out


def sell_signal(entry_price, peak_close, close, ind, params=None):
    params = params or ETF_PARAMS
    if entry_price and entry_price > 0:
        ret_pct = (close / entry_price - 1) * 100
        if ret_pct <= params.get("stop_loss_pct", -6.0):
            return "止损"
    if peak_close and peak_close > 0 and entry_price and entry_price > 0:
        armed = (peak_close / entry_price - 1) * 100 >= params.get("trail_arm_pct", 8.0)
        if armed and (close / peak_close - 1) * 100 <= params.get("trail_stop_pct", -6.0):
            return "回落止盈"
    if ind and not ind.get("trend_ok", True):
        return "跌破趋势"
    return None
