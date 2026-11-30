CREATE TABLE admin_credential (
    id INTEGER PRIMARY KEY,
    fingerprint TEXT NOT NULL
);

CREATE TABLE admin_session (
    token_digest TEXT PRIMARY KEY,
    created_at INTEGER NOT NULL,
    last_activity_at INTEGER NOT NULL
);
