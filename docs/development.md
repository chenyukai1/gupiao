# 开发与维护指南

## 环境准备

项目支持 Windows 与 Python 3.9。推荐在项目根目录执行可编辑安装：

```powershell
python -m pip install -e .
```

开发工具是可选依赖：

```powershell
python -m pip install -e ".[dev]"
```

未做可编辑安装时，可临时设置 `PYTHONPATH=src`；日常使用和自动化统一依赖可编辑安装后的包命令。

## 代码放置规则

- `config/`：路径、用户设置和跨模块常量，不放业务逻辑。
- `core/`：无 Flask、数据库和网络依赖的底层计算。
- `data/`：SQLite 读写和外部行情源，不导入策略或回测。
- `strategies/`：指标快照、选股和买卖规则；规则应尽量是纯函数。
- `backtesting/`：复用策略规则模拟历史成交，不复制买卖规则。
- `portfolios/`：影子账户状态与逐步执行。
- `research/`：参数实验和诊断；生产模块禁止反向导入。
- `reporting/`：Excel、图片和文本报告。
- `web/`：应用工厂、蓝图、进程内状态和后台服务。
- `cli/`：命令编排，不实现领域规则。

根目录禁止放置 Python 模块。修复缺陷或新增功能时，只修改 `src/ashare_quant/` 中的正式实现。

## 常用检查

一次运行全部维护检查：

```powershell
powershell -ExecutionPolicy Bypass -File scripts/check.ps1
```

也可以分别执行：

```powershell
$env:PYTHONPATH = "$PWD\src"
python -m compileall -q src tests
python -m unittest discover -s tests -t . -v
python -m ashare_quant --help
```

测试包含算法行为、Flask 路由契约、统一 CLI、根目录洁净度和架构依赖边界。任何结构调整都必须保持这些检查通过。

## 新增策略

1. 在 `src/ashare_quant/strategies/` 新建或修改纯策略模块。
2. 保持 `func(indicators, name_map, industry_map) -> list[dict]` 契约。
3. 公共列名与数值处理复用 `strategies/factors.py`。
4. 在 Web 扫描注册表和对应回测注册表中显式注册。
5. 在 `tests/` 增加纯函数测试；涉及历史数据时必须验证无前视。
6. 修改买卖点时，确认实盘扫描、回测和影子盘仍调用同一个规则函数。

## 运行路径

默认运行文件仍位于项目根目录：

- 数据库：`a_stock.db`
- 报告：`reports/`
- P5 设置：`p5_settings.json`
- AI 配置：`ai_config.json`

测试或独立部署可使用：`ASHARE_QUANT_ROOT`、`ASHARE_QUANT_DB`、`ASHARE_QUANT_REPORTS`、`ASHARE_QUANT_P5_SETTINGS`、`ASHARE_QUANT_AI_CONFIG`。

## Git 与运行数据

`a_stock.db`、`reports/`、密钥与缓存不进入 Git。结构迁移前先确认工作区状态；不得用 reset 或 checkout 覆盖本地研究结果。`.bat`、Python 与 Markdown 使用 UTF-8，批处理正文保持 ASCII 以避免代码页问题。
