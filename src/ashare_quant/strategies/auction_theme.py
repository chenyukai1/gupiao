# -*- coding: utf-8 -*-
"""题材因子选股 (H-题材)

对齐盘面工具命名: 今日风口 / 热点题材 / 人气概念 / 行业领先 / 强势题材 / 轮动先锋。
数据来源: 日K + stock_industry 行业截面 (可选东财人气榜叠加)。

说明:
  - 题材按「证监会行业」聚合 (非东财概念板块树); 概念级题材需另接成分表。
  - 竞价类因子依赖 9:15-9:25 L2, 暂不接入; 相关函数保留在本文件底部注释区外的旧实现中备查。
  - 量价齐升用全日量价, 不依赖竞价。

实盘扫描签名: func(indicators, name_map, ind_map) -> [row_dict]
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

from ashare_quant.strategies.factors import safe_num

TOP_N = 50

# ─── 工具 ───────────────────────────────────────────────────────────

def _base(code, ind, name_map, ind_map):
    return {
        "代码": code,
        "名称": name_map.get(code, ""),
        "行业": ind_map.get(code, ""),
        "现价": ind.get("price"),
        "涨跌%": ind.get("change_pct"),
        "PE": ind.get("pe"),
        "PB": ind.get("pb"),
        "ROE%": ind.get("roe"),
        "净利润(亿)": round(ind["ni"] / 1e8, 2) if ind.get("ni") else None,
    }


def _gap_pct(ind) -> Optional[float]:
    """开盘相对昨收涨幅% = 集合竞价撮合结果的日线代理。"""
    opn = safe_num(ind.get("open"))
    prev = safe_num(ind.get("prev_close"))
    if opn <= 0 or prev <= 0:
        return None
    return (opn / prev - 1.0) * 100


def _vol_ratio(ind) -> float:
    vt = safe_num(ind.get("vol_today"))
    vm = safe_num(ind.get("vol_ma5"))
    if vm <= 0 or vt <= 0:
        return 0.0
    return vt / vm


def _amount(ind) -> float:
    a = ind.get("amount_ma20")
    if a is not None:
        try:
            return float(a)
        except (TypeError, ValueError):
            pass
    return safe_num(ind.get("price")) * safe_num(ind.get("vol_ma5"))


def _is_st(name: str) -> bool:
    return "ST" in (name or "").upper()


def _limit_up_thr(code: str) -> float:
    num = code.split(".")[-1]
    return 19.5 if (num.startswith("3") or num.startswith("68")) else 9.5


def _eligible(code, ind, name_map) -> bool:
    if _is_st(name_map.get(code, "")):
        return False
    if safe_num(ind.get("price")) <= 0:
        return False
    if safe_num(ind.get("vol_today")) <= 0:
        return False
    return True


def _percentile_rank(values: Dict[str, float], higher_better=True) -> Dict[str, float]:
    if not values:
        return {}
    ordered = sorted(values.items(), key=lambda x: x[1], reverse=not higher_better)
    n = len(ordered)
    out = {}
    for i, (k, _) in enumerate(ordered):
        out[k] = 0.5 if n == 1 else i / (n - 1)
    return out


# ─── 截面上下文 (行业动量 / 高开分位) ───────────────────────────────

def build_context(indicators, name_map, ind_map) -> dict:
    """一次扫描构建截面辅助量, 供全部竞价/题材因子复用。"""
    gaps = {}
    rets = {}
    vols = {}
    by_ind = defaultdict(list)

    for code, ind in indicators.items():
        if not _eligible(code, ind, name_map):
            continue
        g = _gap_pct(ind)
        if g is None:
            continue
        chg = safe_num(ind.get("change_pct"))
        industry = ind_map.get(code, "") or "未知"
        gaps[code] = g
        rets[code] = chg
        vols[code] = _vol_ratio(ind)
        by_ind[industry].append({
            "code": code, "gap": g, "chg": chg,
            "mom5": safe_num(ind.get("chg_5d")),
            "mom60": safe_num(ind.get("momentum_60d")),
            "volr": _vol_ratio(ind),
            "amount": _amount(ind),
            "limit_up": chg >= _limit_up_thr(code) - 0.05,
        })

    # 行业日涨幅中位数 / 5日动量中位 / 涨停家数
    ind_day = {}
    ind_mom5 = {}
    ind_zt = {}
    ind_acc = {}  # 轮动加速度: 5日 - 60日动量的行业中位差
    for ind_name, rows in by_ind.items():
        if len(rows) < 3:
            continue
        chgs = sorted(r["chg"] for r in rows)
        m5s = sorted(r["mom5"] for r in rows)
        m60s = sorted(r["mom60"] for r in rows)
        mid = len(chgs) // 2
        ind_day[ind_name] = chgs[mid]
        ind_mom5[ind_name] = m5s[mid]
        ind_zt[ind_name] = sum(1 for r in rows if r["limit_up"])
        ind_acc[ind_name] = m5s[mid] - m60s[mid]

    gap_rank = _percentile_rank(gaps, higher_better=True)
    vol_rank = _percentile_rank(vols, higher_better=True)

    # 风口行业: 今日中位涨幅 Top / 5日动量 Top / 加速度 Top
    top_day = set(sorted(ind_day, key=ind_day.get, reverse=True)[:8])
    top_hot = set(sorted(ind_mom5, key=ind_mom5.get, reverse=True)[:8])
    top_zt = set(sorted(ind_zt, key=ind_zt.get, reverse=True)[:8])
    top_acc = set(sorted(ind_acc, key=ind_acc.get, reverse=True)[:8])
    # 强势: 5日动量靠前且今日仍红; 阈值随市场松紧自适应
    strong = {k for k, v in ind_mom5.items() if v >= 3.0 and ind_day.get(k, -99) > 0}
    if len(strong) < 3:
        strong = {k for k in top_hot if ind_day.get(k, -99) > -1}

    return {
        "gaps": gaps,
        "gap_rank": gap_rank,
        "vol_rank": vol_rank,
        "ind_day": ind_day,
        "ind_mom5": ind_mom5,
        "ind_zt": ind_zt,
        "ind_acc": ind_acc,
        "top_day": top_day,
        "top_hot": top_hot,
        "top_zt": top_zt,
        "top_acc": top_acc,
        "strong": strong,
        "by_ind": by_ind,
    }


_CTX_CACHE = {"key": None, "ctx": None}


def _ctx(indicators, name_map, ind_map) -> dict:
    # 以 indicators 对象 id 作弱缓存 (同一次扫描复用)
    key = id(indicators)
    if _CTX_CACHE["key"] == key and _CTX_CACHE["ctx"] is not None:
        return _CTX_CACHE["ctx"]
    ctx = build_context(indicators, name_map, ind_map)
    _CTX_CACHE["key"] = key
    _CTX_CACHE["ctx"] = ctx
    return ctx


def _sort_top(rows: List[dict], key="score", n=TOP_N) -> List[dict]:
    rows.sort(key=lambda x: safe_num(x.get(key)), reverse=True)
    for i, r in enumerate(rows[:n], 1):
        r["排名"] = i
    return rows[:n]


# ─── 竞价因子 ───────────────────────────────────────────────────────
# 真义 vs 近似 写在 docstring

def factor_high_energy_auction(indicators, name_map, ind_map):
    """高能竞价 (近似)

    市场口语: 竞价高开适中 + 量能强 + 非一字。
    近似: 高开 1%~7% 且 量比≥2 且 非涨停开盘, 按 高开×量比 打分。
    """
    ctx = _ctx(indicators, name_map, ind_map)
    rows = []
    for code, ind in indicators.items():
        if not _eligible(code, ind, name_map):
            continue
        g = ctx["gaps"].get(code)
        if g is None or not (1.0 <= g <= 7.0):
            continue
        thr = _limit_up_thr(code)
        if g >= thr - 0.2:
            continue  # 接近一字高开, 难买
        vr = _vol_ratio(ind)
        if vr < 2.0:
            continue
        score = g * vr
        r = _base(code, ind, name_map, ind_map)
        r["竞价高开%"] = round(g, 2)
        r["量比"] = round(vr, 2)
        r["score"] = round(score, 2)
        r["理由"] = "高能竞价(日线近似)"
        rows.append(r)
    return _sort_top(rows)


def factor_auction_large_order(indicators, name_map, ind_map):
    """竞价大单 (弱近似)

    真义: 竞价阶段出现大额主动买单。
    近似: 高开>0.5% + 日成交额代理靠前 + 量比≥1.5 (无逐笔大单, 仅作流动性强代理)。
    """
    ctx = _ctx(indicators, name_map, ind_map)
    amounts = {c: _amount(indicators[c]) for c in ctx["gaps"]}
    amt_rank = _percentile_rank(amounts, True)
    rows = []
    for code, ind in indicators.items():
        if not _eligible(code, ind, name_map):
            continue
        g = ctx["gaps"].get(code)
        if g is None or g < 0.5:
            continue
        vr = _vol_ratio(ind)
        if vr < 1.5:
            continue
        ar = amt_rank.get(code, 0)
        if ar < 0.7:
            continue
        score = g * 2 + vr * 3 + ar * 10
        r = _base(code, ind, name_map, ind_map)
        r["竞价高开%"] = round(g, 2)
        r["量比"] = round(vr, 2)
        r["额分位"] = round(ar * 100, 1)
        r["score"] = round(score, 2)
        r["理由"] = "竞价大单(额/量代理)"
        rows.append(r)
    return _sort_top(rows)


def factor_auction_lead(indicators, name_map, ind_map):
    """竞价领先

    真义: 竞价阶段涨幅/意愿领先全市场。
    近似: 高开幅度截面 Top10% 且高开>1%。
    """
    ctx = _ctx(indicators, name_map, ind_map)
    rows = []
    for code, ind in indicators.items():
        if not _eligible(code, ind, name_map):
            continue
        g = ctx["gaps"].get(code)
        gr = ctx["gap_rank"].get(code, 0)
        if g is None or g < 1.0 or gr < 0.90:
            continue
        r = _base(code, ind, name_map, ind_map)
        r["竞价高开%"] = round(g, 2)
        r["高开分位%"] = round(gr * 100, 1)
        r["score"] = round(g * gr * 10, 2)
        r["理由"] = "竞价领先(高开分位)"
        rows.append(r)
    return _sort_top(rows)


def factor_auction_lift(indicators, name_map, ind_map):
    """竞价拉升

    真义: 竞价过程中价格逐步抬高。
    近似: 高开 2%~6% + 收盘仍强(涨跌>高开一半) 表示开后承接, 非一日游砸盘。
    """
    ctx = _ctx(indicators, name_map, ind_map)
    rows = []
    for code, ind in indicators.items():
        if not _eligible(code, ind, name_map):
            continue
        g = ctx["gaps"].get(code)
        chg = safe_num(ind.get("change_pct"))
        if g is None or not (2.0 <= g <= 6.0):
            continue
        if chg < g * 0.5:
            continue
        r = _base(code, ind, name_map, ind_map)
        r["竞价高开%"] = round(g, 2)
        r["全天涨跌%"] = round(chg, 2)
        r["score"] = round(g + max(chg - g, 0), 2)
        r["理由"] = "竞价拉升(高开承接)"
        rows.append(r)
    return _sort_top(rows)


def factor_auction_vol_ratio(indicators, name_map, ind_map):
    """竞价量比 (近似)

    真义: 竞价成交量 / 近5日均竞价量。
    近似: 全天量比≥3 且 高开>0 (无独立竞价量字段)。
    """
    ctx = _ctx(indicators, name_map, ind_map)
    rows = []
    for code, ind in indicators.items():
        if not _eligible(code, ind, name_map):
            continue
        g = ctx["gaps"].get(code)
        vr = _vol_ratio(ind)
        if g is None or g <= 0 or vr < 3.0:
            continue
        r = _base(code, ind, name_map, ind_map)
        r["竞价高开%"] = round(g, 2)
        r["量比"] = round(vr, 2)
        r["score"] = round(vr * (1 + g / 10), 2)
        r["理由"] = "竞价量比(全日量比代理)"
        rows.append(r)
    return _sort_top(rows)


def factor_auction_turnover(indicators, name_map, ind_map):
    """竞价换手 (近似)

    真义: 竞价成交量/流通盘。
    近似: 换手率优先; 无换手时用 量比×高开 代理活跃度。
    """
    ctx = _ctx(indicators, name_map, ind_map)
    rows = []
    for code, ind in indicators.items():
        if not _eligible(code, ind, name_map):
            continue
        g = ctx["gaps"].get(code)
        if g is None or g < 0.3:
            continue
        turn = ind.get("turnover")
        vr = _vol_ratio(ind)
        if turn is not None:
            try:
                t = float(turn)
            except (TypeError, ValueError):
                t = None
        else:
            t = None
        if t is not None and t > 0:
            if t < 3.0:  # 全日换手 3% 以下偏冷
                continue
            score = t * (1 + max(g, 0) / 5)
            turn_show = round(t, 2)
        else:
            if vr < 2.0:
                continue
            score = vr * 5 + g
            turn_show = None
        r = _base(code, ind, name_map, ind_map)
        r["竞价高开%"] = round(g, 2)
        r["换手%"] = turn_show
        r["量比"] = round(vr, 2)
        r["score"] = round(score, 2)
        r["理由"] = "竞价换手(换手/量代理)"
        rows.append(r)
    return _sort_top(rows)


def factor_price_volume_rise(indicators, name_map, ind_map):
    """量价齐升

    收阳 + 量比>1.2 + 价在MA5上 + 涨幅>0。不依赖竞价细节, 全日量价确认。
    """
    rows = []
    for code, ind in indicators.items():
        if not _eligible(code, ind, name_map):
            continue
        chg = safe_num(ind.get("change_pct"))
        price = safe_num(ind.get("price"))
        ma5 = safe_num(ind.get("ma5"))
        vr = _vol_ratio(ind)
        if chg <= 0 or not ind.get("is_yang"):
            continue
        if vr < 1.2 or ma5 <= 0 or price < ma5:
            continue
        r = _base(code, ind, name_map, ind_map)
        r["量比"] = round(vr, 2)
        r["MA5偏离%"] = round((price / ma5 - 1) * 100, 2)
        r["score"] = round(chg * vr, 2)
        r["理由"] = "量价齐升"
        rows.append(r)
    return _sort_top(rows)


def factor_high_energy_5star(indicators, name_map, ind_map):
    """高能竞价五星

    5 条件计星: ①高开1-7% ②量比≥2 ③收盘>开盘 ④站上MA20 ⑤行业处风口。
    满 5 星入选。
    """
    ctx = _ctx(indicators, name_map, ind_map)
    hot = ctx["top_day"] | ctx["top_hot"] | ctx["strong"]
    rows = []
    for code, ind in indicators.items():
        if not _eligible(code, ind, name_map):
            continue
        g = ctx["gaps"].get(code)
        if g is None:
            continue
        stars = 0
        detail = []
        if 1.0 <= g <= 7.0:
            stars += 1
            detail.append("高开")
        vr = _vol_ratio(ind)
        if vr >= 2.0:
            stars += 1
            detail.append("放量")
        if safe_num(ind.get("price")) > safe_num(ind.get("open")):
            stars += 1
            detail.append("收>开")
        if safe_num(ind.get("ma20")) > 0 and safe_num(ind.get("price")) >= safe_num(ind.get("ma20")):
            stars += 1
            detail.append("站MA20")
        industry = ind_map.get(code, "")
        if industry in hot:
            stars += 1
            detail.append("风口")
        if stars < 5:
            continue
        r = _base(code, ind, name_map, ind_map)
        r["星级"] = stars
        r["竞价高开%"] = round(g, 2)
        r["量比"] = round(vr, 2)
        r["条件"] = "+".join(detail)
        r["score"] = round(stars * 20 + g + vr, 2)
        r["理由"] = "高能竞价五星"
        rows.append(r)
    return _sort_top(rows)


def factor_high_energy_score(indicators, name_map, ind_map):
    """高能竞价高分

    综合分 = 0.35×高开分位 + 0.30×量比分位 + 0.20×全日涨跌标准化 + 0.15×行业风口。
    取 Top50。
    """
    ctx = _ctx(indicators, name_map, ind_map)
    rets = {c: safe_num(indicators[c].get("change_pct")) for c in ctx["gaps"]}
    ret_rank = _percentile_rank(rets, True)
    hot = ctx["top_day"] | ctx["top_hot"]
    rows = []
    for code, ind in indicators.items():
        if not _eligible(code, ind, name_map):
            continue
        g = ctx["gaps"].get(code)
        if g is None or g <= 0:
            continue
        gr = ctx["gap_rank"].get(code, 0)
        vr = ctx["vol_rank"].get(code, 0)
        rr = ret_rank.get(code, 0)
        ind_bonus = 1.0 if ind_map.get(code, "") in hot else 0.0
        score = (0.35 * gr + 0.30 * vr + 0.20 * rr + 0.15 * ind_bonus) * 100
        if score < 55:
            continue
        r = _base(code, ind, name_map, ind_map)
        r["竞价高开%"] = round(g, 2)
        r["综合分"] = round(score, 2)
        r["score"] = round(score, 2)
        r["理由"] = "高能竞价高分"
        rows.append(r)
    return _sort_top(rows)


# ─── 题材因子 ───────────────────────────────────────────────────────

def factor_today_fengkou(indicators, name_map, ind_map):
    """今日风口

    行业当日中位涨幅 Top8 内, 个股涨幅领先 + 量比>1。
    """
    ctx = _ctx(indicators, name_map, ind_map)
    rows = []
    for code, ind in indicators.items():
        if not _eligible(code, ind, name_map):
            continue
        industry = ind_map.get(code, "")
        if industry not in ctx["top_day"]:
            continue
        chg = safe_num(ind.get("change_pct"))
        if chg < 2.0:
            continue
        vr = _vol_ratio(ind)
        if vr < 1.0:
            continue
        ind_ret = ctx["ind_day"].get(industry, 0)
        r = _base(code, ind, name_map, ind_map)
        r["行业日涨%"] = round(ind_ret, 2)
        r["量比"] = round(vr, 2)
        r["score"] = round(chg + ind_ret, 2)
        r["理由"] = f"今日风口·{industry}"
        rows.append(r)
    return _sort_top(rows)


def factor_hot_theme(indicators, name_map, ind_map):
    """热点题材

    行业 5 日动量 Top8 或 涨停家数 Top8, 个股 5 日涨幅>0 且站上 MA20。
    """
    ctx = _ctx(indicators, name_map, ind_map)
    hot = ctx["top_hot"] | ctx["top_zt"]
    rows = []
    for code, ind in indicators.items():
        if not _eligible(code, ind, name_map):
            continue
        industry = ind_map.get(code, "")
        if industry not in hot:
            continue
        mom5 = safe_num(ind.get("chg_5d"))
        price = safe_num(ind.get("price"))
        ma20 = safe_num(ind.get("ma20"))
        if mom5 <= 0 or ma20 <= 0 or price < ma20:
            continue
        r = _base(code, ind, name_map, ind_map)
        r["近5日涨%"] = round(mom5, 2)
        r["行业5日%"] = round(ctx["ind_mom5"].get(industry, 0), 2)
        r["行业涨停数"] = ctx["ind_zt"].get(industry, 0)
        r["score"] = round(mom5 + ctx["ind_mom5"].get(industry, 0), 2)
        r["理由"] = f"热点题材·{industry}"
        rows.append(r)
    return _sort_top(rows)


def factor_popular_concept(indicators, name_map, ind_map):
    """人气概念

    真义常对接人气榜/概念热搜; 本地用: 风口行业 + 量比分位高 + 涨幅>0。
    可选叠加 akshare 人气榜 (失败则仅本地逻辑)。
    """
    ctx = _ctx(indicators, name_map, ind_map)
    hot = ctx["top_day"] | ctx["top_hot"]
    live_hot = _fetch_hot_rank_codes()
    rows = []
    for code, ind in indicators.items():
        if not _eligible(code, ind, name_map):
            continue
        industry = ind_map.get(code, "")
        in_live = code in live_hot or code.replace("sh.", "").replace("sz.", "") in live_hot
        if industry not in hot and not in_live:
            continue
        chg = safe_num(ind.get("change_pct"))
        vr = _vol_ratio(ind)
        if chg <= 0 or vr < 1.2:
            continue
        pop = ctx["vol_rank"].get(code, 0) * 50 + (20 if in_live else 0) + chg
        r = _base(code, ind, name_map, ind_map)
        r["量比"] = round(vr, 2)
        r["人气加分"] = 20 if in_live else 0
        r["score"] = round(pop, 2)
        r["理由"] = "人气概念" + ("+热榜" if in_live else "")
        rows.append(r)
    return _sort_top(rows)


def factor_industry_leader(indicators, name_map, ind_map):
    """行业领先

    各行业内当日涨幅第 1 名 (且行业整体上涨), 作为板块先锋。
    """
    ctx = _ctx(indicators, name_map, ind_map)
    rows = []
    for industry, items in ctx["by_ind"].items():
        if len(items) < 5:
            continue
        if ctx["ind_day"].get(industry, -99) <= 0:
            continue
        best = max(items, key=lambda x: x["chg"])
        if best["chg"] < 3.0:
            continue
        code = best["code"]
        ind = indicators.get(code, {})
        r = _base(code, ind, name_map, ind_map)
        r["行业日涨%"] = round(ctx["ind_day"].get(industry, 0), 2)
        r["板块内排名"] = 1
        r["score"] = round(best["chg"] + ctx["ind_day"].get(industry, 0), 2)
        r["理由"] = f"行业领先·{industry}"
        rows.append(r)
    return _sort_top(rows)


def factor_strong_theme(indicators, name_map, ind_map):
    """强势题材

    行业 5 日动量≥5% 且今日仍红, 个股站上 MA20、60 日动量>0。
    """
    ctx = _ctx(indicators, name_map, ind_map)
    rows = []
    for code, ind in indicators.items():
        if not _eligible(code, ind, name_map):
            continue
        industry = ind_map.get(code, "")
        if industry not in ctx["strong"]:
            continue
        price = safe_num(ind.get("price"))
        ma20 = safe_num(ind.get("ma20"))
        mom60 = safe_num(ind.get("momentum_60d"))
        if ma20 <= 0 or price < ma20 or mom60 <= 0:
            continue
        r = _base(code, ind, name_map, ind_map)
        r["行业5日%"] = round(ctx["ind_mom5"].get(industry, 0), 2)
        r["60日涨幅"] = round(mom60, 2)
        r["score"] = round(ctx["ind_mom5"].get(industry, 0) + mom60 * 0.2, 2)
        r["理由"] = f"强势题材·{industry}"
        rows.append(r)
    return _sort_top(rows)


def factor_rotation_pioneer(indicators, name_map, ind_map):
    """轮动先锋

    行业加速度 (5日动量 - 60日动量中位) Top8, 捕捉新启动轮动;
    个股近5日转强且量比>1。
    """
    ctx = _ctx(indicators, name_map, ind_map)
    rows = []
    for code, ind in indicators.items():
        if not _eligible(code, ind, name_map):
            continue
        industry = ind_map.get(code, "")
        if industry not in ctx["top_acc"]:
            continue
        mom5 = safe_num(ind.get("chg_5d"))
        mom60 = safe_num(ind.get("momentum_60d"))
        vr = _vol_ratio(ind)
        if mom5 <= 0 or vr < 1.0:
            continue
        # 个股也要体现加速度
        acc = mom5 - mom60 * 0.3
        if acc < 0:
            continue
        r = _base(code, ind, name_map, ind_map)
        r["近5日涨%"] = round(mom5, 2)
        r["行业加速度"] = round(ctx["ind_acc"].get(industry, 0), 2)
        r["量比"] = round(vr, 2)
        r["score"] = round(acc + ctx["ind_acc"].get(industry, 0), 2)
        r["理由"] = f"轮动先锋·{industry}"
        rows.append(r)
    return _sort_top(rows)


# ─── 可选实时人气榜 ─────────────────────────────────────────────────

_HOT_CACHE = {"codes": set(), "ok": False}


def _fetch_hot_rank_codes() -> set:
    """东方财富人气榜 (失败则空集, 不阻断本地逻辑)。"""
    if _HOT_CACHE["ok"]:
        return _HOT_CACHE["codes"]
    try:
        import akshare as ak
        df = ak.stock_hot_rank_em()
        codes = set()
        for _, row in df.iterrows():
            raw = str(row.get("代码") or "")
            # SH600118 / 600118
            raw = raw.upper().replace("SH", "").replace("SZ", "").replace("BJ", "")
            num = "".join(ch for ch in raw if ch.isdigit())
            if len(num) == 6:
                if num.startswith(("5", "6", "9")):
                    codes.add(f"sh.{num}")
                else:
                    codes.add(f"sz.{num}")
                codes.add(num)
        _HOT_CACHE["codes"] = codes
        _HOT_CACHE["ok"] = True
    except Exception:
        _HOT_CACHE["codes"] = set()
        _HOT_CACHE["ok"] = True
    return _HOT_CACHE["codes"]


# ─── 策略注册表 (供 app / multi_strategy 引用) ───────────────────────
# 竞价类(AU*) 依赖 9:15-9:25 L2/盘前量, 暂不接入 Web; 代码保留供后续扩展。

STRATEGIES = [
    ("TH1", "今日风口", "H-题材",
     "行业日涨幅Top8内强势个股(行业中位涨幅领先)", factor_today_fengkou),
    ("TH2", "热点题材", "H-题材",
     "行业5日动量/涨停密度Top + 个股站上MA20", factor_hot_theme),
    ("TH3", "人气概念", "H-题材",
     "风口行业活跃股, 可选叠加东财人气榜", factor_popular_concept),
    ("TH4", "行业领先", "H-题材",
     "上涨行业内当日涨幅第1名", factor_industry_leader),
    ("TH5", "强势题材", "H-题材",
     "行业近5日偏强且今日仍红 + 个股趋势完好", factor_strong_theme),
    ("TH6", "轮动先锋", "H-题材",
     "行业动量加速度Top + 个股近5日转强放量", factor_rotation_pioneer),
    ("TH7", "量价齐升", "H-题材",
     "收阳+放量+站上MA5(全日量价确认, 非竞价)", factor_price_volume_rise),
]
