"""
P5 组合动量策略 (strategy_p5.py)

组合思路: 选股 × 择时 × 风控 三层
  1. 选股 (周频): P4 多因子排名 (质量+成长+动量+相对强度-风险), 行业上限2只
  2. 买点 (信号日确认, 次日开盘买入):
       - 收盘站上 MA20 (趋势线上方)
       - 当日涨幅 < 9% (不追板)
       - MA5 偏离阈值当前关闭 (必要时可通过参数收紧)
  3. 卖点 (每日收盘检查, 次日开盘卖出):
       - 硬止损:   收盘较买入价 -12%
       - 跟踪止盈: 高点浮盈 >=15% 后, 收盘较持仓期最高收盘回撤 15%
       - 趋势破位: 收盘低于 MA20 超 8%
       - 调出名单: 周信号日 P4 排名跌出前 30 (缓冲带, 防频繁换手)

本模块只放规则本身 (纯函数), 实盘扫描 (app.py) 与回测 (p5_backtest.py)
共用同一套代码, 保证两边逻辑一致。
"""

import os

import strategy_factors as sf
from strategy_factors import safe_num

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "a_stock.db")
SETTINGS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "p5_settings.json")


def load_settings():
    """用户级设置 (p5_settings.json), 如 {"exclude_chinext": true} 排除创业板"""
    import json
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_settings(settings):
    import json
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(settings, f, ensure_ascii=False, indent=2)


def effective_params():
    """P5_PARAMS + 用户设置合并 (设置只覆盖已存在的键或新增开关)"""
    p = dict(P5_PARAMS)
    p.update(load_settings())
    return p


def _filter_universe(indicators, params):
    """按用户设置过滤股票池: exclude_chinext=创业板(30开头), exclude_star=科创板(68开头)"""
    ex_cn = params.get("exclude_chinext")
    ex_star = params.get("exclude_star")
    if not ex_cn and not ex_star:
        return indicators
    out = {}
    for code, ind in indicators.items():
        num = code.split(".")[-1]
        if ex_cn and num.startswith("30"):
            continue
        if ex_star and num.startswith("68"):
            continue
        out[code] = ind
    return out


# ==================== 参数 (集中一处, 避免散落魔法数) ====================

P5_PARAMS = {
    "max_positions": 10,       # 最大持仓
    "max_per_industry": 2,     # 单行业上限 (持仓上限<=3时引擎自动降为1)
    "budget_tolerance": 1.0,   # 单只预算容差: >1 允许1手小幅超预算 (多起点验证方差过大, 保持1.0)
    "skip_top_n": 10,          # 跳过排名最前N名 (动量过热反转区; 2024-2026五起点×双尺度验证:
                               #  跳10 > 跳3 > 不跳, 与排名分桶归因一致; 风格切换时经月度再校准复查)
    "rebalance_weeks": None,   # 调仓周期(周): None=自动(每周, 持仓上限<=3时双周); 显式数字=固定周期
    "hold_rank_buffer": 30,    # 持仓退出排名阈值 (跌出前30才调出)
    "stop_loss_pct": -12.0,    # 灾难止损 (相对买入价; 动量股波动大, 过紧会被洗盘)
    "trail_stop_pct": -15.0,   # 跟踪止盈 (相对持仓期最高收盘)
    "trail_arm_pct": 15.0,     # 跟踪止盈启动门槛: 高点浮盈超过该值才启动 (让利润奔跑)
    "ma20_break_pct": -8.0,    # 破位卖出: 收盘低于MA20超8%离场 (长窗验证能明显收敛回撤)
    "buy_max_chg_pct": 9.0,    # 买点: 信号日涨幅上限 (不追板)
    "buy_max_dev_ma5": 999.0,  # 买点: 偏离MA5上限% (999=不限制)
    # ── 放量破位止损: 跌破 vol_stop_pct 且当日量 > vol_stop_ratio×5日均量 → 提前离场 ──
    "vol_stop_pct": -8.0,
    "vol_stop_ratio": 3.0,
    # ── 风格失效检测: 60日等权基准跑赢本策略超 style_fail_gap 个点 → 降仓至 style_fail_max_pos ──
    "style_fail_gap": 15.0,
    "style_fail_max_pos": 5,
}


# ==================== 买点 ====================

def buy_trigger(ind, params=P5_PARAMS):
    """买点确认 (基于信号日收盘指标)

    返回 (ok: bool, reason: str)。reason 供 UI 展示 "✓可买" 或未触发原因。
    """
    price = safe_num(ind.get("price"))
    ma20 = safe_num(ind.get("ma20"))
    ma5 = safe_num(ind.get("ma5"))
    chg = safe_num(ind.get("change_pct"))

    if price <= 0 or ma20 <= 0:
        return False, "数据不足"
    if price < ma20:
        return False, "MA20下方, 等待站上"
    if chg > params["buy_max_chg_pct"]:
        return False, f"当日涨幅{chg:.1f}%过大, 防追高"
    if ma5 > 0:
        dev5 = (price / ma5 - 1) * 100
        if dev5 > params["buy_max_dev_ma5"]:
            return False, f"偏离MA5 +{dev5:.1f}%, 等待回踩"
    return True, "✓可买"


# ==================== 卖点 ====================

def sell_signal(entry_price, peak_close, close, ma20, params=P5_PARAMS,
                vol_today=None, vol_ma5=None):
    """卖点检查 (每日收盘调用一次)

    返回 None (继续持有) 或 卖出原因字符串。
    规则:
      - 放量破位止损: 跌破 vol_stop_pct 且当日量 > vol_stop_ratio×5日均量
        (巨量下跌是主力出货信号, 提前于灾难止损离场, 防"跌停出不去")
      - 止损: 收盘较买入价跌破 stop_loss_pct (灾难保护)
      - 回落止盈: 高点浮盈曾超过 trail_arm_pct 后, 收盘较高点回撤 trail_stop_pct
      - 破位: 收盘低于 MA20 超 |ma20_break_pct|
    """
    ret_pct = (close / entry_price - 1) * 100 if entry_price and entry_price > 0 else None

    if ret_pct is not None:
        if (vol_today and vol_ma5 and vol_ma5 > 0
                and vol_today >= params.get("vol_stop_ratio", 3.0) * vol_ma5
                and ret_pct <= params.get("vol_stop_pct", -8.0)):
            return "放量破位止损"
        if ret_pct <= params["stop_loss_pct"]:
            return "止损"
    if peak_close and peak_close > 0 and entry_price and entry_price > 0:
        armed = (peak_close / entry_price - 1) * 100 >= params.get("trail_arm_pct", 0)
        if armed and (close / peak_close - 1) * 100 <= params["trail_stop_pct"]:
            return "回落止盈"
    brk = params.get("ma20_break_pct")
    if brk is not None and ma20 and ma20 > 0:
        if (close / ma20 - 1) * 100 <= brk:
            return "破位MA20"
    return None


def stop_levels(entry_price, peak_close, ma20, params=P5_PARAMS):
    """给定持仓状态, 返回卖点参考线 (供展示)"""
    trail = None
    if peak_close and entry_price and entry_price > 0:
        armed = (peak_close / entry_price - 1) * 100 >= params.get("trail_arm_pct", 0)
        if armed:
            trail = round(peak_close * (1 + params["trail_stop_pct"] / 100), 2)
    brk = params.get("ma20_break_pct")
    return {
        "止损价": round(entry_price * (1 + params["stop_loss_pct"] / 100), 2) if entry_price else None,
        "跟踪线": trail,
        "破位线": round(ma20 * (1 + brk / 100), 2) if (brk is not None and ma20) else None,
    }


# ==================== 选股 ====================

def latest_index_momentum(conn=None, index_code="sh.000300", window=60):
    """沪深300 最新60日动量% (相对强度基准); 无数据返回 None"""
    import sqlite3
    own = conn is None
    if own:
        conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        rows = conn.execute(
            "SELECT close FROM index_daily WHERE code=? ORDER BY date DESC LIMIT ?",
            (index_code, window + 1)).fetchall()
        if len(rows) < window + 1:
            return None
        latest, past = rows[0][0], rows[-1][0]
        return (latest / past - 1) * 100 if past > 0 else None
    except Exception:
        return None
    finally:
        if own:
            conn.close()


def p5_candidates(indicators, name_map, ind_map, benchmark_mom=None):
    """P4 因子完整排名 (含行业上限排序), 供回测的缓冲带逻辑使用

    benchmark_mom: 沪深300 60日动量%, 相对强度改按指数口径 (None 退回行业中位数)
    用户设置 (p5_settings.json) 的板块排除在此统一生效 (实盘/影子盘/回测一致)。
    """
    params = effective_params()
    universe = _filter_universe(indicators, params)
    # 排除 ST (实盘指标已排除, 回测/回放引擎的指标未排 —— 在此统一兜底)
    universe = {c: v for c, v in universe.items()
                if "ST" not in (name_map.get(c) or "")}
    return sf.p4_aggressive_rows(universe, name_map, ind_map, top_n=0,
                                 max_per_industry=P5_PARAMS["max_per_industry"],
                                 benchmark_mom=benchmark_mom)


def p5_scan(indicators, name_map, ind_map):
    """实盘扫描入口 (app.py STRATEGIES 调用, 签名与其他策略一致)

    返回 P4 排名前30候选, 附加买点状态与卖点参考:
      - 买点/买点说明: 今日是否满足买入确认
      - 止损参考: 若按现价买入, 止损线位置
      - 止盈规则: 高点浮盈 >= trail_arm_pct 后, 回撤 trail_stop_pct 离场
    """
    bench = latest_index_momentum()
    rows = p5_candidates(indicators, name_map, ind_map,
                         benchmark_mom=bench)[:P5_PARAMS["hold_rank_buffer"]]
    out = []
    skip_n = int(P5_PARAMS.get("skip_top_n", 0) or 0)
    for i, row in enumerate(rows):
        code = row[sf.COL_CODE]
        ind = indicators.get(code, {})
        ok, reason = buy_trigger(ind)
        price = safe_num(ind.get("price"))
        r = dict(row)
        r["排名"] = i + 1
        if i < skip_n:
            ok = False
            reason = f"排名前{skip_n} (过热区, 系统不买)"
        r["买点"] = "✓" if ok else "✗"
        r["买点说明"] = reason
        r["一手需"] = round(price * 100) if price > 0 else None
        r["止损参考"] = round(price * (1 + P5_PARAMS["stop_loss_pct"] / 100), 2) if price > 0 else None
        r["止盈规则"] = (f"浮盈{P5_PARAMS['trail_arm_pct']:.0f}%后回撤"
                        f"{abs(P5_PARAMS['trail_stop_pct']):.0f}%离场")
        out.append(r)
    # 可买的排前面 (同组内保持 score 排序)
    out.sort(key=lambda x: (x["买点"] != "✓",))
    return out
