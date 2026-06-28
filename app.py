"""
A股多策略选股系统 - Web UI
基于 Flask 的交互式股票筛选平台

启动: python app.py
访问: http://localhost:5000
"""

import sqlite3
import os
import sys
import json
import threading
import time
import datetime

import baostock as bs
from flask import Flask, render_template, jsonify, request, send_file

# 确保能 import 本地模块
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import techlib
import multi_strategy as ms

app = Flask(__name__)

# ── 全局状态 ──
cache = {
    "status": "loading",     # loading / ready / error
    "strategies": [],        # 策略摘要列表
    "results": {},           # {strategy_id: [stock_dicts]}
    "indicators": {},        # 全部指标
    "name_map": {},
    "ind_map": {},
    "scores": {},
    "hit_map": {},
    "max_date": "",
    "stats": {},
    "error": "",
}

# ── 数据库更新状态 ──
update_state = {
    "running": False,
    "stage": "",          # 当前阶段
    "progress": 0,        # 当前进度 (0-100)
    "current": 0,         # 当前处理数量
    "total": 0,           # 总数
    "rows_written": 0,    # 已写入行数
    "message": "",        # 状态消息
    "log": [],            # 日志列表
}


def code_to_fund(code):
    return code.split(".", 1)[1] if "." in code else code


def screen_data():
    """加载数据 + 运行13策略筛选 (后台线程)"""
    try:
        t0 = time.time()
        conn = sqlite3.connect(ms.DB_PATH, timeout=10)

        # 最新K线日期
        max_date = conn.execute("SELECT MAX(date) FROM kline_daily").fetchone()[0]
        cache["max_date"] = max_date

        # Phase 1: 数据加载
        kline_data = ms.load_kline_data(conn)
        name_map, ind_map, st_set = ms.load_stock_info(conn)
        fund_map = ms.load_fundamentals(conn)
        conn.close()

        cache["name_map"] = name_map
        cache["ind_map"] = ind_map

        # Phase 2: 指标预计算
        indicators = ms.compute_all_indicators(kline_data, fund_map, st_set, name_map)
        cache["indicators"] = indicators

        # Phase 3: 策略筛选
        STRATEGIES = [
            ("01", "均线多头排列", "A-趋势", "MA5>MA10>MA20>MA60, 价格>MA5", ms.strategy_01_ma_bull),
            ("02", "MACD金叉趋势", "A-趋势", "DIF上穿DEA + 价格>MA60", ms.strategy_02_macd_golden),
            ("03", "布林带突破中轨", "A-趋势", "前日close<前日中轨, 当日close>当日中轨", ms.strategy_03_boll_mid_breakout),
            ("04", "RSI超卖反弹", "B-回归", "RSI(14)<30 + 收阳线", ms.strategy_04_rsi_oversold),
            ("05", "布林下轨反弹", "B-回归", "low<=下轨, close>下轨, 收阳", ms.strategy_05_boll_lower_rebound),
            ("06", "乖离率超卖", "B-回归", "BIAS(20)<-10%", ms.strategy_06_bias_oversold),
            ("07", "放量突破", "C-量价", "量>5日均量×2 + 创20日新高", ms.strategy_07_volume_breakout),
            ("08", "缩量回调", "C-量价", "回踩MA20(±2%) + 缩量比<0.6", ms.strategy_08_volume_shrink),
            ("09", "格雷厄姆价值", "D-基本面", "PE<15, PB<1.5, 净利润>0", ms.strategy_09_graham),
            ("10", "PEG成长", "D-基本面", "PEG<1, PE<50, 利润正增长", ms.strategy_10_peg),
            ("11", "高质量", "D-基本面", "ROE>15%, 毛利率>30%, 盈利", ms.strategy_11_quality),
            ("12", "动量+质量", "E-多因子", "60日涨幅Top50 + ROE>10%", ms.strategy_12_momentum_quality),
            ("13", "低波动+高ROE", "E-多因子", "60日波动率最低Top50 + ROE>10%", ms.strategy_13_low_vol_quality),
        ]

        all_results = []
        results_map = {}
        for sid, sname, scat, sdesc, sfunc in STRATEGIES:
            stocks = sfunc(indicators, name_map, ind_map)
            result = {
                "id": f"#{sid}", "name": sname, "category": scat,
                "desc": sdesc, "stocks": stocks, "count": len(stocks)
            }
            all_results.append(result)
            results_map[f"#{sid}"] = stocks

        # Phase 4: 评分
        scores, hit_map = ms.compute_scores(all_results, indicators)
        cache["scores"] = scores
        cache["hit_map"] = {k: v for k, v in hit_map.items()}

        cache["strategies"] = [
            {"id": r["id"], "name": r["name"], "category": r["category"],
             "desc": r["desc"], "count": r["count"]}
            for r in all_results
        ]
        cache["results"] = results_map
        cache["stats"] = {
            "total_stocks": len(indicators),
            "st_count": len(st_set),
            "multi_2": sum(1 for h in hit_map.values() if len(h) >= 2),
            "multi_3": sum(1 for h in hit_map.values() if len(h) >= 3),
            "elapsed": round(time.time() - t0, 1),
        }
        cache["status"] = "ready"
        print(f"\n  筛选完成! {len(indicators)} 只股票, {time.time()-t0:.1f}秒")

    except Exception as e:
        cache["status"] = "error"
        cache["error"] = str(e)
        import traceback
        traceback.print_exc()


# ── Flask Routes ──

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/status")
def api_status():
    return jsonify({
        "status": cache["status"],
        "max_date": cache["max_date"],
        "stats": cache.get("stats", {}),
        "strategies": cache.get("strategies", []),
        "error": cache.get("error", ""),
    })


@app.route("/api/strategy/<sid>")
def api_strategy(sid):
    stocks = cache.get("results", {}).get(sid, [])
    # 支持搜索过滤
    q = request.args.get("q", "").lower()
    sort_by = request.args.get("sort", "")
    sort_dir = request.args.get("dir", "desc")
    if q:
        stocks = [s for s in stocks
                  if q in s.get("代码", "").lower()
                  or q in s.get("名称", "").lower()
                  or q in s.get("行业", "").lower()]
    # 排序
    if sort_by:
        def sort_key(x):
            v = x.get(sort_by)
            if v is None:
                return -999999 if sort_dir == "desc" else 999999
            return v
        stocks = sorted(stocks, key=sort_key, reverse=(sort_dir == "desc"))
    return jsonify({"stocks": stocks, "count": len(stocks)})


@app.route("/api/stock/<code>")
def api_stock(code):
    ind = cache.get("indicators", {}).get(code)
    if not ind:
        return jsonify({"error": "未找到"}), 404
    hits = cache.get("hit_map", {}).get(code, [])
    score = cache.get("scores", {}).get(code, 0)
    # 构建完整信息
    info = {
        "code": code,
        "name": cache["name_map"].get(code, ""),
        "industry": cache["ind_map"].get(code, ""),
        "score": score,
        "strategies_hit": hits,
    }
    # 技术指标
    for k in ["price", "change_pct", "ma5", "ma10", "ma20", "ma60",
              "rsi14", "bias20", "momentum_60d", "volatility_60d",
              "pe", "pb", "roe", "gm", "ni", "np_yoy", "eps", "bps",
              "dif", "dea", "macd_hist", "boll_upper", "boll_mid", "boll_lower"]:
        v = ind.get(k)
        if v is not None:
            info[k] = round(v, 4) if isinstance(v, float) else v
    return jsonify(info)


@app.route("/api/cross")
def api_cross():
    """多策略交叉: 命中>=N个策略的股票"""
    min_hits = request.args.get("min", 3, type=int)
    hit_map = cache.get("hit_map", {})
    name_map = cache.get("name_map", {})
    scores = cache.get("scores", {})
    results = []
    for code, hits in hit_map.items():
        if len(hits) >= min_hits:
            ind = cache.get("indicators", {}).get(code, {})
            results.append({
                "代码": code,
                "名称": name_map.get(code, ""),
                "行业": cache.get("ind_map", {}).get(code, ""),
                "现价": ind.get("price"),
                "涨跌%": ind.get("change_pct"),
                "命中数": len(hits),
                "命中策略": ",".join(hits),
                "综合评分": scores.get(code, 0),
                "PE": ind.get("pe"),
                "ROE%": ind.get("roe"),
            })
    results.sort(key=lambda x: (-x["命中数"], -x["综合评分"]))
    return jsonify({"stocks": results, "count": len(results)})


@app.route("/api/export")
def api_export():
    """导出Excel"""
    try:
        # 使用 multi_strategy 的 write_excel 函数
        all_results = []
        for sr in cache["strategies"]:
            stocks = cache["results"].get(sr["id"], [])
            all_results.append({
                "id": sr["id"], "name": sr["name"],
                "category": sr["category"], "desc": sr["desc"],
                "stocks": stocks, "count": sr["count"]
            })
        out_path = os.path.join(os.path.dirname(__file__), "多策略选股报告.xlsx")
        ms.write_excel(all_results, cache["scores"], cache["hit_map"],
                       cache["indicators"], cache["name_map"], cache["ind_map"])
        return send_file(out_path, as_attachment=True,
                         download_name=f"多策略选股报告_{cache['max_date']}.xlsx")
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/rescan")
def api_rescan():
    """重新扫描"""
    if cache["status"] == "loading":
        return jsonify({"error": "正在扫描中"})
    cache["status"] = "loading"
    threading.Thread(target=screen_data, daemon=True).start()
    return jsonify({"ok": True})


@app.route("/api/search")
def api_search():
    """搜索股票"""
    q = request.args.get("q", "").lower()
    if not q or len(q) < 1:
        return jsonify({"results": []})
    name_map = cache.get("name_map", {})
    ind_map = cache.get("ind_map", {})
    results = []
    for code, name in name_map.items():
        if q in code.lower() or q in name.lower():
            ind = cache.get("indicators", {}).get(code, {})
            hits = cache.get("hit_map", {}).get(code, [])
            results.append({
                "code": code, "name": name,
                "industry": ind_map.get(code, ""),
                "price": ind.get("price"),
                "change_pct": ind.get("change_pct"),
                "hits": len(hits),
                "score": cache.get("scores", {}).get(code, 0),
            })
        if len(results) >= 20:
            break
    return jsonify({"results": results})


# ═══════════════════════════════════════════════
#  数据库更新 (K线行情)
# ═══════════════════════════════════════════════

KLINE_FIELDS = "date,code,open,high,low,close,volume,amount,adjustflag,turn,pctChg"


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
        conn = sqlite3.connect(ms.DB_PATH, timeout=30)
        max_date = conn.execute("SELECT MAX(date) FROM kline_daily").fetchone()[0]
        today = datetime.date.today().strftime("%Y-%m-%d")

        if max_date == today:
            log(f"K线已是最新 ({max_date})，无需更新")
            us["running"] = False
            us["stage"] = "done"
            us["progress"] = 100
            conn.close()
            return

        log(f"本地最新: {max_date}，更新到: {today}")
        us["stage"] = "connecting"

        # 登录 baostock
        lg = bs.login()
        if lg.error_code != '0':
            log(f"baostock 登录失败: {lg.error_msg}")
            us["running"] = False
            us["stage"] = "error"
            conn.close()
            return

        # 获取股票列表
        us["stage"] = "fetching_list"
        log("获取股票列表...")
        rs = bs.query_stock_basic()
        all_codes = []
        while rs.next():
            row = rs.get_row_data()
            code, name, ipo_date, out_date, stock_type, status = row
            if status == "1" and stock_type == "1":
                all_codes.append((code, name, ipo_date))

        us["total"] = len(all_codes)
        log(f"共 {len(all_codes)} 只A股")

        # 检测新股
        existing = {r[0] for r in conn.execute("SELECT DISTINCT code FROM kline_daily").fetchall()}
        new_stocks = [(c, n, d) for c, n, d in all_codes if c not in existing]
        if new_stocks:
            log(f"发现 {len(new_stocks)} 只新股")

        # 拉取增量数据
        us["stage"] = "updating"
        log(f"开始拉取增量K线 ({max_date} → {today})...")
        total_rows = 0
        batch_rows = []
        new_set = {n[0] for n in new_stocks}
        t0 = time.time()

        for i, (code, name, ipo) in enumerate(all_codes, 1):
            us["current"] = i
            us["progress"] = int(i / len(all_codes) * 100)

            sd = ipo if code in new_set else max_date
            try:
                rs = bs.query_history_k_data_plus(
                    code, KLINE_FIELDS,
                    start_date=sd, end_date=today,
                    frequency="d", adjustflag="2",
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

            # 每500只批量提交
            if i % 500 == 0 and batch_rows:
                conn.executemany("""
                    INSERT OR REPLACE INTO kline_daily
                    (code,date,open,close,high,low,volume,amount,adjust,turnover,pct_change)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """, batch_rows)
                conn.commit()
                total_rows += len(batch_rows)
                us["rows_written"] = total_rows
                batch_rows = []

            # 每1000只记日志
            if i % 1000 == 0:
                elapsed = time.time() - t0
                speed = i / elapsed if elapsed > 0 else 0
                eta = (len(all_codes) - i) / speed / 60 if speed > 0 else 0
                log(f"[{i}/{len(all_codes)}] {speed:.0f}只/秒, "
                    f"已写入 {total_rows + len(batch_rows):,} 条, "
                    f"剩余 {eta:.0f}分钟")

            time.sleep(0.1)

        # 最后一批
        if batch_rows:
            conn.executemany("""
                INSERT OR REPLACE INTO kline_daily
                (code,date,open,close,high,low,volume,amount,adjust,turnover,pct_change)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """, batch_rows)
            conn.commit()
            total_rows += len(batch_rows)
            us["rows_written"] = total_rows

        # 更新 stock_info
        us["stage"] = "finishing"
        log("更新股票基础信息...")
        for code, name, ipo in all_codes:
            market = "sh" if code.startswith("sh.") else "sz"
            conn.execute("""
                INSERT OR REPLACE INTO stock_info (code, name, market, ipo_date, updated_at)
                VALUES (?, ?, ?, ?, ?)
            """, (code, name, market, ipo, datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        conn.commit()
        conn.close()

        bs.logout()

        elapsed = time.time() - t0
        log(f"K线更新完成! 耗时 {elapsed/60:.1f}分钟, 写入 {total_rows:,} 条")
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


@app.route("/api/update")
def api_update():
    """触发K线更新"""
    if update_state["running"]:
        return jsonify({"error": "正在更新中"}), 400
    if cache["status"] == "loading":
        return jsonify({"error": "正在扫描中，请稍后再试"}), 400
    update_state["running"] = True
    update_state["stage"] = "starting"
    update_state["progress"] = 0
    update_state["current"] = 0
    update_state["total"] = 0
    update_state["rows_written"] = 0
    update_state["log"] = []
    threading.Thread(target=run_kline_update, daemon=True).start()
    return jsonify({"ok": True})


@app.route("/api/update_status")
def api_update_status():
    """查询更新进度"""
    return jsonify({
        "running": update_state["running"],
        "stage": update_state["stage"],
        "progress": update_state["progress"],
        "current": update_state["current"],
        "total": update_state["total"],
        "rows_written": update_state["rows_written"],
        "message": update_state["message"],
        "log": update_state["log"][-20:],  # 最近20条日志
    })


# ── 启动 ──

if __name__ == "__main__":
    print("=" * 60)
    print("  A股多策略选股系统 - Web UI")
    print("=" * 60)
    print(f"  数据库: {ms.DB_PATH}")
    print("  正在后台加载数据, 请稍候...")
    print()
    print("  打开浏览器访问: http://localhost:5000")
    print("=" * 60)

    threading.Thread(target=screen_data, daemon=True).start()
    app.run(host="0.0.0.0", port=5000, debug=False)
