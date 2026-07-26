"""股票行情、证券信息、基本面和指标缓存的 SQLite 访问。"""

import datetime
import sqlite3

from ashare_quant.core.codes import code_to_fund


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
                "prev_np_yoy": None,
            }
        elif fund_map[code].get("prev_np_yoy") is None:
            fund_map[code]["prev_np_yoy"] = r[6]
    return fund_map


INDICATOR_COLUMNS = [
    "code", "date", "price", "prev_close", "open", "high", "low", "is_yang",
    "change_pct", "chg_3d", "chg_5d", "max_chg_3d", "max_chg_5d",
    "ma5", "ma10", "ma20", "ma60",
    "dif", "dea", "dif_prev", "dea_prev", "macd_hist",
    "boll_upper", "boll_mid", "boll_lower", "prev_boll_mid", "prev_boll_lower",
    "rsi14", "bias20",
    "vol_today", "vol_ma5", "high_20d", "vol_shrink",
    "momentum_20d", "momentum_60d", "volatility_20d", "volatility_60d",
    "amount_ma20",
    "eps", "bps", "roe", "gm", "ni", "np_yoy", "prev_np_yoy",
    "ocfps", "rev_yoy", "pe", "pb",
]


def save_indicators_to_db(conn, indicators, date_str):
    """把 compute_all_indicators 的结果存入 indicators_daily 表 (覆盖该日期)"""
    # 建表 (首次)
    cols_def = ",".join([
        "code TEXT", "date TEXT", "price REAL", "prev_close REAL", "open REAL",
        "high REAL", "low REAL", "is_yang INTEGER", "change_pct REAL",
        "chg_3d REAL", "chg_5d REAL", "max_chg_3d REAL", "max_chg_5d REAL",
        "ma5 REAL", "ma10 REAL", "ma20 REAL", "ma60 REAL",
        "dif REAL", "dea REAL", "dif_prev REAL", "dea_prev REAL", "macd_hist REAL",
        "boll_upper REAL", "boll_mid REAL", "boll_lower REAL",
        "prev_boll_mid REAL", "prev_boll_lower REAL",
        "rsi14 REAL", "bias20 REAL",
        "vol_today REAL", "vol_ma5 REAL", "high_20d REAL", "vol_shrink REAL",
        "momentum_20d REAL", "momentum_60d REAL",
        "volatility_20d REAL", "volatility_60d REAL", "amount_ma20 REAL",
        "eps REAL", "bps REAL", "roe REAL", "gm REAL", "ni REAL", "np_yoy REAL",
        "prev_np_yoy REAL",
        "ocfps REAL", "rev_yoy REAL",
        "pe REAL", "pb REAL",
    ])
    conn.execute(f"CREATE TABLE IF NOT EXISTS indicators_daily ({cols_def})")
    # 旧表可能缺列, 幂等补列 (已存在则忽略)
    for col in ("ocfps", "rev_yoy", "prev_np_yoy",
                "chg_3d", "chg_5d", "max_chg_3d", "max_chg_5d",
                "momentum_20d", "volatility_20d", "amount_ma20"):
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
