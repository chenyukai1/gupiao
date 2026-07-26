"""Web 回测后台任务。"""

from ashare_quant.web.state import backtest_state


def run_backtest_task(start, end, capital, max_pos, engine="classic"):
    """后台执行回测 (带进度跟踪)  engine: classic=13策略vectorbt / p5=P5事件驱动(带交易流水)"""
    from ashare_quant.backtesting import classic as bt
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
            from ashare_quant.backtesting import p5 as p5bt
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
