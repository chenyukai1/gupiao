"""
AKShare 批量基本面数据采集脚本
使用 stock_yjbb_em (东方财富业绩报表) 批量获取全市场财务数据
一次HTTP请求获取一个报告期所有股票的财务指标 (~5000+只, ~10秒)

数据覆盖:
  - 年报 (Q4): 2015-2026 (全量)
  - 季报 (Q1-Q3): 2022-2026 (近5年)
  共 48 个报告期 × 1次API调用 ≈ 8-12分钟

字段:
  EPS, 营业收入, 营收同比增长, 净利润, 净利润同比增长,
  每股净资产, ROE, 每股经营现金流, 销售毛利率, 所处行业
"""

import akshare as ak
import sqlite3
import time
import sys
import os
import datetime
from tqdm import tqdm

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "a_stock.db")
START_YEAR = 2015
END_YEAR = datetime.date.today().year

# ── API 请求封装 ──

def safe_fetch(func, max_retries=3, **kwargs):
    """带重试和退避的 API 调用 (未来报告期返回 None)"""
    for attempt in range(max_retries):
        try:
            df = func(**kwargs)
            return df
        except (TypeError, KeyError):
            # 报告期尚未披露, API 返回 None/空
            return None
        except Exception as e:
            if attempt < max_retries - 1:
                wait = 5 * (attempt + 1)
                print(f"  ⚠ {e.__class__.__name__}, {wait}秒后重试...")
                time.sleep(wait)
            else:
                raise
    return None


# ── 数据转换 ──

def safe_float(val):
    """安全转换数值 (处理 亿/万/% 等中文单位)"""
    if val is None or val == "" or val == "nan":
        return None
    if isinstance(val, (int, float)):
        import math
        if math.isnan(val):
            return None
        return float(val)
    val = str(val).strip()
    if val in ("", "--", "nan", "None", "False"):
        return None
    multiplier = 1
    if val.endswith("亿"):
        val = val[:-1]
        multiplier = 1e8
    elif val.endswith("万"):
        val = val[:-1]
        multiplier = 1e4
    val = val.replace(",", "")
    if val.endswith("%"):
        val = val[:-1]
    try:
        return float(val) * multiplier
    except ValueError:
        return None


def date_to_yq(report_date):
    """报告日期字符串 → (year, quarter)"""
    rd = str(report_date)[:10]
    parts = rd.split("-")
    y = int(parts[0])
    m = int(parts[1])
    q = m // 3  # 03→1, 06→2, 09→3, 12→4
    return y, q


def generate_report_dates(start_year, end_year):
    """生成所有报告期日期 (从最早到最新)"""
    dates = []
    for y in range(start_year, end_year + 1):
        for m, d in [("03", "31"), ("06", "30"), ("09", "30"), ("12", "31")]:
            dates.append(f"{y}{m}{d}")
    return dates


# ── 数据库操作 ──

def init_db(conn):
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS fundamentals (
            code TEXT,
            year INTEGER,
            quarter INTEGER,
            report_date TEXT,
            eps REAL,
            revenue REAL,
            revenue_yoy REAL,
            net_profit REAL,
            net_profit_yoy REAL,
            bps REAL,
            roe REAL,
            ocfps REAL,
            gross_margin REAL,
            industry TEXT,
            pub_date TEXT,
            PRIMARY KEY (code, year, quarter)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_fundamentals_code
        ON fundamentals(code)
    """)
    conn.commit()


def get_existing_dates(conn):
    """获取已采集的 report_date 列表 (统一为 YYYYMMDD 格式)"""
    try:
        rows = conn.execute(
            "SELECT DISTINCT year, quarter FROM fundamentals"
        ).fetchall()
        # 转为 YYYYMMDD 格式与 generate_report_dates 对齐
        result = set()
        for y, q in rows:
            m = q * 3
            d = {3: '31', 6: '30', 9: '30', 12: '31'}[m]
            result.add(f"{y}{m:02d}{d}")
        return result
    except Exception:
        return set()


# ── 主采集逻辑 ──

def fetch_yjbb(conn):
    """采集全市场业绩报表"""
    all_dates = generate_report_dates(START_YEAR, END_YEAR)
    existing = get_existing_dates(conn)

    pending_dates = [d for d in all_dates if d not in existing]
    total_dates = len(all_dates)
    skip_dates = total_dates - len(pending_dates)

    print(f"报告期范围: {START_YEAR}Q1 ~ {END_YEAR}Q4")
    print(f"总报告期: {total_dates} 个")
    if skip_dates:
        print(f"已采集: {skip_dates} 个, 待采集: {len(pending_dates)} 个")
    print()

    total_records = 0
    t_start = time.time()

    for i, date_str in enumerate(pending_dates):
        y = int(date_str[:4])
        m = int(date_str[4:6])
        q = m // 3
        label = f"{y}Q{q}"

        t0 = time.time()
        df = safe_fetch(ak.stock_yjbb_em, date=date_str)

        if df is None or df.empty:
            print(f"[{i+1}/{len(pending_dates)}] {label} → 空数据 ({time.time()-t0:.1f}s)")
            continue

        # 转换为写入格式
        rows = []
        for _, r in df.iterrows():
            code = str(r.get("股票代码", "")).strip()
            if not code or len(code) < 6:
                continue
            rd = str(r.get("最新公告日期", ""))[:10]
            iy, iq = date_to_yq(date_str[:4] + "-" + f"{m:02d}" + "-" + date_str[6:])
            rows.append((
                code,
                iy,
                iq,
                f"{iy}-{m:02d}-{date_str[6:]}",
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
                (code, year, quarter, report_date, eps, revenue, revenue_yoy,
                 net_profit, net_profit_yoy, bps, roe, ocfps, gross_margin,
                 industry, pub_date)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, rows)
            conn.commit()

        elapsed = time.time() - t_start
        dt = time.time() - t0
        rate = (i + 1) / elapsed if elapsed > 0 else 0
        remaining = (len(pending_dates) - i - 1) / rate if rate > 0 else 0

        print(f"[{i+1}/{len(pending_dates)}] {label} → {len(rows)} 条 "
              f"({dt:.1f}s) | 剩余 {remaining:.0f}s")

        total_records += len(rows)
        time.sleep(1)

    elapsed_total = time.time() - t_start
    print(f"\n{'='*50}")
    print(f"采集完成! 耗时 {elapsed_total:.0f} 秒 ({elapsed_total/60:.1f} 分钟)")
    print(f"新写入记录: {total_records:,} 条")
    return total_records


# ── 入口 ──

if __name__ == "__main__":
    print("=" * 50)
    print("AKShare 批量基本面数据采集")
    print("=" * 50)
    print(f"数据库: {DB_PATH}")
    print(f"年份范围: {START_YEAR}-{END_YEAR}")

    conn = sqlite3.connect(DB_PATH, timeout=10)
    init_db(conn)

    try:
        fetch_yjbb(conn)

        # 验证
        n = conn.execute("SELECT COUNT(*) FROM fundamentals").fetchone()[0]
        nc = conn.execute("SELECT COUNT(DISTINCT code) FROM fundamentals").fetchone()[0]
        nd = conn.execute("SELECT COUNT(DISTINCT report_date) FROM fundamentals").fetchone()[0]
        print(f"\n数据库 fundamentals 表:")
        print(f"  总记录: {n:,} 条")
        print(f"  股票数: {nc} 只")
        print(f"  报告期: {nd} 个")
        # 示例查询
        sample = conn.execute("""
            SELECT code, year, quarter, eps, revenue, net_profit, roe, industry
            FROM fundamentals WHERE year=? AND quarter=4
            ORDER BY net_profit DESC LIMIT 5
        """, (END_YEAR,)).fetchall()
        if sample:
            print(f"\n  {END_YEAR}年报 净利润 TOP5:")
            for s in sample:
                print(f"    {s[0]} | EPS={s[3]} | 营收={s[4]:.0f} | "
                      f"净利润={s[5]:.0f} | ROE={s[6]} | {s[7]}")
    finally:
        conn.close()
