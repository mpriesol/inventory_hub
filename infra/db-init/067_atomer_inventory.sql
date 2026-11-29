CREATE TABLE IF NOT EXISTS atomer_inventory_profiles (
    supplier_id BIGINT PRIMARY KEY REFERENCES suppliers(id),
    warehouse_id BIGINT NOT NULL REFERENCES warehouses(id),
    source_warehouse VARCHAR(255) NOT NULL,
    brand VARCHAR(100),
    enabled BOOLEAN NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    changed_at TIMESTAMPTZ NOT NULL,
    actor VARCHAR(100) NOT NULL
);

CREATE TABLE IF NOT EXISTS atomer_inventory_runs (
    id UUID PRIMARY KEY,
    supplier_id BIGINT NOT NULL REFERENCES suppliers(id),
    warehouse_id BIGINT NOT NULL REFERENCES warehouses(id),
    source_at TIMESTAMPTZ NOT NULL,
    source_sha256 VARCHAR(64) NOT NULL,
    profile_revision INTEGER NOT NULL,
    document JSONB NOT NULL,
    preview_hash VARCHAR(64) NOT NULL,
    results JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL,
    actor VARCHAR(100) NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_atomer_inventory_runs_recent
    ON atomer_inventory_runs (supplier_id, created_at DESC);
