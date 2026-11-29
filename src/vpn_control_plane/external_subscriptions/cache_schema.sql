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
