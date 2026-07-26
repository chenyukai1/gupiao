# P6 Data-Driven Research Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 基于本地A股点时基本面和日线数据，研究并验证一个适合2万元账户的P6横截面多因子策略。

**Architecture:** 为现有P5事件引擎增加不改变默认行为的信号提供器与成本倍率注入点；P6研究模块负责横截面百分位排名、三种预声明模型、训练选型、验证/留出和压力测试。生产 `p5_settings.json` 与影子盘表在研究阶段保持不变。

**Tech Stack:** Python 3.9、SQLite、现有 DataLoader/IndicatorEngine/P5Backtester、unittest。

---

### Task 1: P6纯因子排名

**Files:**
- Create: `strategy_p6.py`
- Create: `test_strategy_p6.py`

**Step 1:** 先写百分位排名、股票池过滤、行业限额测试。

**Step 2:** 运行 `python -m unittest test_strategy_p6.py -v`，确认因模块缺失而失败。

**Step 3:** 实现 `percentile_ranks`、`rank_candidates` 和三个预声明模型；所有规则只依赖信号日可见字段。

**Step 4:** 再次运行测试，期望全部通过。

### Task 2: 事件引擎研究注入点

**Files:**
- Modify: `p5_backtest.py`
- Modify: `test_strategy_p6.py`

**Step 1:** 测试自定义信号提供器被调用，默认未传入时仍使用P5信号；测试成本倍率只放大摩擦成本。

**Step 2:** 为 `P5Backtester` 增加可选 `signal_provider` 与 `cost_multiplier=1.0`，替换类内成交成本引用，默认行为保持一致。

**Step 3:** 运行P5/P6相关测试和语法检查。

### Task 3: 训练、验证与留出研究器

**Files:**
- Create: `p6_research.py`
- Modify: `test_strategy_p6.py`
- Generate: `reports/P6数据驱动研究_20260710.txt`

**Step 1:** 实现三个时期的数据分段加载，避免一次加载全库导致内存过高。

**Step 2:** 训练期比较三个因子模型；锁定训练期胜者后，验证期和留出期禁止重新选权重。

**Step 3:** 对胜者执行持仓数、调仓周期、市场均线、仓位的邻域测试，以及2倍成本压力。

**Step 4:** 报告逐期收益、回撤、交易数、月均、月度10%达标数、最低月和参数平台稳定性。

### Task 4: 决策与验证

**Files:**
- Do not modify: `p5_settings.json`
- Do not modify: `shadow_*` tables

**Step 1:** 运行 `python -m unittest test_strategy_p6.py test_p5_monthly_optimize.py -v`。

**Step 2:** 运行 `python -m py_compile strategy_p6.py p6_research.py p5_backtest.py`。

**Step 3:** 运行 `git diff --check`。

**Step 4:** 仅当验证/留出/双倍成本全部通过门槛时标记“可进入独立P6影子盘”；否则标记“否决/继续研究”，不改P5生产策略。
