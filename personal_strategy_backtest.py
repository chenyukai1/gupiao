"""
个人策略候选回测 (personal_strategy_backtest.py)

目标: 基于已有13策略与优化因子, 生成更适合个人使用的候选策略,
      分别在 2025年至今 和 2026年至今 双周期验证。

A股规则: T+1次日开盘执行 / 涨跌停过滤 / 佣金万2.5+印花税万5+滑点千1
调仓: 每周最后交易日选股, 次周首日开盘调仓
"""

import os
import sys
import time
import sqlite3
import copy
from datetime import datetime
from collections import defaultdict

import pandas as pd
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass

import backtest
import strategy_factors as sf
from backtest import (
    DataLoader, IndicatorEngine, STRATEGIES,
    COMMISSION_RATE, STAMP_TAX, SLIPPAGE, INITIAL_CAPITAL, MAX_POSITIONS,
)
from multi_strategy import (
    strategy_06_bias_oversold, strategy_10_peg, strategy_11_quality,
    strategy_12_momentum_quality,
)

try:
    import vectorbt as vbt
except Exception as e:
    print(f"vectorbt导入失败: {e}")
    vbt = None


# ==================== 工具 ====================

def safe_num(x, default=0.0):
    return sf.safe_num(x, default)


def risk_penalty(ind):
    """财务风险软排雷: 返回扣分 (0~50)。"""
    return sf.risk_penalty(ind)


def vol_momentum_score(ind):
    """动量+量能健康分"""
    return sf.volume_momentum_score(ind)


# ==================== 个人候选策略 ====================

def personal_p1_quality_momentum_soft(indicators, name_map, ind_map, top_n=10):
    """P1: 质量动量软排雷

    逻辑: 质量(ROE/毛利/盈利) + 动量(60日涨幅) + 现金流/变脸软扣分。
    目标: 保留 #11+#12 的弹性, 但不过度硬过滤。
    """
    rows = []
    for code, ind in indicators.items():
        roe = safe_num(ind.get('roe'))
        gm = safe_num(ind.get('gm'))
        ni = safe_num(ind.get('ni'))
        mom = ind.get('momentum_60d')
        if mom is None or ni <= 0 or roe < 8:
            continue
        # 质量分
        quality = min(35, roe * 0.8) + min(20, max(0, gm) * 0.25)
        # 动量量能分
        momentum = vol_momentum_score(ind)
        # 成长分
        growth = max(-10, min(20, safe_num(ind.get('np_yoy')) * 0.2))
        # 风险扣分
        penalty = risk_penalty(ind)
        score = quality + momentum + growth - penalty
        if score <= 0:
            continue
        rows.append({'代码': code, '名称': name_map.get(code, ''), 'score': score})
    rows.sort(key=lambda x: x['score'], reverse=True)
    return rows[:top_n]


def personal_p2_low_drawdown_reversal_momentum(indicators, name_map, ind_map, top_n=10):
    """P2: 低回撤动量反转

    逻辑: 乖离超卖(BIAS<-10)后, 只选质量/动量仍在的股票。
    目标: 接近之前回测里表现好的 #06+#12, 主打低回撤。
    """
    rows = []
    for code, ind in indicators.items():
        bias = ind.get('bias20')
        mom = ind.get('momentum_60d')
        roe = safe_num(ind.get('roe'))
        if bias is None or mom is None:
            continue
        if bias > -6:          # 放宽#06原始<-10, 增加样本
            continue
        if roe < 8:
            continue
        # 超卖越深越加分, 但动量不能太差
        score = abs(bias) * 2 + vol_momentum_score(ind) * 0.7 + roe * 0.4 - risk_penalty(ind)
        if score <= 0:
            continue
        rows.append({'代码': code, '名称': name_map.get(code, ''), 'score': score})
    rows.sort(key=lambda x: x['score'], reverse=True)
    return rows[:top_n]


def personal_p3_growth_quality_momentum(indicators, name_map, ind_map, top_n=10):
    """P3: 成长质量动量

    逻辑: PEG成长 + 动量质量, 重点看利润增速/估值/趋势。
    """
    rows = []
    for code, ind in indicators.items():
        pe = ind.get('pe')
        np_yoy = ind.get('np_yoy')
        roe = safe_num(ind.get('roe'))
        mom = ind.get('momentum_60d')
        if not pe or pe <= 0 or pe > 60 or not np_yoy or np_yoy <= 0 or mom is None:
            continue
        peg = pe / np_yoy
        if peg > 1.2:
            continue
        score = (1.2 - peg) * 35 + vol_momentum_score(ind) + roe * 0.5 - risk_penalty(ind)
        if score <= 0:
            continue
        rows.append({'代码': code, '名称': name_map.get(code, ''), 'score': score})
    rows.sort(key=lambda x: x['score'], reverse=True)
    return rows[:top_n]


# P4 行业排除关键词 (匹配证监会大类 ind_map)
# 用户指定: 银行/煤炭/地产/中药/白酒; 红利股用行业代理近似(钢铁/电力/高速/石油/燃气)
P4_EXCLUDE_INDUSTRY_KW = [
    '货币金融',        # 银行
    '煤炭开采',        # 煤炭
    '房地产',          # 地产
    '医药制造',        # 中药 (证监会大类近似=全部医药制造)
    '酒、饮料',        # 白酒 (证监会大类近似=全部酒/饮料/茶)
    # ── 红利股行业代理 (典型高股息低估值行业) ──
    '黑色金属冶炼',    # 钢铁
    '电力、热力',      # 电力
    '道路运输',        # 高速公路
    '石油和天然气开采',# 石油
    '燃气生产',        # 燃气
]


def _p4_industry_excluded(industry):
    """判断行业是否在 P4 排除名单"""
    if not industry:
        return False
    return any(kw in industry for kw in P4_EXCLUDE_INDUSTRY_KW)


def personal_p4_balanced_three_factor(indicators, name_map, ind_map, top_n=0):
    """P4: 均衡三因子

    逻辑: 质量 + 成长 + 动量 + 估值, 风险软扣分。
    目标: 收益/回撤更均衡, 作为最终个人策略候选。

    过滤: 动量硬门槛(剔深跌) + 行业排除(银行/煤炭/地产/中药/白酒/红利代理)。
    top_n=0 表示不限制 (网页展示全部候选); 回测引擎会显式传 max_positions(=10)。
    """
    return sf.p4_aggressive_rows(indicators, name_map, ind_map, top_n=top_n, max_per_industry=2)
    rows = []
    for code, ind in indicators.items():
        roe = safe_num(ind.get('roe'))
        gm = safe_num(ind.get('gm'))
        ni = safe_num(ind.get('ni'))
        mom = ind.get('momentum_60d')
        pe = ind.get('pe')
        pb = ind.get('pb')
        if mom is None or ni <= 0 or roe < 6:
            continue
        # ── 行业排除: 银行/煤炭/地产/中药/白酒 + 红利代理 ──
        if _p4_industry_excluded(ind_map.get(code, '')):
            continue
        # ── 动量硬门槛: 剔除深跌/下降趋势股 ──
        # 避免"业绩好但股价崩"的股票靠基本面高分入选 (如江苏索普 60日-42%)
        if mom < -20:
            continue
        ma60 = safe_num(ind.get('ma60'))
        price = safe_num(ind.get('price'))
        if ma60 > 0 and price > 0:
            dev_ma60 = (price / ma60 - 1) * 100
            if dev_ma60 < -15:          # 低于MA60超15%, 处于明显下降趋势
                continue
        else:
            dev_ma60 = 0
        quality = min(30, roe * 0.9) + min(15, max(0, gm) * 0.2)
        growth = max(-10, min(25, safe_num(ind.get('np_yoy')) * 0.25))
        momentum = vol_momentum_score(ind) * 0.8
        valuation = 0
        if pe and pe > 0:
            valuation += max(-10, min(15, (35 - pe) * 0.5))
        if pb and pb > 0:
            valuation += max(-8, min(8, (4 - pb) * 1.5))
        score = quality + growth + momentum + valuation - risk_penalty(ind)
        if score <= 10:
            continue
        row = {
            '代码': code,
            '名称': name_map.get(code, ''),
            '行业': ind_map.get(code, ''),
            '现价': ind.get('price'),
            '涨跌%': ind.get('change_pct'),
            'PE': ind.get('pe'),
            'PB': ind.get('pb'),
            'ROE%': ind.get('roe'),
            '净利润(亿)': round(ind.get('ni') / 1e8, 2) if ind.get('ni') else None,
            'score': round(score, 2),
            '60日涨幅%': round(mom, 2) if mom is not None else None,
            '净利增速%': round(ind.get('np_yoy'), 2) if ind.get('np_yoy') is not None else None,
            '风险扣分': round(risk_penalty(ind), 2),
        }
        rows.append(row)
    rows.sort(key=lambda x: x['score'], reverse=True)
    return rows if top_n <= 0 else rows[:top_n]


PERSONAL_STRATEGIES = [
    ('P1', '质量动量软排雷', personal_p1_quality_momentum_soft),
    ('P2', '低回撤动量反转', personal_p2_low_drawdown_reversal_momentum),
    ('P3', '成长质量动量', personal_p3_growth_quality_momentum),
    ('P4', '进攻成长动量', personal_p4_balanced_three_factor),
]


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


if __name__ == '__main__':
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
