# A股多策略量化选股系统

全A股日K线 + 基本面数据本地化（SQLite），15 个选股策略 + 买卖点风控，双回测引擎验证，Flask Web 界面操作。

## 快速开始

```bash
pip install -r requirements.txt   # 或双击 setup.bat
python app.py                     # 打开 http://localhost:5000 (或双击 start.bat)
```

新电脑需拷贝 `a_stock.db`（~1.9GB），或 `python fetch_all_stocks.py` 全量初始化（约2小时）。

## 目录结构

```
d:\gupiao\
├── a_stock.db                    # SQLite 数据库 (K线2015至今 + 基本面 + 行业)
│
├── app.py                        # ★ Web 界面 (选股/持仓/回测/更新)
├── templates/ static/            #   前端 (原生JS + TailwindCSS)
│
├── update_db.py                  # ★ 日常更新 (--kline/--fund/--turnover/--status)
├── fetch_all_stocks.py           #   K线全量初始化 (首次)
├── fetch_fundamentals_ak.py      #   基本面批量采集 (AKShare)
├── tickflow_fetch.py             #   TickFlow K线接口封装 (含换手率推算)
│
├── techlib.py                    # 技术指标库 (纯Python)
├── multi_strategy.py             # ★ 13经典策略 + 指标预计算
├── strategy_factors.py           # 因子打分公共模块 (实盘/回测共用)
├── personal_strategy_backtest.py # P系列个人策略 (P4在用)
├── strategy_p5.py                # ★ P5组合策略 (选股×买点×卖点)
├── shadow_portfolio.py           # ★ P5影子盘 (自动模拟+健康度自检)
│
├── backtest.py                   # 回测引擎A: vectorbt 周频 (13策略对比)
├── p5_backtest.py                # ★ 回测引擎B: 逐日事件驱动 (买卖点, --sweep调参)
│
├── reports/                      # 生成的报告 (Excel/PNG, 不入库)
├── td9/                          # 神奇九转独立工具链
└── legacy/                       # 弃用脚本存档
```

## 策略体系 (15个)

| 类别 | 策略 |
|------|------|
| A-趋势 | #1均线多头 #2MACD金叉 #3布林突破 |
| B-回归 | #4RSI超卖 #5布林下轨 #6乖离超卖 |
| C-量价 | #7放量突破 #8缩量回调 |
| D-基本面 | #9格雷厄姆 #10PEG成长 #11高质量 |
| E-多因子 | #12动量质量 #13低波高ROE |
| F-个人 | **P4** 进攻成长动量 (多因子打分) / **P5** 组合动量 (带买卖点) ★ |

**P5 组合策略** = P4选股 × 买点确认 × 卖点风控 × 大盘择时：

- 买点：站上MA20 + 当日涨幅<9%（不追板）→ 次日开盘买入
- 卖点：止损-12% / 浮盈15%后高点回撤15%止盈 / 周调仓跌出前30名
- 大盘择时：沪深300 < MA60 时暂停开新仓（2019-2024验证：把2022年-53%救成-6%，六年累计 -32% → +49%）
- 近期回测（逐日引擎，含T+1/涨跌停/交易成本）：2026年至今 **+36.3%**（回撤-14.6%，夏普1.86），同期P4基准+19.3%、全市场等权+2.0%
- ⚠️ 风格风险：2023年小微盘题材行情下亏 ~22%，动量策略会有失效期（健康度自检负责预警）

## 自我迭代机制

- **影子盘**（`shadow_portfolio.py`）— 系统每天自动按 P5 信号维护虚拟账户，积累前向样本外记录
- **健康度自检** — 影子盘回撤/近20日表现超阈值自动预警"策略可能衰减"
- **月度参数再校准** — 每月首个周六自动跑 `p5_backtest.py --recalibrate`（训练/验证分割），报告落 `reports/`，只提示不自动改参数

## Web 界面功能

- **策略浏览** — 15策略分类展示，P5 显示每只候选的买点状态/止损参考
- **💼 我的持仓** — 录入买入价后自动监控卖点（止损/跟踪止盈/出名单），生成**今日操作单**（卖出提示+买入候选+大盘择时提示）；底部为 **P5 影子盘**（全自动模拟+健康度）
- **多策略交叉** — ≥2/≥3/≥4 策略同时命中
- **个股详情** — 交互式K线图 + 全部指标 + 命中策略
- **在线回测 / 导出Excel / 一键更新行情**（TickFlow，全市场约1-3分钟，工作日15:30自动）

## 回测

```bash
python p5_backtest.py             # P5 双周期回测 (含大盘择时变体), 报告在 reports/
python p5_backtest.py --sweep     # 卖点参数扫描
python p5_backtest.py --recalibrate  # 参数再校准 (训练/验证分割, 出报告)
python backtest.py --start 2025-01-02 --end 2026-06-01   # 13策略周频对比
python update_db.py --index       # 更新指数K线 (择时用)
```

规则：T+1次日开盘执行、开盘涨停不买/跌停不卖(顺延)、佣金万2.5+印花税万5+滑点千1、基本面按披露日对齐防前视。

## 数据说明

| 表 | 内容 |
|----|------|
| `kline_daily` | 日K线 2015至今，前复权，含换手率（TickFlow行由流通盘推算） |
| `fundamentals` | 季报 eps/ROE/增速/现金流，带披露日 |
| `stock_info` / `stock_industry` | 名称、证监会行业 |
| `index_daily` | 指数K线（沪深300/上证/创业板指，大盘择时用） |
| `my_positions` | 我的持仓（Web录入） |
| `shadow_*` | 影子盘状态/持仓/交易/净值 |
| `indicators_daily` | 最新交易日指标缓存 |

> code 格式：K线表带前缀 `sh.600000`，fundamentals 为纯数字 `600000`。
