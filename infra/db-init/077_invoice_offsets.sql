-- Link both immutable ledger entries of an explicitly confirmed invoice offset.
ALTER TABLE invoice_payments ADD COLUMN IF NOT EXISTS offset_key uuid;
ALTER TABLE invoice_payments ADD COLUMN IF NOT EXISTS offset_invoice_id bigint REFERENCES uploaded_invoices(id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_invoice_offset_leg ON invoice_payments(offset_key,invoice_id)
    WHERE offset_key IS NOT NULL;
