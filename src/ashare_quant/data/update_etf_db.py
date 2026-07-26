# -*- coding: utf-8 -*-
"""
ETF 数据更新工具。

数据源: AKShare 东方财富 ETF 接口
表:
  - etf_info: ETF 基本信息/实时快照
  - etf_daily: ETF 日K线 (前复权 qfq)

用法:
  python -m ashare_quant update-etf --list
  python -m ashare_quant update-etf --full --limit 50
  python -m ashare_quant update-etf
"""

import argparse
import datetime
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import akshare as ak

from ashare_quant.config.paths import DB_PATH

DEFAULT_START = "20150101"
ADJUST = "qfq"
# 日常增量默认并发与间隔 (EM 接口友好)
DEFAULT_WORKERS = 8
DEFAULT_SLEEP_SEC = 0.05


def ensure_tables(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS etf_info (
            code TEXT PRIMARY KEY,
            name TEXT,
            latest_price REAL,
            pct_change REAL,
            volume REAL,
            amount REAL,
            turnover REAL,
            fund_size REAL,
            market_value REAL,
            data_date TEXT,
            updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS etf_daily (
            code TEXT,
            date TEXT,
            open REAL,
            close REAL,
            high REAL,
            low REAL,
            volume REAL,
            amount REAL,
            amplitude REAL,
            pct_change REAL,
            change_amount REAL,
            turnover REAL,
            adjust TEXT,
            PRIMARY KEY (code, date, adjust)
        );
        CREATE INDEX IF NOT EXISTS idx_etf_daily_code ON etf_daily(code);
        CREATE INDEX IF NOT EXISTS idx_etf_daily_date ON etf_daily(date);
    """)
    conn.commit()


def safe_float(x):
    try:
        if x is None or x == "":
            return None
        return float(x)
    except Exception:
        return None


def load_etf_spot():
    df = ak.fund_etf_spot_em()
    rows = []
    for _, r in df.iterrows():
        code = str(r.get("代码", "")).zfill(6)
        if not code:
            continue
        rows.append({
            "code": code,
            "name": str(r.get("名称", "")),
            "latest_price": safe_float(r.get("最新价")),
            "pct_change": safe_float(r.get("涨跌幅")),
            "volume": safe_float(r.get("成交量")),
            "amount": safe_float(r.get("成交额")),
            "turnover": safe_float(r.get("换手率")),
            "fund_size": safe_float(r.get("最新份额")),
            "market_value": safe_float(r.get("流通市值")),
            "data_date": str(r.get("数据日期", ""))[:10],
            "updated_at": str(r.get("更新时间", "")),
        })
    return rows


def save_etf_info(conn, rows):
    conn.executemany("""
        INSERT OR REPLACE INTO etf_info
        (code,name,latest_price,pct_change,volume,amount,turnover,fund_size,market_value,data_date,updated_at)
        VALUES (:code,:name,:latest_price,:pct_change,:volume,:amount,:turnover,:fund_size,:market_value,:data_date,:updated_at)
    """, rows)
    conn.commit()


def compact_hist_rows(code, df):
    rows = []
    for _, r in df.iterrows():
        date = str(r.get("日期", ""))
        if not date:
            continue
        rows.append((
            code,
            date,
            safe_float(r.get("开盘")) or 0.0,
            safe_float(r.get("收盘")) or 0.0,
            safe_float(r.get("最高")) or 0.0,
            safe_float(r.get("最低")) or 0.0,
            safe_float(r.get("成交量")) or 0.0,
            safe_float(r.get("成交额")) or 0.0,
            safe_float(r.get("振幅")),
            safe_float(r.get("涨跌幅")),
            safe_float(r.get("涨跌额")),
            safe_float(r.get("换手率")),
            ADJUST,
        ))
    return rows


def _sina_symbol(code):
    return ("sh" if code.startswith(("5", "6")) else "sz") + code


def _fetch_etf_hist_em(code, start_date, end_date):
    df = ak.fund_etf_hist_em(
        symbol=code,
        period="daily",
        start_date=start_date,
        end_date=end_date,
        adjust=ADJUST,
    )
    if df is None or getattr(df, "empty", False):
        return []
    return compact_hist_rows(code, df)


def _fetch_etf_hist_sina(code, start_date, end_date):
    df = ak.fund_etf_hist_sina(symbol=_sina_symbol(code))
    if df is None or getattr(df, "empty", False):
        return []
    rows = []
    for _, r in df.iterrows():
        date = str(r.get("date", ""))
        if not date:
            continue
        dnum = date.replace("-", "")
        if dnum < start_date or dnum > end_date:
            continue
        open_px = safe_float(r.get("open")) or 0.0
        close_px = safe_float(r.get("close")) or 0.0
        high = safe_float(r.get("high")) or 0.0
        low = safe_float(r.get("low")) or 0.0
        prev = safe_float(r.get("prevclose"))
        pct = (close_px / prev - 1) * 100 if prev and prev > 0 else None
        amp = (high / prev - low / prev) * 100 if prev and prev > 0 else None
        rows.append((
            code, date, open_px, close_px, high, low,
            safe_float(r.get("volume")) or 0.0,
            safe_float(r.get("amount")) or 0.0,
            amp, pct, None, None, "sina",
        ))
    return rows


def fetch_etf_hist(code, start_date, end_date, retries=3, source="auto"):
    """拉取 ETF 日线。

    auto/em: 东方财富支持 start/end, 适合日常真增量。
    sina: 接口只能下全历史再本地过滤, 仅适合 --full 或 EM 失败回退。
    auto 仅在 EM 请求异常时回退 Sina; 空结果不回退 (避免无意义全历史下载)。
    """
    last_err = None
    if source in ("auto", "em"):
        for i in range(max(1, retries)):
            try:
                return _fetch_etf_hist_em(code, start_date, end_date) or []
            except Exception as e:
                last_err = e
                time.sleep(0.8 * (i + 1))
        if source == "em":
            raise last_err
    if source == "sina" or (source == "auto" and last_err is not None):
        try:
            return _fetch_etf_hist_sina(code, start_date, end_date) or []
        except Exception as e:
            last_err = e
    if last_err:
        raise last_err
    return []


def _parse_ymd(date_str):
    """'YYYY-MM-DD' 或 'YYYYMMDD' -> date。"""
    s = (date_str or "").replace("-", "")[:8]
    return datetime.datetime.strptime(s, "%Y%m%d").date()


def next_day_ymd(date_str):
    """返回 date_str 次日的 YYYYMMDD (日历日, 接口会自行跳过非交易日)。"""
    d = _parse_ymd(date_str) + datetime.timedelta(days=1)
    return d.strftime("%Y%m%d")


def load_etf_last_dates(conn):
    """各 ETF 本地最新日期 (不限 adjust, 兼容历史 sina 行)。"""
    return dict(conn.execute(
        "SELECT code, MAX(date) FROM etf_daily GROUP BY code"
    ).fetchall())


def _write_etf_rows(conn, rows, lock=None):
    sql = """
        INSERT OR REPLACE INTO etf_daily
        (code,date,open,close,high,low,volume,amount,amplitude,pct_change,change_amount,turnover,adjust)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
    """
    if lock:
        with lock:
            conn.executemany(sql, rows)
            conn.commit()
    else:
        conn.executemany(sql, rows)
        conn.commit()


def update_etf_daily(conn, info_rows, full=False, limit=None, sleep_sec=DEFAULT_SLEEP_SEC,
                     codes=None, source="auto", workers=DEFAULT_WORKERS):
    """增量更新 ETF 日线。

    优化点:
      1. 已最新 (MAX(date)>=today) 直接跳过
      2. 起点用 last+1 日, 避免重复写最后一根
      3. 默认 auto/em 真日期区间; 不再默认 sina 全历史
      4. 有限并发 + 短 sleep
    """
    today = datetime.date.today().strftime("%Y%m%d")
    today_dash = datetime.date.today().strftime("%Y-%m-%d")
    if codes:
        wanted = {c.strip().zfill(6) for c in codes if c.strip()}
        selected = [r for r in info_rows if r["code"] in wanted]
        # 白名单里库外新代码也补上
        have = {r["code"] for r in selected}
        for c in wanted - have:
            selected.append({"code": c, "name": ""})
    else:
        selected = info_rows[:limit] if limit else list(info_rows)

    last_map = {} if full else load_etf_last_dates(conn)
    tasks = []
    skipped = 0
    for item in selected:
        code = item["code"]
        name = item.get("name", "") or ""
        if full:
            start = DEFAULT_START
        else:
            last = last_map.get(code)
            if last and last.replace("-", "")[:8] >= today:
                skipped += 1
                continue
            if last:
                start = next_day_ymd(last)
            else:
                start = DEFAULT_START
            if start > today:
                skipped += 1
                continue
        tasks.append((code, name, start))

    # sina 全历史极慢: 非 full 时提示并建议 auto
    if source == "sina" and not full and tasks:
        print("  注意: --source sina 每次下载全历史再过滤, 日常增量请用默认 auto/em")

    print(f"  待更新 {len(tasks)} 只, 已最新跳过 {skipped} 只, "
          f"workers={max(1, int(workers or 1))}, source={source}")

    total_rows = 0
    ok = 0
    fail = 0
    empty = 0
    lock = threading.Lock()
    t0 = time.time()
    workers = max(1, int(workers or 1))

    def work(code, name, start):
        # 单任务独立请求; 写库在主逻辑加锁
        rows = fetch_etf_hist(code, start, today, source=source)
        if sleep_sec:
            time.sleep(sleep_sec)
        return code, name, start, rows

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(work, c, n, s): (c, n, s) for c, n, s in tasks}
        for fut in as_completed(futs):
            done += 1
            code, name, start = futs[fut]
            try:
                code, name, start, rows = fut.result()
                if rows:
                    _write_etf_rows(conn, rows, lock=lock)
                    with lock:
                        total_rows += len(rows)
                        ok += 1
                else:
                    # 短区间空结果: 多为非交易日/停牌, 不算失败
                    try:
                        gap = (_parse_ymd(today) - _parse_ymd(start)).days
                    except Exception:
                        gap = 999
                    with lock:
                        if gap <= 14:
                            empty += 1
                        else:
                            fail += 1
                            print(f"  [{done}/{len(tasks)}] {code} {name} 无历史数据 "
                                  f"(start={start})")
            except Exception as e:
                with lock:
                    fail += 1
                print(f"  [{done}/{len(tasks)}] {code} {name} 失败: "
                      f"{type(e).__name__}: {e}")
            if done % 50 == 0 or done == len(tasks):
                elapsed = time.time() - t0
                speed = done / elapsed if elapsed > 0 else 0
                eta = (len(tasks) - done) / speed / 60 if speed > 0 else 0
                print(f"  进度 {done}/{len(tasks)} ok={ok} empty={empty} fail={fail} "
                      f"rows={total_rows} {speed:.1f}只/秒 剩余约{eta:.1f}分")

    return {
        "ok": ok,
        "fail": fail,
        "empty": empty,
        "skipped": skipped,
        "rows": total_rows,
        "elapsed_sec": round(time.time() - t0, 1),
        "source": source,
        "asof": today_dash,
    }


def show_status(conn):
    print("ETF 数据状态")
    for table in ["etf_info", "etf_daily"]:
        try:
            cnt = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            print(f"  {table}: {cnt:,}")
        except Exception:
            print(f"  {table}: 未创建")
    try:
        rows = conn.execute(
            "SELECT adjust, COUNT(DISTINCT code), MIN(date), MAX(date), COUNT(*) "
            "FROM etf_daily GROUP BY adjust ORDER BY adjust"
        ).fetchall()
        for adjust, n_code, d0, d1, cnt in rows:
            print(f"  ETF日线[{adjust}]: {n_code}只 {d0} ~ {d1} 共{cnt:,}行")
    except Exception:
        pass


def main():
    parser = argparse.ArgumentParser(description="ETF 数据更新")
    parser.add_argument("--list", action="store_true", help="仅更新 ETF 列表")
    parser.add_argument("--full", action="store_true", help="全量重拉历史")
    parser.add_argument("--limit", type=int, default=None, help="只更新前N只, 用于测试")
    parser.add_argument("--codes", default="", help="逗号分隔 ETF 代码白名单, 如 510300,159915")
    parser.add_argument("--source", choices=["auto", "em", "sina"], default="auto",
                        help="历史数据源: auto/em=东方财富日期区间(推荐日常); "
                             "sina=全历史(慢, 仅全量或回退)")
    parser.add_argument("--status", action="store_true", help="查看状态")
    parser.add_argument("--sleep", type=float, default=DEFAULT_SLEEP_SEC,
                        help=f"单只请求后间隔秒 (默认 {DEFAULT_SLEEP_SEC})")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS,
                        help=f"并发拉取线程数 (默认 {DEFAULT_WORKERS})")
    args = parser.parse_args()

    # check_same_thread=False: 线程池写库时共用连接 (外层有锁)
    conn = sqlite3.connect(DB_PATH, timeout=60, check_same_thread=False)
    try:
        ensure_tables(conn)
        if args.status:
            show_status(conn)
            return
        print("拉取 ETF 列表...")
        rows = load_etf_spot()
        save_etf_info(conn, rows)
        print(f"ETF 列表: {len(rows)} 只")
        if not args.list:
            codes = [x for x in args.codes.split(",") if x.strip()]
            stat = update_etf_daily(
                conn, rows, full=args.full, limit=args.limit,
                sleep_sec=args.sleep, codes=codes, source=args.source,
                workers=args.workers)
            print(f"ETF 日线更新完成: {stat}")
        show_status(conn)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
