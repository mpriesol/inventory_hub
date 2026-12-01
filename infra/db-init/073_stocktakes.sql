-- A count is evidence only. These tables never write stock balances or movements.
CREATE TABLE IF NOT EXISTS stocktakes (
    id uuid PRIMARY KEY,
    warehouse_id bigint NOT NULL REFERENCES warehouses(id),
    started_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    started_by text NOT NULL,
    closed_at timestamptz,
    closed_by text,
    revision bigint NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_stocktakes_history ON stocktakes (started_at DESC);
CREATE TABLE IF NOT EXISTS stocktake_lines (
    stocktake_id uuid NOT NULL REFERENCES stocktakes(id),
    line_key text NOT NULL,
    product_id bigint,
    sku text, name text, brand text, category text, unit text NOT NULL,
    ean text, size_label text, colour text, note text,
    expected numeric(12,3), counted numeric(12,3),
    opening_movement bigint,
    movement_changed boolean NOT NULL DEFAULT false,
    version bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (stocktake_id, line_key),
    CHECK (counted IS NULL OR counted >= 0)
);
CREATE TABLE IF NOT EXISTS stocktake_events (
    stocktake_id uuid NOT NULL REFERENCES stocktakes(id),
    request_id uuid NOT NULL,
    payload jsonb NOT NULL,
    actor text NOT NULL,
    line_key text,
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (stocktake_id, request_id)
);
