"""行情更新与 APScheduler 编排。"""

import datetime
import sqlite3
import sys
import time

from ashare_quant.config.paths import DB_PATH, PROJECT_ROOT
from ashare_quant.data import tickflow as tf
from ashare_quant.data.update_db import (
    incremental_bar_count,
    load_per_code_last_dates,
    mode_last_date,
)
from ashare_quant.web.services.screening import screen_data
from ashare_quant.web.state import cache, update_state

scheduler = None
AUTO_UPDATE_ENABLED = True


def run_kline_update():
    """后台执行 K线增量更新 (带进度跟踪)"""
    us = update_state
    us["running"] = True
    us["log"] = []

    def log(msg):
        us["log"].append(msg)
        us["message"] = msg
        print(f"  [WebUI] {msg}")

    try:
        conn = sqlite3.connect(DB_PATH, timeout=30)
        today = datetime.date.today().strftime("%Y-%m-%d")
        us["stage"] = "fetching_list"
        log("统计各股最新交易日...")
        last_map = load_per_code_last_dates(conn)
        mode_date, ranked = mode_last_date(last_map)
        if mode_date:
            top = ", ".join(f"{d}×{n}" for d, n in ranked[:3])
            log(f"各股最新日众数: {mode_date} (Top: {top})")
        else:
            log("库内尚无K线")

        log("读取库内股票列表...")
        all_codes = [
            (r[0], r[1], r[2])
            for r in conn.execute("SELECT code, name, ipo_date FROM stock_info").fetchall()
        ]

        us["total"] = len(all_codes)
        log(f"共 {len(all_codes)} 只A股, 更新到 {today}")

        existing = set(last_map) if last_map else set()
        new_codes = [c for c, n, d in all_codes if c not in existing]
        old_codes = [c for c, n, d in all_codes if c in existing]
        need_codes = [c for c in old_codes if last_map.get(c, "") < today]
        if mode_date and mode_date < today:
            current_codes = [c for c in need_codes if last_map.get(c, "") >= mode_date]
            lagging_codes = [c for c in need_codes if last_map.get(c, "") < mode_date]
            anchor = mode_date
        elif mode_date == today:
            current_codes = []
            lagging_codes = list(need_codes)
            anchor = mode_date
        else:
            current_codes = need_codes
            lagging_codes = []
            anchor = mode_date or today

        log(f"已最新跳过 {len(old_codes) - len(need_codes)} / 常规增量 {len(current_codes)} / "
            f"落后补齐 {len(lagging_codes)} / 新股 {len(new_codes)}")
        if not current_codes and not lagging_codes and not new_codes:
            log(f"K线已是最新 ({today})，无需更新")
            us["running"] = False
            us["stage"] = "done"
            us["progress"] = 100
            conn.close()
            return

        try:
            client = tf.TickFlowClient()
        except Exception as e:
            log(f"TickFlow 初始化失败: {e}")
            us["running"] = False
            us["stage"] = "error"
            conn.close()
            return

        us["stage"] = "updating"
        log(f"开始批量拉取K线 (每批{tf.BATCH_SIZE}只, 免费服务)...")
        total_rows = 0
        total_stocks = [0]
        t0 = time.time()
        fs_map = tf.load_float_shares(conn)
        # 进度按「待拉股票」计数
        progress_total = max(1, len(current_codes) + len(lagging_codes) + len(new_codes))
        progress_done = [0]

        def fetch_group(bs_codes, start_date, count, label):
            nonlocal total_rows
            if not bs_codes:
                return
            tf_map = {tf.bs_to_tf(c): c for c in bs_codes}
            tf_symbols = list(tf_map.keys())
            n = len(tf_symbols)
            log(f"{label}: {n} 只 (起点={start_date or '上市起'}, count≤{count})")

            def on_progress(done, total, sym, ok):
                us["current"] = progress_done[0] + done
                us["progress"] = int((progress_done[0] + done) / progress_total * 100)
                if done % 100 == 0 or done == total:
                    elapsed = time.time() - t0
                    speed = (progress_done[0] + done) / elapsed if elapsed > 0 else 0
                    eta = (progress_total - progress_done[0] - done) / speed / 60 if speed > 0 else 0
                    log(f"拉取进度 [{progress_done[0] + done}/{progress_total}] "
                        f"{speed:.0f}只/秒, 已写入 {total_rows:,} 条, 剩余约 {eta:.0f}分钟")

            data = client.fetch_many(
                tf_symbols, start_date=start_date, end_date=today,
                count=count, on_progress=on_progress,
            )
            progress_done[0] += n

            buf = []
            for tf_sym, ck in data.items():
                bs_code = tf_map.get(tf_sym)
                if not bs_code or not ck:
                    continue
                rows = tf.compact_to_rows(bs_code, ck, adjust_flag="2",
                                          float_shares=fs_map.get(bs_code))
                if rows:
                    buf.extend(rows)
                    total_stocks[0] += 1
                if len(buf) >= 5000:
                    conn.executemany("""
                        INSERT OR REPLACE INTO kline_daily
                        (code,date,open,close,high,low,volume,amount,adjust,turnover,pct_change)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    """, buf)
                    conn.commit()
                    total_rows += len(buf)
                    us["rows_written"] = total_rows
                    buf.clear()
            if buf:
                conn.executemany("""
                    INSERT OR REPLACE INTO kline_daily
                    (code,date,open,close,high,low,volume,amount,adjust,turnover,pct_change)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """, buf)
                conn.commit()
                total_rows += len(buf)
                us["rows_written"] = total_rows

        if current_codes:
            fetch_group(
                current_codes, anchor, incremental_bar_count(anchor, today), "增量更新(常规)")
        if lagging_codes:
            lag_start = min(last_map[c] for c in lagging_codes)
            fetch_group(
                lagging_codes, lag_start, incremental_bar_count(lag_start, today),
                "增量更新(落后补齐)")
        fetch_group(new_codes, None, tf.MAX_COUNT, "补全历史(新股)")

        conn.close()
        elapsed = time.time() - t0
        log(f"K线更新完成! 耗时 {elapsed/60:.1f}分钟, 写入 {total_rows:,} 条, 涉及 {total_stocks[0]} 只")
        us["stage"] = "done"
        us["progress"] = 100

        # 自动重新扫描
        log("数据已更新，自动重新扫描策略...")
        cache["status"] = "loading"
        screen_data()
        log("策略扫描完成，可以使用最新数据了")

    except Exception as e:
        log(f"更新失败: {e}")
        us["stage"] = "error"
        import traceback
        traceback.print_exc()
    finally:
        us["running"] = False


def setup_scheduler():
    """启动 APScheduler: 工作日自动更新K线 (默认 15:10 CST, 可用环境变量覆盖)。"""
    global scheduler
    if not AUTO_UPDATE_ENABLED:
        return
    try:
        import os
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.cron import CronTrigger

        hour = int(os.environ.get("ASHARE_QUANT_UPDATE_HOUR", "15"))
        minute = int(os.environ.get("ASHARE_QUANT_UPDATE_MINUTE", "10"))
        scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
        # 周一到周五定时拉收盘/最新日线
        scheduler.add_job(
            _scheduled_update,
            CronTrigger(day_of_week="mon-fri", hour=hour, minute=minute),
            id="auto_update",
            replace_existing=True,
        )
        # 每月第一个周六 09:00 自动参数再校准 (报告落 reports/, 不自动改参数)
        scheduler.add_job(
            _scheduled_recalibrate,
            CronTrigger(day="1-7", day_of_week="sat", hour=9, minute=0),
            id="monthly_recalibrate",
            replace_existing=True,
        )
        scheduler.start()
        print(
            f"  自动更新调度器已启动 (工作日 {hour:02d}:{minute:02d} CST"
            " + 每月首个周六 09:00 参数再校准)"
        )
    except Exception as e:
        print(f"  调度器启动失败: {e}")


def _scheduled_recalibrate():
    """定时任务: 每月自动跑参数再校准, 报告写入 reports/ (仅提示, 不改参数)"""
    import subprocess
    print(f"\n[定时任务 {datetime.datetime.now()}] 参数再校准 (后台进程)...")
    try:
        subprocess.Popen(
            [sys.executable, "-m", "ashare_quant", "p5-backtest", "--recalibrate"],
            cwd=PROJECT_ROOT)
    except Exception as e:
        print(f"  再校准启动失败: {e}")


def _scheduled_update():
    """定时任务: 触发K线更新 + 重新扫描"""
    print(f"\n[定时任务 {datetime.datetime.now()}] 自动更新K线...")
    if update_state["running"]:
        print("  已有更新在跑, 跳过")
        return
    update_state["running"] = True
    update_state["stage"] = "starting"
    update_state["progress"] = 0
    update_state["log"] = []
    run_kline_update()
