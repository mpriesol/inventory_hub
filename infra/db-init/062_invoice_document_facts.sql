-- Optional facts printed on an external document, shared by all supplier adapters.
ALTER TABLE uploaded_invoices ADD COLUMN IF NOT EXISTS document_facts JSONB NOT NULL DEFAULT '{}'
    CHECK (jsonb_typeof(document_facts) = 'object');
ALTER TABLE uploaded_invoice_lines ADD COLUMN IF NOT EXISTS unit_price_before_discount NUMERIC(12,4);
COMMENT ON COLUMN uploaded_invoices.document_facts IS
    'Printed source details including parties, terms, taxes and original invoice references. Not settlement or stock evidence.';
COMMENT ON COLUMN uploaded_invoice_lines.unit_price_before_discount IS
    'Printed source unit price before line discounts, in the same tax basis as unit_price.';

ALTER TABLE invoice_files ADD COLUMN IF NOT EXISTS parsed_document JSONB
    CHECK (jsonb_typeof(parsed_document) = 'object');
