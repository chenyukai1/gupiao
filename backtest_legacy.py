"""
多策略回测系统 - 13策略历史模拟
每策略初始资金100万, 最多持仓10只, 每周五选股/下周一执行
输出: 回测报告Excel + 净值曲线PNG
"""

import sqlite3
import os
import sys
import time
import bisect
import argparse
from datetime import datetime, date, timedelta
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import techlib
from multi_strategy import (
    strategy_01_ma_bull, strategy_02_macd_golden, strategy_03_boll_mid_breakout,
    strategy_04_rsi_oversold, strategy_05_boll_lower_rebound, strategy_06_bias_oversold,
    strategy_07_volume_breakout, strategy_08_volume_shrink, strategy_09_graham,
    strategy_10_peg, strategy_11_quality, strategy_12_momentum_quality,
    strategy_13_low_vol_quality,
)

# ==================== 配置 ====================
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "a_stock.db")

STRATEGIES = [
    ("01", "均线多头排列", "A-趋势", strategy_01_ma_bull),
    ("02", "MACD金叉趋势", "A-趋势", strategy_02_macd_golden),
    ("03", "布林带突破中轨", "A-趋势", strategy_03_boll_mid_breakout),
    ("04", "RSI超卖反弹", "B-回归", strategy_04_rsi_oversold),
    ("05", "布林下轨反弹", "B-回归", strategy_05_boll_lower_rebound),
    ("06", "乖离率超卖", "B-回归", strategy_06_bias_oversold),
    ("07", "放量突破", "C-量价", strategy_07_volume_breakout),
    ("08", "缩量回调", "C-量价", strategy_08_volume_shrink),
    ("09", "格雷厄姆价值", "D-基本面", strategy_09_graham),
    ("10", "PEG成长", "D-基本面", strategy_10_peg),
    ("11", "高质量", "D-基本面", strategy_11_quality),
    ("12", "动量+质量", "E-多因子", strategy_12_momentum_quality),
    ("13", "低波动+高ROE", "E-多因子", strategy_13_low_vol_quality),
]

# ==================== 月度工具函数 ====================

def generate_month_ranges(start_date_str, end_date_str):
    """生成回测期内所有月份的起止日期列表
    返回: (month_starts, month_ends, month_labels)
    """
    from calendar import monthrange
    start_d = datetime.strptime(start_date_str, "%Y-%m-%d")
    end_d = datetime.strptime(end_date_str, "%Y-%m-%d")
    # 从回测起始月份的第一天开始
    current = date(start_d.year, start_d.month, 1)
    end_limit = date(end_d.year, end_d.month, 1)
    starts, ends, labels = [], [], []
    while current <= end_limit:
        yr, mo = current.year, current.month
        _, last_day = monthrange(yr, mo)
        ms = f"{yr:04d}-{mo:02d}-01"
        me = f"{yr:04d}-{mo:02d}-{last_day:02d}"
        label = f"{yr % 100:02d}/{mo:02d}"  # e.g. "25/01"
        starts.append(ms)
        ends.append(me)
        labels.append(label)
        # 下个月
        if mo == 12:
            current = date(yr + 1, 1, 1)
        else:
            current = date(yr, mo + 1, 1)
    return starts, ends, labels


# ==================== DataLoader ====================

class DataLoader:
    def __init__(self, db_path, backtest_start, backtest_end, warmup_start):
        self.db_path = db_path
        self.backtest_start = backtest_start
        self.backtest_end = backtest_end
        self.warmup_start = warmup_start
        self.kline = {}
        self.trade_dates = []
        self.name_map = {}
        self.ind_map = {}
        self.st_set = set()
        self.fundamentals = {}

    def load(self):
        conn = sqlite3.connect(self.db_path, timeout=60)
        print("  加载K线数据...")
        rows = conn.execute(
            "SELECT code, date, open, close, high, low, volume, amount "
            "FROM kline_daily WHERE date >= ? ORDER BY code, date",
            (self.warmup_start,)
        ).fetchall()
        print(f"    原始K线记录: {len(rows)}")
        for code, dt, o, c, h, l, v, a in rows:
            if code not in self.kline:
                self.kline[code] = {
                    'dates': [], 'opens': [], 'closes': [], 'highs': [],
                    'lows': [], 'volumes': [], 'amounts': []
                }
            k = self.kline[code]
            k['dates'].append(dt)
            k['opens'].append(o or 0)
            k['closes'].append(c or 0)
            k['highs'].append(h or 0)
            k['lows'].append(l or 0)
            k['volumes'].append(v or 0)
            k['amounts'].append(a or 0)
        print(f"    股票数: {len(self.kline)}")

        print("  加载交易日历...")
        td_rows = conn.execute(
            "SELECT DISTINCT date FROM kline_daily WHERE date >= ? AND date <= ? ORDER BY date",
            (self.backtest_start, self.backtest_end)
        ).fetchall()
        self.trade_dates = [r[0] for r in td_rows]
        print(f"    回测交易日: {len(self.trade_dates)} 天 ({self.trade_dates[0] if self.trade_dates else '?'} ~ {self.trade_dates[-1] if self.trade_dates else '?'})")

        print("  加载股票信息...")
        for code, name in conn.execute("SELECT code, name FROM stock_info").fetchall():
            self.name_map[code] = name or ""
        for code, ind in conn.execute("SELECT code, industry FROM stock_industry").fetchall():
            self.ind_map[code] = ind or ""
        self.st_set = {c for c, n in self.name_map.items() if "ST" in n}
        print(f"    股票: {len(self.name_map)} 只, ST: {len(self.st_set)} 只")

        print("  加载基本面数据...")
        fund_rows = conn.execute(
            "SELECT code, eps, bps, roe, gross_margin, net_profit, "
            "net_profit_yoy, revenue_yoy, ocfps, year "
            "FROM fundamentals WHERE quarter = 4"
        ).fetchall()
        for r in fund_rows:
            code, eps, bps, roe, gm, ni, np_yoy, rev_yoy, ocfps, year = r
            if code not in self.fundamentals:
                self.fundamentals[code] = {}
            self.fundamentals[code][year] = {
                'eps': eps, 'bps': bps, 'roe': roe, 'gm': gm,
                'ni': ni, 'np_yoy': np_yoy, 'rev_yoy': rev_yoy, 'ocfps': ocfps
            }
        print(f"    基本面: {len(self.fundamentals)} 只股票")
        conn.close()

    def get_fund_year(self, date_str):
        """获取截至某日期可用的最新年报年份 (year年年报从year+1年5月1日起可用)"""
        d = datetime.strptime(date_str, "%Y-%m-%d")
        if d.month >= 5:
            return d.year - 1
        return d.year - 2

    def get_fund_for_date(self, fund_code, date_str):
        year = self.get_fund_year(date_str)
        for y in range(year, year - 5, -1):
            if fund_code in self.fundamentals and y in self.fundamentals[fund_code]:
                return self.fundamentals[fund_code][y]
        return {}

    def get_next_trade_date(self, date_str):
        idx = bisect.bisect_right(self.trade_dates, date_str)
        if idx < len(self.trade_dates):
            return self.trade_dates[idx]
        return None

    def code_to_fund(self, code):
        if "." in code:
            return code.split(".", 1)[1]
        return code


# ==================== IndicatorEngine ====================

class IndicatorEngine:
    def __init__(self, data_loader):
        self.dl = data_loader
        self.precomputed = {}

    def precompute_all(self):
        total = len(self.dl.kline)
        done = 0
        t0 = time.time()
        for code, bars in self.dl.kline.items():
            closes = bars['closes']
            highs = bars['highs']
            lows = bars['lows']
            n = len(closes)
            if n < 35:
                done += 1
                continue

            p = {'dates': bars['dates'], 'n': n}

            # 均线序列
            p['ma5'] = techlib.calc_ma_series(closes, 5)
            p['ma10'] = techlib.calc_ma_series(closes, 10)
            p['ma20'] = techlib.calc_ma_series(closes, 20)
            p['ma60'] = techlib.calc_ma_series(closes, 60)

            # MACD序列
            dif, dea, hist = techlib.calc_macd(closes)
            p['dif'] = dif if dif else [None] * n
            p['dea'] = dea if dea else [None] * n
            p['hist'] = hist if hist else [None] * n

            # 布林带序列
            bu, bm, bl = techlib.calc_bollinger_series(closes)
            p['boll_u'] = bu
            p['boll_m'] = bm
            p['boll_l'] = bl

            # RSI序列
            p['rsi'] = techlib.calc_rsi_series(closes, 14)

            # 动量 (滚动60日)
            mom = [None] * n
            for i in range(60, n):
                if closes[i - 60] > 0:
                    mom[i] = round((closes[i] / closes[i - 60] - 1) * 100, 2)
            p['mom'] = mom

            # 波动率 (滚动60日年化)
            vol_arr = [None] * n
            for i in range(61, n):
                rets = []
                for j in range(i - 59, i + 1):
                    if closes[j - 1] > 0:
                        rets.append(closes[j] / closes[j - 1] - 1)
                if len(rets) >= 59:
                    mean_r = sum(rets) / len(rets)
                    var_r = sum((r - mean_r) ** 2 for r in rets) / len(rets)
                    vol_arr[i] = round((var_r ** 0.5) * (252 ** 0.5) * 100, 2)
            p['vol'] = vol_arr

            self.precomputed[code] = p
            done += 1
            if done % 500 == 0:
                elapsed = time.time() - t0
                print(f"    预计算进度: {done}/{total} ({elapsed:.0f}s)")

        elapsed = time.time() - t0
        print(f"    预计算完成: {len(self.precomputed)} 只有效股票, 耗时 {elapsed:.1f}s")

    def get_indicators(self, date_str):
        """返回 {code: indicators_dict}, 格式与 multi_strategy.compute_all_indicators() 一致"""
        indicators = {}
        for code, p in self.precomputed.items():
            dates = p['dates']
            idx = bisect.bisect_right(dates, date_str) - 1
            if idx < 64:
                continue

            # 停牌检测
            if p.get('_volumes') is None:
                p['_volumes'] = self.dl.kline[code]['volumes']
            volumes = p['_volumes']
            if volumes[idx] == 0:
                continue

            opens = self.dl.kline[code]['opens']
            closes = self.dl.kline[code]['closes']
            highs = self.dl.kline[code]['highs']
            lows = self.dl.kline[code]['lows']

            price = closes[idx]
            opn = opens[idx]
            prev_close = closes[idx - 1] if idx >= 1 else price

            ind = {
                'price': price,
                'prev_close': prev_close,
                'open': opn,
                'high': highs[idx],
                'low': lows[idx],
                'is_yang': price > opn,
                'change_pct': round((price / prev_close - 1) * 100, 2) if prev_close > 0 else 0,
            }

            # 均线
            ind['ma5'] = p['ma5'][idx]
            ind['ma10'] = p['ma10'][idx]
            ind['ma20'] = p['ma20'][idx]
            ind['ma60'] = p['ma60'][idx]

            # MACD
            ind['dif'] = p['dif'][idx]
            ind['dea'] = p['dea'][idx]
            ind['dif_prev'] = p['dif'][idx - 1] if idx >= 1 else None
            ind['dea_prev'] = p['dea'][idx - 1] if idx >= 1 else None
            ind['macd_hist'] = p['hist'][idx]

            # 布林带
            ind['boll_upper'] = p['boll_u'][idx]
            ind['boll_mid'] = p['boll_m'][idx]
            ind['boll_lower'] = p['boll_l'][idx]
            ind['prev_boll_mid'] = p['boll_m'][idx - 1] if idx >= 1 else None
            ind['prev_boll_lower'] = p['boll_l'][idx - 1] if idx >= 1 else None

            # RSI
            ind['rsi14'] = p['rsi'][idx]

            # BIAS (直接计算)
            ma20 = ind['ma20']
            if ma20 and ma20 > 0:
                ind['bias20'] = round((price / ma20 - 1) * 100, 2)
            else:
                ind['bias20'] = None

            # 量价
            ind['vol_today'] = volumes[idx]
            if idx >= 5:
                ind['vol_ma5'] = sum(volumes[idx - 5:idx]) / 5
            else:
                ind['vol_ma5'] = 0

            if idx >= 19:
                ind['high_20d'] = max(highs[idx - 19:idx + 1])
            else:
                ind['high_20d'] = None

            if idx >= 10:
                recent5 = sum(volumes[idx - 4:idx + 1])
                prev5 = sum(volumes[idx - 9:idx - 4])
                ind['vol_shrink'] = recent5 / prev5 if prev5 > 0 else None
            else:
                ind['vol_shrink'] = None

            # 动量/波动
            ind['momentum_60d'] = p['mom'][idx]
            ind['volatility_60d'] = p['vol'][idx]

            # 基本面
            fc = self.dl.code_to_fund(code)
            f = self.dl.get_fund_for_date(fc, date_str)
            ind['eps'] = f.get('eps')
            ind['bps'] = f.get('bps')
            ind['roe'] = f.get('roe')
            ind['gm'] = f.get('gm')
            ind['ni'] = f.get('ni')
            ind['np_yoy'] = f.get('np_yoy')

            eps = ind['eps']
            bps = ind['bps']
            ind['pe'] = round(price / eps, 2) if eps and eps > 0 and price > 0 else None
            ind['pb'] = round(price / bps, 2) if bps and bps > 0 and price > 0 else None

            indicators[code] = ind

        return indicators


# ==================== StrategyAccount ====================

class StrategyAccount:
    def __init__(self, sid, name, initial_capital):
        self.sid = sid
        self.name = name
        self.initial_capital = initial_capital
        self.cash = initial_capital
        self.positions = {}  # {code: {'shares': int, 'cost_price': float}}
        self.nav_history = []  # [(date_str, nav)]
        self.trade_log = []  # [{date, direction, code, name, price, shares, amount, fees}]
        self.rebalance_log = []  # [{date, buy, sell, keep, nav}]


# ==================== BacktestEngine ====================

class BacktestEngine:
    def __init__(self, data_loader, indicator_engine,
                 initial_capital=1_000_000, commission_rate=0.00025,
                 stamp_tax=0.0005, slippage=0.001, max_positions=10):
        self.dl = data_loader
        self.ie = indicator_engine
        self.initial_capital = initial_capital
        self.commission_rate = commission_rate
        self.stamp_tax = stamp_tax
        self.slippage = slippage
        self.max_positions = max_positions
        self.accounts = {}

    def _get_limit_pct(self, code):
        """涨跌停幅度: 创业板/科创板20%, 其他10%"""
        num = code.split(".")[-1] if "." in code else code
        if num.startswith("3") or num.startswith("68"):
            return 0.20
        return 0.10

    def _check_limit(self, code, exec_date, prev_close):
        """检查执行日开盘是否涨跌停. 返回 'limit_up', 'limit_down', 'normal'"""
        k = self.dl.kline.get(code)
        if not k:
            return "no_data"
        idx = bisect.bisect_left(k['dates'], exec_date)
        if idx >= len(k['dates']) or k['dates'][idx] != exec_date:
            return "no_data"
        open_price = k['opens'][idx]
        limit_pct = self._get_limit_pct(code)
        if prev_close > 0:
            if open_price >= prev_close * (1 + limit_pct) - 0.01:
                return "limit_up"
            if open_price <= prev_close * (1 - limit_pct) + 0.01:
                return "limit_down"
        return "normal"

    def _get_price(self, code, date_str, field='closes'):
        k = self.dl.kline.get(code)
        if not k:
            return None
        idx = bisect.bisect_right(k['dates'], date_str) - 1
        if idx < 0:
            return None
        prices = k[field]
        return prices[idx] if idx < len(prices) else None

    def get_rebalance_schedule(self):
        """生成调仓计划: [(signal_date, execute_date), ...]"""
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
            signal_date = weeks[sorted_weeks[i]][-1]  # 本周最后交易日
            if i + 1 < len(sorted_weeks):
                exec_date = weeks[sorted_weeks[i + 1]][0]  # 下周第一个交易日
            else:
                exec_date = self.dl.get_next_trade_date(signal_date)
            if exec_date:
                schedule.append((signal_date, exec_date))
        return schedule

    def run(self):
        schedule = self.get_rebalance_schedule()
        print(f"\n调仓计划: {len(schedule)} 次")
        if schedule:
            print(f"  首次: 信号日 {schedule[0][0]}, 执行日 {schedule[0][1]}")
            print(f"  末次: 信号日 {schedule[-1][0]}, 执行日 {schedule[-1][1]}")

        self.accounts = {}
        for sid, sname, scat, sfunc in STRATEGIES:
            self.accounts[sid] = StrategyAccount(sid, sname, self.initial_capital)

        print(f"\n开始回测 ({len(self.dl.trade_dates)} 个交易日, 13个策略)...")
        t0 = time.time()

        # 按调仓日建立索引: signal_date -> execute_date
        rebal_map = {s: e for s, e in schedule}

        for day_idx, today in enumerate(self.dl.trade_dates):
            # 判断是否为调仓信号日
            if today in rebal_map:
                exec_date = rebal_map[today]
                indicators = self.ie.get_indicators(today)

                for sid, sname, scat, sfunc in STRATEGIES:
                    account = self.accounts[sid]
                    selected = sfunc(indicators, self.dl.name_map, self.dl.ind_map)
                    target_codes = [r['代码'] for r in selected[:self.max_positions]]
                    self._execute_rebalance(account, target_codes, today, exec_date, indicators)

            # 记录每日净值
            for sid in self.accounts:
                account = self.accounts[sid]
                nav = account.cash
                for code, pos in account.positions.items():
                    p = self._get_price(code, today)
                    if p and p > 0:
                        nav += pos['shares'] * p
                    else:
                        nav += pos['shares'] * pos['cost_price']
                account.nav_history.append((today, round(nav, 2)))

            # 进度
            if (day_idx + 1) % 20 == 0 or day_idx == len(self.dl.trade_dates) - 1:
                elapsed = time.time() - t0
                print(f"  进度: {day_idx + 1}/{len(self.dl.trade_dates)} "
                      f"({(day_idx + 1) / len(self.dl.trade_dates) * 100:.0f}%) "
                      f"耗时 {elapsed:.0f}s")

        print(f"回测完成, 总耗时 {time.time() - t0:.1f}s")
        return self.accounts

    def _execute_rebalance(self, account, target_codes, signal_date, exec_date, indicators):
        current_codes = set(account.positions.keys())
        target_set = set(target_codes)

        sell_codes = list(current_codes - target_set)
        buy_codes = list(target_set - current_codes)
        keep_codes = current_codes & target_set

        # --- 执行卖出 ---
        for code in sell_codes:
            pos = account.positions[code]
            prev_close = pos.get('last_close', pos['cost_price'])
            # 用信号日收盘价作为prev_close
            sig_price = self._get_price(code, signal_date)
            if sig_price:
                prev_close = sig_price

            limit_status = self._check_limit(code, exec_date, prev_close)
            if limit_status == "limit_down":
                # 跌停无法卖出, 更新last_close
                pos['last_close'] = sig_price or pos['cost_price']
                continue

            exec_price = self._get_price(code, exec_date, 'opens')
            if not exec_price or exec_price <= 0:
                continue
            exec_price *= (1 - self.slippage)

            amount = pos['shares'] * exec_price
            commission = max(amount * self.commission_rate, 5.0)
            stamp = amount * self.stamp_tax
            fees = commission + stamp

            account.cash += amount - fees
            account.trade_log.append({
                'date': exec_date, 'direction': '卖出', 'code': code,
                'name': self.dl.name_map.get(code, ''),
                'price': round(exec_price, 2), 'shares': pos['shares'],
                'amount': round(amount, 2), 'fees': round(fees, 2),
            })
            del account.positions[code]

        # --- 执行买入 ---
        if buy_codes:
            available_cash = account.cash
            per_stock = available_cash / len(buy_codes)

            for code in buy_codes:
                k = self.dl.kline.get(code)
                if not k:
                    continue
                eidx = bisect.bisect_left(k['dates'], exec_date)
                if eidx >= len(k['dates']) or k['dates'][eidx] != exec_date:
                    continue

                exec_price = k['opens'][eidx] * (1 + self.slippage)
                # 涨停检测
                prev_c = k['closes'][eidx - 1] if eidx >= 1 else exec_price
                limit_pct = self._get_limit_pct(code)
                if prev_c > 0 and k['opens'][eidx] >= prev_c * (1 + limit_pct) - 0.01:
                    continue  # 涨停无法买入

                if exec_price <= 0:
                    continue
                shares = int(per_stock / exec_price / 100) * 100
                if shares < 100:
                    continue

                amount = shares * exec_price
                commission = max(amount * self.commission_rate, 5.0)
                total_cost = amount + commission
                if total_cost > account.cash:
                    shares -= 100
                    if shares < 100:
                        continue
                    amount = shares * exec_price
                    commission = max(amount * self.commission_rate, 5.0)
                    total_cost = amount + commission
                    if total_cost > account.cash:
                        continue

                account.cash -= total_cost
                account.positions[code] = {
                    'shares': shares,
                    'cost_price': round(exec_price, 2),
                    'last_close': exec_price,
                }
                account.trade_log.append({
                    'date': exec_date, 'direction': '买入', 'code': code,
                    'name': self.dl.name_map.get(code, ''),
                    'price': round(exec_price, 2), 'shares': shares,
                    'amount': round(amount, 2), 'fees': round(commission, 2),
                })

        if sell_codes or buy_codes:
            nav = account.cash
            for c, pos in account.positions.items():
                p = self._get_price(c, signal_date)
                nav += pos['shares'] * (p or pos['cost_price'])
            account.rebalance_log.append({
                'date': signal_date,
                'exec_date': exec_date,
                'buy': buy_codes,
                'sell': sell_codes,
                'keep': list(keep_codes),
                'nav': round(nav, 2),
            })


# ==================== ReportGenerator ====================

class ReportGenerator:
    def __init__(self, accounts, data_loader, backtest_start, backtest_end):
        self.accounts = accounts
        self.dl = data_loader
        self.backtest_start = backtest_start
        self.backtest_end = backtest_end
        self.month_starts, self.month_ends, self.month_labels = generate_month_ranges(backtest_start, backtest_end)

    def _get_nav_at(self, account, target_date):
        """获取某日或之前最近的净值"""
        navs = account.nav_history
        if not navs:
            return None
        idx = bisect.bisect_right([n[0] for n in navs], target_date) - 1
        return navs[idx][1] if idx >= 0 else None

    def _calc_max_drawdown(self, account):
        navs = [n[1] for n in account.nav_history]
        if not navs:
            return 0
        peak = navs[0]
        max_dd = 0
        for n in navs:
            if n > peak:
                peak = n
            dd = (peak - n) / peak * 100 if peak > 0 else 0
            if dd > max_dd:
                max_dd = dd
        return round(max_dd, 2)

    def generate(self, excel_path, png_path):
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

        wb = Workbook()
        thin = Border(left=Side('thin'), right=Side('thin'),
                      top=Side('thin'), bottom=Side('thin'))
        hdr_font = Font(bold=True, color="FFFFFF", size=11)
        ct = Alignment(horizontal='center', vertical='center')
        rt = Alignment(horizontal='right')

        def style_hdr(ws, color):
            fill = PatternFill("solid", fgColor=color)
            for cell in ws[1]:
                cell.font = hdr_font
                cell.fill = fill
                cell.alignment = ct
                cell.border = thin
            ws.freeze_panes = "A2"

        # 关键检查点: 取每月月末净值
        end_date = self.dl.trade_dates[-1] if self.dl.trade_dates else self.backtest_end
        month_ends = self.month_ends
        month_labels = self.month_labels

        # ===== Sheet 1: 策略对比总览 =====
        ws = wb.active
        ws.title = "策略对比总览"
        headers = ["编号", "策略名称", "类别", "初始资金"] + [f"{ml}底净值" for ml in month_labels] + ["期末收益率%", "最大回撤%"]
        ws.append(headers)
        style_hdr(ws, "4472C4")

        for sid, sname, scat, _ in STRATEGIES:
            acc = self.accounts[sid]
            final_nav = acc.nav_history[-1][1] if acc.nav_history else self.accounts[sid].initial_capital
            ret = round((final_nav / acc.initial_capital - 1) * 100, 2)
            max_dd = self._calc_max_drawdown(acc)
            row = [f"#{sid}", sname, scat, acc.initial_capital]
            for me in month_ends:
                nav = self._get_nav_at(acc, me)
                row.append(round(nav, 2) if nav else "-")
            row.extend([ret, max_dd])
            ws.append(row)

        col_widths = [6, 16, 10, 12] + [12] * len(month_ends) + [10, 10]
        for i, w in enumerate(col_widths, 1):
            col_letter = chr(64 + i) if i <= 26 else ('A' + chr(64 + i - 26))
            ws.column_dimensions[col_letter].width = w

        # ===== Sheet 2: 月末净值矩阵 =====
        ws2 = wb.create_sheet("月末净值矩阵")
        headers2 = ["编号", "策略"] + month_labels + ["期末", "总收益%"]
        ws2.append(headers2)
        style_hdr(ws2, "548235")

        for sid, sname, _, _ in STRATEGIES:
            acc = self.accounts[sid]
            row = [f"#{sid}", sname]
            for me in month_ends:
                nav = self._get_nav_at(acc, me)
                row.append(round(nav, 2) if nav else "-")
            final = acc.nav_history[-1][1] if acc.nav_history else acc.initial_capital
            row.append(round(final, 2))
            row.append(round((final / acc.initial_capital - 1) * 100, 2))
            ws2.append(row)

        col_w2 = [6, 16] + [12] * len(month_ends) + [12, 10]
        for i, w in enumerate(col_w2, 1):
            col_letter = chr(64 + i) if i <= 26 else ('A' + chr(64 + i - 26))
            ws2.column_dimensions[col_letter].width = w

        # ===== Sheet 2.5: 月度收益率 =====
        ws2r = wb.create_sheet("月度收益率")
        ms_list = self.month_starts
        me_list = self.month_ends
        ml_list = self.month_labels
        headers_r = ["编号", "策略", "类别"] + [f"{m}收益%" for m in ml_list] + ["累计收益%", "最佳月", "最差月"]
        ws2r.append(headers_r)
        style_hdr(ws2r, "C55A11")

        green_fill = PatternFill("solid", fgColor="C6EFCE")
        red_fill = PatternFill("solid", fgColor="FFC7CE")

        for sid, sname, scat, _ in STRATEGIES:
            acc = self.accounts[sid]
            row = [f"#{sid}", sname, scat]
            monthly_rets = []
            prev_nav = acc.initial_capital
            for ms, me in zip(ms_list, me_list):
                nav = self._get_nav_at(acc, me)
                if nav and prev_nav > 0:
                    ret = round((nav / prev_nav - 1) * 100, 2)
                else:
                    ret = 0.0
                monthly_rets.append(ret)
                row.append(ret)
                if nav:
                    prev_nav = nav
            final = acc.nav_history[-1][1] if acc.nav_history else acc.initial_capital
            row.append(round((final / acc.initial_capital - 1) * 100, 2))
            # 最佳月/最差月
            if monthly_rets:
                best_idx = monthly_rets.index(max(monthly_rets))
                worst_idx = monthly_rets.index(min(monthly_rets))
                row.append(f"{ml_list[best_idx]}({monthly_rets[best_idx]:+.2f}%)")
                row.append(f"{ml_list[worst_idx]}({monthly_rets[worst_idx]:+.2f}%)")
            else:
                row.append("-")
                row.append("-")
            ws2r.append(row)

        # 条件格式: 正收益绿底, 负收益红底
        for r_idx in range(2, 2 + len(STRATEGIES)):
            for c_idx in range(4, 4 + len(ml_list)):
                cell = ws2r.cell(row=r_idx, column=c_idx)
                if isinstance(cell.value, (int, float)):
                    if cell.value > 0:
                        cell.fill = green_fill
                    elif cell.value < 0:
                        cell.fill = red_fill
                cell.alignment = rt

        col_w2r = [6, 16, 10] + [10] * len(ml_list) + [10, 16, 16]
        for i, w in enumerate(col_w2r, 1):
            col_letter = chr(64 + i) if i <= 26 else ('A' + chr(64 + i - 26))
            ws2r.column_dimensions[col_letter].width = w

        # ===== Sheet 3~15: 各策略调仓记录 =====
        for sid, sname, _, _ in STRATEGIES:
            acc = self.accounts[sid]
            ws3 = wb.create_sheet(f"调仓-{sid}{sname[:6]}")
            # 交易明细
            ws3.append(["日期", "方向", "代码", "名称", "价格", "股数", "金额", "费用"])
            style_hdr(ws3, "ED7D31")
            for t in acc.trade_log:
                ws3.append([
                    t['date'], t['direction'], t['code'], t['name'][:8],
                    t['price'], t['shares'], t['amount'], t['fees'],
                ])
            # 空行 + 调仓汇总
            r = ws3.max_row + 2
            ws3.cell(row=r, column=1, value="调仓汇总").font = Font(bold=True, size=12)
            r += 1
            summ_hdr = ["信号日", "执行日", "买入数", "卖出数", "持有数", "调仓时净值"]
            for ci, h in enumerate(summ_hdr, 1):
                ws3.cell(row=r, column=ci, value=h).font = Font(bold=True)
            r += 1
            for rb in acc.rebalance_log:
                ws3.cell(row=r, column=1, value=rb['date'])
                ws3.cell(row=r, column=2, value=rb['exec_date'])
                ws3.cell(row=r, column=3, value=len(rb['buy']))
                ws3.cell(row=r, column=4, value=len(rb['sell']))
                ws3.cell(row=r, column=5, value=len(rb['keep']))
                ws3.cell(row=r, column=6, value=rb['nav'])
                r += 1
            for i, w in enumerate([12, 8, 14, 10, 8, 8, 12, 8], 1):
                ws3.column_dimensions[chr(64 + i)].width = w

        # ===== Sheet 16: 净值曲线 =====
        ws4 = wb.create_sheet("净值曲线")
        ws4.append(["日期"] + [f"#{sid}{sname}" for sid, sname, _, _ in STRATEGIES])
        style_hdr(ws4, "7030A0")
        if self.dl.trade_dates:
            for di, dt_str in enumerate(self.dl.trade_dates):
                row = [dt_str]
                for sid, _, _, _ in STRATEGIES:
                    acc = self.accounts[sid]
                    if di < len(acc.nav_history):
                        row.append(acc.nav_history[di][1])
                    else:
                        row.append("")
                ws4.append(row)
        ws4.column_dimensions['A'].width = 12
        for i in range(2, 15):
            ws4.column_dimensions[chr(64 + i)].width = 18

        wb.save(excel_path)
        print(f"\nExcel报告已保存: {excel_path}")

        # ===== PNG净值曲线 =====
        self._generate_png(png_path)

    def _generate_png(self, png_path):
        try:
            import matplotlib
            matplotlib.use('Agg')
            import matplotlib.pyplot as plt
            import matplotlib.dates as mdates
        except ImportError:
            print("matplotlib 未安装, 跳过PNG图表生成")
            return

        # 中文字体
        plt.rcParams['font.sans-serif'] = ['SimHei', 'Microsoft YaHei', 'Arial']
        plt.rcParams['axes.unicode_minus'] = False

        fig, ax = plt.subplots(figsize=(16, 9))
        colors = [
            '#1f77b4', '#ff7f0e', '#2ca02c', '#d62728', '#9467bd',
            '#8c564b', '#e377c2', '#7f7f7f', '#bcbd22', '#17becf',
            '#aec7e8', '#ffbb78', '#98df8a',
        ]

        for i, (sid, sname, scat, _) in enumerate(STRATEGIES):
            acc = self.accounts[sid]
            if not acc.nav_history:
                continue
            dates_x = [datetime.strptime(n[0], "%Y-%m-%d") for n in acc.nav_history]
            navs = [n[1] / acc.initial_capital for n in acc.nav_history]
            ax.plot(dates_x, navs, label=f"#{sid} {sname}", color=colors[i % len(colors)],
                    linewidth=1.5)

        ax.axhline(y=1.0, color='gray', linestyle='--', alpha=0.5, label='初始净值(1.0)')
        title_start = self.backtest_start[:7].replace('-', '.')
        title_end = self.backtest_end[:7].replace('-', '.')
        ax.set_title(f'13策略回测净值曲线 ({title_start} ~ {title_end})', fontsize=16, fontweight='bold')
        ax.set_xlabel('日期', fontsize=12)
        ax.set_ylabel('净值 (初始=1.0)', fontsize=12)
        ax.legend(loc='upper left', fontsize=8, ncol=2)
        ax.grid(True, alpha=0.3)
        ax.xaxis.set_major_formatter(mdates.DateFormatter('%Y-%m'))
        ax.xaxis.set_major_locator(mdates.MonthLocator())
        plt.tight_layout()
        plt.savefig(png_path, dpi=150, bbox_inches='tight')
        plt.close()
        print(f"净值曲线图已保存: {png_path}")


# ==================== 主入口 ====================

def main():
    parser = argparse.ArgumentParser(description='多策略回测系统')
    parser.add_argument('--start', default='2025-01-02', help='回测起始日期')
    parser.add_argument('--end', default='2026-06-01', help='回测结束日期')
    parser.add_argument('--capital', type=float, default=1_000_000, help='初始资金')
    parser.add_argument('--max-pos', type=int, default=10, help='最大持仓数')
    args = parser.parse_args()

    backtest_start = args.start
    backtest_end = args.end
    warmup_start = f"{int(backtest_start[:4]) - 1}-07-01"

    print("=" * 60)
    print("  多策略回测系统 - 13策略历史模拟")
    print("=" * 60)
    print(f"  回测期: {backtest_start} ~ {backtest_end}")
    print(f"  数据预热: {warmup_start}")
    print(f"  初始资金: {args.capital:,.0f}")
    print(f"  最大持仓: {args.max_pos} 只")
    print(f"  交易成本: 佣金万2.5 + 印花税万5 + 滑点千1")
    print()

    # Phase 1: 数据加载
    print("[Phase 1] 数据加载")
    t0 = time.time()
    dl = DataLoader(DB_PATH, backtest_start, backtest_end, warmup_start)
    dl.load()
    print(f"  耗时: {time.time() - t0:.1f}s")

    # Phase 2: 指标预计算
    print("\n[Phase 2] 指标预计算")
    ie = IndicatorEngine(dl)
    ie.precompute_all()

    # Phase 3: 回测
    print("\n[Phase 3] 回测执行")
    engine = BacktestEngine(
        dl, ie,
        initial_capital=args.capital,
        max_positions=args.max_pos,
    )
    accounts = engine.run()

    # Phase 4: 报告
    print("\n[Phase 4] 生成报告")
    base_dir = os.path.dirname(os.path.abspath(__file__))
    tag = f"{backtest_start[:7]}~{backtest_end[:7]}".replace('-', '')
    excel_path = os.path.join(base_dir, f"回测报告_{tag}.xlsx")
    png_path = os.path.join(base_dir, f"回测净值曲线_{tag}.png")

    reporter = ReportGenerator(accounts, dl, backtest_start, backtest_end)
    reporter.generate(excel_path, png_path)

    # 汇总
    print("\n" + "=" * 60)
    print("  回测结果汇总")
    print("=" * 60)
    print(f"  {'策略':<16} {'期末净值':>12} {'收益率':>8} {'最大回撤':>8} {'交易次数':>8}")
    print("  " + "-" * 56)
    for sid, sname, scat, _ in STRATEGIES:
        acc = accounts[sid]
        final = acc.nav_history[-1][1] if acc.nav_history else acc.initial_capital
        ret = (final / acc.initial_capital - 1) * 100
        dd = reporter._calc_max_drawdown(acc)
        trades = len(acc.trade_log)
        print(f"  #{sid} {sname:<12} {final:>12,.0f} {ret:>+7.2f}% {dd:>7.2f}% {trades:>8}")

    # 月度收益率表
    m_starts, m_ends, m_labels = generate_month_ranges(backtest_start, backtest_end)

    print("\n" + "=" * (40 + 9 * len(m_labels)))
    print("  月度收益率 (%)")
    print("=" * (40 + 9 * len(m_labels)))
    header = f"  {'策略':<16}"
    for ml in m_labels:
        header += f" {ml:>7}"
    header += f" {'累计':>8}"
    print(header)
    print("  " + "-" * (20 + 9 * len(m_labels)))
    for sid, sname, scat, _ in STRATEGIES:
        acc = accounts[sid]
        row = f"  #{sid} {sname:<12}"
        prev_nav = acc.initial_capital
        for ms, me in zip(m_starts, m_ends):
            nav = reporter._get_nav_at(acc, me)
            if nav and prev_nav > 0:
                ret = (nav / prev_nav - 1) * 100
            else:
                ret = 0.0
            row += f" {ret:>+7.2f}%"
            if nav:
                prev_nav = nav
        final = acc.nav_history[-1][1] if acc.nav_history else acc.initial_capital
        total_ret = (final / acc.initial_capital - 1) * 100
        row += f" {total_ret:>+7.2f}%"
        print(row)

    print(f"\n完成! 总耗时 {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
