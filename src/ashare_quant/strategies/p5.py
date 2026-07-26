"""
P5 组合动量策略

组合思路: 选股 × 择时 × 风控 四层 (对齐 TRADING_RULES_MODULE M1–M4)
  1. 选股 M1 (周频): P4 多因子排名 (质量+成长+动量+相对强度-风险),
       行业上限 + 流动性硬过滤 (A6)
  2. 买点 M2 (信号日确认, 次日开盘买入):
       - 收盘站上 MA20 (趋势线上方)
       - 当日涨幅 < 9% (不追板)
       - MA5 偏离阈值当前关闭 (必要时可通过参数收紧)
       - 近3/5日累计涨幅过热过滤
  3. 仓位 M3: trading_rules.compute_buy_shares
       (R 风险预算 ∩ 等权槽位 ∩ 总曝光/现金缓冲 ∩ 成本门控)
  4. 卖点 M4 (每日收盘检查, 次日开盘卖出):
       - 硬止损:   收盘较买入价 -12%
       - 跟踪止盈: 高点浮盈 >=10% 后, 收盘较持仓期最高收盘回撤 12%
         (2026-07 多起点验证: arm10+ts12 优于 arm15+ts15, 能锁住 +10~15% 区段反转)
       - 趋势破位: 收盘低于 MA20 超 8%
       - 调出名单: 周信号日 P4 排名跌出前 30 后, 盈利不足 3% 的票直接换出;
         盈利超过 3% 且仍在 MA20 上方的强势股继续持有, 防止因排名波动卖飞

本模块只放规则本身 (纯函数), Web 实盘扫描与 backtesting.p5 回测
共用同一套代码, 保证两边逻辑一致。仓位护栏见 trading_rules.py。
"""

from datetime import datetime

from ashare_quant.config.paths import DB_PATH, P5_SETTINGS_PATH
from ashare_quant.config.settings import load_json_settings, save_json_settings
from ashare_quant.core import trading_rules as tr
from ashare_quant.strategies import factors as sf
from ashare_quant.strategies import theme_track as theme
from ashare_quant.strategies.factors import safe_num

SETTINGS_PATH = P5_SETTINGS_PATH


def load_settings():
    """用户级设置 (p5_settings.json), 如 {"exclude_chinext": true} 排除创业板"""
    try:
        return load_json_settings(SETTINGS_PATH)
    except (OSError, ValueError):
        return {}


def save_settings(settings):
    save_json_settings(SETTINGS_PATH, settings)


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
    "max_per_industry": 2,     # 单行业上限 (持仓上限<=3时引擎自动降为1; 规则默认主题 cap=1)
    "budget_tolerance": 1.0,   # 单只预算容差: >1 允许1手小幅超预算 (多起点验证方差过大, 保持1.0)
    "skip_top_n": 10,          # 跳过排名最前N名 (动量过热反转区; 2024-2026五起点×双尺度验证:
                               #  跳10 > 跳3 > 不跳, 与排名分桶归因一致; 风格切换时经月度再校准复查)
    "rebalance_weeks": None,   # 固定调仓周期(周); rebalance_mode=adaptive 时仅作兼容兜底
    "rebalance_mode": "auto",  # auto=fixed auto cadence; adaptive=锚定低频+特殊情况保护
    "adaptive_rebalance_min_weeks": 4,  # 自适应: 空仓提前重评的最短间隔; 默认不启用提前重入
    "adaptive_rebalance_max_weeks": 6,  # 自适应: 常态最长等待N周, 防止固定死等
    "adaptive_empty_rebalance": False,  # 空仓提前重评验证会增交易/降收益, 默认关闭
    "position_fraction": 0.90, # 单仓预算折扣; 默认留约10%现金缓冲 (规则 min_cash_buffer)
    "market_exit": False,      # 大盘弱势时是否卖出现有持仓; 默认仅停开新仓
    "market_ma_window": 60,    # 大盘过滤均线窗口; 影子盘可用设置降到30提高响应
    "hold_rank_buffer": 30,    # 持仓退出排名阈值 (跌出前30才调出)
    "rank_exit_keep_min_profit_pct": 3.0,  # 调出名单豁免: 盈利超过该阈值且趋势未破的持仓继续持有
    "rank_exit_ma20_buffer_pct": 0.0,      # 调出名单豁免: 收盘需高于MA20, 避免强势股被排名噪声卖出
    "stop_loss_pct": -12.0,    # 灾难止损 (相对买入价; 动量股波动大, 过紧会被洗盘)
    "trail_stop_pct": -12.0,   # 跟踪止盈 (相对持仓期最高收盘; 2026-07: -12 搭配 arm10 优于 -15)
    "trail_arm_pct": 10.0,     # 跟踪止盈启动门槛 (原15→10: 多起点验证, 防 +10~15% 未锁定就反转)
    "ma20_break_pct": -8.0,    # 破位卖出: 收盘低于MA20超8%离场 (长窗验证能明显收敛回撤)
    "buy_max_chg_pct": 9.0,    # 买点: 信号日涨幅上限 (不追板)
    "buy_max_dev_ma5": 999.0,  # 买点: 偏离MA5上限% (999=不限制)
    "buy_max_3d_chg_pct": 15.0,  # 买点: 近3日累计涨幅上限, 过滤急拉后接力
    "buy_max_5d_chg_pct": 25.0,  # 买点: 近5日累计涨幅上限, 降低短线过热买入
    "buy_max_recent_day_chg_pct": None,  # 买点: 近3日单日最大涨幅上限; 2026-07验证不默认启用
    # ── 放量破位止损: 跌破 vol_stop_pct 且当日量 > vol_stop_ratio×5日均量 → 提前离场 ──
    "vol_stop_pct": -8.0,
    "vol_stop_ratio": 3.0,
    # ── 风格失效检测: 60日等权基准跑赢本策略超 style_fail_gap 个点 → 降仓至 style_fail_max_pos ──
    "style_fail_gap": 15.0,
    "style_fail_max_pos": 5,
    # ── TRADING_RULES_MODULE 风控 (M3/组合层; 影子盘与回测共用) ──
    "risk_per_trade_R": 0.015,       # 单笔风险预算 (权益比例); 由止损距离反推股数
    "max_R": 0.02,                   # 单笔风险上限 2%
    "max_gross_exposure": 0.80,      # 最大总仓位
    "min_cash_buffer": 0.10,         # 最低现金 10%
    "daily_loss_stop": 0.03,         # 单日亏 3% 停开新仓
    "consecutive_loss_cut_N": 4,     # 连亏 N 笔后降 R
    "consecutive_loss_R_multiplier": 0.5,
    "min_avg_amount": 15_000_000.0,  # 流动性: 20日均成交额 ≥1500万
    "small_account_min_avg_amount": 8_000_000.0,
    "reject_if_cost_edge_fail": True,
    "min_expected_capture_pct": 3.0, # 期望捕捉 < 2×往返成本则拒单
    "use_risk_sizing": True,         # True=R∩等权∩曝光; False=仅旧等权口径
    "theme_cap_force_one": True,     # 规则 A5: 持仓层同行业最多1只 (选股池仍可按 max_per_industry)
    # ── 热门板块跟踪: 行业短中期动量截面 → 对 P4 候选加分/降权 ──
    "theme_track": False,            # 默认关; p5_settings 打开后选股偏向风口行业
    "theme_top_k": 12,               # 热度排名前 K 行业视为风口
    "theme_min_members": 5,          # 行业至少 N 只成分才参与热度排名
    "theme_boost_max": 14.0,         # 第1热行业加分上限
    "theme_out_penalty": 0.0,        # 非 Top-K 扣分; 0=只加分不重罚(更稳)
    "theme_rs_bonus_max": 8.0,       # 板块内相对强超额加分上限
    "theme_max_per_industry": 2,     # 热门行业选股池内可放宽到 2 只
    "theme_w_mom20": 0.50,           # 偏短周期, 更快跟随轮动
    "theme_w_mom60": 0.20,
    "theme_w_chg5": 0.20,
    "theme_w_day": 0.10,
}


def rebalance_due(current_date, last_rebalance_date, has_positions,
                  market_ok=True, params=P5_PARAMS):
    """自适应调仓触发器。

    仅处理固定窗口之外的特殊触发。常态调仓窗口由调用方按
    adaptive_rebalance_max_weeks 锚定, 避免回测起点改变调仓相位。
    """
    if params.get("rebalance_mode") != "adaptive":
        return False, "fixed"
    if not market_ok and not has_positions:
        return False, "大盘弱且空仓, 不开新评估"
    if not params.get("adaptive_empty_rebalance", False):
        return False, "未开启空仓提前评估"

    min_weeks = int(params.get("adaptive_rebalance_min_weeks", 2) or 2)
    if not last_rebalance_date:
        return True, "首次评估"

    try:
        d0 = datetime.strptime(last_rebalance_date, "%Y-%m-%d")
        d1 = datetime.strptime(current_date, "%Y-%m-%d")
    except (TypeError, ValueError):
        return True, "日期异常, 重新评估"

    weeks = max(0, (d1 - d0).days // 7)
    if not has_positions and weeks >= min_weeks:
        return True, f"空仓{weeks}周后评估"
    return False, f"距上次{weeks}周, 未触发"


def regular_rebalance_weeks(params=P5_PARAMS):
    """常态调仓周期间隔。

    adaptive 模式使用固定锚点周期作为主节奏, 特殊触发只负责额外评估;
    不能从上次调仓日重新计周, 否则不同回测起点会改变相位。
    """
    if params.get("rebalance_mode") == "adaptive":
        return max(1, int(params.get("adaptive_rebalance_max_weeks")
                          or params.get("rebalance_weeks") or 6))
    rw = params.get("rebalance_weeks")
    if rw is None:
        rw = 2 if int(params.get("max_positions", 10)) <= 3 else 1
    return max(1, int(rw or 1))


# ==================== 买点 ====================

def buy_trigger(ind, params=P5_PARAMS):
    """买点确认 (基于信号日收盘指标)

    返回 (ok: bool, reason: str)。reason 供 UI 展示 "✓可买" 或未触发原因。
    """
    price = safe_num(ind.get("price"))
    ma20 = safe_num(ind.get("ma20"))
    ma5 = safe_num(ind.get("ma5"))
    chg = safe_num(ind.get("change_pct"))
    chg3 = safe_num(ind.get("chg_3d"))
    chg5 = safe_num(ind.get("chg_5d"))
    max_chg3 = safe_num(ind.get("max_chg_3d"))

    if price <= 0 or ma20 <= 0:
        return False, "数据不足"
    if price < ma20:
        return False, "MA20下方, 等待站上"
    if chg > params["buy_max_chg_pct"]:
        return False, f"当日涨幅{chg:.1f}%过大, 防追高"
    max_3d = params.get("buy_max_3d_chg_pct")
    if max_3d is not None and chg3 > max_3d:
        return False, f"近3日涨幅{chg3:.1f}%过热"
    max_5d = params.get("buy_max_5d_chg_pct")
    if max_5d is not None and chg5 > max_5d:
        return False, f"近5日涨幅{chg5:.1f}%过热"
    max_day = params.get("buy_max_recent_day_chg_pct")
    if max_day is not None and max_chg3 > max_day:
        return False, f"近3日单日最高涨幅{max_chg3:.1f}%过热"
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


def rank_exit_signal(rank, close, ma20, entry_price=None, params=P5_PARAMS):
    """周调仓的名单退出检查。

    排名跌出缓冲带只说明横截面打分退后, 不等于趋势已经走坏。
    默认只豁免"盈利超过阈值且仍在 MA20 上方"的强势持仓;
    盈利不足或趋势转弱仍换出。
    """
    if rank < params["hold_rank_buffer"]:
        return None
    close = safe_num(close)
    ma20 = safe_num(ma20)
    if close <= 0 or ma20 <= 0:
        return "调出名单"
    entry_price = safe_num(entry_price)
    if entry_price > 0:
        ret_pct = (close / entry_price - 1) * 100
        if ret_pct <= params.get("rank_exit_keep_min_profit_pct", 0.0):
            return "调出名单"
    buffer_pct = params.get("rank_exit_ma20_buffer_pct", 0.0)
    if (close / ma20 - 1) * 100 <= buffer_pct:
        return "调出名单"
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


def p5_candidates(indicators, name_map, ind_map, benchmark_mom=None, params=None,
                  equity=None):
    """P4 因子完整排名 (含行业上限排序 + 流动性硬过滤), 供回测缓冲带/影子盘使用

    benchmark_mom: 沪深300 60日动量%, 相对强度改按指数口径 (None 退回行业中位数)
    用户设置 (p5_settings.json) 的板块排除在此统一生效 (实盘/影子盘/回测一致)。
    equity: 账户权益, 用于小账户更低的流动性门槛; None 用默认门槛。
    """
    params = params or effective_params()
    universe = _filter_universe(indicators, params)
    # 排除 ST (实盘指标已排除, 回测/回放引擎的指标未排 —— 在此统一兜底)
    universe = {c: v for c, v in universe.items()
                if "ST" not in (name_map.get(c) or "")}
    # A6 流动性: 剔除极端低流动性, 降低小资金往返成本与跌停出不来风险
    eq = safe_num(equity)
    universe, _ = tr.filter_candidate_liquidity(universe, equity=eq, params=params)
    # 板块跟踪开启时, P4 行业限额先放宽, 再由 theme 层按热度重排/限仓
    per_ind = params["max_per_industry"]
    if params.get("theme_track"):
        per_ind = max(per_ind, int(params.get("theme_max_per_industry") or 2))
    rows = sf.p4_aggressive_rows(universe, name_map, ind_map, top_n=0,
                                 max_per_industry=per_ind,
                                 benchmark_mom=benchmark_mom)
    if params.get("theme_track"):
        rows = theme.apply_theme_boost(rows, universe, ind_map, params)
    return rows


def latest_regime(conn=None, index_code="sh.000300", ma_window=60):
    """宽基指数体制分类 (BULL/BEAR/RANGE/HIGH_VOL/UNKNOWN)。"""
    import sqlite3
    own = conn is None
    if own:
        conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        rows = conn.execute(
            "SELECT close FROM index_daily WHERE code=? ORDER BY date DESC LIMIT ?",
            (index_code, max(ma_window + 5, 65))).fetchall()
        closes = [r[0] for r in rows if r and r[0]]
        return tr.classify_regime_from_index_rows(closes, ma_window=ma_window)
    except Exception:
        return {"label": "UNKNOWN", "confidence": 0.2,
                "notes": "指数查询失败", "max_gross_exposure": 0.60}
    finally:
        if own:
            conn.close()


def p5_scan(indicators, name_map, ind_map):
    """实盘扫描入口 (Web 策略注册表调用, 签名与其他策略一致)

    返回 P4 排名前30候选, 附加买点状态与 M3/M4 参考:
      - 买点/买点说明: 今日是否满足买入确认
      - 止损参考 / 建议股数 / 风险R / 仓位状态 (按 shadow 本金估算)
      - 止盈规则: 高点浮盈 >= trail_arm_pct 后, 回撤 trail_stop_pct 离场
    """
    bench = latest_index_momentum()
    params = effective_params()
    # 扫描侧用影子盘本金估算 M3, 无设置则 20 万展示口径
    try:
        equity = float(params.get("shadow_capital") or 0) or 200_000.0
    except (TypeError, ValueError):
        equity = 200_000.0
    max_pos = int(params.get("shadow_max_positions") or 0) or int(
        params.get("max_positions") or 10)
    if equity <= 25_000:
        max_pos = min(max_pos, 4)
    regime = latest_regime(ma_window=int(params.get("market_ma_window") or 60))
    regime_label = regime.get("label") or "UNKNOWN"

    rows = p5_candidates(indicators, name_map, ind_map,
                         benchmark_mom=bench, params=params,
                         equity=equity)[:params["hold_rank_buffer"]]
    out = []
    skip_n = int(params.get("skip_top_n", 0) or 0)
    for i, row in enumerate(rows):
        code = row[sf.COL_CODE]
        ind = indicators.get(code, {})
        ok, reason = buy_trigger(ind, params)
        price = safe_num(ind.get("price"))
        r = dict(row)
        r["排名"] = i + 1
        if i < skip_n:
            ok = False
            reason = f"排名前{skip_n} (过热区, 系统不买)"
        # 熊市弱分: 仅标记, 不从名单删除 (方便观察)
        if regime_label in ("BEAR_TREND", "HIGH_VOL_EVENT") and ok:
            allow, code_r = tr.regime_allows_new_entries(
                regime_label, score_weak=(safe_num(row.get(sf.COL_SCORE)) < 40))
            if not allow:
                ok = False
                reason = f"体制{regime_label}, 暂缓开仓"
        r["买点"] = "✓" if ok else "✗"
        r["买点说明"] = reason
        r["一手需"] = round(price * 100) if price > 0 else None
        r["止损参考"] = round(price * (1 + params["stop_loss_pct"] / 100), 2) if price > 0 else None
        r["止盈规则"] = (f"浮盈{params['trail_arm_pct']:.0f}%后回撤"
                        f"{abs(params['trail_stop_pct']):.0f}%离场")
        r = tr.enrich_scan_row_m3m4(
            r, ind, equity, params,
            max_positions=max_pos, regime_label=regime_label,
        )
        out.append(r)
    # 可买的排前面 (同组内保持 score 排序)
    out.sort(key=lambda x: (x["买点"] != "✓",))
    return out
