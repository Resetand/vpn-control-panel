from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from vpn_control_plane.data.configuration import ENV_TEMPLATE_RE, RawConfiguration
from vpn_control_plane.data.models import ClientRecord, ExternalInboundRecord, NodeInboundRecord, StateModel
from vpn_control_plane.data.subscription_types import normalize_subscription_types

RecordKind = Literal["client", "inbound"]


@dataclass(frozen=True)
class ConfigurationRevision:
    id: int
    created_at: datetime
    actor: str
    description: str


@dataclass(frozen=True)
class ConfigurationSnapshot:
    raw: RawConfiguration
    revision: ConfigurationRevision


class RevisionIndex:
    """Derived metadata for immutable revision files. Missing rows are rebuilt on the next lookup."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def list_revisions(
        self,
        head: ConfigurationSnapshot,
        read_snapshot: Callable[[int], ConfigurationSnapshot],
        *,
        before: int | None = None,
        limit: int | None = None,
        record: tuple[RecordKind, str] | None = None,
    ) -> list[ConfigurationRevision]:
        with closing(sqlite3.connect(self._path)) as db, db:
            db.executescript(
                """CREATE TABLE IF NOT EXISTS revisions (
                       id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, actor TEXT NOT NULL, description TEXT NOT NULL
                   );
                   CREATE TABLE IF NOT EXISTS changed_records (
                       kind TEXT NOT NULL, identity TEXT NOT NULL, revision INTEGER NOT NULL,
                       PRIMARY KEY (kind, identity, revision)
                   ) WITHOUT ROWID;"""
            )
            if _indexed_revision(db) < head.revision.id:
                self._index_pending(db, head, read_snapshot)
            last = min(head.revision.id, before - 1) if before is not None else head.revision.id
            if record is None:
                rows = db.execute(
                    "SELECT id, created_at, actor, description FROM revisions WHERE id <= ? ORDER BY id DESC LIMIT ?",
                    (last, limit if limit is not None else -1),
                )
                return [
                    ConfigurationRevision(i, datetime.fromisoformat(at), actor, description)
                    for i, at, actor, description in rows
                ]
            assert limit is not None
            return self._record_revisions(db, record, last=last, limit=limit)

    @staticmethod
    def _index_pending(
        db: sqlite3.Connection, head: ConfigurationSnapshot, read_snapshot: Callable[[int], ConfigurationSnapshot]
    ) -> None:
        # Writers publish snapshots independently. A failed index transaction resumes at the last indexed ID.
        db.execute("BEGIN IMMEDIATE")
        start = _indexed_revision(db)
        if start >= head.revision.id:
            return
        previous = _record_values(read_snapshot(start).raw) if start else {}
        for revision_id in range(start + 1, head.revision.id + 1):
            snap = head if revision_id == head.revision.id else read_snapshot(revision_id)
            rev = snap.revision
            db.execute(
                "INSERT INTO revisions VALUES (?, ?, ?, ?)",
                (rev.id, rev.created_at.isoformat(), rev.actor, rev.description),
            )
            current = _record_values(snap.raw)
            db.executemany(
                "INSERT INTO changed_records VALUES (?, ?, ?)",
                (
                    (kind, ident, rev.id)
                    for kind, ident in previous.keys() | current.keys()
                    if previous.get((kind, ident)) != current.get((kind, ident))
                ),
            )
            previous = current

    @staticmethod
    def _record_revisions(
        db: sqlite3.Connection, record: tuple[RecordKind, str], *, last: int, limit: int
    ) -> list[ConfigurationRevision]:
        kind, identifier = record
        identifier = identifier.strip()
        identities = [f"literal:{identifier}"]
        identities.extend(f"env:{name}" for name, value in os.environ.items() if value.strip() == identifier)
        ids = {
            revision
            for identity in identities
            for (revision,) in db.execute(
                """SELECT revision FROM changed_records WHERE kind = ? AND identity = ? AND revision <= ?
                   ORDER BY revision DESC LIMIT ?""",
                (kind, identity, last, limit),
            )
        }
        selected = sorted(ids, reverse=True)[:limit]
        if not selected:
            return []
        placeholders = ",".join("?" for _ in selected)
        rows = db.execute(
            f"SELECT id, created_at, actor, description FROM revisions WHERE id IN ({placeholders}) ORDER BY id DESC",
            selected,
        )
        return [
            ConfigurationRevision(i, datetime.fromisoformat(at), actor, description)
            for i, at, actor, description in rows
        ]


def _indexed_revision(db: sqlite3.Connection) -> int:
    result: int = db.execute("SELECT COALESCE(MAX(id), 0) FROM revisions").fetchone()[0]
    return result


def _record_values(raw: RawConfiguration) -> dict[tuple[RecordKind, str], Any]:
    raw = normalize_subscription_types(raw)
    records: dict[tuple[RecordKind, str], Any] = {}
    for client in _object_rows(raw.get("clients")):
        if isinstance(client.get("id"), str):
            records["client", _stored_identity(client["id"])] = _aliased_fields(ClientRecord, client)
    for inbound in _object_rows(raw.get("externalInbounds", raw.get("external_inbounds"))):
        if isinstance(inbound.get("tag"), str):
            records["inbound", _stored_identity(inbound["tag"])] = (
                None,
                _aliased_fields(ExternalInboundRecord, inbound),
            )
    for node in _object_rows(raw.get("nodes")):
        for inbound in _object_rows(node.get("inbounds")):
            if isinstance(inbound.get("tag"), str):
                records["inbound", _stored_identity(inbound["tag"])] = (
                    node.get("id"),
                    _aliased_fields(NodeInboundRecord, inbound),
                )
    return records


def _stored_identity(value: str) -> str:
    # Resolve only at lookup so a restart with different environment bindings still finds old revisions.
    match = ENV_TEMPLATE_RE.fullmatch(value)
    return f"env:{match.group(1)}" if match else f"literal:{value.strip()}"


def _object_rows(value: Any) -> Iterator[RawConfiguration]:
    if isinstance(value, list):
        yield from (row for row in value if isinstance(row, dict))


def _aliased_fields(model: type[StateModel], raw: RawConfiguration) -> RawConfiguration:
    fields = model.model_fields
    return {(fields[key].alias or key) if key in fields else key: value for key, value in raw.items()}
