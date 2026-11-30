CREATE TABLE IF NOT EXISTS subscription (
    id TEXT PRIMARY KEY NOT NULL CHECK(length(id) = 36),
    code TEXT NOT NULL UNIQUE CHECK(length(code) > 0),
    label TEXT NOT NULL CHECK(length(label) > 0),
    display_order INTEGER NOT NULL CHECK(display_order >= 0),
    profile_title TEXT,
    profile_update_interval INTEGER,
    profile_web_page_url_ciphertext BLOB,
    subscription_userinfo_ciphertext BLOB,
    support_url_ciphertext BLOB,
    happ_provider_id TEXT,
    announce TEXT,
    routing_ciphertext BLOB,
    routing_enable INTEGER CHECK(routing_enable IN (0, 1))
) STRICT;

CREATE TABLE IF NOT EXISTS client (
    id TEXT PRIMARY KEY NOT NULL CHECK(length(id) = 36),
    xui_email TEXT NOT NULL UNIQUE CHECK(length(xui_email) > 0),
    telegram_id TEXT UNIQUE CHECK(length(telegram_id) > 0),
    comment TEXT NOT NULL,
    display_order INTEGER NOT NULL CHECK(display_order >= 0)
) STRICT;

CREATE TABLE IF NOT EXISTS client_subscription_key (
    fingerprint BLOB PRIMARY KEY NOT NULL CHECK(length(fingerprint) = 32),
    client_id TEXT NOT NULL REFERENCES client(id) DEFERRABLE INITIALLY DEFERRED,
    is_current INTEGER NOT NULL CHECK(is_current IN (0, 1)),
    is_legacy INTEGER NOT NULL CHECK(is_legacy IN (0, 1)),
    is_public INTEGER NOT NULL CHECK(is_public IN (0, 1)),
    current_ciphertext BLOB CHECK(current_ciphertext IS NULL OR is_current = 1),
    legacy_ciphertext BLOB CHECK(legacy_ciphertext IS NULL OR is_legacy = 1),
    CHECK(is_current + is_legacy + is_public > 0)
) STRICT;

CREATE UNIQUE INDEX IF NOT EXISTS client_subscription_key_current
    ON client_subscription_key(client_id) WHERE is_current = 1;
CREATE UNIQUE INDEX IF NOT EXISTS client_subscription_key_legacy
    ON client_subscription_key(client_id) WHERE is_legacy = 1;
CREATE UNIQUE INDEX IF NOT EXISTS client_subscription_key_public
    ON client_subscription_key(client_id) WHERE is_public = 1;

CREATE TABLE IF NOT EXISTS node (
    id TEXT PRIMARY KEY NOT NULL CHECK(length(id) = 36),
    public_id INTEGER NOT NULL UNIQUE CHECK(public_id > 0),
    host TEXT NOT NULL CHECK(length(host) > 0),
    port INTEGER NOT NULL CHECK(port BETWEEN 1 AND 65535),
    base_path_ciphertext BLOB NOT NULL,
    api_token_ciphertext BLOB NOT NULL,
    scheme TEXT NOT NULL CHECK(scheme IN ('http', 'https')),
    label TEXT,
    xui_fallback_client_email TEXT,
    display_order INTEGER NOT NULL CHECK(display_order >= 0)
) STRICT;

CREATE TABLE IF NOT EXISTS subscription_feed (
    id TEXT PRIMARY KEY NOT NULL CHECK(length(id) = 36),
    name TEXT NOT NULL UNIQUE CHECK(length(name) > 0),
    url_ciphertext BLOB NOT NULL,
    update_interval INTEGER NOT NULL CHECK(update_interval > 0),
    inbound_filter TEXT,
    display_order INTEGER NOT NULL CHECK(display_order >= 0)
) STRICT;

CREATE TABLE IF NOT EXISTS inbound (
    id TEXT PRIMARY KEY NOT NULL CHECK(length(id) = 36),
    tag TEXT NOT NULL UNIQUE CHECK(length(tag) > 0),
    label TEXT NOT NULL UNIQUE CHECK(length(label) > 0),
    critical INTEGER NOT NULL CHECK(critical IN (0, 1)),
    outage INTEGER NOT NULL CHECK(outage IN (0, 1))
) STRICT;

CREATE TABLE IF NOT EXISTS node_inbound (
    id TEXT PRIMARY KEY NOT NULL REFERENCES inbound(id) DEFERRABLE INITIALLY DEFERRED,
    node_id TEXT NOT NULL REFERENCES node(id) DEFERRABLE INITIALLY DEFERRED,
    xui_inbound_id INTEGER NOT NULL CHECK(xui_inbound_id > 0),
    xui_fallback_client_email TEXT,
    display_order INTEGER NOT NULL CHECK(display_order >= 0)
) STRICT;

CREATE INDEX IF NOT EXISTS node_inbound_node ON node_inbound(node_id);

CREATE TABLE IF NOT EXISTS external_inbound (
    id TEXT PRIMARY KEY NOT NULL REFERENCES inbound(id) DEFERRABLE INITIALLY DEFERRED,
    static_uri_ciphertext BLOB,
    feed_id TEXT REFERENCES subscription_feed(id) DEFERRABLE INITIALLY DEFERRED,
    selector_kind TEXT,
    selector TEXT,
    display_order INTEGER NOT NULL CHECK(display_order >= 0),
    CHECK(
        (static_uri_ciphertext IS NOT NULL AND feed_id IS NULL AND selector_kind IS NULL AND selector IS NULL)
        OR
        (static_uri_ciphertext IS NULL AND feed_id IS NOT NULL AND selector_kind IS NOT NULL
            AND selector_kind IN ('slug', 'regex') AND selector IS NOT NULL AND length(selector) > 0)
    )
) STRICT;

CREATE INDEX IF NOT EXISTS external_inbound_feed ON external_inbound(feed_id);

CREATE TABLE IF NOT EXISTS inbound_list (
    id TEXT PRIMARY KEY NOT NULL CHECK(length(id) = 36),
    subscription_id TEXT NOT NULL REFERENCES subscription(id) DEFERRABLE INITIALLY DEFERRED,
    client_id TEXT REFERENCES client(id) DEFERRABLE INITIALLY DEFERRED,
    UNIQUE(subscription_id, client_id)
) STRICT;

CREATE UNIQUE INDEX IF NOT EXISTS inbound_list_common
    ON inbound_list(subscription_id) WHERE client_id IS NULL;
CREATE INDEX IF NOT EXISTS inbound_list_client ON inbound_list(client_id) WHERE client_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS inbound_list_item (
    list_id TEXT NOT NULL REFERENCES inbound_list(id) DEFERRABLE INITIALLY DEFERRED,
    inbound_id TEXT NOT NULL REFERENCES inbound(id) DEFERRABLE INITIALLY DEFERRED,
    position INTEGER NOT NULL CHECK(position >= 0),
    PRIMARY KEY(list_id, inbound_id),
    UNIQUE(list_id, position)
) STRICT;

CREATE INDEX IF NOT EXISTS inbound_list_item_inbound ON inbound_list_item(inbound_id);

CREATE VIEW IF NOT EXISTS v_inbound AS
SELECT i.*, n.node_id, n.xui_inbound_id, n.xui_fallback_client_email,
       e.static_uri_ciphertext, e.feed_id, e.selector_kind, e.selector,
       coalesce(n.display_order, e.display_order) AS display_order
FROM inbound i
LEFT JOIN node_inbound n ON n.id = i.id
LEFT JOIN external_inbound e ON e.id = i.id;

CREATE TABLE service_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    key_fingerprint BLOB NOT NULL,
    public_token_salt BLOB,
    telegram_token_ciphertext BLOB,
    backup_token_fingerprint BLOB
);
CREATE TABLE config_revision (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    description TEXT NOT NULL,
    snapshot_format INTEGER NOT NULL,
    snapshot_ciphertext BLOB NOT NULL,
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
    uri_ciphertext BLOB NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (feed_id, source_fingerprint, position),
    FOREIGN KEY (feed_id, source_fingerprint)
        REFERENCES subscription_feed_cache (feed_id, source_fingerprint) ON DELETE CASCADE
) WITHOUT ROWID;

PRAGMA user_version=1;
