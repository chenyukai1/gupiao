"""单股指标与行情按需补齐服务。"""

import datetime
import sqlite3

from ashare_quant.config.paths import DB_PATH
from ashare_quant.core import indicators as techlib
from ashare_quant.data import tickflow as tf
from ashare_quant.web.services.screening import code_to_fund


def _compute_single_indicators(code):
    """用最新K线重算单只股票的指标 (供详情弹窗显示最新数据)

    返回与 cache["indicators"][code] 格式一致的 dict, 失败返回 None
    """
    try:
        conn = sqlite3.connect(DB_PATH, timeout=10)
        # 取最近90个交易日 (足够算MA60/MACD/布林/动量等)
        rows = conn.execute(
            "SELECT date, open, high, low, close, volume, amount "
            "FROM kline_daily WHERE code=? AND close>0 "
            "ORDER BY date DESC LIMIT 90",
            (code,)
        ).fetchall()
        # 基本面
        fc = code_to_fund(code)
        fund_rows = conn.execute(
            "SELECT eps, bps, roe, gross_margin, net_profit, net_profit_yoy, "
            "revenue_yoy, ocfps "
            "FROM fundamentals WHERE code=? AND pub_date IS NOT NULL AND pub_date != '' "
            "ORDER BY pub_date DESC LIMIT 2",
            (fc,)
        ).fetchall()
        conn.close()

        if len(rows) < 65:
            return None
        rows = list(reversed(rows))   # 升序
        dates = [r[0] for r in rows]
        opens = [r[1] or 0 for r in rows]
        highs = [r[2] or 0 for r in rows]
        lows = [r[3] or 0 for r in rows]
        closes = [r[4] or 0 for r in rows]
        vols = [r[5] or 0 for r in rows]
        # 停牌检测
        if vols[-1] == 0:
            return None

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
            ind["macd_hist"] = hist[-1] if hist else None
        else:
            ind["dif"] = ind["dea"] = ind["macd_hist"] = None

        # 布林带
        ind["boll_upper"], ind["boll_mid"], ind["boll_lower"] = techlib.calc_bollinger(closes)

        # RSI / BIAS
        ind["rsi14"] = techlib.calc_rsi(closes, 14)
        ind["bias20"] = techlib.calc_bias(closes, 20)

        # 动量/波动
        ind["momentum_60d"] = techlib.calc_momentum(closes, 60)
        ind["volatility_60d"] = techlib.calc_volatility(closes, 60)

        # 基本面
        if fund_rows:
            fund = fund_rows[0]
            eps, bps, roe, gm, ni, np_yoy, rev_yoy, ocfps = fund
            ind["eps"] = eps
            ind["bps"] = bps
            ind["roe"] = roe
            ind["gm"] = gm
            ind["ni"] = ni
            ind["np_yoy"] = np_yoy
            ind["prev_np_yoy"] = fund_rows[1][5] if len(fund_rows) > 1 else None
            ind["rev_yoy"] = rev_yoy
            ind["ocfps"] = ocfps
            ind["pe"] = round(price / eps, 2) if eps and eps > 0 and price > 0 else None
            ind["pb"] = round(price / bps, 2) if bps and bps > 0 and price > 0 else None
        return ind
    except Exception as e:
        print(f"  [单股指标] {code} 计算失败: {e}")
        return None


def _ensure_kline_fresh(code):
    """确保某只股票K线是最新的; 若滞后则用 TickFlow 现拉增量写库

    返回 True 表示已更新或已最新, False 表示更新失败(接口仍用库内已有数据)
    """
    try:
        conn = sqlite3.connect(DB_PATH, timeout=10)
        max_date = conn.execute("SELECT MAX(date) FROM kline_daily WHERE code=?", (code,)).fetchone()[0]
        today = datetime.date.today().strftime("%Y-%m-%d")
        conn.close()

        # 已是今天 或 无需更新
        if max_date and max_date >= today:
            return True
        # 没有数据则取最近一年(count近似), 否则从 max_date 拉到今天
        start_date = max_date if max_date else None

        client = tf.TickFlowClient()   # 免费服务, 无需 API Key

        tf_sym = tf.bs_to_tf(code)
        count = tf.MAX_COUNT if not max_date else 500
        ck = client.get_kline(tf_sym, start_date=start_date, end_date=today, count=count)
        rows = tf.compact_to_rows(code, ck, adjust_flag="2") if ck else []

        if rows:
            conn = sqlite3.connect(DB_PATH, timeout=10)
            conn.executemany("""
                INSERT OR REPLACE INTO kline_daily
                (code,date,open,close,high,low,volume,amount,adjust,turnover,pct_change)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """, rows)
            conn.commit()
            conn.close()
            print(f"  [懒加载] {code}: 补全 {len(rows)} 条 K线 (→{today})")
        return True
    except Exception as e:
        print(f"  [懒加载] {code} 更新失败: {e}")
        return False
