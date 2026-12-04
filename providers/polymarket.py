from __future__ import annotations

import json
from typing import Any

import httpx

from ..models import PolymarketEvent, PolymarketOutcome


def _parse_json_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return []
    return []


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _clamp_pct(price: float) -> float:
    pct = round(price * 100.0, 1)
    if pct < 0.0:
        return 0.0
    if pct > 100.0:
        return 100.0
    return pct


class PolymarketProvider:
    """Fetches and normalizes prediction market events from Polymarket Gamma API."""

    SEARCH_URL = "https://gamma-api.polymarket.com/public-search"

    def __init__(self, http_client: httpx.AsyncClient) -> None:
        self.http_client = http_client

    def _parse_event(
        self,
        raw: dict[str, Any],
        max_outcomes: int = 6,
    ) -> PolymarketEvent | None:
        title = str(raw.get("title") or "").strip()
        if not title:
            return None

        slug = str(raw.get("slug") or "").strip()
        event_id = str(raw.get("id") or slug or title).strip()
        volume = _to_float(raw.get("volume"), 0.0)
        active = bool(raw.get("active", True))
        closed = bool(raw.get("closed", False))
        markets = raw.get("markets") or []
        if not isinstance(markets, list) or not markets:
            return None

        is_grouped = len(markets) > 1 or any(
            isinstance(m, dict) and str(m.get("groupItemTitle") or "").strip()
            for m in markets
        )

        parsed_outcomes: list[PolymarketOutcome] = []
        if is_grouped:
            dict_markets = [m for m in markets if isinstance(m, dict)]
            tradable_markets = [
                m
                for m in dict_markets
                if not m.get("closed", False)
                and m.get("active", True) is not False
                and m.get("acceptingOrders", True) is not False
            ]
            active_open_markets = [
                m
                for m in dict_markets
                if not m.get("closed", False) and m.get("active", True) is not False
            ]
            active_any_markets = [
                m for m in dict_markets if m.get("active", True) is not False
            ]
            target_markets = (
                tradable_markets
                or active_open_markets
                or active_any_markets
                or dict_markets
            )
            for m in target_markets:
                outcomes_raw = _parse_json_list(m.get("outcomes"))
                prices_raw = _parse_json_list(m.get("outcomePrices"))
                if not outcomes_raw or not prices_raw:
                    continue
                yes_idx = 0
                for idx, name in enumerate(outcomes_raw):
                    if str(name).strip().lower() == "yes":
                        yes_idx = idx
                        break
                if yes_idx >= len(prices_raw):
                    continue
                label = str(
                    m.get("groupItemTitle") or m.get("question") or ""
                ).strip()
                if not label:
                    continue
                prob = _clamp_pct(_to_float(prices_raw[yes_idx], 0.0))
                parsed_outcomes.append(
                    PolymarketOutcome(
                        label=label,
                        probability=prob,
                        closed=bool(m.get("closed", False)),
                    )
                )
            parsed_outcomes.sort(key=lambda o: o.probability, reverse=True)
            parsed_outcomes = parsed_outcomes[:max_outcomes]
        else:
            m = markets[0] if isinstance(markets[0], dict) else None
            if m is not None:
                outcomes_raw = _parse_json_list(m.get("outcomes"))
                prices_raw = _parse_json_list(m.get("outcomePrices"))
                mkt_closed = bool(m.get("closed", False))
                for name, price_val in zip(outcomes_raw, prices_raw):
                    label = str(name).strip()
                    if not label:
                        continue
                    prob = _clamp_pct(_to_float(price_val, 0.0))
                    parsed_outcomes.append(
                        PolymarketOutcome(
                            label=label,
                            probability=prob,
                            closed=mkt_closed,
                        )
                    )
                parsed_outcomes = parsed_outcomes[:max_outcomes]

        if not parsed_outcomes:
            return None

        return PolymarketEvent(
            event_id=event_id,
            title=title,
            slug=slug,
            volume=volume,
            active=active,
            closed=closed,
            outcomes=parsed_outcomes,
        )

    async def search(
        self,
        queries: list[str],
        limit_per_query: int = 12,
        max_events: int = 6,
        max_outcomes: int = 6,
    ) -> list[PolymarketEvent]:
        dedup_queries: list[str] = []
        seen_q: set[str] = set()
        for q in queries:
            cleaned = str(q or "").strip()
            if not cleaned:
                continue
            key = cleaned.lower()
            if key not in seen_q:
                seen_q.add(key)
                dedup_queries.append(cleaned)

        if not dedup_queries:
            return []

        unique_events: list[PolymarketEvent] = []
        seen_ids: set[str] = set()
        last_http_error: httpx.HTTPError | None = None
        success_count = 0

        for q in dedup_queries:
            try:
                resp = await self.http_client.get(
                    self.SEARCH_URL,
                    params={"q": q, "limit_per_type": limit_per_query},
                )
                resp.raise_for_status()
                payload = resp.json()
                success_count += 1
            except httpx.HTTPError as exc:
                last_http_error = exc
                continue

            raw_events = payload.get("events") if isinstance(payload, dict) else None
            if not isinstance(raw_events, list):
                continue

            for raw_ev in raw_events:
                if not isinstance(raw_ev, dict):
                    continue
                parsed = self._parse_event(raw_ev, max_outcomes=max_outcomes)
                if parsed is None:
                    continue
                ev_key = parsed.event_id or parsed.title.lower()
                if ev_key in seen_ids:
                    continue
                seen_ids.add(ev_key)
                unique_events.append(parsed)

        if success_count == 0 and last_http_error is not None:
            raise last_http_error

        active_events = [ev for ev in unique_events if not ev.closed]
        if active_events:
            return active_events[:max_events]
        closed_events = [ev for ev in unique_events if ev.closed]
        return closed_events[:max_events]
