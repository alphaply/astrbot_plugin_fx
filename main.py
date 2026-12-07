from __future__ import annotations

import asyncio
import base64
import re
from pathlib import Path

import astrbot.api.message_components as Comp
import httpx
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools

from .formatter import (
    format_label,
    format_polymarket_events,
    format_polymarket_forward_nodes,
    format_quote_list,
)
from .llm_resolver import (
    LLMTargetResolver,
    PolymarketLLMHelper,
    extract_fallback_poly_queries,
)
from .models import PolymarketEvent, QuoteResult, WatchlistItem
from .polymarket_card import ensure_cjk_font, render_polymarket_card_image
from .providers import (
    CryptoProvider,
    EquityProvider,
    MarketRouter,
    PolymarketProvider,
    dedupe_quotes,
)
from .storage import WatchlistStorage

_ADD_VERBS = {"添加", "加入", "新增", "add", "+"}
_REMOVE_VERBS = {"移除", "删除", "去掉", "del", "rm", "remove", "-"}
_HELP_VERBS = {"帮助", "help", "?", "？"}
_STANDALONE_MODIFIERS = {"合约", "永续", "永续合约", "perp", "swap"}


def _is_ntqq_send_timeout(exc: Exception) -> bool:
    """Detect NapCat/NTQQ sendMsg timeout (retcode=1200) where hammering retries stalls."""
    msg = str(exc).lower()
    return "nodeikernelmsgservice/sendmsg" in msg or "onmsginfolistupdate" in msg


def split_target_tokens(raw_args: str) -> list[str]:
    """Split multi-target arguments, merging standalone modifiers like '合约 BTC'."""
    parts = [p for p in re.split(r"[\s,，、]+", raw_args.strip()) if p]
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


class FxMarketPlugin(Star):
    """AstrBot multi-market quote and watchlist plugin."""

    def __init__(self, context: Context, config: AstrBotConfig) -> None:
        super().__init__(context)
        self.config = config
        self.data_dir: Path = StarTools.get_data_dir()

        default_watchlist = self.config.get("default_watchlist") or [
            "BTC",
            "标普500",
            "纳斯达克",
            "沪深300",
            "恒生指数",
            "日经225",
            "富时100",
        ]
        self.storage = WatchlistStorage(
            data_dir=self.data_dir,
            default_symbols=default_watchlist,
        )

        timeout = float(self.config.get("request_timeout") or 10)
        proxy = str(self.config.get("proxy") or "").strip() or None
        poly_proxy = str(self.config.get("polymarket_proxy") or "").strip() or None
        crypto_use_proxy = bool(self.config.get("crypto_use_proxy", True))
        equity_use_proxy = bool(self.config.get("equity_use_proxy", False))

        clients_by_key: dict[tuple[str | None, bool], httpx.AsyncClient] = {}

        def _get_client(client_proxy: str | None, trust_env: bool) -> httpx.AsyncClient:
            key = (client_proxy, trust_env)
            client = clients_by_key.get(key)
            if client is None:
                client = self._build_http_client(timeout, client_proxy, trust_env=trust_env)
                clients_by_key[key] = client
            return client

        crypto_client = _get_client(proxy if crypto_use_proxy else None, crypto_use_proxy)
        equity_client = _get_client(proxy if equity_use_proxy else None, equity_use_proxy)
        poly_client = _get_client(poly_proxy or proxy, True)

        self._http_clients: list[httpx.AsyncClient] = list(clients_by_key.values())
        self.http_client = crypto_client
        self.equity_http_client = equity_client
        self.polymarket_http_client = poly_client

        hedge_delay = min(1.5, max(0.5, timeout * 0.25))
        query_concurrency = self._get_query_concurrency()
        self.crypto_provider = CryptoProvider(
            crypto_client,
            hedge_delay=hedge_delay,
            max_concurrency_per_exchange=query_concurrency,
        )
        self.equity_provider = EquityProvider(equity_client)
        self.router = MarketRouter(
            self.crypto_provider,
            self.equity_provider,
            max_concurrency=query_concurrency,
            custom_rules=self._get_custom_rules(),
        )
        self.polymarket_provider = PolymarketProvider(poly_client)
        self._poly_font_paths: tuple[str | None, str | None] | None = None

    @staticmethod
    def _build_http_client(
        timeout: float,
        proxy: str | None,
        *,
        trust_env: bool = True,
    ) -> httpx.AsyncClient:
        client_kwargs: dict = {
            "timeout": httpx.Timeout(timeout, connect=min(timeout, 5.0)),
            "limits": httpx.Limits(
                max_connections=40,
                max_keepalive_connections=10,
                keepalive_expiry=15.0,
            ),
            "follow_redirects": True,
            "trust_env": trust_env,
            "headers": {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                )
            },
        }
        if proxy:
            client_kwargs["proxy"] = proxy
        return httpx.AsyncClient(**client_kwargs)

    async def terminate(self) -> None:
        for client in self._http_clients:
            await client.aclose()

    def _get_keyword(self) -> str:
        kw = str(self.config.get("command_keyword") or "fx").strip()
        return kw.lstrip("/") or "fx"

    def _get_color_style(self) -> str:
        style = str(self.config.get("color_style") or "cn").strip().lower()
        return style if style in ("cn", "us") else "cn"

    def _get_show_source(self) -> bool:
        return bool(self.config.get("show_source", True))

    def _get_output_format(self) -> str:
        fmt = str(self.config.get("output_format") or "plain").strip().lower()
        return fmt if fmt in ("plain", "markdown_table", "markdown_list") else "plain"

    def _get_icon_style(self) -> str:
        icon = str(self.config.get("change_icon_style") or "circle").strip().lower()
        return icon if icon in ("circle", "square", "arrow", "trend", "none") else "circle"

    def _get_max_watchlist_size(self) -> int:
        try:
            val = int(self.config.get("max_watchlist_size", 20))
            return max(0, val)
        except (TypeError, ValueError):
            return 20

    def _get_scope_key(self, event: AstrMessageEvent) -> str:
        scope = str(self.config.get("watchlist_scope") or "user").strip().lower()
        if scope == "global":
            return "global"
        if scope == "session":
            return f"session:{event.unified_msg_origin}"
        sender_id = event.get_sender_id() or event.unified_msg_origin
        return f"user:{sender_id}"

    def _get_llm_resolver(self) -> LLMTargetResolver | None:
        enabled = bool(self.config.get("enable_llm_fallback", True))
        if not enabled:
            return None
        provider_id = str(self.config.get("llm_provider_id") or "").strip()
        if not provider_id:
            return None
        return LLMTargetResolver(self.context, provider_id)

    def _get_custom_rules(self):
        return self.config.get("custom_target_rules") or []

    def _get_polymarket_keyword(self) -> str:
        kw = str(self.config.get("polymarket_keyword") or "poly").strip()
        return kw.lstrip("/") or "poly"

    def _get_polymarket_max_events(self) -> int:
        try:
            val = int(self.config.get("polymarket_max_events", 3))
            return min(10, max(1, val))
        except (TypeError, ValueError):
            return 3

    def _get_polymarket_output_mode(self) -> str:
        mode = str(self.config.get("polymarket_output_mode") or "").strip().lower()
        if mode in ("forward", "text_forward", "image", "text"):
            return mode
        if self.config.get("polymarket_render_image") is False:
            return "text_forward"
        return "forward"

    def _get_send_retry_count(self) -> int:
        try:
            val = int(self.config.get("send_retry_count", 2))
            return min(5, max(0, val))
        except (TypeError, ValueError):
            return 2

    def _get_query_concurrency(self) -> int:
        try:
            val = int(self.config.get("query_concurrency", 6))
            return min(20, max(1, val))
        except (TypeError, ValueError):
            return 6

    async def _send_chain_with_retry(
        self,
        event: AstrMessageEvent,
        chain,
        label: str,
        retries: int | None = None,
        delay: float = 1.5,
        ntqq_timeout_max_retries: int = 1,
    ) -> bool:
        if not hasattr(event, "send"):
            return False
        max_retries = self._get_send_retry_count() if retries is None else max(0, retries)
        ntqq_limit = min(max_retries, max(0, ntqq_timeout_max_retries))
        for attempt in range(max_retries + 1):
            try:
                await event.send(chain)
                return True
            except Exception as exc:
                logger.warning(
                    f"[fx] {label} send failed (attempt {attempt + 1}/{max_retries + 1}): {exc}"
                )
                if _is_ntqq_send_timeout(exc):
                    if attempt >= ntqq_limit:
                        logger.warning(
                            f"[fx] {label} hit NTQQ sendMsg timeout (likely QQ risk-control or NapCat upload stall); aborting remaining retries to fallback"
                        )
                        return False
                    if attempt < max_retries:
                        await asyncio.sleep(max(delay, 2.5))
                elif attempt < max_retries:
                    await asyncio.sleep(delay)
        return False

    async def _render_polymarket_image_comp(
        self,
        events: list[PolymarketEvent],
        query: str,
        translated: bool,
    ):
        try:
            if self._poly_font_paths is None or not self._poly_font_paths[0]:
                self._poly_font_paths = await ensure_cjk_font(
                    self.data_dir,
                    self.polymarket_http_client,
                )
            reg_font, bold_font = self._poly_font_paths
            if not reg_font:
                logger.warning("[fx] no CJK font available for polymarket card")
                return None
            await self.polymarket_provider.populate_price_history(events)
            img_bytes = render_polymarket_card_image(
                events,
                query=query,
                translated=translated,
                font_path=reg_font,
                bold_font_path=bold_font,
            )
            if hasattr(Comp.Image, "fromBytes"):
                return Comp.Image.fromBytes(img_bytes)
            return Comp.Image.fromBase64(base64.b64encode(img_bytes).decode("ascii"))
        except Exception as exc:
            logger.warning(f"[fx] polymarket card render failed: {exc}")
            return None

    def _build_polymarket_forward_chain(
        self,
        event: AstrMessageEvent,
        events: list[PolymarketEvent],
        query: str,
        translated: bool,
        img_comp=None,
    ):
        blocks = format_polymarket_forward_nodes(
            events,
            query=query,
            translated=translated,
        )
        uin = str(
            (event.get_self_id() if hasattr(event, "get_self_id") else None)
            or event.get_sender_id()
            or "10000"
        )
        nodes = [
            Comp.Node(
                uin=uin,
                name="事件概率汇总",
                content=[Comp.Plain(blocks[0])],
            )
        ]
        if img_comp is not None:
            nodes.append(
                Comp.Node(
                    uin=uin,
                    name="概率图表",
                    content=[img_comp],
                )
            )
        for block in blocks[1:]:
            nodes.append(
                Comp.Node(
                    uin=uin,
                    name="事件概率汇总",
                    content=[Comp.Plain(block)],
                )
            )
        components = [Comp.Nodes(nodes=nodes)] if hasattr(Comp, "Nodes") else nodes
        return event.chain_result(components)

    def _get_polymarket_llm_helper(self) -> PolymarketLLMHelper | None:
        provider_id = str(self.config.get("llm_provider_id") or "").strip()
        if not provider_id:
            return None
        return PolymarketLLMHelper(self.context, provider_id)

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_message(self, event: AstrMessageEvent):
        text = (event.message_str or "").strip()
        if not text:
            return

        keyword = self._get_keyword()
        poly_kw = self._get_polymarket_keyword()
        if poly_kw.lower() != keyword.lower():
            poly_pattern = rf"^/?{re.escape(poly_kw)}(?:\s+(.*))?$"
            poly_match = re.match(poly_pattern, text, flags=re.IGNORECASE | re.DOTALL)
            if poly_match:
                event.stop_event()
                poly_args = (poly_match.group(1) or "").strip()
                if not poly_args:
                    yield event.plain_result(
                        f"用法：{poly_kw} <事件或关键词>\n"
                        f"示例：{poly_kw} DeepSeek模型flash发布时间"
                    )
                    return

                events, translated, error_msg = await self._fetch_polymarket(poly_args)
                if error_msg:
                    yield event.plain_result(error_msg)
                    return

                mode = self._get_polymarket_output_mode()
                if mode == "forward":
                    img_comp = await self._render_polymarket_image_comp(
                        events,
                        query=poly_args,
                        translated=translated,
                    )
                    try:
                        forward_chain = self._build_polymarket_forward_chain(
                            event,
                            events,
                            query=poly_args,
                            translated=translated,
                            img_comp=img_comp,
                        )
                    except Exception as exc:
                        logger.warning(f"[fx] polymarket forward build failed: {exc}")
                        forward_chain = None

                    if forward_chain is not None:
                        if not hasattr(event, "send"):
                            yield forward_chain
                            return
                        if await self._send_chain_with_retry(
                            event, forward_chain, "polymarket forward"
                        ):
                            return

                    if img_comp is not None:
                        try:
                            text_forward_chain = self._build_polymarket_forward_chain(
                                event,
                                events,
                                query=poly_args,
                                translated=translated,
                                img_comp=None,
                            )
                        except Exception as exc:
                            logger.warning(
                                f"[fx] polymarket text_forward build failed: {exc}"
                            )
                            text_forward_chain = None

                        if text_forward_chain is not None and await self._send_chain_with_retry(
                            event,
                            text_forward_chain,
                            "polymarket text_forward fallback",
                            retries=min(1, self._get_send_retry_count()),
                            ntqq_timeout_max_retries=0,
                        ):
                            return
                elif mode == "text_forward":
                    try:
                        forward_chain = self._build_polymarket_forward_chain(
                            event,
                            events,
                            query=poly_args,
                            translated=translated,
                            img_comp=None,
                        )
                    except Exception as exc:
                        logger.warning(f"[fx] polymarket text_forward build failed: {exc}")
                        forward_chain = None

                    if forward_chain is not None:
                        if not hasattr(event, "send"):
                            yield forward_chain
                            return
                        if await self._send_chain_with_retry(
                            event, forward_chain, "polymarket text_forward"
                        ):
                            return
                elif mode == "image":
                    img_comp = await self._render_polymarket_image_comp(
                        events,
                        query=poly_args,
                        translated=translated,
                    )
                    if img_comp is not None:
                        img_chain = event.chain_result([img_comp])
                        if not hasattr(event, "send"):
                            yield img_chain
                            return
                        if await self._send_chain_with_retry(
                            event,
                            img_chain,
                            "polymarket card",
                            ntqq_timeout_max_retries=0,
                        ):
                            return
                        try:
                            text_forward_chain = self._build_polymarket_forward_chain(
                                event,
                                events,
                                query=poly_args,
                                translated=translated,
                                img_comp=None,
                            )
                        except Exception as exc:
                            logger.warning(
                                f"[fx] polymarket text_forward build failed: {exc}"
                            )
                            text_forward_chain = None

                        if text_forward_chain is not None and await self._send_chain_with_retry(
                            event,
                            text_forward_chain,
                            "polymarket text_forward fallback",
                            retries=0,
                        ):
                            return

                yield event.plain_result(
                    format_polymarket_events(
                        events,
                        output_format=self._get_output_format(),
                        translated=translated,
                    )
                )
                return

        pattern = rf"^/?{re.escape(keyword)}(?:\s+(.*))?$"
        match = re.match(pattern, text, flags=re.IGNORECASE | re.DOTALL)
        if not match:
            return

        event.stop_event()
        args = (match.group(1) or "").strip()

        if not args:
            reply = await self._handle_watchlist(event)
            yield event.plain_result(reply)
            return

        parts = args.split(maxsplit=1)
        subcmd = parts[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""

        if subcmd in _HELP_VERBS:
            yield event.plain_result(self._build_help(keyword))
            return

        if subcmd in _ADD_VERBS:
            if not rest:
                yield event.plain_result(f"用法：{keyword} 添加 BTC ETH SOL（支持 合约 如 BTC合约）")
                return
            reply = await self._handle_add(event, rest)
            yield event.plain_result(reply)
            return

        if subcmd in _REMOVE_VERBS:
            if not rest:
                yield event.plain_result(f"用法：{keyword} 移除 BTC ETH SOL")
                return
            reply = await self._handle_remove(event, rest)
            yield event.plain_result(reply)
            return

        reply = await self._handle_query(args)
        yield event.plain_result(reply)

    async def _handle_watchlist(self, event: AstrMessageEvent) -> str:
        scope_key = self._get_scope_key(event)
        items = self.storage.get_items(scope_key)
        if not items:
            kw = self._get_keyword()
            return f"自选清单为空，发送 `{kw} 添加 BTC ETH` 添加标的。"

        pairs = await self.router.query_many_items(items)
        quotes: list[QuoteResult] = []
        errors: list[str] = []
        for item, quote in pairs:
            if quote is not None:
                quotes.append(quote)
            else:
                errors.append(format_label(item.display_name, item.market, item.contract_type))

        if not quotes:
            return "暂未获取到自选行情数据，请稍后再试或检查网络/代理配置。"
        return format_quote_list(
            quotes,
            color_style=self._get_color_style(),
            errors=errors or None,
            show_source=self._get_show_source(),
            output_format=self._get_output_format(),
            title="自选行情",
            icon_style=self._get_icon_style(),
        )

    async def _handle_add(self, event: AstrMessageEvent, raw_targets: str) -> str:
        self.router.set_custom_rules(self._get_custom_rules())
        tokens = split_target_tokens(raw_targets)
        expanded_tokens = self.router.expand_tokens(tokens)
        if not expanded_tokens:
            return "未识别到需要添加的标的。"

        llm_resolver = self._get_llm_resolver()
        results = await self.router.query_many_queries(expanded_tokens, llm_resolver=llm_resolver)

        valid_items: list[WatchlistItem] = []
        downgraded: list[str] = []
        failed: list[str] = []

        for tok, res in results:
            if res:
                for q in res:
                    valid_items.append(q.to_watchlist_item())
                    if q.downgraded_to_perp:
                        downgraded.append(q.display_name)
            else:
                failed.append(tok)

        # If splitting failed (e.g. multi-word phrase), try whole phrase with rules/LLM
        if not valid_items and len(expanded_tokens) > 1:
            whole_quotes = await self.router.query_multi(raw_targets.strip(), llm_resolver=llm_resolver)
            if whole_quotes:
                valid_items = [q.to_watchlist_item() for q in whole_quotes]
                downgraded = [q.display_name for q in whole_quotes if q.downgraded_to_perp]
                failed = []

        scope_key = self._get_scope_key(event)
        max_size = self._get_max_watchlist_size()
        added: list[WatchlistItem] = []
        duplicates: list[WatchlistItem] = []
        rejected_limit: list[WatchlistItem] = []
        if valid_items:
            added, duplicates, rejected_limit = self.storage.add_items(
                scope_key,
                valid_items,
                max_size=max_size,
            )

        lines: list[str] = []
        if added:
            added_labels = [format_label(i.display_name, i.market, i.contract_type) for i in added]
            lines.append(f"✅ 已添加自选: {', '.join(added_labels)}")
        if downgraded:
            lines.append(f"ℹ️ 无现货，已降级为合约: {', '.join(downgraded)}")
        if duplicates:
            dup_labels = [format_label(i.display_name, i.market, i.contract_type) for i in duplicates]
            lines.append(f"• 已在自选中: {', '.join(dup_labels)}")
        if rejected_limit:
            rej_labels = [format_label(i.display_name, i.market, i.contract_type) for i in rejected_limit]
            lines.append(f"⚠️ 已达自选上限（{max_size}个），未添加: {', '.join(rej_labels)}")
        if failed:
            lines.append(f"⚠️ 未找到标的: {', '.join(failed)}")
        return "\n".join(lines) if lines else "未添加任何标的。"

    async def _handle_remove(self, event: AstrMessageEvent, raw_targets: str) -> str:
        tokens = split_target_tokens(raw_targets)
        if not tokens:
            return "未识别到需要移除的标的。"

        scope_key = self._get_scope_key(event)
        removed, not_found = self.storage.remove_items(scope_key, tokens)

        lines: list[str] = []
        if removed:
            removed_labels = [format_label(i.display_name, i.market, i.contract_type) for i in removed]
            lines.append(f"🗑️ 已移除自选: {', '.join(removed_labels)}")
        if not_found:
            lines.append(f"⚠️ 自选中未找到: {', '.join(not_found)}")
        return "\n".join(lines) if lines else "自选清单无变化。"

    async def _handle_query(self, raw_args: str) -> str:
        self.router.set_custom_rules(self._get_custom_rules())
        llm_resolver = self._get_llm_resolver()
        tokens = split_target_tokens(raw_args)
        expanded_tokens = self.router.expand_tokens(tokens)

        if len(expanded_tokens) > 1:
            results = await self.router.query_many_queries(expanded_tokens, llm_resolver=llm_resolver)
            quotes: list[QuoteResult] = []
            errors: list[str] = []
            for tok, res in results:
                if res:
                    quotes.extend(res)
                else:
                    errors.append(tok)
            quotes = dedupe_quotes(quotes)
            if quotes:
                return format_quote_list(
                    quotes,
                    color_style=self._get_color_style(),
                    errors=errors or None,
                    show_source=self._get_show_source(),
                    output_format=self._get_output_format(),
                    title="实时行情",
                    icon_style=self._get_icon_style(),
                )
            whole_quotes = dedupe_quotes(
                await self.router.query_multi(raw_args.strip(), llm_resolver=llm_resolver)
            )
            if whole_quotes:
                return format_quote_list(
                    whole_quotes,
                    color_style=self._get_color_style(),
                    show_source=self._get_show_source(),
                    output_format=self._get_output_format(),
                    title="实时行情",
                    icon_style=self._get_icon_style(),
                )
            return f"未查到标的「{raw_args.strip()}」的行情信息。"

        quotes = dedupe_quotes(
            await self.router.query_multi(
                expanded_tokens[0] if expanded_tokens else raw_args,
                llm_resolver=llm_resolver,
            )
        )
        if not quotes:
            return f"未查到标的「{raw_args.strip()}」的行情信息。"
        return format_quote_list(
            quotes,
            color_style=self._get_color_style(),
            show_source=self._get_show_source(),
            output_format=self._get_output_format(),
            title="实时行情",
            icon_style=self._get_icon_style(),
        )

    async def _fetch_polymarket(
        self,
        raw_query: str,
    ) -> tuple[list[PolymarketEvent], bool, str | None]:
        cleaned = raw_query.strip()
        max_events = self._get_polymarket_max_events()
        llm_helper = self._get_polymarket_llm_helper()

        if llm_helper is not None:
            queries = await llm_helper.extract_search_queries(cleaned)
        else:
            queries = extract_fallback_poly_queries(cleaned)

        try:
            events = await self.polymarket_provider.search(
                queries,
                max_events=max(max_events * 2, 6),
            )
        except httpx.HTTPError as exc:
            logger.warning(f"[fx] polymarket search failed for {cleaned}: {exc}")
            return (
                [],
                False,
                "查询请求失败，请检查网络或代理配置（proxy / polymarket_proxy）。",
            )

        if not events:
            msg = f"未找到与「{cleaned}」相关的事件。"
            if llm_helper is None and re.search(r"[^\x00-\x7f]", cleaned):
                msg += "\n💡 提示：在插件配置中设置 llm_provider_id 后可自动将中文转为英文检索并翻译结果。"
            return [], False, msg

        if llm_helper is not None:
            curated, translated = await llm_helper.curate_and_translate(
                cleaned,
                events,
                max_events=max_events,
            )
            return curated, translated, None

        return events[:max_events], False, None

    def _build_help(self, kw: str) -> str:
        poly_kw = self._get_polymarket_keyword()
        if self._get_output_format() != "plain":
            return (
                f"### 📈 行情助手指令说明（前缀：`{kw}`）\n\n"
                "| 指令 | 说明 | 示例 |\n"
                "| :--- | :--- | :--- |\n"
                f"| `{kw}` | 查看当前自选清单 24h 行情 | `{kw}` |\n"
                f"| `{kw} <标的>` | 查询加密/A股/港股/美股/指数 | `{kw} btc` / `{kw} btc合约` / `{kw} 标普500` / `{kw} aapl` |\n"
                f"| `{kw} 添加 <标的...>` | 批量加入自选（默认现货，无现货自动降级合约） | `{kw} 添加 BTC ETH` |\n"
                f"| `{kw} 移除 <标的...>` | 批量移出自选 | `{kw} 移除 BTC` |\n"
                f"| `{poly_kw} <事件>` | 检索事件概率并生成概率卡片 | `{poly_kw} DeepSeek模型flash发布时间` |\n"
                f"| `{kw} 帮助` | 查看帮助说明（支持 `{kw} help`） | `{kw} 帮助` |\n\n"
                f"> 💡 AI 与规则组合：可在配置中设定自定义规则组合（如「`{kw} 群主的持仓`」，优先级高于 LLM），并支持「`{kw} 数字黄金`」「`{poly_kw} 美联储降息`」等模糊/中文检索与翻译"
            )
        return (
            f"📈 行情助手指令说明（当前前缀：{kw}）\n"
            f"• {kw} — 查看当前自选清单 24h 行情\n"
            f"• {kw} <标的> — 查询加密/A股/港股/美股/指数\n"
            f"  示例：{kw} btc / {kw} btc合约 / {kw} 标普500 / {kw} 上证指数 / {kw} aapl\n"
            f"• {kw} 添加 <标的1> <标的2>... — 批量加入自选（默认现货，无现货自动降级合约）\n"
            f"• {kw} 移除 <标的1> <标的2>... — 批量移出自选\n"
            f"• {poly_kw} <事件> — 检索事件概率并生成概率卡片（如 {poly_kw} DeepSeek模型flash发布时间）\n"
            f"• {kw} 帮助 — 查看本帮助说明（支持 {kw} help）\n"
            f"• AI 与规则组合：支持配置自定义规则组合（如「{kw} 群主的持仓」，优先级高于 LLM），以及「{kw} 数字黄金」「{poly_kw} 美联储降息」等模糊/中文检索与翻译"
        )
