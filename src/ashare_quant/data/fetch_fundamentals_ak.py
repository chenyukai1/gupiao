"""
AKShare 批量基本面数据采集脚本
使用 stock_yjbb_em (东方财富业绩报表) 批量获取全市场财务数据
一次HTTP请求获取一个报告期所有股票的财务指标 (~5000+只, ~10秒)

数据覆盖 (实测 API 可回至约 2005 年报):
  - 年报/季报: 默认 2015~当年; 可用 --start-year 2006 向前补全
  - 旧报告「最新公告日期」常为近年修订日 → 自动改用法定披露截止日, 防前视

字段:
  EPS, 营业收入, 营收同比增长, 净利润, 净利润同比增长,
  每股净资产, ROE, 每股经营现金流, 销售毛利率, 所处行业

用法:
  python -m ashare_quant fetch-fundamentals
  python -m ashare_quant fetch-fundamentals --start-year 2006 --end-year 2014
"""

import akshare as ak
import sqlite3
import time
import sys
import os
import argparse
import datetime
from tqdm import tqdm

from ashare_quant.config.paths import DB_PATH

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


def conventional_pub_date(year, quarter):
    """A股法定披露截止日 (保守: 按截止日可用, 略晚于最早披露但无前视)"""
    if quarter == 1:
        return f"{year}-04-30"
    if quarter == 2:
        return f"{year}-08-31"
    if quarter == 3:
        return f"{year}-10-31"
    # 年报: 次年 4 月 30 日
    return f"{year + 1}-04-30"


def resolve_pub_date(raw_pub, report_date, year, quarter):
    """解析披露日。

    东财「最新公告日期」对历史年报常指向近年修订/再披露, 若直接使用会导致
    2006 年报在回测里要到 2024 才「可见」。超出报告期末 400 天则回退法定截止日。
    """
    conv = conventional_pub_date(year, quarter)
    if raw_pub is None:
        return conv
    raw = str(raw_pub)[:10]
    if len(raw) < 10:
        return conv
    try:
        rd = datetime.datetime.strptime(str(report_date)[:10], "%Y-%m-%d")
        pd = datetime.datetime.strptime(raw, "%Y-%m-%d")
    except ValueError:
        return conv
    if pd < rd:
        return conv
    if (pd - rd).days > 400:
        return conv
    return raw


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

def fetch_yjbb(conn, start_year=None, end_year=None):
    """采集全市场业绩报表"""
    start_year = start_year if start_year is not None else START_YEAR
    end_year = end_year if end_year is not None else END_YEAR
    all_dates = generate_report_dates(start_year, end_year)
    existing = get_existing_dates(conn)

    pending_dates = [d for d in all_dates if d not in existing]
    total_dates = len(all_dates)
    skip_dates = total_dates - len(pending_dates)

    print(f"报告期范围: {start_year}Q1 ~ {end_year}Q4")
    print(f"总报告期: {total_dates} 个")
    if skip_dates:
        print(f"已采集: {skip_dates} 个, 待采集: {len(pending_dates)} 个")
    print()

    total_records = 0
    t_start = time.time()
    n_pub_fixed = 0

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
        report_date = f"{y}-{m:02d}-{date_str[6:]}"
        for _, r in df.iterrows():
            code = str(r.get("股票代码", "")).strip()
            if not code or len(code) < 6:
                continue
            # 只要 A 股主板/创业/科创 (6 开头沪, 0/3 开头深); 排除北交所/三板 4/8 开头
            if code[0] not in ("0", "3", "6"):
                continue
            raw_pub = r.get("最新公告日期", "")
            pub = resolve_pub_date(raw_pub, report_date, y, q)
            if str(raw_pub)[:10] != pub:
                n_pub_fixed += 1
            iy, iq = date_to_yq(report_date)
            rows.append((
                code,
                iy,
                iq,
                report_date,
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
                pub,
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
              f"({dt:.1f}s) | 剩余约 {remaining/60:.1f}分")

        total_records += len(rows)
        time.sleep(1)

    elapsed_total = time.time() - t_start
    print(f"\n{'='*50}")
    print(f"采集完成! 耗时 {elapsed_total:.0f} 秒 ({elapsed_total/60:.1f} 分钟)")
    print(f"新写入记录: {total_records:,} 条")
    print(f"披露日修正(防前视): {n_pub_fixed:,} 条")
    return total_records


# ── 入口 ──

def main():
    parser = argparse.ArgumentParser(description="AKShare 业绩报表 → fundamentals")
    parser.add_argument("--start-year", type=int, default=START_YEAR)
    parser.add_argument("--end-year", type=int, default=END_YEAR)
    args = parser.parse_args()

    print("=" * 50)
    print("AKShare 批量基本面数据采集")
    print("=" * 50)
    print(f"数据库: {DB_PATH}")
    print(f"年份范围: {args.start_year}-{args.end_year}")

    conn = sqlite3.connect(DB_PATH, timeout=60)
    init_db(conn)

    try:
        fetch_yjbb(conn, start_year=args.start_year, end_year=args.end_year)

        # 验证
        n = conn.execute("SELECT COUNT(*) FROM fundamentals").fetchone()[0]
        nc = conn.execute("SELECT COUNT(DISTINCT code) FROM fundamentals").fetchone()[0]
        nd = conn.execute("SELECT COUNT(DISTINCT report_date) FROM fundamentals").fetchone()[0]
        yr = conn.execute(
            "SELECT MIN(year), MAX(year) FROM fundamentals"
        ).fetchone()
        print(f"\n数据库 fundamentals 表:")
        print(f"  总记录: {n:,} 条")
        print(f"  股票数: {nc} 只")
        print(f"  报告期: {nd} 个")
        print(f"  年份:   {yr[0]} ~ {yr[1]}")
        # 早期年报样例
        sample = conn.execute("""
            SELECT code, year, quarter, eps, revenue, net_profit, roe, pub_date
            FROM fundamentals WHERE year=2006 AND quarter=4
            ORDER BY net_profit DESC LIMIT 5
        """).fetchall()
        if sample:
            print(f"\n  2006年报 净利润 TOP5:")
            for s in sample:
                rev = s[4] if s[4] is not None else 0
                ni = s[5] if s[5] is not None else 0
                print(f"    {s[0]} | EPS={s[3]} | 营收={rev:.0f} | "
                      f"净利润={ni:.0f} | ROE={s[6]} | pub={s[7]}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
