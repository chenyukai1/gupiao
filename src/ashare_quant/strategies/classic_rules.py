"""
多策略选股系统 - 13策略全市场扫描
基于日K线 + 基本面数据, 一次性预计算所有指标, 13个策略并行筛选
输出: 多策略选股报告.xlsx (14个Sheet: 1汇总 + 13策略明细)

策略清单:
  A-趋势: #1均线多头 #2MACD金叉 #3布林突破
  B-回归: #4RSI超卖 #5布林下轨 #6乖离超卖
  C-量价: #7放量突破 #8缩量回调
  D-基本面: #9格雷厄姆 #10PEG成长 #11高质量
  E-多因子: #12动量质量 #13低波高ROE
"""

from collections import defaultdict

from ashare_quant.strategies import factors as sf

TOP_N = 50  # 策略#12/#13 返回固定数量


# ===================== 工具函数 =====================



# ===================== 数据加载 =====================







# ===================== 指标预计算 =====================



# ===================== 指标预计算落盘 =====================

# indicators_daily 表存储最新交易日的全市场指标, 扫描时直接读取, 避免每次重算






# ===================== 策略函数 =====================
# 统一返回: list of dict, 每个dict包含 code + 策略特有字段


def _eligible_stock(code, ind, name_map, min_amount=5_000_000.0):
    """经典策略通用质量门槛: 非ST + 基础流动性。"""
    name = name_map.get(code, "")
    if sf.is_st_name(name):
        return False
    if not sf.passes_liquidity(ind, min_avg_amount=min_amount):
        return False
    # 涨停追高票不进技术突破类候选 (回归类策略自行决定)
    chg = ind.get("change_pct")
    if chg is not None and float(chg) >= 9.8:
        return False
    return True


def _base_row(code, ind, name_map, ind_map):
    """构建基础行"""
    return {
        "代码": code,
        "名称": name_map.get(code, ""),
        "行业": ind_map.get(code, ""),
        "现价": ind["price"],
        "涨跌%": ind["change_pct"],
        "PE": ind.get("pe"),
        "PB": ind.get("pb"),
        "ROE%": ind.get("roe"),
        "净利润(亿)": round(ind["ni"] / 1e8, 2) if ind.get("ni") else None,
    }


def strategy_01_ma_bull(indicators, name_map, ind_map):
    """均线多头排列: MA5>MA10>MA20>MA60, 价格>MA5"""
    results = []
    for code, ind in indicators.items():
        if not _eligible_stock(code, ind, name_map):
            continue
        ma5, ma10, ma20, ma60 = ind["ma5"], ind["ma10"], ind["ma20"], ind["ma60"]
        if ma5 and ma10 and ma20 and ma60 and ma5 > ma10 > ma20 > ma60 and ind["price"] > ma5:
            row = _base_row(code, ind, name_map, ind_map)
            row["MA5"] = round(ma5, 2)
            row["MA10"] = round(ma10, 2)
            row["MA20"] = round(ma20, 2)
            row["MA60"] = round(ma60, 2)
            row["MA5偏离%"] = round((ind["price"] / ma5 - 1) * 100, 2)
            # 偏离过大视为追高, 排序偏好温和多头
            if row["MA5偏离%"] > 12:
                continue
            results.append(row)
    results.sort(key=lambda x: x["MA5偏离%"])
    return results


def strategy_02_macd_golden(indicators, name_map, ind_map):
    """MACD金叉趋势: DIF上穿DEA + 价格>MA60"""
    results = []
    for code, ind in indicators.items():
        if not _eligible_stock(code, ind, name_map):
            continue
        if (ind["dif_prev"] is not None and ind["dea_prev"] is not None
                and ind["dif"] is not None and ind["dea"] is not None
                and ind["ma60"] is not None
                and ind["dif_prev"] < ind["dea_prev"]
                and ind["dif"] >= ind["dea"]
                and ind["price"] > ind["ma60"]):
            row = _base_row(code, ind, name_map, ind_map)
            row["DIF"] = round(ind["dif"], 4)
            row["DEA"] = round(ind["dea"], 4)
            row["MACD柱"] = round(ind["macd_hist"], 4) if ind["macd_hist"] else None
            row["MA60"] = round(ind["ma60"], 2)
            results.append(row)
    results.sort(key=lambda x: x.get("MACD柱") or 0, reverse=True)
    return results


def strategy_03_boll_mid_breakout(indicators, name_map, ind_map):
    """布林带突破中轨: 前日close<前日中轨, 当日close>当日中轨"""
    results = []
    for code, ind in indicators.items():
        if not _eligible_stock(code, ind, name_map):
            continue
        bm = ind["boll_mid"]
        pbm = ind["prev_boll_mid"]
        if bm and pbm and ind["prev_close"] < pbm and ind["price"] > bm:
            boll_pos = None
            if ind["boll_upper"] and ind["boll_lower"] and ind["boll_upper"] != ind["boll_lower"]:
                boll_pos = round((ind["price"] - ind["boll_lower"]) / (ind["boll_upper"] - ind["boll_lower"]) * 100, 1)
            row = _base_row(code, ind, name_map, ind_map)
            row["上轨"] = round(ind["boll_upper"], 2) if ind["boll_upper"] else None
            row["中轨"] = round(bm, 2)
            row["下轨"] = round(ind["boll_lower"], 2) if ind["boll_lower"] else None
            row["布林位置%"] = boll_pos
            results.append(row)
    results.sort(key=lambda x: x.get("布林位置%") or 0)
    return results


def strategy_04_rsi_oversold(indicators, name_map, ind_map):
    """RSI超卖反弹: RSI<30 + 收阳线"""
    results = []
    for code, ind in indicators.items():
        if not _eligible_stock(code, ind, name_map):
            continue
        if ind["rsi14"] is not None and ind["rsi14"] < 30 and ind["is_yang"]:
            row = _base_row(code, ind, name_map, ind_map)
            row["RSI14"] = ind["rsi14"]
            results.append(row)
    results.sort(key=lambda x: x.get("RSI14") or 100)
    return results


def strategy_05_boll_lower_rebound(indicators, name_map, ind_map):
    """布林下轨反弹: low<=下轨, close>下轨, 收阳"""
    results = []
    for code, ind in indicators.items():
        if not _eligible_stock(code, ind, name_map):
            continue
        bl = ind["boll_lower"]
        if bl and ind["low"] <= bl and ind["price"] > bl and ind["is_yang"]:
            boll_pos = None
            if ind["boll_upper"] and bl and ind["boll_upper"] != bl:
                boll_pos = round((ind["price"] - bl) / (ind["boll_upper"] - bl) * 100, 1)
            row = _base_row(code, ind, name_map, ind_map)
            row["下轨"] = round(bl, 2)
            row["中轨"] = round(ind["boll_mid"], 2) if ind["boll_mid"] else None
            row["布林位置%"] = boll_pos
            results.append(row)
    results.sort(key=lambda x: x.get("布林位置%") or 0)
    return results


def strategy_06_bias_oversold(indicators, name_map, ind_map):
    """乖离率超卖: BIAS(20) < -10%"""
    results = []
    for code, ind in indicators.items():
        if not _eligible_stock(code, ind, name_map):
            continue
        if ind["bias20"] is not None and ind["bias20"] < -10:
            row = _base_row(code, ind, name_map, ind_map)
            row["BIAS20"] = ind["bias20"]
            row["MA20"] = round(ind["ma20"], 2) if ind["ma20"] else None
            results.append(row)
    results.sort(key=lambda x: x.get("BIAS20") or 0)
    return results


def strategy_07_volume_breakout(indicators, name_map, ind_map):
    """放量突破: 量>5日均量×2 + 创20日新高 + 价格>5"""
    results = []
    for code, ind in indicators.items():
        if not _eligible_stock(code, ind, name_map):
            continue
        vm5 = ind["vol_ma5"]
        h20 = ind["high_20d"]
        if (vm5 > 0 and h20 and ind["price"] > 5
                and ind["vol_today"] > vm5 * 2
                and ind["high"] >= h20):
            vol_ratio = round(ind["vol_today"] / vm5, 2)
            row = _base_row(code, ind, name_map, ind_map)
            row["量比"] = vol_ratio
            row["5日均量(万手)"] = round(vm5 / 10000, 2) if vm5 else None
            row["20日高点"] = round(h20, 2)
            results.append(row)
    results.sort(key=lambda x: x.get("量比") or 0, reverse=True)
    return results


def strategy_08_volume_shrink(indicators, name_map, ind_map):
    """缩量回调: 回踩MA20(±2%) + 近5日量/前5日量<0.6"""
    results = []
    for code, ind in indicators.items():
        if not _eligible_stock(code, ind, name_map):
            continue
        ma20 = ind["ma20"]
        vs = ind["vol_shrink"]
        if ma20 and ma20 > 0 and vs is not None and vs < 0.6:
            deviation = abs(ind["low"] - ma20) / ma20
            if deviation < 0.02 or (ind["low"] <= ma20 <= ind["price"]):
                row = _base_row(code, ind, name_map, ind_map)
                row["MA20"] = round(ma20, 2)
                row["缩量比"] = round(vs, 2)
                row["MA20偏离%"] = round(deviation * 100, 2)
                results.append(row)
    results.sort(key=lambda x: x.get("缩量比") or 1)
    return results


def strategy_09_graham(indicators, name_map, ind_map):
    """格雷厄姆价值: PE<15, PB<1.5, 净利润>0"""
    results = []
    for code, ind in indicators.items():
        if not _eligible_stock(code, ind, name_map):
            continue
        pe = ind.get("pe")
        pb = ind.get("pb")
        ni = ind.get("ni")
        if pe and pe > 0 and pe < 15 and pb and pb > 0 and pb < 1.5 and ni and ni > 0:
            row = _base_row(code, ind, name_map, ind_map)
            row["EPS"] = round(ind["eps"], 2) if ind["eps"] else None
            row["BPS"] = round(ind["bps"], 2) if ind["bps"] else None
            results.append(row)
    results.sort(key=lambda x: (x.get("ROE%") or 0), reverse=True)
    return results


def strategy_10_peg(indicators, name_map, ind_map):
    """PEG成长: PEG<1, PE<50, 利润正增长"""
    results = []
    for code, ind in indicators.items():
        if not _eligible_stock(code, ind, name_map):
            continue
        pe = ind.get("pe")
        np_yoy = ind.get("np_yoy")
        if (pe and pe > 0 and pe < 50
                and np_yoy and np_yoy > 0):
            peg = pe / np_yoy
            if peg < 1:
                row = _base_row(code, ind, name_map, ind_map)
                row["利润增速%"] = round(np_yoy, 2)
                row["PEG"] = round(peg, 2)
                results.append(row)
    results.sort(key=lambda x: x.get("PEG") or 1)
    return results


def strategy_11_quality(indicators, name_map, ind_map):
    """高质量: ROE>15%, 毛利率>30%, 盈利 + 财务排雷

    排雷条件 (过滤财技粉饰/业绩变脸股):
      - 经营现金流 ocfps > 0  (利润有真金白银支撑, 非纸面利润)
      - 净利润增速 > 营收增速  (增长靠主业, 非变卖资产/并购并表)
      - 业绩变脸剔除: 上一期正增长但本期转负 (趋势恶化)
    """
    results = []
    for code, ind in indicators.items():
        if not _eligible_stock(code, ind, name_map):
            continue
        roe = ind.get("roe")
        gm = ind.get("gm")
        ni = ind.get("ni")
        if not (roe and roe > 15 and gm and gm > 30 and ni and ni > 0):
            continue
        # ── 排雷: 现金流为正 ──
        ocfps = ind.get("ocfps")
        if ocfps is None or ocfps <= 0:
            continue
        # ── 排雷: 净利增速 > 营收增速 (增长靠主业) ──
        np_yoy = ind.get("np_yoy")
        rev_yoy = ind.get("rev_yoy")
        if np_yoy is not None and rev_yoy is not None:
            if rev_yoy > 5 and np_yoy < rev_yoy:
                continue
        # ── 排雷: 业绩变脸 (上一期正增长, 本期转负) ──
        prev_np_yoy = ind.get("prev_np_yoy")
        if (prev_np_yoy is not None and prev_np_yoy > 10
                and np_yoy is not None and np_yoy < 0):
            continue
        row = _base_row(code, ind, name_map, ind_map)
        row["毛利率%"] = round(gm, 2)
        row["经营现金流"] = round(ocfps, 3) if ocfps else None
        row["净利增速%"] = round(np_yoy, 2) if np_yoy is not None else None
        row["营收增速%"] = round(rev_yoy, 2) if rev_yoy is not None else None
        results.append(row)
    results.sort(key=lambda x: (x.get("ROE%") or 0), reverse=True)
    return results


def strategy_12_momentum_quality(indicators, name_map, ind_map):
    """动量+质量: 60日涨幅Top50 + ROE>10% + 量能确认 (避免裸追高)

    改进 (降低回撤):
      - 量能确认: 当日量 > 5日均量 (资金真实推动, 非缩量虚涨)
      - 不接盘顶部: 价格偏离MA60 ≤ 40% (偏离过大的高位股降权/剔除)
      - 复合排序: 动量分 × 量能健康度, 而非裸60日涨幅
    """
    candidates = []
    for code, ind in indicators.items():
        if not _eligible_stock(code, ind, name_map):
            continue
        mom = ind.get("momentum_60d")
        roe = ind.get("roe")
        if mom is None or not (roe and roe > 10):
            continue
        # ── 量能确认: 当日量 > 5日均量 ──
        vol_today = ind.get("vol_today") or 0
        vol_ma5 = ind.get("vol_ma5") or 0
        if vol_ma5 <= 0 or vol_today <= 0:
            continue
        vol_ratio = vol_today / vol_ma5
        if vol_ratio < 1.0:           # 缩量上涨, 动量不可靠
            continue
        # ── 不接盘顶部: 偏离MA60 过大则剔除 ──
        ma60 = ind.get("ma60")
        price = ind.get("price")
        if ma60 and ma60 > 0 and price:
            dev_ma60 = (price / ma60 - 1) * 100
            if dev_ma60 > 40:          # 偏离MA60超40%, 高位追涨风险大
                continue
        else:
            dev_ma60 = 0
        # 复合分: 动量为主, 量能健康度小幅加成
        score = mom + (vol_ratio - 1) * 5
        candidates.append((code, ind, mom, score, vol_ratio, dev_ma60))
    candidates.sort(key=lambda x: x[3], reverse=True)   # 按复合分排序
    results = []
    for rank, (code, ind, mom, score, vol_ratio, dev_ma60) in enumerate(candidates[:TOP_N], 1):
        row = _base_row(code, ind, name_map, ind_map)
        row["60日涨幅%"] = round(mom, 2)
        row["量比"] = round(vol_ratio, 2)
        row["偏离MA60%"] = round(dev_ma60, 2)
        row["排名"] = rank
        results.append(row)
    return results


def strategy_13_low_vol_quality(indicators, name_map, ind_map):
    """低波动+高ROE: 60日波动率最低Top50 + ROE>10%"""
    candidates = []
    for code, ind in indicators.items():
        if not _eligible_stock(code, ind, name_map):
            continue
        vol = ind.get("volatility_60d")
        roe = ind.get("roe")
        ni = ind.get("ni")
        if vol is not None and roe and roe > 10 and ni and ni > 0:
            candidates.append((code, ind, vol))
    candidates.sort(key=lambda x: x[2])
    results = []
    for rank, (code, ind, vol) in enumerate(candidates[:TOP_N], 1):
        row = _base_row(code, ind, name_map, ind_map)
        row["60日波动率%"] = round(vol, 2)
        row["排名"] = rank
        results.append(row)
    return results


# ===================== 综合评分 =====================

def compute_scores(all_results, indicators):
    """计算综合评分: 因子分为主, 策略共振小幅加分"""
    hit_map = defaultdict(list)  # code -> [策略编号列表]
    for sr in all_results:
        for row in sr["stocks"]:
            hit_map[row["代码"]].append(sr["id"])

    scores = {}
    for code, hits in hit_map.items():
        ind = indicators.get(code, {})
        factor_score = sf.composite_factor_score(ind)
        unique_hits = len(set(hits))
        resonance_bonus = min(unique_hits, 4) * 3
        if "#P4" in hits:
            resonance_bonus += 5
        scores[code] = round(min(factor_score + resonance_bonus, 100), 2)
    return scores, hit_map


