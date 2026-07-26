"""数据更新和定时调度路由。"""

import threading

from flask import Blueprint, jsonify

from ashare_quant.web.services import updates as update_service
from ashare_quant.web.services.updates import run_kline_update
from ashare_quant.web.state import cache, update_state

bp = Blueprint("operations", __name__)


@bp.route("/api/update")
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


@bp.route("/api/update_status")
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


@bp.route("/api/scheduler/status")
def api_scheduler_status():
    """返回调度器状态: 是否启用、下次运行时间"""
    info = {"enabled": update_service.AUTO_UPDATE_ENABLED, "next_run": None, "jobs": []}
    if update_service.scheduler and update_service.scheduler.running:
        try:
            jobs = update_service.scheduler.get_jobs()
            info["jobs"] = [{"id": j.id, "next_run": str(j.next_run_time)} for j in jobs]
            if jobs:
                info["next_run"] = str(jobs[0].next_run_time)
        except Exception:
            pass
    info["running"] = bool(update_service.scheduler and update_service.scheduler.running)
    return jsonify(info)


@bp.route("/api/scheduler/run_now", methods=["POST"])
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
