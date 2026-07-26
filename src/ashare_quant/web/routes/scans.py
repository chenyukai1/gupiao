"""扫描结果、个股行情、新闻和导出路由。"""

import datetime
import sqlite3
import threading

from flask import Blueprint, jsonify, render_template, request, send_file

from ashare_quant.config.paths import DB_PATH
from ashare_quant.core import indicators as techlib
from ashare_quant.reporting.classic_excel import OUT_PATH, write_excel
from ashare_quant.web.services.market_data import _compute_single_indicators, _ensure_kline_fresh
from ashare_quant.web.services.screening import screen_data
from ashare_quant.web.state import cache

bp = Blueprint("scans", __name__)


@bp.route("/")
def index():
    return render_template("index.html")


@bp.route("/api/status")
def api_status():
    return jsonify({
        "status": cache["status"],
        "max_date": cache["max_date"],
        "stats": cache.get("stats", {}),
        "strategies": cache.get("strategies", []),
        "error": cache.get("error", ""),
    })


@bp.route("/api/strategy/<sid>")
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


@bp.route("/api/p4_streak")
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


@bp.route("/api/stock/<code>")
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


@bp.route("/api/favorites", methods=["POST"])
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


@bp.route("/api/news/<code>")
def api_news(code):
    """个股+行业新闻 + AI利好利空分析 (可选配置 ai_config.json 启用深度分析)"""
    from ashare_quant.data import news as news_ai
    name = cache.get("name_map", {}).get(code, "")
    industry = cache.get("ind_map", {}).get(code, "")
    if not name:
        return jsonify({"error": f"未找到股票 {code}"}), 404
    try:
        result = news_ai.analyze_stock_news(code, name, industry)
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kline/<code>")
def api_kline(code):
    """返回单只股票近N日K线数据 (供前端 Lightweight Charts 渲染)

    若该股K线滞后, 先用 baostock 拉增量补全, 再返回最新数据。
    返回: {kline, volume, ma5, ma10, ma20, ma60, boll_upper, boll_mid, boll_lower}
    """
    days = request.args.get("days", 120, type=int)
    # 懒加载: 确保该股数据最新
    _ensure_kline_fresh(code)

    conn = sqlite3.connect(DB_PATH, timeout=10)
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


@bp.route("/api/cross")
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


@bp.route("/api/export")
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
        out_path = OUT_PATH
        write_excel(all_results, cache["scores"], cache["hit_map"],
                    cache["indicators"], cache["name_map"], cache["ind_map"])
        return send_file(out_path, as_attachment=True,
                         download_name=f"多策略选股报告_{cache['max_date']}.xlsx")
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/rescan")
def api_rescan():
    """重新扫描"""
    if cache["status"] == "loading":
        return jsonify({"error": "正在扫描中"})
    cache["status"] = "loading"
    threading.Thread(target=screen_data, daemon=True).start()
    return jsonify({"ok": True})


@bp.route("/api/search")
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
