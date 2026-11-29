-- Only the digest of the one-purpose, read-only Northfinder feed credential persists.
CREATE TABLE IF NOT EXISTS atomer_feed_access (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    revision INTEGER NOT NULL CHECK (revision > 0),
    secret_hash VARCHAR(64) CHECK (secret_hash ~ '^[0-9a-f]{64}$'),
    actor VARCHAR(100) NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
