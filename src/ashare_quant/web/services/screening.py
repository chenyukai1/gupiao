"""全市场扫描、P4 历史预算和 P5 影子盘步进。"""

import sqlite3
import threading
import time

from ashare_quant.config.paths import DB_PATH
from ashare_quant.data import market as market_data
from ashare_quant.strategies import auction_theme as atf
from ashare_quant.strategies import classic_rules as ms
from ashare_quant.strategies import momentum_robust as mr
from ashare_quant.strategies import p5
from ashare_quant.strategies import personal as psb
from ashare_quant.strategies.indicator_snapshot import compute_all_indicators
from ashare_quant.web.state import P4_HISTORY_DAYS, P4_TOP_N, cache


def code_to_fund(code):
    return code.split(".", 1)[1] if "." in code else code


def screen_data():
    """加载数据 + 运行13策略筛选 (后台线程)"""
    try:
        t0 = time.time()
        conn = sqlite3.connect(DB_PATH, timeout=10)

        # 最新K线日期
        max_date = conn.execute("SELECT MAX(date) FROM kline_daily").fetchone()[0]
        cache["max_date"] = max_date

        # Phase 1: 数据加载
        kline_data = market_data.load_kline_data(conn)
        name_map, ind_map, st_set = market_data.load_stock_info(conn)
        fund_map = market_data.load_fundamentals(conn)

        cache["name_map"] = name_map
        cache["ind_map"] = ind_map

        # Phase 2: 指标 (优先读预计算表, 没有才重算并落盘)
        # 缺抗磨损动量所需字段时强制重算, 避免旧缓存列值为 NULL
        indicators = market_data.load_indicators_from_db(conn, max_date)
        need_recompute = indicators is None
        if indicators:
            sample = next(iter(indicators.values()), {})
            if sample.get("momentum_20d") is None and sample.get("amount_ma20") is None:
                need_recompute = True
        if need_recompute:
            print("  预计算表无数据或缺新字段, 重新计算指标...")
            indicators = compute_all_indicators(kline_data, fund_map, st_set, name_map)
            market_data.save_indicators_to_db(conn, indicators, max_date)
        cache["indicators"] = indicators
        conn.close()

        # Phase 3: 策略筛选
        STRATEGIES = [
            ("01", "均线多头排列", "A-趋势", "MA5>MA10>MA20>MA60, 价格>MA5", ms.strategy_01_ma_bull),
            ("02", "MACD金叉趋势", "A-趋势", "DIF上穿DEA + 价格>MA60", ms.strategy_02_macd_golden),
            ("03", "布林带突破中轨", "A-趋势", "前日close<前日中轨, 当日close>当日中轨", ms.strategy_03_boll_mid_breakout),
            ("04", "RSI超卖反弹", "B-回归", "RSI(14)<30 + 收阳线", ms.strategy_04_rsi_oversold),
            ("05", "布林下轨反弹", "B-回归", "low<=下轨, close>下轨, 收阳", ms.strategy_05_boll_lower_rebound),
            ("06", "乖离率超卖", "B-回归", "BIAS(20)<-10%", ms.strategy_06_bias_oversold),
            ("07", "放量突破", "C-量价", "量>5日均量×2 + 创20日新高", ms.strategy_07_volume_breakout),
            ("08", "缩量回调", "C-量价", "回踩MA20(±2%) + 缩量比<0.6", ms.strategy_08_volume_shrink),
            ("09", "格雷厄姆价值", "D-基本面", "PE<15, PB<1.5, 净利润>0", ms.strategy_09_graham),
            ("10", "PEG成长", "D-基本面", "PEG<1, PE<50, 利润正增长", ms.strategy_10_peg),
            ("11", "高质量", "D-基本面", "ROE>15%, 毛利率>30%, 盈利+现金流排雷", ms.strategy_11_quality),
            ("12", "动量+质量", "E-多因子", "60日涨幅Top50 + ROE>10% + 量能确认", ms.strategy_12_momentum_quality),
            ("13", "低波动+高ROE", "E-多因子", "60日波动率最低Top50 + ROE>10%", ms.strategy_13_low_vol_quality),
            ("P4", "进攻成长动量", "F-个人", "成长+动量+相对强度为主, 质量/估值/风险控制辅助(单行业Top10最多2只)", psb.personal_p4_balanced_three_factor),
            ("P5", "组合动量(买卖点)", "F-个人", "P4选股(流动性过滤) × 买点(MA20+不追板) × R风险仓位/总曝光80% × 卖点(止损-12%/跟踪/破位/调出名单) × 体制与连亏降R", p5.p5_scan),
            ("MR", "抗磨损动量", "F-个人",
             "双周期动量(20+60)+MA60+过热过滤+波动分位; 每20日再平衡(缓冲1.8x); "
             "沪深300≥MA20开仓/熊市清仓; 高点回撤16%/成本-18%止损",
             mr.mr_scan),
        ]
        # 题材因子 (行业动量/风口, 见 strategy_auction_theme.py; 竞价类暂不接入)
        STRATEGIES.extend(list(atf.STRATEGIES))

        all_results = []
        results_map = {}
        for sid, sname, scat, sdesc, sfunc in STRATEGIES:
            stocks = sfunc(indicators, name_map, ind_map)
            result = {
                "id": f"#{sid}", "name": sname, "category": scat,
                "desc": sdesc, "stocks": stocks, "count": len(stocks)
            }
            all_results.append(result)
            results_map[f"#{sid}"] = stocks

        # Phase 4: 评分
        scores, hit_map = ms.compute_scores(all_results, indicators)
        cache["scores"] = scores
        cache["hit_map"] = {k: v for k, v in hit_map.items()}

        cache["strategies"] = [
            {"id": r["id"], "name": r["name"], "category": r["category"],
             "desc": r["desc"], "count": r["count"]}
            for r in all_results
        ]
        cache["results"] = results_map
        cache["stats"] = {
            "total_stocks": len(indicators),
            "st_count": len(st_set),
            "multi_2": sum(1 for h in hit_map.values() if len(h) >= 2),
            "multi_3": sum(1 for h in hit_map.values() if len(h) >= 3),
            "elapsed": round(time.time() - t0, 1),
        }
        cache["status"] = "ready"
        print(f"\n  筛选完成! {len(indicators)} 只股票, {time.time()-t0:.1f}秒")

        # 后台预算 P4 历史上榜统计 (不阻塞主流程)
        threading.Thread(target=compute_p4_history, daemon=True).start()

        # 影子盘步进 (P5 全自动模拟账户, 不阻塞主流程)
        threading.Thread(target=run_shadow_step, daemon=True).start()

    except Exception as e:
        cache["status"] = "error"
        cache["error"] = str(e)
        import traceback
        traceback.print_exc()


def run_shadow_step():
    """数据/策略更新后步进 P5 影子盘"""
    try:
        from ashare_quant.portfolios import p5_shadow as sp
        conn = sqlite3.connect(DB_PATH, timeout=30)
        try:
            r = sp.shadow_step(conn, cache.get("indicators", {}),
                               cache.get("name_map", {}), cache.get("ind_map", {}),
                               cache.get("max_date", ""))
            if r.get("processed"):
                print(f"  [影子盘] 处理 {r['processed']} 个交易日 (至 {r['last']}, "
                      f"成交 {r.get('trades', 0)} 笔)")
        finally:
            conn.close()
    except Exception as e:
        print(f"  [影子盘] 步进失败: {e}")


def compute_p4_history():
    """后台预算最近 P4_HISTORY_DAYS 个交易日的 P4 前10 上榜情况, 缓存供 /api/p4_streak 查询"""
    from ashare_quant.backtesting import classic as bt
    if cache.get("p4_history_status") == "loading":
        return
    cache["p4_history_status"] = "loading"
    try:
        t0 = time.time()
        conn = sqlite3.connect(DB_PATH, timeout=30)
        # 用众数最新交易日作为结束日, 往前推足够多交易日
        end_date = conn.execute(
            "SELECT date FROM kline_daily GROUP BY date ORDER BY COUNT(*) DESC, date DESC LIMIT 1"
        ).fetchone()[0]
        # 取回测期起点: 结束日往前约 P4_HISTORY_DAYS*1.6 个自然日足够覆盖交易日
        all_dates = [r[0] for r in conn.execute(
            "SELECT DISTINCT date FROM kline_daily WHERE date <= ? ORDER BY date DESC LIMIT ?",
            (end_date, P4_HISTORY_DAYS)
        ).fetchall()]
        conn.close()
        if not all_dates:
            cache["p4_history_status"] = "error"
            return
        window_dates = sorted(all_dates)          # 升序
        start_date = window_dates[0]
        warmup_start = f"{int(start_date[:4]) - 1}-07-01"
        print(f"  [P4统计] 预算 {start_date} ~ {end_date} ({len(window_dates)}个交易日)...")

        dl = bt.DataLoader(DB_PATH, start_date, end_date, warmup_start)
        dl.load()
        ie = bt.IndicatorEngine(dl)
        ie.precompute_all()

        picks = {}      # date -> set(codes)
        score = {}      # date -> {code: score}
        meta = {}       # code -> {name, industry}
        for d in window_dates:
            inds = ie.get_indicators(d)
            rows = psb.personal_p4_balanced_three_factor(inds, dl.name_map, dl.ind_map, top_n=P4_TOP_N)
            picks[d] = set(r["代码"] for r in rows)
            score[d] = {r["代码"]: r.get("score") for r in rows}
            for r in rows:
                c = r["代码"]
                if c not in meta:
                    meta[c] = {"name": r.get("名称", ""), "industry": dl.ind_map.get(c, "")}

        cache["p4_history"] = {
            "dates": window_dates, "picks": picks, "score": score, "meta": meta,
        }
        cache["p4_history_status"] = "ready"
        # 释放大对象
        del dl, ie
        print(f"  [P4统计] 完成, {len(window_dates)}日, 耗时 {time.time()-t0:.0f}s")
    except Exception as e:
        cache["p4_history_status"] = "error"
        print(f"  [P4统计] 失败: {e}")
        import traceback
        traceback.print_exc()
