from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from cryptography.fernet import InvalidToken
from pydantic import BaseModel, ConfigDict, Field

from vpn_control_plane.data.models import (
    ExternalInboundRecord,
    ExternalSubscriptionRecord,
)
from vpn_control_plane.data.relational import read_feeds

if TYPE_CHECKING:
    from vpn_control_plane.data.store import ControlPlaneStore


logger = logging.getLogger(__name__)


class ResolvedExternalInboundLabel(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    slug: str
    label: str
    updated_at: str = Field(alias="updatedAt")


class ResolvedExternalInbound(ResolvedExternalInboundLabel):
    uri: str


ResolvedInbounds = dict[str, list[ResolvedExternalInbound]]


@dataclass(frozen=True)
class FeedSource:
    id: str
    subscription: ExternalSubscriptionRecord
    refreshed_at: datetime | None


def source_definition(source: ExternalSubscriptionRecord) -> str:
    return json.dumps([source.url, source.inbound_filter], ensure_ascii=False, separators=(",", ":"))


class ResolvedInboundsStore:
    def __init__(self, store: ControlPlaneStore) -> None:
        self._store = store

    def sources(self) -> list[FeedSource]:
        with self._store.connection() as db:
            subscriptions = read_feeds(db, self._store.cipher)
            keys = [(feed_id, self._fingerprint(subscription)) for feed_id, subscription in subscriptions.items()]
            if not keys:
                return []
            placeholders = ",".join("(?, ?)" for _ in keys)
            refreshes = dict(
                db.execute(
                    "SELECT feed_id, refreshed_at FROM subscription_feed_cache "
                    f"WHERE (feed_id, source_fingerprint) IN (VALUES {placeholders})",
                    [value for key in keys for value in key],
                )
            )
        return [
            FeedSource(
                feed_id, subscription, datetime.fromisoformat(refreshes[feed_id]) if feed_id in refreshes else None
            )
            for feed_id, subscription in subscriptions.items()
        ]

    def load(self, subscriptions: Sequence[ExternalSubscriptionRecord]) -> ResolvedInbounds:
        resolved: ResolvedInbounds = {}
        for feed_id, rows in self._load_entries(subscriptions, include_uri=True).items():
            entries = resolved[feed_id] = []
            for row in rows:
                try:
                    uri = self._store.cipher.decrypt(row["uri_ciphertext"])
                except InvalidToken:
                    logger.warning("Skipping unreadable cached connection in feed %s (entry %s)", feed_id, row["slug"])
                    continue
                entries.append(
                    ResolvedExternalInbound(slug=row["slug"], label=row["label"], updatedAt=row["updated_at"], uri=uri)
                )
        return resolved

    def load_labels(
        self, subscriptions: Sequence[ExternalSubscriptionRecord]
    ) -> dict[str, list[ResolvedExternalInboundLabel]]:
        return {
            feed_id: [
                ResolvedExternalInboundLabel(slug=row["slug"], label=row["label"], updatedAt=row["updated_at"])
                for row in rows
            ]
            for feed_id, rows in self._load_entries(subscriptions, include_uri=False).items()
        }

    def _load_entries(
        self, subscriptions: Sequence[ExternalSubscriptionRecord], *, include_uri: bool
    ) -> dict[str, list[sqlite3.Row]]:
        if not subscriptions:
            return {}
        placeholders = ",".join("(?, ?)" for _ in subscriptions)
        uri = ", entry.uri_ciphertext" if include_uri else ""
        with self._store.connection() as db:
            rows = db.execute(
                f"""WITH requested(feed_id, fingerprint) AS (VALUES {placeholders})
                    SELECT requested.feed_id, entry.slug, entry.label, entry.updated_at{uri}
                    FROM requested JOIN subscription_feed AS feed ON feed.id = requested.feed_id
                    JOIN subscription_feed_cache AS cache
                      ON cache.feed_id = feed.id AND cache.source_fingerprint = requested.fingerprint
                    LEFT JOIN subscription_feed_entry AS entry
                      ON entry.feed_id = feed.id AND entry.source_fingerprint = requested.fingerprint
                    ORDER BY feed.display_order, entry.position""",
                [value for sub in subscriptions for value in (sub.id, self._fingerprint(sub))],
            ).fetchall()
        resolved: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            entries = resolved.setdefault(row["feed_id"], [])
            if row["slug"] is not None:
                entries.append(row)
        return resolved

    def save(self, source: FeedSource, entries: list[ResolvedExternalInbound], *, refreshed_at: datetime) -> bool:
        fingerprint = self._fingerprint(source.subscription)
        refreshed = refreshed_at.astimezone(UTC).isoformat(timespec="microseconds")
        prepared = [
            (
                source.id,
                fingerprint,
                position,
                entry.slug,
                entry.label,
                self._store.cipher.encrypt(entry.uri),
                entry.updated_at,
            )
            for position, entry in enumerate(entries)
        ]
        with self._store.connection(write=True) as db:
            live = read_feeds(db, self._store.cipher, feed_id=source.id).get(source.id)
            if live is None or self._fingerprint(live) != fingerprint:
                return False
            latest = db.execute(
                """INSERT INTO subscription_feed_cache (feed_id, source_fingerprint, refreshed_at) VALUES (?, ?, ?)
                   ON CONFLICT (feed_id, source_fingerprint) DO UPDATE SET refreshed_at = excluded.refreshed_at
                   WHERE excluded.refreshed_at >= subscription_feed_cache.refreshed_at""",
                (source.id, fingerprint, refreshed),
            )
            if latest.rowcount == 0:
                return False
            db.execute(
                "DELETE FROM subscription_feed_entry WHERE feed_id = ? AND source_fingerprint = ?",
                (source.id, fingerprint),
            )
            db.executemany(
                """INSERT INTO subscription_feed_entry
                   (feed_id, source_fingerprint, position, slug, label, uri_ciphertext, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                prepared,
            )
        return True

    def _fingerprint(self, source: ExternalSubscriptionRecord) -> bytes:
        return self._store.cipher.fingerprint(f"subscription-feed:{source_definition(source)}")


def resolve_reference(inbound: ExternalInboundRecord, resolved: ResolvedInbounds) -> str | None:
    if inbound.uri is not None:
        return inbound.uri
    if inbound.feed_id is None or inbound.selector_kind is None or inbound.selector is None:
        return None
    entry = match_reference(inbound.selector_kind, inbound.selector, resolved.get(inbound.feed_id, []))
    return entry.uri if entry else None


def match_reference[Entry: ResolvedExternalInboundLabel](
    selector_kind: str, selector: str, entries: Sequence[Entry]
) -> Entry | None:
    if selector_kind == "regex":
        try:
            pattern = re.compile(selector)
        except re.error:
            return None
        for entry in entries:
            if pattern.search(entry.slug):
                return entry
        return None
    for entry in entries:
        if entry.slug == selector:
            return entry
    return None
