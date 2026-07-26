"""持仓、P5 设置和操作单路由。"""

import datetime
import sqlite3

from flask import Blueprint, jsonify, request

from ashare_quant.config.paths import DB_PATH
from ashare_quant.strategies import p5
from ashare_quant.web.state import cache

bp = Blueprint("positions", __name__)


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
    from ashare_quant.strategies import p5 as _p5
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


@bp.route("/api/positions", methods=["GET", "POST"])
def api_positions():
    conn = sqlite3.connect(DB_PATH, timeout=10)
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


@bp.route("/api/positions/<int:pid>", methods=["DELETE"])
def api_position_delete(pid):
    conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        _ensure_positions_table(conn)
        conn.execute("DELETE FROM my_positions WHERE id=?", (pid,))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@bp.route("/api/p5_settings", methods=["GET", "POST"])
def api_p5_settings():
    """P5 用户设置: 板块排除 (exclude_chinext=创业板 / exclude_star=科创板)
       + 影子盘账户 (shadow_capital=初始资金, 重置/回放后生效 / shadow_max_positions=最大持仓)

    统一作用于 实盘选股 / 影子盘 / 回测 (p5_settings.json)。
    POST 后用内存指标即时重算 P5 候选, 无需全量重扫。
    """
    from ashare_quant.strategies import p5 as p5s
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
    from ashare_quant.portfolios import p5_shadow as sp
    out["shadow_capital"] = out.get("shadow_capital") or sp.configured_capital()
    if not out.get("shadow_max_positions"):
        out["shadow_max_positions"] = sp.recommended_max_positions(out["shadow_capital"])
        out["shadow_max_positions_auto"] = True
    else:
        out["shadow_max_positions_auto"] = False
    out["ok"] = True
    return jsonify(out)


@bp.route("/api/action_plan")
def api_action_plan():
    """今日操作单: 持仓卖出提示 + P5 买入候选 (买点触发且未持有)"""
    conn = sqlite3.connect(DB_PATH, timeout=10)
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

    # 一手可负担性: 按影子盘设置 (初始资金/持仓上限/仓位折扣) 估算单只预算
    from ashare_quant.portfolios import p5_shadow as sp
    p5_params = p5.effective_params()
    position_fraction = float(p5_params.get("position_fraction", 1.0) or 1.0)
    slot_budget = (sp.configured_capital() / max(1, sp.configured_max_positions())
                   * position_fraction)
    for b in buys:
        px = b.get("现价") or 0
        b["一手需"] = round(px * 100) if px > 0 else None
        b["超预算"] = bool(px > 0 and px * 100 > slot_budget)

    # 大盘择时状态: 沪深300 vs 配置均线窗口
    conn2 = sqlite3.connect(DB_PATH, timeout=10)
    try:
        market_ok = sp._market_ok_today(
            conn2, ma_window=int(p5_params.get("market_ma_window", 60) or 60))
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
