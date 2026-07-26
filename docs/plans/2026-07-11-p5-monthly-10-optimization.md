# P5月收益10%目标优化 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 在不使用杠杆且组合最大回撤不超过15%的前提下，最大化P5影子盘自然月收益达到10%的月份数量，并诚实报告无法月月达标时的最优可行结果。

**Architecture:** 新增独立的月度目标优化器，复用现有事件驱动回测引擎、真实交易成本、T+1与涨跌停成交约束。先在完整时间窗搜索仓位、持仓数、大盘退出和调仓周期，再对候选配置做五起点复核；只有候选同时通过回撤和稳健性门槛时，才更新 `p5_settings.json`，不自动重放或清空影子盘历史。

**Tech Stack:** Python 3.9、SQLite、现有 `p5_backtest.py`/`strategy_p5.py`/`shadow_portfolio.py`、`unittest`。

---

### Task 1: 建立月度目标评分函数

**Files:**
- Create: `p5_monthly_optimize.py`
- Create: `test_p5_monthly_optimize.py`

**Step 1: Write the failing test**

测试纯函数 `monthly_returns()` 与 `score_candidate()`：达标月份数优先，其次平均月收益；最大回撤低于-15%的候选必须判为不可采纳。

```python
def test_score_prefers_more_target_months_under_drawdown_limit():
    safer = score_candidate([11.0, 10.5, -2.0], -14.0, 10.0, 15.0)
    weaker = score_candidate([12.0, 9.0, 8.0], -10.0, 10.0, 15.0)
    assert safer["eligible"] is True
    assert safer["sort_key"] > weaker["sort_key"]
```

**Step 2: Run it to make sure it fails**

Run: `python -m unittest test_p5_monthly_optimize.py -v`

Expected: FAIL，因为优化模块尚不存在。

**Step 3: Write minimal implementation**

实现：

```python
def monthly_returns(nav_history, initial_capital): ...
def score_candidate(monthly_rets, max_drawdown, target=10.0, drawdown_limit=15.0): ...
```

评分顺序固定为：是否满足回撤约束、达标月份数、达标率、平均月收益、最低月收益、总收益；禁止仅按单一总收益选参。

**Step 4: Run it to verify it passes**

Run: `python -m unittest test_p5_monthly_optimize.py -v`

Expected: PASS。

### Task 2: 实现分阶段参数搜索

**Files:**
- Modify: `p5_monthly_optimize.py`
- Modify: `test_p5_monthly_optimize.py`

**Step 1: Write the failing test**

验证搜索空间只改变以下影子盘参数，不改P4因子和现有买卖点：

```python
max_positions = [4, 5, 6]
position_fraction = [0.70, 0.85, 1.00]
market_modes = [(True, 30), (True, 45), (True, 60), (False, 30)]
rebalance_weeks = [4, 6]
```

期望总候选数为72，并包含当前生产配置作为独立基线。

**Step 2: Run it to make sure it fails**

Run: `python -m unittest test_p5_monthly_optimize.py -v`

Expected: FAIL，因为 `build_candidates()` 尚未实现。

**Step 3: Write minimal implementation**

实现一次数据加载、指标预计算和信号缓存复用。每个候选输出：总收益、最大回撤、交易数、31个月逐月收益、月均收益、最低月收益、10%达标月份数与达标率。

**Step 4: Run it to verify it passes**

Run: `python -m unittest test_p5_monthly_optimize.py -v`

Expected: PASS，候选数量和参数边界正确。

### Task 3: 完整窗口搜索与候选复核

**Files:**
- Modify: `p5_monthly_optimize.py`
- Create: `reports/P5月收益10目标优化_20260710.txt`（脚本生成）

**Step 1: Run the full-window search**

Run: `python p5_monthly_optimize.py --start 2024-01-02 --target 10 --max-drawdown 15`

Expected: 输出72组配置，并按受约束月度评分排序。

**Step 2: Validate the shortlist across five starts**

对前5名使用 `2024-01-02`、`2024-07-01`、`2025-01-02`、`2025-07-01`、`2026-01-02` 复核。候选必须满足：所有起点最大回撤不低于-15%、最差起点总收益为正、结果不依赖单一起点。

**Step 3: Write the decision report**

报告必须明确区分：

- 是否存在31/31个月全部达到10%的配置；
- 最优配置实际达标月数；
- 为提高达标率付出的回撤与交易成本；
- 若目标不可达，明确写“未达到”，不得用平均值冒充月月达标。

### Task 4: 有条件更新影子盘参数

**Files:**
- Modify: `p5_settings.json`（仅在候选通过全部门槛时）
- Do not modify: `shadow_*` 数据表

**Step 1: Apply only the validated settings**

只更新 `shadow_max_positions`、`position_fraction`、`market_exit`、`market_ma_window`、`adaptive_rebalance_max_weeks` 中确有胜出的字段，保留其他用户设置。

**Step 2: Run verification**

Run: `python p5_monthly_goal_check.py --start 2024-01-02 --target 10`

Expected: 输出更新后逐月结果、总收益、最大回撤与交易数；结果与优化报告一致。

**Step 3: Run syntax and unit checks**

Run: `python -m unittest test_p5_monthly_optimize.py -v`

Run: `python -m py_compile p5_monthly_optimize.py strategy_p5.py p5_backtest.py shadow_portfolio.py`

Expected: 全部通过。

**Step 4: Preserve live shadow history**

不执行影子盘重置或回放。参数变更只影响后续交易；如需用新参数重算历史，另行取得用户确认。
