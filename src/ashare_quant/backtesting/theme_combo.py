# -*- coding: utf-8 -*-
"""题材因子 × P5 组合验证

验证「H-题材」能否提升盈利:
  1. P5 默认 (对照)
  2. 纯题材排名 + P5 卖点/调仓
  3. P5 选股 ∩ 风口行业过滤
  4. P5 选股 + 题材加分重排
  5. 多题材命中加权 (TH1/TH2/TH5/TH6 票数)

用法:
  python -m ashare_quant theme-backtest
  python -m ashare_quant theme-backtest --start 2024-01-02 --capital 100000
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections import defaultdict
from datetime import datetime

try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass

from ashare_quant.backtesting import classic as backtest
from ashare_quant.backtesting import p5 as p5bt
from ashare_quant.backtesting.classic import DataLoader, IndicatorEngine, INITIAL_CAPITAL
from ashare_quant.backtesting.p5 import (
    P5Backtester, load_market_filter, load_index_momentum,
    calc_metrics, equal_weight_benchmark, latest_trade_date, make_period_loader,
)
from ashare_quant.config.paths import REPORTS_DIR, ensure_runtime_directories
from ashare_quant.strategies import auction_theme as th
from ashare_quant.strategies import p5
from ashare_quant.strategies.factors import safe_num
from ashare_quant.strategies.p5 import P5_PARAMS

ensure_runtime_directories()

# 信号缓存: (mode, date, param_key) -> (ranked, trigger)
_CACHE = {}


def _pk(params):
    return tuple(params.get(k) for k in (
        "max_per_industry", "exclude_chinext", "exclude_star",
        "buy_max_chg_pct", "buy_max_3d_chg_pct", "buy_max_5d_chg_pct",
        "skip_top_n",
    ))


def _p5_ranked(ie, dl, d, params):
    index_mom = load_index_momentum(backtest.DB_PATH)
    indicators = ie.get_indicators(d)
    ranked = p5.p5_candidates(
        indicators, dl.name_map, dl.ind_map,
        benchmark_mom=index_mom.get(d), params=params,
    )
    return indicators, ranked


def _theme_ctx(indicators, dl):
    th._CTX_CACHE["key"] = None
    return th.build_context(indicators, dl.name_map, dl.ind_map)


def _hot_industries(ctx):
    return set(ctx["top_day"]) | set(ctx["top_hot"]) | set(ctx["strong"]) | set(ctx["top_acc"])


def _theme_hit_map(indicators, dl, ctx):
    """code -> 命中题材标签数与综合分 (基于截面上下文, 避免重复全市场扫描)。"""
    hits = defaultdict(lambda: {"n": 0, "score": 0.0, "tags": []})
    hot_day = ctx["top_day"]
    hot_5 = ctx["top_hot"] | ctx["top_zt"]
    strong = ctx["strong"]
    acc = ctx["top_acc"]
    ind_day = ctx["ind_day"]
    ind_mom5 = ctx["ind_mom5"]
    ind_acc = ctx["ind_acc"]

    # 各行业日内领头
    leaders = {}
    for industry, items in ctx["by_ind"].items():
        if len(items) < 5 or ind_day.get(industry, -99) <= 0:
            continue
        best = max(items, key=lambda x: x["chg"])
        if best["chg"] >= 3.0:
            leaders[best["code"]] = (industry, best["chg"])

    for code, ind in indicators.items():
        if not th._eligible(code, ind, dl.name_map):
            continue
        industry = dl.ind_map.get(code, "") or "未知"
        chg = safe_num(ind.get("change_pct"))
        mom5 = safe_num(ind.get("chg_5d"))
        mom60 = safe_num(ind.get("momentum_60d"))
        vr = th._vol_ratio(ind)
        price = safe_num(ind.get("price"))
        ma5 = safe_num(ind.get("ma5"))
        ma20 = safe_num(ind.get("ma20"))
        tags = []
        score = 0.0

        # TH1 今日风口
        if industry in hot_day and chg >= 2.0 and vr >= 1.0:
            tags.append("风口")
            score += chg + ind_day.get(industry, 0)
        # TH2 热点题材
        if industry in hot_5 and mom5 > 0 and ma20 > 0 and price >= ma20:
            tags.append("热点")
            score += mom5 + ind_mom5.get(industry, 0)
        # TH5 强势题材
        if industry in strong and ma20 > 0 and price >= ma20 and mom60 > 0:
            tags.append("强势")
            score += ind_mom5.get(industry, 0) + mom60 * 0.2
        # TH6 轮动先锋
        if industry in acc and mom5 > 0 and vr >= 1.0:
            a = mom5 - mom60 * 0.3
            if a >= 0:
                tags.append("轮动")
                score += a + ind_acc.get(industry, 0)
        # TH7 量价齐升
        if chg > 0 and ind.get("is_yang") and vr >= 1.2 and ma5 > 0 and price >= ma5:
            tags.append("量价")
            score += chg * vr
        # TH4 行业领先
        if code in leaders:
            tags.append("领头")
            score += leaders[code][1] + ind_day.get(industry, 0)

        if tags:
            hits[code]["n"] = len(tags)
            hits[code]["score"] = score
            hits[code]["tags"] = tags
    return hits


def _buy_triggers(ranked, indicators, params):
    return {
        row["代码"]: p5.buy_trigger(indicators.get(row["代码"], {}), params)
        for row in ranked
    }


def provider_p5(ie, dl, d, params=None):
    params = params or P5_PARAMS
    key = ("p5", d, _pk(params))
    if key in _CACHE:
        return _CACHE[key]
    indicators, ranked = _p5_ranked(ie, dl, d, params)
    out = (ranked, _buy_triggers(ranked, indicators, params))
    _CACHE[key] = out
    return out


def provider_theme_pure(ie, dl, d, params=None):
    """纯题材综合分排名。"""
    params = params or P5_PARAMS
    key = ("theme", d, _pk(params))
    if key in _CACHE:
        return _CACHE[key]
    indicators = ie.get_indicators(d)
    ctx = _theme_ctx(indicators, dl)
    hits = _theme_hit_map(indicators, dl, ctx)
    rows = []
    for code, h in hits.items():
        if h["n"] <= 0:
            continue
        ind = indicators.get(code, {})
        rows.append({
            "代码": code,
            "名称": dl.name_map.get(code, ""),
            "行业": dl.ind_map.get(code, ""),
            "score": round(h["score"] + h["n"] * 8, 4),
            "题材命中": h["n"],
            "题材": ",".join(h["tags"]),
        })
    rows.sort(key=lambda x: x["score"], reverse=True)
    # 行业上限 2
    per = int(params.get("max_per_industry") or 2)
    picked, cnt = [], defaultdict(int)
    for r in rows:
        indn = r["行业"]
        if cnt[indn] >= per:
            continue
        picked.append(r)
        cnt[indn] += 1
        if len(picked) >= 80:
            break
    out = (picked, _buy_triggers(picked, indicators, params))
    _CACHE[key] = out
    return out


def provider_p5_theme_filter(ie, dl, d, params=None):
    """P5 候选仅保留处于风口/热点/强势/轮动行业者。"""
    params = params or P5_PARAMS
    key = ("p5_filt", d, _pk(params))
    if key in _CACHE:
        return _CACHE[key]
    indicators, ranked = _p5_ranked(ie, dl, d, params)
    ctx = _theme_ctx(indicators, dl)
    hot = _hot_industries(ctx)
    filtered = []
    for row in ranked:
        code = row["代码"]
        industry = dl.ind_map.get(code, "")
        if industry in hot:
            r = dict(row)
            r["score"] = safe_num(row.get("score")) + 5
            r["题材"] = industry
            filtered.append(r)
    # 过少则退回原 P5 前半段, 避免空仓死锁
    if len(filtered) < 15:
        filtered = list(ranked[:40])
    out = (filtered, _buy_triggers(filtered, indicators, params))
    _CACHE[key] = out
    return out


def provider_p5_theme_boost(ie, dl, d, params=None):
    """P5 得分 + 题材命中加分后重排。"""
    params = params or P5_PARAMS
    key = ("p5_boost", d, _pk(params))
    if key in _CACHE:
        return _CACHE[key]
    indicators, ranked = _p5_ranked(ie, dl, d, params)
    ctx = _theme_ctx(indicators, dl)
    hits = _theme_hit_map(indicators, dl, ctx)
    hot = _hot_industries(ctx)
    boosted = []
    for row in ranked:
        code = row["代码"]
        industry = dl.ind_map.get(code, "")
        h = hits.get(code, {"n": 0, "score": 0.0})
        bonus = h["n"] * 6.0 + (3.0 if industry in hot else 0.0)
        r = dict(row)
        r["score"] = round(safe_num(row.get("score")) + bonus, 4)
        r["题材命中"] = h["n"]
        r["题材加分"] = round(bonus, 2)
        boosted.append(r)
    boosted.sort(key=lambda x: safe_num(x.get("score")), reverse=True)
    # 重做行业限额
    per = int(params.get("max_per_industry") or 2)
    picked, cnt = [], defaultdict(int)
    for r in boosted:
        indn = dl.ind_map.get(r["代码"], "")
        if cnt[indn] >= per:
            continue
        picked.append(r)
        cnt[indn] += 1
    out = (picked, _buy_triggers(picked, indicators, params))
    _CACHE[key] = out
    return out


def provider_p5_theme_and(ie, dl, d, params=None):
    """P5 前部候选 ∩ 至少命中 1 个题材因子。"""
    params = params or P5_PARAMS
    key = ("p5_and", d, _pk(params))
    if key in _CACHE:
        return _CACHE[key]
    indicators, ranked = _p5_ranked(ie, dl, d, params)
    ctx = _theme_ctx(indicators, dl)
    hits = _theme_hit_map(indicators, dl, ctx)
    filtered = []
    for row in ranked:
        code = row["代码"]
        h = hits.get(code)
        if not h or h["n"] < 1:
            continue
        r = dict(row)
        r["score"] = safe_num(row.get("score")) + h["n"] * 4
        r["题材命中"] = h["n"]
        filtered.append(r)
    if len(filtered) < 12:
        # 交集太小: 放宽为行业风口
        hot = _hot_industries(ctx)
        filtered = [dict(r, 题材="行业风口") for r in ranked
                    if dl.ind_map.get(r["代码"], "") in hot][:50]
    if len(filtered) < 12:
        filtered = list(ranked[:30])
    out = (filtered, _buy_triggers(filtered, indicators, params))
    _CACHE[key] = out
    return out


CONFIGS = [
    {"label": "P5默认(对照)", "provider": provider_p5, "use_stops": True, "use_buy_trigger": True},
    {"label": "纯题材+P5风控", "provider": provider_theme_pure, "use_stops": True, "use_buy_trigger": True},
    {"label": "P5∩风口行业", "provider": provider_p5_theme_filter, "use_stops": True, "use_buy_trigger": True},
    {"label": "P5+题材加分", "provider": provider_p5_theme_boost, "use_stops": True, "use_buy_trigger": True},
    {"label": "P5∩题材命中", "provider": provider_p5_theme_and, "use_stops": True, "use_buy_trigger": True},
]


def print_table(period, results):
    print(f"\n{'=' * 110}")
    print(f"  {period}")
    print("=" * 110)
    print(f"  {'方案':<18} {'期末净值':>12} {'收益%':>9} {'年化%':>9} {'回撤%':>8} "
          f"{'夏普':>6} {'胜率%':>7} {'交易':>5} {'均持仓':>6}")
    print("  " + "-" * 100)
    for r in results:
        m = r["metrics"]
        print(f"  {r['label']:<18} {m.get('final_nav', 0):>12,.0f} "
              f"{m.get('total_return', 0):>+8.2f} {m.get('ann_return', 0):>+8.2f} "
              f"{m.get('max_drawdown', 0):>+7.2f} {m.get('sharpe', 0):>6.2f} "
              f"{m.get('win_rate', 0):>6.1f} {m.get('trades', 0):>5} "
              f"{m.get('avg_hold_days', 0):>6.1f}")


def save_report(all_blocks, out_path):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment

    wb = Workbook()
    ws = wb.active
    ws.title = "对比"
    hdr = Font(bold=True, color="FFFFFF")
    fill = PatternFill("solid", fgColor="C00000")
    ws.append(["区间", "方案", "本金", "期末净值", "收益%", "年化%", "回撤%",
               "夏普", "胜率%", "交易数", "均持仓日"])
    for cell in ws[1]:
        cell.font = hdr
        cell.fill = fill
    for period, capital, results in all_blocks:
        for r in results:
            m = r["metrics"]
            ws.append([
                period, r["label"], capital, m.get("final_nav"), m.get("total_return"),
                m.get("ann_return"), m.get("max_drawdown"), m.get("sharpe"),
                m.get("win_rate"), m.get("trades"), m.get("avg_hold_days"),
            ])
    wb.save(out_path)
    print(f"\n报告: {out_path}")


def run_period(dl, ie, capital, market_ok, params):
    results = []
    for i, cfg in enumerate(CONFIGS, 1):
        print(f"  [{i}/{len(CONFIGS)}] {cfg['label']} ...", flush=True)
        t0 = time.time()
        eng = P5Backtester(
            dl, ie, capital, params=params,
            use_stops=cfg["use_stops"],
            use_buy_trigger=cfg["use_buy_trigger"],
            label=cfg["label"],
            market_ok=market_ok,
            signal_provider=cfg["provider"],
        )
        r = eng.run()
        results.append(r)
        m = r["metrics"]
        print(f"      {time.time()-t0:.0f}s  收益 {m.get('total_return', 0):+.2f}%  "
              f"回撤 {m.get('max_drawdown', 0):+.2f}%  夏普 {m.get('sharpe', 0):.2f}")
    return results


def main():
    parser = argparse.ArgumentParser(description="题材×P5 组合回测")
    parser.add_argument("--start", default="2024-01-02")
    parser.add_argument("--end", default=None)
    parser.add_argument("--capital", type=float, default=100_000)
    parser.add_argument("--long", action="store_true",
                        help="额外跑 2020-01 起长样本")
    args = parser.parse_args()

    end = args.end or latest_trade_date()
    capital = float(args.capital)
    params = p5.effective_params()
    # 组合验证用适中持仓, 与题材分散一致
    params = dict(params, max_positions=min(int(params.get("max_positions") or 10), 8))

    periods = [(args.start, end)]
    if args.long:
        periods.append(("2020-01-02", end))

    print("=" * 110)
    print("  题材因子 × P5 组合验证")
    print("=" * 110)
    print(f"  本金 {capital:,.0f}  持仓上限 {params['max_positions']}")
    print(f"  方案: {[c['label'] for c in CONFIGS]}")

    all_blocks = []
    t_all = time.time()

    for start, pend in periods:
        print(f"\n>>> 区间 {start} ~ {pend}")
        warmup = f"{int(start[:4]) - 1}-07-01"
        _CACHE.clear()
        p5bt._SIGNAL_CACHE.clear()
        p5bt._INDEX_MOM = None

        print("  加载数据...")
        dl = DataLoader(backtest.DB_PATH, start, pend, warmup)
        dl.load()
        print("  预计算指标...")
        ie = IndicatorEngine(dl)
        ie.precompute_all()
        market_ok = load_market_filter(
            backtest.DB_PATH,
            ma_window=int(params.get("market_ma_window") or 60),
        )
        print(f"  大盘择时: {'ON' if market_ok else 'OFF'}")

        results = run_period(dl, ie, capital, market_ok, params)
        # 等权基准
        print("  等权基准...")
        results.append(equal_weight_benchmark(dl, capital))

        label = f"{start[:7]}~{pend[:7]}"
        print_table(label, results)
        all_blocks.append((label, capital, results))

        # 结论摘要
        base = next((r for r in results if r["label"].startswith("P5默认")), None)
        if base:
            print("\n  【相对 P5 默认】")
            bret = base["metrics"].get("total_return", 0)
            bdd = base["metrics"].get("max_drawdown", 0)
            bsh = base["metrics"].get("sharpe", 0)
            for r in results:
                if r is base or r["label"] == "等权基准":
                    continue
                m = r["metrics"]
                d_ret = m.get("total_return", 0) - bret
                d_dd = m.get("max_drawdown", 0) - bdd  # 更高(更接近0)更好
                d_sh = m.get("sharpe", 0) - bsh
                flag = "↑" if d_ret > 1 and d_sh >= -0.05 else ("~" if abs(d_ret) <= 1 else "↓")
                print(f"    {r['label']:<16} 收益差 {d_ret:+.2f}pt  回撤差 {d_dd:+.2f}pt  "
                      f"夏普差 {d_sh:+.2f}  {flag}")

    stamp = datetime.now().strftime("%Y%m%d")
    out = os.path.join(REPORTS_DIR, f"题材P5组合验证_{stamp}.xlsx")
    save_report(all_blocks, out)
    print(f"\n总耗时 {time.time() - t_all:.1f}s")


if __name__ == "__main__":
    main()
