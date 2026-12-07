from __future__ import annotations

import json
import re
from typing import Any

from .models import PolymarketEvent, PolymarketOutcome

_SYSTEM_PROMPT = """你是一个金融行情标的识别助手。用户会输入非标准名称、俗称、板块/概念合集或模糊金融描述。
请将其解析为一个或多个标准金融标的，并严格只返回一行合法 JSON（不要输出解释、不要使用 Markdown）：
{"targets": [{"symbol": "标准代码或名称", "market": "crypto|cn|hk|us|index", "contract_type": "spot|perp"}]}

规则：
1. 单个标的：
   - "数字黄金" -> {"targets":[{"symbol":"BTC","market":"crypto","contract_type":"spot"}]}
   - "水果公司" -> {"targets":[{"symbol":"AAPL","market":"us","contract_type":"spot"}]}
   - "宇宙行" -> {"targets":[{"symbol":"601398","market":"cn","contract_type":"spot"}]}
   - "鹅厂" -> {"targets":[{"symbol":"00700","market":"hk","contract_type":"spot"}]}
2. 多个/合集标的（如板块代表、知名组合，最多返回12个）：
   - "美股七巨头" -> {"targets":[{"symbol":"AAPL","market":"us","contract_type":"spot"},{"symbol":"MSFT","market":"us","contract_type":"spot"},{"symbol":"NVDA","market":"us","contract_type":"spot"},{"symbol":"GOOGL","market":"us","contract_type":"spot"},{"symbol":"AMZN","market":"us","contract_type":"spot"},{"symbol":"META","market":"us","contract_type":"spot"},{"symbol":"TSLA","market":"us","contract_type":"spot"}]}
   - "三大指数" -> {"targets":[{"symbol":"上证指数","market":"index","contract_type":"spot"},{"symbol":"深证成指","market":"index","contract_type":"spot"},{"symbol":"创业板指","market":"index","contract_type":"spot"}]}
3. 若用户提到合约或永续，对应标的 contract_type 为 "perp"，否则为 "spot"。
4. 如果完全无法判断为金融标的，返回 {"targets": []}。"""


def _extract_json_object(text: str) -> dict[str, Any] | None:
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        pass

    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _normalize_target(item: Any) -> dict[str, str] | None:
    if not isinstance(item, dict):
        return None
    symbol = item.get("symbol")
    if not symbol or not isinstance(symbol, str) or not symbol.strip():
        return None
    market = str(item.get("market") or "crypto").lower().strip()
    if market not in ("crypto", "cn", "hk", "us", "index"):
        market = "crypto"
    contract_type = str(item.get("contract_type") or "spot").lower().strip()
    if market != "crypto" or contract_type not in ("spot", "perp"):
        contract_type = "spot"
    return {
        "symbol": symbol.strip(),
        "market": market,
        "contract_type": contract_type,
    }


class LLMTargetResolver:
    """Resolves ambiguous or multi-target queries using a configured AstrBot LLM provider."""

    MAX_TARGETS = 12

    def __init__(self, context: Any, provider_id: str) -> None:
        self.context = context
        self.provider_id = provider_id.strip()

    async def resolve(self, query: str) -> list[dict[str, str]]:
        if not self.provider_id or not query.strip():
            return []

        try:
            resp = await self.context.llm_generate(
                chat_provider_id=self.provider_id,
                prompt=f"请识别用户输入对应的金融标的：{query.strip()}",
                system_prompt=_SYSTEM_PROMPT,
                temperature=0.1,
                max_tokens=400,
            )
        except Exception:
            return []

        raw_text = _extract_response_text(resp)
        if not raw_text:
            return []

        data = _extract_json_object(raw_text)
        if not data:
            return []

        raw_list: list[Any]
        if isinstance(data.get("targets"), list):
            raw_list = data["targets"]
        elif "symbol" in data:
            raw_list = [data]
        else:
            return []

        targets: list[dict[str, str]] = []
        seen: set[tuple[str, str, str]] = set()
        for entry in raw_list:
            normalized = _normalize_target(entry)
            if not normalized:
                continue
            key = (
                normalized["market"],
                normalized["symbol"].upper(),
                normalized["contract_type"],
            )
            if key in seen:
                continue
            seen.add(key)
            targets.append(normalized)
            if len(targets) >= self.MAX_TARGETS:
                break

        return targets


def _extract_response_text(resp: Any) -> str:
    if isinstance(resp, str):
        return resp.strip()
    if resp is not None and hasattr(resp, "completion_text"):
        return str(resp.completion_text or "").strip()
    return ""


def extract_fallback_poly_queries(user_query: str) -> list[str]:
    """Extract fallback English/ASCII keywords plus raw query when LLM is unavailable."""
    raw = user_query.strip()
    if not raw:
        return []
    ascii_tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9._-]*", raw)
    candidates: list[str] = []
    if ascii_tokens:
        candidates.append(" ".join(ascii_tokens))
    candidates.append(raw)

    deduped: list[str] = []
    seen: set[str] = set()
    for item in candidates:
        key = item.lower()
        if key not in seen:
            seen.add(key)
            deduped.append(item)
    return deduped


_POLY_QUERY_PROMPT = """你是一个 Polymarket 预测市场检索助手。用户会用中文或中英混杂描述想查询的预测事件。
请提取 1 到 3 组最适合在 Polymarket（英文站点）搜索的简短英文关键词，并严格只返回一行合法 JSON（不要解释、不要 Markdown）：
{"queries": ["English query 1", "English query 2"]}

示例：
- "DeepSeek模型flash发布时间" -> {"queries": ["DeepSeek Flash", "DeepSeek"]}
- "今年美联储会降息几次" -> {"queries": ["Fed rate cut", "Federal Reserve"]}
- "比特币年底能到10万吗" -> {"queries": ["Bitcoin 100k", "Bitcoin"]}"""

_POLY_TRANSLATE_PROMPT = """你是一个英文事件概率信息整理与翻译助手。
给定用户的原始查询和若干候选英文事件（带 index 编号），请从中挑选最相关的事件（最多按要求数量返回），并将事件标题和选项标签翻译成简洁自然的中文。
严格只返回一行合法 JSON（不要解释、不要 Markdown）：
{"selected": [{"index": 0, "title_zh": "中文标题", "outcomes_zh": ["选项1中文", "选项2中文"]}]}

要求：
1. index 必须来自输入候选列表中的真实 index，按相关性从高到低排序。
2. outcomes_zh 的长度和顺序必须与对应候选事件的 outcomes 完全一致（例如 "Yes" -> "是"，"No" -> "否"，"Other" -> "其他"，"December 31" -> "12月31日前"）。
3. 标题尽量简明自然，去掉冗余后缀但保留核心时间/条件，避免使用「盘口」「下注」「预测市场」等词。
4. 专有名词规范统一：常见大厂可用通用中文名（如 Google -> 谷歌、Alibaba -> 阿里巴巴、ByteDance -> 字节跳动、Microsoft -> 微软、Nvidia -> 英伟达、Tencent -> 腾讯、Xiaomi -> 小米、Baidu -> 百度、Z.ai -> 智谱 (Z.ai)、Moonshot -> 月之暗面、SpaceXAI -> xAI），国际科技公司及模型代号保留英文原名（如 OpenAI、Anthropic、Meta、DeepSeek、Mistral、gemini-4-carbon-high 等），不要生硬直译模型代号。"""


class PolymarketLLMHelper:
    """Extracts English search queries and translates Polymarket events to Chinese."""

    def __init__(self, context: Any, provider_id: str) -> None:
        self.context = context
        self.provider_id = provider_id.strip()

    async def extract_search_queries(self, user_query: str) -> list[str]:
        fallback = extract_fallback_poly_queries(user_query)
        if not self.provider_id or not user_query.strip():
            return fallback

        try:
            resp = await self.context.llm_generate(
                chat_provider_id=self.provider_id,
                prompt=f"请提取 Polymarket 英文搜索关键词：{user_query.strip()}",
                system_prompt=_POLY_QUERY_PROMPT,
                temperature=0.1,
                max_tokens=200,
            )
        except Exception:
            return fallback

        raw_text = _extract_response_text(resp)
        data = _extract_json_object(raw_text) if raw_text else None
        raw_queries = data.get("queries") if isinstance(data, dict) else None
        if not isinstance(raw_queries, list):
            return fallback

        queries: list[str] = []
        seen: set[str] = set()
        for q in raw_queries:
            if not isinstance(q, str):
                continue
            cleaned = q.strip()
            if not cleaned:
                continue
            key = cleaned.lower()
            if key not in seen:
                seen.add(key)
                queries.append(cleaned)
            if len(queries) >= 3:
                break

        return queries or fallback

    async def curate_and_translate(
        self,
        user_query: str,
        events: list[PolymarketEvent],
        max_events: int = 3,
    ) -> tuple[list[PolymarketEvent], bool]:
        if not events:
            return [], False
        if not self.provider_id:
            return events[:max_events], False

        candidates = [
            {
                "index": idx,
                "title": ev.title,
                "closed": ev.closed,
                "volume": round(ev.volume, 2),
                "outcomes": [o.label for o in ev.outcomes],
            }
            for idx, ev in enumerate(events)
        ]
        prompt = (
            f"用户查询：{user_query.strip()}\n"
            f"最多选择 {max_events} 个最相关盘口。\n"
            f"候选盘口 JSON：{json.dumps(candidates, ensure_ascii=False)}"
        )

        try:
            resp = await self.context.llm_generate(
                chat_provider_id=self.provider_id,
                prompt=prompt,
                system_prompt=_POLY_TRANSLATE_PROMPT,
                temperature=0.1,
                max_tokens=800,
            )
        except Exception:
            return events[:max_events], False

        raw_text = _extract_response_text(resp)
        data = _extract_json_object(raw_text) if raw_text else None
        selected_raw = data.get("selected") if isinstance(data, dict) else None
        if not isinstance(selected_raw, list) or not selected_raw:
            return events[:max_events], False

        result: list[PolymarketEvent] = []
        seen_idx: set[int] = set()
        for entry in selected_raw:
            if not isinstance(entry, dict):
                continue
            idx = entry.get("index")
            if not isinstance(idx, int) or idx < 0 or idx >= len(events) or idx in seen_idx:
                continue
            seen_idx.add(idx)

            src_ev = events[idx]
            title_zh = str(entry.get("title_zh") or "").strip()
            outcomes_zh = entry.get("outcomes_zh")
            use_outcomes_zh = (
                isinstance(outcomes_zh, list)
                and len(outcomes_zh) == len(src_ev.outcomes)
                and all(isinstance(x, str) and x.strip() for x in outcomes_zh)
            )

            new_outcomes = [
                PolymarketOutcome(
                    label=str(outcomes_zh[i]).strip() if use_outcomes_zh else o.label,
                    probability=o.probability,
                    closed=o.closed,
                    volume=o.volume,
                    token_id=o.token_id,
                    history=list(o.history),
                )
                for i, o in enumerate(src_ev.outcomes)
            ]
            result.append(
                PolymarketEvent(
                    event_id=src_ev.event_id,
                    title=src_ev.title,
                    slug=src_ev.slug,
                    volume=src_ev.volume,
                    active=src_ev.active,
                    closed=src_ev.closed,
                    outcomes=new_outcomes,
                    translated_title=title_zh,
                )
            )
            if len(result) >= max_events:
                break

        if not result:
            return events[:max_events], False
        result.sort(key=lambda ev: ev.volume, reverse=True)
        return result, True
