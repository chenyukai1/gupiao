# -*- coding: utf-8 -*-
"""
热门板块跟踪 (strategy_theme_track.py)

用当日全市场截面, 按证监会行业聚合短中期动量, 识别「热门板块」,
再对 P4/P5 候选做加分 / 降权, 使组合更贴近当前风口。

热度定义 (行业中位数):
  heat = w20*mom20 + w60*mom60 + w5*chg5 + w1*day_chg
  样本数 < min_members 的行业不参与排名。

叠加方式 (默认 hybrid):
  - 热度 Top-K 行业内个股: 按名次加分 (最高 theme_boost_max)
  - Top-K 之外: 扣 theme_out_penalty (软惩罚, 不硬剔除, 避免无票可买)
  - 个股相对本行业中位数的超额动量再小幅加分 (板块内相对强)

纯函数, 回测/实盘共用; 由 p5_settings 的 theme_track=true 打开。
"""

from __future__ import annotations

from collections import defaultdict
from statistics import median
from typing import Dict, List, Optional, Tuple

from ashare_quant.strategies.factors import (
    COL_CODE,
    COL_INDUSTRY,
    COL_MOM_60D,
    COL_SCORE,
    safe_num,
)

THEME_DEFAULTS = {
    "theme_track": False,
    "theme_top_k": 10,
    "theme_min_members": 5,
    "theme_boost_max": 18.0,
    "theme_out_penalty": 8.0,
    "theme_rs_bonus_max": 6.0,   # 个股相对行业动量超额加分上限
    "theme_w_mom20": 0.45,
    "theme_w_mom60": 0.30,
    "theme_w_chg5": 0.15,
    "theme_w_day": 0.10,
    # 热门板块内可放宽单行业持仓候选密度 (选股池); 引擎层 theme_cap 仍可限制实盘
    "theme_max_per_industry": 2,
}


def _ind_field(ind, key, fallback_keys=None):
    v = ind.get(key)
    if v is not None:
        return safe_num(v)
    for k in (fallback_keys or []):
        v = ind.get(k)
        if v is not None:
            return safe_num(v)
    return None


def industry_heat_map(indicators: dict, ind_map: dict,
                      params: Optional[dict] = None) -> Dict[str, dict]:
    """返回 {industry: {heat, mom20, mom60, chg5, day, n, rank}} rank 从 1 开始。"""
    p = {**THEME_DEFAULTS, **(params or {})}
    buckets = defaultdict(list)
    for code, ind in indicators.items():
        industry = ind_map.get(code) or ""
        if not industry:
            continue
        name = ""  # ST 过滤交给上层; 这里尽量纳入算板块温度
        mom20 = _ind_field(ind, "momentum_20d")
        mom60 = _ind_field(ind, "momentum_60d")
        chg5 = _ind_field(ind, "chg_5d")
        day = _ind_field(ind, "change_pct")
        # 至少要有 20 或 60 日动量之一
        if mom20 is None and mom60 is None:
            continue
        buckets[industry].append({
            "mom20": mom20 if mom20 is not None else (mom60 or 0.0),
            "mom60": mom60 if mom60 is not None else (mom20 or 0.0),
            "chg5": chg5 if chg5 is not None else 0.0,
            "day": day if day is not None else 0.0,
            "code": code,
        })

    min_n = int(p.get("theme_min_members") or 5)
    w20 = float(p.get("theme_w_mom20") or 0.45)
    w60 = float(p.get("theme_w_mom60") or 0.30)
    w5 = float(p.get("theme_w_chg5") or 0.15)
    w1 = float(p.get("theme_w_day") or 0.10)

    heats = {}
    for industry, rows in buckets.items():
        if len(rows) < min_n:
            continue
        m20 = median([r["mom20"] for r in rows])
        m60 = median([r["mom60"] for r in rows])
        m5 = median([r["chg5"] for r in rows])
        md = median([r["day"] for r in rows])
        heat = w20 * m20 + w60 * m60 + w5 * m5 + w1 * md
        heats[industry] = {
            "heat": heat,
            "mom20": m20,
            "mom60": m60,
            "chg5": m5,
            "day": md,
            "n": len(rows),
            "median_mom60": m60,
        }

    ordered = sorted(heats.items(), key=lambda x: -x[1]["heat"])
    out = {}
    for rank, (ind_name, info) in enumerate(ordered, 1):
        info = dict(info)
        info["rank"] = rank
        out[ind_name] = info
    return out


def apply_theme_boost(rows: List[dict], indicators: dict, ind_map: dict,
                      params: Optional[dict] = None) -> List[dict]:
    """对已按 P4 打好分的 rows 叠加板块热度, 重新排序。

    不改变硬过滤结果, 只改 score 与排序; 附带「板块热度」「板块排名」列。
    """
    p = {**THEME_DEFAULTS, **(params or {})}
    if not p.get("theme_track"):
        return rows
    if not rows:
        return rows

    heat = industry_heat_map(indicators, ind_map, p)
    if not heat:
        return rows

    top_k = int(p.get("theme_top_k") or 10)
    boost_max = float(p.get("theme_boost_max") or 18.0)
    out_pen = float(p.get("theme_out_penalty") or 8.0)
    rs_cap = float(p.get("theme_rs_bonus_max") or 6.0)

    # rank 1..top_k → boost 线性递减
    def industry_boost(rank):
        if rank is None or rank > top_k:
            return -out_pen
        if top_k <= 1:
            return boost_max
        # rank1 = boost_max, rank top_k = boost_max * 0.25
        t = (rank - 1) / max(top_k - 1, 1)
        return boost_max * (1.0 - 0.75 * t)

    boosted = []
    for row in rows:
        r = dict(row)
        code = r.get(COL_CODE)
        industry = r.get(COL_INDUSTRY) or ind_map.get(code, "") or ""
        info = heat.get(industry)
        rank = info["rank"] if info else None
        b = industry_boost(rank)

        # 板块内相对强度: 个股60日动量 - 行业中位
        rs_bonus = 0.0
        if info and code:
            ind = indicators.get(code, {})
            mom = ind.get("momentum_60d")
            if mom is not None:
                excess = float(mom) - float(info.get("median_mom60") or 0)
                # 每 5 个百分点超额约 +1 分
                rs_bonus = max(-rs_cap, min(rs_cap, excess * 0.2))

        base = safe_num(r.get(COL_SCORE))
        new_score = base + b + rs_bonus
        r[COL_SCORE] = round(new_score, 2)
        r["板块热度"] = round(info["heat"], 2) if info else None
        r["板块排名"] = rank
        r["板块加分"] = round(b + rs_bonus, 2)
        r["_theme_rank"] = rank if rank is not None else 10 ** 6
        boosted.append(r)

    # 热门行业优先, 同分按原 score 已含加分
    boosted.sort(key=lambda x: (-safe_num(x.get(COL_SCORE)), x.get("_theme_rank", 10 ** 6)))

    # 可选: 热门行业提高行业限额后的重排 (只重排展示/选股池)
    max_per = int(p.get("theme_max_per_industry") or p.get("max_per_industry") or 2)
    if max_per > 0:
        selected = []
        counts = defaultdict(int)
        rest = []
        for row in boosted:
            ind_name = row.get(COL_INDUSTRY) or ""
            # 热门 Top-K 用 theme_max_per; 非热门仍 1
            rank = row.get("板块排名")
            cap = max_per if (rank is not None and rank <= top_k) else 1
            if counts[ind_name] < cap:
                selected.append(row)
                counts[ind_name] += 1
            else:
                rest.append(row)
        boosted = selected + rest

    for row in boosted:
        row.pop("_theme_rank", None)
    return boosted


def top_hot_industries(indicators, ind_map, params=None, k=None) -> List[Tuple[str, float, int]]:
    """调试/展示: [(行业, heat, n), ...]"""
    p = {**THEME_DEFAULTS, **(params or {})}
    heat = industry_heat_map(indicators, ind_map, p)
    k = k or int(p.get("theme_top_k") or 10)
    items = sorted(heat.items(), key=lambda x: x[1]["rank"])
    return [(name, info["heat"], info["n"]) for name, info in items[:k]]
