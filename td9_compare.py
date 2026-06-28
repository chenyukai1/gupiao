"""
神奇九转: 对比 6/11 vs 6/12 信号
1. 以6/11为最新日筛选 (不看6/12)
2. 找出 6/11有信号 但 6/12信号消失的股票 (说明6/12反弹打破了下跌序列)
"""
import sqlite3
import datetime
from collections import defaultdict
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

DB_PATH = 'd:/gupiao/a_stock.db'
OUT_PATH = 'd:/gupiao/神奇九转_611vs612对比.xlsx'

conn = sqlite3.connect(DB_PATH, timeout=10)
cutoff = (datetime.date.today() - datetime.timedelta(days=90)).isoformat()
rows = conn.execute(
    'SELECT code, date, close FROM kline_daily WHERE date >= ? AND close > 0 ORDER BY code, date',
    (cutoff,)
).fetchall()
name_rows = conn.execute('SELECT code, name FROM stock_info').fetchall()
name_map = {r[0]: r[1] for r in name_rows}
ind_rows = conn.execute('SELECT code, industry FROM stock_industry').fetchall()
ind_map = {r[0]: r[1] for r in ind_rows}
fund_rows = conn.execute(
    'SELECT code, roe, net_profit, eps, revenue_yoy '
    'FROM fundamentals WHERE quarter=4 ORDER BY year DESC'
).fetchall()
fund_map = {}
for r in fund_rows:
    if r[0] not in fund_map:
        fund_map[r[0]] = {"roe": r[1], "ni": r[2], "eps": r[3], "rev_yoy": r[4]}
conn.close()

# 组织K线
data = defaultdict(list)
for code, date, close in rows:
    data[code].append((date, close))

# 计算每个股票在 idx=-1(6/12) 和 idx=-2(6/11) 的TD计数
results_612 = {}  # code -> {count, ...}
results_611 = {}

for code, bars in data.items():
    if len(bars) < 14:
        continue
    closes = [b[1] for b in bars]
    dates = [b[0] for b in bars]
    name = name_map.get(code, "?")
    if "ST" in name:
        continue
    fc = code.split(".", 1)[1] if "." in code else code
    f = fund_map.get(fc, {})
    roe = f.get("roe")
    ni = f.get("ni")

    for target_idx, store in [(len(closes)-1, results_612), (len(closes)-2, results_611)]:
        if target_idx < 8:
            continue
        bc = 0
        for j in range(target_idx, 3, -1):
            if closes[j] < closes[j-4]:
                bc += 1
            else:
                break
        sc = 0
        for j in range(target_idx, 3, -1):
            if closes[j] > closes[j-4]:
                sc += 1
            else:
                break
        if bc >= 9 or sc >= 9:
            sig_type = "buy" if bc >= 9 else "sell"
            count = bc if bc >= 9 else sc
            drop = (closes[target_idx] / closes[max(0, target_idx-8)] - 1) * 100
            store[code] = {
                "code": code, "name": name, "date": dates[target_idx],
                "price": closes[target_idx], "count": count, "type": sig_type,
                "drop": round(drop, 2), "roe": roe, "ni": ni,
                "eps": f.get("eps"), "rev_yoy": f.get("rev_yoy"),
                "industry": ind_map.get(code, "") or "-",
            }

# ===== 分类 =====
# A: 6/11有买入信号, 6/12信号消失 → 6/12反弹打破序列 (最值得关注的反转候选)
buy_611_codes = {c for c, v in results_611.items() if v["type"] == "buy"
                 and v.get("roe") and v["roe"] > 0 and v.get("ni") and v["ni"] > 0}
buy_612_codes = {c for c, v in results_612.items() if v["type"] == "buy"
                 and v.get("roe") and v["roe"] > 0 and v.get("ni") and v["ni"] > 0}

# 6/11有但6/12没有
vanished = buy_611_codes - buy_612_codes
# 6/11和6/12都有
still_active = buy_611_codes & buy_612_codes
# 6/12新增
new_612 = buy_612_codes - buy_611_codes

print("=" * 70)
print("  神奇九转 6/11 vs 6/12 信号对比")
print("=" * 70)
print(f"  6/11 买入信号 (基本面过滤): {len(buy_611_codes)} 只")
print(f"  6/12 买入信号 (基本面过滤): {len(buy_612_codes)} 只")
print(f"  6/11有 → 6/12消失: {len(vanished)} 只 ← 反弹打破序列!")
print(f"  两天都有: {len(still_active)} 只")
print(f"  6/12新增: {len(new_612)} 只")
print()

# ===== 写入 Excel =====
wb = Workbook()
hdr_font = Font(bold=True, color="FFFFFF", size=11)
hdr_fill = PatternFill("solid", fgColor="4472C4")
gold_fill = PatternFill("solid", fgColor="FFC000")
green_fill = PatternFill("solid", fgColor="548235")
thin_border = Border(
    left=Side(style='thin', color='D9D9D9'), right=Side(style='thin', color='D9D9D9'),
    top=Side(style='thin', color='D9D9D9'), bottom=Side(style='thin', color='D9D9D9'),
)
center = Alignment(horizontal='center', vertical='center')
right_a = Alignment(horizontal='right', vertical='center')

headers = ["代码", "名称", "6/11计数", "6/11收盘", "6/12计数", "6/12收盘",
           "6/12涨跌%", "行业", "ROE%", "净利润(亿)", "EPS", "营收增%"]

def write_sheet(ws, title, codes_dict, fill, show_612_count=True):
    """codes_dict: {code: {info_611, info_612}}"""
    ws.title = title
    ws.sheet_properties.tabColor = fill.fgColor.rgb if hasattr(fill, 'fgColor') else "4472C4"
    for col, h in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=h)
        cell.font = hdr_font
        cell.fill = fill
        cell.alignment = center
        cell.border = thin_border

    items = sorted(codes_dict.items(), key=lambda x: -(x[1]["611"]["count"] if isinstance(x[1]["611"]["count"], (int, float)) else 0))
    for i, (code, d) in enumerate(items, 2):
        v611 = d["611"]
        v612 = d.get("612")
        ws.cell(row=i, column=1, value=code)
        ws.cell(row=i, column=2, value=v611["name"][:8])
        ws.cell(row=i, column=3, value=v611["count"]).alignment = center
        ws.cell(row=i, column=4, value=v611["price"]).number_format = '#,##0.00'
        ws.cell(row=i, column=4).alignment = right_a
        if v612:
            ws.cell(row=i, column=5, value=v612.get("count", "-")).alignment = center
            ws.cell(row=i, column=6, value=v612["price"]).number_format = '#,##0.00'
            ws.cell(row=i, column=6).alignment = right_a
            chg = (v612["price"] / v611["price"] - 1) * 100 if v611["price"] else 0
            ws.cell(row=i, column=7, value=round(chg, 2)).number_format = '0.00'
            ws.cell(row=i, column=7).alignment = right_a
        else:
            ws.cell(row=i, column=5, value="-").alignment = center
            ws.cell(row=i, column=6, value="-")
            ws.cell(row=i, column=7, value="-")
        ws.cell(row=i, column=8, value=(v611["industry"] or "-")[:12])
        ws.cell(row=i, column=9, value=round(v611["roe"], 1) if v611.get("roe") else None).number_format = '0.0'
        ws.cell(row=i, column=9).alignment = right_a
        ni_yi = round(v611["ni"]/1e8, 2) if v611.get("ni") else None
        ws.cell(row=i, column=10, value=ni_yi).number_format = '#,##0.00'
        ws.cell(row=i, column=10).alignment = right_a
        ws.cell(row=i, column=11, value=round(v611["eps"], 2) if v611.get("eps") else None).number_format = '0.00'
        ws.cell(row=i, column=11).alignment = right_a
        ws.cell(row=i, column=12, value=round(v611["rev_yoy"], 1) if v611.get("rev_yoy") else None).number_format = '0.0'
        ws.cell(row=i, column=12).alignment = right_a
        for col in range(1, 13):
            ws.cell(row=i, column=col).border = thin_border

    ws.freeze_panes = "A2"
    widths = [14, 12, 10, 10, 10, 10, 10, 16, 8, 12, 8, 10]
    for j, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(j)].width = w

# Sheet 1: 6/11有信号但6/12消失 (反转候选)
vanished_data = {}
for code in vanished:
    v611 = results_611[code]
    # 取6/12的价格
    bars = data[code]
    p612 = bars[-1][1] if bars[-1][0] > bars[-2][0] else bars[-2][1]
    d612 = {"price": p612, "count": 0}
    if code in results_612:
        d612["count"] = results_612[code]["count"] if results_612[code]["type"] == "buy" else "-"
    else:
        d612["count"] = "-"
    vanished_data[code] = {"611": v611, "612": d612}

ws1 = wb.active
write_sheet(ws1, "611有→612消失(反转)", vanished_data, gold_fill)

# Sheet 2: 6/11全部买入信号
all_611_data = {}
for code in buy_611_codes:
    v611 = results_611[code]
    bars = data[code]
    p612 = bars[-1][1] if bars[-1][0] > bars[-2][0] else bars[-2][1]
    d612_info = {"price": p612, "count": "-"}
    if code in results_612 and results_612[code]["type"] == "buy":
        d612_info["count"] = results_612[code]["count"]
    all_611_data[code] = {"611": v611, "612": d612_info}

ws2 = wb.create_sheet()
write_sheet(ws2, "611全部买入信号", all_611_data, hdr_fill)

# Sheet 3: 6/12全部买入信号
all_612_data = {}
for code in buy_612_codes:
    v612 = results_612[code]
    # 取6/11价格
    bars = data[code]
    p611 = bars[-2][1] if len(bars) >= 2 else 0
    d611_info = dict(v612)
    d611_info["price"] = p611
    if code in results_611 and results_611[code]["type"] == "buy":
        d611_info["count"] = results_611[code]["count"]
    else:
        d611_info["count"] = "-"
    all_612_data[code] = {"611": d611_info, "612": v612}

ws3 = wb.create_sheet()
write_sheet(ws3, "612全部买入信号", all_612_data, green_fill)

wb.save(OUT_PATH)
print(f"Excel 已保存: {OUT_PATH}")
print()

# 打印反转候选
print("=" * 70)
print(f"  6/11有信号 → 6/12消失 (反转候选, {len(vanished_data)}只)")
print("  这些股票在6/11完成了九转低9, 但6/12的反弹打破了下跌序列")
print("=" * 70)
print(f"{'代码':<14} {'名称':<10} {'6/11计数':>6} {'6/11收盘':>8} {'6/12涨跌':>8} {'ROE%':>6} {'利润(亿)':>8}")
print("-" * 70)

for code, d in sorted(vanished_data.items(), key=lambda x: -(x[1]["611"]["count"])):
    v = d["611"]
    p612 = d["612"]["price"]
    chg = (p612 / v["price"] - 1) * 100 if v["price"] else 0
    ni_s = f"{v['ni']/1e8:.2f}" if v.get("ni") else "-"
    print(f"{code:<14} {v['name'][:8]:<10} {v['count']:>6} {v['price']:>8.2f} {chg:>+7.1f}% {v['roe'] or 0:>6.1f} {ni_s:>8}")
