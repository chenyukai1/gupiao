"""
神奇九转 (TD Sequential) 股票筛选器 - 增强版

买入信号 (九转低9): 连续9日收盘价 < 各自4日前收盘价 → 下跌动能耗尽, 可能反转
卖出信号 (九转高9): 连续9日收盘价 > 各自4日前收盘价 → 上涨动能耗尽, 可能回调

增强: 基本面过滤 + 代码格式对齐 + 跌幅统计
"""

import sqlite3
import os
import datetime
from collections import defaultdict

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "a_stock.db")
SIGNAL_LOOKBACK = 1   # 只看当天信号 (严格模式)
MIN_DAYS = 13         # 至少需要13个交易日


def code_to_fund(code):
    """sh.600000 → 600000, sz.000001 → 000001"""
    if "." in code:
        return code.split(".", 1)[1]
    return code


def code_to_market(code):
    """sh.600000 → sh, sz.000001 → sz"""
    if "." in code:
        return code.split(".", 1)[0]
    return ""


def load_all_kline(conn):
    """加载所有股票最近60天K线, 返回 {code: [(date, close, high, low, vol), ...]}"""
    cutoff = (datetime.date.today() - datetime.timedelta(days=90)).isoformat()
    rows = conn.execute("""
        SELECT code, date, close, high, low, volume
        FROM kline_daily
        WHERE date >= ? AND close > 0
        ORDER BY code, date
    """, (cutoff,)).fetchall()

    data = defaultdict(list)
    for code, date, close, high, low, vol in rows:
        data[code].append((date, close, high, low, vol or 0))
    return dict(data)


def screen_td9(data_dict, lookback=1):
    """筛选九转信号, 返回 (buy_signals, sell_signals)"""
    buy_signals = []
    sell_signals = []

    for code, bars in data_dict.items():
        if len(bars) < MIN_DAYS:
            continue

        dates = [b[0] for b in bars]
        closes = [b[1] for b in bars]

        for offset in range(lookback):
            idx = len(closes) - 1 - offset
            if idx < 8:
                continue
            signal_date = dates[idx]

            bc = 0  # buy count
            sc = 0  # sell count
            for j in range(idx, idx - 9, -1):
                if j < 4:
                    break
                if closes[j] < closes[j - 4]:
                    bc += 1
                    if sc > 0:
                        bc = 0
                        break
                elif closes[j] > closes[j - 4]:
                    sc += 1
                    if bc > 0:
                        sc = 0
                        break
                else:
                    break

            if bc >= 9:
                # 计算9日跌幅
                drop_9d = (closes[idx] / closes[idx - 8] - 1) * 100 if closes[idx - 8] > 0 else 0
                buy_signals.append((code, signal_date, bc, closes[idx], drop_9d))
            if sc >= 9:
                rise_9d = (closes[idx] / closes[idx - 8] - 1) * 100 if closes[idx - 8] > 0 else 0
                sell_signals.append((code, signal_date, sc, closes[idx], rise_9d))

    return buy_signals, sell_signals


def enrich_with_info(conn, signals, signal_type="buy"):
    """补充股票名称、行业、基本面"""
    if not signals:
        return []

    codes = list({s[0] for s in signals})

    # 从 stock_info 获取名称
    name_map = {}
    try:
        ph = ",".join("?" * len(codes))
        rows = conn.execute(
            f"SELECT code, name FROM stock_info WHERE code IN ({ph})", codes
        ).fetchall()
        name_map = {r[0]: r[1] for r in rows}
    except Exception:
        pass

    # 从 stock_industry 获取行业
    ind_map = {}
    try:
        ph = ",".join("?" * len(codes))
        rows = conn.execute(
            f"SELECT code, industry FROM stock_industry WHERE code IN ({ph})", codes
        ).fetchall()
        ind_map = {r[0]: r[1] for r in rows}
    except Exception:
        pass

    # 从 fundamentals 获取最近年报数据 (code 需要转换)
    fund_codes = [code_to_fund(c) for c in codes]
    fund_map = {}
    try:
        ph = ",".join("?" * len(fund_codes))
        rows = conn.execute(f"""
            SELECT code, net_profit, roe, revenue, revenue_yoy, net_profit_yoy, eps, bps, industry
            FROM fundamentals
            WHERE code IN ({ph}) AND quarter = 4
            ORDER BY year DESC
        """, fund_codes).fetchall()
        for r in rows:
            if r[0] not in fund_map:
                fund_map[r[0]] = {
                    "net_profit": r[1], "roe": r[2], "revenue": r[3],
                    "revenue_yoy": r[4], "np_yoy": r[5], "eps": r[6],
                    "bps": r[7], "industry": r[8]
                }
    except Exception:
        pass

    result = []
    for s in signals:
        code, date, count, price, change_9d = s
        name = name_map.get(code, "?")
        fc = code_to_fund(code)
        f = fund_map.get(fc, {})
        ind = ind_map.get(code, "") or f.get("industry", "") or "-"
        ni = f.get("net_profit")
        roe = f.get("roe")
        rev_yoy = f.get("revenue_yoy")
        np_yoy = f.get("np_yoy")
        eps = f.get("eps")
        bps = f.get("bps")

        # 跳过 ST 股票
        if "ST" in name or "*ST" in name:
            continue

        result.append({
            "code": code, "name": name, "date": date, "count": count,
            "price": price, "change_9d": change_9d, "industry": ind,
            "net_profit": ni, "roe": roe, "rev_yoy": rev_yoy,
            "np_yoy": np_yoy, "eps": eps, "bps": bps,
        })

    return result


def filter_quality(stocks, signal_type="buy"):
    """基本面质量过滤"""
    filtered = []
    for s in stocks:
        ni = s.get("net_profit")
        roe = s.get("roe")
        # 买入信号: 必须有正利润 + 正 ROE (不抄底垃圾股)
        if signal_type == "buy":
            if ni is None or roe is None:
                continue
            if ni <= 0 or roe <= 0:
                continue
        filtered.append(s)
    return filtered


def print_buy_table(stocks, limit=50):
    """输出买入信号表"""
    # 按 ROE 倒序排列 (优质优先)
    stocks.sort(key=lambda x: -(x.get("roe") or 0))

    print(f"\n{'='*110}")
    print(f"  买入信号 - 九转低9 (下跌动能耗尽, 基本面优质)  共 {len(stocks)} 只")
    print(f"{'='*110}")

    if not stocks:
        print("  (无符合条件的股票)")
        return

    print(f"{'代码':<12} {'名称':<10} {'信号日':<12} {'现价':>8} {'9日跌幅':>8} {'行业':<10} {'ROE%':>7} {'净利润(亿)':>10} {'EPS':>7} {'营收增%':>8}")
    print("-" * 110)

    for s in stocks[:limit]:
        code = s["code"]
        name = s["name"][:8]
        date = s["date"]
        price = s["price"]
        drop = s["change_9d"]
        ind = (s["industry"] or "-")[:8]
        roe_s = f"{s['roe']:.1f}" if s.get("roe") else "-"
        ni_s = f"{s['net_profit']/1e8:.2f}" if s.get("net_profit") else "-"
        eps_s = f"{s['eps']:.2f}" if s.get("eps") else "-"
        ry_s = f"{s['rev_yoy']:.1f}" if s.get("rev_yoy") else "-"
        print(f"{code:<12} {name:<10} {date:<12} {price:>8.2f} {drop:>+7.1f}% {ind:<10} {roe_s:>7} {ni_s:>10} {eps_s:>7} {ry_s:>8}")

    if len(stocks) > limit:
        print(f"\n  ... 共 {len(stocks)} 只, 仅显示前 {limit} 只")


def print_sell_table(stocks, limit=50):
    """输出卖出信号表"""
    # 按9日涨幅倒序
    stocks.sort(key=lambda x: -x.get("change_9d", 0))

    print(f"\n{'='*110}")
    print(f"  卖出信号 - 九转高9 (上涨动能耗尽, 注意回调风险)  共 {len(stocks)} 只")
    print(f"{'='*110}")

    if not stocks:
        print("  (无符合条件的股票)")
        return

    print(f"{'代码':<12} {'名称':<10} {'信号日':<12} {'现价':>8} {'9日涨幅':>8} {'行业':<10} {'ROE%':>7} {'净利润(亿)':>10} {'EPS':>7} {'营收增%':>8}")
    print("-" * 110)

    for s in stocks[:limit]:
        code = s["code"]
        name = s["name"][:8]
        date = s["date"]
        price = s["price"]
        rise = s["change_9d"]
        ind = (s["industry"] or "-")[:8]
        roe_s = f"{s['roe']:.1f}" if s.get("roe") else "-"
        ni_s = f"{s['net_profit']/1e8:.2f}" if s.get("net_profit") else "-"
        eps_s = f"{s['eps']:.2f}" if s.get("eps") else "-"
        ry_s = f"{s['rev_yoy']:.1f}" if s.get("rev_yoy") else "-"
        print(f"{code:<12} {name:<10} {date:<12} {price:>8.2f} {rise:>+7.1f}% {ind:<10} {roe_s:>7} {ni_s:>10} {eps_s:>7} {ry_s:>8}")

    if len(stocks) > limit:
        print(f"\n  ... 共 {len(stocks)} 只, 仅显示前 {limit} 只")


if __name__ == "__main__":
    print("=" * 110)
    print("  神奇九转 (TD Sequential) A股全市场扫描 - 增强版")
    print("=" * 110)
    print(f"数据库: {DB_PATH}")
    print(f"信号模式: 仅扫描当日信号 (lookback={SIGNAL_LOOKBACK})")
    print(f"基本面过滤: 净利润>0, ROE>0 (排除亏损和ST股)\n")

    conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        print("加载K线数据...")
        data = load_all_kline(conn)
        print(f"  股票数: {len(data)}")

        print("计算神奇九转信号...")
        buys, sells = screen_td9(data, lookback=SIGNAL_LOOKBACK)
        print(f"  原始买入信号: {len(buys)} 只")
        print(f"  原始卖出信号: {len(sells)} 只")

        print("补充基本面信息并过滤...")
        buys = enrich_with_info(conn, buys, "buy")
        sells = enrich_with_info(conn, sells, "sell")
        print(f"  去除ST后买入: {len(buys)} 只")
        print(f"  去除ST后卖出: {len(sells)} 只")

        buys = filter_quality(buys, "buy")
        print(f"  基本面过滤后买入: {len(buys)} 只 (净利润>0, ROE>0)")

        print_buy_table(buys, limit=50)
        print_sell_table(sells, limit=50)

        print(f"\n{'='*110}")
        print("筛选逻辑:")
        print("  1. 神奇九转: 连续9日收盘价 < (>) 各自4日前收盘价")
        print("  2. 基本面过滤: 最近年报净利润>0 且 ROE>0 (不抄底垃圾股)")
        print("  3. 排除ST/*ST股票")
        print("  4. 按ROE降序排列 (优先展示优质标的)")
        print("  ⚠ 仅供参考, 需结合量价/大盘环境综合判断")
        print(f"{'='*110}")

    finally:
        conn.close()
