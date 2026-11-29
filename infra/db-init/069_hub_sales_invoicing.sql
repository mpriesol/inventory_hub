CREATE TABLE IF NOT EXISTS hub_sales_billing_profiles (
    shop_id BIGINT PRIMARY KEY REFERENCES shops(id) ON DELETE RESTRICT,
    revision INTEGER NOT NULL CHECK (revision > 0),
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    starts_on DATE NOT NULL,
    issuer JSONB NOT NULL,
    series VARCHAR(12) NOT NULL,
    first_serial INTEGER NOT NULL CHECK (first_serial BETWEEN 1 AND 999999),
    updated_at TIMESTAMPTZ NOT NULL,
    updated_by VARCHAR(100) NOT NULL
);

CREATE TABLE IF NOT EXISTS hub_sales_invoice_series (
    issuer_vat_id VARCHAR(20) NOT NULL,
    series VARCHAR(12) NOT NULL,
    fiscal_year INTEGER NOT NULL,
    last_serial INTEGER NOT NULL CHECK (last_serial BETWEEN 1 AND 999999),
    PRIMARY KEY (issuer_vat_id, series, fiscal_year)
);

CREATE TABLE IF NOT EXISTS hub_sales_issued_documents (
    request_id UUID PRIMARY KEY,
    shop_id BIGINT NOT NULL REFERENCES shops(id) ON DELETE RESTRICT,
    invoice_id INTEGER NOT NULL UNIQUE REFERENCES uploaded_invoices(id) ON DELETE RESTRICT,
    order_number VARCHAR(20) NOT NULL,
    issuer_vat_id VARCHAR(20) NOT NULL,
    document_number VARCHAR(100) NOT NULL,
    correction_of UUID UNIQUE REFERENCES hub_sales_issued_documents(request_id) ON DELETE RESTRICT,
    request_hash VARCHAR(64) NOT NULL,
    issued_by VARCHAR(100) NOT NULL,
    issued_at TIMESTAMPTZ NOT NULL,
    UNIQUE (issuer_vat_id, document_number)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_hub_sales_invoice_order
    ON hub_sales_issued_documents (shop_id, order_number) WHERE correction_of IS NULL;

CREATE OR REPLACE FUNCTION hub_issued_document_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'hub_issued_document_immutable' USING ERRCODE='23514';
END;
$$;
CREATE OR REPLACE TRIGGER hub_issued_document_immutable
    BEFORE UPDATE OR DELETE ON hub_sales_issued_documents
    FOR EACH ROW EXECUTE FUNCTION hub_issued_document_immutable();

CREATE OR REPLACE FUNCTION hub_preserve_issued_archive() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE identifier BIGINT;
BEGIN
    IF TG_TABLE_NAME = 'uploaded_invoices' THEN
        identifier := OLD.id;
        IF TG_OP = 'UPDATE' AND (to_jsonb(OLD) - ARRAY['payment_revision','payment_needs_review','notes',
          'updated_at','archived_at','archived_by','archive_reason','processing_status','processing_revision'])
            IS NOT DISTINCT FROM (to_jsonb(NEW) - ARRAY['payment_revision','payment_needs_review','notes',
          'updated_at','archived_at','archived_by','archive_reason','processing_status','processing_revision']) THEN
            RETURN NEW;
        END IF;
    ELSE
        identifier := CASE WHEN TG_OP = 'INSERT' THEN NEW.invoice_id ELSE OLD.invoice_id END;
    END IF;
    IF EXISTS (SELECT 1 FROM hub_sales_issued_documents WHERE invoice_id=identifier) THEN
        RAISE EXCEPTION 'hub_issued_document_immutable' USING ERRCODE='23514';
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END;
$$;
CREATE OR REPLACE TRIGGER hub_preserve_issued_archive BEFORE UPDATE OR DELETE ON uploaded_invoices
    FOR EACH ROW EXECUTE FUNCTION hub_preserve_issued_archive();
CREATE OR REPLACE TRIGGER hub_preserve_issued_archive BEFORE INSERT OR UPDATE OR DELETE ON uploaded_invoice_lines
    FOR EACH ROW EXECUTE FUNCTION hub_preserve_issued_archive();
CREATE OR REPLACE TRIGGER hub_preserve_issued_archive BEFORE INSERT OR UPDATE OR DELETE ON invoice_files
    FOR EACH ROW EXECUTE FUNCTION hub_preserve_issued_archive();
