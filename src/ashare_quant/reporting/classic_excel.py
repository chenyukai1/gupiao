"""经典多策略 Excel 报告。"""

import os

from ashare_quant.config.paths import REPORTS_DIR, ensure_runtime_directories

OUT_PATH = os.path.join(REPORTS_DIR, "多策略选股报告.xlsx")

def write_excel(all_results, scores, hit_map, indicators, name_map, ind_map):
    """生成Excel报告"""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

    wb = Workbook()
    thin = Border(
        left=Side(style='thin'), right=Side(style='thin'),
        top=Side(style='thin'), bottom=Side(style='thin')
    )
    white_font = Font(bold=True, color="FFFFFF", size=11)
    header_align = Alignment(horizontal='center', vertical='center', wrap_text=True)
    right_align = Alignment(horizontal='right')

    # 颜色定义
    colors = {
        "summary": "4472C4",
        "trend": "548235",
        "revert": "ED7D31",
        "vol": "7030A0",
        "fund": "BF8F00",
        "factor": "C00000",
    }

    def style_header(ws, color_hex):
        fill = PatternFill(start_color=color_hex, end_color=color_hex, fill_type="solid")
        for cell in ws[1]:
            cell.font = white_font
            cell.fill = fill
            cell.alignment = header_align
            cell.border = thin
        ws.freeze_panes = "A2"

    def write_sheet(ws, rows, extra_cols, color_hex):
        """写入策略明细Sheet"""
        base_cols = ["代码", "名称", "行业", "现价", "涨跌%"]
        tail_cols = ["PE", "PB", "ROE%", "净利润(亿)"]
        headers = base_cols + extra_cols + tail_cols + ["综合评分"]
        ws.append(headers)
        style_header(ws, color_hex)
        for r in rows:
            line = [r.get(c, "") for c in base_cols]
            line += [r.get(c, "") for c in extra_cols]
            line += [r.get(c, "") for c in tail_cols]
            line.append(scores.get(r["代码"], 0))
            ws.append(line)
        # 列宽
        for i, h in enumerate(headers, 1):
            ws.column_dimensions[chr(64 + i) if i <= 26 else 'A' + chr(64 + i - 26)].width = max(len(h) * 2.2, 10)

    # ── Sheet 1: 汇总 ──
    ws = wb.active
    ws.title = "汇总"
    ws.append(["编号", "策略名称", "类别", "命中数", "筛选条件"])
    style_header(ws, colors["summary"])
    for sr in all_results:
        ws.append([sr["id"], sr["name"], sr["category"], sr["count"], sr["desc"]])
    ws.append([])
    ws.append(["多策略命中排行 (命中≥2个策略)"])
    ws.merge_cells(start_row=ws.max_row, start_column=1, end_row=ws.max_row, end_column=7)
    ws.append(["代码", "名称", "命中数", "命中策略", "综合评分", "现价", "涨跌%"])
    multi_hits = [(code, hits) for code, hits in hit_map.items() if len(hits) >= 2]
    multi_hits.sort(key=lambda x: (-len(x[1]), -scores.get(x[0], 0)))
    for code, hits in multi_hits:
        ind = indicators.get(code, {})
        ws.append([
            code, name_map.get(code, ""),
            len(hits), ",".join(hits),
            scores.get(code, 0),
            ind.get("price", ""),
            ind.get("change_pct", ""),
        ])
    # 列宽
    for i, w in enumerate([8, 18, 10, 10, 35, 10, 12, 10], 1):
        ws.column_dimensions[chr(64 + i)].width = w
    ws.freeze_panes = "A2"

    # ── Sheet 2~14: 各策略明细 ──
    sheet_config = [
        ("A1-均线多头", "trend", ["MA5", "MA10", "MA20", "MA60", "MA5偏离%"]),
        ("A2-MACD金叉", "trend", ["DIF", "DEA", "MACD柱", "MA60"]),
        ("A3-布林突破", "trend", ["上轨", "中轨", "下轨", "布林位置%"]),
        ("B4-RSI超卖", "revert", ["RSI14"]),
        ("B5-布林下轨", "revert", ["下轨", "中轨", "布林位置%"]),
        ("B6-乖离超卖", "revert", ["BIAS20", "MA20"]),
        ("C7-放量突破", "vol", ["量比", "5日均量(万手)", "20日高点"]),
        ("C8-缩量回调", "vol", ["MA20", "缩量比", "MA20偏离%"]),
        ("D9-格雷厄姆", "fund", ["EPS", "BPS"]),
        ("D10-PEG成长", "fund", ["利润增速%", "PEG"]),
        ("D11-高质量", "fund", ["毛利率%"]),
        ("E12-动量质量", "factor", ["60日涨幅%", "排名"]),
        ("E13-低波高ROE", "factor", ["60日波动率%", "排名"]),
    ]

    for i, (sheet_name, color_key, extra_cols) in enumerate(sheet_config):
        ws2 = wb.create_sheet(title=sheet_name)
        write_sheet(ws2, all_results[i]["stocks"], extra_cols, colors[color_key])

    ensure_runtime_directories()
    wb.save(OUT_PATH)
    print(f"\nExcel已保存: {OUT_PATH} ({os.path.getsize(OUT_PATH) / 1024:.0f} KB)")
