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
import personal_strategy_backtest as psb
import strategy_p5 as p5
import tickflow_fetch as tf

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
    # P4 历史上榜统计 (后台预算)
    "p4_history": None,          # {"dates":[...], "picks":{date:set(codes)}, "score":{date:{code:score}}, "meta":{code:{name,industry}}}
    "p4_history_status": "idle", # idle / loading / ready / error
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

# ── 自动更新调度器 ──
scheduler = None
AUTO_UPDATE_ENABLED = True   # 工作日15:30自动更新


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

        cache["name_map"] = name_map
        cache["ind_map"] = ind_map

        # Phase 2: 指标 (优先读预计算表, 没有才重算并落盘)
        indicators = ms.load_indicators_from_db(conn, max_date)
        if indicators is None:
            print("  预计算表无数据, 重新计算指标...")
            indicators = ms.compute_all_indicators(kline_data, fund_map, st_set, name_map)
            ms.save_indicators_to_db(conn, indicators, max_date)
        cache["indicators"] = indicators
        conn.close()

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
            ("11", "高质量", "D-基本面", "ROE>15%, 毛利率>30%, 盈利+现金流排雷", ms.strategy_11_quality),
            ("12", "动量+质量", "E-多因子", "60日涨幅Top50 + ROE>10% + 量能确认", ms.strategy_12_momentum_quality),
            ("13", "低波动+高ROE", "E-多因子", "60日波动率最低Top50 + ROE>10%", ms.strategy_13_low_vol_quality),
            ("P4", "进攻成长动量", "F-个人", "成长+动量+相对强度为主, 质量/估值/风险控制辅助(单行业Top10最多2只)", psb.personal_p4_balanced_three_factor),
            ("P5", "组合动量(买卖点)", "F-个人", "P4因子选股 × 买点确认(站上MA20+不追板) × 卖点(止损-12%/浮盈15%后回撤15%/跌破MA20 8%/调出前30名)", p5.p5_scan),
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

        # 后台预算 P4 历史上榜统计 (不阻塞主流程)
        threading.Thread(target=compute_p4_history, daemon=True).start()

        # 影子盘步进 (P5 全自动模拟账户, 不阻塞主流程)
        threading.Thread(target=run_shadow_step, daemon=True).start()

    except Exception as e:
        cache["status"] = "error"
        cache["error"] = str(e)
        import traceback
        traceback.print_exc()


def run_shadow_step():
    """数据/策略更新后步进 P5 影子盘"""
    try:
        import shadow_portfolio as sp
        conn = sqlite3.connect(ms.DB_PATH, timeout=30)
        try:
            r = sp.shadow_step(conn, cache.get("indicators", {}),
                               cache.get("name_map", {}), cache.get("ind_map", {}),
                               cache.get("max_date", ""))
            if r.get("processed"):
                print(f"  [影子盘] 处理 {r['processed']} 个交易日 (至 {r['last']}, "
                      f"成交 {r.get('trades', 0)} 笔)")
        finally:
            conn.close()
    except Exception as e:
        print(f"  [影子盘] 步进失败: {e}")


# ── P4 历史上榜统计 (后台预算 + 缓存) ──

P4_HISTORY_DAYS = 100      # 预算最近 N 个交易日
P4_TOP_N = 10              # 每日取 P4 前 N (与回测持仓一致)


def compute_p4_history():
    """后台预算最近 P4_HISTORY_DAYS 个交易日的 P4 前10 上榜情况, 缓存供 /api/p4_streak 查询"""
    import backtest as bt
    if cache.get("p4_history_status") == "loading":
        return
    cache["p4_history_status"] = "loading"
    try:
        t0 = time.time()
        conn = sqlite3.connect(ms.DB_PATH, timeout=30)
        # 用众数最新交易日作为结束日, 往前推足够多交易日
        end_date = conn.execute(
            "SELECT date FROM kline_daily GROUP BY date ORDER BY COUNT(*) DESC, date DESC LIMIT 1"
        ).fetchone()[0]
        # 取回测期起点: 结束日往前约 P4_HISTORY_DAYS*1.6 个自然日足够覆盖交易日
        all_dates = [r[0] for r in conn.execute(
            "SELECT DISTINCT date FROM kline_daily WHERE date <= ? ORDER BY date DESC LIMIT ?",
            (end_date, P4_HISTORY_DAYS)
        ).fetchall()]
        conn.close()
        if not all_dates:
            cache["p4_history_status"] = "error"
            return
        window_dates = sorted(all_dates)          # 升序
        start_date = window_dates[0]
        warmup_start = f"{int(start_date[:4]) - 1}-07-01"
        print(f"  [P4统计] 预算 {start_date} ~ {end_date} ({len(window_dates)}个交易日)...")

        dl = bt.DataLoader(ms.DB_PATH, start_date, end_date, warmup_start)
        dl.load()
        ie = bt.IndicatorEngine(dl)
        ie.precompute_all()

        picks = {}      # date -> set(codes)
        score = {}      # date -> {code: score}
        meta = {}       # code -> {name, industry}
        for d in window_dates:
            inds = ie.get_indicators(d)
            rows = psb.personal_p4_balanced_three_factor(inds, dl.name_map, dl.ind_map, top_n=P4_TOP_N)
            picks[d] = set(r["代码"] for r in rows)
            score[d] = {r["代码"]: r.get("score") for r in rows}
            for r in rows:
                c = r["代码"]
                if c not in meta:
                    meta[c] = {"name": r.get("名称", ""), "industry": dl.ind_map.get(c, "")}

        cache["p4_history"] = {
            "dates": window_dates, "picks": picks, "score": score, "meta": meta,
        }
        cache["p4_history_status"] = "ready"
        # 释放大对象
        del dl, ie
        print(f"  [P4统计] 完成, {len(window_dates)}日, 耗时 {time.time()-t0:.0f}s")
    except Exception as e:
        cache["p4_history_status"] = "error"
        print(f"  [P4统计] 失败: {e}")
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
    # 补充命中数和评分 (供表格显示和排序)
    hit_map = cache.get("hit_map", {})
    scores = cache.get("scores", {})
    for s in stocks:
        code = s.get("代码", "")
        s["命中数"] = len(hit_map.get(code, []))
        s["评分"] = scores.get(code, 0)
    return jsonify({"stocks": stocks, "count": len(stocks)})


@app.route("/api/p4_streak")
def api_p4_streak():
    """P4 历史上榜统计: 指定窗口(天)内每只股票的上榜次数/连续在榜天数

    参数: days = 5 / 10 / 30 / 100
    """
    status = cache.get("p4_history_status", "idle")
    hist = cache.get("p4_history")
    if status != "ready" or not hist:
        return jsonify({"status": status, "stocks": [], "count": 0})

    days = request.args.get("days", 10, type=int)
    days = max(1, min(days, len(hist["dates"])))
    window = hist["dates"][-days:]          # 最近 days 个交易日 (升序)
    latest = window[-1]
    picks = hist["picks"]
    score = hist["score"]
    meta = hist["meta"]
    ind_now = cache.get("indicators", {})   # 当前最新指标 (现价/涨跌)

    # 聚合
    agg = {}
    for d in window:
        for code in picks.get(d, ()):  # set
            agg.setdefault(code, []).append(d)

    def tail_streak(dates_hit):
        """截至最新日的连续在榜天数"""
        hitset = set(dates_hit)
        streak = 0
        for d in reversed(window):
            if d in hitset:
                streak += 1
            else:
                break
        return streak

    stocks = []
    for code, hits in agg.items():
        m = meta.get(code, {})
        ind = ind_now.get(code, {})
        stocks.append({
            "代码": code,
            "名称": m.get("name", ""),
            "行业": m.get("industry", ""),
            "现价": ind.get("price"),
            "涨跌%": ind.get("change_pct"),
            "上榜次数": len(hits),
            "连续在榜": tail_streak(hits),
            "最新score": score.get(latest, {}).get(code),
        })
    # 默认按 上榜次数 desc, 其次 连续在榜 desc
    stocks.sort(key=lambda x: (x["上榜次数"], x["连续在榜"]), reverse=True)
    return jsonify({
        "status": "ready", "stocks": stocks, "count": len(stocks),
        "days": days, "window_start": window[0], "window_end": latest,
    })


def _compute_single_indicators(code):
    """用最新K线重算单只股票的指标 (供详情弹窗显示最新数据)

    返回与 cache["indicators"][code] 格式一致的 dict, 失败返回 None
    """
    try:
        conn = sqlite3.connect(ms.DB_PATH, timeout=10)
        # 取最近90个交易日 (足够算MA60/MACD/布林/动量等)
        rows = conn.execute(
            "SELECT date, open, high, low, close, volume, amount "
            "FROM kline_daily WHERE code=? AND close>0 "
            "ORDER BY date DESC LIMIT 90",
            (code,)
        ).fetchall()
        # 基本面
        fc = code_to_fund(code)
        fund_rows = conn.execute(
            "SELECT eps, bps, roe, gross_margin, net_profit, net_profit_yoy, "
            "revenue_yoy, ocfps "
            "FROM fundamentals WHERE code=? AND pub_date IS NOT NULL AND pub_date != '' "
            "ORDER BY pub_date DESC LIMIT 2",
            (fc,)
        ).fetchall()
        conn.close()

        if len(rows) < 65:
            return None
        rows = list(reversed(rows))   # 升序
        dates = [r[0] for r in rows]
        opens = [r[1] or 0 for r in rows]
        highs = [r[2] or 0 for r in rows]
        lows = [r[3] or 0 for r in rows]
        closes = [r[4] or 0 for r in rows]
        vols = [r[5] or 0 for r in rows]
        # 停牌检测
        if vols[-1] == 0:
            return None

        ind = {}
        price = closes[-1]
        prev_close = closes[-2] if len(closes) >= 2 else price
        opn = opens[-1]
        ind["price"] = price
        ind["prev_close"] = prev_close
        ind["open"] = opn
        ind["high"] = highs[-1]
        ind["low"] = lows[-1]
        ind["is_yang"] = price > opn
        ind["change_pct"] = round((price / prev_close - 1) * 100, 2) if prev_close > 0 else 0

        # 均线
        ind["ma5"] = techlib.calc_ma(closes, 5)
        ind["ma10"] = techlib.calc_ma(closes, 10)
        ind["ma20"] = techlib.calc_ma(closes, 20)
        ind["ma60"] = techlib.calc_ma(closes, 60)

        # MACD
        dif, dea, hist = techlib.calc_macd(closes)
        if dif and len(dif) >= 2:
            ind["dif"] = dif[-1]
            ind["dea"] = dea[-1]
            ind["macd_hist"] = hist[-1] if hist else None
        else:
            ind["dif"] = ind["dea"] = ind["macd_hist"] = None

        # 布林带
        ind["boll_upper"], ind["boll_mid"], ind["boll_lower"] = techlib.calc_bollinger(closes)

        # RSI / BIAS
        ind["rsi14"] = techlib.calc_rsi(closes, 14)
        ind["bias20"] = techlib.calc_bias(closes, 20)

        # 动量/波动
        ind["momentum_60d"] = techlib.calc_momentum(closes, 60)
        ind["volatility_60d"] = techlib.calc_volatility(closes, 60)

        # 基本面
        if fund_rows:
            fund = fund_rows[0]
            eps, bps, roe, gm, ni, np_yoy, rev_yoy, ocfps = fund
            ind["eps"] = eps
            ind["bps"] = bps
            ind["roe"] = roe
            ind["gm"] = gm
            ind["ni"] = ni
            ind["np_yoy"] = np_yoy
            ind["prev_np_yoy"] = fund_rows[1][5] if len(fund_rows) > 1 else None
            ind["rev_yoy"] = rev_yoy
            ind["ocfps"] = ocfps
            ind["pe"] = round(price / eps, 2) if eps and eps > 0 and price > 0 else None
            ind["pb"] = round(price / bps, 2) if bps and bps > 0 and price > 0 else None
        return ind
    except Exception as e:
        print(f"  [单股指标] {code} 计算失败: {e}")
        return None


@app.route("/api/stock/<code>")
def api_stock(code):
    # 懒加载: 确保该股K线最新
    _ensure_kline_fresh(code)
    # 用最新K线重算指标 (不污染全局缓存)
    ind = _compute_single_indicators(code)
    if not ind:
        # 回退到缓存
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
              "pe", "pb", "roe", "gm", "ni", "np_yoy", "prev_np_yoy",
              "rev_yoy", "ocfps", "eps", "bps",
              "dif", "dea", "macd_hist", "boll_upper", "boll_mid", "boll_lower"]:
        v = ind.get(k)
        if v is not None:
            info[k] = round(v, 4) if isinstance(v, float) else v
    return jsonify(info)


@app.route("/api/favorites", methods=["POST"])
def api_favorites():
    """批量返回自选股数据 (前端传入 code 列表, 后端补全指标)

    请求体: {"codes": ["sh.600000", "sz.000001", ...]}
    返回: {"stocks": [{代码,名称,行业,现价,涨跌%,命中数,评分,PE,ROE%}, ...]}
    """
    body = request.get_json(silent=True) or {}
    codes = body.get("codes", [])
    if not codes:
        return jsonify({"stocks": [], "count": 0})

    hit_map = cache.get("hit_map", {})
    scores = cache.get("scores", {})
    stocks = []
    for code in codes[:200]:   # 最多200只, 防滥用
        ind = _compute_single_indicators(code)
        if not ind:
            ind = cache.get("indicators", {}).get(code, {})
        price = ind.get("price")
        prev = ind.get("prev_close", price)
        stocks.append({
            "代码": code,
            "名称": cache.get("name_map", {}).get(code, ""),
            "行业": cache.get("ind_map", {}).get(code, ""),
            "现价": round(price, 2) if price else None,
            "涨跌%": round((price / prev - 1) * 100, 2) if price and prev and prev > 0 else None,
            "命中数": len(hit_map.get(code, [])),
            "评分": scores.get(code, 0),
            "PE": ind.get("pe"),
            "ROE%": ind.get("roe"),
            "PB": ind.get("pb"),
        })
    return jsonify({"stocks": stocks, "count": len(stocks)})


# ═══════════════════════════════════════════════
#  我的持仓 (P5 卖点监控 + 今日操作单)
# ═══════════════════════════════════════════════

def _ensure_positions_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS my_positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL,
            entry_date TEXT NOT NULL,
            entry_price REAL NOT NULL,
            shares INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    """)
    conn.commit()


def _normalize_code(raw):
    """600000 → sh.600000; 000001 → sz.000001; 已带前缀原样返回"""
    raw = (raw or "").strip().lower()
    if "." in raw:
        return raw
    if raw.isdigit() and len(raw) == 6:
        prefix = "sh" if raw[0] in ("5", "6", "9") else "sz"
        return f"{prefix}.{raw}"
    return raw


def _position_view(conn, pid, code, entry_date, entry_price, shares):
    """单条持仓 → 展示行 (现价/盈亏/卖点线/触发状态)"""
    import strategy_p5 as _p5
    ind = cache.get("indicators", {}).get(code, {})
    price = ind.get("price")
    if not price:
        row = conn.execute(
            "SELECT close FROM kline_daily WHERE code=? ORDER BY date DESC LIMIT 1",
            (code,)).fetchone()
        price = row[0] if row else None
    peak = conn.execute(
        "SELECT MAX(close) FROM kline_daily WHERE code=? AND date>=?",
        (code, entry_date)).fetchone()[0] or price

    reason = None
    if price and entry_price:
        reason = _p5.sell_signal(entry_price, peak, price, ind.get("ma20"))

    # 名单状态: 是否还在 P5 前30候选里
    p5_rows = cache.get("results", {}).get("#P5", [])
    in_list = any(r.get("代码") == code for r in p5_rows)

    levels = _p5.stop_levels(entry_price, peak, ind.get("ma20"))
    pnl_pct = round((price / entry_price - 1) * 100, 2) if price and entry_price else None
    if reason:
        status = f"卖出: {reason}"
    elif not in_list and p5_rows:
        status = "关注: 已出P5名单"
    else:
        status = "持有"
    return {
        "id": pid, "代码": code,
        "名称": cache.get("name_map", {}).get(code, ""),
        "买入日": entry_date, "买入价": entry_price, "股数": shares,
        "现价": round(price, 2) if price else None,
        "涨跌%": ind.get("change_pct"),
        "盈亏%": pnl_pct,
        "盈亏额": round((price - entry_price) * shares, 0) if price and shares else None,
        "持仓高点": round(peak, 2) if peak else None,
        "止损价": levels["止损价"],
        "跟踪线": levels["跟踪线"],
        "状态": status,
        "触发卖点": bool(reason),
    }


@app.route("/api/positions", methods=["GET", "POST"])
def api_positions():
    conn = sqlite3.connect(ms.DB_PATH, timeout=10)
    try:
        _ensure_positions_table(conn)
        if request.method == "POST":
            body = request.get_json(silent=True) or {}
            code = _normalize_code(body.get("code"))
            if code not in cache.get("name_map", {}):
                return jsonify({"error": f"未找到股票: {code}"}), 400
            try:
                entry_price = float(body.get("entry_price"))
                shares = int(body.get("shares") or 0)
            except (TypeError, ValueError):
                return jsonify({"error": "买入价/股数格式错误"}), 400
            if entry_price <= 0:
                return jsonify({"error": "买入价必须大于0"}), 400
            entry_date = (body.get("entry_date") or cache.get("max_date") or
                          datetime.date.today().isoformat())
            conn.execute(
                "INSERT INTO my_positions (code, entry_date, entry_price, shares) VALUES (?,?,?,?)",
                (code, entry_date, entry_price, shares))
            conn.commit()
        rows = conn.execute(
            "SELECT id, code, entry_date, entry_price, shares FROM my_positions ORDER BY id"
        ).fetchall()
        positions = [_position_view(conn, *r) for r in rows]
        return jsonify({"positions": positions, "count": len(positions)})
    finally:
        conn.close()


@app.route("/api/positions/<int:pid>", methods=["DELETE"])
def api_position_delete(pid):
    conn = sqlite3.connect(ms.DB_PATH, timeout=10)
    try:
        _ensure_positions_table(conn)
        conn.execute("DELETE FROM my_positions WHERE id=?", (pid,))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/shadow")
def api_shadow():
    """影子盘概览 + 健康度"""
    import shadow_portfolio as sp
    conn = sqlite3.connect(ms.DB_PATH, timeout=10)
    try:
        summary = sp.shadow_summary(conn)
        # 补充名称
        for p in summary.get("positions", []):
            p["名称"] = cache.get("name_map", {}).get(p["代码"], "")
        return jsonify(summary)
    finally:
        conn.close()


@app.route("/api/shadow/reset", methods=["POST"])
def api_shadow_reset():
    import shadow_portfolio as sp
    conn = sqlite3.connect(ms.DB_PATH, timeout=10)
    try:
        sp.shadow_reset(conn)
        return jsonify({"ok": True})
    finally:
        conn.close()


# ── 影子盘历史回放初始化 ──

shadow_replay_state = {"running": False, "progress": 0, "message": "", "error": "", "result": None}


def run_shadow_replay(start_date):
    import shadow_portfolio as sp
    st = shadow_replay_state
    st.update(running=True, progress=0, message="启动中", error="", result=None)

    def cb(pct, msg):
        st["progress"] = pct
        st["message"] = msg

    try:
        st["result"] = sp.shadow_replay_init(ms.DB_PATH, start_date, progress_cb=cb)
        st["message"] = "回放完成"
    except Exception as e:
        st["error"] = str(e)
        import traceback
        traceback.print_exc()
    finally:
        st["running"] = False


@app.route("/api/shadow/replay", methods=["POST"])
def api_shadow_replay():
    """历史回放初始化影子盘: {start: 'YYYY-MM-DD'}  (会清空现有影子盘)"""
    if shadow_replay_state["running"]:
        return jsonify({"error": "回放正在进行中"}), 400
    body = request.get_json(silent=True) or {}
    start = (body.get("start") or "").strip()
    import re
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", start):
        return jsonify({"error": "日期格式应为 YYYY-MM-DD"}), 400
    threading.Thread(target=run_shadow_replay, args=(start,), daemon=True).start()
    return jsonify({"ok": True})


@app.route("/api/shadow/replay_status")
def api_shadow_replay_status():
    return jsonify(shadow_replay_state)


@app.route("/api/news/<code>")
def api_news(code):
    """个股+行业新闻 + AI利好利空分析 (可选配置 ai_config.json 启用深度分析)"""
    import news_ai
    name = cache.get("name_map", {}).get(code, "")
    industry = cache.get("ind_map", {}).get(code, "")
    if not name:
        return jsonify({"error": f"未找到股票 {code}"}), 404
    try:
        result = news_ai.analyze_stock_news(code, name, industry)
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/p5_settings", methods=["GET", "POST"])
def api_p5_settings():
    """P5 用户设置: 板块排除 (exclude_chinext=创业板 / exclude_star=科创板)
       + 影子盘账户 (shadow_capital=初始资金, 重置/回放后生效 / shadow_max_positions=最大持仓)

    统一作用于 实盘选股 / 影子盘 / 回测 (p5_settings.json)。
    POST 后用内存指标即时重算 P5 候选, 无需全量重扫。
    """
    import strategy_p5 as p5s
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        settings = p5s.load_settings()
        for k in ("exclude_chinext", "exclude_star"):
            if k in body:
                settings[k] = bool(body[k])
        # 影子盘账户设置: 传 0/空 表示恢复默认 (删键)
        if "shadow_capital" in body:
            try:
                v = float(body["shadow_capital"] or 0)
            except (TypeError, ValueError):
                v = 0.0
            if v > 0:
                settings["shadow_capital"] = v
            else:
                settings.pop("shadow_capital", None)
        if "shadow_max_positions" in body:
            try:
                v = int(body["shadow_max_positions"] or 0)
            except (TypeError, ValueError):
                v = 0
            if 1 <= v <= 20:
                settings["shadow_max_positions"] = v
            else:
                settings.pop("shadow_max_positions", None)
        p5s.save_settings(settings)
        try:
            if any(k in body for k in ("exclude_chinext", "exclude_star")) \
                    and cache.get("indicators"):
                stocks = p5.p5_scan(cache["indicators"], cache["name_map"], cache["ind_map"])
                cache.setdefault("results", {})["#P5"] = stocks
                for s in cache.get("strategies", []):
                    if s["id"] == "#P5":
                        s["count"] = len(stocks)
        except Exception as e:
            print(f"  [P5设置] 重算失败: {e}")
    out = dict(p5s.load_settings())
    import shadow_portfolio as sp
    out["shadow_capital"] = out.get("shadow_capital") or sp.configured_capital()
    if not out.get("shadow_max_positions"):
        out["shadow_max_positions"] = sp.recommended_max_positions(out["shadow_capital"])
        out["shadow_max_positions_auto"] = True
    else:
        out["shadow_max_positions_auto"] = False
    out["ok"] = True
    return jsonify(out)


@app.route("/api/action_plan")
def api_action_plan():
    """今日操作单: 持仓卖出提示 + P5 买入候选 (买点触发且未持有)"""
    conn = sqlite3.connect(ms.DB_PATH, timeout=10)
    try:
        _ensure_positions_table(conn)
        rows = conn.execute(
            "SELECT id, code, entry_date, entry_price, shares FROM my_positions ORDER BY id"
        ).fetchall()
        positions = [_position_view(conn, *r) for r in rows]
    finally:
        conn.close()

    held = {p["代码"] for p in positions}
    sells = [p for p in positions if p["触发卖点"]]
    watch = [p for p in positions if not p["触发卖点"] and p["状态"] != "持有"]

    p5_rows = cache.get("results", {}).get("#P5", [])
    buys = [
        {"代码": r.get("代码"), "名称": r.get("名称"), "行业": r.get("行业"),
         "现价": r.get("现价"), "涨跌%": r.get("涨跌%"), "score": r.get("score"),
         "止损参考": r.get("止损参考")}
        for r in p5_rows
        if r.get("买点") == "✓" and r.get("代码") not in held
    ][:10]

    # 一手可负担性: 按影子盘设置 (初始资金/持仓上限) 估算单只预算, 标注买不起的候选
    import shadow_portfolio as sp
    slot_budget = sp.configured_capital() / max(1, sp.configured_max_positions())
    for b in buys:
        px = b.get("现价") or 0
        b["一手需"] = round(px * 100) if px > 0 else None
        b["超预算"] = bool(px > 0 and px * 100 > slot_budget)

    # 大盘择时状态: 沪深300 vs MA60 (2019-2024 验证: 择时把2022年-53%救成-6%)
    conn2 = sqlite3.connect(ms.DB_PATH, timeout=10)
    try:
        market_ok = sp._market_ok_today(conn2)
        style = sp.style_status(conn2)
    finally:
        conn2.close()

    return jsonify({
        "max_date": cache.get("max_date", ""),
        "positions": positions,
        "sells": sells, "watch": watch, "buys": buys,
        "slot_budget": round(slot_budget),
        "market_ok": market_ok,
        "style": style,
    })


# ── 单股懒加载: 看详情时按需补全该股最新K线 ──

def _ensure_kline_fresh(code):
    """确保某只股票K线是最新的; 若滞后则用 TickFlow 现拉增量写库

    返回 True 表示已更新或已最新, False 表示更新失败(接口仍用库内已有数据)
    """
    try:
        conn = sqlite3.connect(ms.DB_PATH, timeout=10)
        max_date = conn.execute("SELECT MAX(date) FROM kline_daily WHERE code=?", (code,)).fetchone()[0]
        today = datetime.date.today().strftime("%Y-%m-%d")
        conn.close()

        # 已是今天 或 无需更新
        if max_date and max_date >= today:
            return True
        # 没有数据则取最近一年(count近似), 否则从 max_date 拉到今天
        start_date = max_date if max_date else None

        client = tf.TickFlowClient()   # 免费服务, 无需 API Key

        tf_sym = tf.bs_to_tf(code)
        count = tf.MAX_COUNT if not max_date else 500
        ck = client.get_kline(tf_sym, start_date=start_date, end_date=today, count=count)
        rows = tf.compact_to_rows(code, ck, adjust_flag="2") if ck else []

        if rows:
            conn = sqlite3.connect(ms.DB_PATH, timeout=10)
            conn.executemany("""
                INSERT OR REPLACE INTO kline_daily
                (code,date,open,close,high,low,volume,amount,adjust,turnover,pct_change)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """, rows)
            conn.commit()
            conn.close()
            print(f"  [懒加载] {code}: 补全 {len(rows)} 条 K线 (→{today})")
        return True
    except Exception as e:
        print(f"  [懒加载] {code} 更新失败: {e}")
        return False


@app.route("/api/kline/<code>")
def api_kline(code):
    """返回单只股票近N日K线数据 (供前端 Lightweight Charts 渲染)

    若该股K线滞后, 先用 baostock 拉增量补全, 再返回最新数据。
    返回: {kline, volume, ma5, ma10, ma20, ma60, boll_upper, boll_mid, boll_lower}
    """
    days = request.args.get("days", 120, type=int)
    # 懒加载: 确保该股数据最新
    _ensure_kline_fresh(code)

    conn = sqlite3.connect(ms.DB_PATH, timeout=10)
    cutoff = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
    # 多取 90 天用于 MA60/布林 预热
    warmup_cutoff = (datetime.date.today() - datetime.timedelta(days=days + 90)).isoformat()
    rows = conn.execute(
        "SELECT date, open, high, low, close, volume, pct_change "
        "FROM kline_daily WHERE code=? AND date>=? AND close>0 "
        "ORDER BY date",
        (code, warmup_cutoff)
    ).fetchall()
    conn.close()

    if not rows:
        return jsonify({"kline": [], "volume": [], "ma5": [], "ma10": [], "ma20": [], "ma60": [], "boll_upper": [], "boll_mid": [], "boll_lower": []})

    # 全量收盘价用于算指标
    all_dates = [r[0] for r in rows]
    all_closes = [r[4] for r in rows]
    ma5 = techlib.calc_ma_series(all_closes, 5)
    ma10 = techlib.calc_ma_series(all_closes, 10)
    ma20 = techlib.calc_ma_series(all_closes, 20)
    ma60 = techlib.calc_ma_series(all_closes, 60)
    bu, bm, bl = techlib.calc_bollinger_series(all_closes)

    # 只返回 cutoff 之后的数据 (前 warmup 部分仅用于指标预热)
    start_idx = 0
    for i, d in enumerate(all_dates):
        if d >= cutoff:
            start_idx = i
            break

    kline = []
    volume = []
    ma5_data, ma10_data, ma20_data, ma60_data = [], [], [], []
    boll_u_data, boll_m_data, boll_l_data = [], [], []
    for i in range(start_idx, len(rows)):
        d, o, h, l, c, v, pct = rows[i]
        kline.append({"time": d, "open": o, "high": h, "low": l, "close": c})
        volume.append({"time": d, "value": v, "up": (pct or 0) >= 0})
        if ma5[i] is not None:
            ma5_data.append({"time": d, "value": round(ma5[i], 3)})
        if ma10[i] is not None:
            ma10_data.append({"time": d, "value": round(ma10[i], 3)})
        if ma20[i] is not None:
            ma20_data.append({"time": d, "value": round(ma20[i], 3)})
        if ma60[i] is not None:
            ma60_data.append({"time": d, "value": round(ma60[i], 3)})
        if bu[i] is not None:
            boll_u_data.append({"time": d, "value": round(bu[i], 3)})
            boll_m_data.append({"time": d, "value": round(bm[i], 3)})
            boll_l_data.append({"time": d, "value": round(bl[i], 3)})

    return jsonify({
        "kline": kline, "volume": volume,
        "ma5": ma5_data, "ma10": ma10_data, "ma20": ma20_data, "ma60": ma60_data,
        "boll_upper": boll_u_data, "boll_mid": boll_m_data, "boll_lower": boll_l_data,
    })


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
        out_path = ms.OUT_PATH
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
        today = datetime.date.today().strftime("%Y-%m-%d")
        # 增量起点取「多数股票的最新日期」(众数), 而非全局 MAX —— 避免少数
        # 股票已是今天导致其余几千只无法补齐 (它们停在更早的日期)。
        max_date = conn.execute(
            "SELECT date FROM kline_daily GROUP BY date ORDER BY COUNT(*) DESC, date DESC LIMIT 1"
        ).fetchone()[0]

        if max_date == today:
            log(f"K线已是最新 ({max_date})，无需更新")
            us["running"] = False
            us["stage"] = "done"
            us["progress"] = 100
            conn.close()
            return

        log(f"本地最新交易日: {max_date}，更新到: {today}")
        us["stage"] = "fetching_list"
        log("读取库内股票列表...")

        # 直接用库内 stock_info 作为股票列表 (含名称/上市日), 不再依赖 baostock
        # —— baostock 的 query_stock_basic() 偶发卡住, 且库内信息已完整。
        all_codes = [
            (r[0], r[1], r[2])
            for r in conn.execute("SELECT code, name, ipo_date FROM stock_info").fetchall()
        ]

        us["total"] = len(all_codes)
        log(f"共 {len(all_codes)} 只A股")

        # 检测新股 (库内 kline_daily 没有的)
        existing = {r[0] for r in conn.execute("SELECT DISTINCT code FROM kline_daily").fetchall()}
        new_codes = [c for c, n, d in all_codes if c not in existing]
        old_codes = [c for c, n, d in all_codes if c in existing]
        if new_codes:
            log(f"发现 {len(new_codes)} 只新股，将补全历史")

        # 连接 TickFlow 免费服务
        try:
            client = tf.TickFlowClient()
        except Exception as e:
            log(f"TickFlow 初始化失败: {e}")
            us["running"] = False
            us["stage"] = "error"
            conn.close()
            return

        # 通过 TickFlow 免费服务批量拉取 (100只/批, 无需API Key)
        us["stage"] = "updating"
        log(f"开始批量拉取K线 (每批{tf.BATCH_SIZE}只, 免费服务)...")
        total_rows = 0
        total_stocks = [0]
        t0 = time.time()

        # 换手率推算参考: TickFlow 不返回换手率, 用库内最近有值的行反推流通盘
        fs_map = tf.load_float_shares(conn)

        def fetch_group(bs_codes, start_date, label):
            nonlocal total_rows
            if not bs_codes:
                return
            tf_map = {tf.bs_to_tf(c): c for c in bs_codes}
            tf_symbols = list(tf_map.keys())
            n = len(tf_symbols)
            log(f"{label}: {n} 只")

            def on_progress(done, total, sym, ok):
                us["current"] = done
                us["progress"] = int(done / max(total, 1) * 100)
                if done % 100 == 0 or done == total:
                    elapsed = time.time() - t0
                    speed = done / elapsed if elapsed > 0 else 0
                    eta = (total - done) / speed / 60 if speed > 0 else 0
                    log(f"拉取进度 [{done}/{total}] {speed:.0f}只/秒, "
                        f"已写入 {total_rows:,} 条, 剩余约 {eta:.0f}分钟")

            data = client.fetch_many(
                tf_symbols, start_date=start_date, end_date=today,
                count=tf.MAX_COUNT, on_progress=on_progress,
            )

            # 批量转换并落库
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

        # 老股增量 + 新股全量
        fetch_group(old_codes, max_date, "增量更新(老股)")
        fetch_group(new_codes, None, "补全历史(新股)")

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


# ── 自动更新调度 ──

@app.route("/api/scheduler/status")
def api_scheduler_status():
    """返回调度器状态: 是否启用、下次运行时间"""
    info = {"enabled": AUTO_UPDATE_ENABLED, "next_run": None, "jobs": []}
    if scheduler and scheduler.running:
        try:
            jobs = scheduler.get_jobs()
            info["jobs"] = [{"id": j.id, "next_run": str(j.next_run_time)} for j in jobs]
            if jobs:
                info["next_run"] = str(jobs[0].next_run_time)
        except Exception:
            pass
    info["running"] = bool(scheduler and scheduler.running)
    return jsonify(info)


@app.route("/api/scheduler/run_now", methods=["POST"])
def api_scheduler_run_now():
    """手动触发一次自动更新 (不等定时)"""
    if update_state["running"]:
        return jsonify({"error": "正在更新中"}), 400
    update_state["running"] = True
    update_state["stage"] = "starting"
    update_state["progress"] = 0
    update_state["current"] = 0
    update_state["total"] = 0
    update_state["rows_written"] = 0
    update_state["log"] = []
    threading.Thread(target=run_kline_update, daemon=True).start()
    return jsonify({"ok": True})


def setup_scheduler():
    """启动 APScheduler: 工作日 15:30 CST 自动更新K线"""
    global scheduler
    if not AUTO_UPDATE_ENABLED:
        return
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.cron import CronTrigger
        scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
        # 周一到周五 15:30 拉收盘数据
        scheduler.add_job(
            _scheduled_update,
            CronTrigger(day_of_week="mon-fri", hour=15, minute=30),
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
        print("  自动更新调度器已启动 (工作日 15:30 CST + 每月首个周六 09:00 参数再校准)")
    except Exception as e:
        print(f"  调度器启动失败: {e}")


def _scheduled_recalibrate():
    """定时任务: 每月自动跑参数再校准, 报告写入 reports/ (仅提示, 不改参数)"""
    import subprocess
    print(f"\n[定时任务 {datetime.datetime.now()}] 参数再校准 (后台进程)...")
    try:
        subprocess.Popen(
            [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                          "p5_backtest.py"), "--recalibrate"],
            cwd=os.path.dirname(os.path.abspath(__file__)))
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


# ════════════════════════════════════════════════════
#  回测 (vectorbt)
# ════════════════════════════════════════════════════

backtest_state = {
    "running": False,
    "phase": "",       # load/indicator/backtest/report/done
    "progress": 0,
    "message": "",
    "result": None,    # 回测完成后的结果
    "error": "",
}


def run_backtest_task(start, end, capital, max_pos, engine="classic"):
    """后台执行回测 (带进度跟踪)  engine: classic=13策略vectorbt / p5=P5事件驱动(带交易流水)"""
    import backtest as bt
    bs = backtest_state
    bs["running"] = True
    bs["error"] = ""
    bs["result"] = None

    def progress_cb(phase, pct, msg):
        bs["phase"] = phase
        bs["progress"] = pct
        bs["message"] = msg

    try:
        if engine == "p5":
            import p5_backtest as p5bt
            result = p5bt.run_web_backtest(start, end, capital, progress_cb=progress_cb)
        else:
            result = bt.run_backtest(start, end, capital, max_pos, progress_cb=progress_cb)
        bs["result"] = result
        bs["phase"] = "done"
        bs["progress"] = 100
        bs["message"] = "回测完成"
    except Exception as e:
        bs["phase"] = "error"
        bs["error"] = str(e)
        import traceback
        traceback.print_exc()
    finally:
        bs["running"] = False


@app.route("/api/backtest", methods=["POST"])
def api_backtest():
    """启动回测 (后台执行)"""
    if backtest_state["running"]:
        return jsonify({"error": "已有回测在运行"}), 400
    body = request.get_json(silent=True) or {}
    start = body.get("start", "2025-01-02")
    end = body.get("end") or cache.get("max_date") or "2026-07-03"
    capital = body.get("capital", 1000000)
    max_pos = body.get("max_pos", 10)
    engine = body.get("engine", "classic")
    threading.Thread(
        target=run_backtest_task,
        args=(start, end, capital, max_pos, engine),
        daemon=True,
    ).start()
    return jsonify({"ok": True})


@app.route("/api/backtest_status")
def api_backtest_status():
    """查询回测进度"""
    return jsonify({
        "running": backtest_state["running"],
        "phase": backtest_state["phase"],
        "progress": backtest_state["progress"],
        "message": backtest_state["message"],
        "error": backtest_state["error"],
        "has_result": backtest_state["result"] is not None,
    })


@app.route("/api/backtest_result")
def api_backtest_result():
    """获取回测结果"""
    if not backtest_state["result"]:
        return jsonify({"error": "暂无结果"}), 400
    return jsonify(backtest_state["result"])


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

    # 启动自动更新调度器
    setup_scheduler()

    threading.Thread(target=screen_data, daemon=True).start()
    app.run(host="0.0.0.0", port=5000, debug=False)
