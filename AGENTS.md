# AGENTS.md

This file provides guidance to Codex (Codex.ai/code) when working with code in this repository.

## 项目概述

A股多策略量化选股系统：本地 SQLite 存储全市场日K线 + 基本面数据，13个技术/基本面策略 + 个人策略(P系列)选股，vectorbt 回测，Flask Web 界面。Windows + Python 3.9，使用内置 unittest、架构边界测试和可选 Ruff。代码注释、列名、控制台输出均为中文。

## 常用命令

运行脚本使用全局 Python 3.9：`C:\Users\cyk\AppData\Local\Programs\Python\Python39\python.exe`（`where python` 应优先解析到该路径）。不要使用临时嵌入式 Python 或项目内临时依赖目录。PowerShell 跑 TickFlow 相关脚本前设置 `$env:PYTHONIOENCODING='utf-8'; $env:PYTHONUTF8='1'`，避免免费服务横幅在 GBK 控制台编码失败。

```bash
python -m ashare_quant web                        # 启动 Web 界面 (http://localhost:5000)，start.bat 等效
python -m ashare_quant update-db                  # 日常数据更新 (K线+基本面)；--kline / --fund / --status 单项操作
python -m ashare_quant update-etf --full --source sina --limit 50   # ETF列表+历史日线小批验证；全量去掉 --limit
python -m ashare_quant screen                     # 13策略全市场扫描 → 多策略选股报告.xlsx
python -m ashare_quant backtest --start 2025-01-02 --end 2026-06-01   # 13策略回测 (vectorbt) → Excel + PNG
python -m ashare_quant personal-backtest          # 个人P系列策略双周期回测
python td9/td9_deep_filter.py        # 神奇九转 5层深度筛选 → Excel
python -m ashare_quant etf-backtest --start 2024-01-02              # ETF轮动研究回测 (优先 etf_daily, 无数据回退指数代理)
python -m ashare_quant sector-backtest --start 2025-01-02           # 板块轮动研究回测: 上榜确认→小仓跟→退潮走
python -m ashare_quant sector-backtest --signal                     # 最新一周主题热度雷达 + 买卖信号
powershell -ExecutionPolicy Bypass -File scripts/check.ps1  # 编译 + 全部测试 + CLI 冒烟
```

推荐安装：`python -m pip install -e .`；只装依赖可用 `pip install -r requirements.txt`（vectorbt 需要 numba，导入失败时脚本会提示）。统一入口为 `python -m ashare_quant --help`，根目录不得新增 Python 模块。

## 数据库 (a_stock.db, ~1.9GB SQLite, WAL 模式)

**不要用 Read 工具读该文件**，用 `sqlite3` 查询。核心表：

- `kline_daily` — 日K线 (1000万+行, 2015至今, 前复权 adjustflag=2)
- `stock_info` / `stock_industry` — 名称、行业；ST 股通过名称含 "ST" 判定
- `fundamentals` — AKShare 业绩报表 (eps/roe/np_yoy/rev_yoy/ocfps 等, 按 pub_date 取最新季报)
- `indicators_daily`（由 Web 扫描/经典扫描按 max_date 缓存指标，改指标字段后需触发重算）

**代码格式陷阱**：`kline_daily`/`stock_info` 的 code 带市场前缀 (`sh.600000`)，`fundamentals` 的 code 为纯数字 (`600000`)，转换用 `core/codes.py:code_to_fund()`。TickFlow 格式为 `600000.SH`（转换见 `data/tickflow.py`）。

## 架构

项目采用 `src/ashare_quant/` 模块化单体。正式实现只放在包内，根目录不得放置 `.py` 文件。依赖方向由 `tests/test_architecture_boundaries.py` 约束：

- `config/` — 集中路径与 JSON 设置；数据库、报告、P5 和 AI 配置支持 `ASHARE_QUANT_*` 环境变量覆盖。
- `core/` — 纯技术指标与交易规则，不依赖数据库、策略、回测或 Web。
- `data/` — SQLite 仓储、TickFlow/AKShare 数据源与更新任务，不反向依赖策略或应用层。
- `strategies/` — 指标快照、经典/P系列/ETF/题材/板块纯规则。
- `backtesting/` / `portfolios/` — 回测与 **唯一** P5 影子盘，共用策略层规则。
- `research/` — 参数实验；生产代码禁止导入研究模块。
- `reporting/` — Excel/文本输出；`web/` — Flask 应用工厂、5 个蓝图、4 个后台服务和前端资源；`cli/` — 命令编排。

详细边界见 `docs/architecture/overview.md` 和 `docs/development.md`。策略函数是贯穿各层的共享契约：

1. **数据层** — `src/ashare_quant/data/update_db.py`（日常增量更新）、`data/fetch_all_stocks.py`（全量初始化）、`data/tickflow.py`（TickFlow SDK 封装）和 `data/market.py`（行情/基本面/指标缓存仓储）。

2. **策略层**
   - `core/indicators.py` — 纯 Python 技术指标库（RSI/MACD/BOLL/BIAS 等）。
   - `strategies/classic_rules.py` — 13 个经典策略纯规则；数据加载在 `data/market.py`，指标快照在 `strategies/indicator_snapshot.py`，Excel 在 `reporting/classic_excel.py`。
   - `strategies/factors.py` — 因子打分公共模块（`risk_penalty` 财务排雷、P4 打分 `p4_aggressive_breakdown`、行业限仓 `rank_with_industry_cap`），**实盘选股与回测共用，保证两边逻辑一致**——改打分逻辑只改这里。
   - `strategies/personal.py` — P1-P4 纯策略；回测位于 `backtesting/personal.py`。
   - `strategies/p5.py` — P5 组合策略（P4 选股 × 买点确认 × 卖点风控），参数集中在 `P5_PARAMS`；实盘扫描、回测和影子盘共用 `buy_trigger`/`sell_signal`。2026-07 五起点验证后：默认 `skip_top_n=10`、`trail_arm_pct=10` + `trail_stop_pct=-12`、买点 `buy_max_3d_chg_pct=15` + `buy_max_5d_chg_pct=25`。影子盘当前收益优先配置在 `p5_settings.json`：2万本金、`shadow_max_positions=4`、`position_fraction=1.0`、`market_exit=true`、`market_ma_window=60`、`rebalance_mode=adaptive` 且 6 周锚定；72 组月度目标扫描及五起点复核见 `research/p5_monthly_optimize.py` / `reports/P5月收益10目标优化_20260710.txt`，五起点最差收益 +15.24%、最差最大回撤 -14.70%、平均收益 +52.42%。完整窗口 2024-01~2026-07 总收益 +109.13%、最大回撤 -14.40%、月均 +2.69%，但仅 4/31 个月达到 +10%、最低月 -9.85%，不能宣称“每月保证10%”。旧风险优先配置 `position_fraction=0.55` + `market_ma_window=30` 的五起点平均收益 +10.00%、最差收益 +6.89%、最差回撤 -9.54%。空仓提前重入默认关闭（`adaptive_empty_rebalance=false`），因为2/4/5周提前重评验证会增加交易并显著降低收益。已否决：等权指数择时、止损改-10%/-15%、预算容差1.5x、MA5偏离、skip15、破位改-5、overheat阈值提前到40、近3日单日涨幅9.5过滤、5周/8周调仓、自由滚动式自适应调仓；7周调仓均值更高但交易更多且回撤破 -20%、最差起点仅 +0.08%，不符合“模拟盘少交易+稳回撤”目标。

3. **应用层**
   - `web/app.py` — 无启动副作用的 Flask 应用工厂；路由按扫描、持仓、影子盘、运维和回测拆为蓝图，后台工作位于 `web/services/`，共享状态集中在 `web/state.py`。前端在 `web/templates/` + `web/static/`。
   - `backtesting/classic.py` — vectorbt 回测引擎（DataLoader → IndicatorEngine → BacktestEngine → MetricsCalculator → ReportGenerator）。A股约束：T+1 次日开盘执行、涨跌停不可成交、佣金万2.5 + 印花税万5 + 滑点千1、每周调仓、最多持仓10只。
   - `backtesting/p5.py` — 逐日事件驱动回测引擎（vectorbt 周频引擎表达不了逐日止损）：持仓每日收盘查卖点、次日开盘执行，卖单遇跌停/停牌顺延，交易明细带卖出原因；内置 P4 基准与全市场等权基准对照；`--sweep` 参数扫描模式。成本含单笔最低佣金5元（`classic.MIN_COMMISSION`，vectorbt 引擎按费率近似不含此项）；`max_positions<=3` 时单行业上限自动降为1。`research/p5_small_capital_test.py` 为小资金口径对比脚本。
   - `portfolios/p5_shadow.py` — **唯一** 影子盘（P5 全自动模拟账户，状态在 `shadow_*` 表）。初始资金/最大持仓可配置：`p5_settings.json` 的 `shadow_capital`/`shadow_max_positions`（Web 持仓弹窗影子盘标题栏设置），初始资金在重置/回放后生效并锁进 `shadow_state.initial_capital`。已移除 ETF / 板块独立影子账户；相关策略仅保留研究回测 CLI。
   - `strategies/sector_rotation.py` / `backtesting/sector_rotation.py` — 板块轮动研究（主题 ETF 周频热度）；`sector-backtest` / `--signal` 做回测与雷达，不写入影子盘。半导体代表默认 `159813`。
   - `data/update_etf_db.py` / `strategies/etf_price_action.py` / `strategies/etf.py` / `backtesting/etf.py` — ETF 轮动研究链路。数据更新写入 `etf_info`/`etf_daily`；日常增量默认东方财富日期区间（`update-etf`，勿默认 `--source sina`）。策略优先真实 ETF 日线并修正份额折算断点；流动性按信号日前 20 日均额判断。

**策略函数契约**：`func(indicators, name_map, ind_map) -> [row_dict]`，row 用中文列名（"代码"/"名称"/"行业"/score 等，常量见 `strategies/factors.py`）。**新增策略需同时更新**：策略模块、`web/services/screening.py` 注册表、相应回测注册表和单元测试。

**指标 dict 契约**：`compute_all_indicators` 产出 `{code: {price, ma5..ma60, rsi, macd, boll, momentum_60d, vol_today, vol_ma5, pe, pb, roe, gm, ni, np_yoy, rev_yoy, ocfps, ...}}`，基本面字段可能为 None，取值统一走 `sf.safe_num()`。

## 注意事项

- 回测防前视：基本面按 `pub_date`（披露日）对齐，不能用报告期；调仓为信号日选股、次日开盘执行。
- 换手率来源：历史行来自 baostock 的 `turn`；TickFlow 更新的行由 `data.tickflow.load_float_shares()` 反推的流通盘现算（TickFlow 不返回换手率）。`python -m ashare_quant update-db --turnover` 可用 baostock 精确回填缺口。
- 目录约定：生成的报告统一写入 `reports/`（gitignore）；神奇九转 (TD9) 独立工具链在 `td9/`（不依赖经典策略体系）。
- 持仓功能：`my_positions` 表由 Web 启动时自动创建，`/api/positions` + `/api/action_plan` 提供卖点监控与操作单，卖点规则复用 `strategies.p5.sell_signal`。
- `.bat`、Python 与 Markdown 文件统一使用 UTF-8；批处理正文保持 ASCII，避免 Windows 代码页问题。
