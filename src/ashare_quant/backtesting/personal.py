"""
个人策略候选回测 (personal_strategy_backtest.py)

目标: 基于已有13策略与优化因子, 生成更适合个人使用的候选策略,
      分别在 2025年至今 和 2026年至今 双周期验证。

A股规则: T+1次日开盘执行 / 涨跌停过滤 / 佣金万2.5+印花税万5+滑点千1
调仓: 每周最后交易日选股, 次周首日开盘调仓
"""

import sys
import time
import sqlite3
import copy
from datetime import datetime
from collections import defaultdict

import pandas as pd
import numpy as np

try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass

from ashare_quant.backtesting import classic as backtest
from ashare_quant.backtesting.classic import (
    DataLoader, IndicatorEngine,
    COMMISSION_RATE, STAMP_TAX, SLIPPAGE, INITIAL_CAPITAL, MAX_POSITIONS,
)
from ashare_quant.strategies import factors as sf
from ashare_quant.strategies.personal import (
    PERSONAL_STRATEGIES,
    P4_EXCLUDE_INDUSTRY_KW,
    _p4_industry_excluded,
    personal_p1_quality_momentum_soft,
    personal_p2_low_drawdown_reversal_momentum,
    personal_p3_growth_quality_momentum,
    personal_p4_balanced_three_factor,
    risk_penalty,
    safe_num,
    vol_momentum_score,
)

try:
    import vectorbt as vbt
except Exception as e:
    print(f"vectorbt导入失败: {e}")
    vbt = None


# ==================== 回测引擎 ====================

class PersonalBacktester:
    def __init__(self, dl, ie, initial_capital=INITIAL_CAPITAL, max_positions=10):
        self.dl = dl
        self.ie = ie
        self.initial_capital = initial_capital
        self.max_positions = max_positions

    def _get_limit_pct(self, code):
        num = code.split('.')[-1]
        return 0.20 if (num.startswith('3') or num.startswith('68')) else 0.10

    def get_schedule(self):
        weeks = defaultdict(list)
        for dt_str in self.dl.trade_dates:
            d = datetime.strptime(dt_str, '%Y-%m-%d')
            iso = d.isocalendar()
            weeks[(iso[0], iso[1])].append(dt_str)
        keys = sorted(weeks.keys())
        schedule = []
        for i, k in enumerate(keys):
            signal = weeks[k][-1]
            if i + 1 < len(keys):
                execute = weeks[keys[i+1]][0]
            else:
                execute = self.dl.get_next_trade_date(signal)
            if execute:
                schedule.append((signal, execute))
        return schedule

    def build_panels(self):
        trade_dates = self.dl.trade_dates
        codes = sorted([c for c, b in self.dl.kline.items() if b['dates'] and b['dates'][-1] >= trade_dates[0]])
        close_data, open_data = {}, {}
        for code in codes:
            b = self.dl.kline[code]
            close_data[code] = pd.Series(b['closes'], index=b['dates'], dtype=float)
            open_data[code] = pd.Series(b['opens'], index=b['dates'], dtype=float)
        close_df = pd.DataFrame(close_data).reindex(trade_dates).ffill()
        open_df = pd.DataFrame(open_data).reindex(trade_dates)
        open_df = open_df.where(open_df > 0, close_df)
        return close_df, open_df, list(close_df.columns)

    def build_limits(self, codes, trade_dates):
        date_idx = {d: i for i, d in enumerate(trade_dates)}
        up = pd.DataFrame(False, index=trade_dates, columns=codes)
        down = pd.DataFrame(False, index=trade_dates, columns=codes)
        for code in codes:
            b = self.dl.kline[code]
            lp = self._get_limit_pct(code)
            for i in range(1, len(b['dates'])):
                d = b['dates'][i]
                if d not in date_idx:
                    continue
                pc = b['closes'][i-1]
                op = b['opens'][i]
                if pc <= 0 or op <= 0:
                    continue
                if op >= pc * (1 + lp) - 0.01:
                    up.at[d, code] = True
                elif op <= pc * (1 - lp) + 0.01:
                    down.at[d, code] = True
        return up, down

    def run(self):
        trade_dates = self.dl.trade_dates
        schedule = self.get_schedule()
        close_df, open_df, codes = self.build_panels()
        limit_up, limit_down = self.build_limits(codes, trade_dates)
        date_idx = {d: i for i, d in enumerate(trade_dates)}

        results = {}
        for sid, name, func in PERSONAL_STRATEGIES:
            entries = pd.DataFrame(False, index=trade_dates, columns=codes)
            exits = pd.DataFrame(False, index=trade_dates, columns=codes)
            prev_hold = set()
            empty_weeks = 0
            for signal, execute in schedule:
                indicators = self.ie.get_indicators(signal)
                if sid == 'P4':
                    selected = func(indicators, self.dl.name_map, self.dl.ind_map, 0)
                    ranked_codes = [r[sf.COL_CODE] for r in selected if r[sf.COL_CODE] in close_df.columns]
                    rank_map = {code: idx for idx, code in enumerate(ranked_codes)}
                    target_list = []
                    industry_counts = defaultdict(int)
                    for code in ranked_codes:
                        if code not in prev_hold or rank_map.get(code, 999) >= 30:
                            continue
                        industry = self.dl.ind_map.get(code, '')
                        if industry_counts[industry] >= 2:
                            continue
                        target_list.append(code)
                        industry_counts[industry] += 1
                        if len(target_list) >= self.max_positions:
                            break
                    for code in ranked_codes[:self.max_positions]:
                        if len(target_list) >= self.max_positions:
                            break
                        if code in target_list:
                            continue
                        industry = self.dl.ind_map.get(code, '')
                        if industry_counts[industry] >= 2:
                            continue
                        target_list.append(code)
                        industry_counts[industry] += 1
                    target = set(target_list)
                else:
                    selected = func(indicators, self.dl.name_map, self.dl.ind_map, self.max_positions)
                    target = {r['代码'] for r in selected if r['代码'] in close_df.columns}
                if not target:
                    empty_weeks += 1
                buy = target - prev_hold
                sell = prev_hold - target
                if execute in date_idx:
                    for c in buy:
                        if not limit_up.at[execute, c]:
                            entries.at[execute, c] = True
                    for c in sell:
                        if not limit_down.at[execute, c]:
                            exits.at[execute, c] = True
                prev_hold = target

            pf = vbt.Portfolio.from_signals(
                close=close_df, open=open_df,
                entries=entries, exits=exits, price=open_df,
                init_cash=self.initial_capital,
                fees=COMMISSION_RATE + STAMP_TAX,
                slippage=SLIPPAGE,
                size_type='Percent', size=1.0 / self.max_positions,
                accumulate=False, cash_sharing=True, group_by=True,
                freq='1D',
            )
            results[sid] = self.calc_metrics(pf, name, empty_weeks)
            print(f"  {sid} {name}: {results[sid]['total_return']:+.2f}% 回撤{results[sid]['max_drawdown']:+.2f}% 夏普{results[sid]['sharpe']:.2f}")
        return results

    def calc_metrics(self, pf, name, empty_weeks):
        nav = pf.value()
        if isinstance(nav, pd.DataFrame):
            nav = nav.iloc[:, 0]
        returns = nav.pct_change().dropna()
        total_return = (nav.iloc[-1] / self.initial_capital - 1) * 100
        ann_factor = 252.0 / len(nav)
        ann_return = ((nav.iloc[-1] / self.initial_capital) ** ann_factor - 1) * 100
        rf_daily = (1 + 0.02) ** (1 / 252) - 1
        excess = returns - rf_daily
        sharpe = excess.mean() / returns.std() * (252 ** 0.5) if returns.std() > 0 else 0
        peak = nav.cummax()
        dd = (nav - peak) / peak
        max_dd = dd.min() * 100
        trades = pf.trades.records_readable
        closed = []
        for _, t in trades.iterrows():
            if str(t.get('Status', '')) == 'Closed':
                closed.append(float(t.get('Return', 0) or 0))
        wins = sum(1 for r in closed if r > 0)
        win_rate = wins / len(closed) * 100 if closed else 0
        return {
            'name': name,
            'final_nav': round(float(nav.iloc[-1]), 0),
            'total_return': round(float(total_return), 2),
            'ann_return': round(float(ann_return), 2),
            'max_drawdown': round(float(max_dd), 2),
            'sharpe': round(float(sharpe), 2),
            'win_rate': round(float(win_rate), 2),
            'trades': len(closed),
            'empty_weeks': empty_weeks,
        }


def period_loader(base_dl, start, end):
    dl = copy.copy(base_dl)
    dl.backtest_start = start
    dl.backtest_end = end
    dl.trade_dates = [d for d in base_dl.trade_dates if start <= d <= end]
    return dl


def run_period(start, end, base_dl=None, ie=None):
    warmup = f"{int(start[:4])-1}-07-01"
    print("\n" + "=" * 80)
    print(f"个人策略候选回测: {start} ~ {end}")
    print("=" * 80)
    if base_dl is None or ie is None:
        dl = DataLoader(backtest.DB_PATH, start, end, warmup)
        dl.load()
        ie = IndicatorEngine(dl)
        ie.precompute_all()
    else:
        dl = period_loader(base_dl, start, end)
        print(f"  复用共享数据: {len(dl.trade_dates)} 个交易日 "
              f"({dl.trade_dates[0] if dl.trade_dates else '?'} ~ "
              f"{dl.trade_dates[-1] if dl.trade_dates else '?'})")
    engine = PersonalBacktester(dl, ie, INITIAL_CAPITAL, MAX_POSITIONS)
    results = engine.run()
    print("\n汇总:")
    print(f"  {'策略':<20} {'期末净值':>10} {'收益率':>9} {'年化':>8} {'回撤':>8} {'夏普':>7} {'胜率':>7} {'交易':>6} {'空仓':>6}")
    print("  " + "-" * 86)
    for sid, m in sorted(results.items(), key=lambda x: x[1]['total_return'], reverse=True):
        print(f"  {sid} {m['name']:<16} {m['final_nav']:>10,.0f} {m['total_return']:>+8.2f}% {m['ann_return']:>+7.2f}% "
              f"{m['max_drawdown']:>+7.2f}% {m['sharpe']:>7.2f} {m['win_rate']:>6.1f}% {m['trades']:>6} {m['empty_weeks']:>6}")
    return results


def latest_trade_date():
    conn = sqlite3.connect(backtest.DB_PATH, timeout=30)
    try:
        return conn.execute("SELECT MAX(date) FROM kline_daily").fetchone()[0]
    finally:
        conn.close()


def main():
    if vbt is None:
        raise SystemExit('vectorbt 不可用')
    t0 = time.time()
    start1 = '2025-01-02'
    start2 = '2026-01-02'
    end = latest_trade_date()

    warmup = f"{int(start1[:4])-1}-07-01"
    print("\n" + "=" * 80)
    print(f"共享数据加载与指标预计算: {start1} ~ {end}")
    print("=" * 80)
    dl = DataLoader(backtest.DB_PATH, start1, end, warmup)
    dl.load()
    ie = IndicatorEngine(dl)
    ie.precompute_all()

    r1 = run_period(start1, end, dl, ie)
    r2 = run_period(start2, end, dl, ie)
    print(f"\n完成, 总耗时 {time.time()-t0:.1f}s")


if __name__ == '__main__':
    main()
