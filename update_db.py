"""
A股数据库日常更新工具 (update_db.py)

功能:
  1. K线更新: 拉取最新交易日的全市场日K线 (baostock)
  2. 新股补录: 检测新上市股票并补全历史K线
  3. 基本面更新: 拉取新披露的财报数据 (AKShare)
  4. 数据库统计: 更新完成后输出各表概况

用法:
  python update_db.py              # 全部更新 (K线 + 基本面)
  python update_db.py --kline      # 仅更新K线
  python update_db.py --fund       # 仅更新基本面
  python update_db.py --status     # 仅查看数据库状态
"""

import baostock as bs
import akshare as ak
import sqlite3
import time
import sys
import os
import math
import argparse
import datetime

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "a_stock.db")
KLINE_FIELDS = "date,code,open,high,low,close,volume,amount,adjustflag,turn,pctChg"
ADJUST_FLAG = "2"


# ═══════════════════════════════════════════════════
#  工具函数
# ═══════════════════════════════════════════════════

def db_size_mb():
    return os.path.getsize(DB_PATH) / 1024 / 1024 if os.path.exists(DB_PATH) else 0


def print_banner(title):
    print(f"\n{'='*60}")
    print(f"  {title}")
    print(f"{'='*60}")


def print_stat(label, value):
    print(f"  {label}: {value}")


def show_status(conn):
    """显示数据库当前状态"""
    print_banner("数据库状态")
    print(f"  文件: {DB_PATH} ({db_size_mb():.0f} MB)")

    tables = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()
    for t in tables:
        name = t[0]
        cnt = conn.execute(f"SELECT COUNT(*) FROM [{name}]").fetchone()[0]
        print(f"  {name:<25} {cnt:>12,} 条")

    # K线最新日期
    max_date = conn.execute("SELECT MAX(date) FROM kline_daily").fetchone()[0]
    min_date = conn.execute("SELECT MIN(date) FROM kline_daily").fetchone()[0]
    stocks = conn.execute("SELECT COUNT(DISTINCT code) FROM kline_daily").fetchone()[0]
    print(f"\n  K线范围: {min_date} ~ {max_date}")
    print(f"  K线股票: {stocks} 只")

    # 基本面最新报告期
    try:
        max_yq = conn.execute(
            "SELECT MAX(year), MAX(quarter) FROM fundamentals WHERE quarter=4"
        ).fetchone()
        print(f"  基本面最新年报: {max_yq[0]}")
    except Exception:
        pass

    # 今天是否是交易日
    today = datetime.date.today().isoformat()
    if max_date == today:
        print(f"  K线已更新到今天 ({today})")
    else:
        print(f"  K线未更新到今天 (最新={max_date}, 今天={today})")


# ═══════════════════════════════════════════════════
#  K线更新
# ═══════════════════════════════════════════════════

def update_kline(conn):
    """更新K线数据: 拉取最新交易日全市场K线 + 补录新股"""
    print_banner("K线数据更新")

    # 1. 确定更新范围
    max_date = conn.execute("SELECT MAX(date) FROM kline_daily").fetchone()[0]
    today = datetime.date.today().strftime("%Y-%m-%d")

    if max_date == today:
        print(f"  K线已是最新 ({max_date})，无需更新")
        return

    start_date = max_date  # 从最新日期的下一天开始 (baostock 不含 start)
    print(f"  本地最新: {max_date}")
    print(f"  更新到:   {today}")

    # 2. 登录 baostock
    print("  连接 baostock...")
    lg = bs.login()
    if lg.error_code != '0':
        print(f"  登录失败: {lg.error_msg}")
        return

    # 3. 获取全市场股票列表
    print("  获取股票列表...")
    rs = bs.query_stock_basic()
    all_codes = []
    while rs.next():
        row = rs.get_row_data()
        code, name, ipo_date, out_date, stock_type, status = row
        if status == "1" and stock_type == "1":
            all_codes.append((code, name, ipo_date))
    print(f"  baostock 共 {len(all_codes)} 只A股")

    # 4. 检测新股 (本地没有的)
    existing_codes = {r[0] for r in conn.execute("SELECT DISTINCT code FROM kline_daily").fetchall()}
    new_stocks = [(c, n, d) for c, n, d in all_codes if c not in existing_codes]

    if new_stocks:
        print(f"\n  发现 {len(new_stocks)} 只新股, 补全历史K线:")
        for code, name, ipo in new_stocks[:5]:
            print(f"    {code} {name} (上市: {ipo})")
        if len(new_stocks) > 5:
            print(f"    ... 等 {len(new_stocks)} 只")

    # 5. 拉取增量数据 (已有股票: 只拉新日期)
    print(f"\n  拉取增量K线 ({start_date} → {today})...")
    total_rows = 0
    total_stocks = 0
    t_start = time.time()
    batch_rows = []

    for i, (code, name, ipo) in enumerate(all_codes, 1):
        # 新股从上市日开始, 老股从 max_date 开始
        sd = ipo if code in [n[0] for n in new_stocks] else start_date

        try:
            rs = bs.query_history_k_data_plus(
                code, KLINE_FIELDS,
                start_date=sd, end_date=today,
                frequency="d", adjustflag=ADJUST_FLAG,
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
        except Exception:
            continue

        if rows:
            batch_rows.extend(rows)
            total_stocks += 1

        # 批量提交 (每500只)
        if i % 500 == 0 and batch_rows:
            conn.executemany("""
                INSERT OR REPLACE INTO kline_daily
                (code,date,open,close,high,low,volume,amount,adjust,turnover,pct_change)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """, batch_rows)
            conn.commit()
            total_rows += len(batch_rows)
            batch_rows = []

        # 进度
        if i % 1000 == 0:
            elapsed = time.time() - t_start
            speed = i / elapsed if elapsed > 0 else 0
            eta = (len(all_codes) - i) / speed if speed > 0 else 0
            print(f"    [{i}/{len(all_codes)}] {speed:.0f}只/秒, "
                  f"已写入 {total_rows + len(batch_rows):,} 条, "
                  f"剩余 {eta/60:.0f}分钟")

        time.sleep(0.15)

    # 最后一批
    if batch_rows:
        conn.executemany("""
            INSERT OR REPLACE INTO kline_daily
            (code,date,open,close,high,low,volume,amount,adjust,turnover,pct_change)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """, batch_rows)
        conn.commit()
        total_rows += len(batch_rows)

    # 更新 stock_info
    for code, name, ipo in all_codes:
        market = "sh" if code.startswith("sh.") else "sz"
        conn.execute("""
            INSERT OR REPLACE INTO stock_info (code, name, market, ipo_date, updated_at)
            VALUES (?, ?, ?, ?, ?)
        """, (code, name, market, ipo, datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    conn.commit()

    bs.logout()

    elapsed = time.time() - t_start
    print(f"\n  K线更新完成! 耗时 {elapsed/60:.1f} 分钟")
    print(f"    写入记录: {total_rows:,} 条")
    print(f"    涉及股票: {total_stocks} 只")
    if new_stocks:
        print(f"    新增股票: {len(new_stocks)} 只")


# ═══════════════════════════════════════════════════
#  基本面更新
# ═══════════════════════════════════════════════════

def safe_float(val):
    """安全转换数值"""
    if val is None or val == "" or val == "nan":
        return None
    if isinstance(val, (int, float)):
        if math.isnan(val):
            return None
        return float(val)
    val = str(val).strip()
    if val in ("", "--", "nan", "None", "False"):
        return None
    multiplier = 1
    if val.endswith("亿"):
        val = val[:-1]; multiplier = 1e8
    elif val.endswith("万"):
        val = val[:-1]; multiplier = 1e4
    val = val.replace(",", "")
    if val.endswith("%"):
        val = val[:-1]
    try:
        return float(val) * multiplier
    except ValueError:
        return None


def update_fundamentals(conn):
    """更新基本面数据: 拉取新披露的财报"""
    print_banner("基本面数据更新")

    # 检查已有报告期
    existing = set()
    try:
        rows = conn.execute("SELECT DISTINCT year, quarter FROM fundamentals").fetchall()
        for y, q in rows:
            m = q * 3
            d = {3: '31', 6: '30', 9: '30', 12: '31'}[m]
            existing.add(f"{y}{m:02d}{d}")
    except Exception:
        pass

    today = datetime.date.today()
    current_year = today.year

    # 生成所有可能的报告期 (从2015到当年)
    all_dates = []
    for y in range(2015, current_year + 1):
        for m, d in [("03", "31"), ("06", "30"), ("09", "30"), ("12", "31")]:
            all_dates.append(f"{y}{m}{d}")

    pending = [d for d in all_dates if d not in existing]

    if not pending:
        print("  所有报告期已采集完毕，无需更新")
        return

    print(f"  已采集: {len(existing)} 个报告期")
    print(f"  待采集: {len(pending)} 个报告期")
    for d in pending:
        y = d[:4]; m = int(d[4:6]); q = m // 3
        print(f"    {y}Q{q} ({d})")

    total_records = 0
    t_start = time.time()

    for i, date_str in enumerate(pending):
        y = int(date_str[:4])
        m = int(date_str[4:6])
        q = m // 3
        label = f"{y}Q{q}"

        t0 = time.time()
        try:
            df = ak.stock_yjbb_em(date=date_str)
        except (TypeError, KeyError):
            print(f"  [{i+1}/{len(pending)}] {label} → 尚未披露 ({time.time()-t0:.1f}s)")
            continue
        except Exception as e:
            print(f"  [{i+1}/{len(pending)}] {label} → 错误: {e}")
            time.sleep(3)
            continue

        if df is None or df.empty:
            print(f"  [{i+1}/{len(pending)}] {label} → 空数据 ({time.time()-t0:.1f}s)")
            continue

        rows = []
        for _, r in df.iterrows():
            code = str(r.get("股票代码", "")).strip()
            if not code or len(code) < 6:
                continue
            rd = str(r.get("最新公告日期", ""))[:10]
            rows.append((
                code, y, q,
                f"{y}-{m:02d}-{date_str[6:]}",
                safe_float(r.get("每股收益")),
                safe_float(r.get("营业总收入-营业总收入")),
                safe_float(r.get("营业总收入-同比增长")),
                safe_float(r.get("净利润-净利润")),
                safe_float(r.get("净利润-同比增长")),
                safe_float(r.get("每股净资产")),
                safe_float(r.get("净资产收益率")),
                safe_float(r.get("每股经营现金流量")),
                safe_float(r.get("销售毛利率")),
                str(r.get("所处行业", "")) if r.get("所处行业") else None,
                rd,
            ))

        if rows:
            conn.executemany("""
                INSERT OR REPLACE INTO fundamentals
                (code,year,quarter,report_date,eps,revenue,revenue_yoy,
                 net_profit,net_profit_yoy,bps,roe,ocfps,gross_margin,
                 industry,pub_date)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, rows)
            conn.commit()

        dt = time.time() - t0
        print(f"  [{i+1}/{len(pending)}] {label} → {len(rows):,} 条 ({dt:.1f}s)")
        total_records += len(rows)
        time.sleep(1)

    elapsed = time.time() - t_start
    print(f"\n  基本面更新完成! 耗时 {elapsed/60:.1f} 分钟")
    print(f"    新增记录: {total_records:,} 条")


# ═══════════════════════════════════════════════════
#  清理旧表
# ═══════════════════════════════════════════════════

def cleanup_old_tables(conn):
    """清理 baostock 遗留的空表/部分数据表"""
    old_tables = ["profit_data", "balance_data", "growth_data"]
    for t in old_tables:
        try:
            cnt = conn.execute(f"SELECT COUNT(*) FROM [{t}]").fetchone()[0]
            if cnt == 0:
                conn.execute(f"DROP TABLE IF EXISTS [{t}]")
                print(f"  已删除空表: {t}")
            else:
                print(f"  保留 {t} ({cnt} 条, baostock 遗留数据)")
        except Exception:
            pass
    conn.commit()


# ═══════════════════════════════════════════════════
#  主入口
# ═══════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(description="A股数据库日常更新工具")
    parser.add_argument("--kline", action="store_true", help="仅更新K线数据")
    parser.add_argument("--fund", action="store_true", help="仅更新基本面数据")
    parser.add_argument("--status", action="store_true", help="仅查看数据库状态")
    parser.add_argument("--clean", action="store_true", help="清理旧表")
    args = parser.parse_args()

    print(f"A股数据库更新工具")
    print(f"数据库: {DB_PATH} ({db_size_mb():.0f} MB)")
    print(f"时间:   {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")

    try:
        if args.status:
            show_status(conn)
            return

        if args.clean:
            print_banner("清理旧表")
            cleanup_old_tables(conn)

        # 默认: 全部更新
        do_kline = args.kline or (not args.kline and not args.fund)
        do_fund = args.fund or (not args.kline and not args.fund)

        if do_kline:
            update_kline(conn)

        if do_fund:
            update_fundamentals(conn)

        if not args.clean:
            print_banner("清理旧表")
            cleanup_old_tables(conn)

        # 最终状态
        show_status(conn)

    except KeyboardInterrupt:
        print("\n\n  用户中断，已保存当前进度")
    finally:
        conn.close()

    print(f"\n数据库: {DB_PATH} ({db_size_mb():.0f} MB)")
    print("更新完成!")


if __name__ == "__main__":
    main()
