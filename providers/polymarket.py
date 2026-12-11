from __future__ import annotations

import asyncio
import json
import time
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
    HISTORY_URL = "https://data-api.polymarket.com/v2/prices-history"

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
                clob_tokens = _parse_json_list(m.get("clobTokenIds"))
                token_id = (
                    str(clob_tokens[yes_idx]).strip()
                    if yes_idx < len(clob_tokens)
                    else ""
                )
                raw_sub_vol = (
                    m.get("volumeNum")
                    if m.get("volumeNum") is not None
                    else m.get("volume")
                )
                sub_volume = _to_float(raw_sub_vol, 0.0)
                prob = _clamp_pct(_to_float(prices_raw[yes_idx], 0.0))
                parsed_outcomes.append(
                    PolymarketOutcome(
                        label=label,
                        probability=prob,
                        closed=bool(m.get("closed", False)),
                        volume=sub_volume,
                        token_id=token_id,
                    )
                )
            parsed_outcomes.sort(
                key=lambda o: (o.volume, o.probability),
                reverse=True,
            )
            parsed_outcomes = parsed_outcomes[:max_outcomes]
        else:
            m = markets[0] if isinstance(markets[0], dict) else None
            if m is not None:
                outcomes_raw = _parse_json_list(m.get("outcomes"))
                prices_raw = _parse_json_list(m.get("outcomePrices"))
                clob_tokens = _parse_json_list(m.get("clobTokenIds"))
                raw_sub_vol = (
                    m.get("volumeNum")
                    if m.get("volumeNum") is not None
                    else m.get("volume")
                )
                sub_volume = _to_float(raw_sub_vol, 0.0)
                mkt_closed = bool(m.get("closed", False))
                for idx, (name, price_val) in enumerate(zip(outcomes_raw, prices_raw)):
                    label = str(name).strip()
                    if not label:
                        continue
                    token_id = (
                        str(clob_tokens[idx]).strip()
                        if idx < len(clob_tokens)
                        else ""
                    )
                    prob = _clamp_pct(_to_float(price_val, 0.0))
                    parsed_outcomes.append(
                        PolymarketOutcome(
                            label=label,
                            probability=prob,
                            closed=mkt_closed,
                            volume=sub_volume,
                            token_id=token_id,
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

        active_events = sorted(
            (ev for ev in unique_events if not ev.closed),
            key=lambda ev: ev.volume,
            reverse=True,
        )
        if active_events:
            return active_events[:max_events]
        closed_events = sorted(
            (ev for ev in unique_events if ev.closed),
            key=lambda ev: ev.volume,
            reverse=True,
        )
        return closed_events[:max_events]

    async def fetch_price_history(
        self,
        token_id: str,
        interval: str = "1m",
        fidelity: int = 360,
        max_points: int = 120,
    ) -> list[tuple[int, float]]:
        """Fetch historical implied probability points [(unix_ts, pct)] for a CLOB token."""
        cleaned_id = str(token_id or "").strip()
        if not cleaned_id:
            return []

        bucket_seconds = int(fidelity) * 60 if fidelity and fidelity > 0 else 0

        async def _query(iv: str, use_bucket: bool = True) -> list[tuple[int, float]]:
            params: dict[str, Any] = {"token_id": cleaned_id, "interval": iv}
            if use_bucket and bucket_seconds > 0:
                params["bucket_seconds"] = bucket_seconds
            resp = await self.http_client.get(self.HISTORY_URL, params=params)
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict):
                return []
            raw_hist = payload.get("data")
            if not isinstance(raw_hist, list):
                raw_hist = payload.get("history")
            if not isinstance(raw_hist, list):
                return []
            by_ts: dict[int, float] = {}
            for item in raw_hist:
                if not isinstance(item, dict):
                    continue
                t_raw = item.get("timestamp")
                if t_raw is None:
                    t_raw = item.get("t")
                p_raw = item.get("price")
                if p_raw is None:
                    p_raw = item.get("p")
                if t_raw is None or p_raw is None:
                    continue
                ts = int(float(t_raw))
                by_ts[ts] = _clamp_pct(_to_float(p_raw, 0.0))
            return sorted(by_ts.items(), key=lambda pair: pair[0])

        try:
            points = await _query(interval, use_bucket=True)
            if len(points) < 2 and interval != "max":
                max_points_hist = await _query("max", use_bucket=True)
                if len(max_points_hist) > len(points):
                    points = max_points_hist
            if len(points) < 2 and bucket_seconds > 0:
                raw_hist = await _query("max", use_bucket=False)
                if len(raw_hist) > len(points):
                    points = raw_hist
        except (httpx.HTTPError, ValueError, TypeError):
            return []

        if max_points >= 2 and len(points) > max_points:
            step = (len(points) - 1) / float(max_points - 1)
            sampled = [points[int(round(i * step))] for i in range(max_points - 1)]
            sampled.append(points[-1])
            points = sampled
        return points

    async def populate_price_history(
        self,
        events: list[PolymarketEvent],
        max_concurrency: int = 8,
    ) -> None:
        """Populate outcome history curves concurrently for all outcomes with a token_id."""
        sem = asyncio.Semaphore(max(1, max_concurrency))
        targets = [
            outcome
            for ev in events
            for outcome in ev.outcomes
            if outcome.token_id and not outcome.history
        ]

        async def _load_one(outcome) -> None:
            async with sem:
                outcome.history = await self.fetch_price_history(outcome.token_id)

        if targets:
            await asyncio.gather(*(_load_one(o) for o in targets))

        # Complementary fallback for 2-outcome binary markets (e.g. Yes/No or 是/否)
        for ev in events:
            if len(ev.outcomes) == 2:
                o0, o1 = ev.outcomes[0], ev.outcomes[1]
                if abs(o0.probability + o1.probability - 100.0) <= 2.5:
                    if len(o0.history) >= 2 and len(o1.history) < 2:
                        o1.history = [
                            (t, _clamp_pct((100.0 - p) / 100.0)) for t, p in o0.history
                        ]
                    elif len(o1.history) >= 2 and len(o0.history) < 2:
                        o0.history = [
                            (t, _clamp_pct((100.0 - p) / 100.0)) for t, p in o1.history
                        ]

            for outcome in ev.outcomes:
                if len(outcome.history) >= 2:
                    cur_pct = round(max(0.0, min(100.0, outcome.probability)), 1)
                    if abs(outcome.history[-1][1] - cur_pct) >= 0.2:
                        if ev.closed or outcome.closed:
                            next_ts = outcome.history[-1][0] + 60
                        else:
                            next_ts = max(outcome.history[-1][0] + 60, int(time.time()))
                        outcome.history.append((next_ts, cur_pct))
