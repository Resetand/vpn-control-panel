"""Fixed SQLite catalog and snapshot formats used by released migrations."""

from __future__ import annotations

import base64
import json
import sqlite3
from collections.abc import Iterator
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from cryptography.fernet import InvalidToken

if TYPE_CHECKING:
    from vpn_control_plane.data.secrets import Cipher

migration_cipher: ContextVar[Cipher] = ContextVar("migration_cipher")

# The original snapshot encoder sorted each table by these keys.
TABLES = {
    "subscription": "id",
    "client": "id",
    "client_subscription_key": "fingerprint",
    "node": "id",
    "subscription_feed": "id",
    "inbound": "id",
    "node_inbound": "id",
    "external_inbound": "id",
    "inbound_list": "id",
    "inbound_list_item": "list_id, inbound_id",
}
type Snapshot = dict[str, list[dict[str, Any]]]


def execute_sql(db: sqlite3.Connection, script: str) -> None:
    """executescript would commit an open transaction before running the DDL."""
    statement = ""
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ""
    if statement.strip():
        raise ValueError("incomplete migration SQL")


def read_revisions(db: sqlite3.Connection, version: int) -> Iterator[tuple[int, Snapshot]]:
    active = {
        table: [
            {key: base64.b64encode(v).decode("ascii") if isinstance(v, bytes) else v for key, v in dict(row).items()}
            for row in db.execute(f"SELECT * FROM {table} ORDER BY {order}")
        ]
        for table, order in TABLES.items()
    }
    head = db.execute("SELECT max(id) FROM config_revision").fetchone()[0]
    if head is None and any(active.values()):
        raise ValueError("configuration has no published revision")
    for revision, fmt, blob in db.execute(
        "SELECT id,snapshot_format,snapshot_ciphertext FROM config_revision ORDER BY id"
    ):
        try:
            rows = json.loads(migration_cipher.get().decrypt(blob))
            if fmt != version or not isinstance(rows, dict) or rows.keys() != TABLES.keys():
                raise ValueError
            if any(
                not isinstance(entries, list) or any(not isinstance(row, dict) for row in entries)
                for entries in rows.values()
            ):
                raise ValueError
        except (InvalidToken, ValueError, TypeError, KeyError, sqlite3.DatabaseError):
            raise ValueError(f"invalid configuration snapshot {revision}") from None
        if revision == head and rows != active:
            raise ValueError("configuration differs from the published revision")
        yield revision, rows


def insert_rows(db: sqlite3.Connection, snapshot: Snapshot, tables: tuple[str, ...]) -> None:
    for table in tables:
        columns = [(col[1], col[2]) for col in db.execute(f"PRAGMA table_info({table})")]
        names = [name for name, _ in columns]
        for row in snapshot[table]:
            if not isinstance(row, dict) or set(names) != row.keys():
                raise ValueError(f"invalid columns for {table}")
            values = [
                base64.b64decode(row[name], validate=True) if kind == "BLOB" and row[name] is not None else row[name]
                for name, kind in columns
            ]
            db.execute(f"INSERT INTO {table} VALUES ({','.join('?' for _ in names)})", values)


def decrypt_field(value: str | None) -> str | None:
    return None if value is None else migration_cipher.get().decrypt(base64.b64decode(value, validate=True))
