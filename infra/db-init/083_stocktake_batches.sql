-- Count evidence only. A resolved finding points to its receiving count line.
ALTER TABLE stocktakes ADD COLUMN IF NOT EXISTS practice boolean NOT NULL DEFAULT false;
ALTER TABLE stocktake_lines ADD COLUMN IF NOT EXISTS resolved_key text;

CREATE TABLE IF NOT EXISTS stocktake_find_batches (
    stocktake_id uuid NOT NULL REFERENCES stocktakes(id),
    id uuid NOT NULL,
    seq bigint NOT NULL CHECK (seq > 0),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    items jsonb NOT NULL CHECK (jsonb_typeof(items) = 'array' AND jsonb_array_length(items) BETWEEN 1 AND 10),
    PRIMARY KEY (stocktake_id, id),
    UNIQUE (stocktake_id, seq)
);

CREATE TABLE IF NOT EXISTS stocktake_find_results (
    stocktake_id uuid NOT NULL,
    batch_id uuid NOT NULL,
    file_hash text NOT NULL,
    items jsonb NOT NULL CHECK (jsonb_typeof(items) = 'array' AND jsonb_array_length(items) BETWEEN 1 AND 10),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (stocktake_id, batch_id),
    FOREIGN KEY (stocktake_id, batch_id) REFERENCES stocktake_find_batches(stocktake_id, id)
);

-- A correction creates a new version of the finding and a later batch.
-- Never rewrite a downloaded snapshot or the accepted response to that file.
CREATE OR REPLACE FUNCTION stocktake_find_evidence_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'stocktake_find_evidence_immutable' USING ERRCODE='23514';
END;
$$;
CREATE OR REPLACE TRIGGER stocktake_find_batch_immutable
    BEFORE UPDATE OR DELETE ON stocktake_find_batches
    FOR EACH ROW EXECUTE FUNCTION stocktake_find_evidence_immutable();
CREATE OR REPLACE TRIGGER stocktake_find_result_immutable
    BEFORE UPDATE OR DELETE ON stocktake_find_results
    FOR EACH ROW EXECUTE FUNCTION stocktake_find_evidence_immutable();
