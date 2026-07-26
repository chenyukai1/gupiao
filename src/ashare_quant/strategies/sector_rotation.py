# -*- coding: utf-8 -*-
"""
板块轮动卫星策略: 上榜确认 → 小仓跟 → 退潮走

用主题 ETF 截面动量代替证监会粗行业 (C39 过大, 分不出半导体)。
每周交易日末对主题打分排名, 连续上榜确认后买入代表 ETF,
掉榜/动量退潮/破位后卖出。

与 P5 主仓、沪深300 定投隔离, 专做卫星主题仓。
回测见 sector_rotation_backtest.py。
"""

from __future__ import annotations

from collections import OrderedDict, defaultdict
from typing import Dict, List, Optional, Tuple

# 每个主题选 1~3 只长历史、流动性好的场内 ETF 作代表
# primary 优先作为持仓标的 (需 2024 前有足够日线)
THEME_UNIVERSE = [
    {
        "theme": "半导体芯片",
        # 优先 159813: 2026-07 无份额折算断点; 512480/159995/512760 在 7 月初有 ~2:1 断点, sina 未复权会污染动量
        "etfs": ["159813", "516350", "159995", "512480", "512760"],
        "primary": "159813",
        "keywords": ("芯片", "半导", "存储"),
    },
    {
        "theme": "证券",
        "etfs": ["512000", "512880", "159841"],
        "primary": "512000",
        "keywords": ("证券", "券商"),
    },
    {
        "theme": "白酒",
        "etfs": ["512690"],
        "primary": "512690",
        "keywords": ("酒", "白酒"),
    },
    {
        "theme": "军工",
        "etfs": ["512660", "512710", "512680"],
        "primary": "512660",
        "keywords": ("军工",),
    },
    {
        "theme": "新能源",
        "etfs": ["516160", "515030", "159875"],
        "primary": "516160",
        "keywords": ("新能源", "光伏", "锂电", "电池"),
    },
    {
        "theme": "医药",
        "etfs": ["512010", "159938", "512290"],
        "primary": "512010",
        "keywords": ("医药", "生物"),
    },
    {
        "theme": "消费",
        "etfs": ["159928", "510630"],
        "primary": "159928",
        "keywords": ("消费",),
    },
    {
        "theme": "银行",
        "etfs": ["512800", "512700"],
        "primary": "512800",
        "keywords": ("银行",),
    },
    {
        "theme": "有色",
        "etfs": ["512400", "159880"],
        "primary": "512400",
        "keywords": ("有色",),
    },
    {
        "theme": "煤炭",
        "etfs": ["515220"],
        "primary": "515220",
        "keywords": ("煤炭",),
    },
    {
        "theme": "计算机",
        "etfs": ["512720", "159998"],
        "primary": "512720",
        "keywords": ("计算机", "软件"),
    },
    {
        "theme": "通信",
        "etfs": ["515050", "159583"],
        "primary": "515050",
        "keywords": ("通信", "5G"),
    },
    {
        "theme": "传媒",
        "etfs": ["512980", "159805"],
        "primary": "512980",
        "keywords": ("传媒",),
    },
    {
        "theme": "机器人",
        "etfs": ["159530", "562500"],
        "primary": "159530",
        "keywords": ("机器人",),
    },
    {
        "theme": "红利",
        "etfs": ["510880", "515080"],
        "primary": "510880",
        "keywords": ("红利",),
    },
]

SR_PARAMS = {
    # 资金与仓位 (卫星仓口径)
    "capital": 20_000.0,
    "max_positions": 2,          # 双主题: 避免单仓卡在通信而错过半导体
    "position_fraction": 0.95,   # 动用总仓比例; 多仓时均分

    # 打分权重 (与 strategy_theme_track 同构)
    "w_mom20": 0.45,
    "w_mom60": 0.30,
    "w_mom5": 0.15,
    "w_day": 0.10,
    "vol_penalty": 0.15,
    # 上榜 / 确认
    "top_k": 4,                  # 热度进入前 K 才算上榜
    "confirm_weeks": 2,          # 连续上榜周数才买入 (2 周更快跟上主线)
    "min_heat": 3.0,             # 主题 heat 最低门槛 (避免阴跌时乱排)
    "min_mom20": 3.0,            # 入场 20 日动量
    "min_mom60": 0.0,            # 入场 60 日动量
    "min_mom5": -3.0,            # 近 5 日不能已经明显破位
    "require_above_ma": True,    # 代表 ETF 收盘站上均线
    "ma_window": 20,
    "max_pullback_from_5d_high": 12.0,  # 相对 5 日高点回撤过大不追入
    # 持有与退潮 (持有要宽松, 才能拿住半导体主升; 退潮靠动量/急跌)
    "keep_top_n": 12,            # 持有时几乎不因排名踢出 (主题池约15个)
    "fade_weeks": 3,             # 连续掉出 keep 的周数 → 退潮卖
    "fade_mom20": -18.0,         # 20 日动量退潮阈值 (放宽, 避免 11 月小波段下车)
    "fade_mom20_weeks": 2,       # 需连续两周动量退潮
    "break_ma_exit": True,       # 跌破均线且 mom20 足够弱才卖
    "break_ma_mom20": -15.0,     # 破均线卖出时 mom20 上限
    "min_hold_days": 5,          # 最短持有 (防刚买就抖出去)
    "crash_mom20": -20.0,        # 急跌 mom20: 忽略最短持有直接卖
    # 相对近 20 日高点的回撤 (捕捉 2026-07 那种急杀, mom20 尚未来得及转负很深)
    "peak_dd_20_exit": -18.0,
    # 默认关闭热度轮换: 轮换最容易把主线半导体换成短线热点
    # 双仓靠「确认买入 + 退潮卖出」自然换仓, 不主动踢掉仍强势的持仓
    "switch_enabled": False,
    "switch_heat_gap": 10.0,
    "switch_min_streak": 2,
    # 风控
    "stop_loss_pct": -20.0,      # 主题仓止损 (宽一点, 让主升回撤活下来)
    "trail_arm_pct": 50.0,       # 浮盈达到后启动跟踪 (主升途中别过早锁)
    "trail_stop_pct": -22.0,     # 从峰值回撤
    # 执行
    "rebalance_weekday": 4,      # 0=周一 ... 4=周五; 用当周最后一个交易日更稳
    "use_week_end": True,        # True=每周最后一个交易日发信号
    "market_code": "510300",
    "market_filter": False,      # 主题卫星默认可逆势; 需要时再开
    "market_ma_window": 60,
    "min_history_days": 80,
    "min_average_amount": 15_000_000,
    "liquidity_window": 20,
}


def theme_catalog() -> List[dict]:
    return [dict(x) for x in THEME_UNIVERSE]


def all_theme_etf_codes(themes: Optional[List[dict]] = None) -> List[str]:
    codes = []
    seen = set()
    for t in themes or THEME_UNIVERSE:
        for c in t.get("etfs") or []:
            if c not in seen:
                seen.add(c)
                codes.append(c)
        p = t.get("primary")
        if p and p not in seen:
            seen.add(p)
            codes.append(p)
    return codes


def week_key(date: str) -> Tuple[int, int]:
    import datetime as _dt
    iso = _dt.datetime.strptime(date, "%Y-%m-%d").isocalendar()
    return int(iso[0]), int(iso[1])


def week_end_dates(dates: List[str]) -> List[str]:
    """每个 ISO 周的最后一个交易日。"""
    weeks = OrderedDict()
    for d in dates:
        weeks[week_key(d)] = d
    return list(weeks.values())


def _avg(xs):
    return sum(xs) / len(xs) if xs else None


def _ret(closes, idx, n):
    if idx < n or closes[idx - n] <= 0:
        return None
    return (closes[idx] / closes[idx - n] - 1.0) * 100.0


def etf_features(bar: dict, idx: int, params: Optional[dict] = None) -> Optional[dict]:
    """单只 ETF 在 idx 日的动量/均线特征。"""
    p = {**SR_PARAMS, **(params or {})}
    if idx < 0 or idx >= len(bar["dates"]):
        return None
    closes = bar["closes"]
    close = closes[idx]
    if close <= 0:
        return None
    mom5 = _ret(closes, idx, 5)
    mom20 = _ret(closes, idx, 20)
    mom60 = _ret(closes, idx, 60)
    if mom20 is None and mom60 is None:
        return None
    m20 = mom20 if mom20 is not None else (mom60 or 0.0)
    m60 = mom60 if mom60 is not None else (mom20 or 0.0)
    m5 = mom5 if mom5 is not None else 0.0
    day = 0.0
    if idx >= 1 and closes[idx - 1] > 0:
        day = (close / closes[idx - 1] - 1.0) * 100.0

    ma_n = int(p.get("ma_window") or 20)
    ma = _avg(closes[idx - ma_n + 1:idx + 1]) if idx >= ma_n - 1 else None

    # 年化波动 (20日)
    rets = []
    for j in range(max(1, idx - 19), idx + 1):
        if closes[j - 1] > 0:
            rets.append(closes[j] / closes[j - 1] - 1.0)
    vol = None
    if rets:
        m = _avg(rets)
        vol = (sum((x - m) ** 2 for x in rets) / len(rets)) ** 0.5 * (252 ** 0.5) * 100

    heat = (
        float(p.get("w_mom20", 0.45)) * m20
        + float(p.get("w_mom60", 0.30)) * m60
        + float(p.get("w_mom5", 0.15)) * m5
        + float(p.get("w_day", 0.10)) * day
        - float(p.get("vol_penalty", 0.15)) * (vol or 0.0)
    )
    amounts = bar.get("amounts") or []
    liq_n = int(p.get("liquidity_window") or 20)
    avg_amt = None
    if amounts and idx >= liq_n - 1:
        avg_amt = _avg(amounts[idx - liq_n + 1:idx + 1])

    # 近 5 日最高价相对回撤 (防追高杀跌末端)
    window = closes[max(0, idx - 4):idx + 1]
    high5 = max(window) if window else close
    pullback_5d = (close / high5 - 1.0) * 100.0 if high5 > 0 else 0.0
    window20 = closes[max(0, idx - 19):idx + 1]
    high20 = max(window20) if window20 else close
    peak_dd_20 = (close / high20 - 1.0) * 100.0 if high20 > 0 else 0.0

    return {
        "date": bar["dates"][idx],
        "close": close,
        "mom5": m5,
        "mom20": m20,
        "mom60": m60,
        "day": day,
        "ma": ma,
        "above_ma": bool(ma and close > ma),
        "vol": vol,
        "heat": heat,
        "avg_amount": avg_amt,
        "pullback_5d": pullback_5d,
        "peak_dd_20": peak_dd_20,
    }


def bar_index(bar: dict, date: str) -> int:
    m = bar.get("date_to_idx")
    if m is not None:
        return m.get(date, -1)
    try:
        return bar["dates"].index(date)
    except ValueError:
        return -1


def score_themes(
    bars: dict,
    date: str,
    params: Optional[dict] = None,
    themes: Optional[List[dict]] = None,
    names: Optional[dict] = None,
) -> List[dict]:
    """
    计算 date 当日各主题热度, 返回按 heat 降序的列表。
    每项: theme, heat, rank, code(代表), name, mom20, mom60, above_ma, members...
    """
    p = {**SR_PARAMS, **(params or {})}
    names = names or {}
    min_hist = int(p.get("min_history_days") or 80)
    min_amt = float(p.get("min_average_amount") or 0)
    out = []

    for t in themes or THEME_UNIVERSE:
        theme = t["theme"]
        member_feats = []
        for code in t.get("etfs") or []:
            bar = bars.get(code)
            if not bar:
                continue
            idx = bar_index(bar, date)
            if idx < 0 or idx + 1 < min_hist:
                continue
            feat = etf_features(bar, idx, p)
            if not feat:
                continue
            if min_amt and feat.get("avg_amount") is not None and feat["avg_amount"] < min_amt:
                continue
            member_feats.append({"code": code, "name": names.get(code, code), **feat})

        if not member_feats:
            continue

        # 主题热度: 成员 heat 的最大值 (领涨代表), 并记录最强标的
        # 剔除近 5 日出现单日 |涨跌|>35% 的成员 (份额折算/坏数据)
        clean = []
        for m in member_feats:
            code = m["code"]
            bar = bars.get(code)
            idx = bar_index(bar, date) if bar else -1
            bad = False
            if bar and idx >= 1:
                for j in range(max(1, idx - 5), idx + 1):
                    prev = bar["closes"][j - 1]
                    if prev > 0 and abs(bar["closes"][j] / prev - 1) > 0.35:
                        bad = True
                        break
            if not bad:
                clean.append(m)
        if not clean:
            continue
        member_feats = clean

        best = max(member_feats, key=lambda x: x["heat"])
        # primary 优先 (流动性/数据质量更好), 除非明显弱于 best
        primary = t.get("primary")
        trade = best
        for m in member_feats:
            if m["code"] == primary:
                if m["heat"] >= best["heat"] * 0.55:
                    trade = m
                break

        heat = best["heat"]  # 排名用最强成员
        out.append({
            "theme": theme,
            "heat": heat,
            "code": trade["code"],
            "name": trade.get("name") or trade["code"],
            "close": trade["close"],
            "mom5": trade["mom5"],
            "mom20": trade["mom20"],
            "mom60": trade["mom60"],
            "above_ma": trade["above_ma"],
            "ma": trade["ma"],
            "pullback_5d": trade.get("pullback_5d"),
            "peak_dd_20": trade.get("peak_dd_20"),
            "best_code": best["code"],
            "best_heat": best["heat"],
            "n_members": len(member_feats),
            "members": member_feats,
        })

    out.sort(key=lambda x: -x["heat"])
    for i, row in enumerate(out, 1):
        row["rank"] = i
    return out


def market_ok(bars: dict, date: str, params: Optional[dict] = None) -> bool:
    p = {**SR_PARAMS, **(params or {})}
    if not p.get("market_filter"):
        return True
    code = p.get("market_code") or "510300"
    bar = bars.get(code)
    if not bar:
        return True
    idx = bar_index(bar, date)
    ma_n = int(p.get("market_ma_window") or 60)
    if idx < ma_n:
        return True
    ma = _avg(bar["closes"][idx - ma_n + 1:idx + 1])
    return bool(ma and bar["closes"][idx] > ma)


class SectorRotationEngine:
    """
    周频状态机:
      streak[theme] = 连续上榜周数
      fade_streak[theme] = 连续掉出 keep 区周数
      mom_fade_streak[theme]
    信号日给出 buys / sells, 执行层次日开盘成交。
    """

    def __init__(self, params: Optional[dict] = None, themes: Optional[List[dict]] = None):
        self.params = {**SR_PARAMS, **(params or {})}
        self.themes = themes or theme_catalog()
        self.streak = defaultdict(int)          # 上榜连续周
        self.fade_streak = defaultdict(int)     # 掉出 keep 连续周
        self.mom_fade_streak = defaultdict(int)
        self.last_rank = {}                     # theme -> last rank
        self.history = []                       # 每周快照
        self.confirmed = set()                  # 当前已确认可跟的主题

    def reset(self):
        self.streak.clear()
        self.fade_streak.clear()
        self.mom_fade_streak.clear()
        self.last_rank.clear()
        self.history.clear()
        self.confirmed.clear()

    def on_week(
        self,
        date: str,
        bars: dict,
        held_themes: Optional[Dict[str, str]] = None,
        names: Optional[dict] = None,
    ) -> dict:
        """
        held_themes: {theme: etf_code} 当前持仓
        返回 {
          date, ranked, buys:[{theme,code,...}], sells:[{theme,code,reason}],
          confirmed, snapshot
        }
        """
        p = self.params
        held_themes = held_themes or {}
        ranked = score_themes(bars, date, p, self.themes, names=names)
        rank_map = {r["theme"]: r for r in ranked}
        top_k = int(p.get("top_k") or 4)
        keep_n = int(p.get("keep_top_n") or 6)
        confirm_n = int(p.get("confirm_weeks") or 3)
        fade_n = int(p.get("fade_weeks") or 2)
        fade_mom = float(p.get("fade_mom20") or -8.0)
        fade_mom_w = int(p.get("fade_mom20_weeks") or 1)
        min_heat = float(p.get("min_heat") or 0.0)

        # 更新 streak
        on_board = set()
        for r in ranked:
            th = r["theme"]
            self.last_rank[th] = r["rank"]
            if r["rank"] <= top_k and r["heat"] >= min_heat:
                self.streak[th] = self.streak.get(th, 0) + 1
                on_board.add(th)
            else:
                self.streak[th] = 0

            if r["rank"] > keep_n:
                self.fade_streak[th] = self.fade_streak.get(th, 0) + 1
            else:
                self.fade_streak[th] = 0

            if r["mom20"] is not None and r["mom20"] < fade_mom:
                self.mom_fade_streak[th] = self.mom_fade_streak.get(th, 0) + 1
            else:
                self.mom_fade_streak[th] = 0

            if self.streak[th] >= confirm_n:
                self.confirmed.add(th)
            # 掉出 keep 很久则取消确认资格
            if self.fade_streak[th] >= fade_n + 1:
                self.confirmed.discard(th)

        # 完全没出现在 ranked 的持仓主题, 当作掉榜
        for th in list(held_themes.keys()):
            if th not in rank_map:
                self.fade_streak[th] = self.fade_streak.get(th, 0) + 1
                self.streak[th] = 0

        sells = []
        buys = []
        mkt_ok = market_ok(bars, date, p)
        crash_mom = float(p.get("crash_mom20") or -15.0)

        def entry_ok(r):
            if r["heat"] < min_heat:
                return False
            if r["mom20"] is not None and r["mom20"] < float(p.get("min_mom20") or 0):
                return False
            if r["mom60"] is not None and r["mom60"] < float(p.get("min_mom60") or -999):
                return False
            if r.get("mom5") is not None and r["mom5"] < float(p.get("min_mom5") or -999):
                return False
            if p.get("require_above_ma") and not r.get("above_ma"):
                return False
            pb = r.get("pullback_5d")
            max_pb = float(p.get("max_pullback_from_5d_high") or 99)
            # pullback_5d 是负数回撤; 低于 -max_pb 表示相对 5 日高点跌太多
            if pb is not None and pb < -abs(max_pb):
                return False
            return True

        # --- 退潮卖 ---
        for th, code in held_themes.items():
            r = rank_map.get(th)
            reasons = []
            force_crash = bool(r and r.get("mom20") is not None and r["mom20"] <= crash_mom)
            peak_dd_lvl = float(p.get("peak_dd_20_exit") or -99)
            peak_crash = bool(
                r and r.get("peak_dd_20") is not None and r["peak_dd_20"] <= peak_dd_lvl
            )
            if self.fade_streak.get(th, 0) >= fade_n:
                reasons.append(f"掉榜退潮({self.fade_streak[th]}周)")
            if self.mom_fade_streak.get(th, 0) >= fade_mom_w:
                reasons.append(f"动量退潮mom20={r['mom20']:.1f}" if r else "动量退潮")
            break_lvl = float(p.get("break_ma_mom20") or 0.0)
            if p.get("break_ma_exit") and r and (not r.get("above_ma")) and (
                r.get("mom20") is not None and r["mom20"] < break_lvl
            ):
                reasons.append(f"破均线+mom20={r['mom20']:.1f}")
            if force_crash:
                reasons.append(f"急跌mom20={r['mom20']:.1f}")
            if peak_crash:
                reasons.append(f"高点回撤{r['peak_dd_20']:.1f}%")
                force_crash = True  # 急杀允许无视 min_hold
            if reasons:
                sells.append({
                    "theme": th,
                    "code": code,
                    "reason": "+".join(reasons),
                    "rank": r["rank"] if r else None,
                    "heat": r["heat"] if r else None,
                    "mom20": r["mom20"] if r else None,
                    "force": force_crash,  # 回测可忽略 min_hold
                })

        held_after_sell = {th: c for th, c in held_themes.items()
                           if th not in {s["theme"] for s in sells}}

        # --- 候选: 上榜确认 ---
        candidates = []
        for r in ranked:
            th = r["theme"]
            if th in held_after_sell:
                continue
            if self.streak.get(th, 0) < confirm_n:
                continue
            if r["rank"] > top_k:
                continue
            if not entry_ok(r):
                continue
            candidates.append(r)
        candidates.sort(
            key=lambda x: (
                0 if x["theme"] in self.confirmed else 1,
                -x["heat"],
            )
        )

        # --- 轮换: 持仓满时切到更强确认主题 ---
        max_pos = int(p.get("max_positions") or 1)
        if (
            p.get("switch_enabled", True)
            and candidates
            and len(held_after_sell) >= max_pos
            and mkt_ok
        ):
            switch_gap = float(p.get("switch_heat_gap") or 3.0)
            switch_streak = int(p.get("switch_min_streak") or confirm_n)
            # 当前持仓中最弱 (rank 最大 / heat 最小)
            held_rows = []
            for th, code in held_after_sell.items():
                r = rank_map.get(th)
                if r:
                    held_rows.append(r)
                else:
                    held_rows.append({
                        "theme": th, "code": code, "heat": -999, "rank": 99, "mom20": None,
                    })
            weakest = max(held_rows, key=lambda x: (x.get("rank") or 99, -(x.get("heat") or -999)))
            best = candidates[0]
            # 热度明显更强即可轮换 (不要求 rank 严格更前, 避免双强时卡死)
            if (
                self.streak.get(best["theme"], 0) >= switch_streak
                and best["heat"] >= (weakest.get("heat") or -999) + switch_gap
                and best["rank"] <= top_k
            ):
                sells.append({
                    "theme": weakest["theme"],
                    "code": held_after_sell[weakest["theme"]],
                    "reason": f"轮换至{best['theme']}(heat{best['heat']:.1f}>持仓{weakest.get('heat', 0):.1f})",
                    "rank": weakest.get("rank"),
                    "heat": weakest.get("heat"),
                    "mom20": weakest.get("mom20"),
                    "force": False,
                })
                held_after_sell = {th: c for th, c in held_after_sell.items()
                                   if th != weakest["theme"]}

        # --- 买入 ---
        slots = max_pos - len(held_after_sell)
        if slots > 0 and mkt_ok:
            for r in candidates[:slots]:
                if r["theme"] in held_after_sell:
                    continue
                if r["theme"] in {s["theme"] for s in sells}:
                    continue
                buys.append({
                    "theme": r["theme"],
                    "code": r["code"],
                    "name": r["name"],
                    "reason": f"上榜确认{self.streak[r['theme']]}周/rank{r['rank']}",
                    "rank": r["rank"],
                    "heat": r["heat"],
                    "mom20": r["mom20"],
                    "mom60": r["mom60"],
                    "streak": self.streak[r["theme"]],
                })

        snap = {
            "date": date,
            "top": [
                {
                    "rank": r["rank"],
                    "theme": r["theme"],
                    "code": r["code"],
                    "heat": round(r["heat"], 2),
                    "mom20": round(r["mom20"], 2) if r["mom20"] is not None else None,
                    "streak": self.streak.get(r["theme"], 0),
                }
                for r in ranked[:10]
            ],
            "confirmed": sorted(self.confirmed),
            "held": dict(held_themes),
        }
        self.history.append(snap)

        return {
            "date": date,
            "ranked": ranked,
            "buys": buys,
            "sells": sells,
            "confirmed": sorted(self.confirmed),
            "streak": dict(self.streak),
            "fade_streak": dict(self.fade_streak),
            "market_ok": mkt_ok,
            "snapshot": snap,
        }


def describe_params(params: Optional[dict] = None) -> str:
    p = {**SR_PARAMS, **(params or {})}
    return (
        f"top_k={p['top_k']} confirm={p['confirm_weeks']}w keep={p['keep_top_n']} "
        f"fade={p['fade_weeks']}w fade_mom20={p['fade_mom20']} "
        f"stop={p['stop_loss_pct']}% trail={p['trail_arm_pct']}/{p['trail_stop_pct']} "
        f"max_pos={p['max_positions']}"
    )
