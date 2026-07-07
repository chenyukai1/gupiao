# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目概述

A股多策略量化选股系统：本地 SQLite 存储全市场日K线 + 基本面数据，13个技术/基本面策略 + 个人策略(P系列)选股，vectorbt 回测，Flask Web 界面。Windows + Python 3.9，无测试框架、无 linter。代码注释、列名、控制台输出均为中文。

## 常用命令

```bash
python app.py                        # 启动 Web 界面 (http://localhost:5000)，start.bat 等效
python update_db.py                  # 日常数据更新 (K线+基本面)；--kline / --fund / --status 单项操作
python multi_strategy.py             # 13策略全市场扫描 → 多策略选股报告.xlsx
python backtest.py --start 2025-01-02 --end 2026-06-01   # 13策略回测 (vectorbt) → Excel + PNG
python personal_strategy_backtest.py # 个人P系列策略双周期回测
python td9_deep_filter.py            # 神奇九转 5层深度筛选 → Excel
```

依赖安装：`pip install -r requirements.txt`（vectorbt 需要 numba，导入失败时脚本会提示）。

## 数据库 (a_stock.db, ~1.9GB SQLite, WAL 模式)

**不要用 Read 工具读该文件**，用 `sqlite3` 查询。核心表：

- `kline_daily` — 日K线 (1000万+行, 2015至今, 前复权 adjustflag=2)
- `stock_info` / `stock_industry` — 名称、行业；ST 股通过名称含 "ST" 判定
- `fundamentals` — AKShare 业绩报表 (eps/roe/np_yoy/rev_yoy/ocfps 等, 按 pub_date 取最新季报)
- `precomputed_indicators`（由 multi_strategy 按 max_date 缓存指标，改指标计算逻辑后旧缓存不会自动失效）

**代码格式陷阱**：`kline_daily`/`stock_info` 的 code 带市场前缀 (`sh.600000`)，`fundamentals` 的 code 为纯数字 (`600000`)，转换用 `code_to_fund()`。TickFlow 格式为 `600000.SH`（转换见 tickflow_fetch.py）。

## 架构

三层结构，策略函数是贯穿三层的共享契约：

1. **数据层** — `update_db.py`（日常增量更新：baostock/TickFlow K线 + AKShare 基本面 + 新股补录）、`fetch_all_stocks.py`（全量初始化）、`tickflow_fetch.py`（TickFlow SDK 封装，批量拉K线）。

2. **策略层**
   - `techlib.py` — 纯 Python 技术指标库（RSI/MACD/BOLL/BIAS 等，单值版 + 序列版），无第三方依赖。
   - `multi_strategy.py` — 数据加载 (`load_kline_data`/`load_fundamentals`)、指标预计算 (`compute_all_indicators`，含 DB 缓存读写)、13个策略函数 `strategy_01_*` ~ `strategy_13_*`。
   - `strategy_factors.py` — 因子打分公共模块（`risk_penalty` 财务排雷、P4 打分 `p4_aggressive_breakdown`、行业限仓 `rank_with_industry_cap`），**实盘选股与回测共用，保证两边逻辑一致**——改打分逻辑只改这里。
   - `personal_strategy_backtest.py` — 个人 P 系列策略；其中 `personal_p4_balanced_three_factor` 被 app.py 作为 P4 策略上线。
   - `strategy_p5.py` — P5 组合策略（P4 选股 × 买点确认 × 卖点风控），参数集中在 `P5_PARAMS`；实盘扫描 `p5_scan` 与回测共用 `buy_trigger`/`sell_signal` 纯函数。2026-07 多起点验证（2024-2026 五起点，见 `p5_loss_analysis.py` 与 reports/小资金亏损归因与优化.txt）后默认 `skip_top_n=10`（排名前10为动量过热反转区，不买，p5_scan 标记✗；跳10>跳3>不跳，与排名分桶归因一致）；`rebalance_weeks` 调仓周期参数（None=自动：每周，持仓上限≤3时双周＝偶数 ISO 周的周五；引擎与影子盘同口径）。已否决的变体（等权指数择时、止损改-10%/-15%、预算容差1.5x、MA5偏离约束）勿再默认启用——多起点验证不通过或零效果。

3. **应用层**
   - `app.py` — Flask 单页应用后端。启动时后台线程 `screen_data()` 跑全部策略存入全局 `cache` dict；APScheduler 工作日 15:30 自动更新行情；`/api/update`、`/api/backtest` 均为后台线程 + 轮询状态接口的模式。前端在 `templates/index.html` + `static/app.js`（无构建步骤，原生 JS + TailwindCSS CDN）。
   - `backtest.py` — vectorbt 回测引擎（DataLoader → IndicatorEngine → BacktestEngine → MetricsCalculator → ReportGenerator）。A股约束：T+1 次日开盘执行、涨跌停不可成交、佣金万2.5 + 印花税万5 + 滑点千1、每周调仓、最多持仓10只。`backtest_legacy.py` 为弃用旧版。
   - `p5_backtest.py` — 逐日事件驱动回测引擎（vectorbt 周频引擎表达不了逐日止损）：持仓每日收盘查卖点、次日开盘执行，卖单遇跌停/停牌顺延，交易明细带卖出原因；内置 P4 基准与全市场等权基准对照；`--sweep` 参数扫描模式。成本含单笔最低佣金5元（`backtest.MIN_COMMISSION`，vectorbt 引擎按费率近似不含此项）；`max_positions<=3` 时单行业上限自动降为1。`p5_small_capital_test.py` 为小资金口径（如1.2万×3只）对比脚本。
   - `shadow_portfolio.py` — P5 影子盘（全自动模拟账户，状态在 `shadow_*` 表）。初始资金/最大持仓可配置：`p5_settings.json` 的 `shadow_capital`/`shadow_max_positions`（Web 持仓弹窗影子盘标题栏设置），初始资金在重置/回放后生效并锁进 `shadow_state.initial_capital`。

**策略函数契约**：`func(indicators, name_map, ind_map) -> [row_dict]`，row 用中文列名（"代码"/"名称"/"行业"/score 等，常量见 strategy_factors.py 顶部）。**新增策略需同时改三处**：`multi_strategy.py`（函数 + main 里的 STRATEGIES）、`app.py` 的 STRATEGIES 列表、`backtest.py` 的 STRATEGIES 列表。

**指标 dict 契约**：`compute_all_indicators` 产出 `{code: {price, ma5..ma60, rsi, macd, boll, momentum_60d, vol_today, vol_ma5, pe, pb, roe, gm, ni, np_yoy, rev_yoy, ocfps, ...}}`，基本面字段可能为 None，取值统一走 `sf.safe_num()`。

## 注意事项

- 回测防前视：基本面按 `pub_date`（披露日）对齐，不能用报告期；调仓为信号日选股、次日开盘执行。
- 换手率来源：历史行来自 baostock 的 `turn`；TickFlow 更新的行由 `tickflow_fetch.load_float_shares()` 反推的流通盘现算（TickFlow 不返回换手率）。`python update_db.py --turnover` 可用 baostock 精确回填缺口。
- 目录约定：生成的报告统一写入 `reports/`（gitignore）；弃用脚本在 `legacy/`；神奇九转 (TD9) 独立工具链在 `td9/`（不依赖 multi_strategy 体系）。
- 持仓功能：`my_positions` 表（app.py 自动建表），`/api/positions` + `/api/action_plan` 提供卖点监控与操作单，卖点规则复用 `strategy_p5.sell_signal`。
- `.bat` 文件为 GBK 编码（bash 下查看会乱码），Python 源码为 UTF-8。
