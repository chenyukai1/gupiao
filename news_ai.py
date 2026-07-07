"""
个股新闻 + AI 利好利空分析 (news_ai.py)

数据源: AKShare 东方财富新闻搜索 (免费无Key)
  - 个股新闻: 按代码搜
  - 行业新闻: 按行业关键词搜 (覆盖板块/宏观联动, 如"算力过剩拖累全行业"类消息)

AI 分析 (可选): OpenAI 兼容接口 (DeepSeek / Kimi / 通义 / GLM 等均可)
  - 配置文件 ai_config.json (不入库):
      {"api_key": "YOUR_API_KEY_HERE", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"}
  - 未配置时自动退回关键词规则打分 (利好/利空词表), 功能可用但无深度推理

输出: 新闻列表(带利好/利空标签) + 综合情绪 + 操作提示 (预警卖出/关注买入/观望)
"""

import os
import json
import time
import threading

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
AI_CONFIG_PATH = os.path.join(BASE_DIR, "ai_config.json")

# 缓存: {key: (timestamp, result)}  15分钟
_CACHE = {}
_CACHE_TTL = 900
_LOCK = threading.Lock()

POS_WORDS = ["中标", "签约", "合作", "增持", "回购", "预增", "净利增", "涨价", "突破",
             "获批", "中选", "分红", "订单", "扩产", "新高", "政策支持", "利好",
             "战略协议", "增长", "翻倍", "超预期", "加码", "景气"]
NEG_WORDS = ["减持", "质押", "诉讼", "处罚", "立案", "亏损", "预亏", "下滑", "降价",
             "解禁", "违规", "退市", "商誉减值", "停产", "事故", "利空", "被查",
             "警示", "终止", "低于预期", "过剩", "暴跌", "大跌", "下调"]


def _load_ai_config():
    try:
        with open(AI_CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
        if cfg.get("api_key") and cfg.get("base_url") and cfg.get("model"):
            return cfg
    except Exception:
        pass
    return None


def ai_configured():
    return _load_ai_config() is not None


# ==================== 新闻抓取 ====================

def _fetch_news_keyword(keyword, limit=10):
    """东方财富新闻搜索, 返回 [{title, content, time, source, url}]"""
    import akshare as ak
    try:
        df = ak.stock_news_em(symbol=keyword)
    except Exception:
        return []
    items = []
    for _, r in df.head(limit).iterrows():
        items.append({
            "title": str(r.get("新闻标题", ""))[:120],
            "content": str(r.get("新闻内容", ""))[:200],
            "time": str(r.get("发布时间", ""))[:16],
            "source": str(r.get("文章来源", "")),
            "url": str(r.get("新闻链接", "")),
        })
    return items


def _keyword_tag(text):
    """关键词规则打标 (无AI时的兜底)"""
    pos = sum(1 for w in POS_WORDS if w in text)
    neg = sum(1 for w in NEG_WORDS if w in text)
    if pos > neg:
        return "利好"
    if neg > pos:
        return "利空"
    return "中性"


# ==================== AI 分析 ====================

def _ai_analyze(stock_desc, news_items):
    """调用 OpenAI 兼容接口分析新闻; 失败返回 None"""
    cfg = _load_ai_config()
    if not cfg or not news_items:
        return None
    import requests

    news_text = "\n".join(
        f"{i+1}. [{n['time']}] {n['title']} — {n['content'][:100]}"
        for i, n in enumerate(news_items))
    prompt = f"""你是A股分析师。分析以下关于 {stock_desc} 的新闻, 判断对该股票的影响。
注意行业/宏观联动: 即使新闻不直接提到该公司, 板块性利空(如产能过剩/政策收紧/海外巨头砍单)也要计入。

新闻列表:
{news_text}

只输出 JSON (不要其他文字):
{{"overall": "利好|利空|中性", "score": -100到100的整数,
 "summary": "50字以内的综合判断",
 "action": "预警卖出|注意风险|观望|关注买入",
 "items": [{{"idx": 1, "tag": "利好|利空|中性"}}, ...]}}"""

    try:
        resp = requests.post(
            cfg["base_url"].rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {cfg['api_key']}"},
            json={"model": cfg["model"], "temperature": 0.2,
                  "messages": [{"role": "user", "content": prompt}]},
            timeout=40)
        resp.raise_for_status()
        text = resp.json()["choices"][0]["message"]["content"].strip()
        # 剥掉可能的 ```json 包裹
        if text.startswith("```"):
            text = text.split("```")[1].lstrip("json").strip()
        return json.loads(text)
    except Exception as e:
        print(f"  [新闻AI] 分析失败: {e}")
        return None


# ==================== 入口 ====================

def analyze_stock_news(code, name, industry):
    """个股+行业新闻抓取与分析 (带15分钟缓存)

    返回: {news: [...], aggregate: {...}, ai: {...}|None, hint: str, ai_enabled: bool}
    """
    key = f"{code}"
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < _CACHE_TTL:
            return hit[1]

    num = code.split(".")[-1] if "." in code else code
    stock_news = _fetch_news_keyword(num, limit=8)
    for n in stock_news:
        n["scope"] = "个股"
    industry_news = []
    ind_kw = (industry or "")[:4]
    if ind_kw:
        industry_news = _fetch_news_keyword(ind_kw, limit=5)
        for n in industry_news:
            n["scope"] = "行业"
    news = stock_news + industry_news

    # 关键词兜底打标
    for n in news:
        n["tag"] = _keyword_tag(n["title"] + n["content"])

    # AI 深度分析 (可选)
    ai = _ai_analyze(f"{name}({code}), 所属行业: {industry}", news)
    if ai and isinstance(ai.get("items"), list):
        for it in ai["items"]:
            idx = (it.get("idx") or 0) - 1
            if 0 <= idx < len(news) and it.get("tag") in ("利好", "利空", "中性"):
                news[idx]["tag"] = it["tag"]

    pos = sum(1 for n in news if n["tag"] == "利好")
    neg = sum(1 for n in news if n["tag"] == "利空")
    aggregate = {"利好": pos, "利空": neg, "中性": len(news) - pos - neg}

    if ai:
        hint = f"{ai.get('overall', '中性')} | {ai.get('action', '观望')} — {ai.get('summary', '')}"
    elif neg >= 3 and neg > pos * 2:
        hint = "利空偏多 | 注意风险 (关键词规则, 建议配置AI深度分析)"
    elif pos >= 3 and pos > neg * 2:
        hint = "利好偏多 | 可关注 (关键词规则)"
    else:
        hint = "消息面平稳 | 观望 (关键词规则)"

    result = {"news": news, "aggregate": aggregate, "ai": ai,
              "hint": hint, "ai_enabled": ai is not None}
    with _LOCK:
        _CACHE[key] = (now, result)
    return result
