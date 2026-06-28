"""神奇九转筛选结果 → Excel"""
import sqlite3, os, datetime
from collections import defaultdict
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

DB_PATH = 'd:/gupiao/a_stock.db'
OUT_PATH = 'd:/gupiao/神奇九转筛选结果.xlsx'

# ========== 1. 加载数据 ==========
conn = sqlite3.connect(DB_PATH, timeout=10)

cutoff = (datetime.date.today() - datetime.timedelta(days=90)).isoformat()
rows = conn.execute(
    'SELECT code, date, close, high, low, volume FROM kline_daily WHERE date >= ? AND close > 0 ORDER BY code, date',
    (cutoff,)
).fetchall()

name_rows = conn.execute('SELECT code, name FROM stock_info').fetchall()
name_map = {r[0]: r[1] for r in name_rows}

ind_rows = conn.execute('SELECT code, industry FROM stock_industry').fetchall()
ind_map = {r[0]: r[1] for r in ind_rows}

fund_rows = conn.execute(
    'SELECT code, roe, net_profit, revenue, revenue_yoy, net_profit_yoy, eps, bps '
    'FROM fundamentals WHERE quarter=4 ORDER BY year DESC'
).fetchall()
fund_map = {}
for r in fund_rows:
    if r[0] not in fund_map:
        fund_map[r[0]] = {
            "roe": r[1], "ni": r[2], "rev": r[3],
            "rev_yoy": r[4], "np_yoy": r[5], "eps": r[6], "bps": r[7]
        }

# 卖出信号数据
sell_rows = conn.execute(
    'SELECT code, date, close, high, low, volume FROM kline_daily WHERE date >= ? AND close > 0 ORDER BY code, date',
    (cutoff,)
).fetchall()

conn.close()

# ========== 2. 计算信号 ==========
data = defaultdict(list)
for code, date, close, high, low, vol in rows:
    data[code].append((date, close, high, low, vol or 0))

buy_by_count = defaultdict(list)
sell_signals = []

for code, bars in data.items():
    if len(bars) < 13:
        continue
    closes = [b[1] for b in bars]
    idx = len(closes) - 1

    # 买入计数
    bc = 0
    for j in range(idx, 3, -1):
        if closes[j] < closes[j-4]:
            bc += 1
        else:
            break

    # 卖出计数
    sc = 0
    for j in range(idx, 3, -1):
        if closes[j] > closes[j-4]:
            sc += 1
        else:
            break

    name = name_map.get(code, "?")
    if "ST" in name:
        continue
    fc = code.split(".", 1)[1] if "." in code else code
    f = fund_map.get(fc, {})
    ind = ind_map.get(code, "") or "-"
    roe = f.get("roe")
    ni = f.get("ni")

    if bc >= 9 and roe and ni and roe > 0 and ni > 0:
        drop = (closes[idx] / closes[max(0, idx-8)] - 1) * 100
        buy_by_count[bc].append({
            "code": code, "name": name, "price": closes[idx],
            "drop": round(drop, 2), "roe": roe, "ni": ni,
            "eps": f.get("eps"), "rev_yoy": f.get("rev_yoy"),
            "industry": ind, "count": bc
        })

    if sc >= 9:
        rise = (closes[idx] / closes[max(0, idx-8)] - 1) * 100
        sell_signals.append({
            "code": code, "name": name, "price": closes[idx],
            "rise": round(rise, 2), "roe": roe, "ni": ni,
            "eps": f.get("eps"), "rev_yoy": f.get("rev_yoy"),
            "industry": ind, "count": sc
        })

# ========== 3. 写入 Excel ==========
wb = Workbook()

# 样式
header_font = Font(bold=True, color="FFFFFF", size=11)
header_fill = PatternFill("solid", fgColor="4472C4")
sell_fill = PatternFill("solid", fgColor="C00000")
summary_fill = PatternFill("solid", fgColor="548235")
thin_border = Border(
    left=Side(style='thin', color='D9D9D9'),
    right=Side(style='thin', color='D9D9D9'),
    top=Side(style='thin', color='D9D9D9'),
    bottom=Side(style='thin', color='D9D9D9'),
)
center = Alignment(horizontal='center', vertical='center')
right_align = Alignment(horizontal='right', vertical='center')

# ---- Sheet 1: 分布汇总 ----
ws1 = wb.active
ws1.title = "分布汇总"
ws1.sheet_properties.tabColor = "4472C4"

headers = ["连续下跌计数", "股票数", "占比", "说明"]
for col, h in enumerate(headers, 1):
    cell = ws1.cell(row=1, column=col, value=h)
    cell.font = header_font
    cell.fill = summary_fill
    cell.alignment = center
    cell.border = thin_border

total = sum(len(v) for v in buy_by_count.values())
row = 2
for c in sorted(buy_by_count.keys()):
    n = len(buy_by_count[c])
    pct = n / total * 100
    desc = ""
    if c == 9:
        desc = "刚完成九转, 信号初始"
    elif c <= 13:
        desc = "超跌初期"
    elif c <= 18:
        desc = "超跌中期"
    else:
        desc = "深度超跌"
    ws1.cell(row=row, column=1, value=f"{c}转低").alignment = center
    ws1.cell(row=row, column=2, value=n).alignment = center
    ws1.cell(row=row, column=3, value=f"{pct:.1f}%").alignment = center
    ws1.cell(row=row, column=4, value=desc).alignment = center
    for col in range(1, 5):
        ws1.cell(row=row, column=col).border = thin_border
    row += 1

# 合计行
ws1.cell(row=row, column=1, value="合计").font = Font(bold=True)
ws1.cell(row=row, column=1).alignment = center
ws1.cell(row=row, column=2, value=total).font = Font(bold=True)
ws1.cell(row=row, column=2).alignment = center
for col in range(1, 5):
    ws1.cell(row=row, column=col).border = thin_border

ws1.column_dimensions['A'].width = 16
ws1.column_dimensions['B'].width = 10
ws1.column_dimensions['C'].width = 10
ws1.column_dimensions['D'].width = 20

# ---- Sheet 2: 全部买入信号 ----
ws2 = wb.create_sheet("买入信号明细")
ws2.sheet_properties.tabColor = "4472C4"

buy_headers = ["代码", "名称", "连续计数", "现价", "9日跌幅%", "行业",
               "ROE%", "净利润(亿)", "EPS", "营收增长%"]

for col, h in enumerate(buy_headers, 1):
    cell = ws2.cell(row=1, column=col, value=h)
    cell.font = header_font
    cell.fill = header_fill
    cell.alignment = center
    cell.border = thin_border

# 合并所有买入信号, 按计数倒序+ROE倒序
all_buys = []
for c, stocks in buy_by_count.items():
    all_buys.extend(stocks)
all_buys.sort(key=lambda x: (-x["count"], -(x["roe"] or 0)))

for i, s in enumerate(all_buys, 2):
    ws2.cell(row=i, column=1, value=s["code"])
    ws2.cell(row=i, column=2, value=s["name"])
    ws2.cell(row=i, column=3, value=s["count"]).alignment = center
    ws2.cell(row=i, column=4, value=s["price"]).number_format = '#,##0.00'
    ws2.cell(row=i, column=4).alignment = right_align
    ws2.cell(row=i, column=5, value=s["drop"]).number_format = '0.0'
    ws2.cell(row=i, column=5).alignment = right_align
    ws2.cell(row=i, column=6, value=s["industry"][:12] if s["industry"] else "-")
    ws2.cell(row=i, column=7, value=round(s["roe"], 1) if s["roe"] else None).number_format = '0.0'
    ws2.cell(row=i, column=7).alignment = right_align
    ni_yi = round(s["ni"] / 1e8, 2) if s["ni"] else None
    ws2.cell(row=i, column=8, value=ni_yi).number_format = '#,##0.00'
    ws2.cell(row=i, column=8).alignment = right_align
    ws2.cell(row=i, column=9, value=round(s["eps"], 2) if s.get("eps") else None).number_format = '0.00'
    ws2.cell(row=i, column=9).alignment = right_align
    ws2.cell(row=i, column=10, value=round(s["rev_yoy"], 1) if s.get("rev_yoy") else None).number_format = '0.0'
    ws2.cell(row=i, column=10).alignment = right_align
    for col in range(1, 11):
        ws2.cell(row=i, column=col).border = thin_border

widths2 = [14, 12, 10, 10, 10, 16, 8, 12, 8, 10]
for i, w in enumerate(widths2, 1):
    ws2.column_dimensions[get_column_letter(i)].width = w

# ---- Sheet 3: 卖出信号 ----
ws3 = wb.create_sheet("卖出信号明细")
ws3.sheet_properties.tabColor = "C00000"

sell_headers = ["代码", "名称", "连续计数", "现价", "9日涨幅%", "行业",
                "ROE%", "净利润(亿)", "EPS", "营收增长%"]

for col, h in enumerate(sell_headers, 1):
    cell = ws3.cell(row=1, column=col, value=h)
    cell.font = header_font
    cell.fill = sell_fill
    cell.alignment = center
    cell.border = thin_border

sell_signals.sort(key=lambda x: (-x["count"], -(x["rise"])))

for i, s in enumerate(sell_signals, 2):
    ws3.cell(row=i, column=1, value=s["code"])
    ws3.cell(row=i, column=2, value=s["name"])
    ws3.cell(row=i, column=3, value=s["count"]).alignment = center
    ws3.cell(row=i, column=4, value=s["price"]).number_format = '#,##0.00'
    ws3.cell(row=i, column=4).alignment = right_align
    ws3.cell(row=i, column=5, value=s["rise"]).number_format = '0.0'
    ws3.cell(row=i, column=5).alignment = right_align
    ws3.cell(row=i, column=6, value=s["industry"][:12] if s["industry"] else "-")
    ws3.cell(row=i, column=7, value=round(s["roe"], 1) if s.get("roe") else None).number_format = '0.0'
    ws3.cell(row=i, column=7).alignment = right_align
    ni_yi = round(s["ni"] / 1e8, 2) if s.get("ni") else None
    ws3.cell(row=i, column=8, value=ni_yi).number_format = '#,##0.00'
    ws3.cell(row=i, column=8).alignment = right_align
    ws3.cell(row=i, column=9, value=round(s["eps"], 2) if s.get("eps") else None).number_format = '0.00'
    ws3.cell(row=i, column=9).alignment = right_align
    ws3.cell(row=i, column=10, value=round(s["rev_yoy"], 1) if s.get("rev_yoy") else None).number_format = '0.0'
    ws3.cell(row=i, column=10).alignment = right_align
    for col in range(1, 11):
        ws3.cell(row=i, column=col).border = thin_border

for i, w in enumerate(widths2, 1):
    ws3.column_dimensions[get_column_letter(i)].width = w

# ---- Sheet 4: 精选推荐 ----
ws4 = wb.create_sheet("精选推荐")
ws4.sheet_properties.tabColor = "FFC000"

rec_headers = ["代码", "名称", "连续计数", "现价", "9日跌幅%", "行业",
               "ROE%", "净利润(亿)", "EPS", "推荐理由"]

for col, h in enumerate(rec_headers, 1):
    cell = ws4.cell(row=1, column=col, value=h)
    cell.font = header_font
    cell.fill = PatternFill("solid", fgColor="FFC000")
    cell.font = Font(bold=True, size=11)
    cell.alignment = center
    cell.border = thin_border

# 精选: 计数>=15 且 ROE>=15 且 净利润>=3亿
picks = [s for s in all_buys if s["count"] >= 15 and s["roe"] >= 15 and s["ni"] >= 3e8]
picks.sort(key=lambda x: (-x["count"], -(x["roe"] or 0)))

for i, s in enumerate(picks, 2):
    ws4.cell(row=i, column=1, value=s["code"])
    ws4.cell(row=i, column=2, value=s["name"])
    ws4.cell(row=i, column=3, value=s["count"]).alignment = center
    ws4.cell(row=i, column=4, value=s["price"]).number_format = '#,##0.00'
    ws4.cell(row=i, column=4).alignment = right_align
    ws4.cell(row=i, column=5, value=s["drop"]).number_format = '0.0'
    ws4.cell(row=i, column=5).alignment = right_align
    ws4.cell(row=i, column=6, value=s["industry"][:12] if s["industry"] else "-")
    ws4.cell(row=i, column=7, value=round(s["roe"], 1)).number_format = '0.0'
    ws4.cell(row=i, column=7).alignment = right_align
    ws4.cell(row=i, column=8, value=round(s["ni"]/1e8, 2)).number_format = '#,##0.00'
    ws4.cell(row=i, column=8).alignment = right_align
    ws4.cell(row=i, column=9, value=round(s["eps"], 2) if s.get("eps") else None).number_format = '0.00'
    ws4.cell(row=i, column=9).alignment = right_align

    # 推荐理由
    reasons = []
    if s["count"] >= 20:
        reasons.append(f"深度超跌({s['count']}转)")
    else:
        reasons.append(f"超跌({s['count']}转)")
    if s["roe"] >= 20:
        reasons.append(f"高ROE({s['roe']:.0f}%)")
    if s.get("rev_yoy") and s["rev_yoy"] > 10:
        reasons.append(f"营收增长({s['rev_yoy']:.0f}%)")
    if s["ni"] >= 10e8:
        reasons.append(f"大利润({s['ni']/1e8:.0f}亿)")
    ws4.cell(row=i, column=10, value="; ".join(reasons))
    for col in range(1, 11):
        ws4.cell(row=i, column=col).border = thin_border

widths4 = [14, 12, 10, 10, 10, 16, 8, 12, 8, 30]
for i, w in enumerate(widths4, 1):
    ws4.column_dimensions[get_column_letter(i)].width = w

# 冻结首行
for ws in [ws1, ws2, ws3, ws4]:
    ws.freeze_panes = "A2"

wb.save(OUT_PATH)
print(f"Excel 已保存: {OUT_PATH}")
print(f"  买入信号: {total} 只")
print(f"  卖出信号: {len(sell_signals)} 只")
print(f"  精选推荐: {len(picks)} 只 (计数>=15, ROE>=15%, 净利润>=3亿)")
