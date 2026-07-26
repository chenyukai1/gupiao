# -*- coding: utf-8 -*-
"""抗磨损动量 (momentum_robust)

全市场双周期动量 + 均线趋势过滤 + 低频再平衡 + 大盘择时 + 回撤/成本止损。
选股逻辑与 D:\\grok\\optimize_results\\抗磨损动量选股策略.md 对齐；
实盘扫描与回测共用本模块纯函数，避免两边漂移。

策略 ID: MR / momentum_robust
默认: top_n=5, rebalance_days=20, trail_stop=16%, hard_stop=18%, 沪深300≥MA20 才开新仓
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from ashare_quant.strategies import factors as sf
from ashare_quant.strategies.factors import safe_num

MR_PARAMS = {
    "lookback_short": 20,
    "lookback_long": 80,
    "top_n": 5,
    "rebalance_days": 20,
    "exclude_5d_max": 10.0,
    "require_above_ma": 60,
    "min_ret_long": 0.0,
    "min_ret_short": 0.0,
    "short_weight": 0.45,
    "hold_buffer": 1.8,
    "market_timing": True,
    "market_ma": 20,
    "liquidate_on_bear": True,
    "trail_stop_pct": 0.16,      # 相对持仓最高收盘回撤 16%
    "hard_stop_pct": 0.18,       # 相对成本 -18%
    "vol_quantile": 0.85,
    "vol_score_weight": 0.0,
    "min_avg_amount": 20_000_000.0,  # 中风险约 2000 万日均成交额
    "min_list_bars": 60,             # 至少约 60 根K线
    "max_positions": 5,
    "exclude_chinext": False,
    "exclude_star": False,
    "single_position_pct": 0.20,     # 单票最大仓位比例
    "position_fraction": 1.0,
    "budget_tolerance": 1.0,
}


def effective_params(overrides: Optional[dict] = None) -> dict:
    p = dict(MR_PARAMS)
    if overrides:
        p.update(overrides)
    return p


def _filter_boards(indicators: dict, params: dict) -> dict:
    ex_cn = params.get("exclude_chinext")
    ex_star = params.get("exclude_star")
    if not ex_cn and not ex_star:
        return indicators
    out = {}
    for code, ind in indicators.items():
        num = code.split(".")[-1]
        if ex_cn and num.startswith("30"):
            continue
        if ex_star and num.startswith("68"):
            continue
        out[code] = ind
    return out


def _is_limit_up(code: str, change_pct: float) -> bool:
    """涨停近似: 主板约 9.5%, 创/科约 19.5%"""
    num = code.split(".")[-1]
    thr = 19.5 if (num.startswith("3") or num.startswith("68")) else 9.5
    return change_pct >= thr


def _ret_field(ind: dict, prefer: Tuple[str, ...]) -> Optional[float]:
    for k in prefer:
        v = ind.get(k)
        if v is not None:
            try:
                return float(v)
            except (TypeError, ValueError):
                continue
    return None


def _amount_proxy(ind: dict) -> float:
    """日均成交额: 优先 amount_ma20, 否则 现价×5日均量 近似。"""
    amt = ind.get("amount_ma20")
    if amt is not None:
        try:
            a = float(amt)
            if a > 0:
                return a
        except (TypeError, ValueError):
            pass
    price = safe_num(ind.get("price"))
    vol_ma5 = safe_num(ind.get("vol_ma5"))
    return price * vol_ma5 if price > 0 and vol_ma5 > 0 else 0.0


def _zscore_map(values: Dict[str, float]) -> Dict[str, float]:
    if not values:
        return {}
    xs = list(values.values())
    n = len(xs)
    mu = sum(xs) / n
    var = sum((x - mu) ** 2 for x in xs) / n
    sd = math.sqrt(var) if var > 0 else 0.0
    if sd <= 1e-12:
        return {k: 0.0 for k in values}
    return {k: (v - mu) / sd for k, v in values.items()}


def _quantile(xs: List[float], q: float) -> float:
    if not xs:
        return 0.0
    ys = sorted(xs)
    if len(ys) == 1:
        return ys[0]
    pos = (len(ys) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return ys[lo]
    w = pos - lo
    return ys[lo] * (1 - w) + ys[hi] * w


def mr_candidates(indicators, name_map, ind_map, params=None) -> List[dict]:
    """截面选股: 返回按 score 降序的候选名单 (含缓冲带长度)。

    输出数量 = max(top_n, ceil(top_n * hold_buffer))，买入目标仍是 top_n。
    """
    params = effective_params(params)
    universe = _filter_boards(indicators, params)
    min_amt = float(params.get("min_avg_amount") or 0)
    min_short = float(params.get("min_ret_short") or 0)
    min_long = float(params.get("min_ret_long") or 0)
    excl_5d = float(params.get("exclude_5d_max") or 10.0)
    ma_req = int(params.get("require_above_ma") or 0)
    vol_q = float(params.get("vol_quantile") or 0.85)

    rows = []
    for code, ind in universe.items():
        name = name_map.get(code, "")
        if "ST" in (name or "").upper():
            continue
        price = safe_num(ind.get("price"))
        if price <= 0:
            continue
        chg = safe_num(ind.get("change_pct"))
        if _is_limit_up(code, chg):
            continue
        if min_amt > 0 and _amount_proxy(ind) < min_amt:
            continue

        ret_s = _ret_field(ind, ("ret_20d", "momentum_20d", "mom_20d"))
        ret_l = _ret_field(ind, ("ret_60d", "momentum_60d", "mom_60d"))
        ret_5 = _ret_field(ind, ("ret_5d", "chg_5d"))
        if ret_s is None or ret_l is None:
            continue
        if ret_s <= min_short or ret_l <= min_long:
            continue
        if ret_5 is not None and ret_5 > excl_5d:
            continue

        if ma_req:
            ma_key = f"ma{ma_req}" if ma_req in (5, 10, 20, 60) else "ma60"
            ma = safe_num(ind.get(ma_key) or ind.get("ma60") or ind.get("ma20"))
            if ma <= 0 or price < ma:
                continue

        vol = _ret_field(ind, ("volatility_20d", "volatility_60d"))
        rows.append({
            "code": code,
            "ret_s": ret_s,
            "ret_l": ret_l,
            "ret_5": ret_5,
            "vol": vol,
            "amount": _amount_proxy(ind),
            "price": price,
            "chg": chg,
            "name": name,
            "industry": ind_map.get(code, ""),
            "vol_ratio": (
                safe_num(ind.get("vol_today")) / safe_num(ind.get("vol_ma5"))
                if safe_num(ind.get("vol_ma5")) > 0 else None
            ),
        })

    if not rows:
        return []

    # 高波动截面剔除
    if 0 < vol_q < 1 and len(rows) > 30:
        vols = [r["vol"] for r in rows if r["vol"] is not None]
        if len(vols) > 30:
            cap = _quantile(vols, vol_q)
            rows = [r for r in rows if r["vol"] is None or r["vol"] <= cap]

    if not rows:
        return []

    z_s = _zscore_map({r["code"]: r["ret_s"] for r in rows})
    z_l = _zscore_map({r["code"]: r["ret_l"] for r in rows})
    z_a = _zscore_map({r["code"]: math.log1p(max(r["amount"], 0)) for r in rows})
    w_s = min(0.70, max(0.30, float(params.get("short_weight", 0.45))))
    w_l = 1.0 - w_s
    vol_w = float(params.get("vol_score_weight") or 0.0)
    z_v = {}
    if vol_w > 0:
        z_v = _zscore_map({
            r["code"]: max(0.3, min(3.0, r["vol_ratio"] or 1.0)) for r in rows
        })

    for r in rows:
        c = r["code"]
        score = w_s * z_s[c] + w_l * z_l[c] + 0.05 * z_a.get(c, 0.0)
        if vol_w > 0:
            score += vol_w * z_v.get(c, 0.0)
        r["score"] = score

    rows.sort(key=lambda x: x["score"], reverse=True)
    top_n = int(params.get("top_n") or 5)
    buffer = float(params.get("hold_buffer") or 1.8)
    n_keep = max(top_n, int(math.ceil(top_n * buffer)))
    picked = rows[:n_keep]

    out = []
    for rank, r in enumerate(picked, 1):
        out.append({
            "代码": r["code"],
            "名称": r["name"],
            "行业": r["industry"],
            "现价": round(r["price"], 2),
            "涨跌%": round(r["chg"], 2),
            "score": round(r["score"], 4),
            "排名": rank,
            "20日涨幅": round(r["ret_s"], 2),
            "60日涨幅": round(r["ret_l"], 2),
            "近5日涨幅": round(r["ret_5"], 2) if r["ret_5"] is not None else None,
            "日均额(估)": round(r["amount"] / 1e8, 2) if r["amount"] else None,
            "理由": "抗磨损双周期动量",
        })
    return out


def sell_signal(entry_price, peak_close, close, params=None) -> Optional[str]:
    """每日收盘卖点: 回撤止损优先, 其次成本硬止损。默认不止盈。"""
    params = effective_params(params)
    entry_price = safe_num(entry_price)
    peak_close = safe_num(peak_close)
    close = safe_num(close)
    if entry_price <= 0 or close <= 0:
        return None
    trail = float(params.get("trail_stop_pct") or 0)
    hard = float(params.get("hard_stop_pct") or 0)
    if trail > 0 and peak_close > 0:
        if (close / peak_close - 1.0) <= -abs(trail):
            return "回撤止损"
    if hard > 0 and (close / entry_price - 1.0) <= -abs(hard):
        return "成本硬止损"
    return None


def rank_exit_signal(rank: int, keep_n: int) -> Optional[str]:
    """再平衡日: 掉出缓冲名单则卖出。rank 为 0-based。"""
    if rank >= keep_n:
        return "调出缓冲名单"
    return None


def keep_count(params=None) -> int:
    params = effective_params(params)
    top_n = int(params.get("top_n") or 5)
    buffer = float(params.get("hold_buffer") or 1.8)
    return max(top_n, int(math.ceil(top_n * buffer)))


def buy_target_count(params=None) -> int:
    params = effective_params(params)
    return min(
        int(params.get("max_positions") or 5),
        int(params.get("top_n") or 5),
    )


def mr_scan(indicators, name_map, ind_map) -> List[dict]:
    """实盘扫描入口 (Web 策略注册表契约)。"""
    params = effective_params()
    rows = mr_candidates(indicators, name_map, ind_map, params)
    top_n = buy_target_count(params)
    out = []
    for i, row in enumerate(rows):
        r = dict(row)
        r["目标持仓"] = "Y" if i < top_n else "缓冲"
        price = safe_num(r.get("现价"))
        r["一手需"] = round(price * 100) if price > 0 else None
        trail = float(params["trail_stop_pct"]) * 100
        hard = float(params["hard_stop_pct"]) * 100
        r["止损规则"] = f"高点回撤{trail:.0f}% / 成本-{hard:.0f}%"
        out.append(r)
    return out
