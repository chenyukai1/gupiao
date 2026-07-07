"""
策略两两组合回测 (combo_backtest.py)

13个策略两两组合 (C(13,2)=78种), 用「交集规则」回测今年:
  - 某交易日同时被策略A和策略B选中才买入 (取交集)
  - 遵守A股交易规则: T+1次日开盘执行 / 涨跌停过滤 / 佣金万2.5+印花税万5+滑点千1
  - 每周调仓, 最多持仓10只, 等权分配, 初始资金100万

性能优化: 先缓存13个策略在每个调仓日的选股集合, 78组合只做集合交集,
         避免重复调用策略函数; 价格面板/涨跌停矩阵只构建一次。

用法: python combo_backtest.py
"""

import os
import sys
import time
import bisect
from itertools import combinations
from datetime import datetime

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import techlib
from multi_strategy import (
    strategy_01_ma_bull, strategy_02_macd_golden, strategy_03_boll_mid_breakout,
    strategy_04_rsi_oversold, strategy_05_boll_lower_rebound, strategy_06_bias_oversold,
    strategy_07_volume_breakout, strategy_08_volume_shrink, strategy_09_graham,
    strategy_10_peg, strategy_11_quality, strategy_12_momentum_quality,
    strategy_13_low_vol_quality,
)
import backtest
from backtest import (
    DataLoader, IndicatorEngine, STRATEGIES,
    COMMISSION_RATE, STAMP_TAX, SLIPPAGE, INITIAL_CAPITAL, MAX_POSITIONS,
)

try:
    import vectorbt as vbt
except Exception as _e:
    print(f"[错误] vectorbt 导入失败: {_e}")
    vbt = None

# ==================== 配置 ====================
BACKTEST_START = "2025-01-02"
BACKTEST_END = "2026-06-30"


# ==================== 组合回测引擎 ====================

class ComboBacktester:
    """两两组合回测引擎 (交集规则)

    复用 backtest.DataLoader / IndicatorEngine 的数据与指标预计算,
    以及 BacktestEngine 的 A股规则层 (涨跌停/T+1/成本/调仓节奏)。
    """

    def __init__(self, data_loader, indicator_engine,
                 initial_capital=INITIAL_CAPITAL, max_positions=MAX_POSITIONS):
        self.dl = data_loader
        self.ie = indicator_engine
        self.initial_capital = initial_capital
        self.max_positions = max_positions
        self.results = {}      # {combo_key: metrics}
        self.single_results = {}  # {sid: metrics}  单策略基准

    # ---- A股规则: 涨跌停限幅 ----
    def _get_limit_pct(self, code):
        num = code.split(".")[-1] if "." in code else code
        if num.startswith("3") or num.startswith("68"):
            return 0.20
        return 0.10

    # ---- 调仓计划: 信号日(每周最后交易日) → 次日执行 ----
    def get_rebalance_schedule(self):
        from collections import defaultdict
        if not self.dl.trade_dates:
            return []
        weeks = defaultdict(list)
        for dt_str in self.dl.trade_dates:
            d = datetime.strptime(dt_str, "%Y-%m-%d")
            iso = d.isocalendar()
            weeks[(iso[0], iso[1])].append(dt_str)

        sorted_weeks = sorted(weeks.keys())
        schedule = []
        for i in range(len(sorted_weeks)):
            signal_date = weeks[sorted_weeks[i]][-1]
            if i + 1 < len(sorted_weeks):
                exec_date = weeks[sorted_weeks[i + 1]][0]
            else:
                exec_date = self.dl.get_next_trade_date(signal_date)
            if exec_date:
                schedule.append((signal_date, exec_date))
        return schedule

    # ---- 构建价格面板 (收盘/开盘) ----
    def _build_price_panel(self):
        trade_dates = self.dl.trade_dates
        codes = sorted([c for c, b in self.dl.kline.items()
                        if b['dates'] and b['dates'][-1] >= trade_dates[0]])

        close_data, open_data = {}, {}
        for code in codes:
            bars = self.dl.kline[code]
            close_data[code] = pd.Series(bars['closes'], index=bars['dates'], dtype=float)
            open_data[code] = pd.Series(bars['opens'], index=bars['dates'], dtype=float)

        close_df = pd.DataFrame(close_data).reindex(trade_dates).ffill()
        open_df = pd.DataFrame(open_data).reindex(trade_dates)
        open_df = open_df.where(open_df > 0, close_df)  # 缺失开盘价用收盘价兜底
        return close_df, open_df, codes

    # ---- 涨跌停过滤矩阵 ----
    def _build_limit_matrices(self, codes, trade_dates, date_idx):
        limit_up = pd.DataFrame(False, index=trade_dates, columns=codes)
        limit_down = pd.DataFrame(False, index=trade_dates, columns=codes)
        for code in codes:
            bars = self.dl.kline[code]
            dlist, opens, closes = bars['dates'], bars['opens'], bars['closes']
            lp = self._get_limit_pct(code)
            for i in range(1, len(dlist)):
                d = dlist[i]
                if d not in date_idx:
                    continue
                pc = closes[i - 1]
                if pc <= 0 or opens[i] <= 0:
                    continue
                if opens[i] >= pc * (1 + lp) - 0.01:
                    limit_up.at[d, code] = True
                elif opens[i] <= pc * (1 - lp) + 0.01:
                    limit_down.at[d, code] = True
        return limit_up, limit_down

    def run(self):
        """执行78种组合回测"""
        schedule = self.get_rebalance_schedule()
        print(f"\n调仓计划: {len(schedule)} 次")
        if schedule:
            print(f"  首次: 信号日 {schedule[0][0]}, 执行日 {schedule[0][1]}")
            print(f"  末次: 信号日 {schedule[-1][0]}, 执行日 {schedule[-1][1]}")

        print("\n构建价格面板 (vectorbt)...")
        close_df, open_df, codes = self._build_price_panel()
        trade_dates = self.dl.trade_dates
        date_idx = {d: i for i, d in enumerate(trade_dates)}
        valid_codes = set(close_df.columns)
        print(f"  面板: {close_df.shape[0]} 交易日 × {close_df.shape[1]} 股票")

        print("计算涨跌停过滤矩阵...")
        limit_up, limit_down = self._build_limit_matrices(codes, trade_dates, date_idx)

        # ===== 关键优化: 缓存每个策略在每个调仓信号日的选股结果 =====
        # picks[sid][signal_date] = [code, ...]  (保持策略排序)
        print(f"\n预计算13策略选股 (每个调仓日)...")
        t_pick = time.time()
        picks = {sid: {} for sid, *_ in STRATEGIES}
        for signal_date, exec_date in schedule:
            if signal_date not in date_idx:
                continue
            indicators = self.ie.get_indicators(signal_date)
            for sid, sname, scat, sfunc in STRATEGIES:
                selected = sfunc(indicators, self.dl.name_map, self.dl.ind_map)
                # 保留排序, 过滤掉不在价格面板的代码
                codes_ordered = [r['代码'] for r in selected if r['代码'] in valid_codes]
                picks[sid][signal_date] = codes_ordered
        print(f"  选股缓存完成, 耗时 {time.time()-t_pick:.1f}s")

        # ===== 78种组合 + 13单策略基准 =====
        combos = list(combinations([s[0] for s in STRATEGIES], 2))
        print(f"\n开始回测: {len(combos)} 组合 + 13 单策略基准 = {len(combos)+13} 项")
        t0 = time.time()

        # 单策略基准 (每个策略独立选股, 取前max_positions只)
        for sidx, (sid, sname, scat, sfunc) in enumerate(STRATEGIES):
            metrics = self._run_one(
                sid, picks, schedule, date_idx, close_df, open_df,
                limit_up, limit_down, trade_dates, single=True, other_sid=None,
            )
            if metrics:
                self.single_results[sid] = metrics
            if (sidx + 1) % 5 == 0:
                print(f"  单策略基准: {sidx+1}/13 完成, 耗时 {time.time()-t0:.0f}s")

        # 两两组合 (交集)
        for cidx, (sid_a, sid_b) in enumerate(combos, 1):
            combo_key = f"{sid_a}+{sid_b}"
            metrics = self._run_one(
                combo_key, picks, schedule, date_idx, close_df, open_df,
                limit_up, limit_down, trade_dates, single=False, other_sid=sid_b,
                primary_sid=sid_a,
            )
            if metrics:
                self.results[combo_key] = metrics
            if cidx % 10 == 0:
                print(f"  组合进度: {cidx}/{len(combos)}, 耗时 {time.time()-t0:.0f}s")

        print(f"\n回测完成, 总耗时 {time.time()-t0:.1f}s")
        return self.results, self.single_results

    def _run_one(self, key, picks, schedule, date_idx, close_df, open_df,
                 limit_up, limit_down, trade_dates, single, other_sid, primary_sid=None):
        """回测单个组合/单策略, 返回指标 dict

        single=True: 单策略, 取 picks[key][:max_positions]
        single=False: 组合, 取 picks[primary_sid] 与 picks[other_sid] 的交集, 按 primary 排序取前 max_positions
        """
        codes = list(close_df.columns)
        entries = pd.DataFrame(False, index=trade_dates, columns=codes)
        exits = pd.DataFrame(False, index=trade_dates, columns=codes)

        prev_hold = set()
        empty_count = 0  # 连续空仓周数统计 (诊断用)

        for signal_date, exec_date in schedule:
            if signal_date not in date_idx:
                continue

            if single:
                ordered = picks.get(key, {}).get(signal_date, [])
                target_codes = set(ordered[:self.max_positions])
            else:
                list_a = picks.get(primary_sid, {}).get(signal_date, [])
                set_b = set(picks.get(other_sid, {}).get(signal_date, []))
                # 交集, 保持策略A的排序
                intersect = [c for c in list_a if c in set_b][:self.max_positions]
                target_codes = set(intersect)

            if not target_codes:
                empty_count += 1

            buy_set = target_codes - prev_hold
            sell_set = prev_hold - target_codes

            if exec_date in date_idx:
                for code in buy_set:
                    if not limit_up.at[exec_date, code]:
                        entries.at[exec_date, code] = True
                for code in sell_set:
                    if not limit_down.at[exec_date, code]:
                        exits.at[exec_date, code] = True

            prev_hold = target_codes

        # vectorbt 构建组合
        per_stock_pct = 1.0 / self.max_positions
        try:
            portfolio = vbt.Portfolio.from_signals(
                close=close_df, open=open_df,
                entries=entries, exits=exits, price=open_df,
                init_cash=self.initial_capital,
                fees=COMMISSION_RATE + STAMP_TAX,
                slippage=SLIPPAGE,
                size_type='Percent', size=per_stock_pct,
                accumulate=False, cash_sharing=True, group_by=True,
                freq='1D',
            )
        except Exception as e:
            return None

        return self._calc_metrics(portfolio, empty_count)

    def _calc_metrics(self, portfolio, empty_count):
        """计算收益/夏普/回撤/胜率等指标"""
        m = {}
        try:
            nav = portfolio.value()
            if isinstance(nav, pd.DataFrame):
                nav = nav.iloc[:, 0]
            returns = nav.pct_change().dropna()

            total_return = float(nav.iloc[-1] / self.initial_capital - 1) * 100
            n_days = len(nav)
            ann_factor = 252.0 / n_days if n_days > 0 else 0
            ann_return = ((nav.iloc[-1] / self.initial_capital) ** ann_factor - 1) * 100 if n_days > 0 else 0

            rf_daily = (1 + 0.02) ** (1 / 252) - 1
            excess = returns - rf_daily
            sharpe = float(excess.mean() / returns.std() * (252 ** 0.5)) if returns.std() > 0 else 0

            downside = returns[returns < 0]
            sortino = float(excess.mean() / downside.std() * (252 ** 0.5)) if len(downside) > 1 and downside.std() > 0 else 0

            peak = nav.cummax()
            dd = (nav - peak) / peak
            max_dd = float(dd.min() * 100)
            calmar = ann_return / abs(max_dd) if max_dd != 0 else 0

            m = {
                'final_nav': round(float(nav.iloc[-1]), 0),
                'total_return': round(total_return, 2),
                'ann_return': round(ann_return, 2),
                'sharpe': round(sharpe, 2),
                'sortino': round(sortino, 2),
                'max_drawdown': round(max_dd, 2),
                'calmar': round(calmar, 2),
                'empty_weeks': empty_count,
            }
        except Exception:
            return None

        # 胜率/盈亏比
        try:
            trades = portfolio.trades.records_readable
            closed = []
            for _, t in trades.iterrows():
                status = str(t.get('Status', ''))
                if status == 'Closed':
                    ret = float(t.get('Return', 0) or 0)
                    closed.append(ret)
            wins = sum(1 for r in closed if r > 0)
            total_closed = len(closed)
            m['win_rate'] = round(wins / total_closed * 100, 2) if total_closed > 0 else 0
            m['trades'] = total_closed
            win_rets = [r * 100 for r in closed if r > 0]
            loss_rets = [abs(r) * 100 for r in closed if r <= 0]
            avg_win = sum(win_rets) / len(win_rets) if win_rets else 0
            avg_loss = sum(loss_rets) / len(loss_rets) if loss_rets else 0
            m['profit_loss_ratio'] = round(avg_win / avg_loss, 2) if avg_loss > 0 else 0
        except Exception:
            m['win_rate'] = 0
            m['trades'] = 0
            m['profit_loss_ratio'] = 0
        return m


# ==================== 汇总输出 ====================

STRAT_NAME = {sid: sname for sid, sname, scat, sfunc in STRATEGIES}
STRAT_CAT = {sid: scat for sid, sname, scat, sfunc in STRATEGIES}


def print_summary(combo_results, single_results, max_positions):
    """控制台汇总: 78组合 + 单策略基准对比"""
    print("\n" + "=" * 92)
    print(f"  策略两两组合回测汇总 (交集规则, {BACKTEST_START} ~ {BACKTEST_END})")
    print("=" * 92)

    # ---- 单策略基准 ----
    print("\n【单策略基准】")
    print(f"  {'策略':<22} {'期末净值':>10} {'收益率':>9} {'最大回撤':>9} {'夏普':>7} {'胜率':>7} {'交易':>6}")
    print("  " + "-" * 80)
    singles = sorted(single_results.items(), key=lambda x: x[1]['total_return'], reverse=True)
    for sid, m in singles:
        print(f"  #{sid} {STRAT_NAME[sid]:<18} {m['final_nav']:>10,.0f} "
              f"{m['total_return']:>+8.2f}% {m['max_drawdown']:>+8.2f}% "
              f"{m['sharpe']:>7.2f} {m['win_rate']:>6.1f}% {m['trades']:>6}")

    # ---- 78组合 ----
    print("\n【78种组合 (交集) — 按收益率降序】")
    print(f"  {'组合':<28} {'期末净值':>10} {'收益率':>9} {'最大回撤':>9} {'夏普':>7} {'胜率':>7} {'交易':>6} {'空仓周':>6}")
    print("  " + "-" * 92)
    combos = sorted(combo_results.items(), key=lambda x: x[1]['total_return'], reverse=True)
    for i, (key, m) in enumerate(combos):
        a, b = key.split("+")
        name = f"#{a}{STRAT_NAME[a][:6]}+#{b}{STRAT_NAME[b][:6]}"
        marker = " ★" if i < 10 else (" ▽" if i >= len(combos) - 5 else "  ")
        print(f"{marker}{name:<26} {m['final_nav']:>10,.0f} "
              f"{m['total_return']:>+8.2f}% {m['max_drawdown']:>+8.2f}% "
              f"{m['sharpe']:>7.2f} {m['win_rate']:>6.1f}% {m['trades']:>6} {m['empty_weeks']:>6}")

    # ---- Top10 明细 ----
    print("\n【Top 10 组合明细】")
    print(f"  {'组合':<28} {'收益率':>9} {'年化':>8} {'夏普':>7} {'Sortino':>8} {'回撤':>8} {'Calmar':>7} {'胜率':>7} {'盈亏比':>7}")
    print("  " + "-" * 92)
    for key, m in combos[:10]:
        a, b = key.split("+")
        name = f"#{a}{STRAT_NAME[a][:6]}+#{b}{STRAT_NAME[b][:6]}"
        print(f"  {name:<28} {m['total_return']:>+8.2f}% {m['ann_return']:>+7.2f}% "
              f"{m['sharpe']:>7.2f} {m['sortino']:>8.2f} {m['max_drawdown']:>+7.2f}% "
              f"{m['calmar']:>7.2f} {m['win_rate']:>6.1f}% {m['profit_loss_ratio']:>7.2f}")

    # ---- 组合 vs 单策略对比 ----
    print("\n【组合 vs 最佳单策略 对比】")
    best_single_ret = max(m['total_return'] for m in single_results.values()) if single_results else 0
    best_single_sid = max(single_results, key=lambda s: single_results[s]['total_return']) if single_results else "?"
    beat_count = sum(1 for m in combo_results.values() if m['total_return'] > best_single_ret)
    avg_combo = sum(m['total_return'] for m in combo_results.values()) / len(combo_results) if combo_results else 0
    print(f"  最佳单策略: #{best_single_sid} {STRAT_NAME.get(best_single_sid,'')} = {best_single_ret:+.2f}%")
    print(f"  最佳组合:   {combos[0][0]} = {combos[0][1]['total_return']:+.2f}%")
    print(f"  组合平均收益: {avg_combo:+.2f}%")
    print(f"  跑赢最佳单策略的组合数: {beat_count}/{len(combo_results)}")
    print(f"  组合中位数收益: {combos_median(combos):+.2f}%")


def combos_median(combos):
    import statistics
    rets = [m['total_return'] for _, m in combos]
    return statistics.median(rets) if rets else 0


# ==================== 主入口 ====================

def main():
    if vbt is None:
        print("错误: vectorbt 未安装, 请运行 pip install vectorbt")
        return

    warmup_start = f"{int(BACKTEST_START[:4]) - 1}-07-01"
    print("=" * 92)
    print("  策略两两组合回测 (13策略 C(13,2)=78组合, 交集规则)")
    print("=" * 92)
    print(f"  回测期: {BACKTEST_START} ~ {BACKTEST_END}")
    print(f"  数据预热: {warmup_start}")
    print(f"  初始资金: {INITIAL_CAPITAL:,}  最大持仓: {MAX_POSITIONS}  调仓: 每周")
    print(f"  成本: 佣金万2.5 + 印花税万5 + 滑点千1  (T+1, 涨跌停过滤)")
    print(f"  vectorbt: {vbt.__version__}")
    print()

    # Phase 1: 数据加载
    print("[Phase 1] 数据加载")
    t0 = time.time()
    dl = DataLoader(backtest.DB_PATH, BACKTEST_START, BACKTEST_END, warmup_start)
    dl.load()
    print(f"  耗时: {time.time()-t0:.1f}s")

    # Phase 2: 指标预计算
    print("\n[Phase 2] 指标预计算")
    ie = IndicatorEngine(dl)
    ie.precompute_all()

    # Phase 3: 组合回测
    print("\n[Phase 3] 组合回测执行")
    engine = ComboBacktester(dl, ie, initial_capital=INITIAL_CAPITAL, max_positions=MAX_POSITIONS)
    combo_results, single_results = engine.run()

    # Phase 4: 汇总
    print_summary(combo_results, single_results, MAX_POSITIONS)
    print(f"\n完成! 总耗时 {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
