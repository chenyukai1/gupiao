# A股量化数据项目

全A股日K线 + 基本面数据的本地化存储与量化筛选工具，基于 SQLite 数据库和 Python 脚本。

## 数据库

**`a_stock.db`** (~1.9 GB, SQLite, WAL 模式)

| 表名 | 行数 | 说明 |
|------|------|------|
| `kline_daily` | 1089.6万 | 日K线 (open/close/high/low/volume/amount/turnover/pct_change)，5207只，2015-01-05 ~ 2026-06-18 |
| `stock_info` | 5,207 | 股票标识 (code/name)，code 格式: `sh.600000` / `sz.000001` |
| `stock_industry` | 5,529 | 行业分类 (baostock 证监会行业) |
| `fundamentals` | 34.4万 | 财务数据 (AKShare 业绩报表)，11764只 × 45个报告期，字段: eps/revenue/revenue_yoy/net_profit/net_profit_yoy/bps/roe/ocfps/gross_margin |
| `profit_data` | 2,393 | baostock 利润表 (部分数据，已弃用) |
| `balance_data` | 0 | baostock 资产负债表 (未使用) |
| `growth_data` | 0 | baostock 成长能力 (未使用) |

> **注意**: `kline_daily` / `stock_info` / `stock_industry` 的 code 带市场前缀 (`sh.600000`)，`fundamentals` 的 code 为纯数字 (`600000`)。

## 脚本

### 数据采集

| 脚本 | 功能 | 数据源 |
|------|------|--------|
| `update_db.py` | **日常更新** (K线增量 + 基本面 + 新股 + 清理) ★ | baostock + AKShare |
| `fetch_all_stocks.py` | 全量K线数据初始化 (5207只) | baostock |
| `fill_missing.py` | 增量补全缺失K线 (自动检测缺口) | baostock |
| `fetch_fundamentals_ak.py` | 批量财务数据采集 (48个报告期) | AKShare `stock_yjbb_em` |
| `fetch_fundamentals.py` | ~~baostock 基本面采集~~ (速度太慢，已弃用) | baostock |

### 神奇九转 (TD Sequential) 筛选

| 脚本 | 功能 | 输出 |
|------|------|------|
| `screen_td9.py` | 单日九转扫描 + 基本面过滤 | 控制台 |
| `td9_compare.py` | 双日对比，找反转候选 (信号消失的股票) | Excel |
| `td9_dist.py` | 连续下跌计数分布统计 | 控制台 |
| `td9_deep_filter.py` | **5层深度筛选** (量价→动量→均线→估值→形态) + 综合评分 | Excel |
| `export_td9_excel.py` | 基础扫描结果导出 | Excel |
| `check_645.py` | 个股K线调试工具 (临时) | 控制台 |

### 5层筛选逻辑

```
443只反转候选 → L1 放量反弹(量比≥1.3) → 200只
                → L2 超卖/背离(RSI<40 或 MACD底背离) → 143只
                → L3 站上MA5 → 141只
                → L4 估值成长(PE<50 且 增速>0) → 77只
                → L5 确认信号(金叉/大阳/缺口) → 70只精选
```

**综合评分** (满分100): 量价25 + 动量25 + 均线15 + 基本面25 + 形态10

### Web 可视化界面

| 脚本 | 功能 | 技术栈 |
|------|------|--------|
| `app.py` | **交互式选股平台** (13策略 + 交叉分析 + 详情) ★ | Flask + TailwindCSS |

```bash
python app.py
# 浏览器打开: http://localhost:5000
```

功能:
- **策略浏览** — 左侧按类别 (趋势/回归/量价/基本面/多因子) 分组展示 13 个策略
- **单策略查看** — 点击策略查看选股结果，支持表头排序、代码/名称/行业筛选
- **多策略交叉分析** — 一键查看 ≥2/≥3/≥4 策略同时命中的股票，含命中数、综合评分
- **股票详情弹窗** — 点击任意行查看完整技术指标 (MA/RSI/MACD/布林带) + 基本面 (PE/ROE/毛利率) + 命中策略标签
- **更新行情** — 点击按钮在线更新K线数据 (baostock 增量拉取 + 新股补录 + 实时进度条，更新完自动重扫策略)
- **导出 Excel** — 一键下载完整 14 Sheet 多策略选股报告
- **全局搜索** — 搜索任意股票，查看命中策略数和综合评分

### 多策略选股系统 (13策略)

| 脚本 | 功能 | 输出 |
|------|------|------|
| `techlib.py` | 公共技术指标库 (12个函数) | 被其他脚本 import |
| `multi_strategy.py` | **13策略全市场扫描** ★ | Excel (14个Sheet) |

**策略清单:**

| # | 名称 | 类别 | 核心条件 |
|---|------|------|----------|
| 1 | 均线多头排列 | 趋势 | MA5>MA10>MA20>MA60, 价格>MA5 |
| 2 | MACD金叉趋势 | 趋势 | DIF上穿DEA + 价格>MA60 |
| 3 | 布林带突破中轨 | 趋势 | 前日close<前日中轨, 当日close>当日中轨 |
| 4 | RSI超卖反弹 | 回归 | RSI(14)<30 + 收阳线 |
| 5 | 布林下轨反弹 | 回归 | low<=下轨, close>下轨, 收阳 |
| 6 | 乖离率超卖 | 回归 | BIAS(20)<-10% |
| 7 | 放量突破 | 量价 | 量>5日均量×2 + 创20日新高 |
| 8 | 缩量回调 | 量价 | 回踩MA20(±2%) + 缩量比<0.6 |
| 9 | 格雷厄姆价值 | 基本面 | PE<15, PB<1.5, 净利润>0 |
| 10 | PEG成长 | 基本面 | PEG<1, PE<50, 利润正增长 |
| 11 | 高质量 | 基本面 | ROE>15%, 毛利率>30%, 盈利 |
| 12 | 动量+质量 | 多因子 | 60日涨幅Top50 + ROE>10% |
| 13 | 低波动+高ROE | 多因子 | 60日波动率最低Top50 + ROE>10% |

## 输出报告

| 文件 | 说明 |
|------|------|
| `神奇九转筛选结果.xlsx` | 基础扫描: 分布汇总 + 买入/卖出信号明细 + 精选推荐 |
| `神奇九转_611vs612对比.xlsx` | 双日对比: 反转候选 + 6/11全量 + 6/12全量 |
| `神奇九转_精选反转.xlsx` | 5层深度筛选: 精选/L4/L3/L2/L1/全部候选 + 筛选漏斗 |
| `多策略选股报告.xlsx` | **13策略全市场扫描: 汇总 + 13个策略明细Sheet** ★ |

## 技术栈

- **Python 3.9** (Windows)
- **SQLite** (WAL 模式, timeout=10s)
- **AKShare** — 批量财务数据 (`stock_yjbb_em`)
- **baostock** — K线数据 + 行业分类
- **Flask** — Web 可视化界面
- **openpyxl** — Excel 报告生成

## 环境安装

### 新电脑快速安装

1. **安装 Python 3.9+** — [下载 Python](https://www.python.org/downloads/) (安装时勾选 **Add Python to PATH**)
2. **双击运行** `setup.bat` — 自动安装所有依赖并验证

或手动安装:

```bash
pip install -r requirements.txt
```

### 依赖清单

| 包 | 版本 | 用途 |
|----|------|------|
| `baostock` | ≥0.8.8 | K线数据 (TCP协议, 免注册, 抗限流) |
| `akshare` | ≥1.10.0 | 基本面数据 (东方财富业绩报表) |
| `openpyxl` | ≥3.1.0 | Excel 报告生成 |
| `tqdm` | ≥4.65.0 | 进度条 |
| `flask` | ≥2.2.0 | Web 可视化界面 |

> SQLite 随 Python 内置，无需额外安装。

### 数据库迁移

新电脑需要拷贝 `a_stock.db` (1.9GB)，或从头初始化:

```bash
python fetch_all_stocks.py          # K线数据 (~2小时)
python fetch_fundamentals_ak.py     # 基本面 (~10分钟)
```

## 快速使用

```bash
# 启动 Web 可视化选股界面 (推荐)
python app.py    # 浏览器打开 http://localhost:5000
# 界面内可直接点击 "更新行情" 按钮拉取最新K线

# 日常更新 (命令行: K线 + 基本面)
python update_db.py

# 仅更新K线
python update_db.py --kline

# 仅更新基本面
python update_db.py --fund

# 查看数据库状态
python update_db.py --status

# 神奇九转全市场扫描
python td9_deep_filter.py

# 多策略选股 (13策略, 生成Excel)
python multi_strategy.py
```

## Skill

已配置 Qoder Skill `td9-screening`，支持自然语言触发：

> "帮我做神奇九转筛选" / "找超跌反弹股票"

Skill 定义: `.qoder/skills/td9-screening/SKILL.md`

## 目录结构

```
d:\gupiao\
├── a_stock.db                      # SQLite 数据库 (1.9GB)
│
├── setup.bat                       # ★ 一键安装脚本 (新电脑)
├── requirements.txt                # Python 依赖清单
│
├── update_db.py                    # 日常更新 (K线+基本面+新股+清理)
├── fetch_all_stocks.py             # K线全量采集 (首次使用)
├── fill_missing.py                 # K线增量补全
├── fetch_fundamentals_ak.py        # 基本面数据采集 (AKShare)
├── fetch_fundamentals.py           # (已弃用, baostock 版)
│
├── app.py                          # ★ Web 可视化选股平台 (Flask)
├── templates/
│   └── index.html                  #   Web UI 主页
├── static/
│   ├── style.css                   #   样式
│   └── app.js                      #   前端交互逻辑
│
├── techlib.py                      # 公共技术指标库 (12个函数)
├── multi_strategy.py               # ★ 13策略全市场扫描
│
├── screen_td9.py                   # 九转单日扫描
├── td9_compare.py                  # 九转双日对比
├── td9_dist.py                     # 九转计数分布
├── td9_deep_filter.py              # 九转5层深度筛选 ★
├── export_td9_excel.py             # 基础导出
├── check_645.py                    # 个股调试
│
├── 神奇九转筛选结果.xlsx            # 基础报告
├── 神奇九转_611vs612对比.xlsx       # 对比报告
├── 神奇九转_精选反转.xlsx            # 精选报告 ★
├── 多策略选股报告.xlsx               # 13策略报告 ★
│
└── .qoder/
    └── skills/
        └── td9-screening/
            └── SKILL.md            # Skill 定义
```
