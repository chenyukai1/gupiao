# A股多策略量化选股系统

本项目是一个面向 A 股日线场景的本地化量化选股系统：把全市场日 K 线、基本面、行业数据落到 SQLite，本地跑多策略选股、回测、影子盘和持仓监控，并通过 Flask Web 界面统一操作。

核心定位不是高频交易，也不是分钟级实盘撮合，而是服务于收盘后复盘、次日计划、策略验证和持续迭代。

日常操作可直接查看 [操作使用说明](docs/user-guide.md)，参与开发请查看 [开发与维护指南](docs/development.md)。

## 项目特点

- 本地数据库：`a_stock.db` 保存全市场日 K 线、基本面、行业、指数等数据
- 15 套策略：13 个经典策略 + P4 多因子成长动量 + P5 买卖点风控组合策略
- 双回测引擎：
  - `ashare_quant backtest`：13 策略周频对比，基于 vectorbt
  - `ashare_quant p5-backtest`：P5 逐日事件驱动回测，支持买卖点和调参
- Web 界面：选股浏览、个股详情、交叉筛选、回测、持仓管理、影子盘
- 自我迭代：P5 影子盘自动运行，支持健康度监控和月度参数再校准

## 适用场景

- 需要一个本地可控、可复盘的 A 股日线研究环境
- 想同时看经典技术策略和个人组合策略
- 想把“选股逻辑 + 买点 + 卖点 + 回测 + 样本外跟踪”串起来
- 想通过影子盘先验证策略，而不是直接上实盘

## 运行环境

- Windows
- Python 3.9
- SQLite 本地数据库
- 前端无构建步骤，资源随 `ashare_quant.web` 包一起运行

推荐以可编辑方式安装，之后可直接使用统一命令：

```bash
python -m pip install -e .
python -m ashare_quant --help
```

只安装运行依赖也可以继续使用 `python -m pip install -r requirements.txt`。

## 快速开始

### 1. 准备数据

新电脑有两种方式：

1. 直接拷贝现成的 `a_stock.db` 到项目根目录
2. 没有数据库时，全量初始化：

```bash
python -m ashare_quant fetch-all
```

全量初始化时间较长，通常要 1-2 小时。

### 2. 启动 Web 界面

```bash
python -m ashare_quant web
```

打开：

```text
http://localhost:5000
```

### 3. 日常更新数据

```bash
python -m ashare_quant update-db
```

默认会更新日 K 线和基本面。工作日 15:10 也会由应用自动更新一次。

## 配置与密钥

这部分建议先看清楚：本项目的核心功能并不依赖密钥，只有少数增强能力需要额外配置。

### 哪些是必须的

基础使用所需的前提只有两个：

- Python 依赖安装完成
- 项目根目录存在可用的 `a_stock.db`

也就是说，正常的日 K 更新、选股、回测、影子盘、Web 界面，默认都可以直接跑。

### 哪些是可选配置

| 用途 | 文件 | 是否必须 | 说明 |
|---|---|---:|---|
| Web 登录账号 | `auth_config.json` | 建议 | 保护 Web 界面；未配置时默认 `admin` / `admin123` |
| AI 新闻分析 | `ai_config.json` | 否 | 给新闻分析功能接入 OpenAI 兼容模型 |
| P5 / 影子盘运行参数 | `p5_settings.json` | 否 | 配置板块排除、影子盘初始资金、最大持仓数 |

### Web 登录

访问 Web 会先进入登录页。配置方式二选一：

1. 复制 `auth_config.example.json` 为 `auth_config.json`，修改 `username` / `password`
2. 环境变量：`ASHARE_QUANT_AUTH_USER`、`ASHARE_QUANT_AUTH_PASSWORD`

也可用 `password_hash`（Werkzeug）代替明文密码。临时关闭登录：`ASHARE_QUANT_AUTH_DISABLED=1`。

### AI 密钥填写位置

AI 配置文件在项目根目录：

- 模板：`ai_config.example.json`
- 实际填写：`ai_config.json`

先复制模板：

```bash
copy ai_config.example.json ai_config.json
```

然后填写这 3 个字段：

- `api_key`：你的模型 API Key
- `base_url`：服务商的 OpenAI 兼容接口地址
- `model`：具体模型名

示例：

```json
{
  "api_key": "YOUR_API_KEY_HERE",
  "base_url": "https://api.deepseek.com/v1",
  "model": "deepseek-chat"
}
```

说明：

- 支持 OpenAI 兼容接口，DeepSeek / Kimi / 通义 / GLM 等都可以
- 如果不配置 `ai_config.json`，新闻功能仍然能用，只是会自动退回关键词规则分析，不做大模型深度判断

### P5 设置文件在哪里

P5 和影子盘的运行参数在项目根目录：

```text
p5_settings.json
```

这不是密钥文件，而是普通运行配置。当前支持的常见字段包括：

- `exclude_chinext`：是否排除创业板
- `exclude_star`：是否排除科创板
- `shadow_capital`：影子盘初始资金
- `shadow_max_positions`：影子盘最大持仓数

其中 `shadow_capital` / `shadow_max_positions` 也可以在 Web 界面里调整。

### TickFlow 是否需要密钥

当前默认的日 K 更新使用 `TickFlow.free()` 免费服务：

- 无需注册
- 无需 API Key
- 适合收盘后日线更新

项目不读取 `tickflow_key.txt`；旧文件可在确认不再用于其他程序后删除。

## 日常使用流程

一个比较顺手的日常流程如下。

### 1. 收盘后更新行情

```bash
python -m ashare_quant update-db
```

可选子命令：

```bash
python -m ashare_quant update-db --kline
python -m ashare_quant update-db --fund
python -m ashare_quant update-db --turnover
python -m ashare_quant update-db --status
python -m ashare_quant update-db --index
```

### 2. 打开 Web 界面看策略结果

```bash
python -m ashare_quant web
```

进入页面后，可以重点看这些模块：

- 策略列表：看 15 套策略当日命中结果
- `#P5`：看组合策略候选、买点状态、风控信息
- 多策略交叉：找同时被多套策略命中的股票
- 个股详情：看 K 线、指标和命中原因

### 3. 用持仓和操作单做次日计划

Web 里的“我的持仓”会结合 P5 卖点规则，给出：

- 止损/止盈/出名单提醒
- 今日操作单
- 可关注的新增买入候选

### 4. 用影子盘做样本外跟踪

影子盘会自动模拟 P5 账户，适合做三件事：

- 跟踪当前策略是否还有效
- 看回撤和近期收益是否恶化
- 调整资金规模、持仓数后观察真实运行差异

### 5. 需要时再跑回测

当你改了参数、过滤条件或买卖点规则后，再跑回测确认：

```bash
python -m ashare_quant p5-backtest
python -m ashare_quant p5-backtest --sweep
python -m ashare_quant p5-backtest --recalibrate
python -m ashare_quant backtest --start 2025-01-02 --end 2026-06-01
python -m ashare_quant update-etf --full --source sina --limit 50
python -m ashare_quant etf-backtest --start 2024-01-02
python -m ashare_quant etf-backtest --start 2024-01-02 --pa-filter direction
```

系统只维护 **P5 一套影子盘**；ETF / 板块策略保留研究回测 CLI，不再单独建影子账户。ETF 默认策略使用真实 ETF 日线和信号日之前 20 日流动性，候选至少有 120 个交易日历史。排名采用 MA70 趋势、60/20 日动量和波动惩罚；沪深300ETF 未站上 MA120 时空仓。默认投入 90% 资金并保留 10% 现金。`strategies/etf_price_action.py` 提供可选 PA 分析节点；历史验证中 PA 硬过滤未改善收益回撤比，默认关闭。

## 常用命令

项目统一使用 `python -m ashare_quant <command>`；先运行 `python -m pip install -e .`，或直接双击 `setup.bat` 完成安装。

```bash
python -m ashare_quant web
python -m ashare_quant update-db
python -m ashare_quant update-db --status
python -m ashare_quant fetch-all
python -m ashare_quant screen
python -m ashare_quant backtest --start 2025-01-02 --end 2026-06-01
python -m ashare_quant personal-backtest
python -m ashare_quant p5-backtest --sweep
python -m ashare_quant update-etf --limit 50
python -m ashare_quant etf-backtest --start 2024-01-02
python -m ashare_quant sector-backtest --start 2025-01-02
python -m ashare_quant momentum-backtest
python -m ashare_quant theme-backtest
python -m ashare_quant p5-monthly-optimize
python td9/td9_deep_filter.py
```

## 目录结构

```text
d:\gupiao\
├── pyproject.toml                # 包、CLI 与质量工具配置
├── src/ashare_quant/             # 唯一正式实现
│   ├── config/                   # 路径与用户配置
│   ├── core/                     # 技术指标和交易基础规则
│   ├── data/                     # SQLite、行情源和数据更新
│   ├── strategies/               # 经典/P系列/ETF/板块策略
│   ├── backtesting/              # 各类回测引擎
│   ├── portfolios/               # P5 影子盘（唯一）
│   ├── research/                 # 参数实验与诊断
│   ├── reporting/                # Excel/文本报告
│   ├── web/                      # 应用工厂、蓝图、服务和前端资源
│   └── cli/                      # 统一命令入口
├── tests/                        # 算法、Web、CLI 与架构边界测试
├── scripts/check.ps1             # 一键维护检查
├── docs/                         # 架构、ADR、计划和开发指南
├── start.bat / setup.bat         # Windows 启动与安装入口
├── a_stock.db                    # 本地 SQLite 运行数据，不进 Git
├── reports/                      # 生成报告，不进 Git
└── td9/                          # 神奇九转独立工具链
```

正式代码的依赖方向和新增策略流程见 [开发与维护指南](docs/development.md)，关键架构取舍见 [ADR](docs/adr/README.md)。

## 开发检查

```powershell
powershell -ExecutionPolicy Bypass -File scripts/check.ps1
```

该命令会执行全包编译、全部单元测试、架构边界检查和统一 CLI 冒烟检查。

## 策略体系

| 类别 | 策略 |
|---|---|
| A-趋势 | #1 均线多头、#2 MACD 金叉、#3 布林突破 |
| B-回归 | #4 RSI 超卖、#5 布林下轨、#6 乖离超卖 |
| C-量价 | #7 放量突破、#8 缩量回调 |
| D-基本面 | #9 格雷厄姆、#10 PEG 成长、#11 高质量 |
| E-多因子 | #12 动量质量、#13 低波高 ROE |
| F-个人 | P4 进攻成长动量、P5 组合动量 |

P5 的定位是：

- 用 P4 做候选排序
- 用买点确认减少追高误买
- 用卖点风控控制回撤
- 用影子盘和回测持续验证参数是否仍然有效

## 回测与交易口径

回测时主要遵循这些规则：

- T+1：信号日选股，次日开盘执行
- 开盘涨停不买，跌停不卖，无法成交时顺延
- 成本口径：
  - 佣金万 2.5
  - 印花税万 5
  - 滑点千 1
- 基本面按 `pub_date` 披露日对齐，避免前视偏差
- `ashare_quant backtest` 偏向策略横向比较，`ashare_quant p5-backtest` 偏向 P5 实际交易过程验证

## 数据说明

| 表 | 内容 |
|---|---|
| `kline_daily` | 全市场日 K 线，2015 至今，前复权 |
| `fundamentals` | EPS、ROE、增速、现金流等季报数据 |
| `stock_info` / `stock_industry` | 股票名称、行业信息 |
| `index_daily` | 指数日 K 线，供大盘择时使用 |
| `my_positions` | Web 持仓记录 |
| `shadow_*` | 影子盘状态、持仓、交易、净值 |
| `indicators_daily` / 相关缓存表 | 最新交易日指标缓存 |

编码格式注意：

- `kline_daily` / `stock_info` 常见格式：`sh.600000`
- `fundamentals` 常见格式：`600000`

## 安全说明

- `ai_config.json` 含真实 API Key，只保留在本地，不要提交到仓库
- `.gitignore` 已忽略以下敏感或大体积文件：
  - `ai_config.json`
  - `.env` / `.env.*`
  - `*.pem` / `*.key` / `*.p12` / `*.pfx`
  - `a_stock.db` 及其 WAL 文件
  - `reports/`
- `p5_settings.json` 不是密钥文件，可以提交；但如果你写入了个人偏好参数，建议自己确认是否需要入库

## 常见问题

### 1. 没有 `a_stock.db` 怎么办

要么从已有机器拷贝数据库，要么执行：

```bash
python -m ashare_quant fetch-all
```

### 2. 不配置 AI Key 能不能用

可以。只有新闻分析的“大模型深度判断”会缺失，系统会自动退回关键词规则分析。

### 3. TickFlow 现在还要不要配 key

当前默认流程不需要。日 K 更新走的是免费服务。

### 4. `vectorbt` / `numba` 安装报错怎么办

这是回测依赖问题，通常和本地 Python 环境有关。选股和 Web 功能可以先跑，回测再单独排查依赖。


