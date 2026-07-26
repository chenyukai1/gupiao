"""Web 进程内状态。

这里集中保存后台任务与页面缓存。状态对象本身保持稳定，工作线程只修改其中字段，
避免路由模块各自维护一份同名全局变量。
"""

cache = {
    "status": "loading",
    "strategies": [],
    "results": {},
    "indicators": {},
    "name_map": {},
    "ind_map": {},
    "scores": {},
    "hit_map": {},
    "max_date": "",
    "stats": {},
    "error": "",
    "p4_history": None,
    "p4_history_status": "idle",
}

update_state = {
    "running": False,
    "stage": "",
    "progress": 0,
    "current": 0,
    "total": 0,
    "rows_written": 0,
    "message": "",
    "log": [],
}

shadow_replay_state = {
    "running": False,
    "progress": 0,
    "message": "",
    "error": "",
    "result": None,
}

backtest_state = {
    "running": False,
    "phase": "",
    "progress": 0,
    "message": "",
    "result": None,
    "error": "",
}

P4_HISTORY_DAYS = 100
P4_TOP_N = 10
