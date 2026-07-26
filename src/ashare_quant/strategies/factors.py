"""Shared factor scoring helpers for stock selection strategies."""

from collections import defaultdict
from statistics import median


COL_CODE = "\u4ee3\u7801"
COL_NAME = "\u540d\u79f0"
COL_INDUSTRY = "\u884c\u4e1a"
COL_PRICE = "\u73b0\u4ef7"
COL_CHANGE = "\u6da8\u8dcc%"
COL_NI_BN = "\u51c0\u5229\u6da6(\u4ebf)"
COL_SCORE = "score"
COL_MOM_60D = "60\u65e5\u6da8\u5e45"
COL_NP_YOY = "\u51c0\u5229\u589e\u901f"
COL_QUALITY = "\u8d28\u91cf\u5206"
COL_GROWTH = "\u6210\u957f\u5206"
COL_MOMENTUM = "\u52a8\u91cf\u5206"
COL_REL_STRENGTH = "\u76f8\u5bf9\u5f3a\u5ea6\u5206"
COL_VALUATION = "\u4f30\u503c\u5206"
COL_RISK = "\u98ce\u9669\u6263\u5206"
COL_DEV_MA60 = "\u504f\u79bbMA60%"

# P4 默认排除的行业关键词 (红利/金融地产拖累段, 进攻成长动量不合适)
P4_EXCLUDE_INDUSTRY_KW = [
    "货币金融",
    "煤炭开采",
    "房地产",
    "医药制造",
    "酒、饮料",
    "黑色金属冶炼",
    "电力、热力",
    "道路运输",
    "石油和天然气开采",
    "燃气生产",
]

# 选股默认流动性门槛 (元/日, 20日均额)
# 过严会剔掉中小盘弹性股; 10M 兼顾可成交与覆盖面
DEFAULT_MIN_AVG_AMOUNT = 10_000_000.0


def safe_num(value, default=0.0):
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def clamp(value, low, high):
    return max(low, min(high, value))


def is_st_name(name):
    return "ST" in (name or "").upper()


def industry_excluded(industry, keywords=None):
    if not industry:
        return False
    kws = P4_EXCLUDE_INDUSTRY_KW if keywords is None else keywords
    return any(kw in industry for kw in kws)


def passes_liquidity(ind, min_avg_amount=DEFAULT_MIN_AVG_AMOUNT):
    """有 amount_ma20 时强制门槛; 无字段则放行 (兼容旧缓存)。"""
    if min_avg_amount is None or min_avg_amount <= 0:
        return True
    amt = ind.get("amount_ma20")
    if amt is None:
        return True
    return safe_num(amt) >= float(min_avg_amount)


def risk_penalty(ind):
    """Soft financial-risk penalty used by live selection and backtests."""
    penalty = 0.0
    ocfps = ind.get("ocfps")
    eps = ind.get("eps")
    np_yoy = ind.get("np_yoy")
    rev_yoy = ind.get("rev_yoy")
    prev_np_yoy = ind.get("prev_np_yoy")
    roe = ind.get("roe")
    bps = ind.get("bps")

    if ocfps is None or ocfps <= 0:
        penalty += 18
    elif eps and eps > 0 and ocfps / eps < 0.3:
        penalty += 8

    if np_yoy is not None and rev_yoy is not None:
        if rev_yoy > 10 and np_yoy < rev_yoy * 0.5:
            penalty += 10
        if np_yoy < -20:
            penalty += 12

    if prev_np_yoy is not None and np_yoy is not None:
        if prev_np_yoy > 20 and np_yoy < 0:
            penalty += 20

    if roe and roe > 20 and (bps is None or bps < 1):
        penalty += 8

    return round(clamp(penalty, 0, 50), 2)


def volume_momentum_score(ind):
    mom = safe_num(ind.get("momentum_60d"))
    vol_today = safe_num(ind.get("vol_today"))
    vol_ma5 = safe_num(ind.get("vol_ma5"))
    ma60 = safe_num(ind.get("ma60"))
    price = safe_num(ind.get("price"))

    score = mom
    if vol_ma5 > 0 and vol_today > 0:
        ratio = vol_today / vol_ma5
        score += clamp((ratio - 1) * 6, -8, 8)
    if ma60 > 0 and price > 0:
        dev = (price / ma60 - 1) * 100
        if dev > 45:
            score -= (dev - 45) * 0.8
        elif dev < -10:
            score -= 5
    # 短线急拉软扣分, 避免纯追涨 (不做硬剔除)
    chg5 = ind.get("chg_5d")
    if chg5 is not None and float(chg5) > 20:
        score -= min(10.0, (float(chg5) - 20) * 0.5)
    return score


def industry_momentum_medians(indicators, ind_map):
    buckets = defaultdict(list)
    for code, ind in indicators.items():
        mom = ind.get("momentum_60d")
        if mom is None:
            continue
        industry = ind_map.get(code) or ""
        buckets[industry].append(float(mom))
    return {industry: median(values) for industry, values in buckets.items() if values}


def _ma60_dev(ind):
    ma60 = safe_num(ind.get("ma60"))
    price = safe_num(ind.get("price"))
    if ma60 <= 0 or price <= 0:
        return None
    return (price / ma60 - 1) * 100


def p4_aggressive_breakdown(
    ind,
    industry_median=0.0,
    benchmark_mom=None,
    min_avg_amount=DEFAULT_MIN_AVG_AMOUNT,
):
    """Return factor scores for the aggressive P4 candidate, or None if rejected.

    设计原则 (2026-07 本地回测校准):
    - 硬过滤只做“坏票卫生”: 亏损/低ROE/负动量/深跌MA60/低流动性
    - 短线过热、极端乖离、高动量用软扣分, 不做硬杀 (硬杀会显著伤害进攻弹性)
    - 买点追高控制交给 P5 buy_trigger, 选股层不过度二次阉割

    benchmark_mom: 基准指数(沪深300)60日动量%. 提供时相对强度=个股-指数 (更标准);
                   为 None 时退回行业中位数口径 (兼容旧调用)。
    """
    ni = safe_num(ind.get("ni"))
    roe = safe_num(ind.get("roe"))
    gm = safe_num(ind.get("gm"))
    mom = ind.get("momentum_60d")
    dev_ma60 = _ma60_dev(ind)

    if ni <= 0 or roe < 8 or mom is None or mom < 0:
        return None
    if dev_ma60 is None or dev_ma60 < -5:
        return None
    if not passes_liquidity(ind, min_avg_amount=min_avg_amount):
        return None

    mom = float(mom)
    np_yoy = safe_num(ind.get("np_yoy"))
    rev_yoy = safe_num(ind.get("rev_yoy"))
    pe = ind.get("pe")
    pb = ind.get("pb")
    vol_today = safe_num(ind.get("vol_today"))
    vol_ma5 = safe_num(ind.get("vol_ma5"))
    chg3 = ind.get("chg_3d")
    chg5 = ind.get("chg_5d")
    mom20 = ind.get("momentum_20d")

    # 质量/成长略抬, 但动量主体接近原版, 保留进攻弹性
    quality = clamp(roe * 0.82, 0, 27) + clamp(max(0, gm) * 0.13, 0, 7.5)
    growth = clamp(np_yoy * 0.46, -8, 35) + clamp(rev_yoy * 0.13, -4, 11)

    volume_bonus = 0.0
    if vol_ma5 > 0 and vol_today > 0:
        volume_bonus = clamp((vol_today / vol_ma5 - 1) * 4, -5, 8)
    momentum = clamp(mom * 0.63, 0, 42) + volume_bonus
    # 极高动量软扣 (非硬剔除), 避免只靠暴涨排第一
    if mom > 80:
        momentum -= clamp((mom - 80) * 0.18, 0, 8)
    if mom20 is not None:
        m20 = float(mom20)
        if m20 > 0:
            momentum += clamp(m20 * 0.08, 0, 4)
        elif m20 < -10:
            momentum -= clamp((-m20 - 10) * 0.15, 0, 5)

    rel_base = benchmark_mom if benchmark_mom is not None else industry_median
    rel_strength = clamp((mom - rel_base) * 0.68, -8, 22)

    valuation = 0.0
    if pe and pe > 0:
        valuation += clamp((45 - pe) * 0.25, -8, 12)
    else:
        valuation -= 4
    if pb and pb > 0:
        valuation += clamp((6 - pb) * 0.8, -6, 6)

    # 过热以软扣分为主: 阈值比 v1 硬过滤更宽松
    overheat = 0.0
    if dev_ma60 > 55:
        overheat += clamp((dev_ma60 - 55) * 0.55, 0, 22)
    if vol_ma5 > 0 and vol_today > 0 and vol_today / vol_ma5 > 4:
        overheat += clamp((vol_today / vol_ma5 - 4) * 4, 0, 12)
    if chg5 is not None and float(chg5) > 20:
        overheat += clamp((float(chg5) - 20) * 0.35, 0, 10)
    if chg3 is not None and float(chg3) > 14:
        overheat += clamp((float(chg3) - 14) * 0.4, 0, 8)

    risk = risk_penalty(ind)
    total = quality + growth + momentum + rel_strength + valuation - risk - overheat
    if total <= 15:
        return None

    return {
        "total": round(total, 2),
        "quality": round(quality, 2),
        "growth": round(growth, 2),
        "momentum": round(momentum, 2),
        "relative_strength": round(rel_strength, 2),
        "valuation": round(valuation, 2),
        "risk": round(risk + overheat, 2),
        "dev_ma60": round(dev_ma60, 2),
    }


def rank_with_industry_cap(rows, top_n=10, max_per_industry=2):
    if top_n <= 0:
        top_n = 10
    selected = []
    selected_ids = set()
    counts = defaultdict(int)
    for row in rows:
        industry = row.get(COL_INDUSTRY) or ""
        if counts[industry] >= max_per_industry:
            continue
        selected.append(row)
        selected_ids.add(id(row))
        counts[industry] += 1
        if len(selected) >= top_n:
            break
    return selected + [row for row in rows if id(row) not in selected_ids]


def limit_by_industry(rows, top_n, max_per_industry=2):
    return rank_with_industry_cap(rows, top_n, max_per_industry)[:top_n]


def p4_aggressive_rows(
    indicators,
    name_map,
    ind_map,
    top_n=0,
    max_per_industry=2,
    benchmark_mom=None,
    min_avg_amount=DEFAULT_MIN_AVG_AMOUNT,
    exclude_industries=True,
):
    industry_medians = (
        {} if benchmark_mom is not None else industry_momentum_medians(indicators, ind_map)
    )
    rows = []
    for code, ind in indicators.items():
        name = name_map.get(code, "")
        if is_st_name(name):
            continue
        industry = ind_map.get(code, "")
        if exclude_industries and industry_excluded(industry):
            continue
        breakdown = p4_aggressive_breakdown(
            ind,
            industry_medians.get(industry, 0.0),
            benchmark_mom=benchmark_mom,
            min_avg_amount=min_avg_amount,
        )
        if not breakdown:
            continue
        mom = ind.get("momentum_60d")
        row = {
            COL_CODE: code,
            COL_NAME: name,
            COL_INDUSTRY: industry,
            COL_PRICE: ind.get("price"),
            COL_CHANGE: ind.get("change_pct"),
            "PE": ind.get("pe"),
            "PB": ind.get("pb"),
            "ROE%": ind.get("roe"),
            COL_NI_BN: round(ind.get("ni") / 1e8, 2) if ind.get("ni") else None,
            COL_SCORE: breakdown["total"],
            COL_MOM_60D: round(mom, 2) if mom is not None else None,
            COL_NP_YOY: round(ind.get("np_yoy"), 2) if ind.get("np_yoy") is not None else None,
            COL_QUALITY: breakdown["quality"],
            COL_GROWTH: breakdown["growth"],
            COL_MOMENTUM: breakdown["momentum"],
            COL_REL_STRENGTH: breakdown["relative_strength"],
            COL_VALUATION: breakdown["valuation"],
            COL_RISK: breakdown["risk"],
            COL_DEV_MA60: breakdown["dev_ma60"],
        }
        rows.append(row)

    rows.sort(key=lambda x: x[COL_SCORE], reverse=True)
    ranked = rank_with_industry_cap(
        rows, min(top_n, len(rows)) if top_n > 0 else 10, max_per_industry
    )
    if top_n > 0:
        return ranked[:top_n]
    return ranked


def composite_factor_score(ind):
    quality = clamp(safe_num(ind.get("roe")) * 0.75, 0, 24)
    quality += clamp(max(0, safe_num(ind.get("gm"))) * 0.10, 0, 6)
    growth = clamp(safe_num(ind.get("np_yoy")) * 0.28, -6, 22)
    momentum = clamp(safe_num(ind.get("momentum_60d")) * 0.32, -8, 24)

    valuation = 0.0
    pe = ind.get("pe")
    pb = ind.get("pb")
    if pe and pe > 0:
        valuation += clamp((35 - pe) * 0.18, -6, 9)
    if pb and pb > 0:
        valuation += clamp((5 - pb) * 0.65, -4, 5)

    risk = risk_penalty(ind) * 0.45
    dev = _ma60_dev(ind)
    overheat = clamp((dev - 50) * 0.3, 0, 12) if dev is not None else 0
    chg5 = ind.get("chg_5d")
    if chg5 is not None and float(chg5) > 18:
        overheat += min(8.0, (float(chg5) - 18) * 0.4)
    score = 28 + quality + growth + momentum + valuation - risk - overheat
    return round(clamp(score, 0, 100), 2)
