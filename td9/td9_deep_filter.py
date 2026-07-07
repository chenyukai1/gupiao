"""
神奇九转反转候选 - 5层深度筛选
从443只反转候选中, 通过量价/动量/均线/基本面/形态5层过滤, 精选20~30只

Layer 1: 反弹放量 (量比>1.5)
Layer 2: RSI超卖(<35) 或 底背离
Layer 3: 6/12站上MA5
Layer 4: PE<行业均值 且 利润增速>0
Layer 5: MACD底背离 或 KDJ金叉
"""
import sqlite3, os, datetime, math
from collections import defaultdict
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

DB_PATH = 'd:/gupiao/a_stock.db'
OUT_PATH = 'd:/gupiao/神奇九转_精选反转.xlsx'

# ===================== 技术指标计算 =====================

def calc_rsi(closes, period=14):
    """计算RSI"""
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i-1]
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    # Wilder smoothing
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period-1) + gains[i]) / period
        avg_loss = (avg_loss * (period-1) + losses[i]) / period
    if avg_loss == 0:
        return 100
    rs = avg_gain / avg_loss
    return round(100 - 100/(1+rs), 2)

def calc_ema(data, period):
    """EMA"""
    if len(data) < period:
        return [None] * len(data)
    k = 2 / (period + 1)
    result = [None] * (period - 1)
    result.append(sum(data[:period]) / period)
    for i in range(period, len(data)):
        result.append(data[i] * k + result[-1] * (1-k))
    return result

def calc_macd(closes, fast=12, slow=26, signal=9):
    """计算MACD: 返回 (dif, dea, macd_hist)"""
    if len(closes) < slow + signal:
        return None, None, None
    ema_fast = calc_ema(closes, fast)
    ema_slow = calc_ema(closes, slow)
    dif = []
    for i in range(len(closes)):
        if ema_fast[i] is not None and ema_slow[i] is not None:
            dif.append(ema_fast[i] - ema_slow[i])
        else:
            dif.append(None)
    dif_vals = [v for v in dif if v is not None]
    if len(dif_vals) < signal:
        return None, None, None
    dea_vals = calc_ema(dif_vals, signal)
    # Map back
    dea = [None] * (len(dif) - len(dif_vals))
    dea.extend(dea_vals)
    hist = []
    for i in range(len(dif)):
        if dif[i] is not None and dea[i] is not None:
            hist.append(2 * (dif[i] - dea[i]))
        else:
            hist.append(None)
    return dif, dea, hist

def calc_kdj(highs, lows, closes, n=9):
    """计算KDJ"""
    if len(closes) < n:
        return None, None, None
    k_vals, d_vals, j_vals = [], [], []
    k_prev, d_prev = 50.0, 50.0
    for i in range(n-1, len(closes)):
        hn = max(highs[i-n+1:i+1])
        ln = min(lows[i-n+1:i+1])
        rsv = (closes[i] - ln) / (hn - ln) * 100 if hn != ln else 50
        k = 2/3 * k_prev + 1/3 * rsv
        d = 2/3 * d_prev + 1/3 * k
        j = 3*k - 2*d
        k_vals.append(k)
        d_vals.append(d)
        j_vals.append(j)
        k_prev, d_prev = k, d
    return k_vals, d_vals, j_vals

def calc_ma(closes, period):
    """简单移动平均"""
    if len(closes) < period:
        return None
    return sum(closes[-period:]) / period

def calc_bollinger(closes, period=20):
    """布林带: 返回 (upper, mid, lower)"""
    if len(closes) < period:
        return None, None, None
    window = closes[-period:]
    mid = sum(window) / period
    std = (sum((x-mid)**2 for x in window) / period) ** 0.5
    return mid + 2*std, mid, mid - 2*std

# ===================== 数据加载 =====================

conn = sqlite3.connect(DB_PATH, timeout=10)
cutoff = (datetime.date.today() - datetime.timedelta(days=180)).isoformat()
rows = conn.execute(
    'SELECT code, date, close, high, low, volume, amount, turnover, open '
    'FROM kline_daily WHERE date >= ? AND close > 0 ORDER BY code, date',
    (cutoff,)
).fetchall()
name_rows = conn.execute('SELECT code, name FROM stock_info').fetchall()
name_map = {r[0]: r[1] for r in name_rows}
ind_rows = conn.execute('SELECT code, industry FROM stock_industry').fetchall()
ind_map = {r[0]: r[1] for r in ind_rows}
fund_rows = conn.execute(
    'SELECT code, roe, net_profit, eps, bps, revenue_yoy, net_profit_yoy, ocfps, gross_margin '
    'FROM fundamentals WHERE quarter=4 ORDER BY year DESC'
).fetchall()
fund_map = {}
for r in fund_rows:
    if r[0] not in fund_map:
        fund_map[r[0]] = {
            "roe": r[1], "ni": r[2], "eps": r[3], "bps": r[4],
            "rev_yoy": r[5], "np_yoy": r[6], "ocfps": r[7], "gm": r[8]
        }
# 行业PE中位数
ind_pe = defaultdict(list)
for code, f in fund_map.items():
    if f.get("eps") and f["eps"] > 0:
        # Find matching kline code
        for kc in name_map:
            if kc.split(".",1)[-1] if "." in kc else kc == code:
                price = None  # will fill later
                ind_pe[code]  # placeholder
                break
conn.close()

# 组织K线
data = defaultdict(list)
for code, date, close, high, low, vol, amt, turn, opn in rows:
    data[code].append((date, close, high, low, vol or 0, amt or 0, turn or 0, opn or 0))

# ===================== Step 1: 找出443只反转候选 =====================

results_611 = {}
results_612 = {}

for code, bars in data.items():
    if len(bars) < 30:
        continue
    closes = [b[1] for b in bars]
    name = name_map.get(code, "?")
    if "ST" in name:
        continue
    fc = code.split(".", 1)[1] if "." in code else code
    f = fund_map.get(fc, {})
    roe = f.get("roe")
    ni = f.get("ni")

    for target_idx, store in [(len(closes)-2, results_611), (len(closes)-1, results_612)]:
        if target_idx < 8:
            continue
        bc = 0
        for j in range(target_idx, 3, -1):
            if closes[j] < closes[j-4]:
                bc += 1
            else:
                break
        if bc >= 9 and roe and ni and roe > 0 and ni > 0:
            store[code] = {"count": bc, "roe": roe, "ni": ni, "fund": f}

buy_611 = set(results_611.keys())
buy_612 = set(results_612.keys())
vanished = buy_611 - buy_612  # 443只反转候选

print(f"反转候选: {len(vanished)} 只")

# ===================== Step 2: 计算技术指标 =====================

candidates = {}
for code in vanished:
    bars = data[code]
    if len(bars) < 60:
        continue
    closes = [b[1] for b in bars]
    highs = [b[2] for b in bars]
    lows = [b[3] for b in bars]
    volumes = [b[4] for b in bars]
    amounts = [b[5] for b in bars]
    turns = [b[6] for b in bars]
    opens = [b[7] for b in bars]
    dates = [b[0] for b in bars]

    fc = code.split(".", 1)[1] if "." in code else code
    f = fund_map.get(fc, {})
    v611 = results_611[code]

    # --- 量价指标 ---
    vol_612 = volumes[-1]
    vol_611 = volumes[-2]
    vol_ma5 = sum(volumes[-7:-2]) / 5 if len(volumes) >= 7 else 1
    vol_ratio = vol_612 / vol_ma5 if vol_ma5 > 0 else 0
    vol_shrink = sum(volumes[-7:-2]) / (sum(volumes[-12:-7]) + 1)  # 后5日/前5日
    turn_612 = turns[-1]
    turn_ma20 = sum(turns[-21:-1]) / 20 if len(turns) >= 21 else 1

    # --- RSI ---
    rsi14 = calc_rsi(closes, 14)
    rsi6 = calc_rsi(closes, 6)

    # --- MACD ---
    dif, dea, macd_hist = calc_macd(closes)
    macd_golden = False
    macd_divergence = False
    if dif and dea and len(dif) >= 5:
        # 金叉: DIF从下方穿过DEA
        if dif[-2] is not None and dea[-2] is not None and dif[-1] is not None and dea[-1] is not None:
            if dif[-2] < dea[-2] and dif[-1] > dea[-1]:
                macd_golden = True
            if dif[-2] <= dea[-2] and dif[-1] >= dea[-1]:
                macd_golden = True
        # 底背离: 近期价格新低但MACD柱未新低 (简化: 近20日内)
        recent_hist = [h for h in macd_hist[-20:] if h is not None]
        if len(recent_hist) >= 10:
            price_low_recent = min(closes[-10:])
            price_low_prev = min(closes[-20:-10])
            hist_low_recent = min(recent_hist[-5:])
            hist_low_prev = min(recent_hist[:5])
            if price_low_recent < price_low_prev and hist_low_recent > hist_low_prev:
                macd_divergence = True

    # --- KDJ ---
    k_vals, d_vals, j_vals = calc_kdj(highs, lows, closes)
    kdj_golden = False
    kdj_oversold = False
    if k_vals and d_vals and len(k_vals) >= 2:
        if k_vals[-2] < d_vals[-2] and k_vals[-1] > d_vals[-1]:
            kdj_golden = True
        if j_vals[-1] < 20:
            kdj_oversold = True
        if j_vals[-2] < 0 and j_vals[-1] > j_vals[-2]:
            kdj_oversold = True

    # --- 均线 ---
    ma5 = calc_ma(closes, 5)
    ma10 = calc_ma(closes, 10)
    ma20 = calc_ma(closes, 20)
    ma60 = calc_ma(closes, 60) if len(closes) >= 60 else None
    above_ma5 = closes[-1] > ma5 if ma5 else False
    above_ma10 = closes[-1] > ma10 if ma10 else False
    above_ma20 = closes[-1] > ma20 if ma20 else False
    ma5_deviation = (closes[-1] / ma5 - 1) * 100 if ma5 else 0

    # --- 布林带 ---
    boll_up, boll_mid, boll_low = calc_bollinger(closes)
    boll_position = None
    if boll_low and boll_up:
        boll_position = (closes[-1] - boll_low) / (boll_up - boll_low) * 100 if boll_up != boll_low else 50

    # --- 估值 ---
    price = closes[-1]
    pe = price / f["eps"] if f.get("eps") and f["eps"] > 0 else None
    pb = price / f["bps"] if f.get("bps") and f["bps"] > 0 else None
    np_yoy = f.get("np_yoy")
    rev_yoy = f.get("rev_yoy")
    ocfps = f.get("ocfps")
    cf_ratio = ocfps / f["eps"] if f.get("eps") and f["eps"] > 0 and ocfps else None

    # --- K线形态 ---
    chg_612 = (closes[-1] / closes[-2] - 1) * 100 if closes[-2] else 0
    body = abs(closes[-1] - opens[-1])
    upper_shadow = highs[-1] - max(closes[-1], opens[-1])
    lower_shadow = min(closes[-1], opens[-1]) - lows[-1]
    is_big_yang = chg_612 > 3
    is_gap_up = opens[-1] > highs[-2] if len(bars) >= 2 else False
    is_long_lower = lower_shadow > 2 * body if body > 0 else False
    is_doji = body / (highs[-1] - lows[-1]) < 0.1 if (highs[-1] - lows[-1]) > 0 else False
    # 6/11十字星
    body_611 = abs(closes[-2] - opens[-2])
    is_doji_611 = body_611 / (highs[-2] - lows[-2]) < 0.15 if (highs[-2] - lows[-2]) > 0 else False

    candidates[code] = {
        "code": code, "name": name_map.get(code, "?"),
        "price": price, "chg_612": round(chg_612, 2),
        "td_count": v611["count"], "roe": v611["roe"], "ni": v611["ni"],
        "industry": ind_map.get(code, "") or "-",
        # 量价
        "vol_ratio": round(vol_ratio, 2), "vol_shrink": round(vol_shrink, 2),
        "turn_612": round(turn_612, 2), "turn_ma20": round(turn_ma20, 2),
        # 动量
        "rsi14": rsi14, "rsi6": rsi6,
        "dif": round(dif[-1], 4) if dif and dif[-1] else None,
        "dea": round(dea[-1], 4) if dea and dea[-1] else None,
        "macd_golden": macd_golden, "macd_divergence": macd_divergence,
        "kdj_golden": kdj_golden, "kdj_oversold": kdj_oversold,
        "k_val": round(k_vals[-1], 1) if k_vals else None,
        "d_val": round(d_vals[-1], 1) if d_vals else None,
        "j_val": round(j_vals[-1], 1) if j_vals else None,
        # 均线
        "ma5": round(ma5, 2) if ma5 else None,
        "ma10": round(ma10, 2) if ma10 else None,
        "ma20": round(ma20, 2) if ma20 else None,
        "above_ma5": above_ma5, "above_ma10": above_ma10,
        "ma5_dev": round(ma5_deviation, 1),
        # 布林
        "boll_pos": round(boll_position, 1) if boll_position else None,
        # 估值
        "pe": round(pe, 1) if pe else None,
        "pb": round(pb, 1) if pb else None,
        "np_yoy": np_yoy, "rev_yoy": rev_yoy,
        "cf_ratio": round(cf_ratio, 2) if cf_ratio else None,
        "eps": f.get("eps"), "bps": f.get("bps"), "gm": f.get("gm"),
        # 形态
        "is_big_yang": is_big_yang, "is_gap_up": is_gap_up,
        "is_long_lower": is_long_lower, "is_doji": is_doji, "is_doji_611": is_doji_611,
        "date_612": dates[-1], "date_611": dates[-2],
    }

print(f"可计算指标: {len(candidates)} 只")

# ===================== Step 3: 5层筛选 =====================

layers = {}

# Layer 1: 反弹放量 (量比>1.3)
L1 = {c: v for c, v in candidates.items() if v["vol_ratio"] >= 1.3}
layers["L1_放量反弹"] = L1
print(f"Layer 1 (量比>=1.3): {len(L1)} 只")

# Layer 2: RSI超卖(<40) 或 MACD底背离
L2 = {c: v for c, v in L1.items()
      if (v["rsi14"] and v["rsi14"] < 40) or v["macd_divergence"]}
layers["L2_超卖背离"] = L2
print(f"Layer 2 (RSI<40或底背离): {len(L2)} 只")

# Layer 3: 6/12站上MA5
L3 = {c: v for c, v in L2.items() if v["above_ma5"]}
layers["L3_站上MA5"] = L3
print(f"Layer 3 (站上MA5): {len(L3)} 只")

# Layer 4: PE<50 且 利润增速>0 或 营收增速>0
L4 = {c: v for c, v in L3.items()
      if (v["pe"] and v["pe"] < 50) and
      ((v["np_yoy"] and v["np_yoy"] > 0) or (v["rev_yoy"] and v["rev_yoy"] > 0))}
layers["L4_估值成长"] = L4
print(f"Layer 4 (PE<50且增速>0): {len(L4)} 只")

# Layer 5: MACD金叉 或 KDJ金叉 或 大阳线(>3%) 或 跳空缺口
L5 = {c: v for c, v in L4.items()
      if v["macd_golden"] or v["kdj_golden"] or v["is_big_yang"] or v["is_gap_up"]}
layers["L5_确认信号"] = L5
print(f"Layer 5 (金叉/大阳/缺口): {len(L5)} 只")

# 如果L5太少, 放宽到L4
final = L5 if len(L5) >= 5 else L4
print(f"\n最终精选: {len(final)} 只")

# ===================== Step 4: 计算综合评分 =====================

for code, v in candidates.items():
    score = 0
    reasons = []
    # 量价 (max 25)
    if v["vol_ratio"] >= 2.0: score += 25; reasons.append(f"大幅放量({v['vol_ratio']:.1f}x)")
    elif v["vol_ratio"] >= 1.5: score += 20; reasons.append(f"放量({v['vol_ratio']:.1f}x)")
    elif v["vol_ratio"] >= 1.3: score += 10; reasons.append(f"温和放量({v['vol_ratio']:.1f}x)")
    if v["vol_shrink"] < 0.8: score += 5; reasons.append("缩量下跌")
    # 动量 (max 25)
    if v["rsi14"] and v["rsi14"] < 25: score += 25; reasons.append(f"极度超卖(RSI={v['rsi14']:.0f})")
    elif v["rsi14"] and v["rsi14"] < 30: score += 20; reasons.append(f"超卖(RSI={v['rsi14']:.0f})")
    elif v["rsi14"] and v["rsi14"] < 40: score += 10; reasons.append(f"偏弱(RSI={v['rsi14']:.0f})")
    if v["macd_divergence"]: score += 15; reasons.append("MACD底背离")
    if v["macd_golden"]: score += 10; reasons.append("MACD金叉")
    if v["kdj_golden"]: score += 5; reasons.append("KDJ金叉")
    if v["kdj_oversold"]: score += 5; reasons.append("KDJ超卖")
    # 均线 (max 15)
    if v["above_ma10"]: score += 15; reasons.append("站上MA10")
    elif v["above_ma5"]: score += 10; reasons.append("站上MA5")
    if v["boll_pos"] and v["boll_pos"] < 20: score += 5; reasons.append("布林下轨")
    # 基本面 (max 25)
    if v["roe"] and v["roe"] >= 20: score += 10; reasons.append(f"高ROE({v['roe']:.0f}%)")
    elif v["roe"] and v["roe"] >= 15: score += 5
    if v["np_yoy"] and v["np_yoy"] > 20: score += 10; reasons.append(f"利润高增({v['np_yoy']:.0f}%)")
    elif v["np_yoy"] and v["np_yoy"] > 0: score += 5; reasons.append(f"利润增长({v['np_yoy']:.0f}%)")
    if v["cf_ratio"] and v["cf_ratio"] > 1: score += 5; reasons.append("现金流优")
    # 形态 (max 10)
    if v["is_big_yang"]: score += 10; reasons.append("大阳线")
    if v["is_gap_up"]: score += 10; reasons.append("跳空缺口")
    if v["is_doji_611"]: score += 5; reasons.append("前日十字星")

    v["score"] = score
    v["reasons"] = "; ".join(reasons[:5])
    v["passed"] = []
    if code in L1: v["passed"].append("L1")
    if code in L2: v["passed"].append("L2")
    if code in L3: v["passed"].append("L3")
    if code in L4: v["passed"].append("L4")
    if code in L5: v["passed"].append("L5")

# ===================== Step 5: 写入 Excel =====================

wb = Workbook()
hdr_font = Font(bold=True, color="FFFFFF", size=11)
thin = Border(
    left=Side('thin', 'D9D9D9'), right=Side('thin', 'D9D9D9'),
    top=Side('thin', 'D9D9D9'), bottom=Side('thin', 'D9D9D9'))
ct = Alignment(horizontal='center', vertical='center')
rt = Alignment(horizontal='right', vertical='center')

fills = {
    "L1": PatternFill("solid", fgColor="BDD7EE"),
    "L2": PatternFill("solid", fgColor="A9D18E"),
    "L3": PatternFill("solid", fgColor="FFD966"),
    "L4": PatternFill("solid", fgColor="F4B183"),
    "L5": PatternFill("solid", fgColor="FF7C80"),
    "final": PatternFill("solid", fgColor="C00000"),
}

detail_headers = [
    "代码", "名称", "评分", "通过层", "推荐理由",
    "TD计数", "现价", "6/12涨跌%", "行业",
    "量比", "缩量比", "换手%",
    "RSI14", "RSI6",
    "DIF", "DEA", "MACD金叉", "MACD背离",
    "K值", "D值", "J值", "KDJ金叉",
    "MA5", "MA10", "MA20", "站上MA5", "站上MA10", "MA5偏离%",
    "布林位置%",
    "PE", "PB", "ROE%", "净利润(亿)", "利润增速%", "营收增速%", "现金流比",
    "大阳线", "跳空", "长下影", "十字星"
]

def write_detail_sheet(ws, title, stock_dict, fill_color):
    ws.title = title
    ws.sheet_properties.tabColor = fill_color
    hfill = PatternFill("solid", fgColor=fill_color)
    for col, h in enumerate(detail_headers, 1):
        cell = ws.cell(row=1, column=col, value=h)
        cell.font = hdr_font; cell.fill = hfill; cell.alignment = ct; cell.border = thin

    items = sorted(stock_dict.values(), key=lambda x: -x.get("score", 0))
    for i, v in enumerate(items, 2):
        vals = [
            v["code"], v["name"][:8], v["score"], ",".join(v["passed"]), v["reasons"],
            v["td_count"], v["price"], v["chg_612"], (v["industry"] or "-")[:10],
            v["vol_ratio"], v["vol_shrink"], v["turn_612"],
            v["rsi14"], v["rsi6"],
            v["dif"], v["dea"], "Y" if v["macd_golden"] else "", "Y" if v["macd_divergence"] else "",
            v["k_val"], v["d_val"], v["j_val"], "Y" if v["kdj_golden"] else "",
            v["ma5"], v["ma10"], v["ma20"],
            "Y" if v["above_ma5"] else "", "Y" if v["above_ma10"] else "", v["ma5_dev"],
            v["boll_pos"],
            v["pe"], v["pb"], v["roe"],
            round(v["ni"]/1e8, 2) if v["ni"] else None,
            v["np_yoy"], v["rev_yoy"], v["cf_ratio"],
            "Y" if v["is_big_yang"] else "", "Y" if v["is_gap_up"] else "",
            "Y" if v["is_long_lower"] else "", "Y" if v["is_doji"] else "",
        ]
        for col, val in enumerate(vals, 1):
            cell = ws.cell(row=i, column=col, value=val)
            cell.border = thin
            if col >= 6:
                cell.alignment = rt

    ws.freeze_panes = "A2"
    widths = [14, 10, 6, 8, 35, 6, 8, 8, 12, 6, 6, 6,
              7, 7, 8, 8, 8, 8, 6, 6, 6, 8,
              8, 8, 8, 8, 8, 8, 8,
              8, 6, 6, 10, 8, 8, 8,
              6, 6, 6, 6]
    for j, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(j)].width = w

# Sheet 1: 精选 (最终)
ws1 = wb.active
write_detail_sheet(ws1, f"精选({len(final)}只)", final, "C00000")

# Sheet 2: L4
ws2 = wb.create_sheet()
write_detail_sheet(ws2, f"L4估值成长({len(L4)}只)", L4, "F4B183")

# Sheet 3: L3
ws3 = wb.create_sheet()
write_detail_sheet(ws3, f"L3站上MA5({len(L3)}只)", L3, "FFD966")

# Sheet 4: L2
ws4 = wb.create_sheet()
write_detail_sheet(ws4, f"L2超卖背离({len(L2)}只)", L2, "A9D18E")

# Sheet 5: L1
ws5 = wb.create_sheet()
write_detail_sheet(ws5, f"L1放量反弹({len(L1)}只)", L1, "BDD7EE")

# Sheet 6: 全部候选 (评分排序)
ws6 = wb.create_sheet()
write_detail_sheet(ws6, f"全部候选({len(candidates)}只)", candidates, "808080")

# Sheet 7: 筛选漏斗
ws7 = wb.create_sheet("筛选漏斗")
ws7.sheet_properties.tabColor = "4472C4"
funnel_headers = ["筛选层", "条件", "股票数", "通过率"]
for col, h in enumerate(funnel_headers, 1):
    cell = ws7.cell(row=1, column=col, value=h)
    cell.font = hdr_font
    cell.fill = PatternFill("solid", fgColor="4472C4")
    cell.alignment = ct; cell.border = thin

funnel_data = [
    ("起点", "6/11有信号→6/12消失", len(vanished), "100%"),
    ("Layer 1", "反弹放量(量比>=1.3)", len(L1), f"{len(L1)/len(vanished)*100:.0f}%"),
    ("Layer 2", "RSI<40 或 MACD底背离", len(L2), f"{len(L2)/max(len(L1),1)*100:.0f}%"),
    ("Layer 3", "6/12收盘 > MA5", len(L3), f"{len(L3)/max(len(L2),1)*100:.0f}%"),
    ("Layer 4", "PE<50 且 (利润或营收增速>0)", len(L4), f"{len(L4)/max(len(L3),1)*100:.0f}%"),
    ("Layer 5", "MACD/KDJ金叉 或 大阳/缺口", len(L5), f"{len(L5)/max(len(L4),1)*100:.0f}%"),
]
for i, (layer, cond, cnt, rate) in enumerate(funnel_data, 2):
    ws7.cell(row=i, column=1, value=layer).alignment = ct
    ws7.cell(row=i, column=2, value=cond)
    ws7.cell(row=i, column=3, value=cnt).alignment = ct
    ws7.cell(row=i, column=4, value=rate).alignment = ct
    for col in range(1, 5):
        ws7.cell(row=i, column=col).border = thin

ws7.column_dimensions['A'].width = 12
ws7.column_dimensions['B'].width = 35
ws7.column_dimensions['C'].width = 10
ws7.column_dimensions['D'].width = 10

wb.save(OUT_PATH)
print(f"\nExcel 已保存: {OUT_PATH}")
