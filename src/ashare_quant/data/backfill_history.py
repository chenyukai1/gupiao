# -*- coding: utf-8 -*-
"""
历史K线向前回填 (backfill_history.py)

用途: 库内已有 2015+ 数据时, 补全更早区间 (默认 2006-01-01 起)。
默认个股用 TickFlow 免费批量接口 (快); 指数用 baostock (与现网一致)。

用法:
  python -m ashare_quant backfill                     # 个股+指数 → 2006-01-01
  python -m ashare_quant backfill --from 2006-01-01
  python -m ashare_quant backfill --source baostock   # 慢但与早期全量口径一致
  python -m ashare_quant backfill --index-only
  python -m ashare_quant backfill --stocks-only
  python -m ashare_quant backfill --limit 50          # 试跑
"""

from __future__ import annotations

import argparse
import datetime
import os
import sys
import time
import sqlite3
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

from ashare_quant.config.paths import DB_PATH
DEFAULT_FROM = "2006-01-01"
ADJUST_FLAG = "2"
KLINE_FIELDS = "date,code,open,high,low,close,volume,amount,adjustflag,turn,pctChg"
INDEX_CODES = [
    ("sh.000300", "沪深300"),
    ("sh.000001", "上证指数"),
    ("sz.399006", "创业板指"),
]


def day_before(date_str: str) -> str:
    d = datetime.datetime.strptime(date_str, "%Y-%m-%d").date()
    return (d - datetime.timedelta(days=1)).isoformat()


def get_stock_mins(conn: sqlite3.Connection) -> List[Tuple[str, str, Optional[str]]]:
    """(code, min_date, name)"""
    rows = conn.execute("""
        SELECT k.code, MIN(k.date) AS mind, COALESCE(s.name, '')
        FROM kline_daily k
        LEFT JOIN stock_info s ON s.code = k.code
        GROUP BY k.code
        ORDER BY k.code
    """).fetchall()
    return [(r[0], r[1], r[2]) for r in rows]


def backfill_index_baostock(conn: sqlite3.Connection, from_date: str) -> int:
    import baostock as bs

    print(f"\n指数回填 (baostock): 起点 {from_date}")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS index_daily (
            code TEXT, date TEXT, open REAL, close REAL, high REAL, low REAL,
            volume REAL, amount REAL, pct_change REAL,
            PRIMARY KEY (code, date)
        )
    """)
    lg = bs.login()
    if lg.error_code != "0":
        print(f"  baostock 登录失败: {lg.error_msg}")
        return 0
    total = 0
    try:
        for code, name in INDEX_CODES:
            row = conn.execute(
                "SELECT MIN(date) FROM index_daily WHERE code=?", (code,)
            ).fetchone()
            first = row[0] if row and row[0] else None
            if first and first <= from_date:
                print(f"  {code} {name}: 已覆盖 ({first}~), 跳过")
                continue
            end = day_before(first) if first else datetime.date.today().isoformat()
            start = from_date
            if start > end:
                continue
            print(f"  {code} {name}: {start} ~ {end} ...", end=" ", flush=True)
            rs = bs.query_history_k_data_plus(
                code, "date,open,close,high,low,volume,amount,pctChg",
                start_date=start, end_date=end, frequency="d",
            )
            buf = []
            if rs.error_code == "0":
                while rs.next():
                    d, o, c, h, l, v, a, pct = rs.get_row_data()
                    try:
                        buf.append((
                            code, d,
                            float(o or 0), float(c or 0), float(h or 0), float(l or 0),
                            float(v or 0), float(a or 0),
                            float(pct) if pct not in ("", None) else 0.0,
                        ))
                    except ValueError:
                        continue
            if buf:
                conn.executemany(
                    "INSERT OR REPLACE INTO index_daily VALUES (?,?,?,?,?,?,?,?,?)",
                    buf,
                )
                conn.commit()
                total += len(buf)
            rng = conn.execute(
                "SELECT MIN(date), MAX(date), COUNT(*) FROM index_daily WHERE code=?",
                (code,),
            ).fetchone()
            print(f"+{len(buf)} → 库内 {rng[2]} ({rng[0]} ~ {rng[1]})")
    finally:
        bs.logout()
    return total


def backfill_stocks_tickflow(conn: sqlite3.Connection, from_date: str,
                             limit: Optional[int] = None) -> dict:
    from ashare_quant.data import tickflow as tf

    print(f"\n个股回填 (TickFlow 批量): 起点 {from_date}")
    items = get_stock_mins(conn)
    need = [(code, mind, name) for code, mind, name in items if mind and mind > from_date]
    if limit:
        need = need[:limit]
    if not need:
        print("  无需回填 (均已覆盖起点)")
        return {"ok": 0, "rows": 0, "sec": 0.0}

    # 统一拉到「最常见库首日的前一天」; 写库时再按各自 mind 截断
    # 绝大多数 mind=2015-01-05 → end=2015-01-04
    from collections import Counter
    mind_cnt = Counter(m for _, m, _ in need)
    common_mind, _ = mind_cnt.most_common(1)[0]
    end_date = day_before(common_mind)
    print(f"  待回填 {len(need)} 只, 批量区间 {from_date} ~ {end_date} "
          f"(常见库首 {common_mind})")

    mind_map = {code: mind for code, mind, _ in need}
    bs_codes = [code for code, _, _ in need]
    tf_map = {tf.bs_to_tf(c): c for c in bs_codes}
    tf_symbols = list(tf_map.keys())

    t0 = time.time()
    print("  连接 TickFlow ...")
    client = tf.TickFlowClient()
    fs_map = tf.load_float_shares(conn)

    def on_progress(done, total, sym, ok):
        if done % 200 == 0 or done == total:
            elapsed = time.time() - t0
            speed = done / elapsed if elapsed > 0 else 0
            eta = (total - done) / speed / 60 if speed > 0 else 0
            print(f"    进度 [{done}/{total}] {speed:.0f}只/秒 "
                  f"耗时{elapsed/60:.1f}分 剩余约{eta:.0f}分")

    data = client.fetch_many(
        tf_symbols, start_date=from_date, end_date=end_date,
        count=tf.MAX_COUNT, on_progress=on_progress,
    )

    total_rows = 0
    n_ok = 0
    buf = []
    for tf_sym, ck in data.items():
        bs_code = tf_map.get(tf_sym)
        if not bs_code or not ck:
            continue
        mind = mind_map.get(bs_code)
        rows = tf.compact_to_rows(
            bs_code, ck, adjust_flag=ADJUST_FLAG,
            float_shares=fs_map.get(bs_code),
        )
        # 只写入 mind 之前的日期, 避免覆盖已有段
        if mind:
            rows = [r for r in rows if r[1] < mind]
        if not rows:
            continue
        buf.extend(rows)
        n_ok += 1
        if len(buf) >= 8000:
            conn.executemany(
                """INSERT OR REPLACE INTO kline_daily
                   (code,date,open,close,high,low,volume,amount,adjust,turnover,pct_change)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                buf,
            )
            conn.commit()
            total_rows += len(buf)
            buf.clear()
    if buf:
        conn.executemany(
            """INSERT OR REPLACE INTO kline_daily
               (code,date,open,close,high,low,volume,amount,adjust,turnover,pct_change)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            buf,
        )
        conn.commit()
        total_rows += len(buf)

    # 库首不在 common 附近的少数票: 单独补 gap (mind 更晚时 end_date 可能偏早)
    late = [(c, m, n) for c, m, n in need if m > common_mind]
    extra_rows = 0
    if late:
        print(f"  补拉库首晚于 {common_mind} 的 {len(late)} 只 ...")
        for code, mind, name in late:
            start = from_date
            end = day_before(mind)
            if start > end:
                continue
            tf_sym = tf.bs_to_tf(code)
            ck = client.get_kline(tf_sym, start_date=start, end_date=end, count=tf.MAX_COUNT)
            if not ck:
                continue
            rows = tf.compact_to_rows(
                code, ck, adjust_flag=ADJUST_FLAG, float_shares=fs_map.get(code),
            )
            rows = [r for r in rows if r[1] < mind]
            if rows:
                conn.executemany(
                    """INSERT OR REPLACE INTO kline_daily
                       (code,date,open,close,high,low,volume,amount,adjust,turnover,pct_change)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    rows,
                )
                extra_rows += len(rows)
        conn.commit()
        total_rows += extra_rows
        print(f"  额外写入 {extra_rows:,} 条")

    return {"ok": n_ok, "rows": total_rows, "sec": time.time() - t0,
            "need": len(need), "got": len(data)}


def backfill_stocks_baostock(conn: sqlite3.Connection, from_date: str,
                             limit: Optional[int] = None) -> dict:
    import baostock as bs

    print(f"\n个股回填 (baostock 逐只): 起点 {from_date}")
    items = get_stock_mins(conn)
    need = [(c, m, n) for c, m, n in items if m and m > from_date]
    if limit:
        need = need[:limit]
    lg = bs.login()
    if lg.error_code != "0":
        print(f"  登录失败: {lg.error_msg}")
        return {"ok": 0, "rows": 0, "sec": 0}
    t0 = time.time()
    written = 0
    n_ok = 0
    try:
        for i, (code, mind, name) in enumerate(need, 1):
            end = day_before(mind)
            start = from_date
            if start > end:
                continue
            print(f"  [{i}/{len(need)}] {code} {name[:6]} {start}~{end} ...",
                  end=" ", flush=True)
            rs = bs.query_history_k_data_plus(
                code, KLINE_FIELDS,
                start_date=start, end_date=end, frequency="d", adjustflag="2",
            )
            rows = []
            if rs.error_code == "0":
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
            if rows:
                conn.executemany(
                    """INSERT OR REPLACE INTO kline_daily
                       (code,date,open,close,high,low,volume,amount,adjust,turnover,pct_change)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    rows,
                )
                written += len(rows)
                n_ok += 1
                print(f"+{len(rows)}")
            else:
                print("无")
            if n_ok % 30 == 0:
                conn.commit()
        conn.commit()
    finally:
        bs.logout()
    return {"ok": n_ok, "rows": written, "sec": time.time() - t0, "need": len(need)}


def main():
    parser = argparse.ArgumentParser(description="A股历史K线向前回填到2006")
    parser.add_argument("--from", dest="from_date", default=DEFAULT_FROM)
    parser.add_argument("--source", choices=("tickflow", "baostock"), default="tickflow")
    parser.add_argument("--index-only", action="store_true")
    parser.add_argument("--stocks-only", action="store_true")
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()
    from_date = args.from_date

    print("A股历史向前回填")
    print(f"  数据库: {DB_PATH}")
    print(f"  起点:   {from_date}")
    print(f"  个股源: {args.source}")
    print(f"  时间:   {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    conn = sqlite3.connect(DB_PATH, timeout=300)
    conn.execute("PRAGMA journal_mode=WAL")
    before = conn.execute(
        "SELECT MIN(date), MAX(date), COUNT(*) FROM kline_daily"
    ).fetchone()
    print(f"  回填前: {before[0]} ~ {before[1]}, {before[2]:,} 条")

    try:
        if not args.stocks_only:
            backfill_index_baostock(conn, from_date)
        if not args.index_only:
            if args.source == "tickflow":
                stats = backfill_stocks_tickflow(conn, from_date, limit=args.limit)
            else:
                stats = backfill_stocks_baostock(conn, from_date, limit=args.limit)
            print(
                f"\n个股完成: 成功 {stats.get('ok')} / 待处理 {stats.get('need', '?')} | "
                f"写入 {stats.get('rows', 0):,} 条 | 耗时 {stats.get('sec', 0)/60:.1f} 分"
            )
    finally:
        after = conn.execute(
            "SELECT MIN(date), MAX(date), COUNT(*) FROM kline_daily"
        ).fetchone()
        print(f"\n回填后 K线: {after[0]} ~ {after[1]}, {after[2]:,} 条")
        try:
            idx = conn.execute(
                "SELECT MIN(date), MAX(date), COUNT(*) FROM index_daily"
            ).fetchone()
            print(f"指数: {idx[0]} ~ {idx[1]}, {idx[2]:,} 条")
        except Exception:
            pass
        print(f"库大小: {os.path.getsize(DB_PATH)/1024/1024:.0f} MB")
        conn.close()
    print("完成")


if __name__ == "__main__":
    main()
