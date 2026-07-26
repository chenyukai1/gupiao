"""个人 P1-P4 选股策略。

本模块只包含策略与打分契约，不依赖回测引擎或 Flask。
"""

from ashare_quant.strategies import factors as sf


def safe_num(x, default=0.0):
    return sf.safe_num(x, default)


def risk_penalty(ind):
    """财务风险软排雷: 返回扣分 (0~50)。"""
    return sf.risk_penalty(ind)


def vol_momentum_score(ind):
    """动量+量能健康分"""
    return sf.volume_momentum_score(ind)


def personal_p1_quality_momentum_soft(indicators, name_map, ind_map, top_n=10):
    """P1: 质量动量软排雷

    逻辑: 质量(ROE/毛利/盈利) + 动量(60日涨幅) + 现金流/变脸软扣分。
    目标: 保留 #11+#12 的弹性, 但不过度硬过滤。
    """
    rows = []
    for code, ind in indicators.items():
        if sf.is_st_name(name_map.get(code, "")):
            continue
        if not sf.passes_liquidity(ind):
            continue
        roe = safe_num(ind.get("roe"))
        gm = safe_num(ind.get("gm"))
        ni = safe_num(ind.get("ni"))
        mom = ind.get("momentum_60d")
        if mom is None or ni <= 0 or roe < 8:
            continue
        # 质量分
        quality = min(35, roe * 0.8) + min(20, max(0, gm) * 0.25)
        # 动量量能分
        momentum = vol_momentum_score(ind)
        # 成长分
        growth = max(-10, min(20, safe_num(ind.get("np_yoy")) * 0.2))
        # 风险扣分
        penalty = risk_penalty(ind)
        score = quality + momentum + growth - penalty
        if score <= 0:
            continue
        rows.append({"代码": code, "名称": name_map.get(code, ""), "score": score})
    rows.sort(key=lambda x: x["score"], reverse=True)
    return rows[:top_n]


def personal_p2_low_drawdown_reversal_momentum(indicators, name_map, ind_map, top_n=10):
    """P2: 低回撤动量反转

    逻辑: 乖离超卖(BIAS<-10)后, 只选质量/动量仍在的股票。
    目标: 接近之前回测里表现好的 #06+#12, 主打低回撤。
    """
    rows = []
    for code, ind in indicators.items():
        if sf.is_st_name(name_map.get(code, "")):
            continue
        if not sf.passes_liquidity(ind):
            continue
        bias = ind.get("bias20")
        mom = ind.get("momentum_60d")
        roe = safe_num(ind.get("roe"))
        if bias is None or mom is None:
            continue
        if bias > -6:  # 放宽#06原始<-10, 增加样本
            continue
        if roe < 8:
            continue
        # 超卖越深越加分, 但动量不能太差
        score = abs(bias) * 2 + vol_momentum_score(ind) * 0.7 + roe * 0.4 - risk_penalty(ind)
        if score <= 0:
            continue
        rows.append({"代码": code, "名称": name_map.get(code, ""), "score": score})
    rows.sort(key=lambda x: x["score"], reverse=True)
    return rows[:top_n]


def personal_p3_growth_quality_momentum(indicators, name_map, ind_map, top_n=10):
    """P3: 成长质量动量

    逻辑: PEG成长 + 动量质量, 重点看利润增速/估值/趋势。
    """
    rows = []
    for code, ind in indicators.items():
        if sf.is_st_name(name_map.get(code, "")):
            continue
        if not sf.passes_liquidity(ind):
            continue
        pe = ind.get("pe")
        np_yoy = ind.get("np_yoy")
        roe = safe_num(ind.get("roe"))
        mom = ind.get("momentum_60d")
        if not pe or pe <= 0 or pe > 60 or not np_yoy or np_yoy <= 0 or mom is None:
            continue
        peg = pe / np_yoy
        if peg > 1.2:
            continue
        score = (1.2 - peg) * 35 + vol_momentum_score(ind) + roe * 0.5 - risk_penalty(ind)
        if score <= 0:
            continue
        rows.append({"代码": code, "名称": name_map.get(code, ""), "score": score})
    rows.sort(key=lambda x: x["score"], reverse=True)
    return rows[:top_n]


# 兼容旧引用
P4_EXCLUDE_INDUSTRY_KW = sf.P4_EXCLUDE_INDUSTRY_KW


def _p4_industry_excluded(industry):
    """判断行业是否在 P4 排除名单"""
    return sf.industry_excluded(industry)


def personal_p4_balanced_three_factor(indicators, name_map, ind_map, top_n=0):
    """P4: 进攻成长动量 (质量+成长+动量+估值-风险-过热)

    过滤: ST + 行业排除 + 流动性; 短线过热用软扣分, 买点追高由 P5 控制。
    top_n=0 表示不限制 (网页展示全部候选); 回测引擎会显式传 max_positions(=10)。
    """
    return sf.p4_aggressive_rows(
        indicators,
        name_map,
        ind_map,
        top_n=top_n,
        max_per_industry=2,
        exclude_industries=True,
    )


PERSONAL_STRATEGIES = [
    ("P1", "质量动量软排雷", personal_p1_quality_momentum_soft),
    ("P2", "低回撤动量反转", personal_p2_low_drawdown_reversal_momentum),
    ("P3", "成长质量动量", personal_p3_growth_quality_momentum),
    ("P4", "进攻成长动量", personal_p4_balanced_three_factor),
]
