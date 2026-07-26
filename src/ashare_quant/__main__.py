"""统一命令行入口。"""

from __future__ import annotations

import importlib
import sys
from typing import Dict, List, Tuple


COMMANDS: Dict[str, Tuple[str, str]] = {
    "web": ("ashare_quant.web.app", "启动 Flask Web 界面"),
    "update-db": ("ashare_quant.data.update_db", "更新股票日线与基本面"),
    "fetch-all": ("ashare_quant.data.fetch_all_stocks", "初始化全市场股票数据"),
    "fetch-fundamentals": (
        "ashare_quant.data.fetch_fundamentals_ak",
        "更新基本面数据",
    ),
    "update-etf": ("ashare_quant.data.update_etf_db", "更新 ETF 数据"),
    "backfill": ("ashare_quant.data.backfill_history", "补齐历史行情"),
    "screen": ("ashare_quant.cli.screen", "执行经典多策略扫描"),
    "backtest": ("ashare_quant.backtesting.classic", "执行经典策略回测"),
    "p5-backtest": ("ashare_quant.backtesting.p5", "执行 P5 事件驱动回测"),
    "personal-backtest": (
        "ashare_quant.backtesting.personal",
        "执行个人策略回测",
    ),
    "etf-backtest": ("ashare_quant.backtesting.etf", "执行 ETF 轮动回测"),
    "sector-backtest": (
        "ashare_quant.backtesting.sector_rotation",
        "执行板块轮动回测",
    ),
    "momentum-backtest": (
        "ashare_quant.backtesting.momentum_robust",
        "执行抗磨损动量回测",
    ),
    "theme-backtest": (
        "ashare_quant.backtesting.theme_combo",
        "执行题材因子组合回测",
    ),
    "p5-loss-analysis": (
        "ashare_quant.research.p5_loss_analysis",
        "执行 P5 亏损归因研究",
    ),
    "p5-monthly-check": (
        "ashare_quant.research.p5_monthly_goal_check",
        "检查 P5 月度收益分布",
    ),
    "p5-monthly-optimize": (
        "ashare_quant.research.p5_monthly_optimize",
        "执行 P5 月度目标参数研究",
    ),
    "p5-small-capital": (
        "ashare_quant.research.p5_small_capital_test",
        "执行 P5 小资金口径研究",
    ),
    "p6-research": ("ashare_quant.research.p6", "执行 P6 策略研究"),
}

NO_ARGUMENT_COMMANDS = {"web", "fetch-all", "screen", "personal-backtest"}


def _print_help() -> None:
    print("用法: python -m ashare_quant <command> [args]")
    print()
    print("可用命令:")
    width = max(len(name) for name in COMMANDS)
    for name, (_, description) in COMMANDS.items():
        print(f"  {name:<{width}}  {description}")
    print()
    print("也可安装后使用: ashare-quant <command> [args]")


def main(argv: List[str] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"-h", "--help", "help"}:
        _print_help()
        return 0

    command = args.pop(0)
    target = COMMANDS.get(command)
    if target is None:
        print(f"未知命令: {command}", file=sys.stderr)
        _print_help()
        return 2

    module_name, _ = target
    if args and args[0] in {"-h", "--help"} and command in NO_ARGUMENT_COMMANDS:
        print(f"用法: python -m ashare_quant {command}")
        print()
        print(target[1])
        return 0

    module = importlib.import_module(module_name)
    command_main = getattr(module, "main", None)
    if not callable(command_main):
        raise RuntimeError(f"命令模块未提供 main(): {module_name}")

    original_argv = sys.argv
    try:
        sys.argv = [f"ashare-quant {command}", *args]
        result = command_main()
    finally:
        sys.argv = original_argv
    return result if isinstance(result, int) else 0


if __name__ == "__main__":
    raise SystemExit(main())
