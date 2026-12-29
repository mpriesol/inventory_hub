-- Physical cartons are supplier-scoped. No product identifiers or quantities are copied.
CREATE TABLE IF NOT EXISTS supplier_packs (
    id BIGSERIAL PRIMARY KEY,
    supplier_id BIGINT NOT NULL REFERENCES suppliers(id),
    product_id BIGINT NOT NULL REFERENCES products(id),
    box_gtin TEXT,
    box_key VARCHAR(14),
    box_code VARCHAR(100),
    piece_gtin TEXT NOT NULL,
    pieces INTEGER NOT NULL CHECK (pieces BETWEEN 2 AND 999999),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by TEXT NOT NULL,
    disabled_at TIMESTAMPTZ,
    disabled_by TEXT,
    CHECK (box_gtin IS NOT NULL OR NULLIF(btrim(box_code), '') IS NOT NULL),
    CHECK (piece_gtin ~ '^([0-9]{8}|[0-9]{12,13})$'),
    CHECK ((box_gtin IS NULL AND box_key IS NULL) OR
           (box_gtin IS NOT NULL AND box_key IS NOT NULL AND box_gtin ~ '^([0-9]{8}|[0-9]{12,14})$'
            AND box_key = lpad(box_gtin,14,'0') AND box_key <> lpad(piece_gtin,14,'0')))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_supplier_packs_box ON supplier_packs(supplier_id,box_key)
    WHERE disabled_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_supplier_packs_code ON supplier_packs(supplier_id,box_code)
    WHERE disabled_at IS NULL;
CREATE INDEX IF NOT EXISTS ix_supplier_packs_card ON supplier_packs(product_id);

-- Added after 047's initial sweep of product foreign keys.
CREATE OR REPLACE TRIGGER trg_retired_reference_product_id
    BEFORE INSERT OR UPDATE OR DELETE ON supplier_packs
    FOR EACH ROW EXECUTE FUNCTION hub_retired_reference_guard('product_id');
