from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

try:
    from astrbot.api import logger
except ImportError:  # pragma: no cover - standalone test fallback
    logger = logging.getLogger(__name__)

from ..models import QuoteResult

_OutcomeFn = Callable[[str], Awaitable[tuple[QuoteResult | None, bool]]]


def normalize_crypto_symbol(raw: str) -> str:
    """Normalize symbol like BTC, btc/usdt, BTCUSDT -> BTC."""
    s = raw.strip().upper()
    s = re.sub(r"[-_/]?(USDT|USD|USDC)$", "", s)
    return s.strip("-_/")


class CryptoProvider:
    """Free public crypto spot and perpetual swap quote provider with hedged multi-exchange fallback."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        hedge_delay: float = 1.5,
        cooldown_seconds: float = 60.0,
        max_concurrency_per_exchange: int = 4,
    ) -> None:
        self.client = client
        self.hedge_delay = max(0.0, float(hedge_delay))
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self.max_concurrency_per_exchange = max(1, int(max_concurrency_per_exchange))
        self._cooldown_until: dict[str, float] = {}
        self._symbol_hint: dict[tuple[str, str], str] = {}
        self._semaphores: dict[str, asyncio.Semaphore] = {}

    def _get_semaphore(self, exchange_key: str) -> asyncio.Semaphore:
        sem = self._semaphores.get(exchange_key)
        if sem is None:
            sem = asyncio.Semaphore(self.max_concurrency_per_exchange)
            self._semaphores[exchange_key] = sem
        return sem

    def _is_cooling(self, exchange_key: str) -> bool:
        until = self._cooldown_until.get(exchange_key, 0.0)
        return until > time.monotonic()

    def _mark_cooldown(self, exchange_key: str) -> None:
        if self.cooldown_seconds > 0:
            self._cooldown_until[exchange_key] = time.monotonic() + self.cooldown_seconds

    def _clear_cooldown(self, exchange_key: str) -> None:
        self._cooldown_until.pop(exchange_key, None)

    def _order_candidates(
        self,
        base: str,
        contract_type: str,
        default_candidates: list[tuple[str, _OutcomeFn]],
    ) -> list[tuple[str, _OutcomeFn]]:
        healthy: list[tuple[str, _OutcomeFn]] = []
        cooling: list[tuple[str, _OutcomeFn]] = []
        for entry in default_candidates:
            if self._is_cooling(entry[0]):
                cooling.append(entry)
            else:
                healthy.append(entry)

        hint = self._symbol_hint.get((base, contract_type))
        if hint:
            for idx, entry in enumerate(healthy):
                if entry[0] == hint:
                    if idx > 0:
                        healthy.insert(0, healthy.pop(idx))
                    break

        return healthy + cooling

    async def _race_candidates(
        self,
        base: str,
        contract_type: str,
        candidates: list[tuple[str, _OutcomeFn]],
    ) -> QuoteResult | None:
        if not candidates:
            return None

        primary_key, primary_fn = candidates[0]
        primary_task = asyncio.create_task(primary_fn(base))
        tasks_by_key: dict[str, asyncio.Task[tuple[QuoteResult | None, bool]]] = {
            primary_key: primary_task
        }
        task_order: list[str] = [primary_key]
        primary_hedged = False

        try:
            done, _ = await asyncio.wait({primary_task}, timeout=self.hedge_delay)
            if primary_task in done:
                quote, is_transient = self._unpack_task_result(primary_key, primary_task)
                if quote is not None:
                    self._clear_cooldown(primary_key)
                    self._symbol_hint[(base, contract_type)] = primary_key
                    return quote
                if is_transient:
                    self._mark_cooldown(primary_key)
            else:
                primary_hedged = True

            for key, fn in candidates[1:]:
                tasks_by_key[key] = asyncio.create_task(fn(base))
                task_order.append(key)

            pending: set[asyncio.Task[tuple[QuoteResult | None, bool]]] = {
                t for t in tasks_by_key.values() if not t.done()
            }

            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                # Inspect completed tasks in priority order for deterministic results
                for key in task_order:
                    task = tasks_by_key[key]
                    if task not in done:
                        continue
                    quote, is_transient = self._unpack_task_result(key, task)
                    if quote is not None:
                        self._clear_cooldown(key)
                        self._symbol_hint[(base, contract_type)] = key
                        if primary_hedged and key != primary_key and not primary_task.done():
                            self._mark_cooldown(primary_key)
                        return quote
                    if is_transient:
                        self._mark_cooldown(key)

            # Edge case: all remaining tasks may have completed synchronously before loop
            for key in task_order:
                task = tasks_by_key[key]
                if task.done():
                    quote, is_transient = self._unpack_task_result(key, task)
                    if quote is not None:
                        self._clear_cooldown(key)
                        self._symbol_hint[(base, contract_type)] = key
                        return quote
                    if is_transient:
                        self._mark_cooldown(key)
            return None
        finally:
            remaining = [t for t in tasks_by_key.values() if not t.done()]
            for t in remaining:
                t.cancel()
            if remaining:
                await asyncio.gather(*remaining, return_exceptions=True)

    async def _race_with_cooldown(
        self,
        base: str,
        contract_type: str,
        ordered_candidates: list[tuple[str, _OutcomeFn]],
    ) -> QuoteResult | None:
        healthy = [c for c in ordered_candidates if not self._is_cooling(c[0])]
        cooling = [c for c in ordered_candidates if self._is_cooling(c[0])]

        if healthy:
            quote = await self._race_candidates(base, contract_type, healthy)
            if quote is not None:
                return quote
        if cooling:
            return await self._race_candidates(base, contract_type, cooling)
        return None

    @staticmethod
    def _unpack_task_result(
        exchange_key: str,
        task: asyncio.Task[tuple[QuoteResult | None, bool]],
    ) -> tuple[QuoteResult | None, bool]:
        try:
            return task.result()
        except asyncio.CancelledError:
            return None, False
        except Exception as exc:
            logger.warning(f"[fx] {exchange_key} task failed unexpectedly: {exc}")
            return None, True

    async def _request_json(
        self,
        exchange_key: str,
        url: str,
        params: dict[str, str],
    ) -> tuple[Any | None, bool]:
        """Fetch JSON with per-exchange concurrency cap and single transport-error retry."""
        sem = self._get_semaphore(exchange_key)
        async with sem:
            for attempt in range(2):
                try:
                    resp = await self.client.get(url, params=params)
                except httpx.TimeoutException as exc:
                    logger.warning(f"[fx] {exchange_key} request timeout ({url}): {exc}")
                    return None, True
                except httpx.TransportError as exc:
                    if attempt == 0:
                        await asyncio.sleep(0.15)
                        continue
                    logger.warning(f"[fx] {exchange_key} transport error ({url}): {exc}")
                    return None, True
                except Exception as exc:
                    logger.warning(f"[fx] {exchange_key} request failed ({url}): {exc}")
                    return None, True

                if resp.status_code == 429 or resp.status_code >= 500:
                    logger.warning(
                        f"[fx] {exchange_key} HTTP {resp.status_code} ({url})"
                    )
                    return None, True
                if resp.status_code != 200:
                    return None, False
                try:
                    return resp.json(), False
                except Exception as exc:
                    logger.warning(f"[fx] {exchange_key} invalid JSON ({url}): {exc}")
                    return None, True
            return None, True

    async def get_spot(self, symbol: str) -> QuoteResult | None:
        base = normalize_crypto_symbol(symbol)
        if not base or not re.fullmatch(r"[A-Z0-9]{1,20}", base):
            return None

        candidates = self._order_candidates(
            base,
            "spot",
            [
                ("okx", self._okx_spot_outcome),
                ("binance_spot", self._binance_vision_spot_outcome),
                ("gate", self._gate_spot_outcome),
            ],
        )
        return await self._race_with_cooldown(base, "spot", candidates)

    async def get_perp(self, symbol: str) -> QuoteResult | None:
        base = normalize_crypto_symbol(symbol)
        if not base or not re.fullmatch(r"[A-Z0-9]{1,20}", base):
            return None

        candidates = self._order_candidates(
            base,
            "perp",
            [
                ("okx", self._okx_perp_outcome),
                ("gate", self._gate_perp_outcome),
                ("binance_perp", self._binance_futures_perp_outcome),
            ],
        )
        return await self._race_with_cooldown(base, "perp", candidates)

    async def get_quote(
        self,
        symbol: str,
        contract_type: str = "spot",
        allow_downgrade: bool = True,
    ) -> QuoteResult | None:
        if contract_type == "perp":
            return await self.get_perp(symbol)

        spot = await self.get_spot(symbol)
        if spot is not None:
            return spot

        if allow_downgrade:
            perp = await self.get_perp(symbol)
            if perp is not None:
                perp.downgraded_to_perp = True
                return perp
        return None

    async def _okx_spot(self, base: str) -> QuoteResult | None:
        quote, _ = await self._okx_spot_outcome(base)
        return quote

    async def _okx_perp(self, base: str) -> QuoteResult | None:
        quote, _ = await self._okx_perp_outcome(base)
        return quote

    async def _okx_spot_outcome(self, base: str) -> tuple[QuoteResult | None, bool]:
        return await self._okx_ticker_outcome(base, f"{base}-USDT", "spot", "okx_spot")

    async def _okx_perp_outcome(self, base: str) -> tuple[QuoteResult | None, bool]:
        return await self._okx_ticker_outcome(base, f"{base}-USDT-SWAP", "perp", "okx_perp")

    async def _okx_ticker_outcome(
        self,
        base: str,
        inst_id: str,
        contract_type: str,
        source: str,
    ) -> tuple[QuoteResult | None, bool]:
        url = "https://www.okx.com/api/v5/market/ticker"
        payload, is_transient = await self._request_json("okx", url, {"instId": inst_id})
        if not isinstance(payload, dict):
            return None, is_transient
        if payload.get("code") != "0":
            return None, False
        rows = payload.get("data") or []
        if not rows:
            return None, False
        try:
            row = rows[0]
            last = float(row["last"])
            open24 = float(row.get("open24h") or 0)
            change_pct = ((last - open24) / open24 * 100.0) if open24 > 0 else 0.0
            return (
                QuoteResult(
                    symbol=base,
                    display_name=base,
                    price=last,
                    change_pct=change_pct,
                    currency="$",
                    market="crypto",
                    contract_type=contract_type,
                    source=source,
                ),
                False,
            )
        except Exception:
            return None, False

    async def _binance_vision_spot(self, base: str) -> QuoteResult | None:
        quote, _ = await self._binance_vision_spot_outcome(base)
        return quote

    async def _binance_vision_spot_outcome(
        self, base: str
    ) -> tuple[QuoteResult | None, bool]:
        urls = (
            "https://data-api.binance.vision/api/v3/ticker/24hr",
            "https://api.binance.com/api/v3/ticker/24hr",
        )
        params = {"symbol": f"{base}USDT"}
        last_transient = False
        for url in urls:
            data, is_transient = await self._request_json("binance_spot", url, params)
            if isinstance(data, dict) and "lastPrice" in data:
                try:
                    return (
                        QuoteResult(
                            symbol=base,
                            display_name=base,
                            price=float(data["lastPrice"]),
                            change_pct=float(data.get("priceChangePercent", 0.0)),
                            currency="$",
                            market="crypto",
                            contract_type="spot",
                            source="binance_vision_spot",
                        ),
                        False,
                    )
                except Exception:
                    return None, False
            if not is_transient:
                return None, False
            last_transient = True
        return None, last_transient

    async def _binance_futures_perp(self, base: str) -> QuoteResult | None:
        quote, _ = await self._binance_futures_perp_outcome(base)
        return quote

    async def _binance_futures_perp_outcome(
        self, base: str
    ) -> tuple[QuoteResult | None, bool]:
        url = "https://fapi.binance.com/fapi/v1/ticker/24hr"
        data, is_transient = await self._request_json(
            "binance_perp", url, {"symbol": f"{base}USDT"}
        )
        if not isinstance(data, dict) or "lastPrice" not in data:
            return None, is_transient
        try:
            return (
                QuoteResult(
                    symbol=base,
                    display_name=base,
                    price=float(data["lastPrice"]),
                    change_pct=float(data.get("priceChangePercent", 0.0)),
                    currency="$",
                    market="crypto",
                    contract_type="perp",
                    source="binance_futures",
                ),
                False,
            )
        except Exception:
            return None, False

    async def _gate_spot(self, base: str) -> QuoteResult | None:
        quote, _ = await self._gate_spot_outcome(base)
        return quote

    async def _gate_spot_outcome(self, base: str) -> tuple[QuoteResult | None, bool]:
        url = "https://api.gateio.ws/api/v4/spot/tickers"
        rows, is_transient = await self._request_json(
            "gate", url, {"currency_pair": f"{base}_USDT"}
        )
        if not isinstance(rows, list) or not rows:
            return None, is_transient
        try:
            row = rows[0]
            return (
                QuoteResult(
                    symbol=base,
                    display_name=base,
                    price=float(row["last"]),
                    change_pct=float(row.get("change_percentage", 0.0)),
                    currency="$",
                    market="crypto",
                    contract_type="spot",
                    source="gate_spot",
                ),
                False,
            )
        except Exception:
            return None, False

    async def _gate_perp(self, base: str) -> QuoteResult | None:
        quote, _ = await self._gate_perp_outcome(base)
        return quote

    async def _gate_perp_outcome(self, base: str) -> tuple[QuoteResult | None, bool]:
        url = "https://api.gateio.ws/api/v4/futures/usdt/tickers"
        rows, is_transient = await self._request_json(
            "gate", url, {"contract": f"{base}_USDT"}
        )
        if not isinstance(rows, list) or not rows:
            return None, is_transient
        try:
            row = rows[0]
            return (
                QuoteResult(
                    symbol=base,
                    display_name=base,
                    price=float(row["last"]),
                    change_pct=float(row.get("change_percentage", 0.0)),
                    currency="$",
                    market="crypto",
                    contract_type="perp",
                    source="gate_perp",
                ),
                False,
            )
        except Exception:
            return None, False
