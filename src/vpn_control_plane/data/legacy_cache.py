from __future__ import annotations

import json
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from pydantic import TypeAdapter

from vpn_control_plane.data.configuration import ENV_TEMPLATE_RE
from vpn_control_plane.data.legacy import LegacyHistory
from vpn_control_plane.data.models import ExternalSubscriptionRecord
from vpn_control_plane.external_subscriptions.cache import (
    ResolvedExternalInbound,
    ResolvedInboundsStore,
    source_definition,
)

_ENTRIES = TypeAdapter(list[ResolvedExternalInbound])


def import_legacy_feed_cache(cache: ResolvedInboundsStore, path: Path, legacy: LegacyHistory) -> int:
    try:
        payload = json.loads(path.read_bytes())
        cache_mtime = path.stat().st_mtime
    except (OSError, ValueError):
        return 0
    if not isinstance(payload, dict):
        return 0
    raw = legacy.revisions[-1].raw
    literal_sources = _literal_sources(raw.get("externalSubscriptions", raw.get("external_subscriptions")))
    imported = 0
    for source in cache.sources():
        name = source.subscription.name
        legacy_fingerprint = sha256(source_definition(source.subscription).encode()).hexdigest()
        if "version" in payload:
            cached = payload.get("sources")
            row = cached.get(name) if payload["version"] == 1 and isinstance(cached, dict) else None
            if not isinstance(row, dict) or row.get("fingerprint") != legacy_fingerprint:
                continue
            raw_entries = row.get("entries")
        else:
            if literal_sources.get(name) != legacy_fingerprint or cache_mtime < legacy.config_mtime:
                continue
            raw_entries = payload.get(name)

        try:
            entries = _ENTRIES.validate_python(raw_entries)
            timestamps = [datetime.fromisoformat(entry.updated_at) for entry in entries]
            if any(timestamp.tzinfo is None for timestamp in timestamps):
                continue
            if "version" not in payload and any(
                not legacy.config_mtime <= timestamp.timestamp() <= cache_mtime for timestamp in timestamps
            ):
                continue
            refreshed_at = min(timestamps, default=datetime.fromtimestamp(cache_mtime, UTC))
        except (ValueError, OverflowError, OSError):
            continue
        imported += cache.save(source, entries, refreshed_at=refreshed_at)
    return imported


def _literal_sources(value: object) -> dict[str, str]:
    if not isinstance(value, list):
        return {}
    fingerprints = {}
    for raw in value:
        try:
            source = ExternalSubscriptionRecord.model_validate(raw)
        except ValueError:
            continue
        if not any(
            ENV_TEMPLATE_RE.fullmatch(value) for value in (source.name, source.url, source.inbound_filter or "")
        ):
            fingerprints[source.name] = sha256(source_definition(source).encode()).hexdigest()
    return fingerprints
