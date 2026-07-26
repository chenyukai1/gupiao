# 项目架构重构 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 将平铺脚本项目重构为可持续维护的模块化单体，同时保持现有数据库、策略口径和常用命令可用。

**Architecture:** 生产代码迁入 `src/ashare_quant`，按配置、核心、数据、策略、回测、组合、研究、Web 与 CLI 分层。根目录旧脚本只保留兼容入口，Flask 改为应用工厂和领域蓝图，所有运行路径集中解析。

**Tech Stack:** Python 3.9、SQLite、Flask、APScheduler、unittest、setuptools。

---

> 当前工作区包含用户未提交改动。执行期间不得 reset、checkout 或覆盖这些改动；在用户明确要求前不创建提交。

### Task 1：建立架构基线与决策记录

**Files:**
- Create: `docs/architecture/overview.md`
- Create: `docs/adr/0001-use-modular-monolith.md`
- Create: `docs/adr/0002-preserve-compatible-entrypoints.md`

**Steps:**

1. 运行现有 `unittest` 和 `compileall`，记录通过数量。
2. 生成本地模块依赖清单，确认循环与跨层依赖。
3. 写目标架构、NFR、失败模式和 ADR。
4. 检查文档中的目录与现有功能一一对应。

### Task 2：建立包、配置和质量骨架

**Files:**
- Create: `pyproject.toml`
- Create: `src/ashare_quant/__init__.py`
- Create: `src/ashare_quant/__main__.py`
- Create: `src/ashare_quant/config/paths.py`
- Create: `src/ashare_quant/config/settings.py`
- Create: `tests/test_config_paths.py`
- Move: root `test_*.py` -> `tests/`

**Steps:**

1. 写路径测试，验证默认根目录及环境变量覆盖。
2. 运行测试，确认新模块尚不存在时失败。
3. 实现集中路径和 JSON 配置读写。
4. 添加项目元数据、开发工具配置和统一 CLI 分发。
5. 运行配置测试与现有 17 个测试。

### Task 3：迁移核心、数据和策略模块

**Files:**
- Move: `techlib.py`, `trading_rules.py` -> `src/ashare_quant/core/`
- Move: `tickflow_fetch.py`, `update_db.py`, `fetch_all_stocks.py`, `fetch_fundamentals_ak.py`, `update_etf_db.py`, `backfill_history.py` -> `src/ashare_quant/data/`
- Move: `strategy_*.py`, `multi_strategy.py`, `etf_strategy.py`, `etf_price_action.py` -> `src/ashare_quant/strategies/`
- Create/Modify: corresponding root compatibility modules
- Create: `tests/test_compat_imports.py`

**Steps:**

1. 迁移文件并把内部导入改为绝对包导入。
2. 把数据库、报告和设置路径替换为集中路径常量。
3. 在根目录建立兼容重导出/`main()` 壳。
4. 更新测试使用正式包路径。
5. 运行策略测试、兼容导入测试和 `--help` 冒烟测试。

### Task 4：迁移回测、组合与研究代码

**Files:**
- Move: `backtest.py`, `p5_backtest.py`, `personal_strategy_backtest.py`, `etf_backtest.py`, `sector_rotation_backtest.py`, `momentum_robust_backtest.py`, `theme_combo_backtest.py` -> `src/ashare_quant/backtesting/`
- Move: `shadow_portfolio.py`, `etf_shadow_portfolio.py`, `sector_shadow_portfolio.py` -> `src/ashare_quant/portfolios/`
- Move: `p5_*analysis.py`, `p5_*opt*.py`, `p5_monthly_*.py`, `p5_small_capital_test.py`, `p6_research.py` -> `src/ashare_quant/research/`
- Create/Modify: corresponding root compatibility modules

**Steps:**

1. 迁移生产回测与影子盘，修正分层导入。
2. 迁移研究脚本，确保生产包不反向导入 `research`。
3. 把脚本输出统一指向 `REPORTS_DIR`。
4. 运行全包编译、导入和算法测试。
5. 对不访问网络的 CLI 执行 `--help`。

### Task 5：拆分 Flask 应用

**Files:**
- Create: `src/ashare_quant/web/app.py`
- Create: `src/ashare_quant/web/state.py`
- Create: `src/ashare_quant/web/services/`
- Create: `src/ashare_quant/web/routes/`
- Move: `templates/`, `static/` -> `src/ashare_quant/web/`
- Replace: root `app.py` with compatibility launcher
- Create: `tests/web/test_app_factory.py`

**Steps:**

1. 写应用工厂特征测试，固定现有 URL 和 HTTP 方法。
2. 抽取共享状态容器和后台任务服务。
3. 按扫描、行情、持仓、影子盘、更新、调度和回测拆蓝图。
4. 创建应用工厂并显式配置模板/静态目录。
5. 检查路由表与重构前一致，使用 Flask test client 验证只读状态接口。

### Task 6：维护文档与最终验证

**Files:**
- Modify: `README.md`
- Modify: `AGENTS.md`
- Create: `docs/development.md`
- Create: `docs/adr/README.md`

**Steps:**

1. 更新目录、安装、统一 CLI、新增策略和测试说明。
2. 说明兼容入口的弃用策略，但本轮不删除入口。
3. 运行 `python -m unittest discover -s tests -t . -v`。
4. 运行 `python -m compileall -q src tests`。
5. 运行正式包导入、Flask 路由表、主要 CLI `--help` 和数据库只读查询。
6. 检查 Git diff，确认未覆盖用户已有逻辑、未跟踪数据库和报告。

