import base64
import json
import sqlite3
from collections import defaultdict
from typing import Any

from cryptography.fernet import InvalidToken
from yoyo import step  # type: ignore[import-untyped]

from vpn_control_plane.db.legacy_snapshots import (
    Snapshot,
    decrypt_field,
    execute_sql,
    insert_rows,
    migration_cipher,
    read_revisions,
)

__depends__ = {"001-init"}


UUID_TABLES = """
CREATE TABLE node (
    id TEXT PRIMARY KEY NOT NULL CHECK(length(id) = 36),
    host TEXT NOT NULL CHECK(length(host) > 0),
    port INTEGER NOT NULL CHECK(port BETWEEN 1 AND 65535),
    base_path_ciphertext BLOB NOT NULL,
    api_token_ciphertext BLOB NOT NULL,
    scheme TEXT NOT NULL CHECK(scheme IN ('http', 'https')),
    label TEXT,
    xui_fallback_client_email TEXT,
    display_order INTEGER NOT NULL CHECK(display_order >= 0)
) STRICT;
CREATE TABLE inbound (
    id TEXT PRIMARY KEY NOT NULL CHECK(length(id) = 36),
    label TEXT NOT NULL UNIQUE CHECK(length(label) > 0),
    critical INTEGER NOT NULL CHECK(critical IN (0, 1)),
    outage INTEGER NOT NULL CHECK(outage IN (0, 1))
) STRICT;
"""


def upgrade_rows(rows: Snapshot) -> None:
    for node in rows["node"]:
        del node["public_id"]
    for inbound in rows["inbound"]:
        del inbound["tag"]

    emails = {client["id"]: client["xui_email"] for client in rows["client"]}
    legacy = {key["client_id"]: key for key in rows["client_subscription_key"] if key["is_legacy"]}
    for key in rows["client_subscription_key"]:
        if not key["is_current"] or key["current_ciphertext"] is not None:
            continue
        same_key = legacy.get(key["client_id"]) is key
        column = "legacy_ciphertext" if same_key else "current_ciphertext"
        if key[column] is None:
            key[column] = base64.b64encode(migration_cipher.get().encrypt(emails[key["client_id"]])).decode("ascii")


def record_values(rows: Snapshot) -> dict[tuple[str, str], dict[str, Any]]:
    """Index the UUID records whose user-visible values changed, including ordered assignments."""
    records: dict[tuple[str, str], dict[str, Any]] = {}
    for kind, table in (
        ("client", "client"),
        ("subscription", "subscription"),
        ("node", "node"),
        ("provider", "subscription_feed"),
        ("inbound", "inbound"),
        ("inbound", "node_inbound"),
        ("inbound", "external_inbound"),
    ):
        for row in rows[table]:
            value = records.setdefault((kind, row["id"]), {})
            for field, item in row.items():
                if field not in ("display_order", "id"):
                    value[field] = decrypt_field(item) if field.endswith("_ciphertext") else item
    for key in rows["client_subscription_key"]:
        client = records["client", key["client_id"]]
        for role in ("current", "legacy"):
            if key[f"is_{role}"]:
                client[role] = decrypt_field(key[f"{role}_ciphertext"])
    items: dict[str, list[str]] = defaultdict(list)
    for item in sorted(rows["inbound_list_item"], key=lambda row: row["position"]):
        items[item["list_id"]].append(item["inbound_id"])
    for assignment in rows["inbound_list"]:
        profile = assignment["subscription_id"]
        client_id = assignment["client_id"]
        owner = ("client", client_id) if client_id is not None else ("subscription", profile)
        records[owner].setdefault("assignments", {})[profile] = items[assignment["id"]]
    return records


def apply(db: sqlite3.Connection) -> None:
    db.row_factory = sqlite3.Row
    db.execute("DELETE FROM config_revision_change")
    previous: dict[tuple[str, str], dict[str, Any]] = {}
    active = None
    for revision, rows in read_revisions(db, 1):
        try:
            upgrade_rows(rows)
            records = record_values(rows)
        except (ValueError, InvalidToken, TypeError, KeyError):
            raise ValueError(f"invalid configuration snapshot {revision}") from None
        db.executemany(
            "INSERT INTO config_revision_change VALUES(?,?,?)",
            (
                (kind, migration_cipher.get().fingerprint(identity), revision)
                for kind, identity in previous.keys() | records.keys()
                if records.get((kind, identity)) != previous.get((kind, identity))
            ),
        )
        previous = records
        db.execute(
            "UPDATE config_revision SET snapshot_format=2, snapshot_ciphertext=? WHERE id=?",
            (migration_cipher.get().encrypt(json.dumps(rows, ensure_ascii=False, separators=(",", ":"))), revision),
        )
        active = rows
    for table in ("node", "inbound"):
        db.execute(f"DROP TABLE {table}")
    execute_sql(db, UUID_TABLES)
    if active is not None:
        insert_rows(db, active, ("node", "inbound"))
        for key in active["client_subscription_key"]:
            values = [
                base64.b64decode(key[col]) if key[col] is not None else None
                for col in ("current_ciphertext", "legacy_ciphertext", "fingerprint")
            ]
            db.execute(
                "UPDATE client_subscription_key SET current_ciphertext=?, legacy_ciphertext=? WHERE fingerprint=?",
                values,
            )
    db.execute("PRAGMA user_version=2")


steps = [step(apply)]
