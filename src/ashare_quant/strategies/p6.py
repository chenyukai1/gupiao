# -*- coding: utf-8 -*-
"""P6数据驱动横截面多因子策略。

本模块只包含点时可计算的纯排名逻辑。研究回测与未来影子盘可以共享，
但在完成训练、验证、留出和成本压力测试前不接入生产P5。
"""

from collections import defaultdict
from statistics import mean


MODELS = {
    "balanced": {
        "quality": 0.20,
        "growth": 0.20,
        "value": 0.20,
        "momentum": 0.20,
        "low_vol": 0.20,
    },
    "defensive": {
        "quality": 1 / 3,
        "value": 1 / 3,
        "low_vol": 1 / 3,
    },
    "quality_momentum": {
        "quality": 0.30,
        "growth": 0.25,
        "momentum": 0.30,
        "low_vol": 0.15,
    },
}


def _num(value, default=0.0):
    try:
        return float(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def percentile_ranks(values, higher_better=True):
    """返回0~1百分位；并列值取平均名次，样本仅1个时返回0.5。"""
    if not values:
        return {}
    grouped = defaultdict(list)
    for key, value in values.items():
        grouped[float(value)].append(key)
    ordered_values = sorted(grouped, reverse=not higher_better)
    total = len(values)
    result = {}
    cursor = 0
    for value in ordered_values:
        keys = grouped[value]
        first = cursor
        last = cursor + len(keys) - 1
        average_position = (first + last) / 2
        score = 0.5 if total == 1 else average_position / (total - 1)
        for key in keys:
            result[key] = score
        cursor += len(keys)
    return result


def _eligible(code, ind, name, slot_budget, min_average_amount):
    if "ST" in (name or "").upper():
        return False
    price = _num(ind.get("price"))
    ma60 = _num(ind.get("ma60"))
    vol_ma5 = _num(ind.get("vol_ma5"))
    if price <= 0 or ma60 <= 0 or price < ma60:
        return False
    if slot_budget and price * 100 > slot_budget:
        return False
    if min_average_amount and price * vol_ma5 < min_average_amount:
        return False
    if _num(ind.get("ni")) <= 0 or _num(ind.get("roe")) <= 5:
        return False
    if _num(ind.get("ocfps")) <= 0:
        return False
    momentum = ind.get("momentum_60d")
    volatility = ind.get("volatility_60d")
    if momentum is None or _num(momentum) <= 0:
        return False
    if volatility is None or _num(volatility) <= 0:
        return False
    pe, pb = _num(ind.get("pe")), _num(ind.get("pb"))
    if pe <= 0 or pe > 100 or pb <= 0 or pb > 20:
        return False
    return True


def rank_candidates(indicators, name_map, ind_map, model="balanced",
                    top_n=0, max_per_industry=2, slot_budget=None,
                    min_average_amount=20_000_000.0):
    """按横截面百分位聚合因子并执行行业限额。"""
    if model not in MODELS:
        raise ValueError(f"未知P6模型: {model}")
    universe = {
        code: ind for code, ind in indicators.items()
        if _eligible(
            code,
            ind,
            name_map.get(code, ""),
            slot_budget,
            min_average_amount,
        )
    }
    if not universe:
        return []

    roe_rank = percentile_ranks({c: _num(i.get("roe")) for c, i in universe.items()})
    gm_rank = percentile_ranks({c: _num(i.get("gm")) for c, i in universe.items()})
    cash_rank = percentile_ranks({
        c: _num(i.get("ocfps")) / max(abs(_num(i.get("eps"), 1.0)), 0.01)
        for c, i in universe.items()
    })
    np_rank = percentile_ranks({c: _num(i.get("np_yoy")) for c, i in universe.items()})
    rev_rank = percentile_ranks({c: _num(i.get("rev_yoy")) for c, i in universe.items()})
    pe_rank = percentile_ranks(
        {c: _num(i.get("pe")) for c, i in universe.items()},
        higher_better=False,
    )
    pb_rank = percentile_ranks(
        {c: _num(i.get("pb")) for c, i in universe.items()},
        higher_better=False,
    )
    mom_rank = percentile_ranks({
        c: _num(i.get("momentum_60d")) for c, i in universe.items()
    })
    low_vol_rank = percentile_ranks(
        {c: _num(i.get("volatility_60d")) for c, i in universe.items()},
        higher_better=False,
    )

    weights = MODELS[model]
    rows = []
    for code, ind in universe.items():
        factors = {
            "quality": mean((roe_rank[code], gm_rank[code], cash_rank[code])),
            "growth": mean((np_rank[code], rev_rank[code])),
            "value": mean((pe_rank[code], pb_rank[code])),
            "momentum": mom_rank[code],
            "low_vol": low_vol_rank[code],
        }
        score = sum(factors[key] * weight for key, weight in weights.items()) * 100
        rows.append({
            "代码": code,
            "名称": name_map.get(code, ""),
            "行业": ind_map.get(code, ""),
            "score": round(score, 4),
            "质量分": round(factors["quality"] * 100, 2),
            "成长分": round(factors["growth"] * 100, 2),
            "估值分": round(factors["value"] * 100, 2),
            "动量分": round(factors["momentum"] * 100, 2),
            "低波分": round(factors["low_vol"] * 100, 2),
        })
    rows.sort(key=lambda row: (-row["score"], row["代码"]))

    selected = []
    industry_counts = defaultdict(int)
    for row in rows:
        industry = row["行业"]
        if industry_counts[industry] >= max_per_industry:
            continue
        selected.append(row)
        industry_counts[industry] += 1
        if top_n > 0 and len(selected) >= top_n:
            break
    return selected
