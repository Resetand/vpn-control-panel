import json
import sqlite3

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

__depends__ = {"002-use-uuids-for-catalog-and-history"}

PLAINTEXT_COLUMNS = {
    "subscription": {
        "profile_web_page_url": "profile_web_page_url_ciphertext",
        "subscription_userinfo": "subscription_userinfo_ciphertext",
        "support_url": "support_url_ciphertext",
        "routing": "routing_ciphertext",
    },
    "client_subscription_key": {"current_token": "current_ciphertext", "legacy_token": "legacy_ciphertext"},
    "node": {"base_path": "base_path_ciphertext"},
    "subscription_feed": {"url": "url_ciphertext"},
    "external_inbound": {"static_uri": "static_uri_ciphertext"},
}
STORAGE_TABLES = (
    "service_settings",
    "config_revision",
    "config_revision_change",
    "config_apply_attempt",
    "config_apply_result",
    "subscription_feed_cache",
    "subscription_feed_entry",
)


CATALOG_TABLES = ("subscription", "client_subscription_key", "node", "subscription_feed", "external_inbound")
CATALOG_SQL = """
CREATE TABLE subscription (
    id TEXT PRIMARY KEY NOT NULL CHECK(length(id) = 36),
    code TEXT NOT NULL UNIQUE CHECK(length(code) > 0),
    label TEXT NOT NULL CHECK(length(label) > 0),
    display_order INTEGER NOT NULL CHECK(display_order >= 0),
    profile_title TEXT,
    profile_update_interval INTEGER,
    profile_web_page_url TEXT,
    subscription_userinfo TEXT,
    support_url TEXT,
    happ_provider_id TEXT,
    announce TEXT,
    routing TEXT,
    routing_enable INTEGER CHECK(routing_enable IN (0, 1))
) STRICT;

CREATE TABLE client_subscription_key (
    fingerprint BLOB PRIMARY KEY NOT NULL CHECK(length(fingerprint) = 32),
    client_id TEXT NOT NULL REFERENCES client(id) DEFERRABLE INITIALLY DEFERRED,
    is_current INTEGER NOT NULL CHECK(is_current IN (0, 1)),
    is_legacy INTEGER NOT NULL CHECK(is_legacy IN (0, 1)),
    is_public INTEGER NOT NULL CHECK(is_public IN (0, 1)),
    current_token TEXT CHECK(current_token IS NULL OR is_current = 1),
    legacy_token TEXT CHECK(legacy_token IS NULL OR is_legacy = 1),
    CHECK(is_current + is_legacy + is_public > 0)
) STRICT;

CREATE UNIQUE INDEX client_subscription_key_current
    ON client_subscription_key(client_id) WHERE is_current = 1;

CREATE UNIQUE INDEX client_subscription_key_legacy
    ON client_subscription_key(client_id) WHERE is_legacy = 1;

CREATE UNIQUE INDEX client_subscription_key_public
    ON client_subscription_key(client_id) WHERE is_public = 1;

CREATE TABLE node (
    id TEXT PRIMARY KEY NOT NULL CHECK(length(id) = 36),
    host TEXT NOT NULL CHECK(length(host) > 0),
    port INTEGER NOT NULL CHECK(port BETWEEN 1 AND 65535),
    base_path TEXT NOT NULL,
    api_token_ciphertext BLOB NOT NULL,
    scheme TEXT NOT NULL CHECK(scheme IN ('http', 'https')),
    label TEXT,
    xui_fallback_client_email TEXT,
    display_order INTEGER NOT NULL CHECK(display_order >= 0)
) STRICT;

CREATE TABLE subscription_feed (
    id TEXT PRIMARY KEY NOT NULL CHECK(length(id) = 36),
    name TEXT NOT NULL UNIQUE CHECK(length(name) > 0),
    url TEXT NOT NULL,
    update_interval INTEGER NOT NULL CHECK(update_interval > 0),
    inbound_filter TEXT,
    display_order INTEGER NOT NULL CHECK(display_order >= 0)
) STRICT;

CREATE TABLE external_inbound (
    id TEXT PRIMARY KEY NOT NULL REFERENCES inbound(id) DEFERRABLE INITIALLY DEFERRED,
    static_uri TEXT,
    feed_id TEXT REFERENCES subscription_feed(id) DEFERRABLE INITIALLY DEFERRED,
    selector_kind TEXT,
    selector TEXT,
    display_order INTEGER NOT NULL CHECK(display_order >= 0),
    CHECK(
        (static_uri IS NOT NULL AND feed_id IS NULL AND selector_kind IS NULL AND selector IS NULL)
        OR
        (static_uri IS NULL AND feed_id IS NOT NULL AND selector_kind IS NOT NULL
            AND selector_kind IN ('slug', 'regex') AND selector IS NOT NULL AND length(selector) > 0)
    )
) STRICT;

CREATE INDEX external_inbound_feed ON external_inbound(feed_id);

CREATE VIEW v_inbound AS
SELECT i.*, n.node_id, n.xui_inbound_id, n.xui_fallback_client_email,
       e.static_uri, e.feed_id, e.selector_kind, e.selector,
       coalesce(n.display_order, e.display_order) AS display_order
FROM inbound i
LEFT JOIN node_inbound n ON n.id = i.id
LEFT JOIN external_inbound e ON e.id = i.id;
"""
STORAGE_SQL = """
CREATE TABLE service_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    key_fingerprint BLOB NOT NULL,
    public_token_salt TEXT CHECK(public_token_salt IS NULL OR typeof(public_token_salt) = 'text'),
    telegram_token_ciphertext BLOB,
    backup_token_fingerprint BLOB
);
CREATE TABLE config_revision (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    description TEXT NOT NULL,
    snapshot_format INTEGER NOT NULL,
    snapshot_json TEXT NOT NULL,
    restored_from INTEGER REFERENCES config_revision
);
CREATE TABLE config_revision_change (
    kind TEXT NOT NULL,
    identity BLOB NOT NULL,
    revision_id INTEGER NOT NULL REFERENCES config_revision,
    PRIMARY KEY (kind, identity, revision_id)
) WITHOUT ROWID;
CREATE TABLE config_apply_attempt (
    id INTEGER PRIMARY KEY,
    revision_id INTEGER NOT NULL REFERENCES config_revision,
    started_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('unverified','complete','partial'))
);
CREATE INDEX apply_by_revision ON config_apply_attempt(revision_id,id);
CREATE TABLE config_apply_result (
    attempt_id INTEGER NOT NULL REFERENCES config_apply_attempt,
    position INTEGER NOT NULL,
    result_json TEXT NOT NULL,
    PRIMARY KEY (attempt_id, position)
) WITHOUT ROWID;

CREATE TABLE subscription_feed_cache (
    feed_id TEXT NOT NULL,
    source_fingerprint BLOB NOT NULL,
    refreshed_at TEXT NOT NULL,
    PRIMARY KEY (feed_id, source_fingerprint)
) WITHOUT ROWID;

CREATE TABLE subscription_feed_entry (
    feed_id TEXT NOT NULL,
    source_fingerprint BLOB NOT NULL,
    position INTEGER NOT NULL CHECK (position >= 0),
    slug TEXT NOT NULL,
    label TEXT NOT NULL,
    uri TEXT NOT NULL CHECK(typeof(uri) = 'text'),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (feed_id, source_fingerprint, position),
    FOREIGN KEY (feed_id, source_fingerprint)
        REFERENCES subscription_feed_cache (feed_id, source_fingerprint) ON DELETE CASCADE
) WITHOUT ROWID;
"""


def convert(rows: Snapshot) -> str:
    for table, columns in PLAINTEXT_COLUMNS.items():
        for row in rows[table]:
            for column, old in columns.items():
                row[column] = decrypt_field(row.pop(old))
    for row in rows["node"]:
        decrypt_field(row["api_token_ciphertext"])
    return json.dumps(rows, ensure_ascii=False, separators=(",", ":"))


def apply(db: sqlite3.Connection) -> None:
    db.row_factory = sqlite3.Row
    db.execute("CREATE TEMP TABLE converted_revision(id INTEGER PRIMARY KEY, snapshot_json TEXT NOT NULL)")
    active = None
    for revision, rows in read_revisions(db, 2):
        try:
            snapshot = convert(rows)
        except (InvalidToken, ValueError, TypeError, KeyError):
            raise ValueError(f"invalid configuration snapshot {revision}") from None
        db.execute("INSERT INTO converted_revision VALUES(?,?)", (revision, snapshot))
        active = rows

    for table in STORAGE_TABLES:
        db.execute(f"ALTER TABLE {table} RENAME TO {table}_old")
    db.execute("DROP INDEX apply_by_revision")
    execute_sql(db, STORAGE_SQL)
    db.execute("""
        INSERT INTO config_revision
        SELECT r.id, created_at, actor, description, 3, c.snapshot_json, restored_from
        FROM config_revision_old r JOIN converted_revision c USING (id) ORDER BY r.id
    """)
    for table in ("config_revision_change", "config_apply_attempt", "config_apply_result", "subscription_feed_cache"):
        db.execute(f"INSERT INTO {table} SELECT * FROM {table}_old")

    for row in db.execute("SELECT * FROM service_settings_old"):
        salt = row["public_token_salt"]
        db.execute(
            "INSERT INTO service_settings VALUES(?,?,?,?,?)",
            (
                row["id"],
                row["key_fingerprint"],
                migration_cipher.get().decrypt(salt) if salt is not None else None,
                row["telegram_token_ciphertext"],
                row["backup_token_fingerprint"],
            ),
        )
    for feed, fingerprint, position, slug, label, uri, updated in db.execute(
        "SELECT * FROM subscription_feed_entry_old"
    ):
        db.execute(
            "INSERT INTO subscription_feed_entry VALUES(?,?,?,?,?,?,?)",
            (feed, fingerprint, position, slug, label, migration_cipher.get().decrypt(uri), updated),
        )
    for table in reversed(STORAGE_TABLES):
        db.execute(f"DROP TABLE {table}_old")
    db.execute("DROP VIEW v_inbound")
    for table in reversed(CATALOG_TABLES):
        db.execute(f"DROP TABLE {table}")
    execute_sql(db, CATALOG_SQL)
    if active is not None:
        insert_rows(db, active, CATALOG_TABLES)
    db.execute("PRAGMA user_version=3")


steps = [step(apply)]
