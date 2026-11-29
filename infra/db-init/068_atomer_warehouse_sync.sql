CREATE TABLE IF NOT EXISTS atomer_warehouse_sync (
    supplier_id BIGINT PRIMARY KEY REFERENCES atomer_inventory_profiles(supplier_id),
    warehouse_id BIGINT NOT NULL REFERENCES warehouses(id),
    remote_warehouse_id BIGINT NOT NULL CHECK (remote_warehouse_id > 0),
    inventory_revision INTEGER NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    scope JSONB NOT NULL DEFAULT '{}',
    omitted JSONB NOT NULL DEFAULT '{}',
    remote_cursor BIGINT NOT NULL CHECK (remote_cursor >= 0),
    prepared_at TIMESTAMPTZ,
    next_check_at TIMESTAMPTZ,
    last_checked_at TIMESTAMPTZ,
    last_error VARCHAR(100),
    actor VARCHAR(100) NOT NULL,
    CHECK (NOT enabled OR (prepared_at IS NOT NULL AND next_check_at IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS atomer_warehouse_events (
    remote_warehouse_id BIGINT NOT NULL,
    direction VARCHAR(12) NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    source_id BIGINT NOT NULL CHECK (source_id > 0),
    supplier_id BIGINT NOT NULL REFERENCES atomer_warehouse_sync(supplier_id),
    sync_revision INTEGER NOT NULL CHECK (sync_revision > 0),
    product_id BIGINT REFERENCES products(id),
    payload JSONB NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    marker VARCHAR(60) UNIQUE,
    document_id BIGINT,
    movement_id BIGINT REFERENCES stock_movements(id),
    status VARCHAR(12) NOT NULL CHECK (status IN ('queued', 'sending', 'uncertain', 'applied', 'blocked')),
    reason VARCHAR(100),
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (remote_warehouse_id, direction, source_id)
);
CREATE INDEX IF NOT EXISTS ix_atomer_warehouse_event_queue
    ON atomer_warehouse_events (supplier_id, remote_warehouse_id, direction, status, source_id);

DO $$ BEGIN
    IF to_regprocedure('hub_retired_reference_guard()') IS NOT NULL THEN
        CREATE OR REPLACE TRIGGER trg_retired_reference_product_id
            BEFORE INSERT OR UPDATE OR DELETE ON atomer_warehouse_events
            FOR EACH ROW EXECUTE FUNCTION hub_retired_reference_guard('product_id');
    END IF;
END $$;
