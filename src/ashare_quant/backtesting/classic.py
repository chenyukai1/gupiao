"""
多策略回测系统 - 13策略历史模拟 (vectorbt 引擎版)

架构:
  - DataLoader / IndicatorEngine: 数据加载与指标预计算 (与旧版一致)
  - BacktestEngine: 用 vectorbt.Portfolio 管理资金/持仓/净值
      * 13策略函数返回选股列表 → 转成 entries/exits 信号矩阵 (交易日×股票)
      * A股约束作为过滤层: 涨跌停不可成交 + T+1次日开盘执行 + 佣金/印花税/滑点
  - MetricsCalculator: vectorbt 原生计算 夏普/Sortino/最大回撤/Calmar/胜率/盈亏比
  - ReportGenerator: Excel (含风险指标对比Sheet) + 净值曲线PNG

每策略初始资金100万, 最多持仓10只, 每周调仓 (信号日选股→次日开盘执行)
输出: 回测报告Excel + 净值曲线PNG
"""

import sqlite3
import os
import time
import bisect
import argparse
from datetime import datetime, date, timedelta
from collections import defaultdict

import numpy as np
import pandas as pd

from ashare_quant.config.paths import DB_PATH, REPORTS_DIR, ensure_runtime_directories
from ashare_quant.core import indicators as techlib
from ashare_quant.strategies.classic_rules import (
    strategy_01_ma_bull, strategy_02_macd_golden, strategy_03_boll_mid_breakout,
    strategy_04_rsi_oversold, strategy_05_boll_lower_rebound, strategy_06_bias_oversold,
    strategy_07_volume_breakout, strategy_08_volume_shrink, strategy_09_graham,
    strategy_10_peg, strategy_11_quality, strategy_12_momentum_quality,
    strategy_13_low_vol_quality,
)

# vectorbt 在 0.28 下需 numba, 延迟导入以便缺库时给出清晰报错
try:
    import vectorbt as vbt
    from vectorbt.portfolio.base import Portfolio
except Exception as _e:
    print(f"[警告] vectorbt 导入失败: {_e}")
    print("       请运行: pip install vectorbt")
    vbt = None

# ==================== 配置 ====================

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

# A股交易成本
COMMISSION_RATE = 0.00025   # 佣金 万2.5
MIN_COMMISSION = 5.0        # 单笔最低佣金 5元 (逐日引擎/影子盘生效; 本文件 vectorbt 引擎按费率近似, 大资金下最低佣金不触发)
STAMP_TAX = 0.0005          # 印花税 万5 (卖出)
SLIPPAGE = 0.001            # 滑点 千1
INITIAL_CAPITAL = 1_000_000
MAX_POSITIONS = 10


# ==================== 月度工具函数 ====================

def generate_month_ranges(start_date_str, end_date_str):
    """生成回测期内所有月份的起止日期列表"""
    from calendar import monthrange
    start_d = datetime.strptime(start_date_str, "%Y-%m-%d")
    end_d = datetime.strptime(end_date_str, "%Y-%m-%d")
    current = date(start_d.year, start_d.month, 1)
    end_limit = date(end_d.year, end_d.month, 1)
    starts, ends, labels = [], [], []
    while current <= end_limit:
        yr, mo = current.year, current.month
        _, last_day = monthrange(yr, mo)
        ms = f"{yr:04d}-{mo:02d}-01"
        me = f"{yr:04d}-{mo:02d}-{last_day:02d}"
        label = f"{yr % 100:02d}/{mo:02d}"
        starts.append(ms)
        ends.append(me)
        labels.append(label)
        if mo == 12:
            current = date(yr + 1, 1, 1)
        else:
            current = date(yr, mo + 1, 1)
    return starts, ends, labels


# ==================== DataLoader ====================

class DataLoader:
    def __init__(self, db_path, backtest_start, backtest_end, warmup_start,
                 data_end=None):
        self.db_path = db_path
        self.backtest_start = backtest_start
        self.backtest_end = backtest_end
        self.warmup_start = warmup_start
        self.data_end = data_end
        self.kline = {}
        self.trade_dates = []
        self.name_map = {}
        self.ind_map = {}
        self.st_set = set()
        self.fundamentals = {}
        self.fund_pub_dates = {}

    def load(self):
        conn = sqlite3.connect(self.db_path, timeout=60)
        print("  加载K线数据...")
        if self.data_end:
            rows = conn.execute(
                "SELECT code, date, open, close, high, low, volume, amount "
                "FROM kline_daily WHERE date >= ? AND date <= ? ORDER BY code, date",
                (self.warmup_start, self.data_end),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT code, date, open, close, high, low, volume, amount "
                "FROM kline_daily WHERE date >= ? ORDER BY code, date",
                (self.warmup_start,),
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
        print(f"    回测交易日: {len(self.trade_dates)} 天 "
              f"({self.trade_dates[0] if self.trade_dates else '?'} ~ "
              f"{self.trade_dates[-1] if self.trade_dates else '?'})")

        print("  加载股票信息...")
        for code, name in conn.execute("SELECT code, name FROM stock_info").fetchall():
            self.name_map[code] = name or ""
        for code, ind in conn.execute("SELECT code, industry FROM stock_industry").fetchall():
            self.ind_map[code] = ind or ""
        self.st_set = {c for c, n in self.name_map.items() if "ST" in n}
        print(f"    股票: {len(self.name_map)} 只, ST: {len(self.st_set)} 只")

        print("  加载基本面数据 (全季报, 含披露日)...")
        # 加载所有季报 (非仅Q4), 配合 pub_date 实现「按交易日取最新已披露季报」
        fund_rows = conn.execute(
            "SELECT code, eps, bps, roe, gross_margin, net_profit, "
            "net_profit_yoy, revenue_yoy, ocfps, year, quarter, pub_date, report_date "
            "FROM fundamentals WHERE pub_date IS NOT NULL AND pub_date != ''"
        ).fetchall()
        # self.fundamentals[code] = [(pub_date, fund_dict), ...] 按披露日升序
        for r in fund_rows:
            code, eps, bps, roe, gm, ni, np_yoy, rev_yoy, ocfps, year, quarter, pub_date, report_date = r
            fund = {
                'eps': eps, 'bps': bps, 'roe': roe, 'gm': gm,
                'ni': ni, 'np_yoy': np_yoy, 'rev_yoy': rev_yoy, 'ocfps': ocfps,
                'year': year, 'quarter': quarter, 'report_date': report_date,
            }
            if code not in self.fundamentals:
                self.fundamentals[code] = []
            self.fundamentals[code].append((pub_date[:10], fund))
        # 每只股票按 pub_date 排序, 便于二分查找
        for code in self.fundamentals:
            self.fundamentals[code].sort(key=lambda x: x[0])
            self.fund_pub_dates[code] = [p[0] for p in self.fundamentals[code]]
        print(f"    基本面: {len(self.fundamentals)} 只股票 (全季报)")
        conn.close()

    def get_fund_year(self, date_str):
        d = datetime.strptime(date_str, "%Y-%m-%d")
        if d.month >= 5:
            return d.year - 1
        return d.year - 2

    def get_fund_for_date(self, fund_code, date_str):
        """取该交易日最新已披露的季报 (按 pub_date <= date_str)

        改进: 不再死等年报, 而是取截至 date_str 当天已公告的最新一份季报
        (含业绩快报/季报/年报), 信号可提前数月, 避开暴雷股。
        """
        pubs = self.fundamentals.get(fund_code)
        if not pubs:
            return {}
        # 二分查找: 最大的 pub_date <= date_str
        import bisect
        pub_dates = self.fund_pub_dates.get(fund_code)
        if not pub_dates:
            return {}
        idx = bisect.bisect_right(pub_dates, date_str) - 1
        if idx < 0:
            return {}
        return pubs[idx][1]

    def get_fund_history(self, fund_code, date_str, n=2):
        """取该交易日已披露的最近 n 期季报 (按 pub_date <= date_str, 倒序)

        供业绩变脸/趋势检测: 对比最新一期与上一期的 np_yoy/rev_yoy。
        """
        pubs = self.fundamentals.get(fund_code)
        if not pubs:
            return []
        import bisect
        pub_dates = self.fund_pub_dates.get(fund_code)
        if not pub_dates:
            return []
        idx = bisect.bisect_right(pub_dates, date_str) - 1
        if idx < 0:
            return []
        start = max(0, idx - n + 1)
        return [pubs[i][1] for i in range(idx, start - 1, -1)]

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
            p['ma5'] = techlib.calc_ma_series(closes, 5)
            p['ma10'] = techlib.calc_ma_series(closes, 10)
            p['ma20'] = techlib.calc_ma_series(closes, 20)
            p['ma60'] = techlib.calc_ma_series(closes, 60)

            dif, dea, hist = techlib.calc_macd(closes)
            p['dif'] = dif if dif else [None] * n
            p['dea'] = dea if dea else [None] * n
            p['hist'] = hist if hist else [None] * n

            bu, bm, bl = techlib.calc_bollinger_series(closes)
            p['boll_u'] = bu
            p['boll_m'] = bm
            p['boll_l'] = bl

            p['rsi'] = techlib.calc_rsi_series(closes, 14)

            mom = [None] * n
            for i in range(60, n):
                if closes[i - 60] > 0:
                    mom[i] = round((closes[i] / closes[i - 60] - 1) * 100, 2)
            p['mom'] = mom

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
        indicators = {}
        for code, p in self.precomputed.items():
            dates = p['dates']
            idx = bisect.bisect_right(dates, date_str) - 1
            if idx < 64:
                continue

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
                'price': price, 'prev_close': prev_close, 'open': opn,
                'high': highs[idx], 'low': lows[idx],
                'is_yang': price > opn,
                'change_pct': round((price / prev_close - 1) * 100, 2) if prev_close > 0 else 0,
            }
            ind['chg_3d'] = (
                round((price / closes[idx - 3] - 1) * 100, 2)
                if idx >= 3 and closes[idx - 3] > 0 else None
            )
            ind['chg_5d'] = (
                round((price / closes[idx - 5] - 1) * 100, 2)
                if idx >= 5 and closes[idx - 5] > 0 else None
            )
            recent_changes = [
                (closes[j] / closes[j - 1] - 1) * 100
                for j in range(max(1, idx - 2), idx + 1)
                if closes[j - 1] > 0
            ]
            ind['max_chg_3d'] = round(max(recent_changes), 2) if recent_changes else None
            recent_changes = [
                (closes[j] / closes[j - 1] - 1) * 100
                for j in range(max(1, idx - 4), idx + 1)
                if closes[j - 1] > 0
            ]
            ind['max_chg_5d'] = round(max(recent_changes), 2) if recent_changes else None
            ind['ma5'] = p['ma5'][idx]
            ind['ma10'] = p['ma10'][idx]
            ind['ma20'] = p['ma20'][idx]
            ind['ma60'] = p['ma60'][idx]
            ind['dif'] = p['dif'][idx]
            ind['dea'] = p['dea'][idx]
            ind['dif_prev'] = p['dif'][idx - 1] if idx >= 1 else None
            ind['dea_prev'] = p['dea'][idx - 1] if idx >= 1 else None
            ind['macd_hist'] = p['hist'][idx]
            ind['boll_upper'] = p['boll_u'][idx]
            ind['boll_mid'] = p['boll_m'][idx]
            ind['boll_lower'] = p['boll_l'][idx]
            ind['prev_boll_mid'] = p['boll_m'][idx - 1] if idx >= 1 else None
            ind['prev_boll_lower'] = p['boll_l'][idx - 1] if idx >= 1 else None
            ind['rsi14'] = p['rsi'][idx]
            ma20 = ind['ma20']
            if ma20 and ma20 > 0:
                ind['bias20'] = round((price / ma20 - 1) * 100, 2)
            else:
                ind['bias20'] = None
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
            ind['momentum_20d'] = (
                round((price / closes[idx - 20] - 1) * 100, 2)
                if idx >= 20 and closes[idx - 20] > 0 else None
            )
            ind['momentum_60d'] = p['mom'][idx]
            # 20日年化波动 (抗磨损动量截面过滤)
            if idx >= 20:
                rets20 = []
                for j in range(idx - 19, idx + 1):
                    if closes[j - 1] > 0:
                        rets20.append(closes[j] / closes[j - 1] - 1)
                if len(rets20) >= 10:
                    m20 = sum(rets20) / len(rets20)
                    v20 = sum((r - m20) ** 2 for r in rets20) / len(rets20)
                    ind['volatility_20d'] = round((v20 ** 0.5) * (252 ** 0.5) * 100, 2)
                else:
                    ind['volatility_20d'] = None
            else:
                ind['volatility_20d'] = None
            ind['volatility_60d'] = p['vol'][idx]
            amounts = self.dl.kline[code].get('amounts') or []
            if idx >= 19 and amounts and len(amounts) > idx:
                window = amounts[idx - 19:idx + 1]
                ind['amount_ma20'] = sum(window) / len(window)
            elif amounts and len(amounts) > idx:
                window = amounts[max(0, idx - 19):idx + 1]
                ind['amount_ma20'] = sum(window) / len(window) if window else None
            else:
                px = price
                vma = ind.get('vol_ma5') or 0
                ind['amount_ma20'] = px * vma if px > 0 and vma > 0 else None
            fc = self.dl.code_to_fund(code)
            f = self.dl.get_fund_for_date(fc, date_str)
            ind['eps'] = f.get('eps')
            ind['bps'] = f.get('bps')
            ind['roe'] = f.get('roe')
            ind['gm'] = f.get('gm')
            ind['ni'] = f.get('ni')
            ind['np_yoy'] = f.get('np_yoy')
            ind['ocfps'] = f.get('ocfps')        # 每股经营现金流 (排雷用)
            ind['rev_yoy'] = f.get('rev_yoy')    # 营收同比 (排雷: 净利增速 vs 营收增速)
            # 上一期净利增速 (业绩变脸检测: 由正转负则排雷)
            hist = self.dl.get_fund_history(fc, date_str, 2)
            if len(hist) >= 2:
                ind['prev_np_yoy'] = hist[1].get('np_yoy')
            else:
                ind['prev_np_yoy'] = None
            eps = ind['eps']
            bps = ind['bps']
            ind['pe'] = round(price / eps, 2) if eps and eps > 0 and price > 0 else None
            ind['pb'] = round(price / bps, 2) if bps and bps > 0 and price > 0 else None
            indicators[code] = ind
        return indicators


# ==================== BacktestEngine (vectorbt 版) ====================

class BacktestEngine:
    """基于 vectorbt 的回测引擎

    设计:
      1. 每个策略生成 entries/exits 信号矩阵 (交易日 × 股票)
         - 信号日(每周最后交易日)选出的股票 → 次日(执行日)开盘买入
         - 不再被选中 → 次日开盘卖出
      2. A股约束过滤层:
         - 涨停日 open>=前收*(1+limit) → 该股该日 entries 置 False (买不进)
         - 跌停日 open<=前收*(1-limit) → 该股该日 exits 置 False (卖不出)
         - T+1: 买入当日不可卖, 通过信号错位天然满足 (信号日决策→次日执行)
      3. 成本: vectorbt 的 fees(佣金,双向) + 自定义印花税(仅卖出) + slippage
      4. 每策略独立 Portfolio, 初始资金100万, 最多持仓10只
    """

    def __init__(self, data_loader, indicator_engine,
                 initial_capital=INITIAL_CAPITAL, max_positions=MAX_POSITIONS):
        self.dl = data_loader
        self.ie = indicator_engine
        self.initial_capital = initial_capital
        self.max_positions = max_positions
        self.accounts = {}        # {sid: StrategyAccount}  兼容报告生成
        self.metrics = {}         # {sid: metrics_dict}     vectorbt 指标
        self.portfolios = {}      # {sid: vbt.Portfolio}

    def _get_limit_pct(self, code):
        num = code.split(".")[-1] if "." in code else code
        if num.startswith("3") or num.startswith("68"):
            return 0.20
        return 0.10

    def get_rebalance_schedule(self):
        """调仓计划: [(signal_date, execute_date), ...]  信号日→次日执行"""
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

    def _build_price_panel(self):
        """构建 (交易日 × 股票) 的收盘价和开盘价 DataFrame, 用于 vectorbt

        返回:
          close_df, open_df: index=trade_dates, columns=codes
          code_list: 列顺序
        """
        trade_dates = self.dl.trade_dates
        # 只保留在回测期有数据的股票
        codes = sorted([c for c, b in self.dl.kline.items()
                        if b['dates'] and b['dates'][-1] >= trade_dates[0]])

        # 用 dict 构建再对齐, 比逐股 reindex 快
        close_data = {}
        open_data = {}
        for code in codes:
            bars = self.dl.kline[code]
            s_close = pd.Series(bars['closes'], index=bars['dates'], dtype=float)
            s_open = pd.Series(bars['opens'], index=bars['dates'], dtype=float)
            close_data[code] = s_close
            open_data[code] = s_open

        close_df = pd.DataFrame(close_data).reindex(trade_dates).ffill()
        open_df = pd.DataFrame(open_data).reindex(trade_dates)
        # 缺失开盘价用收盘价兜底 (避免 NaN 导致无法成交)
        open_df = open_df.where(open_df > 0, close_df)
        return close_df, open_df, codes

    def _resolve_index(self, code, target_date, field='dates'):
        """返回某股某日在其自身序列的索引; 不存在返回 -1"""
        k = self.dl.kline.get(code)
        if not k:
            return -1
        idx = bisect.bisect_left(k[field], target_date)
        if idx < len(k[field]) and k[field][idx] == target_date:
            return idx
        return -1

    def run(self):
        schedule = self.get_rebalance_schedule()
        print(f"\n调仓计划: {len(schedule)} 次")
        if schedule:
            print(f"  首次: 信号日 {schedule[0][0]}, 执行日 {schedule[0][1]}")
            print(f"  末次: 信号日 {schedule[-1][0]}, 执行日 {schedule[-1][1]}")

        print("\n构建价格面板 (vectorbt)...")
        close_df, open_df, codes = self._build_price_panel()
        trade_dates = self.dl.trade_dates
        date_idx = {d: i for i, d in enumerate(trade_dates)}
        print(f"  面板: {close_df.shape[0]} 交易日 × {close_df.shape[1]} 股票")

        # 预计算每只股票每个交易日的涨停/跌停标记 (基于前收 vs 当日open)
        print("计算涨跌停过滤矩阵...")
        limit_up = pd.DataFrame(False, index=trade_dates, columns=codes)
        limit_down = pd.DataFrame(False, index=trade_dates, columns=codes)
        for code in codes:
            bars = self.dl.kline[code]
            dlist = bars['dates']
            opens = bars['opens']
            closes = bars['closes']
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

        # 每策略独立回测
        print(f"\n开始回测 ({len(trade_dates)} 个交易日, 13个策略, vectorbt)...")
        t0 = time.time()

        rebal_map = {s: e for s, e in schedule}

        for sidx, (sid, sname, scat, sfunc) in enumerate(STRATEGIES):
            # 1. 逐调仓信号日选股 → 在执行日产生 entries/exits
            entries = pd.DataFrame(False, index=trade_dates, columns=codes)
            exits = pd.DataFrame(False, index=trade_dates, columns=codes)

            prev_hold = set()
            for signal_date, exec_date in schedule:
                if signal_date not in date_idx:
                    continue
                indicators = self.ie.get_indicators(signal_date)
                selected = sfunc(indicators, self.dl.name_map, self.dl.ind_map)
                target_codes = {r['代码'] for r in selected[:self.max_positions]}
                target_codes = {c for c in target_codes if c in close_df.columns}

                buy_set = target_codes - prev_hold
                sell_set = prev_hold - target_codes

                if exec_date in date_idx:
                    for code in buy_set:
                        # 涨停日不可买入
                        if not limit_up.at[exec_date, code]:
                            entries.at[exec_date, code] = True
                    for code in sell_set:
                        # 跌停日不可卖出
                        if not limit_down.at[exec_date, code]:
                            exits.at[exec_date, code] = True

                prev_hold = target_codes

            # 2. 用 vectorbt 构建 Portfolio
            #    - 等权分配: size_type='Percent' + size=1/max_positions (每只占1/10)
            #    - 成本: fees=佣金+印花税(近似并入), 滑点: slippage
            #    - 持仓数限制已在信号层保证 (每策略只选 max_positions 只)
            per_stock_pct = 1.0 / self.max_positions
            try:
                portfolio = vbt.Portfolio.from_signals(
                    close=close_df,
                    open=open_df,                 # 次日开盘成交 (满足 T+1)
                    entries=entries,
                    exits=exits,
                    price=open_df,                # 用开盘价作为成交价
                    init_cash=self.initial_capital,
                    fees=COMMISSION_RATE + STAMP_TAX,  # 佣金万2.5 + 印花税万5 (近似并入fees)
                    slippage=SLIPPAGE,            # 滑点 千1
                    size_type='Percent',          # 按资金百分比下单
                    size=per_stock_pct,           # 每只占 1/max_positions
                    accumulate=False,             # 不累计, 信号即调仓
                    cash_sharing=True,
                    group_by=True,                # 所有股票共享一个资金池
                    freq='1D',
                )
            except Exception as e:
                print(f"  #{sid} {sname} vectorbt 构建失败: {e}, 跳过")
                continue

            self.portfolios[sid] = portfolio

            # 3. 提取净值序列 + 交易记录, 转成兼容旧报告的 StrategyAccount
            account = self._portfolio_to_account(sid, sname, portfolio, trade_dates)
            self.accounts[sid] = account

            # 4. 计算 vectorbt 原生指标
            self.metrics[sid] = self._calc_metrics(portfolio, account)

            elapsed = time.time() - t0
            print(f"  [{sidx + 1}/13] #{sid} {sname} 完成 "
                  f"(净值 {account.nav_history[-1][1]:,.0f}, 耗时 {elapsed:.0f}s)")

        print(f"\n回测完成, 总耗时 {time.time() - t0:.1f}s")
        return self.accounts

    def _portfolio_to_account(self, sid, sname, portfolio, trade_dates):
        """把 vectorbt.Portfolio 转成兼容旧报告的 StrategyAccount"""
        class Account:
            pass
        acc = Account()
        acc.sid = sid
        acc.name = sname
        acc.initial_capital = self.initial_capital
        acc.positions = {}

        # 净值序列: portfolio.value() 返回每日总资产
        try:
            nav_series = portfolio.value()
            if isinstance(nav_series, pd.DataFrame):
                nav_series = nav_series.iloc[:, 0]
            nav_history = [(d.strftime("%Y-%m-%d") if hasattr(d, 'strftime') else str(d)[:10],
                            round(float(v), 2))
                           for d, v in nav_series.items()]
        except Exception:
            nav_history = [(trade_dates[0], self.initial_capital)]

        if not nav_history:
            nav_history = [(trade_dates[0], self.initial_capital)]
        acc.nav_history = nav_history

        # 交易记录: portfolio.trades.records_readable (每行=一笔完整交易: 买入+卖出配对)
        # 真实列名: Entry Timestamp / Exit Timestamp / Avg Entry Price / Avg Exit Price
        #          / Size / PnL / Return / Direction / Status
        trade_log = []
        rebalance_log = []
        closed_trades = []   # 供胜率计算: [{entry_price, exit_price, pnl, ret}]
        try:
            trades = portfolio.trades.records_readable
            for _, t in trades.iterrows():
                try:
                    code = str(t.get('Column', ''))
                    direction = str(t.get('Direction', ''))
                    status = str(t.get('Status', ''))
                    size = abs(float(t.get('Size', 0) or 0))
                    entry_price = float(t.get('Avg Entry Price', 0) or 0)
                    exit_price = float(t.get('Avg Exit Price', 0) or 0)
                    pnl = float(t.get('PnL', 0) or 0)
                    ret = float(t.get('Return', 0) or 0)

                    entry_ts = t.get('Entry Timestamp')
                    exit_ts = t.get('Exit Timestamp')

                    # 买入记录
                    if entry_ts is not None and entry_price > 0:
                        e_str = entry_ts.strftime("%Y-%m-%d") if hasattr(entry_ts, 'strftime') else str(entry_ts)[:10]
                        trade_log.append({
                            'date': e_str, 'direction': '买入', 'code': code,
                            'name': self.dl.name_map.get(code, ''),
                            'price': round(entry_price, 2), 'shares': int(size),
                            'amount': round(entry_price * size, 2), 'fees': 0.0,
                        })
                    # 卖出记录 (仅已平仓的)
                    if exit_ts is not None and exit_price > 0 and status == 'Closed':
                        x_str = exit_ts.strftime("%Y-%m-%d") if hasattr(exit_ts, 'strftime') else str(exit_ts)[:10]
                        trade_log.append({
                            'date': x_str, 'direction': '卖出', 'code': code,
                            'name': self.dl.name_map.get(code, ''),
                            'price': round(exit_price, 2), 'shares': int(size),
                            'amount': round(exit_price * size, 2), 'fees': 0.0,
                        })
                        closed_trades.append({
                            'entry_price': entry_price, 'exit_price': exit_price,
                            'pnl': pnl, 'ret': ret,
                        })
                except Exception:
                    continue
        except Exception:
            pass

        acc.trade_log = trade_log
        acc.rebalance_log = rebalance_log
        acc.closed_trades = closed_trades   # 供 _calc_metrics 用
        return acc

    def _calc_metrics(self, portfolio, account):
        """用 vectorbt 原生 + pandas 补充 计算专业指标"""
        m = {}
        try:
            nav = portfolio.value()
            if isinstance(nav, pd.DataFrame):
                nav = nav.iloc[:, 0]
            returns = nav.pct_change().dropna()

            total_return = float(nav.iloc[-1] / self.initial_capital - 1) * 100
            # 年化: 按交易日 252
            n_days = len(nav)
            ann_factor = 252.0 / n_days if n_days > 0 else 0
            ann_return = ((nav.iloc[-1] / self.initial_capital) ** ann_factor - 1) * 100 if n_days > 0 else 0

            # 夏普 (无风险利率暂取 2% 年化)
            rf_daily = (1 + 0.02) ** (1 / 252) - 1
            excess = returns - rf_daily
            sharpe = float(excess.mean() / returns.std() * (252 ** 0.5)) if returns.std() > 0 else 0

            # Sortino (仅下行波动)
            downside = returns[returns < 0]
            sortino = float(excess.mean() / downside.std() * (252 ** 0.5)) if len(downside) > 1 and downside.std() > 0 else 0

            # 最大回撤
            peak = nav.cummax()
            dd = (nav - peak) / peak
            max_dd = float(dd.min() * 100)

            # Calmar
            calmar = ann_return / abs(max_dd) if max_dd != 0 else 0

            m = {
                'total_return': round(total_return, 2),
                'ann_return': round(ann_return, 2),
                'sharpe': round(sharpe, 2),
                'sortino': round(sortino, 2),
                'max_drawdown': round(max_dd, 2),
                'calmar': round(calmar, 2),
            }
        except Exception as e:
            m = {'error': str(e)}

        # 胜率/盈亏比 从已配对的 closed_trades 算 (vectorbt 已配对买卖)
        closed = getattr(account, 'closed_trades', [])
        wins = sum(1 for t in closed if t['ret'] > 0)
        losses = sum(1 for t in closed if t['ret'] <= 0)
        win_pcts = [t['ret'] * 100 for t in closed if t['ret'] > 0]
        loss_pcts = [abs(t['ret']) * 100 for t in closed if t['ret'] <= 0]
        total_closed = len(closed)
        m['win_rate'] = round(wins / total_closed * 100, 2) if total_closed > 0 else 0
        m['trades'] = total_closed
        avg_win = sum(win_pcts) / len(win_pcts) if win_pcts else 0
        avg_loss = abs(sum(loss_pcts) / len(loss_pcts)) if loss_pcts else 0
        m['profit_loss_ratio'] = round(avg_win / avg_loss, 2) if avg_loss > 0 else 0
        m['avg_win_pct'] = round(avg_win, 2)
        m['avg_loss_pct'] = round(avg_loss, 2)
        return m


# ==================== ReportGenerator ====================

class ReportGenerator:
    def __init__(self, accounts, metrics, data_loader, backtest_start, backtest_end):
        self.accounts = accounts
        self.metrics = metrics
        self.dl = data_loader
        self.backtest_start = backtest_start
        self.backtest_end = backtest_end
        self.month_starts, self.month_ends, self.month_labels = generate_month_ranges(backtest_start, backtest_end)

    def _get_nav_at(self, account, target_date):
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

        month_ends = self.month_ends
        month_labels = self.month_labels
        active_strategies = [(sid, sname, scat, _) for sid, sname, scat, _ in STRATEGIES
                             if sid in self.accounts]

        # ===== Sheet 0: 风险指标对比 (新增, vectorbt) =====
        ws0 = wb.active
        ws0.title = "风险指标对比"
        hdr0 = ["编号", "策略名称", "类别", "总收益%", "年化收益%", "夏普", "Sortino",
                "最大回撤%", "Calmar", "胜率%", "盈亏比", "交易次数", "平均盈利%", "平均亏损%"]
        ws0.append(hdr0)
        style_hdr(ws0, "C00000")

        for sid, sname, scat, _ in active_strategies:
            m = self.metrics.get(sid, {})
            row = [f"#{sid}", sname, scat,
                   m.get('total_return', '-'), m.get('ann_return', '-'),
                   m.get('sharpe', '-'), m.get('sortino', '-'),
                   m.get('max_drawdown', '-'), m.get('calmar', '-'),
                   m.get('win_rate', '-'), m.get('profit_loss_ratio', '-'),
                   m.get('trades', '-'), m.get('avg_win_pct', '-'), m.get('avg_loss_pct', '-')]
            ws0.append(row)
        for i, w in enumerate([6, 16, 10, 10, 10, 8, 9, 10, 9, 9, 9, 10, 11, 11], 1):
            ws0.column_dimensions[chr(64 + i)].width = w

        # ===== Sheet 1: 策略对比总览 =====
        ws = wb.create_sheet("策略对比总览")
        headers = ["编号", "策略名称", "类别", "初始资金"] + [f"{ml}底净值" for ml in month_labels] + ["期末收益率%", "最大回撤%"]
        ws.append(headers)
        style_hdr(ws, "4472C4")
        for sid, sname, scat, _ in active_strategies:
            acc = self.accounts[sid]
            final_nav = acc.nav_history[-1][1] if acc.nav_history else self.initial_capital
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
        for sid, sname, _, _ in active_strategies:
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
        for sid, sname, scat, _ in active_strategies:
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
            if monthly_rets:
                best_idx = monthly_rets.index(max(monthly_rets))
                worst_idx = monthly_rets.index(min(monthly_rets))
                row.append(f"{ml_list[best_idx]}({monthly_rets[best_idx]:+.2f}%)")
                row.append(f"{ml_list[worst_idx]}({monthly_rets[worst_idx]:+.2f}%)")
            else:
                row.append("-"); row.append("-")
            ws2r.append(row)
        for r_idx in range(2, 2 + len(active_strategies)):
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

        # ===== Sheet 3~N: 各策略调仓记录 =====
        for sid, sname, _, _ in active_strategies:
            acc = self.accounts[sid]
            m = self.metrics.get(sid, {})
            ws3 = wb.create_sheet(f"调仓-{sid}{sname[:6]}")
            ws3.append(["日期", "方向", "代码", "名称", "价格", "股数", "金额", "费用"])
            style_hdr(ws3, "ED7D31")
            for t in acc.trade_log:
                ws3.append([
                    t['date'], t['direction'], t['code'], t['name'][:8],
                    t['price'], t['shares'], t['amount'], t.get('fees', 0),
                ])
            # 风险指标小结
            r = ws3.max_row + 2
            ws3.cell(row=r, column=1, value="风险指标").font = Font(bold=True, size=12)
            r += 1
            for k, label in [('sharpe', '夏普'), ('sortino', 'Sortino'),
                             ('max_drawdown', '最大回撤%'), ('calmar', 'Calmar'),
                             ('win_rate', '胜率%'), ('profit_loss_ratio', '盈亏比'),
                             ('trades', '交易次数')]:
                ws3.cell(row=r, column=1, value=label).font = Font(bold=True)
                ws3.cell(row=r, column=2, value=m.get(k, '-'))
                r += 1
            for i, w in enumerate([12, 8, 14, 10, 8, 8, 12, 8], 1):
                ws3.column_dimensions[chr(64 + i)].width = w

        # ===== 末Sheet: 净值曲线 =====
        ws4 = wb.create_sheet("净值曲线")
        ws4.append(["日期"] + [f"#{sid}{sname}" for sid, sname, _, _ in active_strategies])
        style_hdr(ws4, "7030A0")
        if self.dl.trade_dates:
            for di, dt_str in enumerate(self.dl.trade_dates):
                row = [dt_str]
                for sid, _, _, _ in active_strategies:
                    acc = self.accounts[sid]
                    if di < len(acc.nav_history):
                        row.append(acc.nav_history[di][1])
                    else:
                        row.append("")
                ws4.append(row)
        ws4.column_dimensions['A'].width = 12
        for i in range(2, 2 + len(active_strategies)):
            ws4.column_dimensions[chr(64 + i)].width = 18

        wb.save(excel_path)
        print(f"\nExcel报告已保存: {excel_path}")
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

        plt.rcParams['font.sans-serif'] = ['SimHei', 'Microsoft YaHei', 'Arial']
        plt.rcParams['axes.unicode_minus'] = False

        fig, ax = plt.subplots(figsize=(16, 9))
        colors = [
            '#1f77b4', '#ff7f0e', '#2ca02c', '#d62728', '#9467bd',
            '#8c564b', '#e377c2', '#7f7f7f', '#bcbd22', '#17becf',
            '#aec7e8', '#ffbb78', '#98df8a',
        ]

        active = [(sid, sname, scat, _) for sid, sname, scat, _ in STRATEGIES if sid in self.accounts]
        for i, (sid, sname, scat, _) in enumerate(active):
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
        ax.set_title(f'13策略回测净值曲线 (vectorbt, {title_start} ~ {title_end})',
                     fontsize=16, fontweight='bold')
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
    parser = argparse.ArgumentParser(description='多策略回测系统 (vectorbt)')
    parser.add_argument('--start', default='2025-01-02', help='回测起始日期')
    parser.add_argument('--end', default='2026-06-01', help='回测结束日期')
    parser.add_argument('--capital', type=float, default=INITIAL_CAPITAL, help='初始资金')
    parser.add_argument('--max-pos', type=int, default=MAX_POSITIONS, help='最大持仓数')
    args = parser.parse_args()

    if vbt is None:
        print("错误: vectorbt 未安装, 请运行 pip install vectorbt")
        return

    backtest_start = args.start
    backtest_end = args.end
    warmup_start = f"{int(backtest_start[:4]) - 1}-07-01"

    print("=" * 60)
    print("  多策略回测系统 - 13策略历史模拟 (vectorbt 引擎)")
    print("=" * 60)
    print(f"  回测期: {backtest_start} ~ {backtest_end}")
    print(f"  数据预热: {warmup_start}")
    print(f"  初始资金: {args.capital:,.0f}")
    print(f"  最大持仓: {args.max_pos} 只")
    print(f"  交易成本: 佣金万2.5 + 印花税万5 + 滑点千1")
    print(f"  vectorbt: {vbt.__version__}")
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
    print("\n[Phase 3] 回测执行 (vectorbt)")
    engine = BacktestEngine(
        dl, ie,
        initial_capital=args.capital,
        max_positions=args.max_pos,
    )
    accounts = engine.run()

    # Phase 4: 报告
    print("\n[Phase 4] 生成报告")
    ensure_runtime_directories()
    base_dir = REPORTS_DIR
    os.makedirs(base_dir, exist_ok=True)
    tag = f"{backtest_start[:7]}~{backtest_end[:7]}".replace('-', '')
    excel_path = os.path.join(base_dir, f"回测报告_{tag}.xlsx")
    png_path = os.path.join(base_dir, f"回测净值曲线_{tag}.png")

    reporter = ReportGenerator(accounts, engine.metrics, dl, backtest_start, backtest_end)
    reporter.generate(excel_path, png_path)

    # 汇总
    print("\n" + "=" * 60)
    print("  回测结果汇总 (vectorbt)")
    print("=" * 60)
    print(f"  {'策略':<16} {'期末净值':>12} {'收益率':>8} {'最大回撤':>8} {'夏普':>7} {'胜率':>7}")
    print("  " + "-" * 64)
    for sid, sname, scat, _ in STRATEGIES:
        if sid not in accounts:
            continue
        acc = accounts[sid]
        m = engine.metrics.get(sid, {})
        final = acc.nav_history[-1][1] if acc.nav_history else acc.initial_capital
        ret = (final / acc.initial_capital - 1) * 100
        dd = reporter._calc_max_drawdown(acc)
        sharpe = m.get('sharpe', 0)
        win = m.get('win_rate', 0)
        print(f"  #{sid} {sname:<12} {final:>12,.0f} {ret:>+7.2f}% {dd:>7.2f}% {sharpe:>7.2f} {win:>6.1f}%")

    print(f"\n完成! 总耗时 {time.time() - t0:.1f}s")


def run_backtest(start, end, capital=INITIAL_CAPITAL, max_pos=MAX_POSITIONS, progress_cb=None):
    """供 Web 调用的回测函数 (不生成Excel/PNG, 返回结构化结果)

    Args:
        start, end: 回测起止日期 "YYYY-MM-DD"
        capital: 初始资金
        max_pos: 最大持仓数
        progress_cb: 可选回调 fn(phase, progress, msg), progress 0-100
    Returns:
        {strategies: [...], nav_series: [...], summary: {...}}
    """
    def cb(phase, pct, msg):
        if progress_cb:
            progress_cb(phase, pct, msg)

    if vbt is None:
        raise RuntimeError("vectorbt 未安装")

    backtest_start = start
    backtest_end = end
    warmup_start = f"{int(backtest_start[:4]) - 1}-07-01"

    cb("load", 5, f"加载数据 {backtest_start} ~ {backtest_end}")
    t0 = time.time()
    dl = DataLoader(DB_PATH, backtest_start, backtest_end, warmup_start)
    dl.load()

    cb("indicator", 20, "预计算指标")
    ie = IndicatorEngine(dl)
    ie.precompute_all()

    cb("backtest", 35, "执行回测 (vectorbt)")
    engine = BacktestEngine(dl, ie, initial_capital=capital, max_positions=max_pos)
    accounts = engine.run()

    cb("report", 85, "生成结果")
    # 收集各策略结果
    strategies = []
    for sid, sname, scat, _ in STRATEGIES:
        if sid not in accounts:
            continue
        acc = accounts[sid]
        m = engine.metrics.get(sid, {})
        final = acc.nav_history[-1][1] if acc.nav_history else capital
        navs = [n[1] / capital for n in acc.nav_history] if acc.nav_history else []
        dates = [n[0] for n in acc.nav_history] if acc.nav_history else []
        strategies.append({
            "id": sid, "name": sname, "category": scat,
            "final_nav": round(final, 2),
            "total_return": round((final / capital - 1) * 100, 2),
            "sharpe": m.get('sharpe', 0),
            "sortino": m.get('sortino', 0),
            "max_drawdown": m.get('max_drawdown', 0),
            "calmar": m.get('calmar', 0),
            "win_rate": m.get('win_rate', 0),
            "profit_loss_ratio": m.get('profit_loss_ratio', 0),
            "trades": m.get('trades', 0),
            "nav": navs,      # 归一化净值序列
            "dates": dates,   # 日期序列
        })

    # 净值曲线数据 (所有策略共用日期, 用第一个有数据的策略的日期)
    nav_dates = next((s["dates"] for s in strategies if s["dates"]), [])

    cb("done", 100, f"完成, 耗时 {time.time()-t0:.1f}s")
    return {
        "strategies": strategies,
        "nav_dates": nav_dates,
        "start": backtest_start,
        "end": backtest_end,
        "capital": capital,
        "elapsed": round(time.time() - t0, 1),
    }


if __name__ == "__main__":
    main()
