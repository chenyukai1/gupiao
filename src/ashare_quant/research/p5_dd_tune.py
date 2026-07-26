# -*- coding: utf-8 -*-
"""P5 long-window verification + drawdown-oriented param compare.

Usage:
  python -m ashare_quant.research.p5_dd_tune
  or: python research/p5_dd_tune.py  (if path set)
"""
from __future__ import annotations

import os
import sys
import time
from datetime import datetime

# allow `python research/p5_dd_tune.py`
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from ashare_quant.backtesting import classic as backtest
from ashare_quant.backtesting.classic import DataLoader, IndicatorEngine, INITIAL_CAPITAL
from ashare_quant.backtesting import p5 as p5bt
from ashare_quant.config.paths import REPORTS_DIR, ensure_runtime_directories
from ashare_quant.strategies.p5 import P5_PARAMS


def _cfg(label, **over):
    p = dict(P5_PARAMS)
    p.update(over)
    return label, p


CONFIGS = [
    _cfg("baseline"),
    _cfg("pf0.80", position_fraction=0.80),
    _cfg("pf0.80_exp0.70", position_fraction=0.80, max_gross_exposure=0.70),
    _cfg("break_-6", ma20_break_pct=-6.0),
    _cfg("trail_8/10", trail_arm_pct=8.0, trail_stop_pct=-10.0),
    _cfg("style_gap10_pos4", style_fail_gap=10.0, style_fail_max_pos=4),
    _cfg("volstop_-6x2.5", vol_stop_pct=-6.0, vol_stop_ratio=2.5),
    # 温和组合: 略降仓位 + 稍早锁利 + 稍紧破位, 不碰已被否决的 SL-10 硬砍
    _cfg(
        "combo_mild_dd",
        position_fraction=0.82,
        max_gross_exposure=0.72,
        trail_arm_pct=8.0,
        trail_stop_pct=-11.0,
        ma20_break_pct=-6.5,
        style_fail_gap=12.0,
        style_fail_max_pos=4,
    ),
    # 更偏防守: 参考历史风险优先配置, 但不过度到 0.55
    _cfg(
        "defensive",
        position_fraction=0.70,
        max_gross_exposure=0.65,
        trail_arm_pct=8.0,
        trail_stop_pct=-10.0,
        ma20_break_pct=-6.0,
        style_fail_gap=10.0,
        style_fail_max_pos=4,
    ),
]


def _score(m):
    """Prefer lower DD with acceptable return: Calmar first, then Sharpe, then return."""
    ret = float(m.get("total_return") or 0)
    dd = abs(float(m.get("max_drawdown") or 0))
    sharpe = float(m.get("sharpe") or 0)
    calmar = float(m.get("calmar") or 0)
    # hard floor: refuse configs that collapse return too much vs baseline later
    return (calmar, sharpe, ret, -dd)


def run():
    start_long = "2024-01-02"
    end = p5bt.latest_trade_date()
    periods = [
        (start_long, end),
        ("2025-01-02", end),
    ]
    capital = 1_000_000.0
    warmup = f"{int(start_long[:4]) - 1}-07-01"

    print("=" * 100)
    print("  P5 长窗验证 + 回撤控制扫描")
    print("=" * 100)
    print(f"  end={end}  capital={capital:,.0f}")
    print(f"  periods={periods}")
    print(f"  configs={len(CONFIGS)}")
    print()

    t0 = time.time()
    print("[Phase 1] load")
    dl = DataLoader(backtest.DB_PATH, start_long, end, warmup)
    dl.load()
    print("[Phase 2] indicators")
    ie = IndicatorEngine(dl)
    ie.precompute_all()

    rows = []
    print("[Phase 3] configs")
    for pi, (ps, pe) in enumerate(periods, 1):
        plabel = f"{ps[:7]}~{pe[:7]}"
        pdl = p5bt.make_period_loader(dl, ps, pe)
        print(f"\n── period {plabel} ──")
        for i, (label, params) in enumerate(CONFIGS, 1):
            # clear signal cache so buy-filter param changes never leak
            p5bt._SIGNAL_CACHE.clear()
            eng = p5bt.P5Backtester(
                pdl, ie, capital, params=params,
                use_stops=True, use_buy_trigger=True, label=label,
            )
            res = eng.run()
            m = res["metrics"]
            rows.append((plabel, label, m))
            print(
                f"  [{i}/{len(CONFIGS)}] {label:<18} "
                f"ret={m.get('total_return', 0):>+7.2f}%  "
                f"dd={m.get('max_drawdown', 0):>+7.2f}%  "
                f"sharpe={m.get('sharpe', 0):>5.2f}  "
                f"calmar={m.get('calmar', 0):>5.2f}  "
                f"trades={m.get('trades', 0):>3}"
            )

    # summary tables
    ensure_runtime_directories()
    out = os.path.join(REPORTS_DIR, f"P5回撤控制扫描_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt")
    lines = []
    lines.append(f"P5 长窗验证 + 回撤控制扫描  end={end}")
    lines.append(f"生成: {datetime.now().isoformat(timespec='seconds')}")
    lines.append("")
    for plabel in sorted({r[0] for r in rows}):
        lines.append("=" * 100)
        lines.append(f"周期 {plabel}")
        lines.append(
            f"{'配置':<20} {'收益%':>8} {'年化%':>8} {'回撤%':>8} "
            f"{'夏普':>7} {'Calmar':>7} {'胜率%':>7} {'交易':>5}"
        )
        lines.append("-" * 100)
        subset = [r for r in rows if r[0] == plabel]
        base = next((r for r in subset if r[1] == "baseline"), None)
        base_ret = float(base[2].get("total_return") or 0) if base else 0
        base_dd = abs(float(base[2].get("max_drawdown") or 0)) if base else 0
        for _, label, m in subset:
            lines.append(
                f"{label:<20} {m.get('total_return', 0):>+8.2f} {m.get('ann_return', 0):>+8.2f} "
                f"{m.get('max_drawdown', 0):>+8.2f} {m.get('sharpe', 0):>7.2f} "
                f"{m.get('calmar', 0):>7.2f} {m.get('win_rate', 0):>7.1f} {m.get('trades', 0):>5}"
            )
        # pick recommendation on long window only later
        lines.append("")
        # candidates: DD improved by >=1.5pp AND return keep >= 70% of baseline
        cands = []
        for _, label, m in subset:
            if label == "baseline":
                continue
            ret = float(m.get("total_return") or 0)
            dd = abs(float(m.get("max_drawdown") or 0))
            if base_ret > 0 and ret < base_ret * 0.70:
                continue
            if base_ret <= 0 and ret < base_ret - 5:
                continue
            if dd > base_dd - 1.0:  # need at least ~1pp better DD
                continue
            cands.append((_, label, m, _score(m)))
        if cands:
            cands.sort(key=lambda x: x[3], reverse=True)
            best = cands[0]
            lines.append(
                f"本周期候选最优: {best[1]}  "
                f"ret={best[2].get('total_return'):+.2f}% dd={best[2].get('max_drawdown'):+.2f}% "
                f"sharpe={best[2].get('sharpe'):.2f} calmar={best[2].get('calmar'):.2f}"
            )
        else:
            lines.append("本周期无满足「回撤至少改善1pp 且收益保留>=70%」的候选。")
        lines.append("")

    # cross-period recommendation using long window primary
    long_label = f"{start_long[:7]}~{end[:7]}"
    long_rows = [r for r in rows if r[0] == long_label]
    base = next((r for r in long_rows if r[1] == "baseline"), None)
    rec = None
    if base:
        base_ret = float(base[2].get("total_return") or 0)
        base_dd = abs(float(base[2].get("max_drawdown") or 0))
        cands = []
        for _, label, m in long_rows:
            if label == "baseline":
                continue
            ret = float(m.get("total_return") or 0)
            dd = abs(float(m.get("max_drawdown") or 0))
            if base_ret > 0 and ret < base_ret * 0.75:
                continue
            if dd > base_dd - 1.0:
                continue
            cands.append((label, m, _score(m)))
        if cands:
            cands.sort(key=lambda x: x[2], reverse=True)
            rec = cands[0]
    lines.append("=" * 100)
    if rec:
        lines.append(
            f"推荐落地: {rec[0]}  (长窗) ret={rec[1].get('total_return'):+.2f}% "
            f"dd={rec[1].get('max_drawdown'):+.2f}% sharpe={rec[1].get('sharpe'):.2f}"
        )
        # dump params deltas
        base_p = dict(P5_PARAMS)
        # find params
        params = dict(next(p for n, p in CONFIGS if n == rec[0]))
        deltas = {k: params[k] for k in params if base_p.get(k) != params.get(k)}
        lines.append(f"参数差量: {deltas}")
    else:
        lines.append("推荐落地: 保持 baseline (扫描未找到稳定占优的回撤配置)")
    lines.append(f"总耗时: {(time.time()-t0)/60:.1f} 分钟")

    text = "\n".join(lines)
    print("\n" + text)
    with open(out, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print(f"\n报告: {out}")
    return out


if __name__ == "__main__":
    run()
