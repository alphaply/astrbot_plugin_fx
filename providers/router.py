from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, TypeVar

from astrbot.api import logger

from ..models import QuoteResult, WatchlistItem
from .crypto import CryptoProvider, normalize_crypto_symbol
from .equity import EquityProvider

if TYPE_CHECKING:
    from ..llm_resolver import LLMTargetResolver

_T = TypeVar("_T")
_R = TypeVar("_R")


# Common aliases mapped directly to deterministic symbols or EastMoney secids
BUILTIN_ALIASES: dict[str, tuple[str, str, str]] = {
    # Crypto aliases: (query_target, market, contract_type)
    "大饼": ("BTC", "crypto", "spot"),
    "比特币": ("BTC", "crypto", "spot"),
    "二饼": ("ETH", "crypto", "spot"),
    "以太坊": ("ETH", "crypto", "spot"),
    "以太": ("ETH", "crypto", "spot"),
    "索拉纳": ("SOL", "crypto", "spot"),
    "币安币": ("BNB", "crypto", "spot"),
    "泰达金": ("XAUT", "crypto", "spot"),
    "黄金": ("XAUT", "crypto", "spot"),
    "现货黄金": ("XAUT", "crypto", "spot"),
    "狗狗币": ("DOGE", "crypto", "spot"),
    "瑞波币": ("XRP", "crypto", "spot"),
    # Equity / Index aliases: (secid, market, display_name)
    "大a": ("1.000001", "index", "上证指数"),
    "沪指": ("1.000001", "index", "上证指数"),
    "上证": ("1.000001", "index", "上证指数"),
    "上证指数": ("1.000001", "index", "上证指数"),
    "深成指": ("0.399001", "index", "深证成指"),
    "深证成指": ("0.399001", "index", "深证成指"),
    "创业板": ("0.399006", "index", "创业板指"),
    "创业板指": ("0.399006", "index", "创业板指"),
    "沪深300": ("1.000300", "index", "沪深300"),
    "csi300": ("1.000300", "index", "沪深300"),
    "科创50": ("1.000688", "index", "科创50"),
    "恒指": ("100.HSI", "index", "恒生指数"),
    "恒生指数": ("100.HSI", "index", "恒生指数"),
    "hsi": ("100.HSI", "index", "恒生指数"),
    "纳指": ("100.NDX", "index", "纳斯达克"),
    "纳斯达克": ("100.NDX", "index", "纳斯达克"),
    "纳斯达克100": ("100.NDX", "index", "纳斯达克"),
    "ndx": ("100.NDX", "index", "纳斯达克"),
    "标普": ("100.SPX", "index", "标普500"),
    "标普500": ("100.SPX", "index", "标普500"),
    "spx": ("100.SPX", "index", "标普500"),
    "日经": ("100.N225", "index", "日经225"),
    "日经225": ("100.N225", "index", "日经225"),
    "n225": ("100.N225", "index", "日经225"),
    "富时": ("100.FTSE", "index", "富时100"),
    "富士": ("100.FTSE", "index", "富时100"),
    "富时100": ("100.FTSE", "index", "富时100"),
    "英国富时": ("100.FTSE", "index", "富时100"),
    "英国富时100": ("100.FTSE", "index", "富时100"),
    "ftse": ("100.FTSE", "index", "富时100"),
    "富时a50": ("100.XIN9", "index", "富时中国A50"),
    "富时中国a50": ("100.XIN9", "index", "富时中国A50"),
    "a50": ("100.XIN9", "index", "富时中国A50"),
    # Forex & DXY aliases: (secid, market, display_name)
    "usdjpy": ("119.USDJPY", "forex", "美元兑日元"),
    "美日": ("119.USDJPY", "forex", "美元兑日元"),
    "美日汇率": ("119.USDJPY", "forex", "美元兑日元"),
    "美元日元": ("119.USDJPY", "forex", "美元兑日元"),
    "美元兑日元": ("119.USDJPY", "forex", "美元兑日元"),
    "usdcnh": ("120.USDCNH", "forex", "离岸人民币"),
    "离岸人民币": ("120.USDCNH", "forex", "离岸人民币"),
    "离岸汇率": ("120.USDCNH", "forex", "离岸人民币"),
    "usdcny": ("119.USDCNY", "forex", "美元兑人民币"),
    "人民币汇率": ("119.USDCNY", "forex", "美元兑人民币"),
    "美元兑人民币": ("119.USDCNY", "forex", "美元兑人民币"),
    "在岸人民币": ("119.USDCNY", "forex", "美元兑人民币"),
    "eurusd": ("119.EURUSD", "forex", "欧元兑美元"),
    "欧美": ("119.EURUSD", "forex", "欧元兑美元"),
    "欧美汇率": ("119.EURUSD", "forex", "欧元兑美元"),
    "欧元兑美元": ("119.EURUSD", "forex", "欧元兑美元"),
    "gbpusd": ("119.GBPUSD", "forex", "英镑兑美元"),
    "镑美": ("119.GBPUSD", "forex", "英镑兑美元"),
    "镑美汇率": ("119.GBPUSD", "forex", "英镑兑美元"),
    "英镑兑美元": ("119.GBPUSD", "forex", "英镑兑美元"),
    "eurcny": ("119.EURCNY", "forex", "欧元兑人民币"),
    "欧元兑人民币": ("119.EURCNY", "forex", "欧元兑人民币"),
    "jpycny": ("119.JPYCNY", "forex", "日元兑人民币"),
    "日元兑人民币": ("119.JPYCNY", "forex", "日元兑人民币"),
    "hkdcny": ("119.HKDCNY", "forex", "港元兑人民币"),
    "港元兑人民币": ("119.HKDCNY", "forex", "港元兑人民币"),
    "港币兑人民币": ("119.HKDCNY", "forex", "港元兑人民币"),
    "dxy": ("100.UDI", "index", "美元指数"),
    "udi": ("100.UDI", "index", "美元指数"),
    "美元指数": ("100.UDI", "index", "美元指数"),
}

KNOWN_CRYPTO_SYMBOLS = {
    "BTC", "ETH", "SOL", "BNB", "XAUT", "PAXG", "XRP", "DOGE", "ADA", "AVAX",
    "DOT", "LINK", "UNI", "LTC", "BCH", "SUI", "TON", "TRX", "PEPE", "WIF",
    "ARB", "OP", "APT", "NEAR", "ATOM", "FIL", "OKB", "AAVE", "HYPE", "TRUMP",
    "SHIB", "ETC", "XLM", "HBAR", "INJ", "TIA", "SEI", "JUP", "ORDI", "SATS",
    "WLD", "FET", "RENDER", "RNDR", "TAO", "ENA", "ONDO", "BONK", "FLOKI",
}

KNOWN_US_TICKERS = {
    "AAPL", "NVDA", "TSLA", "MSFT", "AMZN", "GOOG", "GOOGL", "META", "AMD",
    "INTC", "NFLX", "BABA", "PDD", "JD", "BIDU", "NIO", "XPEV", "LI",
    "COIN", "MSTR", "SPY", "QQQ", "VOO", "BRK.B", "TSM", "ASML", "AVGO",
    "PLTR", "HOOD", "ARM", "ORCL", "CRM", "UBER", "DIS",
}

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_CN_HK_CODE_RE = re.compile(r"^(?:sh|sz|hk)?\d{5,6}$", re.IGNORECASE)
_PERP_TOKENS = (
    "-perp",
    "_perp",
    ":perp",
    " perp",
    "-swap",
    "_swap",
    ":swap",
    " swap",
    "永续合约",
    "永续",
    "合约",
)


def parse_contract_intent(raw: str) -> tuple[str, bool]:
    """Extract clean symbol/query and whether the user explicitly asked for futures/perp."""
    text = raw.strip()
    lower = text.lower()
    is_perp = False

    for token in _PERP_TOKENS:
        if lower.endswith(token) and len(text) > len(token):
            is_perp = True
            text = text[: len(text) - len(token)].strip(" -_:")
            break
        if lower.startswith(token) and len(text) > len(token):
            is_perp = True
            text = text[len(token) :].strip(" -_:")
            break

    return text, is_perp


def _split_rule_targets(raw_targets: str) -> list[str]:
    """Split a rule's target string into tokens, merging standalone contract modifiers."""
    parts = [p for p in re.split(r"[\s,，、;；]+", raw_targets.strip()) if p]
    tokens: list[str] = []
    i = 0
    while i < len(parts):
        cur = parts[i]
        if cur.lower() in _STANDALONE_MODIFIERS and i + 1 < len(parts):
            tokens.append(f"{parts[i + 1]}合约")
            i += 2
            continue
        if i + 1 < len(parts) and parts[i + 1].lower() in _STANDALONE_MODIFIERS:
            tokens.append(f"{cur}合约")
            i += 2
            continue
        tokens.append(cur)
        i += 1
    return tokens


_STANDALONE_MODIFIERS = {"合约", "永续", "永续合约", "perp", "swap"}
_RULE_SEP_RE = re.compile(r"\s*(?:=|＝|:|：)\s*", re.ASCII)


def _normalize_rule_key(key: str) -> str:
    return " ".join(key.strip().lower().split())


def parse_custom_target_rules(raw_rules: Any) -> dict[str, list[str]]:
    """Parse configured custom rule strings or dict into {normalized_key: [targets...]}."""
    parsed: dict[str, list[str]] = {}
    if not raw_rules:
        return parsed

    if isinstance(raw_rules, dict):
        items = raw_rules.items()
        for raw_k, raw_v in items:
            if not isinstance(raw_k, str):
                continue
            if isinstance(raw_v, (list, tuple)):
                targets = [str(x).strip() for x in raw_v if str(x).strip()]
            elif isinstance(raw_v, str):
                targets = _split_rule_targets(raw_v)
            else:
                continue
            if not targets:
                continue
            for alias in raw_k.split("|"):
                norm_key = _normalize_rule_key(alias)
                if norm_key:
                    parsed[norm_key] = targets
        return parsed

    if isinstance(raw_rules, (list, tuple)):
        for entry in raw_rules:
            if not isinstance(entry, str):
                continue
            text = entry.strip()
            if not text:
                continue
            match = _RULE_SEP_RE.search(text)
            if not match:
                continue
            lhs = text[: match.start()].strip()
            rhs = text[match.end() :].strip()
            targets = _split_rule_targets(rhs)
            if not lhs or not targets:
                continue
            for alias in lhs.split("|"):
                norm_key = _normalize_rule_key(alias)
                if norm_key:
                    parsed[norm_key] = targets
    return parsed


def dedupe_quotes(quotes: list[QuoteResult]) -> list[QuoteResult]:
    """Deduplicate quotes by (market, upper symbol, contract_type) preserving order."""
    deduped: list[QuoteResult] = []
    seen: set[tuple[str, str, str]] = set()
    for quote in quotes:
        key = (quote.market, quote.symbol.upper(), quote.contract_type)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(quote)
    return deduped


class MarketRouter:
    """Routes user queries across custom rules, crypto, equity/index, and optional LLM fallback."""

    def __init__(
        self,
        crypto: CryptoProvider,
        equity: EquityProvider,
        *,
        max_concurrency: int = 6,
        custom_rules: Any = None,
    ) -> None:
        self.crypto = crypto
        self.equity = equity
        self.max_concurrency = max(1, int(max_concurrency))
        self.custom_rules: dict[str, list[str]] = parse_custom_target_rules(custom_rules)

    def set_custom_rules(self, raw_rules: Any) -> None:
        """Reload parsed custom target rules from plugin configuration."""
        self.custom_rules = parse_custom_target_rules(raw_rules)

    def expand_rule_targets(
        self,
        raw_key: str,
        *,
        _visited: set[str] | None = None,
    ) -> list[str] | None:
        """Expand a custom rule alias into deduplicated target strings, or None if unmatched."""
        key = _normalize_rule_key(raw_key)
        if not key or key not in self.custom_rules:
            return None

        visited = set(_visited or ())
        visited.add(key)

        raw_expanded: list[str] = []
        for target in self.custom_rules[key]:
            sub_key = _normalize_rule_key(target)
            if sub_key in self.custom_rules:
                if sub_key in visited:
                    continue
                nested = self.expand_rule_targets(sub_key, _visited=visited) or []
                raw_expanded.extend(nested)
            else:
                raw_expanded.append(target)

        deduped: list[str] = []
        seen: set[str] = set()
        for item in raw_expanded:
            norm = _normalize_rule_key(item)
            if not norm or norm in seen:
                continue
            seen.add(norm)
            deduped.append(item)
        return deduped

    def expand_tokens(self, tokens: list[str]) -> list[str]:
        """Expand matching custom rules (including multi-word rule names) and deduplicate tokens."""
        if not tokens:
            return []

        expanded: list[str] = []
        seen: set[str] = set()

        def _append(tok: str) -> None:
            norm = _normalize_rule_key(tok)
            if norm and norm not in seen:
                seen.add(norm)
                expanded.append(tok)

        i = 0
        n = len(tokens)
        while i < n:
            matched_targets: list[str] | None = None
            matched_end = i + 1
            if self.custom_rules:
                for j in range(n, i, -1):
                    phrase = " ".join(tokens[i:j])
                    candidate = self.expand_rule_targets(phrase)
                    if candidate is not None:
                        matched_targets = candidate
                        matched_end = j
                        break
            if matched_targets is not None:
                for target in matched_targets:
                    _append(target)
                i = matched_end
            else:
                _append(tokens[i])
                i += 1

        return expanded

    async def _run_queue(
        self,
        items: list[_T],
        worker_fn: Callable[[_T], Awaitable[_R]],
        concurrency: int | None = None,
    ) -> list[_R | Exception]:
        """Process items concurrently using a bounded asyncio.Queue worker pool, preserving order."""
        if not items:
            return []

        limit = max(1, int(concurrency if concurrency is not None else self.max_concurrency))
        worker_count = min(limit, len(items))
        queue: asyncio.Queue[tuple[int, _T] | None] = asyncio.Queue()
        for idx, item in enumerate(items):
            queue.put_nowait((idx, item))
        for _ in range(worker_count):
            queue.put_nowait(None)

        results: list[Any] = [None] * len(items)

        async def _worker() -> None:
            while True:
                entry = await queue.get()
                if entry is None:
                    queue.task_done()
                    break
                idx, payload = entry
                try:
                    results[idx] = await worker_fn(payload)
                except Exception as exc:
                    results[idx] = exc
                finally:
                    queue.task_done()

        workers = [asyncio.create_task(_worker()) for _ in range(worker_count)]
        try:
            await asyncio.gather(*workers)
        finally:
            pending = [w for w in workers if not w.done()]
            for w in pending:
                w.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        return results

    async def query(
        self,
        raw_query: str,
        llm_resolver: LLMTargetResolver | None = None,
    ) -> QuoteResult | None:
        results = await self.query_multi(raw_query, llm_resolver=llm_resolver)
        return results[0] if results else None

    async def query_multi(
        self,
        raw_query: str,
        llm_resolver: LLMTargetResolver | None = None,
    ) -> list[QuoteResult]:
        q = raw_query.strip()
        if not q:
            return []

        clean_q, is_perp = parse_contract_intent(q)
        if not clean_q:
            return []

        # 0. Deterministic custom rules (highest priority, before mechanical & LLM)
        rule_targets = self.expand_rule_targets(q)
        rule_perp = False
        if rule_targets is None and is_perp:
            rule_targets = self.expand_rule_targets(clean_q)
            rule_perp = rule_targets is not None

        if rule_targets is not None:
            query_targets = [
                f"{t}合约" if (rule_perp and not parse_contract_intent(t)[1]) else t
                for t in rule_targets
            ]

            async def _fetch_rule_target(target_q: str) -> list[QuoteResult]:
                return await self.query_multi(target_q, llm_resolver=llm_resolver)

            fetched_lists = await self._run_queue(query_targets, _fetch_rule_target)
            combined: list[QuoteResult] = []
            for item in fetched_lists:
                if isinstance(item, list):
                    combined.extend(item)
            return dedupe_quotes(combined)

        # 1. Mechanical lookup (aliases + heuristic market routing)
        result = await self._mechanical_lookup(clean_q, is_perp=is_perp)
        if result is not None:
            return [result]

        # 2. Optional LLM fallback when mechanical channels fail (supports multi-target baskets)
        if llm_resolver is not None:
            targets = await llm_resolver.resolve(q)
            if targets:
                async def _fetch_target(t: dict[str, str]) -> QuoteResult | None:
                    return await self._fetch_by_target(
                        t["symbol"],
                        market=t["market"],
                        contract_type="perp" if is_perp else t["contract_type"],
                    )

                fetched = await self._run_queue(targets, _fetch_target)
                quotes: list[QuoteResult] = []
                seen: set[tuple[str, str, str]] = set()
                for item in fetched:
                    if not isinstance(item, QuoteResult):
                        continue
                    key = (item.market, item.symbol.upper(), item.contract_type)
                    if key in seen:
                        continue
                    seen.add(key)
                    item.ai_resolved_from = q
                    quotes.append(item)
                return quotes

        return []

    async def _mechanical_lookup(self, clean_q: str, is_perp: bool) -> QuoteResult | None:
        lower = clean_q.lower()

        # Check explicit built-in aliases first
        alias = BUILTIN_ALIASES.get(lower)
        if alias is not None:
            target, market, third = alias
            if market == "crypto":
                contract = "perp" if is_perp else third
                return await self.crypto.get_quote(target, contract_type=contract, allow_downgrade=True)
            return await self.equity.get_quote_by_secid(
                secid=target,
                market_hint=market,
                display_name_hint=third,
            )

        # Explicit contract intent -> crypto futures directly
        if is_perp:
            return await self.crypto.get_quote(clean_q, contract_type="perp", allow_downgrade=False)

        # CJK characters or 5-6 digit stock code -> equity / index first
        if _CJK_RE.search(clean_q) or _CN_HK_CODE_RE.fullmatch(clean_q):
            return await self.equity.get_quote(clean_q)

        upper = normalize_crypto_symbol(clean_q)

        # Known US stock tickers (avoid confusion if any shares name)
        if clean_q.upper() in KNOWN_US_TICKERS:
            eq = await self.equity.get_quote(clean_q.upper())
            if eq is not None:
                return eq
            return await self.crypto.get_quote(upper, contract_type="spot", allow_downgrade=True)

        # Known crypto symbols
        if upper in KNOWN_CRYPTO_SYMBOLS:
            return await self.crypto.get_quote(upper, contract_type="spot", allow_downgrade=True)

        # Unknown ASCII symbol (e.g. long-tail token or less-known US ticker):
        # Try crypto spot -> equity -> crypto perp (spot-missing downgrade)
        spot = await self.crypto.get_spot(upper)
        if spot is not None:
            return spot

        eq = await self.equity.get_quote(clean_q)
        if eq is not None:
            return eq

        perp = await self.crypto.get_perp(upper)
        if perp is not None:
            perp.downgraded_to_perp = True
            return perp

        return None

    async def _fetch_by_target(
        self,
        symbol: str,
        market: str,
        contract_type: str = "spot",
    ) -> QuoteResult | None:
        if market == "crypto":
            return await self.crypto.get_quote(
                symbol,
                contract_type="perp" if contract_type == "perp" else "spot",
                allow_downgrade=True,
            )
        if "." in symbol and symbol.split(".", 1)[0].isdigit():
            return await self.equity.get_quote_by_secid(symbol, market_hint=market)
        return await self.equity.get_quote(symbol)

    async def query_watchlist_item(self, item: WatchlistItem) -> QuoteResult | None:
        if item.market == "crypto":
            return await self.crypto.get_quote(
                item.symbol,
                contract_type=item.normalized_contract_type(),
                allow_downgrade=True,
            )
        if item.quote_id:
            quote = await self.equity.get_quote_by_secid(
                secid=item.quote_id,
                market_hint=item.market,
                display_name_hint=item.display_name,
                symbol_hint=item.symbol,
            )
            if quote is not None:
                return quote
        return await self.equity.get_quote(item.symbol or item.display_name)

    async def query_many_items(
        self,
        items: list[WatchlistItem],
        retry_failed: bool = True,
        concurrency: int | None = None,
    ) -> list[tuple[WatchlistItem, QuoteResult | None]]:
        results = await self._run_queue(
            items,
            self.query_watchlist_item,
            concurrency=concurrency,
        )
        output: list[tuple[WatchlistItem, QuoteResult | None]] = []
        failed_indices: list[int] = []
        for idx, (item, res) in enumerate(zip(items, results)):
            if isinstance(res, QuoteResult):
                output.append((item, res))
            else:
                if isinstance(res, Exception):
                    logger.warning(f"[fx] watchlist query failed for {item.symbol}: {res}")
                output.append((item, None))
                failed_indices.append(idx)

        if retry_failed and failed_indices:
            await asyncio.sleep(0.25)
            retry_concurrency = min(3, max(1, concurrency or self.max_concurrency))
            retry_items = [items[idx] for idx in failed_indices]
            retry_results = await self._run_queue(
                retry_items,
                self.query_watchlist_item,
                concurrency=retry_concurrency,
            )
            for idx, res in zip(failed_indices, retry_results):
                if isinstance(res, QuoteResult):
                    output[idx] = (items[idx], res)

        return output

    async def query_many_queries(
        self,
        raw_queries: list[str],
        llm_resolver: LLMTargetResolver | None = None,
        concurrency: int | None = None,
    ) -> list[tuple[str, list[QuoteResult]]]:
        async def _query_one(raw_q: str) -> list[QuoteResult]:
            return await self.query_multi(raw_q, llm_resolver=llm_resolver)

        results = await self._run_queue(
            raw_queries,
            _query_one,
            concurrency=concurrency,
        )
        output: list[tuple[str, list[QuoteResult]]] = []
        for raw_q, res in zip(raw_queries, results):
            if isinstance(res, list):
                output.append((raw_q, res))
            else:
                if isinstance(res, Exception):
                    logger.warning(f"[fx] query failed for {raw_q}: {res}")
                output.append((raw_q, []))
        return output
