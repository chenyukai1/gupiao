# -*- coding: utf-8 -*-
"""P5影子盘月收益目标优化器。

第一目标是提高自然月收益达到指定门槛的月份数量。任何候选若超过
最大回撤约束，均不得进入优胜配置；脚本不会承诺或伪造月月达标。
"""

import argparse
import copy
import os
import sqlite3
from collections import OrderedDict
from itertools import product
from statistics import mean

from ashare_quant.config.paths import REPORTS_DIR


def monthly_returns(nav_history, initial_capital):
    """把连续净值拆成自然月收益，月初基准为上月末净值。"""
    months = OrderedDict()
    previous_nav = float(initial_capital)
    for date, nav in nav_history:
        month = date[:7]
        nav = float(nav)
        if month not in months:
            months[month] = {
                "month": month,
                "start_date": date,
                "start_nav": previous_nav,
                "end_date": date,
                "end_nav": nav,
            }
        months[month]["end_date"] = date
        months[month]["end_nav"] = nav
        previous_nav = nav

    rows = []
    for item in months.values():
        start_nav = item["start_nav"]
        item = dict(item)
        item["return_pct"] = (
            (item["end_nav"] / start_nav - 1) * 100 if start_nav else 0.0
        )
        rows.append(item)
    return rows


def score_candidate(monthly_rets, max_drawdown, target=10.0,
                    drawdown_limit=15.0, total_return=0.0):
    """按约束、达标月份数、月均收益等顺序为候选配置评分。"""
    values = [float(x) for x in monthly_rets]
    target_count = sum(1 for value in values if value >= target)
    month_count = len(values)
    avg_monthly = mean(values) if values else 0.0
    min_monthly = min(values) if values else 0.0
    hit_rate = target_count / month_count if month_count else 0.0
    eligible = float(max_drawdown) >= -abs(float(drawdown_limit))
    sort_key = (
        1 if eligible else 0,
        target_count,
        hit_rate,
        avg_monthly,
        min_monthly,
        float(total_return),
    )
    return {
        "eligible": eligible,
        "target_count": target_count,
        "month_count": month_count,
        "hit_rate": hit_rate,
        "avg_monthly": avg_monthly,
        "min_monthly": min_monthly,
        "sort_key": sort_key,
    }


def build_candidates():
    """收益优先但仍受回撤约束的72组影子盘候选参数。"""
    candidates = []
    market_modes = ((True, 30), (True, 45), (True, 60), (False, 30))
    for max_positions, position_fraction, market_mode, weeks in product(
            (4, 5, 6), (0.70, 0.85, 1.00), market_modes, (4, 6)):
        market_exit, market_ma_window = market_mode
        candidates.append({
            "max_positions": max_positions,
            "position_fraction": position_fraction,
            "market_exit": market_exit,
            "market_ma_window": market_ma_window,
            "rebalance_mode": "adaptive",
            "adaptive_rebalance_min_weeks": 4,
            "adaptive_rebalance_max_weeks": weeks,
            "adaptive_empty_rebalance": False,
        })
    return candidates


def load_equal_weight_nav(db_path, start, end):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT date, AVG(pct_change) FROM kline_daily "
            "WHERE date>=? AND date<=? GROUP BY date ORDER BY date",
            (start, end),
        ).fetchall()
    finally:
        conn.close()
    nav = 1.0
    result = {}
    for date, pct_change in rows:
        nav *= 1 + (pct_change or 0) / 100
        result[date] = nav
    return result


def run_candidate(dl, ie, capital, base_params, overrides,
                  market_filters, eq_nav, target, drawdown_limit, label):
    from ashare_quant.backtesting import p5 as p5bt

    params = dict(base_params)
    params.update(overrides)
    ma_window = int(params.get("market_ma_window", 60) or 60)
    result = p5bt.P5Backtester(
        dl,
        ie,
        capital,
        params=params,
        use_stops=True,
        use_buy_trigger=True,
        market_ok=market_filters[ma_window],
        eq_nav=eq_nav,
        label=label,
    ).run()
    metrics = result["metrics"]
    month_rows = monthly_returns(result["nav_history"], capital)
    month_values = [row["return_pct"] for row in month_rows]
    score = score_candidate(
        month_values,
        metrics.get("max_drawdown", 0),
        target,
        drawdown_limit,
        metrics.get("total_return", 0),
    )
    return {
        "label": label,
        "params": params,
        "overrides": dict(overrides),
        "metrics": metrics,
        "months": month_rows,
        "score": score,
    }


def slice_loader(dl, start, end):
    sliced = copy.copy(dl)
    sliced.trade_dates = [date for date in dl.trade_dates if start <= date <= end]
    return sliced


def format_config(overrides):
    exit_text = (
        f"exitMA{overrides['market_ma_window']}"
        if overrides["market_exit"] else
        f"holdMA{overrides['market_ma_window']}"
    )
    return (
        f"{overrides['max_positions']}只/仓位{overrides['position_fraction']:.0%}/"
        f"{exit_text}/{overrides['adaptive_rebalance_max_weeks']}周"
    )


def validation_summary(result_rows, drawdown_limit):
    returns = [float(row["total_return"]) for row in result_rows]
    drawdowns = [float(row["max_drawdown"]) for row in result_rows]
    return {
        "worst_return": min(returns),
        "avg_return": mean(returns),
        "worst_drawdown": min(drawdowns),
        "avg_drawdown": mean(drawdowns),
        "eligible": min(returns) > 0 and min(drawdowns) >= -abs(drawdown_limit),
    }


def write_report(path, start, end, target, drawdown_limit, baseline,
                 ranked, validations):
    lines = [
        f"P5月收益{target:g}%目标优化",
        f"区间: {start} ~ {end}",
        f"硬约束: 最大回撤不超过 {drawdown_limit:g}%",
        "评分优先级: 回撤合格 -> 达标月份数 -> 达标率 -> 月均 -> 最低月 -> 总收益",
        "",
        "===== 当前基线 =====",
    ]
    bm = baseline["metrics"]
    bs = baseline["score"]
    lines.append(
        f"总收益 {bm['total_return']:+.2f}%  最大回撤 {bm['max_drawdown']:+.2f}%  "
        f"交易 {bm['trades']}  月达标 {bs['target_count']}/{bs['month_count']} "
        f"({bs['hit_rate']:.1%})  月均 {bs['avg_monthly']:+.2f}%  "
        f"最低月 {bs['min_monthly']:+.2f}%"
    )
    lines.extend([
        "",
        "===== 完整窗口候选排名 =====",
        "名次  配置                              合格  达标月    达标率   月均%   最低月%   总收益%   回撤%  交易",
        "-" * 112,
    ])
    for index, row in enumerate(ranked, 1):
        score = row["score"]
        metrics = row["metrics"]
        lines.append(
            f"{index:>3}  {row['label']:<34} "
            f"{'是' if score['eligible'] else '否':>2}  "
            f"{score['target_count']:>2}/{score['month_count']:<2}  "
            f"{score['hit_rate']:>7.1%}  {score['avg_monthly']:>+7.2f}  "
            f"{score['min_monthly']:>+8.2f}  {metrics['total_return']:>+8.2f}  "
            f"{metrics['max_drawdown']:>+7.2f}  {metrics['trades']:>4}"
        )

    lines.extend(["", "===== 前5名五起点复核 ====="])
    for item in validations:
        summary = item["summary"]
        lines.append(
            f"{item['label']}: {'通过' if summary['eligible'] else '不通过'} | "
            f"最差收益 {summary['worst_return']:+.2f}%  平均收益 {summary['avg_return']:+.2f}%  "
            f"最差回撤 {summary['worst_drawdown']:+.2f}%"
        )
        for row in item["starts"]:
            lines.append(
                f"  {row['start']}: 收益 {row['total_return']:+.2f}%  "
                f"回撤 {row['max_drawdown']:+.2f}%  交易 {row['trades']}"
            )

    eligible = [item for item in validations if item["summary"]["eligible"]]
    winner = eligible[0] if eligible else None
    lines.extend(["", "===== 结论 ====="])
    best = ranked[0]
    best_score = best["score"]
    if best_score["target_count"] == best_score["month_count"]:
        lines.append(f"找到全部自然月达到 {target:g}% 的完整窗口候选。")
    else:
        lines.append(
            f"没有找到月月达到 {target:g}% 的配置；完整窗口最优仅 "
            f"{best_score['target_count']}/{best_score['month_count']} 个月达标。"
        )
    if winner:
        lines.append(f"五起点约束内优胜配置: {winner['label']}")
        lines.append(f"建议参数: {winner['overrides']}")
    else:
        lines.append("前5名均未通过五起点正收益与15%回撤约束，不建议改生产参数。")
    lines.append("本报告是历史回测结果，不构成收益保证。")

    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as report_file:
        report_file.write("\n".join(lines) + "\n")
    return winner


def main():
    parser = argparse.ArgumentParser(description="P5月收益目标优化")
    parser.add_argument("--start", default="2024-01-02")
    parser.add_argument("--end", default=None)
    parser.add_argument("--target", type=float, default=10.0)
    parser.add_argument("--max-drawdown", type=float, default=15.0)
    parser.add_argument("--top", type=int, default=5)
    args = parser.parse_args()

    from ashare_quant.backtesting import classic as backtest
    from ashare_quant.backtesting import p5 as p5bt
    from ashare_quant.backtesting.classic import DataLoader, IndicatorEngine
    from ashare_quant.portfolios import p5_shadow as sp
    from ashare_quant.strategies import p5

    end = args.end or p5bt.latest_trade_date()
    warmup = f"{int(args.start[:4]) - 1}-01-01"
    capital = sp.configured_capital()
    base_params = dict(p5.effective_params(), max_positions=sp.configured_max_positions())
    baseline_overrides = {
        key: base_params[key] for key in (
            "max_positions", "position_fraction", "market_exit",
            "market_ma_window", "rebalance_mode",
            "adaptive_rebalance_min_weeks", "adaptive_rebalance_max_weeks",
            "adaptive_empty_rebalance",
        )
    }

    print("=" * 96)
    print(f"P5月收益{args.target:g}%目标优化  {args.start} ~ {end}")
    print(f"候选72组  最大回撤约束 {args.max_drawdown:g}%  本金 {capital:.2f}")
    print("=" * 96)
    print("[1/4] 加载数据与预计算指标...", flush=True)
    dl = DataLoader(backtest.DB_PATH, args.start, end, warmup)
    dl.load()
    ie = IndicatorEngine(dl)
    ie.precompute_all()
    eq_nav = load_equal_weight_nav(backtest.DB_PATH, warmup, end)

    print("[2/4] 计算大盘过滤...", flush=True)
    market_filters = {
        window: p5bt.load_market_filter(backtest.DB_PATH, ma_window=window)
        for window in (30, 45, 60)
    }

    print("[3/4] 运行完整窗口候选...", flush=True)
    p5bt._SIGNAL_CACHE.clear()
    baseline = run_candidate(
        dl, ie, capital, base_params, baseline_overrides,
        market_filters, eq_nav, args.target, args.max_drawdown, "当前基线",
    )
    results = []
    for index, overrides in enumerate(build_candidates(), 1):
        label = format_config(overrides)
        row = run_candidate(
            dl, ie, capital, base_params, overrides,
            market_filters, eq_nav, args.target, args.max_drawdown, label,
        )
        results.append(row)
        score = row["score"]
        metrics = row["metrics"]
        print(
            f"  [{index:02d}/72] {label:<34} "
            f"达标{score['target_count']:>2}/{score['month_count']} "
            f"月均{score['avg_monthly']:+.2f}% "
            f"收益{metrics['total_return']:+.2f}% 回撤{metrics['max_drawdown']:+.2f}%",
            flush=True,
        )
    ranked = sorted(results, key=lambda row: row["score"]["sort_key"], reverse=True)

    print("[4/4] 前5名五起点复核...", flush=True)
    starts = ["2024-01-02", "2024-07-01", "2025-01-02", "2025-07-01", "2026-01-02"]
    validations = []
    for candidate in ranked[:max(1, args.top)]:
        start_rows = []
        for start in starts:
            sliced = slice_loader(dl, start, end)
            checked = run_candidate(
                sliced, ie, capital, base_params, candidate["overrides"],
                market_filters, eq_nav, args.target, args.max_drawdown,
                candidate["label"],
            )
            metrics = checked["metrics"]
            start_rows.append({
                "start": start,
                "total_return": float(metrics["total_return"]),
                "max_drawdown": float(metrics["max_drawdown"]),
                "trades": int(metrics["trades"]),
            })
        validations.append({
            "label": candidate["label"],
            "overrides": candidate["overrides"],
            "starts": start_rows,
            "summary": validation_summary(start_rows, args.max_drawdown),
        })

    report_path = os.path.join(
        REPORTS_DIR,
        f"P5月收益10目标优化_{end.replace('-', '')}.txt",
    )
    winner = write_report(
        report_path, args.start, end, args.target, args.max_drawdown,
        baseline, ranked, validations,
    )
    print(f"报告: {report_path}")
    if winner:
        print(f"五起点约束内优胜: {winner['label']}")
        print(f"参数: {winner['overrides']}")
    else:
        print("没有候选通过五起点约束，不建议改生产参数。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
