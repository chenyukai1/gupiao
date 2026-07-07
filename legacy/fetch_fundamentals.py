"""
A股基本面数据采集脚本 v2（优化速度）
数据源：baostock（利润/资产负债比率/成长性）

采集策略：
  - 全历史仅年报（Q4）：2015-2026，12期
  - 最近5年加季报（Q1-Q3）：2022-2026，15期
  合计每只股票27期（原来48期），速度提升约2倍

用法：
  python fetch_fundamentals.py          # 全量采集
  python fetch_fundamentals.py --resume # 断点续传
"""

import os
import sys
import time
import sqlite3
import datetime
import baostock as bs

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "a_stock.db")
START_YEAR = 2015
END_YEAR = datetime.date.today().year
RECENT_YEARS_START = END_YEAR - 4  # 最近5年加季报
BATCH_COMMIT_SIZE = 20
RESUME = "--resume" in sys.argv

# 生成采集期列表
def build_periods():
    periods = []
    for y in range(START_YEAR, END_YEAR + 1):
        periods.append((y, 4))  # 每年年报
        if y >= RECENT_YEARS_START:
            for q in [1, 2, 3]:  # 最近5年加Q1-Q3
                periods.append((y, q))
    return sorted(periods)

PERIODS = build_periods()

# ---------------------------------------------------------------------------
# 数据库初始化
# ---------------------------------------------------------------------------
def init_db(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS stock_industry (
            code       TEXT PRIMARY KEY,
            industry   TEXT,
            industry_classification TEXT,
            updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS profit_data (
            code TEXT, year INTEGER, quarter INTEGER,
            pub_date TEXT, stat_date TEXT,
            roe_avg REAL, np_margin REAL, gp_margin REAL,
            net_profit REAL, eps_ttm REAL, mb_revenue REAL,
            total_share REAL, liqa_share REAL,
            PRIMARY KEY (code, year, quarter)
        );
        CREATE TABLE IF NOT EXISTS balance_data (
            code TEXT, year INTEGER, quarter INTEGER,
            pub_date TEXT, stat_date TEXT,
            current_ratio REAL, quick_ratio REAL, cash_ratio REAL,
            yoy_liability REAL, liability_to_asset REAL, asset_to_equity REAL,
            PRIMARY KEY (code, year, quarter)
        );
        CREATE TABLE IF NOT EXISTS growth_data (
            code TEXT, year INTEGER, quarter INTEGER,
            pub_date TEXT, stat_date TEXT,
            yoy_equity REAL, yoy_asset REAL, yoy_ni REAL,
            yoy_eps_basic REAL, yoy_pni REAL,
            PRIMARY KEY (code, year, quarter)
        );
        CREATE INDEX IF NOT EXISTS idx_profit_code ON profit_data(code);
        CREATE INDEX IF NOT EXISTS idx_balance_code ON balance_data(code);
        CREATE INDEX IF NOT EXISTS idx_growth_code ON growth_data(code);
        CREATE INDEX IF NOT EXISTS idx_profit_period ON profit_data(year,quarter);
        CREATE INDEX IF NOT EXISTS idx_balance_period ON balance_data(year,quarter);
        CREATE INDEX IF NOT EXISTS idx_growth_period ON growth_data(year,quarter);
    """)
    conn.commit()


def get_stock_list():
    rs = bs.query_stock_basic()
    stocks = []
    while rs.next():
        row = rs.get_row_data()
        code, name, ipo_date, out_date, stock_type, status = (
            row[0], row[1], row[2], row[3], row[4], row[5]
        )
        if status == "1" and stock_type == "1":
            stocks.append((code, name))
    return stocks


# ---------------------------------------------------------------------------
# 行业分类：使用 baostock query_stock_industry（如果可用）
# ---------------------------------------------------------------------------
def fetch_industry_baostock(conn):
    print("\n=== 采集行业分类 ===")
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rs = bs.query_stock_industry()
    if not rs.fields:
        print("  baostock行业接口无数据，跳过")
        return
    batch = []
    cnt = 0
    while rs.next():
        row = rs.get_row_data()
        # 实际字段需验证
        batch.append((row[1], row[3] if len(row) > 3 else "", row[4] if len(row) > 4 else "", now))
        cnt += 1
        if len(batch) >= 500:
            conn.executemany(
                "INSERT OR REPLACE INTO stock_industry "
                "(code,industry,industry_classification,updated_at) VALUES (?,?,?,?)",
                batch)
            conn.commit()
            batch.clear()
    if batch:
        conn.executemany(
            "INSERT OR REPLACE INTO stock_industry "
            "(code,industry,industry_classification,updated_at) VALUES (?,?,?,?)",
            batch)
        conn.commit()
    print(f"  行业分类写入: {cnt} 条")


# ---------------------------------------------------------------------------
# 通用财报采集
# ---------------------------------------------------------------------------
def fetch_bs_table(conn, stocks, label, bs_func, table_name, insert_sql, field_indices):
    total = len(stocks)
    n_periods = len(PERIODS)
    print(f"\n=== 采集{label} ({total}只 × {n_periods}期) ===")

    skip_codes = set()
    if RESUME:
        try:
            rows = conn.execute(f"SELECT DISTINCT code FROM {table_name}").fetchall()
            skip_codes = {r[0] for r in rows}
            print(f"  断点续传: 已有 {len(skip_codes)} 只跳过")
        except:
            pass

    work_list = [(c, n) for c, n in stocks if c not in skip_codes]
    print(f"  待采集: {len(work_list)} 只")

    success = empty = errors = 0
    t0 = time.time()

    for i, (code, name) in enumerate(work_list):
        all_rows = []
        for year, quarter in PERIODS:
            try:
                rs = bs_func(code, year, quarter)
                while rs.next():
                    row = rs.get_row_data()
                    db_row = [code, year, quarter,
                              row[1] if len(row) > 1 else "",
                              row[2] if len(row) > 2 else ""]
                    for _, idx in field_indices:
                        val = row[idx] if idx < len(row) else ""
                        try:
                            db_row.append(float(val) if val != "" else None)
                        except (ValueError, TypeError):
                            db_row.append(None)
                    all_rows.append(tuple(db_row))
            except Exception:
                errors += 1

        if all_rows:
            try:
                conn.executemany(insert_sql, all_rows)
                success += 1
            except Exception as e:
                errors += 1
                if i < 3:
                    print(f"  [DB] {code}: {e}")
        else:
            empty += 1

        if (i + 1) % BATCH_COMMIT_SIZE == 0 or (i + 1) == len(work_list):
            conn.commit()

        if (i + 1) % 100 == 0 or (i + 1) == len(work_list):
            elapsed = time.time() - t0
            speed = (i + 1) / elapsed if elapsed > 0 else 0
            remaining = (len(work_list) - i - 1) / speed if speed > 0 else 0
            h, m = divmod(int(remaining // 60), 60)
            print(
                f"  [{i+1}/{len(work_list)}] {code[3:]} {name} | "
                f"成功:{success} 空:{empty} 错:{errors} | "
                f"{speed:.2f}只/秒 | 剩余 {h}h{m}m"
            )

    print(f"  {label}完成: 成功{success}只, 空{empty}只, 错误{errors}只")


# ---------------------------------------------------------------------------
def main():
    print("数据库:", DB_PATH)
    print(f"模式: {'断点续传' if RESUME else '全量采集'}")
    print(f"采集期: {len(PERIODS)} 期/只 (年报全量+近5年季报)")
    print(f"  年份范围: {START_YEAR}-{END_YEAR}")
    print(f"  季报年份: {RECENT_YEARS_START}-{END_YEAR}")

    conn = sqlite3.connect(DB_PATH, timeout=60)
    conn.execute("PRAGMA journal_mode=WAL")
    init_db(conn)

    print("\n连接 baostock...")
    lg = bs.login()
    print(lg.error_msg)

    stocks = get_stock_list()
    print(f"共 {len(stocks)} 只A股")

    # 1. 行业分类
    fetch_industry_baostock(conn)

    # 2. 利润指标
    fetch_bs_table(conn, stocks, "利润指标",
        bs.query_profit_data, "profit_data",
        "INSERT OR REPLACE INTO profit_data "
        "(code,year,quarter,pub_date,stat_date,roe_avg,np_margin,gp_margin,"
        "net_profit,eps_ttm,mb_revenue,total_share,liqa_share) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [("roe_avg",3),("np_margin",4),("gp_margin",5),("net_profit",6),
         ("eps_ttm",7),("mb_revenue",8),("total_share",9),("liqa_share",10)]
    )

    # 3. 资产负债比率
    fetch_bs_table(conn, stocks, "资产负债比率",
        bs.query_balance_data, "balance_data",
        "INSERT OR REPLACE INTO balance_data "
        "(code,year,quarter,pub_date,stat_date,current_ratio,quick_ratio,"
        "cash_ratio,yoy_liability,liability_to_asset,asset_to_equity) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [("current_ratio",3),("quick_ratio",4),("cash_ratio",5),
         ("yoy_liability",6),("liability_to_asset",7),("asset_to_equity",8)]
    )

    # 4. 成长性指标
    fetch_bs_table(conn, stocks, "成长性指标",
        bs.query_growth_data, "growth_data",
        "INSERT OR REPLACE INTO growth_data "
        "(code,year,quarter,pub_date,stat_date,yoy_equity,yoy_asset,"
        "yoy_ni,yoy_eps_basic,yoy_pni) VALUES (?,?,?,?,?,?,?,?,?,?)",
        [("yoy_equity",3),("yoy_asset",4),("yoy_ni",5),
         ("yoy_eps_basic",6),("yoy_pni",7)]
    )

    bs.logout()
    conn.close()

    db_size = os.path.getsize(DB_PATH) / (1024 * 1024)
    print(f"\n{'='*50}")
    print(f"基本面数据采集完成！")
    print(f"  数据库: {DB_PATH} ({db_size:.1f} MB)")


if __name__ == "__main__":
    main()
