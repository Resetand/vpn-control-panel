from __future__ import annotations

import base64
import json
import sqlite3
from contextlib import closing

from vpn_control_plane.data import relational
from vpn_control_plane.data.revisions import RecordKind, revision_records
from vpn_control_plane.data.secrets import Cipher

SCHEMA_VERSION = 2
SNAPSHOT_FORMAT = 2


def upgrade_v1(db: sqlite3.Connection, cipher: Cipher) -> None:
    """Upgrade the catalog and history inside the caller's transaction."""
    active = relational.export_rows(db)
    head = db.execute("SELECT max(id) FROM config_revision").fetchone()[0]
    upgraded = None
    changes: dict[tuple[RecordKind, str], object] = {}
    db.execute("DELETE FROM config_revision_change")
    with closing(sqlite3.connect(":memory:")) as history:
        history.row_factory = sqlite3.Row
        history.execute("PRAGMA foreign_keys=ON")
        relational.create_schema(history)
        for revision, version, snapshot in db.execute(
            "SELECT id,snapshot_format,snapshot_ciphertext FROM config_revision ORDER BY id"
        ):
            if version != 1:
                raise ValueError(f"unexpected version of configuration snapshot {revision}")
            rows: relational.SnapshotRows = json.loads(cipher.decrypt(snapshot))
            if revision == head and rows != active:
                raise ValueError("configuration differs from the published revision")
            _upgrade_rows(rows, cipher)
            with history:
                relational.import_rows(history, rows)
            records = revision_records(relational.read_state(history, cipher))
            db.executemany(
                "INSERT INTO config_revision_change VALUES(?,?,?)",
                (
                    (kind, cipher.fingerprint(identity), revision)
                    for kind, identity in changes.keys() | records.keys()
                    if changes.get((kind, identity)) != records.get((kind, identity))
                ),
            )
            changes = records
            db.execute(
                "UPDATE config_revision SET snapshot_format=?, snapshot_ciphertext=? WHERE id=?",
                (
                    SNAPSHOT_FORMAT,
                    cipher.encrypt(json.dumps(rows, ensure_ascii=False, separators=(",", ":"))),
                    revision,
                ),
            )
            upgraded = rows

    db.execute("DROP VIEW v_inbound")
    for table in reversed(active):
        db.execute(f"DROP TABLE {table}")
    relational.create_schema(db)
    if upgraded is not None:
        relational.import_rows(db, upgraded)
    elif any(active.values()):
        raise ValueError("configuration has no published revision")
    db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def _upgrade_rows(rows: relational.SnapshotRows, cipher: Cipher) -> None:
    for node in rows["node"]:
        del node["public_id"]
    for inbound in rows["inbound"]:
        del inbound["tag"]

    emails = {client["id"]: str(client["xui_email"]) for client in rows["client"]}
    legacy = {key["client_id"]: key for key in rows["client_subscription_key"] if key["is_legacy"]}
    for key in rows["client_subscription_key"]:
        if not key["is_current"] or key["current_ciphertext"] is not None:
            continue
        old_token = emails[key["client_id"]]
        if legacy.get(key["client_id"]) is key:
            # Keep subId unset so Telegram can replace the old email-based token.
            if key["legacy_ciphertext"] is None:
                key["legacy_ciphertext"] = _encode(cipher.encrypt(old_token))
        else:
            # A separate legacy key already occupies that slot. Both old values must still resolve.
            key["current_ciphertext"] = _encode(cipher.encrypt(old_token))


def _encode(ciphertext: bytes) -> str:
    return base64.b64encode(ciphertext).decode("ascii")
