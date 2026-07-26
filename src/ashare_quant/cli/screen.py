"""经典多策略全市场扫描命令。"""

import sqlite3
import time

from ashare_quant.config.paths import DB_PATH
from ashare_quant.data.market import load_fundamentals, load_kline_data, load_stock_info
from ashare_quant.reporting.classic_excel import write_excel
from ashare_quant.strategies.classic_rules import (
    TOP_N, compute_scores, strategy_01_ma_bull, strategy_02_macd_golden,
    strategy_03_boll_mid_breakout, strategy_04_rsi_oversold,
    strategy_05_boll_lower_rebound, strategy_06_bias_oversold,
    strategy_07_volume_breakout, strategy_08_volume_shrink, strategy_09_graham,
    strategy_10_peg, strategy_11_quality, strategy_12_momentum_quality,
    strategy_13_low_vol_quality,
)
from ashare_quant.strategies.indicator_snapshot import compute_all_indicators

def main():
    print("=" * 60)
    print("  多策略选股系统 - 13策略全市场扫描")
    print("=" * 60)
    t0 = time.time()

    # Phase 1: 数据加载
    print("\n[Phase 1] 数据加载...")
    conn = sqlite3.connect(DB_PATH, timeout=10)
    kline_data = load_kline_data(conn)
    name_map, ind_map, st_set = load_stock_info(conn)
    fund_map = load_fundamentals(conn)
    conn.close()
    print(f"  K线: {len(kline_data)} 只股票")
    print(f"  基本面: {len(fund_map)} 只 (年报)")
    print(f"  ST: {len(st_set)} 只 (排除)")

    # Phase 2: 指标预计算
    print("\n[Phase 2] 指标预计算...")
    indicators = compute_all_indicators(kline_data, fund_map, st_set, name_map)
    print(f"  有效股票: {len(indicators)} 只")

    # Phase 3: 策略筛选
    print("\n[Phase 3] 策略筛选...")
    from ashare_quant.strategies import momentum_robust as _mr_mod
    _mr_scan = _mr_mod.mr_scan
    STRATEGIES = [
        ("01", "均线多头排列", "A-趋势", "MA5>MA10>MA20>MA60, 价格>MA5", strategy_01_ma_bull),
        ("02", "MACD金叉趋势", "A-趋势", "DIF上穿DEA + 价格>MA60", strategy_02_macd_golden),
        ("03", "布林带突破中轨", "A-趋势", "前日close<前日中轨, 当日close>当日中轨", strategy_03_boll_mid_breakout),
        ("04", "RSI超卖反弹", "B-回归", "RSI(14)<30 + 收阳线", strategy_04_rsi_oversold),
        ("05", "布林下轨反弹", "B-回归", "low<=下轨, close>下轨, 收阳", strategy_05_boll_lower_rebound),
        ("06", "乖离率超卖", "B-回归", "BIAS(20)<-10%", strategy_06_bias_oversold),
        ("07", "放量突破", "C-量价", "量>5日均量×2 + 创20日新高", strategy_07_volume_breakout),
        ("08", "缩量回调", "C-量价", "回踩MA20(±2%) + 缩量比<0.6", strategy_08_volume_shrink),
        ("09", "格雷厄姆价值", "D-基本面", "PE<15, PB<1.5, 净利润>0", strategy_09_graham),
        ("10", "PEG成长", "D-基本面", "PEG<1, PE<50, 利润正增长", strategy_10_peg),
        ("11", "高质量", "D-基本面", "ROE>15%, 毛利率>30%, 盈利", strategy_11_quality),
        ("12", "动量+质量", "E-多因子", f"60日涨幅Top{TOP_N} + ROE>10%", strategy_12_momentum_quality),
        ("13", "低波动+高ROE", "E-多因子", f"60日波动率最低Top{TOP_N} + ROE>10%", strategy_13_low_vol_quality),
        ("MR", "抗磨损动量", "F-个人",
         "双周期动量+MA60+波动过滤, 缓冲名单防磨损",
         _mr_scan),
    ]
    from ashare_quant.strategies import auction_theme as _atf
    STRATEGIES.extend(list(_atf.STRATEGIES))

    all_results = []
    for sid, sname, scat, sdesc, sfunc in STRATEGIES:
        stocks = sfunc(indicators, name_map, ind_map)
        result = {"id": f"#{sid}", "name": sname, "category": scat, "desc": sdesc, "stocks": stocks, "count": len(stocks)}
        all_results.append(result)
        print(f"  #{sid} {sname:<12} → {len(stocks):>5} 只")

    # Phase 4: 评分 + Excel
    print("\n[Phase 4] 评分 + Excel输出...")
    scores, hit_map = compute_scores(all_results, indicators)

    # 统计多策略命中
    multi = sum(1 for h in hit_map.values() if len(h) >= 2)
    triple = sum(1 for h in hit_map.values() if len(h) >= 3)
    print(f"  命中≥2策略: {multi} 只")
    print(f"  命中≥3策略: {triple} 只")

    write_excel(all_results, scores, hit_map, indicators, name_map, ind_map)

    elapsed = time.time() - t0
    print(f"\n完成! 总耗时 {elapsed:.1f} 秒")
