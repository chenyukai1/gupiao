"""
补全缺失股票K线数据
- 重新获取 baostock 全量股票列表
- 对比本地数据库，找出缺失的股票
- 只拉取缺失的股票数据
"""

import baostock as bs
import sqlite3
import time
import os
import sys
from datetime import datetime
from typing import List, Tuple

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "a_stock.db")
START_DATE = "2015-01-01"
FREQUENCY = "d"
ADJUST_FLAG = "2"
BATCH_COMMIT_SIZE = 50
KLINE_FIELDS = "date,code,open,high,low,close,volume,amount,adjustflag,turn,pctChg"


def get_all_stocks_from_baostock() -> List[Tuple[str, str, str, str]]:
    print("正在获取A股股票列表...")
    rs = bs.query_stock_basic()
    stocks = []
    while rs.next():
        row = rs.get_row_data()
        code, name, ipo_date, out_date, stock_type, status = row[0], row[1], row[2], row[3], row[4], row[5]
        if status == "1" and stock_type == "1":
            market = "sh" if code.startswith("sh.") else "sz"
            stocks.append((code, name, market, ipo_date))
    print(f"baostock 共 {len(stocks)} 只A股")
    return stocks


def get_existing_codes(conn: sqlite3.Connection) -> set:
    rows = conn.execute("SELECT DISTINCT code FROM kline_daily").fetchall()
    return {r[0] for r in rows}


def main():
    print(f"数据库: {DB_PATH}")
    conn = sqlite3.connect(DB_PATH)

    print("连接 baostock...")
    lg = bs.login()
    if lg.error_code != '0':
        print(f"登录失败: {lg.error_msg}")
        sys.exit(1)

    all_stocks = get_all_stocks_from_baostock()
    existing = get_existing_codes(conn)
    print(f"数据库已有: {len(existing)} 只")

    # 找出缺失的
    missing = [(c, n, m, d) for c, n, m, d in all_stocks if c not in existing]
    print(f"缺失待补: {len(missing)} 只\n")

    if not missing:
        print("没有缺失的股票，无需补全！")
        bs.logout()
        conn.close()
        return

    end_date = datetime.now().strftime("%Y-%m-%d")
    total = len(missing)
    success = 0
    total_rows = 0
    start_time = time.time()

    for i, (bs_code, name, market, ipo_date) in enumerate(missing, 1):
        simple = bs_code.split(".")[-1]
        elapsed = time.time() - start_time
        speed = i / elapsed if elapsed > 0 else 0
        eta = (total - i) / speed if speed > 0 else 0

        print(f"[{i}/{total}] {simple} {name} ...", end=" ", flush=True)

        try:
            rs = bs.query_history_k_data_plus(
                bs_code, KLINE_FIELDS,
                start_date=START_DATE, end_date=end_date,
                frequency=FREQUENCY, adjustflag=ADJUST_FLAG,
            )
            rows = []
            while rs.next():
                row = rs.get_row_data()
                try:
                    rows.append((
                        row[1], row[0],
                        float(row[2]) if row[2] else 0,
                        float(row[5]) if row[5] else 0,
                        float(row[3]) if row[3] else 0,
                        float(row[4]) if row[4] else 0,
                        float(row[6]) if row[6] else 0,
                        float(row[7]) if row[7] else 0,
                        row[8],
                        float(row[9]) if row[9] else 0,
                        float(row[10]) if row[10] else 0,
                    ))
                except (ValueError, IndexError):
                    continue
        except Exception as e:
            print(f"[错误] {e}")
            time.sleep(1)
            continue

        if not rows:
            print("无数据（baostock未收录）")
            continue

        conn.executemany("""
            INSERT OR REPLACE INTO kline_daily
            (code, date, open, close, high, low, volume, amount, adjust, turnover, pct_change)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, rows)

        conn.execute("""
            INSERT OR REPLACE INTO stock_info (code, name, market, ipo_date, updated_at)
            VALUES (?, ?, ?, ?, ?)
        """, (bs_code, name, market, ipo_date, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))

        success += 1
        total_rows += len(rows)
        print(f"写入 {len(rows)} 条 | {speed:.1f}只/秒 | 剩余 {eta/60:.0f}分钟")

        if i % BATCH_COMMIT_SIZE == 0:
            conn.commit()

        time.sleep(0.3)

    conn.commit()
    bs.logout()
    conn.close()

    elapsed_total = time.time() - start_time
    print(f"\n{'='*50}")
    print(f"补全完成！耗时 {elapsed_total/60:.1f} 分钟")
    print(f"  新增股票: {success} 只")
    print(f"  新增记录: {total_rows} 条")
    print(f"  数据库: {DB_PATH} ({os.path.getsize(DB_PATH)/1024/1024:.1f} MB)")


if __name__ == "__main__":
    main()
