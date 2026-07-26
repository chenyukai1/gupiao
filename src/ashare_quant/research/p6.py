# -*- coding: utf-8 -*-
"""P6数据驱动多因子策略的训练、验证、留出与成本压力研究。"""

import argparse
import gc
import hashlib
import json
import os
from itertools import product
from statistics import mean

from ashare_quant.config.paths import REPORTS_DIR, ensure_runtime_directories
from ashare_quant.research.p5_monthly_optimize import monthly_returns


TARGET_MONTHLY_RETURN = 10.0
MAX_DRAWDOWN = 15.0
CAPITAL = 20_000.0


def build_validation_configs(model):
    configs = []
    for max_positions, weeks, ma_window, fraction, use_stops in product(
            (5, 6, 8), (4, 6), (120, 180, 240),
            (0.70, 0.85, 1.00), (False, True)):
        configs.append({
            "model": model,
            "max_positions": max_positions,
            "rebalance_weeks": weeks,
            "market_ma_window": ma_window,
            "position_fraction": fraction,
            "use_stops": use_stops,
        })
    return configs


def research_score(total_return, max_drawdown, sharpe, monthly_rets,
                   yearly_rets, target=TARGET_MONTHLY_RETURN,
                   drawdown_limit=MAX_DRAWDOWN):
    values = [float(x) for x in monthly_rets]
    years = {str(k): float(v) for k, v in yearly_rets.items()}
    positive_years = sum(1 for value in years.values() if value > 0)
    target_count = sum(1 for value in values if value >= target)
    avg_monthly = mean(values) if values else 0.0
    min_monthly = min(values) if values else 0.0
    eligible = float(max_drawdown) >= -abs(drawdown_limit) and float(total_return) > 0
    return {
        "eligible": eligible,
        "positive_years": positive_years,
        "year_count": len(years),
        "target_count": target_count,
        "month_count": len(values),
        "avg_monthly": avg_monthly,
        "min_monthly": min_monthly,
        "sort_key": (
            1 if eligible else 0,
            positive_years,
            target_count,
            avg_monthly,
            min_monthly,
            float(sharpe),
            float(total_return),
        ),
    }


def config_key(config):
    return json.dumps(config, ensure_ascii=False, sort_keys=True)


def config_label(config):
    return (
        f"{config['model']}/{config['max_positions']}只/"
        f"{config['position_fraction']:.0%}/MA{config['market_ma_window']}/"
        f"{config['rebalance_weeks']}周/"
        f"{'止损' if config['use_stops'] else '月调'}"
    )


def make_params(config):
    from ashare_quant.strategies.p5 import P5_PARAMS

    params = dict(P5_PARAMS)
    max_positions = int(config["max_positions"])
    params.update({
        "max_positions": max_positions,
        "max_per_industry": 1,
        "skip_top_n": 0,
        "rebalance_mode": "auto",
        "rebalance_weeks": int(config["rebalance_weeks"]),
        "position_fraction": float(config["position_fraction"]),
        "market_exit": True,
        "market_ma_window": int(config["market_ma_window"]),
        "hold_rank_buffer": max_positions * 2,
        "rank_exit_keep_min_profit_pct": 999.0,
        "rank_exit_ma20_buffer_pct": -999.0,
        "budget_tolerance": 1.0,
        "_research_capital": CAPITAL,
    })
    return params


def make_signal_provider(model, shared_cache, min_average_amount=20_000_000.0):
    from ashare_quant.strategies import p6

    def provider(ie, dl, date, params):
        max_positions = int(params["max_positions"])
        fraction = float(params.get("position_fraction", 1.0) or 1.0)
        slot_budget = (
            float(params.get("_research_capital", CAPITAL)) /
            max_positions * fraction
        )
        key = (model, date, round(slot_budget, 2), params.get("max_per_industry", 1))
        if key in shared_cache:
            return shared_cache[key]
        indicators = ie.get_indicators(date)
        ranked = p6.rank_candidates(
            indicators,
            dl.name_map,
            dl.ind_map,
            model=model,
            top_n=0,
            max_per_industry=int(params.get("max_per_industry", 1) or 1),
            slot_budget=slot_budget,
            min_average_amount=min_average_amount,
        )
        trigger = {row["代码"]: (True, "P6多因子") for row in ranked}
        shared_cache[key] = (ranked, trigger)
        return ranked, trigger

    return provider


def run_segment(period_name, start, end, configs, cost_multipliers=(1.0,)):
    from ashare_quant.backtesting import classic as backtest
    from ashare_quant.backtesting import p5 as p5bt
    from ashare_quant.backtesting.classic import DataLoader, IndicatorEngine

    cache_payload = {
        "version": 1,
        "period": period_name,
        "start": start,
        "end": end,
        "configs": configs,
        "cost_multipliers": list(cost_multipliers),
    }
    digest = hashlib.sha256(
        json.dumps(cache_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:12]
    cache_dir = os.path.join(REPORTS_DIR, ".p6_cache")
    cache_path = os.path.join(cache_dir, f"{period_name}_{digest}.json")
    if os.path.exists(cache_path):
        with open(cache_path, encoding="utf-8") as cache_file:
            cached = json.load(cache_file)
        print(f"\n{period_name}: 复用检查点 {cache_path}", flush=True)
        return cached

    warmup = f"{int(start[:4]) - 1}-01-01"
    print(f"\n{'=' * 96}\n{period_name}: {start} ~ {end}\n{'=' * 96}", flush=True)
    dl = DataLoader(backtest.DB_PATH, start, end, warmup, data_end=end)
    dl.load()
    ie = IndicatorEngine(dl)
    ie.precompute_all()
    ma_windows = sorted({int(config["market_ma_window"]) for config in configs})
    market_filters = {
        window: p5bt.load_market_filter(backtest.DB_PATH, ma_window=window)
        for window in ma_windows
    }
    shared_signal_cache = {}
    rows = []
    total_runs = len(configs) * len(cost_multipliers)
    run_index = 0
    for config in configs:
        params = make_params(config)
        provider = make_signal_provider(config["model"], shared_signal_cache)
        for cost_multiplier in cost_multipliers:
            run_index += 1
            engine = p5bt.P5Backtester(
                dl,
                ie,
                CAPITAL,
                params=params,
                use_stops=bool(config["use_stops"]),
                use_buy_trigger=False,
                label=config_label(config),
                market_ok=market_filters[int(config["market_ma_window"])],
                eq_nav=None,
                signal_provider=provider,
                cost_multiplier=cost_multiplier,
            )
            result = engine.run()
            metrics = result["metrics"]
            month_rows = monthly_returns(result["nav_history"], CAPITAL)
            month_values = [row["return_pct"] for row in month_rows]
            score = research_score(
                metrics["total_return"],
                metrics["max_drawdown"],
                metrics["sharpe"],
                month_values,
                {period_name: metrics["total_return"]},
            )
            row = {
                "period": period_name,
                "config": dict(config),
                "key": config_key(config),
                "label": config_label(config),
                "cost_multiplier": cost_multiplier,
                "metrics": metrics,
                "monthly": month_values,
                "score": score,
            }
            rows.append(row)
            print(
                f"  [{run_index:03d}/{total_runs}] {row['label']:<48} "
                f"成本x{cost_multiplier:g} 收益{metrics['total_return']:+.2f}% "
                f"回撤{metrics['max_drawdown']:+.2f}% 交易{metrics['trades']}",
                flush=True,
            )
    del ie, dl
    gc.collect()
    os.makedirs(cache_dir, exist_ok=True)
    with open(cache_path, "w", encoding="utf-8") as cache_file:
        json.dump(rows, cache_file, ensure_ascii=False)
    return rows


def aggregate_periods(rows, target=TARGET_MONTHLY_RETURN,
                      drawdown_limit=MAX_DRAWDOWN):
    grouped = {}
    for row in rows:
        item = grouped.setdefault(row["key"], {
            "config": row["config"],
            "label": row["label"],
            "periods": [],
        })
        item["periods"].append(row)
    aggregates = []
    for item in grouped.values():
        periods = item["periods"]
        period_returns = {row["period"]: row["metrics"]["total_return"] for row in periods}
        monthly_values = [value for row in periods for value in row["monthly"]]
        avg_return = mean(period_returns.values())
        worst_drawdown = min(row["metrics"]["max_drawdown"] for row in periods)
        avg_sharpe = mean(row["metrics"]["sharpe"] for row in periods)
        score = research_score(
            avg_return,
            worst_drawdown,
            avg_sharpe,
            monthly_values,
            period_returns,
            target,
            drawdown_limit,
        )
        aggregates.append({
            **item,
            "avg_return": avg_return,
            "worst_return": min(period_returns.values()),
            "worst_drawdown": worst_drawdown,
            "avg_sharpe": avg_sharpe,
            "trades": sum(row["metrics"]["trades"] for row in periods),
            "score": score,
        })
    return sorted(aggregates, key=lambda item: item["score"]["sort_key"], reverse=True)


def plateau_counts(ranked):
    """统计相同结构下仓位邻域中合格且为正的配置数量。"""
    family = {}
    for item in ranked:
        config = item["config"]
        key = (
            config["model"], config["max_positions"], config["rebalance_weeks"],
            config["market_ma_window"], config["use_stops"],
        )
        if item["score"]["eligible"]:
            family[key] = family.get(key, 0) + 1
    for item in ranked:
        config = item["config"]
        key = (
            config["model"], config["max_positions"], config["rebalance_weeks"],
            config["market_ma_window"], config["use_stops"],
        )
        item["fraction_plateau"] = family.get(key, 0)
    return ranked


def report_table(lines, title, ranked, limit=20):
    lines.extend([
        "",
        f"===== {title} =====",
        "名次 配置                                             正期  达标月  月均%  最低月%  平均收益%  最差收益%  最差回撤%  交易  平台",
        "-" * 126,
    ])
    for index, item in enumerate(ranked[:limit], 1):
        score = item["score"]
        lines.append(
            f"{index:>3} {item['label']:<48} "
            f"{score['positive_years']:>2}/{score['year_count']:<2} "
            f"{score['target_count']:>2}/{score['month_count']:<2} "
            f"{score['avg_monthly']:>+7.2f} {score['min_monthly']:>+8.2f} "
            f"{item['avg_return']:>+9.2f} {item['worst_return']:>+9.2f} "
            f"{item['worst_drawdown']:>+9.2f} {item['trades']:>4} "
            f"{item.get('fraction_plateau', 0):>2}/3"
        )


def write_report(path, training, chosen_model, validation, holdout_rows):
    lines = [
        "P6数据驱动多因子研究",
        "训练: 2021-2023  验证: 2024-2025  留出: 2026至今",
        "约束: 不加杠杆、2万元、最大回撤15%、真实A股成交约束",
        "月收益10%仅作达标率统计，不作保证。",
    ]
    report_table(lines, "训练期模型比较", training, 10)
    lines.append(f"\n训练期锁定模型: {chosen_model}")
    report_table(lines, "验证期参数邻域", validation, 25)

    lines.extend(["", "===== 2026留出与2倍成本 ====="])
    by_key = {}
    for row in holdout_rows:
        by_key.setdefault(row["key"], []).append(row)
    survivors = []
    for item in validation[:5]:
        rows = by_key.get(config_key(item["config"]), [])
        normal = next((row for row in rows if row["cost_multiplier"] == 1.0), None)
        stressed = next((row for row in rows if row["cost_multiplier"] == 2.0), None)
        if not normal or not stressed:
            continue
        nm, sm = normal["metrics"], stressed["metrics"]
        passed = (
            nm["total_return"] > 0 and nm["max_drawdown"] >= -MAX_DRAWDOWN and
            sm["total_return"] > 0 and sm["max_drawdown"] >= -MAX_DRAWDOWN and
            item.get("fraction_plateau", 0) >= 2
        )
        lines.append(
            f"{item['label']}: {'通过' if passed else '不通过'} | "
            f"正常 收益{nm['total_return']:+.2f}% 回撤{nm['max_drawdown']:+.2f}% 交易{nm['trades']} | "
            f"2倍成本 收益{sm['total_return']:+.2f}% 回撤{sm['max_drawdown']:+.2f}%"
        )
        if passed:
            survivors.append((item, normal, stressed))

    lines.extend(["", "===== 决策 ====="])
    if survivors:
        winner = survivors[0][0]
        total_trades = winner["trades"] + survivors[0][1]["metrics"]["trades"]
        if total_trades < 30:
            lines.append(
                f"候选通过收益/回撤/成本，但总交易样本仅{total_trades}笔，低于30笔最低门槛；"
                "结论为继续影子研究，不上线。"
            )
        else:
            lines.append(f"可进入独立P6影子盘候选: {winner['label']}")
        lines.append(f"候选参数: {winner['config']}")
    else:
        lines.append("没有配置同时通过验证、2026留出、2倍成本和参数平台测试，否决上线。")
    lines.append("研究阶段未修改P5生产参数或影子盘历史。")

    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as file_obj:
        file_obj.write("\n".join(lines) + "\n")


def main():
    parser = argparse.ArgumentParser(description="P6数据驱动多因子研究")
    parser.add_argument("--end", default=None)
    args = parser.parse_args()

    from ashare_quant.backtesting import p5 as p5bt

    end = args.end or p5bt.latest_trade_date()
    training_configs = [
        {
            "model": model,
            "max_positions": 6,
            "rebalance_weeks": 4,
            "market_ma_window": 180,
            "position_fraction": 0.85,
            "use_stops": False,
        }
        for model in ("balanced", "defensive", "quality_momentum")
    ]
    training_rows = []
    for name, start, stop in (
            ("2021", "2021-01-04", "2021-12-31"),
            ("2022", "2022-01-04", "2022-12-30"),
            ("2023", "2023-01-03", "2023-12-29")):
        training_rows.extend(run_segment(name, start, stop, training_configs))
    training = plateau_counts(aggregate_periods(training_rows))
    chosen_model = training[0]["config"]["model"]
    print(f"\n训练期锁定模型: {chosen_model}", flush=True)

    validation_configs = build_validation_configs(chosen_model)
    validation_rows = []
    for name, start, stop in (
            ("2024", "2024-01-02", "2024-12-31"),
            ("2025", "2025-01-02", "2025-12-31")):
        validation_rows.extend(run_segment(name, start, stop, validation_configs))
    validation = plateau_counts(aggregate_periods(validation_rows))

    top_configs = [item["config"] for item in validation[:5]]
    holdout_rows = run_segment(
        "2026",
        "2026-01-05",
        end,
        top_configs,
        cost_multipliers=(1.0, 2.0),
    )
    report_path = os.path.join(
        REPORTS_DIR,
        f"P6数据驱动研究_{end.replace('-', '')}.txt",
    )
    write_report(report_path, training, chosen_model, validation, holdout_rows)
    print(f"\n报告: {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
