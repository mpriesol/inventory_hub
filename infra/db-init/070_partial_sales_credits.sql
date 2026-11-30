-- Each correction remains immutable. The billing profile lock serializes allocation against the original.
ALTER TABLE hub_sales_issued_documents DROP CONSTRAINT IF EXISTS hub_sales_issued_documents_correction_of_key;
CREATE INDEX IF NOT EXISTS ix_hub_sales_corrections ON hub_sales_issued_documents (correction_of)
    WHERE correction_of IS NOT NULL;
