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
  python update_db.py --turnover   # 仅回填缺失的换手率 (baostock)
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

import tickflow_fetch as tf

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
#  指数K线 (大盘择时用)
# ═══════════════════════════════════════════════════

INDEX_CODES = [("sh.000300", "沪深300"), ("sh.000001", "上证指数"), ("sz.399006", "创业板指")]


def update_index_kline(conn):
    """拉取指数日K线到 index_daily 表 (独立于个股表, 避免混入选股池)"""
    print_banner("指数K线更新 (baostock)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS index_daily (
            code TEXT, date TEXT, open REAL, close REAL, high REAL, low REAL,
            volume REAL, amount REAL, pct_change REAL,
            PRIMARY KEY (code, date)
        )
    """)
    conn.commit()

    lg = bs.login()
    if lg.error_code != "0":
        print(f"  baostock 登录失败: {lg.error_msg}")
        return
    today = datetime.date.today().isoformat()
    try:
        for code, name in INDEX_CODES:
            row = conn.execute(
                "SELECT MAX(date) FROM index_daily WHERE code=?", (code,)).fetchone()
            start = row[0] if row and row[0] else "2015-01-01"
            rs = bs.query_history_k_data_plus(
                code, "date,open,close,high,low,volume,amount,pctChg",
                start_date=start, end_date=today, frequency="d")
            buf = []
            while rs.error_code == "0" and rs.next():
                d, o, c, h, l, v, a, pct = rs.get_row_data()
                try:
                    buf.append((code, d, float(o or 0), float(c or 0), float(h or 0),
                                float(l or 0), float(v or 0), float(a or 0),
                                float(pct) if pct not in ("", None) else 0.0))
                except ValueError:
                    continue
            if buf:
                conn.executemany(
                    "INSERT OR REPLACE INTO index_daily VALUES (?,?,?,?,?,?,?,?,?)", buf)
                conn.commit()
            rng = conn.execute(
                "SELECT MIN(date), MAX(date), COUNT(*) FROM index_daily WHERE code=?",
                (code,)).fetchone()
            print(f"  {code} {name}: 新增 {len(buf)} 条, 库内 {rng[2]} 条 ({rng[0]} ~ {rng[1]})")
    finally:
        bs.logout()


# ═══════════════════════════════════════════════════
#  换手率回填 (baostock 精确值)
# ═══════════════════════════════════════════════════

def repair_turnover(conn):
    """用 baostock 回填 turnover 缺失的行

    背景: TickFlow 免费接口不含换手率, 早期版本写入的行 turnover=0。
    检测近180天内「当日多数行 turnover<=0」的日期, 逐只股票拉取
    baostock 的 turn 字段精确回填。
    """
    print_banner("换手率回填 (baostock)")

    cutoff = (datetime.date.today() - datetime.timedelta(days=180)).isoformat()
    dates = [r[0] for r in conn.execute(
        "SELECT date FROM kline_daily WHERE date >= ? GROUP BY date "
        "HAVING SUM(CASE WHEN turnover > 0 THEN 1 ELSE 0 END) * 2 < COUNT(*)",
        (cutoff,)
    ).fetchall()]
    if not dates:
        print("  近180天无换手率缺失, 无需回填")
        return

    start, end = min(dates), max(dates)
    print(f"  缺失交易日: {len(dates)} 天 ({start} ~ {end})")

    codes = [r[0] for r in conn.execute(
        "SELECT DISTINCT code FROM kline_daily WHERE date BETWEEN ? AND ?",
        (start, end)
    ).fetchall()]
    print(f"  涉及股票: {len(codes)} 只, 逐只拉取 baostock turn 字段...")

    lg = bs.login()
    if lg.error_code != "0":
        print(f"  baostock 登录失败: {lg.error_msg}")
        return

    t0 = time.time()
    updated = 0
    buf = []
    try:
        for i, code in enumerate(codes, 1):
            try:
                rs = bs.query_history_k_data_plus(
                    code, "date,turn",
                    start_date=start, end_date=end,
                    frequency="d", adjustflag=ADJUST_FLAG,
                )
                while rs.error_code == "0" and rs.next():
                    d, turn = rs.get_row_data()
                    if turn not in ("", None):
                        try:
                            buf.append((float(turn), code, d))
                        except ValueError:
                            pass
            except Exception as e:
                print(f"    [warn] {code}: {e}")

            if len(buf) >= 2000:
                conn.executemany(
                    "UPDATE kline_daily SET turnover=? WHERE code=? AND date=?", buf)
                conn.commit()
                updated += len(buf)
                buf.clear()

            if i % 200 == 0 or i == len(codes):
                elapsed = time.time() - t0
                speed = i / elapsed if elapsed > 0 else 0
                eta = (len(codes) - i) / speed / 60 if speed > 0 else 0
                print(f"    [{i}/{len(codes)}] {speed:.1f}只/秒, "
                      f"已回填 {updated + len(buf):,} 行, 剩余约 {eta:.0f} 分钟")
    finally:
        if buf:
            conn.executemany(
                "UPDATE kline_daily SET turnover=? WHERE code=? AND date=?", buf)
            conn.commit()
            updated += len(buf)
        bs.logout()

    print(f"\n  换手率回填完成! 共 {updated:,} 行, 耗时 {(time.time()-t0)/60:.1f} 分钟")


# ═══════════════════════════════════════════════════
#  K线更新
# ═══════════════════════════════════════════════════

def update_kline(conn):
    """更新K线数据: 通过 TickFlow 批量拉取最新交易日全市场K线 + 补录新股"""
    print_banner("K线数据更新")

    # 1. 确定更新范围
    today = datetime.date.today().strftime("%Y-%m-%d")
    # 增量起点取「多数股票的最新日期」(众数), 而非全局 MAX —— 避免少数
    # 股票已是今天导致其余几千只无法补齐 (它们停在更早的日期)。
    max_date = conn.execute(
        "SELECT date FROM kline_daily GROUP BY date ORDER BY COUNT(*) DESC, date DESC LIMIT 1"
    ).fetchone()[0]

    if max_date == today:
        print(f"  K线已是最新 ({max_date})，无需更新")
        return

    print(f"  本地最新交易日: {max_date}")
    print(f"  更新到:         {today}")

    # 2. 获取全市场股票列表: 直接用库内 stock_info (含名称/上市日),
    #    不再依赖 baostock —— query_stock_basic() 偶发卡住, 且库内信息已完整。
    print("  读取库内股票列表...")
    all_codes = [
        (r[0], r[1], r[2])
        for r in conn.execute("SELECT code, name, ipo_date FROM stock_info").fetchall()
    ]
    print(f"  共 {len(all_codes)} 只A股")

    # 3. 检测新股 (本地 kline_daily 没有的) -> 需补全历史
    existing_codes = {r[0] for r in conn.execute("SELECT DISTINCT code FROM kline_daily").fetchall()}
    new_codes = [c for c, n, d in all_codes if c not in existing_codes]
    old_codes = [c for c, n, d in all_codes if c in existing_codes]

    if new_codes:
        print(f"\n  发现 {len(new_codes)} 只新股, 将补全历史K线")

    # 4. 初始化 TickFlow 客户端 (免费服务)
    print("  连接 TickFlow 免费服务...")
    try:
        client = tf.TickFlowClient()
    except Exception as e:
        print(f"  TickFlow 初始化失败: {e}")
        return

    total_rows = 0
    total_stocks = 0
    t_start = time.time()

    # 换手率推算参考: TickFlow 不返回换手率, 用库内最近有值的行反推流通盘
    fs_map = tf.load_float_shares(conn)

    def fetch_group(bs_codes, start_date, count, label):
        """并发拉取一组股票并写库 (单股接口 + 线程池, 受60/min限流)

        采用「先并发拉完, 边到边攒, 定期落库」: 进度回调只负责日志,
        结果由 fetch_many 统一返回, 在主线程按 50 只一批写库。
        """
        nonlocal total_rows, total_stocks
        if not bs_codes:
            return
        tf_map = {tf.bs_to_tf(c): c for c in bs_codes}
        tf_symbols = list(tf_map.keys())
        print(f"\n  {label}: {len(tf_symbols)} 只 (每批{tf.BATCH_SIZE}只, 免费服务)")

        n = len(tf_symbols)

        def on_progress(done, total, sym, ok):
            if done % 100 == 0 or done == total:
                elapsed = time.time() - t_start
                speed = done / elapsed if elapsed > 0 else 0
                eta = (total - done) / speed / 60 if speed > 0 else 0
                print(f"    拉取进度 [{done}/{total}] {speed:.0f}只/秒, "
                      f"已耗时 {elapsed/60:.1f}分, 剩余约 {eta:.0f}分钟")

        data = client.fetch_many(
            tf_symbols, start_date=start_date, end_date=today,
            count=count, on_progress=on_progress,
        )

        # 拉取完成, 批量转换并落库 (每 50 只提交一次)
        buf = []
        for tf_sym, ck in data.items():
            bs_code = tf_map.get(tf_sym)
            if not bs_code or not ck:
                continue
            rows = tf.compact_to_rows(bs_code, ck, adjust_flag=ADJUST_FLAG,
                                      float_shares=fs_map.get(bs_code))
            if rows:
                buf.extend(rows)
                total_stocks += 1
            if len(buf) >= 5000:
                conn.executemany("""
                    INSERT OR REPLACE INTO kline_daily
                    (code,date,open,close,high,low,volume,amount,adjust,turnover,pct_change)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """, buf)
                conn.commit()
                total_rows += len(buf)
                buf.clear()
        if buf:
            conn.executemany("""
                INSERT OR REPLACE INTO kline_daily
                (code,date,open,close,high,low,volume,amount,adjust,turnover,pct_change)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """, buf)
            conn.commit()
            total_rows += len(buf)

    # 5. 老股增量 (从 max_date 起) + 新股全量 (count 取上限)
    fetch_group(old_codes, start_date=max_date, count=tf.MAX_COUNT, label="增量更新(老股)")
    fetch_group(new_codes, start_date=None, count=tf.MAX_COUNT, label="补全历史(新股)")

    elapsed = time.time() - t_start
    print(f"\n  K线更新完成! 耗时 {elapsed/60:.1f} 分钟")
    print(f"    写入记录: {total_rows:,} 条")
    print(f"    涉及股票: {total_stocks} 只")
    if new_codes:
        print(f"    新增股票: {len(new_codes)} 只")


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
    parser.add_argument("--turnover", action="store_true", help="仅回填缺失的换手率 (baostock)")
    parser.add_argument("--index", action="store_true", help="仅更新指数K线 (大盘择时用)")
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

        if args.turnover:
            repair_turnover(conn)
            show_status(conn)
            return

        if args.index:
            update_index_kline(conn)
            return

        if args.clean:
            print_banner("清理旧表")
            cleanup_old_tables(conn)

        # 默认: 全部更新
        do_kline = args.kline or (not args.kline and not args.fund)
        do_fund = args.fund or (not args.kline and not args.fund)

        if do_kline:
            update_kline(conn)
            update_index_kline(conn)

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
