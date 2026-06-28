"""
A股全市场历史K线数据采集工具
- 数据源: baostock（免费、无需注册、TCP协议稳定）
- 存储: SQLite 本地数据库
- 支持: 全量采集 + 增量更新 + 断点续传
"""

import baostock as bs
import sqlite3
import time
import os
import sys
from datetime import datetime, timedelta
from typing import Optional, List, Tuple

# ========== 配置 ==========
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "a_stock.db")
START_DATE = "2015-01-01"        # 历史数据起始日期（可改为 "2000-01-01"）
FREQUENCY = "d"                  # d=日K, w=周K, m=月K, 5/15/30/60=分钟K
ADJUST_FLAG = "2"                # 1=后复权, 2=前复权, 3=不复权
BATCH_COMMIT_SIZE = 50           # 每处理N只股票提交一次事务
PAUSE_ON_ERROR = 1               # 出错时暂停秒数（防止连续失败）

# K线字段列表
KLINE_FIELDS = "date,code,open,high,low,close,volume,amount,adjustflag,turn,pctChg"


def init_db(conn: sqlite3.Connection):
    """初始化数据库表结构"""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS stock_info (
            code       TEXT PRIMARY KEY,
            name       TEXT,
            market     TEXT,
            ipo_date   TEXT,
            updated_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS kline_daily (
            code       TEXT,
            date       TEXT,
            open       REAL,
            close      REAL,
            high       REAL,
            low        REAL,
            volume     REAL,
            amount     REAL,
            adjust     TEXT,
            turnover   REAL,
            pct_change REAL,
            PRIMARY KEY (code, date)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_kline_code ON kline_daily(code)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_kline_date ON kline_daily(date)")
    conn.commit()


def get_all_stocks() -> List[Tuple[str, str, str, str]]:
    """
    获取全部A股股票列表
    返回: [(bs_code, name, market, ipo_date), ...]
    bs_code 格式: sh.600519 或 sz.000001
    """
    print("正在获取A股股票列表...")
    rs = bs.query_stock_basic()
    stocks = []
    while rs.next():
        row = rs.get_row_data()
        # 字段: [code, code_name, ipoDate, outDate, type, status]
        code = row[0]          # sh.600000
        name = row[1]          # 股票名称
        ipo_date = row[2]      # 上市日期
        out_date = row[3]      # 退市日期（空=未退市）
        stock_type = row[4]    # 1=股票, 2=指数
        status = row[5]        # 1=上市, 0=退市

        # 只取上市中的股票（排除指数、基金等）
        if status == "1" and stock_type == "1":
            market = "sh" if code.startswith("sh.") else "sz"
            stocks.append((code, name, market, ipo_date))

    print(f"共获取到 {len(stocks)} 只A股股票")
    return stocks


def code_to_simple(bs_code: str) -> str:
    """sh.600519 -> 600519"""
    return bs_code.split(".")[-1]


def get_last_date(conn: sqlite3.Connection, bs_code: str) -> Optional[str]:
    """查询某只股票在数据库中的最新日期"""
    cursor = conn.execute(
        "SELECT MAX(date) FROM kline_daily WHERE code = ?", (bs_code,)
    )
    row = cursor.fetchone()
    return row[0] if row and row[0] else None


def fetch_kline(bs_code: str, start_date: str, end_date: str) -> list:
    """
    获取单只股票的K线数据
    返回: [(code, date, open, close, high, low, volume, amount, adjust, turnover, pctChg), ...]
    """
    rs = bs.query_history_k_data_plus(
        bs_code,
        KLINE_FIELDS,
        start_date=start_date,
        end_date=end_date,
        frequency=FREQUENCY,
        adjustflag=ADJUST_FLAG,
    )

    rows = []
    while rs.next():
        row = rs.get_row_data()
        # row: [date, code, open, high, low, close, volume, amount, adjustflag, turn, pctChg]
        try:
            rows.append((
                row[1],                          # code (bs格式)
                row[0],                          # date
                float(row[2]) if row[2] else 0,  # open
                float(row[5]) if row[5] else 0,  # close
                float(row[3]) if row[3] else 0,  # high
                float(row[4]) if row[4] else 0,  # low
                float(row[6]) if row[6] else 0,  # volume
                float(row[7]) if row[7] else 0,  # amount
                row[8],                          # adjust flag
                float(row[9]) if row[9] else 0,  # turnover
                float(row[10]) if row[10] else 0, # pct_change
            ))
        except (ValueError, IndexError):
            continue
    return rows


def main():
    print(f"数据库路径: {DB_PATH}")
    conn = sqlite3.connect(DB_PATH)
    init_db(conn)

    # 登录 baostock
    print("正在连接 baostock 服务器...")
    lg = bs.login()
    if lg.error_code != '0':
        print(f"登录失败: {lg.error_msg}")
        sys.exit(1)
    print("连接成功！")

    stocks = get_all_stocks()
    total = len(stocks)
    success_count = 0
    total_rows = 0
    skip_count = 0
    error_count = 0

    # 运行模式
    incremental = "--incremental" in sys.argv
    if incremental:
        print("运行模式: 增量更新（仅获取新数据）")
    else:
        print(f"运行模式: 全量采集（起始日期: {START_DATE}）")

    end_date = datetime.now().strftime("%Y-%m-%d")
    start_time = time.time()

    for i, (bs_code, name, market, ipo_date) in enumerate(stocks, 1):
        simple_code = code_to_simple(bs_code)

        # 增量模式
        if incremental:
            last_date = get_last_date(conn, bs_code)
            if last_date:
                next_day = (datetime.strptime(last_date, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
                if next_day > end_date:
                    skip_count += 1
                    continue
                fetch_start = next_day
            else:
                fetch_start = START_DATE
        else:
            fetch_start = START_DATE

        # 进度信息
        elapsed = time.time() - start_time
        speed = i / elapsed if elapsed > 0 else 0
        eta = (total - i) / speed if speed > 0 else 0
        print(f"[{i}/{total}] {simple_code} {name} ...", end=" ", flush=True)

        try:
            rows = fetch_kline(bs_code, fetch_start, end_date)
        except Exception as e:
            error_count += 1
            print(f"[错误] {e}")
            time.sleep(PAUSE_ON_ERROR)
            continue

        if not rows:
            print("无数据")
            continue

        # 写入数据库
        conn.executemany("""
            INSERT OR REPLACE INTO kline_daily
            (code, date, open, close, high, low, volume, amount, adjust, turnover, pct_change)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, rows)

        conn.execute("""
            INSERT OR REPLACE INTO stock_info (code, name, market, ipo_date, updated_at)
            VALUES (?, ?, ?, ?, ?)
        """, (bs_code, name, market, ipo_date, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))

        success_count += 1
        total_rows += len(rows)
        print(f"写入 {len(rows)} 条 | 速度 {speed:.1f}只/秒 | 剩余 {eta/60:.0f}分钟")

        # 批量提交
        if i % BATCH_COMMIT_SIZE == 0:
            conn.commit()

    conn.commit()
    bs.logout()
    conn.close()

    elapsed_total = time.time() - start_time

    print(f"\n{'='*50}")
    print(f"采集完成！耗时 {elapsed_total/60:.1f} 分钟")
    print(f"  有数据股票: {success_count} 只")
    print(f"  无数据/跳过: {skip_count} 只")
    print(f"  出错: {error_count} 只")
    print(f"  总写入记录: {total_rows} 条")
    print(f"  数据库文件: {DB_PATH}")
    if os.path.exists(DB_PATH):
        print(f"  文件大小: {os.path.getsize(DB_PATH) / 1024 / 1024:.1f} MB")


if __name__ == "__main__":
    main()
