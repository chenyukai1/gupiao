"""
TickFlow K线获取封装 (tickflow_fetch.py)

使用官方 SDK 的免费服务 (TickFlow.free()) + 批量K线接口:
  - 无需注册 / 无需 API Key
  - 每次最多 100 个标的 (批量), 实测几乎无限流
  - 全市场 ~5000 只日K 增量更新约 1 分钟
  - 返回紧凑列式数据 (timestamp/open/high/low/close/volume/amount)

文档: https://docs.tickflow.org/zh-Hans/sdk/python-quickstart
依赖: pip install "tickflow[all]"

免费服务说明:
  - 提供历史日K线 (1d/1w/1M/1Q/1Y), 不提供实时行情/分钟K
  - 日K为历史数据, 盘中不实时更新 (收盘后更新) —— 对收盘后选股/回测足够
"""

import datetime
from tickflow import TickFlow

BATCH_SIZE = 100                       # 每次最多 100 个标的
MAX_COUNT = 10000                      # 单标的单次最大返回条数


# ─────────────────────────────────────────────
#  代码 / 时间 格式转换
# ─────────────────────────────────────────────

def bs_to_tf(code):
    """baostock 代码 -> TickFlow 代码:  sh.600000 -> 600000.SH"""
    market, num = code.split(".", 1)
    return f"{num}.{market.upper()}"


def tf_to_bs(symbol):
    """TickFlow 代码 -> baostock 代码:  600000.SH -> sh.600000"""
    num, market = symbol.split(".", 1)
    return f"{market.lower()}.{num}"


def date_to_ms(date_str):
    """'YYYY-MM-DD' (北京时间 00:00) -> 毫秒时间戳"""
    dt = datetime.datetime.strptime(date_str, "%Y-%m-%d")
    utc = dt - datetime.timedelta(hours=8)          # 北京时间转 UTC
    return int(utc.replace(tzinfo=datetime.timezone.utc).timestamp() * 1000)


def ms_to_date(ms):
    """毫秒时间戳 -> 北京时间日期 'YYYY-MM-DD'"""
    dt = datetime.datetime.utcfromtimestamp(ms / 1000) + datetime.timedelta(hours=8)
    return dt.strftime("%Y-%m-%d")


# ─────────────────────────────────────────────
#  客户端
# ─────────────────────────────────────────────

class TickFlowClient:
    """TickFlow 免费服务客户端 (批量K线)

    通过官方 SDK 的免费服务接入, 无需 API Key。
    SDK 内部处理免费端点 (free-api.tickflow.org)。
    """

    def __init__(self, api_key=None, adjust="forward", workers=4):
        # 免费服务忽略 api_key / adjust / workers (保留参数以兼容旧调用)
        # 注: 免费服务的日K默认为前复权, adjust 参数由 SDK 控制
        self._tf = TickFlow.free()

    def batch_klines(self, tf_symbols, start_date=None, end_date=None,
                     count=MAX_COUNT, period="1d"):
        """批量查询 K线 (一次最多 BATCH_SIZE 个标的, 超出自动分批)

        参数:
          tf_symbols : TickFlow 代码列表, 如 ['600000.SH', '000001.SZ']
          start_date : 'YYYY-MM-DD' (含), 不传则按 count 取最近 N 条
          end_date   : 'YYYY-MM-DD' (含)
          count      : 单标的最大条数

        返回: {tf_symbol: CompactKlineData(dict)}  (紧凑列式)
              失败的标的不包含在内
        """
        result = {}
        for i in range(0, len(tf_symbols), BATCH_SIZE):
            chunk = tf_symbols[i:i + BATCH_SIZE]
            try:
                data = self._tf.klines.batch(
                    chunk, period=period, count=min(count, MAX_COUNT),
                    start_time=date_to_ms(start_date) if start_date else None,
                    end_time=(date_to_ms(end_date) + 86400000 - 1) if end_date else None,
                )
            except Exception as e:
                print(f"    [warn] 批量批次 {i//BATCH_SIZE + 1} 失败: {e}")
                continue
            # SDK 返回 {symbol: CompactKlineData(dict)}
            if isinstance(data, dict):
                result.update(data)
        return result

    def get_kline(self, tf_symbol, start_date=None, end_date=None,
                  count=MAX_COUNT, period="1d"):
        """查询单只股票K线 (紧凑列式), 批量接口的单只封装

        返回: CompactKlineData(dict) 或 None
        """
        data = self.batch_klines([tf_symbol], start_date, end_date, count, period)
        return data.get(tf_symbol)

    def fetch_many(self, tf_symbols, start_date=None, end_date=None,
                   count=MAX_COUNT, period="1d", on_progress=None):
        """并发拉取多只股票K线 (兼容旧接口名, 内部走批量)

        参数:
          tf_symbols : TickFlow 代码列表
          on_progress: 回调 (done, total, symbol, ok) 用于实时进度
        返回: {tf_symbol: CompactKlineData(dict)}, 失败的不包含在内
        """
        # 按批拉取, 每批完成后回调进度
        result = {}
        total = len(tf_symbols)
        done = 0
        for i in range(0, total, BATCH_SIZE):
            chunk = tf_symbols[i:i + BATCH_SIZE]
            data = self.batch_klines(chunk, start_date, end_date, count, period)
            for sym in chunk:
                ok = sym in data
                if ok:
                    result[sym] = data[sym]
                done += 1
                if on_progress:
                    try:
                        on_progress(done, total, sym, ok)
                    except Exception:
                        pass
        return result


# ─────────────────────────────────────────────
#  紧凑列式数据 -> DB 行
# ─────────────────────────────────────────────

def load_float_shares(conn, lookback_days=45):
    """从库内最近有换手率的K线行反推每只股票的流通盘 (与 volume 同单位)

    原理: 换手率% = volume / 流通盘 × 100  =>  流通盘 = volume / (换手率/100)
    TickFlow 免费接口不返回换手率, 用该流通盘对增量数据现算:
      turnover = volume / float_shares × 100

    返回 {bs_code: float_shares}。取回看期内最新一条 turnover>0 的行,
    对已用推算值写回的行同样成立 (推算自洽, 不产生漂移)。
    """
    cutoff = (datetime.date.today() - datetime.timedelta(days=lookback_days)).isoformat()
    rows = conn.execute(
        "SELECT code, volume, turnover FROM kline_daily "
        "WHERE date >= ? AND turnover > 0 AND volume > 0 ORDER BY date",
        (cutoff,)
    ).fetchall()
    shares = {}
    for code, vol, turn in rows:   # 按日期升序, 后面的覆盖前面的 => 留下最新
        shares[code] = vol / (turn / 100.0)
    return shares


def compact_to_rows(bs_code, ck, adjust_flag="2", float_shares=None):
    """
    CompactKlineData -> kline_daily 行
    列顺序: (code, date, open, close, high, low, volume, amount, adjust, turnover, pct_change)

    注: 批量接口不返回 turn(换手率) 与 prev_close,
        turnover 用 float_shares (流通盘, 见 load_float_shares) 现算,
        未提供 float_shares 时填 0; pct_change 由相邻 close 推算 (首条为 0)。
    """
    rows = []
    ts = ck.get("timestamp", []) or []
    o = ck.get("open", []) or []
    h = ck.get("high", []) or []
    l = ck.get("low", []) or []
    c = ck.get("close", []) or []
    v = ck.get("volume", []) or []
    a = ck.get("amount", []) or []
    pc = ck.get("prev_close", []) or []

    def _f(arr, i):
        try:
            x = arr[i]
            return float(x) if x is not None else 0.0
        except (IndexError, TypeError, ValueError):
            return 0.0

    for i in range(len(ts)):
        date = ms_to_date(ts[i])
        close = _f(c, i)
        vol = _f(v, i)
        # 优先用接口返回的 prev_close; 若无则用前一条 close 推算
        if pc and i < len(pc) and pc[i] is not None:
            prev = _f(pc, i)
        elif i > 0:
            prev = _f(c, i - 1)
        else:
            prev = 0.0
        pct = (close - prev) / prev * 100 if prev else 0.0
        turn = round(vol / float_shares * 100, 4) if (float_shares and vol > 0) else 0.0
        rows.append((
            bs_code, date,
            _f(o, i),      # open
            close,         # close
            _f(h, i),      # high
            _f(l, i),      # low
            vol,           # volume
            _f(a, i),      # amount
            adjust_flag,   # adjust ("2"=前复权, 与历史数据保持一致)
            turn,          # turnover (由流通盘推算, 无流通盘参考时为 0)
            pct,           # pct_change
        ))
    return rows
