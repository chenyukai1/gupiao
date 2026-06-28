"""神奇九转 - 连续下跌计数分布"""
import sqlite3, os, datetime
from collections import defaultdict

DB_PATH = 'd:/gupiao/a_stock.db'
conn = sqlite3.connect(DB_PATH, timeout=10)

cutoff = (datetime.date.today() - datetime.timedelta(days=90)).isoformat()
rows = conn.execute(
    'SELECT code, date, close FROM kline_daily WHERE date >= ? AND close > 0 ORDER BY code, date',
    (cutoff,)
).fetchall()

# 获取股票名称
name_rows = conn.execute('SELECT code, name FROM stock_info').fetchall()
name_map = {r[0]: r[1] for r in name_rows}

# 获取基本面 (fundamentals code 无前缀)
fund_rows = conn.execute(
    'SELECT code, roe, net_profit FROM fundamentals WHERE quarter=4 ORDER BY year DESC'
).fetchall()
fund_map = {}
for r in fund_rows:
    if r[0] not in fund_map:
        fund_map[r[0]] = (r[1], r[2])

conn.close()

data = defaultdict(list)
for code, date, close in rows:
    data[code].append((date, close))

counts = defaultdict(list)

for code, bars in data.items():
    if len(bars) < 13:
        continue
    closes = [b[1] for b in bars]
    idx = len(closes) - 1

    bc = 0
    for j in range(idx, 3, -1):
        if closes[j] < closes[j-4]:
            bc += 1
        else:
            break

    if bc >= 9:
        name = name_map.get(code, "?")
        # 跳过ST
        if "ST" in name:
            continue
        fc = code.split(".",1)[1] if "." in code else code
        roe, ni = fund_map.get(fc, (None, None))
        # 基本面过滤
        if roe is None or ni is None or roe <= 0 or ni <= 0:
            continue
        # 计算9日跌幅
        drop = (closes[idx] / closes[max(0, idx-8)] - 1) * 100
        counts[bc].append({
            "code": code, "name": name, "price": closes[idx],
            "drop": drop, "roe": roe, "ni": ni
        })

total = sum(len(v) for v in counts.values())

print("=" * 70)
print("  神奇九转买入信号 - 连续下跌计数分布")
print("  (close[i] < close[i-4] 的连续天数, 基本面过滤后)")
print("=" * 70)
print()
print(f"  {'计数':<10} {'股票数':>6}  {'占比':>6}  图示")
print("-" * 70)

for c in sorted(counts.keys()):
    n = len(counts[c])
    pct = n / total * 100
    bar = "█" * int(pct)
    print(f"  {c:>2}转低      {n:>5}   {pct:>5.1f}%  {bar}")

print(f"  {'合计':<10} {total:>5}")
print()

# 每个计数列出代表股票 (按ROE排序, 最多8只)
for c in sorted(counts.keys(), reverse=True):
    stocks = counts[c]
    stocks.sort(key=lambda x: -x["roe"])
    print(f"{'='*70}")
    print(f"  {c}转低 ({len(stocks)}只, 基本面过滤后)")
    print(f"{'='*70}")
    print(f"  {'代码':<14} {'名称':<10} {'现价':>8} {'9日跌幅':>8} {'ROE%':>7} {'净利润(亿)':>10}")
    print(f"  {'-'*62}")
    for s in stocks[:8]:
        ni_s = f"{s['ni']/1e8:.2f}" if s["ni"] else "-"
        print(f"  {s['code']:<14} {s['name'][:8]:<10} {s['price']:>8.2f} {s['drop']:>+7.1f}% {s['roe']:>7.1f} {ni_s:>10}")
    if len(stocks) > 8:
        print(f"  ... 共{len(stocks)}只")
    print()
