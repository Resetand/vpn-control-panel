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
