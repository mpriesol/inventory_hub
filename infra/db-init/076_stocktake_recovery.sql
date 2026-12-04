-- An inventory backup is evidence. Deployment alone neither posts nor restores stock.
ALTER TABLE stocktake_acceptances ADD COLUMN IF NOT EXISTS first_approved_by text;
ALTER TABLE stocktake_acceptances ADD COLUMN IF NOT EXISTS first_approved_at timestamptz;
ALTER TABLE stocktake_acceptances ADD COLUMN IF NOT EXISTS invalidated_at timestamptz;
ALTER TABLE stocktakes ADD COLUMN IF NOT EXISTS report_saved_at timestamptz;
ALTER TABLE stocktakes ADD COLUMN IF NOT EXISTS report_saved_by text;

CREATE TABLE IF NOT EXISTS stocktake_pending_finds (
    stocktake_id uuid NOT NULL REFERENCES stocktakes(id),
    scan_id uuid NOT NULL,
    actor text NOT NULL,
    line_key text NOT NULL,
    resolved_by text,
    resolved_at timestamptz,
    PRIMARY KEY (stocktake_id,scan_id),
    FOREIGN KEY (stocktake_id,line_key) REFERENCES stocktake_lines(stocktake_id,line_key)
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_stocktake_pending_actor
    ON stocktake_pending_finds(stocktake_id,actor) WHERE resolved_at IS NULL;

CREATE TABLE IF NOT EXISTS stocktake_backups (
    stocktake_id uuid PRIMARY KEY REFERENCES stocktakes(id),
    acceptance_id uuid NOT NULL UNIQUE REFERENCES stocktake_acceptances(id),
    captured_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    baseline jsonb NOT NULL,
    effects jsonb NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS stocktake_restores (
    id uuid PRIMARY KEY,
    stocktake_id uuid NOT NULL REFERENCES stocktake_backups(stocktake_id),
    prepared_by text NOT NULL,
    prepared_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    preview_hash text NOT NULL,
    plan jsonb NOT NULL,
    approved_by text, approved_at timestamptz, result jsonb
);
CREATE INDEX IF NOT EXISTS ix_stocktake_restore_latest ON stocktake_restores(stocktake_id,prepared_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS ix_stocktake_restored ON stocktake_restores(stocktake_id) WHERE approved_at IS NOT NULL;
