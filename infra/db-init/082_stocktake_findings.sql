-- A finding is count evidence only. Keep legacy rows intact and distinguish
-- multiple physical variants even when their printed barcode is identical.
ALTER TABLE stocktake_lines ADD COLUMN IF NOT EXISTS find_no bigint CHECK (find_no > 0);
ALTER TABLE stocktake_lines ADD COLUMN IF NOT EXISTS find_kind text
    CHECK (find_kind IN ('unknown','no_code','ambiguous'));
ALTER TABLE stocktake_lines ADD COLUMN IF NOT EXISTS mpn text;
CREATE UNIQUE INDEX IF NOT EXISTS ix_stocktake_find_no ON stocktake_lines(stocktake_id, find_no)
    WHERE find_no IS NOT NULL;
