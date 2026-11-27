from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from collections.abc import Sequence
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from threading import RLock
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from vpn_control_plane.data import ExternalSubscriptionRecord, ExternalSubscriptionRef, parse_external_subscription_ref
from vpn_control_plane.data.configuration import ENV_TEMPLATE_RE

logger = logging.getLogger(__name__)


class ResolvedExternalInbound(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    # slug derived from the upstream fragment; this is what "@name:slug" references resolve against.
    slug: str
    label: str
    uri: str
    updated_at: str = Field(alias="updatedAt")


ResolvedInbounds = dict[str, list[ResolvedExternalInbound]]


class _CachedSource(BaseModel):
    fingerprint: str
    entries: list[ResolvedExternalInbound]


class _CacheDocument(BaseModel):
    version: Literal[1] = 1
    sources: dict[str, _CachedSource]


def source_fingerprint(source: ExternalSubscriptionRecord) -> str:
    definition = json.dumps([source.url, source.inbound_filter], ensure_ascii=False, separators=(",", ":"))
    return sha256(definition.encode()).hexdigest()


def migrate_legacy_feed_cache(content: bytes, sources: object, *, config_mtime: float, cache_mtime: float) -> bytes:
    """Bind only entries fetched while the stopped installation had this literal source definition."""
    try:
        payload = json.loads(content)
        if not isinstance(payload, dict) or isinstance(payload.get("version"), int) or not isinstance(sources, list):
            return content
    except ValueError:
        return content
    document = _CacheDocument(sources={})
    for raw in sources:
        try:
            source = ExternalSubscriptionRecord.model_validate(raw)
            if any(ENV_TEMPLATE_RE.fullmatch(v) for v in (source.name, source.url, source.inbound_filter or "")):
                continue
            entries = TypeAdapter(list[ResolvedExternalInbound]).validate_python(payload.get(source.name))
            for entry in entries:
                fetched = datetime.fromisoformat(entry.updated_at)
                if fetched.tzinfo is None or not config_mtime <= fetched.timestamp() <= cache_mtime:
                    break
            else:
                document.sources[source.name] = _CachedSource(fingerprint=source_fingerprint(source), entries=entries)
        except (ValueError, OverflowError, OSError):
            continue
    return (document.model_dump_json(by_alias=True, indent=2) + "\n").encode()


class ResolvedInboundsStore:
    """Reads/writes the generated resolved-inbounds file. Reads never raise — a missing or
    corrupt file yields an empty map so subscription rendering degrades gracefully."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)
        self._lock = RLock()

    def load(self, subscriptions: Sequence[ExternalSubscriptionRecord]) -> ResolvedInbounds:
        with self._lock:
            try:
                raw = self._path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return {}
            except (OSError, UnicodeError):
                logger.warning("Could not read resolved inbounds file", extra={"path": str(self._path)})
                return {}
            try:
                payload = json.loads(raw)
                # Legacy generated caches have no source identity, so refetch before serving their links.
                if isinstance(payload, dict) and "version" not in payload:
                    return {}
                cached = _CacheDocument.model_validate(payload).sources
            except (json.JSONDecodeError, ValidationError):
                logger.warning("Ignoring malformed resolved inbounds file", extra={"path": str(self._path)})
                return {}
        return {
            source.name: cached[source.name].entries
            for source in subscriptions
            if source.name in cached and cached[source.name].fingerprint == source_fingerprint(source)
        }

    def save(self, resolved: ResolvedInbounds, subscriptions: Sequence[ExternalSubscriptionRecord]) -> None:
        document = _CacheDocument(
            sources={
                source.name: _CachedSource(fingerprint=source_fingerprint(source), entries=resolved[source.name])
                for source in subscriptions
                if source.name in resolved
            }
        )
        serialized = document.model_dump_json(by_alias=True, indent=2) + "\n"
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    "w",
                    encoding="utf-8",
                    dir=self._path.parent,
                    prefix=f".{self._path.name}.",
                    suffix=".tmp",
                    delete=False,
                ) as temp_file:
                    temp_path = Path(temp_file.name)
                    temp_file.write(serialized)
                    temp_file.flush()
                    os.fsync(temp_file.fileno())
                try:
                    os.replace(temp_path, self._path)
                except OSError:
                    # Docker bind mounts may not support atomic rename across the overlay boundary.
                    self._path.write_text(serialized, encoding="utf-8")
                temp_path = None
            finally:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)


def resolve_reference(uri: str, resolved: ResolvedInbounds) -> str | None:
    """Resolve an externalInbound uri to a concrete share link.

    Literal uris pass through unchanged. "@name:slug" / "@name:~regex" references look up the
    resolved file and return the matching entry's uri, or None when nothing matches (so the
    caller can simply skip the link).
    """
    try:
        ref = parse_external_subscription_ref(uri)
    except ValueError:
        return None
    if ref is None:
        return uri
    entry = match_reference(ref, resolved.get(ref.name, []))
    return entry.uri if entry else None


def match_reference(
    ref: ExternalSubscriptionRef, entries: list[ResolvedExternalInbound]
) -> ResolvedExternalInbound | None:
    if ref.is_regex:
        try:
            pattern = re.compile(ref.query)
        except re.error:
            return None
        for entry in entries:
            if pattern.search(entry.slug):
                return entry
        return None
    for entry in entries:
        if entry.slug == ref.query:
            return entry
    return None
