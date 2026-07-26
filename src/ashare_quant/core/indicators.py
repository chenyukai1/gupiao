"""
公共技术指标库 - 供多策略选股系统使用
复用自 td9_deep_filter.py, 新增序列版和扩展指标

共 12 个公开函数:
  复用: calc_rsi, calc_ema, calc_macd, calc_kdj, calc_ma, calc_bollinger
  新增序列版: calc_ma_series, calc_bollinger_series, calc_rsi_series
  新增指标: calc_bias, calc_volatility, calc_momentum
"""


def calc_rsi(closes, period=14):
    """计算RSI (Wilder平滑), 返回最新一个值"""
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100
    rs = avg_gain / avg_loss
    return round(100 - 100 / (1 + rs), 2)


def calc_rsi_series(closes, period=14):
    """计算RSI序列, 返回与closes等长的列表 (前period个为None)"""
    n = len(closes)
    result = [None] * n
    if n < period + 1:
        return result
    gains, losses = [], []
    for i in range(1, n):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    if avg_loss == 0:
        result[period] = 100.0
    else:
        result[period] = round(100 - 100 / (1 + avg_gain / avg_loss), 2)
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        if avg_loss == 0:
            result[i + 1] = 100.0
        else:
            result[i + 1] = round(100 - 100 / (1 + avg_gain / avg_loss), 2)
    return result


def calc_ema(data, period):
    """EMA序列"""
    if len(data) < period:
        return [None] * len(data)
    k = 2 / (period + 1)
    result = [None] * (period - 1)
    result.append(sum(data[:period]) / period)
    for i in range(period, len(data)):
        result.append(data[i] * k + result[-1] * (1 - k))
    return result


def calc_macd(closes, fast=12, slow=26, signal=9):
    """计算MACD: 返回 (dif序列, dea序列, macd_hist序列)"""
    if len(closes) < slow + signal:
        return None, None, None
    ema_fast = calc_ema(closes, fast)
    ema_slow = calc_ema(closes, slow)
    dif = []
    for i in range(len(closes)):
        if ema_fast[i] is not None and ema_slow[i] is not None:
            dif.append(ema_fast[i] - ema_slow[i])
        else:
            dif.append(None)
    dif_vals = [v for v in dif if v is not None]
    if len(dif_vals) < signal:
        return None, None, None
    dea_vals = calc_ema(dif_vals, signal)
    dea = [None] * (len(dif) - len(dif_vals))
    dea.extend(dea_vals)
    hist = []
    for i in range(len(dif)):
        if dif[i] is not None and dea[i] is not None:
            hist.append(2 * (dif[i] - dea[i]))
        else:
            hist.append(None)
    return dif, dea, hist


def calc_kdj(highs, lows, closes, n=9):
    """计算KDJ: 返回 (k序列, d序列, j序列)"""
    if len(closes) < n:
        return None, None, None
    k_vals, d_vals, j_vals = [], [], []
    k_prev, d_prev = 50.0, 50.0
    for i in range(n - 1, len(closes)):
        hn = max(highs[i - n + 1:i + 1])
        ln = min(lows[i - n + 1:i + 1])
        rsv = (closes[i] - ln) / (hn - ln) * 100 if hn != ln else 50
        k = 2 / 3 * k_prev + 1 / 3 * rsv
        d = 2 / 3 * d_prev + 1 / 3 * k
        j = 3 * k - 2 * d
        k_vals.append(k)
        d_vals.append(d)
        j_vals.append(j)
        k_prev, d_prev = k, d
    return k_vals, d_vals, j_vals


def calc_ma(closes, period):
    """简单移动平均, 返回最新一个值"""
    if len(closes) < period:
        return None
    return sum(closes[-period:]) / period


def calc_ma_series(closes, period):
    """简单移动平均序列, 返回与closes等长的列表 (前period-1个为None)"""
    n = len(closes)
    result = [None] * n
    if n < period:
        return result
    window_sum = sum(closes[:period])
    result[period - 1] = window_sum / period
    for i in range(period, n):
        window_sum += closes[i] - closes[i - period]
        result[i] = window_sum / period
    return result


def calc_bollinger(closes, period=20):
    """布林带: 返回最新一组 (upper, mid, lower)"""
    if len(closes) < period:
        return None, None, None
    window = closes[-period:]
    mid = sum(window) / period
    std = (sum((x - mid) ** 2 for x in window) / period) ** 0.5
    return mid + 2 * std, mid, mid - 2 * std


def calc_bollinger_series(closes, period=20):
    """布林带序列: 返回 (uppers, mids, lowers), 与closes等长"""
    n = len(closes)
    uppers = [None] * n
    mids = [None] * n
    lowers = [None] * n
    if n < period:
        return uppers, mids, lowers
    window = closes[:period]
    w_sum = sum(window)
    mid = w_sum / period
    std = (sum((x - mid) ** 2 for x in window) / period) ** 0.5
    mids[period - 1] = mid
    uppers[period - 1] = mid + 2 * std
    lowers[period - 1] = mid - 2 * std
    for i in range(period, n):
        old = closes[i - period]
        new = closes[i]
        w_sum += new - old
        mid = w_sum / period
        # 简化: 用新窗口重新计算std (避免数值漂移)
        window = closes[i - period + 1:i + 1]
        std = (sum((x - mid) ** 2 for x in window) / period) ** 0.5
        mids[i] = mid
        uppers[i] = mid + 2 * std
        lowers[i] = mid - 2 * std
    return uppers, mids, lowers


def calc_bias(closes, period=20):
    """乖离率 = (close - MA) / MA * 100, 返回最新一个值(%)"""
    ma = calc_ma(closes, period)
    if ma is None or ma == 0:
        return None
    return round((closes[-1] / ma - 1) * 100, 2)


def calc_volatility(closes, period=60):
    """年化波动率 = std(daily_returns) * sqrt(252), 返回最新一个值(%)"""
    if len(closes) < period + 1:
        return None
    returns = []
    for i in range(-period, 0):
        if closes[i - 1] > 0:
            returns.append((closes[i] / closes[i - 1]) - 1)
    if len(returns) < period - 1:
        return None
    mean_r = sum(returns) / len(returns)
    var_r = sum((r - mean_r) ** 2 for r in returns) / len(returns)
    return round((var_r ** 0.5) * (252 ** 0.5) * 100, 2)


def calc_momentum(closes, period=60):
    """N日动量 = (close[-1] / close[-period] - 1) * 100, 返回最新一个值(%)"""
    if len(closes) < period + 1:
        return None
    if closes[-period - 1] == 0:
        return None
    return round((closes[-1] / closes[-period - 1] - 1) * 100, 2)
