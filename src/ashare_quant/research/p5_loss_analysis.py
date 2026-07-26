"""
P5 亏损归因 + 优化假设多起点验证 (p5_loss_analysis.py)

Phase 1 归因 (2024-01 ~ 最新, 覆盖 2024微盘崩盘 / 924行情 / 2025-26小票牛):
  A) 选股有效性: 信号日排名分桶 (Top1-3 / 4-10 / 11-30) 的下周收益 vs 全市场等权
  B) 可负担性失真: Top30 里 买得起(一手<=4000) vs 买不起 的下周收益差
  C) 交易法医 (12k x 3 全窗口): 月度盈亏 / 止损跳空损耗 / 调出名单质量 / 重复买卖
  D) 择时闸门: HS300-MA60 挡住的信号周 vs 放行周的等权下周收益 (等权MA60闸门对照)

Phase 2 优化验证 (假设驱动变体 x 多起点配对对比, 12k x 3, 含最低佣金):
  base  生产口径 (HS300择时 + HS300相对强度基准)
  V1    择时指数改 全市场等权MA60
  V2    相对强度基准改 等权60日动量
  V3    双周调仓 (降换手, 省最低佣金)
  V4    止损放宽 -15%
  V5    V1+V2+V3 组合
  评估: 每起点与 base 配对差 -> 中位差 / 最差差 / 改善起点数 (防单路径运气)
  base 与 V5 另在 100万 x 10 复验规模一致性。

用法: python -m ashare_quant p5-loss-analysis [--start 2024-01-02] [--quick]
输出: reports/小资金亏损归因与优化.txt
"""

import os
import sys
import copy
import bisect
import sqlite3
import argparse
from datetime import datetime
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass

from ashare_quant.backtesting import classic as backtest
from ashare_quant.backtesting import p5 as p5bt
from ashare_quant.backtesting.classic import DataLoader, IndicatorEngine
from ashare_quant.config.paths import REPORTS_DIR, ensure_runtime_directories
from ashare_quant.strategies import p5
from ashare_quant.strategies.p5 import P5_PARAMS

CAP_SMALL = 12_000
LOT_BUDGET = 4000          # 12000 / 3只

_BENCH = {"eq": False}     # 当前信号缓存对应的相对强度基准 (False=HS300)


def set_bench(eq, eq_mom):
    """切换相对强度基准 (HS300 <-> 等权动量), 必要时清信号缓存"""
    if _BENCH["eq"] == eq:
        return
    p5bt._INDEX_MOM = eq_mom if eq else None   # None -> 惰性重载真实HS300
    p5bt._SIGNAL_CACHE.clear()
    _BENCH["eq"] = eq


# ==================== 工具 ====================

def close_leq(dl, code, d):
    k = dl.kline.get(code)
    if not k:
        return 0.0
    i = bisect.bisect_right(k["dates"], d) - 1
    return k["closes"][i] if i >= 0 else 0.0


def load_eq_series(db, start, end):
    """全市场等权指数 (逐日平均涨跌幅累乘), 含预热段"""
    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT date, AVG(pct_change) FROM kline_daily WHERE date>=? AND date<=? "
        "GROUP BY date ORDER BY date", (start, end)).fetchall()
    conn.close()
    dates, navs, nav = [], [], 1.0
    for d, pct in rows:
        nav *= (1 + (pct or 0) / 100)
        dates.append(d)
        navs.append(nav)
    return dates, navs


def eq_gate_and_mom(dates, navs, ma=60, win=60):
    """等权指数的 MA60多空闸门 + 60日动量%"""
    ok, mom = {}, {}
    s = 0.0
    for i, d in enumerate(dates):
        s += navs[i]
        if i >= ma:
            s -= navs[i - ma]
        ok[d] = (navs[i] >= s / ma) if i >= ma - 1 else True
        if i >= win:
            mom[d] = (navs[i] / navs[i - win] - 1) * 100
    return ok, mom


class BiweeklyBacktester(p5bt.P5Backtester):
    """双周调仓: 偶数ISO周的最后交易日为信号日"""

    def _signal_dates(self):
        weeks = defaultdict(list)
        for d in self.dl.trade_dates:
            iso = datetime.strptime(d, "%Y-%m-%d").isocalendar()
            weeks[(iso[0], iso[1])].append(d)
        return {days[-1] for (_, w), days in weeks.items() if w % 2 == 0}


def slice_dl(dl, start):
    dl2 = copy.copy(dl)
    dl2.trade_dates = [d for d in dl.trade_dates if d >= start]
    return dl2


def run_engine(dl, ie, capital, max_pos, market_ok, cls=p5bt.P5Backtester, extra=None):
    params = dict(P5_PARAMS, max_positions=max_pos)
    if extra:
        params.update(extra)
    eng = cls(dl, ie, capital, params=params,
              use_stops=True, use_buy_trigger=True, market_ok=market_ok)
    return eng.run()


# ==================== Phase 1: 归因 ====================

def weekly_pairs(dl):
    weeks = defaultdict(list)
    for d in dl.trade_dates:
        iso = datetime.strptime(d, "%Y-%m-%d").isocalendar()
        weeks[(iso[0], iso[1])].append(d)
    sig = sorted(days[-1] for days in weeks.values())
    return list(zip(sig[:-1], sig[1:]))


def analyze(dl, ie, eq_nav_map, hs_ok, eq_ok, rep):
    pairs = weekly_pairs(dl)
    buckets = {"Top1-3": (0, 3), "Top4-10": (3, 10), "Top11-30": (10, 30)}
    acc = defaultdict(lambda: defaultdict(list))      # 年/全期 -> 桶 -> [周收益]
    afford = defaultdict(lambda: defaultdict(list))
    gate = {"HS300": defaultdict(list), "等权": defaultdict(list)}

    for d, dn in pairs:
        ranked, _ = p5bt.signal_snapshot(ie, dl, d)
        rows = ranked[:30]
        rets = {}
        for row in rows:
            c = row["代码"]
            c0, c1 = close_leq(dl, c, d), close_leq(dl, c, dn)
            if c0 > 0 and c1 > 0:
                rets[c] = (c1 / c0 - 1) * 100
        for scope in (d[:4], "全期"):
            for name, (a, b) in buckets.items():
                vals = [rets[r["代码"]] for r in rows[a:b] if r["代码"] in rets]
                if vals:
                    acc[scope][name].append(sum(vals) / len(vals))
            for row in rows:
                c = row["代码"]
                if c in rets:
                    lot = close_leq(dl, c, d) * 100
                    afford[scope]["买得起" if lot <= LOT_BUDGET else "买不起"].append(rets[c])
        v0, v1 = eq_nav_map.get(d), eq_nav_map.get(dn)
        if v0 and v1:
            wk = (v1 / v0 - 1) * 100
            acc[d[:4]]["全市场等权"].append(wk)
            acc["全期"]["全市场等权"].append(wk)
            gate["HS300"]["放行" if hs_ok.get(d, True) else "拦截"].append(wk)
            gate["等权"]["放行" if eq_ok.get(d, True) else "拦截"].append(wk)

    rep.append("\n===== A/B. 选股有效性 + 可负担性失真 (信号周平均下周收益%) =====")
    rep.append(f"{'范围':<6} {'Top1-3':>8} {'Top4-10':>8} {'Top11-30':>9} {'等权':>8} | "
               f"{'买得起':>8} {'买不起':>8} {'差':>7}")
    for scope in sorted(acc.keys()):
        def m(dic, k):
            v = dic[scope].get(k, [])
            return sum(v) / len(v) if v else float("nan")
        rep.append(f"{scope:<6} {m(acc,'Top1-3'):>+8.2f} {m(acc,'Top4-10'):>+8.2f} "
                   f"{m(acc,'Top11-30'):>+9.2f} {m(acc,'全市场等权'):>+8.2f} | "
                   f"{m(afford,'买得起'):>+8.2f} {m(afford,'买不起'):>+8.2f} "
                   f"{m(afford,'买得起') - m(afford,'买不起'):>+7.2f}")
    rep.append(f"样本: Top30 中 买得起 {len(afford['全期'].get('买得起', []))} 只次 / "
               f"买不起 {len(afford['全期'].get('买不起', []))} 只次 (一手预算 {LOT_BUDGET} 元)")

    rep.append("\n===== D. 择时闸门质量 (被拦截信号周的下周等权实际涨跌) =====")
    for gname, gd in gate.items():
        blk, opn = gd.get("拦截", []), gd.get("放行", [])
        mb = sum(blk) / len(blk) if blk else float("nan")
        mo = sum(opn) / len(opn) if opn else float("nan")
        rep.append(f"{gname}闸门: 拦截 {len(blk)} 周 (下周等权均 {mb:+.2f}%) / "
                   f"放行 {len(opn)} 周 (均 {mo:+.2f}%)  [拦截周均值为正 = 闸门挡住赚钱周]")


def forensics(result, label, rep):
    trades = result["trades"]
    rep.append(f"\n===== C. 交易法医: {label} ({len(trades)} 笔平仓) =====")
    if not trades:
        rep.append("无交易")
        return
    monthly = defaultdict(float)
    for t in trades:
        monthly[t["exit_date"][:7]] += t["pnl"]
    worst = sorted(monthly.items(), key=lambda x: x[1])[:5]
    rep.append("最差5个月: " + ", ".join(f"{mo} {v:+,.0f}元" for mo, v in worst))

    stops = [t for t in trades if t["reason"] == "止损"]
    if stops:
        slip = [t["ret_pct"] + 12.0 for t in stops]
        rep.append(f"止损 {len(stops)} 笔: 均 {sum(t['ret_pct'] for t in stops)/len(stops):+.1f}% "
                   f"(相对-12%线的跳空/滑点损耗均 {sum(slip)/len(slip):+.1f} 点)")
    cut = [t for t in trades if t["reason"] == "调出名单"]
    if cut:
        rep.append(f"调出名单 {len(cut)} 笔: 均 {sum(t['ret_pct'] for t in cut)/len(cut):+.1f}% "
                   f"(盈利 {sum(1 for t in cut if t['ret_pct'] > 0)} 笔)")
    cnt = defaultdict(int)
    for t in trades:
        cnt[t["code"]] += 1
    rep.append(f"同一票交易>=2次: {sum(1 for v in cnt.values() if v >= 2)} 只")
    byret = sorted(trades, key=lambda t: t["pnl"])
    rep.append("最大亏损单: " + "; ".join(
        f"{t['code']} {t['exit_date']} {t['ret_pct']:+.1f}%({t['reason']})" for t in byret[:3]))
    rep.append("最大盈利单: " + "; ".join(
        f"{t['code']} {t['exit_date']} {t['ret_pct']:+.1f}%({t['reason']})" for t in byret[-3:]))


# ==================== Phase 2: 变体 x 多起点 ====================

VARIANTS = [
    ("base(HS300择时+基准)", dict(gate="hs", bench="hs")),
    ("V1 择时=等权MA60",     dict(gate="eq", bench="hs")),
    ("V2 基准=等权动量",      dict(gate="hs", bench="eq")),
    ("V3 双周调仓",          dict(gate="hs", bench="hs", cls=BiweeklyBacktester)),
    ("V4 止损-15%",         dict(gate="hs", bench="hs", extra={"stop_loss_pct": -15.0})),
    ("V5 组合(V1+V2+V3)",   dict(gate="eq", bench="eq", cls=BiweeklyBacktester)),
    ("V6 预算容差1.5x",      dict(gate="hs", bench="hs", extra={"budget_tolerance": 1.5})),
    ("V7 组合(V1+V3+V6)",   dict(gate="eq", bench="hs", cls=BiweeklyBacktester,
                                 extra={"budget_tolerance": 1.5})),
    ("V8 跳过前3名",         dict(gate="hs", bench="hs", extra={"skip_top_n": 3})),
    ("V9 组合(V1+V3+V8)",   dict(gate="eq", bench="hs", cls=BiweeklyBacktester,
                                 extra={"skip_top_n": 3})),
    ("V10 组合(V3+V8)",     dict(gate="hs", bench="hs", cls=BiweeklyBacktester,
                                 extra={"skip_top_n": 3})),
    ("V11 止损-10%",        dict(gate="hs", bench="hs", extra={"stop_loss_pct": -10.0})),
    ("V13 偏离MA5<=10%",    dict(gate="hs", bench="hs", extra={"buy_max_dev_ma5": 10.0})),
    ("V14 跳过前10名",       dict(gate="hs", bench="hs", extra={"skip_top_n": 10})),
]


def run_variant_group(dl, ie, starts, bench_eq, hs_ok, eq_ok, eq_mom, res):
    set_bench(bench_eq, eq_mom)
    for vname, cfg in VARIANTS:
        if (cfg["bench"] == "eq") != bench_eq:
            continue
        gate = eq_ok if cfg["gate"] == "eq" else hs_ok
        for s in starts:
            r = run_engine(slice_dl(dl, s), ie, CAP_SMALL, 3, gate,
                           cls=cfg.get("cls", p5bt.P5Backtester), extra=cfg.get("extra"))
            res[vname][s] = r["metrics"].get("total_return", 0.0)
            print(f"  [{vname}] {s} -> {res[vname][s]:+.1f}%")


def phase2_report(res, starts, rep):
    rep.append("\n===== Phase 2. 优化假设多起点验证 (12k x 3只, 各起点总收益%) =====")
    head = f"{'变体':<24}" + "".join(f"{s[:7]:>9}" for s in starts) + f" | {'中位差':>7} {'最差差':>7} {'改善':>5}"
    rep.append(head)
    rep.append("-" * len(head))
    base = res[VARIANTS[0][0]]
    for vname, _ in VARIANTS:
        row = res.get(vname, {})
        cells = "".join(f"{row.get(s, float('nan')):>+9.1f}" for s in starts)
        if vname == VARIANTS[0][0]:
            rep.append(f"{vname:<24}{cells} |   (基准)")
            continue
        diffs = sorted(row[s] - base[s] for s in starts if s in row and s in base)
        if not diffs:
            continue
        med = diffs[len(diffs) // 2]
        rep.append(f"{vname:<24}{cells} | {med:>+7.1f} {diffs[0]:>+7.1f} "
                   f"{sum(1 for x in diffs if x > 0)}/{len(diffs)}")


def scale_check(dl, ie, starts, vname, hs_ok, eq_ok, eq_mom, rep):
    """变体在 100万x10 的规模一致性 (确认小资金优化不毁大资金口径)"""
    cfg = dict(VARIANTS)[vname]
    set_bench(cfg["bench"] == "eq", eq_mom)
    gate = eq_ok if cfg["gate"] == "eq" else hs_ok
    rows = []
    for s in starts:
        r = run_engine(slice_dl(dl, s), ie, 1_000_000, 10, gate,
                       cls=cfg.get("cls", p5bt.P5Backtester), extra=cfg.get("extra"))
        rows.append((s, r["metrics"].get("total_return", 0.0)))
        print(f"  [规模复验 {vname}] {s} -> {rows[-1][1]:+.1f}%")
    rep.append(f"[规模复验 100万x10 | {vname}] " +
               "  ".join(f"{s[:7]}:{v:+.1f}%" for s, v in rows))


# ==================== 主流程 ====================

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2024-01-02")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--only", default="",
                    help="逗号分隔变体前缀, 只跑这些并跳过归因 (如 base,V8,V9)")
    args = ap.parse_args()
    if args.quick:
        args.start = "2026-01-02"
    only = [x.strip() for x in args.only.split(",") if x.strip()]
    if only:
        VARIANTS[:] = [(n, c) for n, c in VARIANTS
                       if any(n.startswith(p) for p in only)]

    conn = sqlite3.connect(backtest.DB_PATH)
    end = conn.execute("SELECT MAX(date) FROM kline_daily").fetchone()[0]
    conn.close()
    warmup = f"{int(args.start[:4]) - 1}-07-01"

    print(f"窗口 {args.start} ~ {end} (预热 {warmup}), 加载...")
    dl = DataLoader(backtest.DB_PATH, args.start, end, warmup)
    dl.load()
    ie = IndicatorEngine(dl)
    ie.precompute_all()

    hs_ok = p5bt.load_market_filter(backtest.DB_PATH) or {}
    eq_dates, eq_navs = load_eq_series(backtest.DB_PATH, warmup, end)
    eq_ok, eq_mom = eq_gate_and_mom(eq_dates, eq_navs)
    eq_nav_map = dict(zip(eq_dates, eq_navs))
    p5bt._SIGNAL_CACHE.clear()

    starts = [s for s in ["2024-01-02", "2024-07-01", "2025-01-02",
                          "2025-07-01", "2026-01-02"] if s >= args.start] or [args.start]
    if args.quick:
        starts = ["2026-01-02", "2026-04-01"]

    rep = [f"P5 亏损归因 + 优化验证  窗口 {args.start} ~ {end}",
           f"多起点: {', '.join(starts)}  小资金口径: {CAP_SMALL}元 x 3只, 含最低佣金5元"]

    # 顺序安排最小化信号缓存重算: HS300组全部跑完 -> 切等权组
    if not only:
        print("Phase 1: 归因分析 (HS300基准信号)...")
        analyze(dl, ie, eq_nav_map, hs_ok, eq_ok, rep)
        forensics(run_engine(slice_dl(dl, args.start), ie, CAP_SMALL, 3, hs_ok),
                  f"12k x 3 base, {args.start} 起", rep)

    names = dict(VARIANTS)
    print("Phase 2a: HS300基准变体组...")
    res = defaultdict(dict)
    run_variant_group(dl, ie, starts, False, hs_ok, eq_ok, eq_mom, res)
    print("规模复验 (HS300基准组)...")
    scale_rep = []
    for vn in ("base(HS300择时+基准)", "V1 择时=等权MA60", "V3 双周调仓",
               "V7 组合(V1+V3+V6)", "V8 跳过前3名", "V9 组合(V1+V3+V8)",
               "V10 组合(V3+V8)", "V11 止损-10%", "V13 偏离MA5<=10%", "V14 跳过前10名"):
        if vn in names:
            scale_check(dl, ie, starts, vn, hs_ok, eq_ok, eq_mom, scale_rep)

    print("Phase 2b: 等权基准变体组...")
    run_variant_group(dl, ie, starts, True, hs_ok, eq_ok, eq_mom, res)
    if "V5 组合(V1+V2+V3)" in names:
        print("规模复验 V5...")
        scale_check(dl, ie, starts, "V5 组合(V1+V2+V3)", hs_ok, eq_ok, eq_mom, scale_rep)

    phase2_report(res, starts, rep)
    rep.extend(scale_rep)

    text = "\n".join(rep)
    print("\n" + text)
    ensure_runtime_directories()
    out = os.path.join(REPORTS_DIR, "小资金优化补充验证.txt" if only
                       else "小资金亏损归因与优化.txt")
    with open(out, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print(f"\n已写入 {out}")


if __name__ == "__main__":
    main()
