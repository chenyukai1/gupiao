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

import sqlite3
import os
import datetime
import time
import sys
from collections import defaultdict

# 添加项目目录到 path, 以便 import techlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import techlib

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "a_stock.db")
OUT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "多策略选股报告.xlsx")
TOP_N = 50  # 策略#12/#13 返回固定数量


# ===================== 工具函数 =====================

def code_to_fund(code):
    """sh.600000 → 600000"""
    if "." in code:
        return code.split(".", 1)[1]
    return code


# ===================== 数据加载 =====================

def load_kline_data(conn, days=180):
    """加载全市场近N天K线, 返回 {code: {closes:[], highs:[], lows:[], volumes:[], amounts:[], opens:[], dates:[]}}"""
    cutoff = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
    rows = conn.execute(
        "SELECT code, date, close, high, low, volume, amount, open "
        "FROM kline_daily WHERE date >= ? AND close > 0 ORDER BY code, date",
        (cutoff,)
    ).fetchall()

    data = {}
    for code, date, close, high, low, vol, amt, opn in rows:
        if code not in data:
            data[code] = {
                "dates": [], "closes": [], "highs": [], "lows": [],
                "volumes": [], "amounts": [], "opens": []
            }
        d = data[code]
        d["dates"].append(date)
        d["closes"].append(close)
        d["highs"].append(high)
        d["lows"].append(low)
        d["volumes"].append(vol or 0)
        d["amounts"].append(amt or 0)
        d["opens"].append(opn or 0)
    return data


def load_stock_info(conn):
    """加载名称+行业+ST集合"""
    name_rows = conn.execute("SELECT code, name FROM stock_info").fetchall()
    name_map = {r[0]: r[1] for r in name_rows}
    ind_rows = conn.execute("SELECT code, industry FROM stock_industry").fetchall()
    ind_map = {r[0]: r[1] for r in ind_rows}
    st_set = {code for code, name in name_map.items() if name and "ST" in name}
    return name_map, ind_map, st_set


def load_fundamentals(conn):
    """加载最新已披露季报基本面, 返回 {fund_code(纯数字): {eps, bps, roe, ...}}

    改进: 取每只股票最新一份季报 (按 pub_date), 而非死等年报。
    信号可提前数月, 避开暴雷股。包含 ocfps/rev_yoy 供排雷。
    """
    rows = conn.execute(
        "SELECT code, eps, bps, roe, gross_margin, net_profit, net_profit_yoy, "
        "revenue_yoy, ocfps, year, quarter, pub_date "
        "FROM fundamentals WHERE pub_date IS NOT NULL AND pub_date != '' "
        "ORDER BY pub_date DESC"
    ).fetchall()
    fund_map = {}
    for r in rows:
        code = r[0]
        if code not in fund_map:   # 第一条即最新披露的季报
            fund_map[code] = {
                "eps": r[1], "bps": r[2], "roe": r[3], "gm": r[4],
                "ni": r[5], "np_yoy": r[6], "rev_yoy": r[7], "ocfps": r[8],
            }
    return fund_map


# ===================== 指标预计算 =====================

def compute_all_indicators(kline_data, fund_map, st_set, name_map):
    """一次遍历, 为每只股票计算所有指标, 返回 {code: {指标dict}}"""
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
        ind["momentum_60d"] = techlib.calc_momentum(closes, 60)
        ind["volatility_60d"] = techlib.calc_volatility(closes, 60)

        # 基本面
        fc = code_to_fund(code)
        f = fund_map.get(fc, {})
        ind["eps"] = f.get("eps")
        ind["bps"] = f.get("bps")
        ind["roe"] = f.get("roe")
        ind["gm"] = f.get("gm")
        ind["ni"] = f.get("ni")
        ind["np_yoy"] = f.get("np_yoy")
        ind["ocfps"] = f.get("ocfps")      # 每股经营现金流 (排雷用)
        ind["rev_yoy"] = f.get("rev_yoy")  # 营收同比 (排雷: 净利增速 vs 营收增速)

        # PE / PB
        eps = ind["eps"]
        bps = ind["bps"]
        ind["pe"] = round(price / eps, 2) if eps and eps > 0 and price > 0 else None
        ind["pb"] = round(price / bps, 2) if bps and bps > 0 and price > 0 else None

        indicators[code] = ind

    return indicators


# ===================== 指标预计算落盘 =====================

# indicators_daily 表存储最新交易日的全市场指标, 扫描时直接读取, 避免每次重算
INDICATOR_COLUMNS = [
    "code", "date", "price", "prev_close", "open", "high", "low", "is_yang",
    "change_pct", "ma5", "ma10", "ma20", "ma60",
    "dif", "dea", "dif_prev", "dea_prev", "macd_hist",
    "boll_upper", "boll_mid", "boll_lower", "prev_boll_mid", "prev_boll_lower",
    "rsi14", "bias20",
    "vol_today", "vol_ma5", "high_20d", "vol_shrink",
    "momentum_60d", "volatility_60d",
    "eps", "bps", "roe", "gm", "ni", "np_yoy", "ocfps", "rev_yoy", "pe", "pb",
]


def save_indicators_to_db(conn, indicators, date_str):
    """把 compute_all_indicators 的结果存入 indicators_daily 表 (覆盖该日期)"""
    # 建表 (首次)
    cols_def = ",".join([
        "code TEXT", "date TEXT", "price REAL", "prev_close REAL", "open REAL",
        "high REAL", "low REAL", "is_yang INTEGER", "change_pct REAL",
        "ma5 REAL", "ma10 REAL", "ma20 REAL", "ma60 REAL",
        "dif REAL", "dea REAL", "dif_prev REAL", "dea_prev REAL", "macd_hist REAL",
        "boll_upper REAL", "boll_mid REAL", "boll_lower REAL",
        "prev_boll_mid REAL", "prev_boll_lower REAL",
        "rsi14 REAL", "bias20 REAL",
        "vol_today REAL", "vol_ma5 REAL", "high_20d REAL", "vol_shrink REAL",
        "momentum_60d REAL", "volatility_60d REAL",
        "eps REAL", "bps REAL", "roe REAL", "gm REAL", "ni REAL", "np_yoy REAL",
        "ocfps REAL", "rev_yoy REAL",
        "pe REAL", "pb REAL",
    ])
    conn.execute(f"CREATE TABLE IF NOT EXISTS indicators_daily ({cols_def})")
    # 旧表可能缺 ocfps/rev_yoy 列, 幂等补列 (已存在则忽略)
    for col in ("ocfps", "rev_yoy"):
        try:
            conn.execute(f"ALTER TABLE indicators_daily ADD COLUMN {col} REAL")
        except sqlite3.OperationalError:
            pass
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ind_date ON indicators_daily(date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ind_code ON indicators_daily(code)")

    # 删除该日期旧数据
    conn.execute("DELETE FROM indicators_daily WHERE date=?", (date_str,))

    # 批量插入
    rows = []
    for code, ind in indicators.items():
        row = []
        for col in INDICATOR_COLUMNS:
            if col == "code":
                v = code
            elif col == "date":
                v = date_str
            else:
                v = ind.get(col)
                if col == "is_yang":
                    v = 1 if v else 0
            row.append(v)
        rows.append(tuple(row))

    placeholders = ",".join(["?"] * len(INDICATOR_COLUMNS))
    conn.executemany(
        f"INSERT INTO indicators_daily ({','.join(INDICATOR_COLUMNS)}) VALUES ({placeholders})",
        rows
    )
    conn.commit()
    print(f"  指标落盘: {len(rows)} 只股票 → indicators_daily (date={date_str})")


def load_indicators_from_db(conn, date_str):
    """从 indicators_daily 表读取某日指标, 返回 {code: {指标dict}} 或 None(无数据)"""
    # 检查表是否存在
    tbl = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='indicators_daily'"
    ).fetchone()
    if not tbl:
        return None

    try:
        rows = conn.execute(
            f"SELECT {','.join(INDICATOR_COLUMNS)} FROM indicators_daily WHERE date=?",
            (date_str,)
        ).fetchall()
    except sqlite3.OperationalError as e:
        # 旧版 indicators_daily 可能缺少新增列 (ocfps/rev_yoy), 返回 None 触发重算并补列
        print(f"  indicators_daily 结构过旧, 将重算指标: {e}")
        return None
    if not rows:
        return None

    indicators = {}
    for row in rows:
        code = row[0]
        ind = {}
        for i, col in enumerate(INDICATOR_COLUMNS):
            v = row[i]
            if col == "is_yang":
                v = bool(v)
            ind[col] = v
        indicators[code] = ind
    print(f"  从 indicators_daily 读取 {len(indicators)} 只股票指标 (date={date_str})")
    return indicators


# ===================== 策略函数 =====================
# 统一返回: list of dict, 每个dict包含 code + 策略特有字段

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
        ma5, ma10, ma20, ma60 = ind["ma5"], ind["ma10"], ind["ma20"], ind["ma60"]
        if ma5 and ma10 and ma20 and ma60 and ma5 > ma10 > ma20 > ma60 and ind["price"] > ma5:
            row = _base_row(code, ind, name_map, ind_map)
            row["MA5"] = round(ma5, 2)
            row["MA10"] = round(ma10, 2)
            row["MA20"] = round(ma20, 2)
            row["MA60"] = round(ma60, 2)
            row["MA5偏离%"] = round((ind["price"] / ma5 - 1) * 100, 2)
            results.append(row)
    results.sort(key=lambda x: x["MA5偏离%"], reverse=True)
    return results


def strategy_02_macd_golden(indicators, name_map, ind_map):
    """MACD金叉趋势: DIF上穿DEA + 价格>MA60"""
    results = []
    for code, ind in indicators.items():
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
    """计算综合评分: 每只股票被几个策略命中 + 基本面加分"""
    hit_map = defaultdict(list)  # code -> [策略编号列表]
    for sr in all_results:
        for row in sr["stocks"]:
            hit_map[row["代码"]].append(sr["id"])

    scores = {}
    for code, hits in hit_map.items():
        ind = indicators.get(code, {})
        score = len(hits) * 5  # 每命中一个策略+5分 (最多65)
        # 基本面加分
        roe = ind.get("roe")
        if roe:
            if roe > 20:
                score += 15
            elif roe > 15:
                score += 10
            elif roe > 10:
                score += 5
        np_yoy = ind.get("np_yoy")
        if np_yoy:
            if np_yoy > 30:
                score += 10
            elif np_yoy > 10:
                score += 5
        pe = ind.get("pe")
        if pe and pe > 0:
            if pe < 15:
                score += 10
            elif pe < 25:
                score += 5
        gm = ind.get("gm")
        if gm and gm > 30:
            score += 5
        # 满分100, 截断
        scores[code] = min(score, 100)
    return scores, hit_map


# ===================== Excel 输出 =====================

def write_excel(all_results, scores, hit_map, indicators, name_map, ind_map):
    """生成Excel报告"""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

    wb = Workbook()
    thin = Border(
        left=Side(style='thin'), right=Side(style='thin'),
        top=Side(style='thin'), bottom=Side(style='thin')
    )
    white_font = Font(bold=True, color="FFFFFF", size=11)
    header_align = Alignment(horizontal='center', vertical='center', wrap_text=True)
    right_align = Alignment(horizontal='right')

    # 颜色定义
    colors = {
        "summary": "4472C4",
        "trend": "548235",
        "revert": "ED7D31",
        "vol": "7030A0",
        "fund": "BF8F00",
        "factor": "C00000",
    }

    def style_header(ws, color_hex):
        fill = PatternFill(start_color=color_hex, end_color=color_hex, fill_type="solid")
        for cell in ws[1]:
            cell.font = white_font
            cell.fill = fill
            cell.alignment = header_align
            cell.border = thin
        ws.freeze_panes = "A2"

    def write_sheet(ws, rows, extra_cols, color_hex):
        """写入策略明细Sheet"""
        base_cols = ["代码", "名称", "行业", "现价", "涨跌%"]
        tail_cols = ["PE", "PB", "ROE%", "净利润(亿)"]
        headers = base_cols + extra_cols + tail_cols + ["综合评分"]
        ws.append(headers)
        style_header(ws, color_hex)
        for r in rows:
            line = [r.get(c, "") for c in base_cols]
            line += [r.get(c, "") for c in extra_cols]
            line += [r.get(c, "") for c in tail_cols]
            line.append(scores.get(r["代码"], 0))
            ws.append(line)
        # 列宽
        for i, h in enumerate(headers, 1):
            ws.column_dimensions[chr(64 + i) if i <= 26 else 'A' + chr(64 + i - 26)].width = max(len(h) * 2.2, 10)

    # ── Sheet 1: 汇总 ──
    ws = wb.active
    ws.title = "汇总"
    ws.append(["编号", "策略名称", "类别", "命中数", "筛选条件"])
    style_header(ws, colors["summary"])
    for sr in all_results:
        ws.append([sr["id"], sr["name"], sr["category"], sr["count"], sr["desc"]])
    ws.append([])
    ws.append(["多策略命中排行 (命中≥2个策略)"])
    ws.merge_cells(start_row=ws.max_row, start_column=1, end_row=ws.max_row, end_column=7)
    ws.append(["代码", "名称", "命中数", "命中策略", "综合评分", "现价", "涨跌%"])
    multi_hits = [(code, hits) for code, hits in hit_map.items() if len(hits) >= 2]
    multi_hits.sort(key=lambda x: (-len(x[1]), -scores.get(x[0], 0)))
    for code, hits in multi_hits:
        ind = indicators.get(code, {})
        ws.append([
            code, name_map.get(code, ""),
            len(hits), ",".join(hits),
            scores.get(code, 0),
            ind.get("price", ""),
            ind.get("change_pct", ""),
        ])
    # 列宽
    for i, w in enumerate([8, 18, 10, 10, 35, 10, 12, 10], 1):
        ws.column_dimensions[chr(64 + i)].width = w
    ws.freeze_panes = "A2"

    # ── Sheet 2~14: 各策略明细 ──
    sheet_config = [
        ("A1-均线多头", "trend", ["MA5", "MA10", "MA20", "MA60", "MA5偏离%"]),
        ("A2-MACD金叉", "trend", ["DIF", "DEA", "MACD柱", "MA60"]),
        ("A3-布林突破", "trend", ["上轨", "中轨", "下轨", "布林位置%"]),
        ("B4-RSI超卖", "revert", ["RSI14"]),
        ("B5-布林下轨", "revert", ["下轨", "中轨", "布林位置%"]),
        ("B6-乖离超卖", "revert", ["BIAS20", "MA20"]),
        ("C7-放量突破", "vol", ["量比", "5日均量(万手)", "20日高点"]),
        ("C8-缩量回调", "vol", ["MA20", "缩量比", "MA20偏离%"]),
        ("D9-格雷厄姆", "fund", ["EPS", "BPS"]),
        ("D10-PEG成长", "fund", ["利润增速%", "PEG"]),
        ("D11-高质量", "fund", ["毛利率%"]),
        ("E12-动量质量", "factor", ["60日涨幅%", "排名"]),
        ("E13-低波高ROE", "factor", ["60日波动率%", "排名"]),
    ]

    for i, (sheet_name, color_key, extra_cols) in enumerate(sheet_config):
        ws2 = wb.create_sheet(title=sheet_name)
        write_sheet(ws2, all_results[i]["stocks"], extra_cols, colors[color_key])

    wb.save(OUT_PATH)
    print(f"\nExcel已保存: {OUT_PATH} ({os.path.getsize(OUT_PATH) / 1024:.0f} KB)")


# ===================== 主入口 =====================

def main():
    print("=" * 60)
    print("  多策略选股系统 - 13策略全市场扫描")
    print("=" * 60)
    t0 = time.time()

    # Phase 1: 数据加载
    print("\n[Phase 1] 数据加载...")
    conn = sqlite3.connect(DB_PATH, timeout=10)
    kline_data = load_kline_data(conn)
    name_map, ind_map, st_set = load_stock_info(conn)
    fund_map = load_fundamentals(conn)
    conn.close()
    print(f"  K线: {len(kline_data)} 只股票")
    print(f"  基本面: {len(fund_map)} 只 (年报)")
    print(f"  ST: {len(st_set)} 只 (排除)")

    # Phase 2: 指标预计算
    print("\n[Phase 2] 指标预计算...")
    indicators = compute_all_indicators(kline_data, fund_map, st_set, name_map)
    print(f"  有效股票: {len(indicators)} 只")

    # Phase 3: 策略筛选
    print("\n[Phase 3] 13策略筛选...")
    STRATEGIES = [
        ("01", "均线多头排列", "A-趋势", "MA5>MA10>MA20>MA60, 价格>MA5", strategy_01_ma_bull),
        ("02", "MACD金叉趋势", "A-趋势", "DIF上穿DEA + 价格>MA60", strategy_02_macd_golden),
        ("03", "布林带突破中轨", "A-趋势", "前日close<前日中轨, 当日close>当日中轨", strategy_03_boll_mid_breakout),
        ("04", "RSI超卖反弹", "B-回归", "RSI(14)<30 + 收阳线", strategy_04_rsi_oversold),
        ("05", "布林下轨反弹", "B-回归", "low<=下轨, close>下轨, 收阳", strategy_05_boll_lower_rebound),
        ("06", "乖离率超卖", "B-回归", "BIAS(20)<-10%", strategy_06_bias_oversold),
        ("07", "放量突破", "C-量价", "量>5日均量×2 + 创20日新高", strategy_07_volume_breakout),
        ("08", "缩量回调", "C-量价", "回踩MA20(±2%) + 缩量比<0.6", strategy_08_volume_shrink),
        ("09", "格雷厄姆价值", "D-基本面", "PE<15, PB<1.5, 净利润>0", strategy_09_graham),
        ("10", "PEG成长", "D-基本面", "PEG<1, PE<50, 利润正增长", strategy_10_peg),
        ("11", "高质量", "D-基本面", "ROE>15%, 毛利率>30%, 盈利", strategy_11_quality),
        ("12", "动量+质量", "E-多因子", f"60日涨幅Top{TOP_N} + ROE>10%", strategy_12_momentum_quality),
        ("13", "低波动+高ROE", "E-多因子", f"60日波动率最低Top{TOP_N} + ROE>10%", strategy_13_low_vol_quality),
    ]

    all_results = []
    for sid, sname, scat, sdesc, sfunc in STRATEGIES:
        stocks = sfunc(indicators, name_map, ind_map)
        result = {"id": f"#{sid}", "name": sname, "category": scat, "desc": sdesc, "stocks": stocks, "count": len(stocks)}
        all_results.append(result)
        print(f"  #{sid} {sname:<12} → {len(stocks):>5} 只")

    # Phase 4: 评分 + Excel
    print("\n[Phase 4] 评分 + Excel输出...")
    scores, hit_map = compute_scores(all_results, indicators)

    # 统计多策略命中
    multi = sum(1 for h in hit_map.values() if len(h) >= 2)
    triple = sum(1 for h in hit_map.values() if len(h) >= 3)
    print(f"  命中≥2策略: {multi} 只")
    print(f"  命中≥3策略: {triple} 只")

    write_excel(all_results, scores, hit_map, indicators, name_map, ind_map)

    elapsed = time.time() - t0
    print(f"\n完成! 总耗时 {elapsed:.1f} 秒")


if __name__ == "__main__":
    main()
