"""检查 sh.600645 中源协和 K线数据"""
import sqlite3

conn = sqlite3.connect('d:/gupiao/a_stock.db', timeout=10)
rows = conn.execute(
    'SELECT date, open, close, high, low FROM kline_daily WHERE code=? ORDER BY date DESC LIMIT 40',
    ('sh.600645',)
).fetchall()
conn.close()

print('sh.600645 中源协和 最近40个交易日:')
print(f'{"日期":<12} {"开盘":>8} {"收盘":>8} {"涨跌":>8} {"vs4日前":>12}')
print('-' * 56)

for i, r in enumerate(rows):
    date, o, c, h, l = r
    # 日涨跌
    if i < len(rows) - 1:
        prev_c = rows[i+1][2]
        chg = (c/prev_c - 1)*100
        chg_s = f'{chg:+.1f}%'
    else:
        chg_s = '-'
    # 与4日前比较
    if i + 4 < len(rows):
        c4 = rows[i+4][2]
        flag = 'v' if c < c4 else '^'
        vs4_s = f'{c:.2f} vs {c4:.2f} {flag}'
    else:
        vs4_s = '-'
    print(f'{date:<12} {o:>8.2f} {c:>8.2f} {chg_s:>8} {vs4_s:>20}')
