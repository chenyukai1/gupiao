# -*- coding: utf-8 -*-
"""ETF 日线 Price Action 确定性特征。

仅实现可复现的程序节点，不包含周期分类、形态 LLM 或订单建议。
输入 K 线按时间正序排列，idx 指向最新已收盘 K 线。
"""


def _ema(values, period):
    out = [None] * len(values)
    if len(values) < period:
        return out
    value = sum(values[:period]) / period
    out[period - 1] = value
    alpha = 2.0 / (period + 1)
    for i in range(period, len(values)):
        value = values[i] * alpha + value * (1 - alpha)
        out[i] = value
    return out


def _atr(highs, lows, closes, period):
    out = [None] * len(closes)
    if len(closes) < period + 1:
        return out
    true_ranges = [None]
    for i in range(1, len(closes)):
        true_ranges.append(max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        ))
    value = sum(true_ranges[1:period + 1]) / period
    out[period] = value
    for i in range(period + 1, len(closes)):
        value = (value * (period - 1) + true_ranges[i]) / period
        out[i] = value
    return out


def prepare_series(bar):
    if "pa_ema20" not in bar:
        bar["pa_ema20"] = _ema(bar["closes"], 20)
    if "pa_atr14" not in bar:
        bar["pa_atr14"] = _atr(
            bar["highs"], bar["lows"], bar["closes"], 14,
        )


def _bar_type(bar, i):
    if i <= 0:
        return "other"
    opn = bar["opens"][i]
    close = bar["closes"][i]
    high = bar["highs"][i]
    low = bar["lows"][i]
    prev_high = bar["highs"][i - 1]
    prev_low = bar["lows"][i - 1]
    full_range = high - low
    if high <= prev_high and low >= prev_low:
        return "inside"
    if high >= prev_high and low <= prev_low:
        return "outside_bull" if close >= opn else "outside_bear"
    if full_range <= 0:
        return "other"
    body_ratio = abs(close - opn) / full_range
    close_position = (close - low) / full_range
    if body_ratio <= 0.25:
        return "doji"
    if close > opn and close_position >= 0.65:
        return "trend_bull"
    if close < opn and close_position <= 0.35:
        return "trend_bear"
    return "other"


def _overlap_ratio(bar, i):
    if i <= 0:
        return None
    high = min(bar["highs"][i], bar["highs"][i - 1])
    low = max(bar["lows"][i], bar["lows"][i - 1])
    overlap = max(0.0, high - low)
    union = max(bar["highs"][i], bar["highs"][i - 1]) - min(
        bar["lows"][i], bar["lows"][i - 1]
    )
    return overlap / union if union > 0 else None


def _mean_overlap(bar, idx, window):
    start = max(1, idx - window + 2)
    values = [_overlap_ratio(bar, i) for i in range(start, idx + 1)]
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def _weighted_average(values, weights):
    total = sum(weights)
    return sum(v * w for v, w in zip(values, weights)) / total if total else None


def _close_center_signal(closes, idx, window):
    if idx < window - 1 or window < 4:
        return 0
    recent = list(reversed(closes[idx - window + 1:idx + 1]))
    weights = list(range(window, 0, -1))
    half = window // 2
    near = _weighted_average(recent[:half], weights[:half])
    far = _weighted_average(recent[half:], weights[half:])
    return 1 if near > far else -1 if near < far else 0


def _swing_signal(bar, idx):
    highs = []
    lows = []
    for i in range(idx - 2, 1, -1):
        if bar["highs"][i] > max(bar["highs"][i - 2:i]) and bar["highs"][i] > max(bar["highs"][i + 1:i + 3]):
            highs.append(bar["highs"][i])
        if bar["lows"][i] < min(bar["lows"][i - 2:i]) and bar["lows"][i] < min(bar["lows"][i + 1:i + 3]):
            lows.append(bar["lows"][i])
        if len(highs) >= 2 and len(lows) >= 2:
            break
    if len(highs) < 2 or len(lows) < 2:
        return 0
    if highs[0] > highs[1] and lows[0] > lows[1]:
        return 1
    if highs[0] < highs[1] and lows[0] < lows[1]:
        return -1
    return 0


def _always_in(closes, ema, idx, atr):
    slope_idx = max(0, idx - min(10, idx))
    if ema[slope_idx] is None:
        return "none"
    slope = ema[idx] - ema[slope_idx]

    def ratios(window):
        if idx < window - 1:
            return 0.0, 0.0
        indices = list(range(idx, idx - window, -1))
        weights = list(range(window, 0, -1))
        valid = [(i, w) for i, w in zip(indices, weights) if ema[i] is not None]
        total = sum(w for _, w in valid)
        if not total:
            return 0.0, 0.0
        above = sum(w for i, w in valid if closes[i] > ema[i]) / total
        below = sum(w for i, w in valid if closes[i] < ema[i]) / total
        return above, below

    near_above, near_below = ratios(8)
    back_above, back_below = ratios(20)
    threshold = 0.05 * atr
    if near_above >= 0.65 and slope > threshold:
        return "long"
    if near_below >= 0.65 and slope < -threshold:
        return "short"
    if back_above >= 0.70 and slope > threshold:
        return "weak_long"
    if back_below >= 0.70 and slope < -threshold:
        return "weak_short"
    return "none"


def analyze(bar, idx):
    """返回指定已收盘 K 线时点的确定性 PA 节点。"""
    prepare_series(bar)
    ema = bar["pa_ema20"]
    atrs = bar["pa_atr14"]
    if idx < 39 or ema[idx] is None or atrs[idx] is None or atrs[idx] <= 0:
        return None
    atr = atrs[idx]
    k = min(10, idx)
    ema_delta = ema[idx] - ema[idx - k]
    threshold = 0.05 * atr
    s1 = 1 if ema_delta > threshold else -1 if ema_delta < -threshold else 0

    recent8 = list(reversed(bar["closes"][idx - 7:idx + 1]))
    near = _weighted_average(recent8[:4], [8, 7, 6, 5])
    far = _weighted_average(recent8[4:], [4, 3, 2, 1])
    diff = near - far
    s2 = 1 if diff > 0.1 * atr else -1 if diff < -0.1 * atr else 0
    s3 = _swing_signal(bar, idx)

    types = [_bar_type(bar, i) for i in range(idx - 7, idx + 1)]
    bulls = sum(t == "trend_bull" for t in types)
    bears = sum(t == "trend_bear" for t in types)
    if bulls > 0 and bears == 0:
        s4 = 1
    elif bears > 0 and bulls == 0:
        s4 = -1
    elif bulls >= 1.5 * bears:
        s4 = 1
    elif bears >= 1.5 * bulls:
        s4 = -1
    else:
        s4 = 0

    overlap8 = _mean_overlap(bar, idx, 8)
    s5 = s1 if overlap8 is not None and overlap8 < 0.45 else 0
    score = s1 + s2 + s3 + s4 + s5
    medium_direction = _close_center_signal(bar["closes"], idx, 20)
    if medium_direction and score and medium_direction != (1 if score > 0 else -1) and abs(score) < 4:
        score -= 1 if score > 0 else -1
    direction = "bullish" if score >= 3 else "bearish" if score <= -3 else "neutral"

    aligned = bulls if direction == "bullish" else bears if direction == "bearish" else 0
    opposing = bears if direction == "bullish" else bulls if direction == "bearish" else 0
    m1 = direction != "neutral" and (bulls + bears) / 8 >= 0.5 and aligned >= 1.5 * opposing
    m2 = overlap8 is not None and overlap8 < 0.5
    close_range_atr = (max(recent8) - min(recent8)) / atr
    m3 = close_range_atr <= 3.0
    strong_count = int(m1) + int(m2) + int(m3)
    momentum = "strong" if strong_count >= 2 else "moderate" if strong_count == 1 else "weak"

    overlap20 = _mean_overlap(bar, idx, 20)
    chaos_score = sum((
        abs(ema[idx] - ema[idx - 10]) < 0.05 * atr,
        overlap20 is not None and overlap20 >= 0.70,
        abs(score) <= 1,
    ))
    full_range = bar["highs"][idx] - bar["lows"][idx]
    return {
        "direction": direction,
        "direction_score": score,
        "always_in": _always_in(bar["closes"], ema, idx, atr),
        "momentum": momentum,
        "chaos_score": chaos_score,
        "bar_type": _bar_type(bar, idx),
        "range_atr_ratio": full_range / atr if full_range >= 0 else None,
        "mean_overlap_8": overlap8,
    }


def entry_ok(result, mode="balanced"):
    if not result or result["direction"] != "bullish":
        return False
    if result["always_in"] not in ("long", "weak_long"):
        return False
    if result["chaos_score"] >= 3 or result["range_atr_ratio"] > 2.0:
        return False
    if result["bar_type"] in ("trend_bear", "outside_bear"):
        return False
    if mode == "strict":
        return result["momentum"] == "strong" and result["bar_type"] == "trend_bull"
    if mode == "balanced":
        return result["momentum"] != "weak"
    return True
