-- Private preparation schedule. Each version is an atomic, append-only batch,
-- including the original actor, timer boundary and any corrected step totals.
CREATE TABLE IF NOT EXISTS preparation_revisions (
    version BIGINT PRIMARY KEY CHECK (version > 0),
    request_id UUID NOT NULL UNIQUE,
    fingerprint TEXT NOT NULL,
    actor TEXT NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL,
    events JSONB NOT NULL CHECK (jsonb_typeof(events) = 'array' AND jsonb_array_length(events) > 0)
);
