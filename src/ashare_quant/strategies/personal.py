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
        roe = safe_num(ind.get('roe'))
        gm = safe_num(ind.get('gm'))
        ni = safe_num(ind.get('ni'))
        mom = ind.get('momentum_60d')
        if mom is None or ni <= 0 or roe < 8:
            continue
        # 质量分
        quality = min(35, roe * 0.8) + min(20, max(0, gm) * 0.25)
        # 动量量能分
        momentum = vol_momentum_score(ind)
        # 成长分
        growth = max(-10, min(20, safe_num(ind.get('np_yoy')) * 0.2))
        # 风险扣分
        penalty = risk_penalty(ind)
        score = quality + momentum + growth - penalty
        if score <= 0:
            continue
        rows.append({'代码': code, '名称': name_map.get(code, ''), 'score': score})
    rows.sort(key=lambda x: x['score'], reverse=True)
    return rows[:top_n]


def personal_p2_low_drawdown_reversal_momentum(indicators, name_map, ind_map, top_n=10):
    """P2: 低回撤动量反转

    逻辑: 乖离超卖(BIAS<-10)后, 只选质量/动量仍在的股票。
    目标: 接近之前回测里表现好的 #06+#12, 主打低回撤。
    """
    rows = []
    for code, ind in indicators.items():
        bias = ind.get('bias20')
        mom = ind.get('momentum_60d')
        roe = safe_num(ind.get('roe'))
        if bias is None or mom is None:
            continue
        if bias > -6:          # 放宽#06原始<-10, 增加样本
            continue
        if roe < 8:
            continue
        # 超卖越深越加分, 但动量不能太差
        score = abs(bias) * 2 + vol_momentum_score(ind) * 0.7 + roe * 0.4 - risk_penalty(ind)
        if score <= 0:
            continue
        rows.append({'代码': code, '名称': name_map.get(code, ''), 'score': score})
    rows.sort(key=lambda x: x['score'], reverse=True)
    return rows[:top_n]


def personal_p3_growth_quality_momentum(indicators, name_map, ind_map, top_n=10):
    """P3: 成长质量动量

    逻辑: PEG成长 + 动量质量, 重点看利润增速/估值/趋势。
    """
    rows = []
    for code, ind in indicators.items():
        pe = ind.get('pe')
        np_yoy = ind.get('np_yoy')
        roe = safe_num(ind.get('roe'))
        mom = ind.get('momentum_60d')
        if not pe or pe <= 0 or pe > 60 or not np_yoy or np_yoy <= 0 or mom is None:
            continue
        peg = pe / np_yoy
        if peg > 1.2:
            continue
        score = (1.2 - peg) * 35 + vol_momentum_score(ind) + roe * 0.5 - risk_penalty(ind)
        if score <= 0:
            continue
        rows.append({'代码': code, '名称': name_map.get(code, ''), 'score': score})
    rows.sort(key=lambda x: x['score'], reverse=True)
    return rows[:top_n]


P4_EXCLUDE_INDUSTRY_KW = [
    '货币金融',        # 银行
    '煤炭开采',        # 煤炭
    '房地产',          # 地产
    '医药制造',        # 中药 (证监会大类近似=全部医药制造)
    '酒、饮料',        # 白酒 (证监会大类近似=全部酒/饮料/茶)
    # ── 红利股行业代理 (典型高股息低估值行业) ──
    '黑色金属冶炼',    # 钢铁
    '电力、热力',      # 电力
    '道路运输',        # 高速公路
    '石油和天然气开采',# 石油
    '燃气生产',        # 燃气
]


def _p4_industry_excluded(industry):
    """判断行业是否在 P4 排除名单"""
    if not industry:
        return False
    return any(kw in industry for kw in P4_EXCLUDE_INDUSTRY_KW)


def personal_p4_balanced_three_factor(indicators, name_map, ind_map, top_n=0):
    """P4: 均衡三因子

    逻辑: 质量 + 成长 + 动量 + 估值, 风险软扣分。
    目标: 收益/回撤更均衡, 作为最终个人策略候选。

    过滤: 动量硬门槛(剔深跌) + 行业排除(银行/煤炭/地产/中药/白酒/红利代理)。
    top_n=0 表示不限制 (网页展示全部候选); 回测引擎会显式传 max_positions(=10)。
    """
    return sf.p4_aggressive_rows(indicators, name_map, ind_map, top_n=top_n, max_per_industry=2)
    rows = []
    for code, ind in indicators.items():
        roe = safe_num(ind.get('roe'))
        gm = safe_num(ind.get('gm'))
        ni = safe_num(ind.get('ni'))
        mom = ind.get('momentum_60d')
        pe = ind.get('pe')
        pb = ind.get('pb')
        if mom is None or ni <= 0 or roe < 6:
            continue
        # ── 行业排除: 银行/煤炭/地产/中药/白酒 + 红利代理 ──
        if _p4_industry_excluded(ind_map.get(code, '')):
            continue
        # ── 动量硬门槛: 剔除深跌/下降趋势股 ──
        # 避免"业绩好但股价崩"的股票靠基本面高分入选 (如江苏索普 60日-42%)
        if mom < -20:
            continue
        ma60 = safe_num(ind.get('ma60'))
        price = safe_num(ind.get('price'))
        if ma60 > 0 and price > 0:
            dev_ma60 = (price / ma60 - 1) * 100
            if dev_ma60 < -15:          # 低于MA60超15%, 处于明显下降趋势
                continue
        else:
            dev_ma60 = 0
        quality = min(30, roe * 0.9) + min(15, max(0, gm) * 0.2)
        growth = max(-10, min(25, safe_num(ind.get('np_yoy')) * 0.25))
        momentum = vol_momentum_score(ind) * 0.8
        valuation = 0
        if pe and pe > 0:
            valuation += max(-10, min(15, (35 - pe) * 0.5))
        if pb and pb > 0:
            valuation += max(-8, min(8, (4 - pb) * 1.5))
        score = quality + growth + momentum + valuation - risk_penalty(ind)
        if score <= 10:
            continue
        row = {
            '代码': code,
            '名称': name_map.get(code, ''),
            '行业': ind_map.get(code, ''),
            '现价': ind.get('price'),
            '涨跌%': ind.get('change_pct'),
            'PE': ind.get('pe'),
            'PB': ind.get('pb'),
            'ROE%': ind.get('roe'),
            '净利润(亿)': round(ind.get('ni') / 1e8, 2) if ind.get('ni') else None,
            'score': round(score, 2),
            '60日涨幅%': round(mom, 2) if mom is not None else None,
            '净利增速%': round(ind.get('np_yoy'), 2) if ind.get('np_yoy') is not None else None,
            '风险扣分': round(risk_penalty(ind), 2),
        }
        rows.append(row)
    rows.sort(key=lambda x: x['score'], reverse=True)
    return rows if top_n <= 0 else rows[:top_n]


PERSONAL_STRATEGIES = [
    ('P1', '质量动量软排雷', personal_p1_quality_momentum_soft),
    ('P2', '低回撤动量反转', personal_p2_low_drawdown_reversal_momentum),
    ('P3', '成长质量动量', personal_p3_growth_quality_momentum),
    ('P4', '进攻成长动量', personal_p4_balanced_three_factor),
]
