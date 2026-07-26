"""P5 影子盘路由。"""

import re
import sqlite3
import threading

from flask import Blueprint, jsonify, request

from ashare_quant.config.paths import DB_PATH
from ashare_quant.web.state import cache, shadow_replay_state

bp = Blueprint("portfolios", __name__)


@bp.route("/api/shadow")
def api_shadow():
    """影子盘概览 + 健康度"""
    from ashare_quant.portfolios import p5_shadow as sp
    conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        summary = sp.shadow_summary(conn)
        for p in summary.get("positions", []):
            p["名称"] = cache.get("name_map", {}).get(p["代码"], "")
        return jsonify(summary)
    finally:
        conn.close()


@bp.route("/api/shadow/reset", methods=["POST"])
def api_shadow_reset():
    from ashare_quant.portfolios import p5_shadow as sp
    conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        sp.shadow_reset(conn)
        return jsonify({"ok": True})
    finally:
        conn.close()


def run_shadow_replay(start_date):
    from ashare_quant.portfolios import p5_shadow as sp
    st = shadow_replay_state
    st.update(running=True, progress=0, message="启动中", error="", result=None)

    def cb(pct, msg):
        st["progress"] = pct
        st["message"] = msg

    try:
        st["result"] = sp.shadow_replay_init(DB_PATH, start_date, progress_cb=cb)
        st["message"] = "回放完成"
    except Exception as e:
        st["error"] = str(e)
        import traceback
        traceback.print_exc()
    finally:
        st["running"] = False


@bp.route("/api/shadow/replay", methods=["POST"])
def api_shadow_replay():
    """历史回放初始化影子盘: {start: 'YYYY-MM-DD'}  (会清空现有影子盘)"""
    if shadow_replay_state["running"]:
        return jsonify({"error": "回放正在进行中"}), 400
    body = request.get_json(silent=True) or {}
    start = (body.get("start") or "").strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", start):
        return jsonify({"error": "日期格式应为 YYYY-MM-DD"}), 400
    threading.Thread(target=run_shadow_replay, args=(start,), daemon=True).start()
    return jsonify({"ok": True})


@bp.route("/api/shadow/replay_status")
def api_shadow_replay_status():
    return jsonify(shadow_replay_state)
