PRAGMA journal_mode = WAL;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS events (
    session_id TEXT NOT NULL
        CHECK (length(session_id) BETWEEN 1 AND 128),
    session_name TEXT NOT NULL
        CHECK (length(session_name) BETWEEN 1 AND 100),
    seq INTEGER NOT NULL
        CHECK (seq >= 0),
    step TEXT NOT NULL
        CHECK (length(step) BETWEEN 1 AND 100),
    source_file TEXT
        CHECK (source_file IS NULL OR length(source_file) <= 500),
    payload_json TEXT NOT NULL,
    content_hash TEXT NOT NULL
        CHECK (length(content_hash) = 64),
    created_at_utc TEXT NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (session_id, seq)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_events_created_at
    ON events (created_at_utc DESC);
