from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import httpx

from vpn_control_plane.crons.base import interval_delays, run_iterations_forever
from vpn_control_plane.data import ControlPlaneStore, ExternalSubscriptionRecord
from vpn_control_plane.external_subscriptions.cache import (
    FeedSource,
    ResolvedExternalInbound,
    ResolvedInbounds,
    ResolvedInboundsStore,
)
from vpn_control_plane.external_subscriptions.parser import (
    ParsedSubscriptionEntry,
    parse_subscription_body,
)
from vpn_control_plane.external_subscriptions.slug import assign_slugs

logger = logging.getLogger(__name__)

Fetcher = Callable[[str], Awaitable[str]]

_FETCH_TIMEOUT_SECONDS = 30.0
_TICK_SECONDS = 60


def build_resolved_inbounds(
    subscription: ExternalSubscriptionRecord,
    entries: list[ParsedSubscriptionEntry],
    *,
    now: str,
) -> list[ResolvedExternalInbound]:
    """Filter feed entries by fragment and assign each a stable slug."""
    if subscription.inbound_filter is not None:
        pattern = re.compile(subscription.inbound_filter)
        entries = [entry for entry in entries if pattern.search(entry.label)]
    return [
        ResolvedExternalInbound(slug=slug, label=entry.label, uri=entry.uri, updatedAt=now)
        for slug, entry in assign_slugs(entries)
    ]


class ExternalSubscriptionService:
    def __init__(
        self,
        store: ControlPlaneStore,
        *,
        fetcher: Fetcher | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._write_lock = asyncio.Lock()
        self._store = store
        self._cache = ResolvedInboundsStore(store)
        self._fetch = fetcher or _http_fetch
        self._now = now or (lambda: datetime.now(UTC))

    async def run_forever(self) -> None:
        await run_iterations_forever(
            "External subscriptions refresh",
            self.refresh_due,
            delay_until_next_run=interval_delays(_TICK_SECONDS),
        )

    async def refresh_due(self) -> None:
        """Refresh only subscriptions whose updateInterval has elapsed (the loop's per-tick work)."""
        async with self._write_lock:
            sources = await asyncio.to_thread(self._cache.sources)
            now = self._now()
            due = [source for source in sources if _is_due(source, now)]
            await self._refresh(due, now)

    async def refresh_all(self) -> ResolvedInbounds:
        """Force-refresh all configured sources and return the last known entries."""
        async with self._write_lock:
            sources = await asyncio.to_thread(self._cache.sources)
            await self._refresh(sources, self._now())
            current = await asyncio.to_thread(self._store.load_feeds)
            return await asyncio.to_thread(self._cache.load, current)

    async def discover(self, subscription: ExternalSubscriptionRecord) -> list[ResolvedExternalInbound]:
        body = await self._fetch(subscription.url)
        return build_resolved_inbounds(subscription, parse_subscription_body(body), now=self._now().isoformat())

    async def refresh_selected(self, feed_ids: set[str]) -> dict[str, bool]:
        async with self._write_lock:
            sources = await asyncio.to_thread(self._cache.sources)
            selected = [source for source in sources if source.subscription.id in feed_ids]
            return await self._refresh(selected, self._now())

    async def _refresh(
        self,
        to_refresh: list[FeedSource],
        now_dt: datetime,
    ) -> dict[str, bool]:
        now_iso = now_dt.isoformat()
        bodies = await self._fetch_bodies({source.subscription.url for source in to_refresh})
        results: dict[str, bool] = {}
        for source in to_refresh:
            subscription = source.subscription
            body = bodies.get(subscription.url)
            if body is None:
                results[subscription.id] = False
                continue
            entries = build_resolved_inbounds(subscription, parse_subscription_body(body), now=now_iso)
            results[subscription.id] = await asyncio.to_thread(self._cache.save, source, entries, refreshed_at=now_dt)
        return results

    async def _fetch_bodies(self, urls: set[str]) -> dict[str, str | None]:
        bodies: dict[str, str | None] = {}
        for url in urls:
            try:
                bodies[url] = await self._fetch(url)
            except Exception:  # noqa: BLE001 - one feed failing must not abort the others.
                logger.warning("External subscription fetch failed")
                bodies[url] = None
        return bodies


def _is_due(source: FeedSource, now: datetime) -> bool:
    return source.refreshed_at is None or (
        now - source.refreshed_at >= timedelta(minutes=source.subscription.update_interval)
    )


async def _http_fetch(url: str) -> str:
    async with httpx.AsyncClient(timeout=_FETCH_TIMEOUT_SECONDS, follow_redirects=True) as client:
        response = await client.get(url, headers={"User-Agent": "vpn-control-plane"})
        response.raise_for_status()
        return response.text
