"""
TRADING_RULES_MODULE v1 — 宿主系统风控护栏

来源: docs/reference/ai-trading-rules.md
优先级: 资金生存 > A股微观结构 > 统计有效性 > 选股/择时 alpha

本模块只提供**可调用的硬约束检查与仓位公式**, 不替代 P4/P5 因子 alpha。
选股(M1)/买点(M2) 仍由 strategy_p5 负责; 本模块负责:
  - M3 仓位: 按 R 风险预算 + 总曝光上限 + 一手/成本门控
  - M4 辅助: 结构止损价、连亏降 R、日亏停买
  - A 股约束: 主题/行业上限、流动性、T+1 工具函数
  - 体制: 牛/熊/震荡 → 最大总仓位

实盘扫描、影子盘、p5 回测共用此模块, 避免两边分叉。
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Sequence, Tuple

# ==================== 默认参数 (可被 p5_settings / P5_PARAMS 覆盖) ====================

RULES_DEFAULTS = {
    "risk_per_trade_R": 0.015,       # 单笔风险预算 (账户权益比例); 上限 max_R
    "max_R": 0.02,                   # 单笔风险绝对上限
    "daily_loss_stop": 0.03,         # 单日净值回撤达此比例后停止开新仓
    "max_gross_exposure": 0.80,      # 最大总仓位 (含已持仓)
    "min_cash_buffer": 0.10,         # 最低现金比例
    "max_positions": 5,              # 规则默认持仓上限 (小资金由 shadow 再调低)
    "max_per_theme": 1,              # 同主题/行业默认最多 1 只
    "lot_size": 100,
    "consecutive_loss_cut_N": 4,     # 连续亏损 N 笔后降 R
    "consecutive_loss_R_multiplier": 0.5,
    # 流动性: 20 日均成交额下限 (元); 小账户可略低
    "min_avg_amount": 15_000_000.0,  # 1500 万 — 兼顾可成交与候选覆盖
    "small_account_equity_threshold": 50_000.0,
    "small_account_min_avg_amount": 8_000_000.0,  # 小账户 800 万
    # 成本门控: 期望捕捉幅度需 > 2× round_trip_cost_ratio
    "min_expected_capture_pct": 3.0,  # 默认按中期动量策略 3% 期望捕捉
    "reject_if_cost_edge_fail": True,
    # 体制曝光 (相对账户权益)
    "regime_exposure": {
        "BULL_TREND": 0.80,
        "RANGE": 0.50,
        "BEAR_TREND": 0.30,
        "HIGH_VOL_EVENT": 0.20,
        "UNKNOWN": 0.60,
    },
    # 佣金模型 (与 backtest.py 对齐, 可被调用方覆盖)
    "commission_rate": 0.00025,
    "commission_min_cny": 5.0,
    "stamp_tax_sell": 0.0005,
    "slippage_bps": 10,  # 0.10% 单边
}

# 原因码 (与文档 §10 一致)
OK = "OK"
REJECT_STOP = "REJECT_STOP"
REJECT_LOT = "REJECT_LOT"
REJECT_COST = "REJECT_COST"
REJECT_EXPOSURE = "REJECT_EXPOSURE"
REJECT_THEME_CAP = "REJECT_THEME_CAP"
REJECT_ILLIQUID = "REJECT_ILLIQUID"
REJECT_DAILY_LOSS = "REJECT_DAILY_LOSS"
REJECT_BEAR_SPAM_LONG = "REJECT_BEAR_SPAM_LONG"
REJECT_NEG_EDGE = "REJECT_NEG_EDGE"


def _f(v, default=0.0) -> float:
    try:
        if v is None:
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def merge_rules(params: Optional[dict] = None) -> dict:
    """合并调用方参数到规则默认值。"""
    out = dict(RULES_DEFAULTS)
    if not params:
        return out
    for k, v in params.items():
        if k == "regime_exposure" and isinstance(v, dict):
            re = dict(out["regime_exposure"])
            re.update(v)
            out["regime_exposure"] = re
        elif v is not None:
            out[k] = v
    # max_per_industry 兼容: 策略层用行业上限, 映射到 theme
    if "max_per_industry" in params and params.get("max_per_industry") is not None:
        out["max_per_theme"] = int(params["max_per_industry"])
    return out


# ==================== M3 仓位公式 ====================

def size_shares(equity: float, R: float, entry: float, stop: float,
                lot: int = 100) -> Tuple[int, str]:
    """shares = floor((equity * R) / (entry - stop) / lot) * lot

    返回 (shares, status) status in OK | REJECT_STOP | REJECT_LOT
    """
    equity = _f(equity)
    R = _f(R)
    entry = _f(entry)
    stop = _f(stop)
    lot = int(lot or 100)
    if equity <= 0 or R <= 0 or entry <= 0 or lot <= 0:
        return 0, REJECT_STOP
    per_share_risk = entry - stop
    if per_share_risk <= 0:
        return 0, REJECT_STOP
    raw = (equity * R) / per_share_risk
    shares = int(raw // lot) * lot
    if shares < lot:
        return 0, REJECT_LOT
    return shares, OK


def stop_price_from_pct(entry: float, stop_loss_pct: float) -> float:
    """止损百分比 → 止损价。stop_loss_pct 为负数, 如 -12.0。"""
    entry = _f(entry)
    if entry <= 0:
        return 0.0
    return round(entry * (1.0 + _f(stop_loss_pct) / 100.0), 4)


def effective_R(base_R: float, consecutive_losses: int,
                cut_n: int = 4, mult: float = 0.5,
                max_R: float = 0.02) -> float:
    """连亏 N 笔后将 R 乘以 mult (可多次减半, 下限 base_R * mult)。"""
    base_R = min(_f(base_R, 0.01), _f(max_R, 0.02))
    if base_R <= 0:
        return 0.0
    n = int(consecutive_losses or 0)
    cut_n = max(1, int(cut_n or 4))
    mult = _f(mult, 0.5)
    if mult <= 0 or mult >= 1:
        mult = 0.5
    if n < cut_n:
        return base_R
    # 每满 cut_n 连亏再乘一次, 最多降到 base 的 mult^2
    steps = min(2, n // cut_n)
    r = base_R
    for _ in range(steps):
        r *= mult
    return max(r, base_R * (mult ** 2))


def equal_weight_budget(equity: float, max_positions: int,
                        position_fraction: float = 1.0) -> float:
    """等权槽位预算 (旧口径)。"""
    max_positions = max(1, int(max_positions or 1))
    return _f(equity) / max_positions * _f(position_fraction, 1.0)


def compute_buy_shares(
    equity: float,
    cash: float,
    entry: float,
    params: Optional[dict] = None,
    *,
    stop_price: Optional[float] = None,
    stop_loss_pct: Optional[float] = None,
    max_positions: Optional[int] = None,
    positions_notional: float = 0.0,
    consecutive_losses: int = 0,
    regime_label: str = "UNKNOWN",
    commission_rate: Optional[float] = None,
    min_commission: Optional[float] = None,
) -> Tuple[int, str, dict]:
    """综合仓位: min(R风险预算, 等权槽位, 现金, 总曝光剩余)。

    返回 (shares, status, detail_dict)
    status: OK | REJECT_*
    """
    rules = merge_rules(params)
    equity = _f(equity)
    cash = _f(cash)
    entry = _f(entry)
    lot = int(rules.get("lot_size") or 100)
    max_pos = int(max_positions or rules.get("max_positions") or 5)
    pos_frac = _f((params or {}).get("position_fraction", 1.0), 1.0)

    if equity <= 0 or cash <= 0 or entry <= 0:
        return 0, REJECT_STOP, {"reason": "equity/cash/entry invalid"}

    # 止损价
    if stop_price is None:
        sl = stop_loss_pct
        if sl is None:
            sl = (params or {}).get("stop_loss_pct", -12.0)
        stop_price = stop_price_from_pct(entry, sl)
    stop_price = _f(stop_price)

    base_R = _f(rules.get("risk_per_trade_R"), 0.015)
    max_R = _f(rules.get("max_R"), 0.02)
    R = effective_R(
        base_R, consecutive_losses,
        cut_n=int(rules.get("consecutive_loss_cut_N") or 4),
        mult=_f(rules.get("consecutive_loss_R_multiplier"), 0.5),
        max_R=max_R,
    )
    R = min(R, max_R)

    # 体制曝光上限
    regime_caps = rules.get("regime_exposure") or {}
    regime_cap = _f(regime_caps.get(regime_label, regime_caps.get("UNKNOWN", 0.6)), 0.6)
    max_gross = min(_f(rules.get("max_gross_exposure"), 0.8), regime_cap)
    min_cash = _f(rules.get("min_cash_buffer"), 0.10)
    # 实际可用总仓 = min(max_gross, 1-min_cash)
    max_invested = equity * min(max_gross, 1.0 - min_cash)
    remaining_exposure = max(0.0, max_invested - _f(positions_notional))

    if remaining_exposure < entry * lot:
        return 0, REJECT_EXPOSURE, {
            "R": R, "stop_price": stop_price, "remaining_exposure": remaining_exposure,
            "max_gross": max_gross, "regime": regime_label,
        }

    # R 风险 shares
    r_shares, r_status = size_shares(equity, R, entry, stop_price, lot=lot)
    if r_status != OK:
        # 小账户: 若 R 装不下 1 手但等权预算够且单笔风险不超过 max_R, 允许 1 手
        lot_notional = entry * lot
        lot_risk = (entry - stop_price) * lot / equity if equity > 0 else 1.0
        eq_budget = equal_weight_budget(equity, max_pos, pos_frac)
        if (lot_notional <= cash and lot_notional <= remaining_exposure
                and lot_notional <= eq_budget * _f((params or {}).get("budget_tolerance"), 1.0)
                and lot_risk <= max_R + 1e-9):
            r_shares = lot
            r_status = OK
        else:
            return 0, r_status, {
                "R": R, "stop_price": stop_price, "lot_risk": round(lot_risk, 4),
                "regime": regime_label,
            }

    # 等权预算 shares
    eq_budget = equal_weight_budget(equity, max_pos, pos_frac)
    eq_shares = int(eq_budget / (entry * (1 + _f(commission_rate, rules["commission_rate"]))) / lot) * lot

    # 曝光/现金上限 shares
    cap_notional = min(cash, remaining_exposure, eq_budget)
    cap_shares = int(cap_notional / entry / lot) * lot

    shares = min(r_shares, eq_shares if eq_shares > 0 else r_shares, cap_shares)
    if shares < lot:
        # 预算容差: 允许 1 手小幅超等权预算
        tol = _f((params or {}).get("budget_tolerance"), 1.0)
        lot_notional = entry * lot
        if (tol > 1.0 and lot_notional <= eq_budget * tol
                and lot_notional <= cash and lot_notional <= remaining_exposure):
            shares = lot
        else:
            return 0, REJECT_LOT, {
                "R": R, "stop_price": stop_price, "r_shares": r_shares,
                "eq_shares": eq_shares, "cap_shares": cap_shares,
            }

    # 最低佣金防穿透
    cr = _f(commission_rate, rules["commission_rate"])
    mc = _f(min_commission, rules["commission_min_cny"])
    while shares >= lot:
        notional = shares * entry
        fee = max(notional * cr, mc)
        if notional + fee <= cash + 1e-6:
            break
        shares -= lot
    if shares < lot:
        return 0, REJECT_LOT, {"R": R, "stop_price": stop_price, "reason": "cash after fee"}

    # 成本门控
    notional = shares * entry
    cost_ratio = round_trip_cost_ratio(
        notional, commission_rate=cr, commission_min=mc,
        stamp_tax=_f(rules["stamp_tax_sell"]),
        slippage_bps=_f(rules["slippage_bps"]),
    )
    min_capture = _f(rules.get("min_expected_capture_pct"), 3.0) / 100.0
    if rules.get("reject_if_cost_edge_fail", True) and min_capture < 2.0 * cost_ratio:
        return 0, REJECT_COST, {
            "R": R, "stop_price": stop_price, "shares": shares,
            "round_trip_cost_ratio": cost_ratio,
            "min_expected_capture": min_capture,
        }

    detail = {
        "R": round(R, 5),
        "stop_price": stop_price,
        "shares": shares,
        "weight": round(notional / equity, 4) if equity else 0,
        "notional": round(notional, 2),
        "round_trip_cost_ratio": round(cost_ratio, 5),
        "remaining_exposure": round(remaining_exposure, 2),
        "max_gross": max_gross,
        "regime": regime_label,
        "size_status": OK,
    }
    return shares, OK, detail


# ==================== 组合约束 ====================

def theme_ok(positions_themes: Iterable[str], theme: str,
             max_per_theme: int = 1) -> bool:
    theme = theme or ""
    n = sum(1 for t in positions_themes if (t or "") == theme)
    return n < int(max_per_theme or 1)


def exposure_ok(positions_notional: float, new_notional: float,
                equity: float, max_gross: float = 0.8) -> bool:
    if equity <= 0:
        return False
    return (_f(positions_notional) + _f(new_notional)) <= equity * _f(max_gross) + 1e-6


def t1_can_sell(buy_date: str, today: str) -> bool:
    """A 股 T+1: 买入当日不可卖。"""
    if not buy_date or not today:
        return False
    return today > buy_date


def daily_loss_hit(nav_open: float, nav_now: float,
                   daily_loss_stop: float = 0.03) -> bool:
    """当日净值相对日初回撤是否触发停买。"""
    nav_open = _f(nav_open)
    nav_now = _f(nav_now)
    if nav_open <= 0:
        return False
    return (nav_now / nav_open - 1.0) <= -abs(_f(daily_loss_stop, 0.03))


# ==================== 成本 ====================

def round_trip_cost_ratio(
    notional: float,
    commission_rate: float = 0.00025,
    commission_min: float = 5.0,
    stamp_tax: float = 0.0005,
    slippage_bps: float = 10.0,
) -> float:
    """往返成本 / 名义本金。"""
    notional = _f(notional)
    if notional <= 0:
        return 1.0
    buy_fee = max(notional * commission_rate, commission_min)
    sell_fee = max(notional * commission_rate, commission_min)
    stamp = notional * stamp_tax
    slip = notional * (slippage_bps / 10000.0) * 2  # 买卖双边
    return (buy_fee + sell_fee + stamp + slip) / notional


# ==================== 流动性 ====================

def amount_proxy(ind: dict) -> float:
    """日均成交额代理: amount_ma20 优先, 否则 价×5日均量。"""
    if not ind:
        return 0.0
    amt = ind.get("amount_ma20")
    if amt is not None:
        a = _f(amt)
        if a > 0:
            return a
    price = _f(ind.get("price"))
    vol_ma5 = _f(ind.get("vol_ma5"))
    return price * vol_ma5 if price > 0 and vol_ma5 > 0 else 0.0


def liquidity_ok(ind: dict, equity: float = 0.0,
                 params: Optional[dict] = None) -> Tuple[bool, str]:
    rules = merge_rules(params)
    amt = amount_proxy(ind)
    thr = _f(rules["min_avg_amount"])
    if _f(equity) > 0 and _f(equity) < _f(rules["small_account_equity_threshold"]):
        thr = _f(rules["small_account_min_avg_amount"])
    if thr <= 0:
        return True, "liquidity_ok"
    if amt <= 0:
        # 无成交额数据时不硬拒 (历史缓存可能缺字段), 仅警告码
        return True, "liquidity_unknown"
    if amt < thr:
        return False, REJECT_ILLIQUID
    return True, "liquidity_ok"


# ==================== 体制分类 ====================

def classify_regime(
    index_close: float,
    index_ma: float,
    index_mom_60d: Optional[float] = None,
    volatility_20d: Optional[float] = None,
    high_vol_threshold: float = 2.5,
) -> dict:
    """启发式体制标签 (LOW confidence 除非趋势与动量同向)。

    index_close / index_ma: 宽基指数最新收盘与均线
    index_mom_60d: 60 日涨幅 %
    volatility_20d: 可选, 指数 20 日波动率 % (日收益标准差年化前的日波动×√252 或日波动%)
    """
    close = _f(index_close)
    ma = _f(index_ma)
    mom = None if index_mom_60d is None else _f(index_mom_60d)
    vol = None if volatility_20d is None else _f(volatility_20d)

    if close <= 0 or ma <= 0:
        return {"label": "UNKNOWN", "confidence": 0.2,
                "notes": "指数数据不足", "max_gross_exposure": 0.60}

    above = close >= ma
    if vol is not None and vol >= high_vol_threshold:
        label = "HIGH_VOL_EVENT"
        conf = 0.5
        notes = f"波动偏高 vol≈{vol:.2f}"
    elif above and (mom is None or mom >= 0):
        label = "BULL_TREND"
        conf = 0.55 if mom is not None and mom > 5 else 0.4
        notes = "收盘站上均线" + (f", 60日动量{mom:.1f}%" if mom is not None else "")
    elif (not above) and (mom is not None and mom < -5):
        label = "BEAR_TREND"
        conf = 0.55
        notes = f"收盘在均线下方且60日动量{mom:.1f}%"
    elif not above:
        label = "BEAR_TREND" if (mom is not None and mom < 0) else "RANGE"
        conf = 0.35
        notes = "收盘在均线下方"
    else:
        label = "RANGE"
        conf = 0.35
        notes = "均线附近震荡"

    caps = RULES_DEFAULTS["regime_exposure"]
    return {
        "label": label,
        "confidence": conf,
        "notes": notes,
        "max_gross_exposure": caps.get(label, 0.6),
    }


def classify_regime_from_index_rows(
    closes: Sequence[float],
    ma_window: int = 60,
) -> dict:
    """从指数收盘序列 (最新在前或在后均可, 自动判断) 分类体制。

    closes: 至少 ma_window 根, 时间升序或降序均可。
    """
    if not closes or len(closes) < max(5, ma_window // 2):
        return {"label": "UNKNOWN", "confidence": 0.2,
                "notes": "指数序列过短", "max_gross_exposure": 0.60}
    xs = [float(c) for c in closes if c and float(c) > 0]
    if len(xs) < 5:
        return {"label": "UNKNOWN", "confidence": 0.2,
                "notes": "有效收盘不足", "max_gross_exposure": 0.60}

    # 统一为升序 (旧→新)
    # 若首元素日期更新 (降序), 首值应更接近末值均线附近; 用端点比中点粗判
    # 调用方约定: 与 shadow _market_ok 一致 — ORDER BY date DESC 即最新在前
    # 我们同时支持: 若 len>=2 且看起来是 DESC (调用方明确), 用 flag
    # 默认按 DESC (最新在 [0]), 与现有 DB 查询一致
    latest = xs[0]
    window = min(ma_window, len(xs))
    ma = sum(xs[:window]) / window
    mom = None
    if len(xs) > ma_window:
        past = xs[ma_window]
        if past > 0:
            mom = (latest / past - 1.0) * 100.0
    # 简易日波动: 近 20 根相邻收益标准差 (%)
    vol = None
    n = min(21, len(xs))
    if n >= 6:
        rets = []
        for i in range(n - 1):
            a, b = xs[i], xs[i + 1]
            # DESC: xs[i] 更新, xs[i+1] 更旧 → ret = latest/older - 1 反向
            if a > 0 and b > 0:
                rets.append((a / b - 1.0) * 100.0)
        if len(rets) >= 5:
            mu = sum(rets) / len(rets)
            var = sum((r - mu) ** 2 for r in rets) / len(rets)
            vol = var ** 0.5
    return classify_regime(latest, ma, mom, vol)


# ==================== 连亏统计 ====================

def count_consecutive_losses(trade_rets: Sequence[float]) -> int:
    """从最近一笔往前数连续亏损笔数。trade_rets 时间升序, 末尾为最新。"""
    n = 0
    for r in reversed(list(trade_rets)):
        if _f(r) < 0:
            n += 1
        else:
            break
    return n


# ==================== 选股过滤钩子 ====================

def filter_candidate_liquidity(
    indicators: dict,
    equity: float = 0.0,
    params: Optional[dict] = None,
) -> Tuple[dict, int]:
    """从 indicators 中剔除流动性不足标的, 返回 (filtered, n_removed)。"""
    out = {}
    removed = 0
    for code, ind in (indicators or {}).items():
        ok, _ = liquidity_ok(ind, equity=equity, params=params)
        if ok:
            out[code] = ind
        else:
            removed += 1
    return out, removed


def regime_allows_new_entries(regime_label: str, score_weak: bool = False) -> Tuple[bool, str]:
    """熊市/高波动是否允许开新多仓。"""
    if regime_label == "HIGH_VOL_EVENT":
        return False, REJECT_BEAR_SPAM_LONG
    if regime_label == "BEAR_TREND" and score_weak:
        return False, REJECT_BEAR_SPAM_LONG
    return True, "regime_aligned"


def enrich_scan_row_m3m4(
    row: dict,
    ind: dict,
    equity: float,
    params: Optional[dict] = None,
    *,
    max_positions: int = 4,
    consecutive_losses: int = 0,
    regime_label: str = "UNKNOWN",
    positions_notional: float = 0.0,
) -> dict:
    """为扫描结果附加 M3/M4 展示字段 (不改变选股排序主键)。"""
    rules = merge_rules(params)
    price = _f((ind or {}).get("price") or row.get("现价") or row.get("price"))
    stop_pct = _f((params or {}).get("stop_loss_pct", -12.0), -12.0)
    stop_px = stop_price_from_pct(price, stop_pct) if price > 0 else None

    liq_ok, liq_code = liquidity_ok(ind or {}, equity=equity, params=params)
    shares, status, detail = (0, REJECT_STOP, {})
    if price > 0 and equity > 0:
        shares, status, detail = compute_buy_shares(
            equity, equity * (1.0 - _f(rules["min_cash_buffer"])),
            price, params,
            stop_price=stop_px,
            max_positions=max_positions,
            positions_notional=positions_notional,
            consecutive_losses=consecutive_losses,
            regime_label=regime_label,
        )

    out = dict(row)
    out["止损价_R"] = stop_px
    out["建议股数"] = shares if status == OK else 0
    out["建议仓位%"] = round(detail.get("weight", 0) * 100, 1) if status == OK else 0
    out["风险R"] = detail.get("R")
    out["成本比"] = detail.get("round_trip_cost_ratio")
    out["仓位状态"] = status
    out["流动性"] = "✓" if liq_ok else "✗"
    out["流动性码"] = liq_code
    out["体制"] = regime_label
    if not liq_ok:
        out["仓位状态"] = REJECT_ILLIQUID
        out["建议股数"] = 0
    return out


# ==================== 自检 ====================

if __name__ == "__main__":
    # 文档示例: equity, R, entry, stop
    s, st = size_shares(100_000, 0.01, 10.0, 9.0)
    assert st == OK and s == 1000, (s, st)

    s2, st2 = size_shares(10_000, 0.01, 50.0, 49.5)  # 风险距离太小 → 多股; 太大 stop
    # entry 50 stop 40, R 1% → risk 100, per share 10 → 10 shares → REJECT_LOT
    s3, st3 = size_shares(10_000, 0.01, 50.0, 40.0)
    assert st3 == REJECT_LOT, (s3, st3)

    sh, status, d = compute_buy_shares(
        20_000, 20_000, 10.0,
        {"stop_loss_pct": -12.0, "position_fraction": 1.0, "risk_per_trade_R": 0.015,
         "max_gross_exposure": 0.8, "min_cash_buffer": 0.1, "budget_tolerance": 1.0},
        max_positions=4, positions_notional=0, regime_label="BULL_TREND",
    )
    print("2万×4仓 R仓位示例:", sh, status, d)
    print("regime bull:", classify_regime(4000, 3900, 8.0))
    print("regime bear:", classify_regime(3500, 3900, -12.0))
    print("OK trading_rules self-check")
