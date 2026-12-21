-- Non-posting evidence. Only final documents live in uploaded_invoices.
CREATE TABLE IF NOT EXISTS invoice_related_files (
    id BIGSERIAL PRIMARY KEY,
    supplier_id BIGINT REFERENCES suppliers(id),
    invoice_id BIGINT REFERENCES uploaded_invoices(id),
    kind TEXT NOT NULL CHECK (kind IN ('proforma', 'delivery', 'packing', 'attachment', 'pdf', 'isdoc')),
    reference_number VARCHAR(100),
    filename TEXT NOT NULL,
    file_path TEXT NOT NULL,
    sha256 CHAR(64) NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by TEXT NOT NULL,
    linked_at TIMESTAMPTZ,
    linked_by TEXT,
    CHECK (supplier_id IS NOT NULL OR invoice_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS ix_invoice_related_files_invoice ON invoice_related_files(invoice_id);
