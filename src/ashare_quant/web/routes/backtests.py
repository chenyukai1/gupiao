"""回测任务路由。"""

import threading

from flask import Blueprint, jsonify, request

from ashare_quant.web.services.backtests import run_backtest_task
from ashare_quant.web.state import backtest_state, cache

bp = Blueprint("backtests", __name__)


@bp.route("/api/backtest", methods=["POST"])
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


@bp.route("/api/backtest_status")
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


@bp.route("/api/backtest_result")
def api_backtest_result():
    """获取回测结果"""
    if not backtest_state["result"]:
        return jsonify({"error": "暂无结果"}), 400
    return jsonify(backtest_state["result"])
