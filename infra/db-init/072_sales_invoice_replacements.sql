ALTER TABLE hub_sales_issued_documents
    ADD COLUMN IF NOT EXISTS is_replacement boolean NOT NULL DEFAULT false
        CHECK (NOT is_replacement OR correction_of IS NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS uq_hub_sales_replaced_once
    ON hub_sales_issued_documents(correction_of) WHERE is_replacement;
