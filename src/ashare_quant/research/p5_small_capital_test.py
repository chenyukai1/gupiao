"""
小资金口径 P5 回测对比 (p5_small_capital_test.py)

同一区间、同一引擎 (含最低佣金5元/笔、一手100股门槛、小持仓行业上限1) 下对比:
  A) 100万 × 10只            — 原口径基线 (最低佣金不触发, 应与历史结论一致)
  B) 1.2万 × 3只             — 小资金现实口径
  B0) 1.2万 × 3只 (免最低佣金) — 与 B 对比分离最低佣金的拖累
  D) 1.2万 × 10只            — 反面对照: 小资金硬拆10只 (大部分票买不起一手)
  C) 1.2万 × 3只 仅主板       — 无创业板/科创板权限的账户 (排除 30/68 开头)
全部含大盘择时 (与影子盘/实盘口径一致), 附全市场等权基准。

用法: python -m ashare_quant p5-small-capital [--start 2025-01-02] [--end 默认最新]
输出: 控制台 + reports/小资金回测对比.txt
"""

import os
import sys
import argparse
import sqlite3

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ashare_quant.backtesting import classic as backtest
from ashare_quant.backtesting import p5 as p5bt
from ashare_quant.backtesting.classic import DataLoader, IndicatorEngine
from ashare_quant.config.paths import REPORTS_DIR, ensure_runtime_directories
from ashare_quant.strategies import p5
from ashare_quant.strategies.p5 import P5_PARAMS

SMALL_CAPITAL = 12_000


def run_one(dl, ie, market_ok, label, capital, max_pos):
    params = dict(P5_PARAMS, max_positions=max_pos)
    eng = p5bt.P5Backtester(dl, ie, capital, params=params,
                            use_stops=True, use_buy_trigger=True,
                            label=label, market_ok=market_ok)
    r = eng.run()
    r["label"], r["capital"] = label, capital
    return r


def fmt_row(r):
    m = r["metrics"]
    return (f"{r['label']:<22} {m.get('final_nav', 0):>12,.0f} {m.get('total_return', 0):>+9.2f}% "
            f"{m.get('ann_return', 0):>+9.2f}% {m.get('max_drawdown', 0):>9.2f}% "
            f"{m.get('sharpe', 0):>6.2f} {m.get('win_rate', 0):>7.1f}% "
            f"{m.get('profit_loss_ratio', 0):>7.2f} {m.get('trades', 0):>5d} "
            f"{m.get('avg_hold_days', 0):>7.1f}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2025-01-02")
    ap.add_argument("--end", default=None)
    args = ap.parse_args()

    conn = sqlite3.connect(backtest.DB_PATH)
    end = args.end or conn.execute("SELECT MAX(date) FROM kline_daily").fetchone()[0]
    conn.close()
    warmup = f"{int(args.start[:4]) - 1}-07-01"

    print(f"区间 {args.start} ~ {end} (预热 {warmup}), 加载数据...")
    dl = DataLoader(backtest.DB_PATH, args.start, end, warmup)
    dl.load()
    print("预计算指标...")
    ie = IndicatorEngine(dl)
    ie.precompute_all()
    market_ok = p5bt.load_market_filter(backtest.DB_PATH)
    print(f"大盘择时: {'启用' if market_ok else '无指数数据, 未启用'}")

    p5bt._SIGNAL_CACHE.clear()
    results = []

    # A/B/B0/D 共用同一选股快照 (选股与资金规模无关, 缓存直接复用)
    results.append(run_one(dl, ie, market_ok, "A 100万x10只(基线)", 1_000_000, 10))
    results.append(run_one(dl, ie, market_ok, "B 1.2万x3只", SMALL_CAPITAL, 3))
    results.append(run_one(dl, ie, market_ok, "B2 1.2万x2只", SMALL_CAPITAL, 2))
    p5bt.MIN_COMMISSION = 0.0
    results.append(run_one(dl, ie, market_ok, "B0 1.2万x3只(免最低佣金)", SMALL_CAPITAL, 3))
    p5bt.MIN_COMMISSION = 5.0
    results.append(run_one(dl, ie, market_ok, "D 1.2万x10只(反面对照)", SMALL_CAPITAL, 10))

    # C: 排除创业板/科创板 → 选股池变了, 必须清快照缓存
    orig_load = p5.load_settings
    p5.load_settings = lambda: {"exclude_chinext": True, "exclude_star": True}
    p5bt._SIGNAL_CACHE.clear()
    try:
        results.append(run_one(dl, ie, market_ok, "C 1.2万x3只(仅主板)", SMALL_CAPITAL, 3))
    finally:
        p5.load_settings = orig_load
        p5bt._SIGNAL_CACHE.clear()

    bench = p5bt.equal_weight_benchmark(dl, SMALL_CAPITAL)
    bench["label"], bench["capital"] = "全市场等权基准(无费用)", SMALL_CAPITAL
    results.append(bench)

    header = (f"{'配置':<22} {'期末净值':>12} {'总收益':>10} {'年化':>10} {'最大回撤':>10} "
              f"{'夏普':>6} {'胜率':>8} {'盈亏比':>7} {'交易':>5} {'平均持有':>7}")
    lines = [f"P5 小资金口径回测对比  区间 {args.start} ~ {end}",
             "口径: T+1开盘执行/涨跌停限制/佣金万2.5(最低5元)/印花万5/滑点千1/大盘择时启用",
             "", header, "-" * len(header)]
    lines += [fmt_row(r) for r in results]

    # 卖出原因分布 (B 与 C)
    for r in results:
        if r["label"].startswith(("B ", "C ")):
            reasons = r["metrics"].get("reasons", {})
            if reasons:
                rs = ", ".join(f"{k}:{v['count']}笔(均{v['avg_ret']:+.1f}%)" for k, v in reasons.items())
                lines.append(f"\n[{r['label']}] 卖出原因: {rs}")

    text = "\n".join(lines)
    print("\n" + text)
    ensure_runtime_directories()
    out = os.path.join(REPORTS_DIR, "小资金回测对比.txt")
    with open(out, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print(f"\n已写入 {out}")


if __name__ == "__main__":
    main()
