-- Native read-only exports, independent of the xTrek Upgates order channel.
CREATE TABLE IF NOT EXISTS atomer_order_export_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    revision INTEGER NOT NULL DEFAULT 0,
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    next_run_at TIMESTAMPTZ,
    checkpoint_at TIMESTAMPTZ,
    coverage_start DATE,
    paused_reason VARCHAR(100),
    actor VARCHAR(100) NOT NULL
);

CREATE TABLE IF NOT EXISTS atomer_order_export_runs (
    id UUID PRIMARY KEY,
    trigger VARCHAR(20) NOT NULL CHECK (trigger IN ('daily','manual','before_import','after_import')),
    "window" VARCHAR(20) NOT NULL CHECK ("window" IN ('today','since_checkpoint')),
    -- Keep the lineage when a superseded availability preview is pruned.
    receipt_run_id VARCHAR(36),
    actor VARCHAR(100) NOT NULL,
    automatic BOOLEAN NOT NULL,
    status VARCHAR(16) NOT NULL CHECK (status IN ('queued','fetching','completed','failed')),
    date_from DATE NOT NULL,
    date_to DATE NOT NULL CHECK (date_to >= date_from),
    created_at TIMESTAMPTZ NOT NULL,
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    error VARCHAR(100),
    order_count INTEGER CHECK (order_count >= 0),
    source_sha256 VARCHAR(64) CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    expires_at TIMESTAMPTZ,
    CHECK (trigger IN ('before_import','after_import') OR receipt_run_id IS NULL),
    CHECK (status != 'completed' OR (completed_at IS NOT NULL AND order_count IS NOT NULL)),
    CHECK (status != 'failed' OR (completed_at IS NOT NULL AND error IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS ix_atomer_order_export_queue ON atomer_order_export_runs (created_at,id)
    WHERE status IN ('queued','fetching');
CREATE INDEX IF NOT EXISTS ix_atomer_order_export_recent ON atomer_order_export_runs (created_at DESC,id DESC);
CREATE INDEX IF NOT EXISTS ix_atomer_order_export_receipt ON atomer_order_export_runs (receipt_run_id,created_at DESC,id DESC)
    WHERE receipt_run_id IS NOT NULL;

-- Delete the private original at expiration independently of the immutable non-PII metadata.
CREATE TABLE IF NOT EXISTS atomer_order_export_files (
    run_id UUID PRIMARY KEY REFERENCES atomer_order_export_runs(id) ON DELETE RESTRICT,
    expires_at TIMESTAMPTZ NOT NULL,
    content BYTEA NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_atomer_order_export_files_expiry ON atomer_order_export_files (expires_at);

CREATE OR REPLACE FUNCTION atomer_order_export_immutable() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Finalized order exports are immutable';
END;
$$ LANGUAGE plpgsql;
CREATE OR REPLACE TRIGGER atomer_order_export_run_final
    BEFORE UPDATE OR DELETE ON atomer_order_export_runs FOR EACH ROW
    WHEN (OLD.status IN ('completed','failed')) EXECUTE FUNCTION atomer_order_export_immutable();
CREATE OR REPLACE TRIGGER atomer_order_export_file_original
    BEFORE UPDATE ON atomer_order_export_files FOR EACH ROW EXECUTE FUNCTION atomer_order_export_immutable();
