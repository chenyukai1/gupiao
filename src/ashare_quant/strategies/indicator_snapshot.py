"""把行情与基本面快照转换为策略统一指标字典。"""

from ashare_quant.core import indicators as techlib
from ashare_quant.core.codes import code_to_fund

def compute_all_indicators(kline_data, fund_map, st_set, name_map):
    """一次遍历, 为每只股票计算所有指标, 返回 {code: {指标dict}}"""
    def window_return(values, days):
        if len(values) <= days or values[-days - 1] <= 0:
            return None
        return round((values[-1] / values[-days - 1] - 1) * 100, 2)

    def max_daily_change(values, days):
        if len(values) <= 1:
            return None
        start = max(1, len(values) - days)
        changes = []
        for i in range(start, len(values)):
            if values[i - 1] > 0:
                changes.append((values[i] / values[i - 1] - 1) * 100)
        return round(max(changes), 2) if changes else None

    indicators = {}
    for code, bars in kline_data.items():
        # 过滤
        if code in st_set:
            continue
        name = name_map.get(code, "")
        if not name or "ST" in name:
            continue
        closes = bars["closes"]
        highs = bars["highs"]
        lows = bars["lows"]
        vols = bars["volumes"]
        opens = bars["opens"]

        if len(closes) < 65:
            continue
        # 停牌检测
        if vols[-1] == 0 or vols[-1] is None:
            continue

        ind = {}
        price = closes[-1]
        prev_close = closes[-2] if len(closes) >= 2 else price
        opn = opens[-1]

        ind["price"] = price
        ind["prev_close"] = prev_close
        ind["open"] = opn
        ind["high"] = highs[-1]
        ind["low"] = lows[-1]
        ind["is_yang"] = price > opn
        ind["change_pct"] = round((price / prev_close - 1) * 100, 2) if prev_close > 0 else 0
        ind["chg_3d"] = window_return(closes, 3)
        ind["chg_5d"] = window_return(closes, 5)
        ind["max_chg_3d"] = max_daily_change(closes, 3)
        ind["max_chg_5d"] = max_daily_change(closes, 5)

        # 均线
        ind["ma5"] = techlib.calc_ma(closes, 5)
        ind["ma10"] = techlib.calc_ma(closes, 10)
        ind["ma20"] = techlib.calc_ma(closes, 20)
        ind["ma60"] = techlib.calc_ma(closes, 60)

        # MACD
        dif, dea, hist = techlib.calc_macd(closes)
        if dif and len(dif) >= 2:
            ind["dif"] = dif[-1]
            ind["dea"] = dea[-1]
            ind["dif_prev"] = dif[-2]
            ind["dea_prev"] = dea[-2]
            ind["macd_hist"] = hist[-1] if hist else None
        else:
            ind["dif"] = ind["dea"] = ind["dif_prev"] = ind["dea_prev"] = ind["macd_hist"] = None

        # 布林带
        boll = techlib.calc_bollinger(closes)
        ind["boll_upper"], ind["boll_mid"], ind["boll_lower"] = boll
        # 前一日布林 (用于策略#3和#5)
        if len(closes) >= 22:
            boll_prev = techlib.calc_bollinger(closes[:-1])
            ind["prev_boll_mid"] = boll_prev[1]
            ind["prev_boll_lower"] = boll_prev[2]
        else:
            ind["prev_boll_mid"] = None
            ind["prev_boll_lower"] = None

        # RSI
        ind["rsi14"] = techlib.calc_rsi(closes, 14)

        # BIAS
        ind["bias20"] = techlib.calc_bias(closes, 20)

        # 量价
        ind["vol_today"] = vols[-1]
        ind["vol_ma5"] = sum(vols[-6:-1]) / 5 if len(vols) >= 6 else 0
        ind["high_20d"] = max(highs[-20:]) if len(highs) >= 20 else None
        if len(vols) >= 11:
            recent_5 = sum(vols[-5:])
            prev_5 = sum(vols[-10:-5])
            ind["vol_shrink"] = recent_5 / prev_5 if prev_5 > 0 else None
        else:
            ind["vol_shrink"] = None

        # 动量/波动
        ind["momentum_20d"] = techlib.calc_momentum(closes, 20)
        ind["momentum_60d"] = techlib.calc_momentum(closes, 60)
        ind["volatility_20d"] = techlib.calc_volatility(closes, 20)
        ind["volatility_60d"] = techlib.calc_volatility(closes, 60)
        # 抗磨损动量等策略用: 20日均成交额
        amounts = bars.get("amounts") or []
        if len(amounts) >= 20:
            ind["amount_ma20"] = sum(amounts[-20:]) / 20
        elif amounts:
            ind["amount_ma20"] = sum(amounts) / len(amounts)
        else:
            # 无成交额字段时用 现价×5日均量 近似
            ind["amount_ma20"] = (
                price * ind["vol_ma5"] if ind.get("vol_ma5") else None
            )

        # 基本面
        fc = code_to_fund(code)
        f = fund_map.get(fc, {})
        ind["eps"] = f.get("eps")
        ind["bps"] = f.get("bps")
        ind["roe"] = f.get("roe")
        ind["gm"] = f.get("gm")
        ind["ni"] = f.get("ni")
        ind["np_yoy"] = f.get("np_yoy")
        ind["prev_np_yoy"] = f.get("prev_np_yoy")
        ind["ocfps"] = f.get("ocfps")      # 每股经营现金流 (排雷用)
        ind["rev_yoy"] = f.get("rev_yoy")  # 营收同比 (排雷: 净利增速 vs 营收增速)

        # PE / PB
        eps = ind["eps"]
        bps = ind["bps"]
        ind["pe"] = round(price / eps, 2) if eps and eps > 0 and price > 0 else None
        ind["pb"] = round(price / bps, 2) if bps and bps > 0 and price > 0 else None

        indicators[code] = ind

    return indicators
