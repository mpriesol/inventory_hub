ALTER TABLE stocktake_lines ADD COLUMN IF NOT EXISTS family_name text;
ALTER TABLE stocktake_lines ADD COLUMN IF NOT EXISTS family_code text;
ALTER TABLE stocktake_lines ADD COLUMN IF NOT EXISTS expected_reference text;
UPDATE stocktake_lines l SET family_name=g.name,family_code=g.code
FROM product_groups g WHERE l.family_key='g:'||g.id AND l.family_name IS NULL;

ALTER TABLE stocktake_events ADD COLUMN IF NOT EXISTS event_no bigint;
ALTER TABLE stocktake_events ADD COLUMN IF NOT EXISTS before_count numeric(12,3);
ALTER TABLE stocktake_events ADD COLUMN IF NOT EXISTS after_count numeric(12,3);
-- Old scans and absolute edits are enough to replay the original quantity after each event.
WITH ordered AS (
    SELECT e.*,row_number() OVER (PARTITION BY stocktake_id ORDER BY created_at, request_id) AS n
    FROM stocktake_events e WHERE EXISTS (
        SELECT 1 FROM stocktake_events legacy WHERE legacy.stocktake_id=e.stocktake_id AND legacy.event_no IS NULL)
), segments AS (
    SELECT o.*,count(*) FILTER (WHERE payload->>'action'='edit') OVER
        (PARTITION BY stocktake_id,line_key ORDER BY n) AS segment FROM ordered o
), quantities AS (
    SELECT s.*,CASE WHEN line_key IS NOT NULL THEN
        coalesce(max((payload->>'quantity')::numeric) FILTER (WHERE payload->>'action'='edit') OVER (PARTITION BY stocktake_id,line_key,segment),0)
        + count(*) FILTER (WHERE payload->>'action'='scan') OVER (PARTITION BY stocktake_id,line_key,segment ORDER BY n)
    END AS after FROM segments s
), changes AS (
    SELECT q.*,lag(after) OVER (PARTITION BY stocktake_id,line_key ORDER BY n) AS before FROM quantities q
)
UPDATE stocktake_events e SET event_no=c.n,before_count=c.before,after_count=c.after
FROM changes c WHERE e.stocktake_id=c.stocktake_id AND e.request_id=c.request_id AND e.event_no IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ix_stocktake_event_order ON stocktake_events(stocktake_id,event_no);

ALTER TABLE stocktakes ADD COLUMN IF NOT EXISTS second_approval_required boolean NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS stocktake_acceptances (
    id uuid PRIMARY KEY,
    stocktake_id uuid NOT NULL REFERENCES stocktakes(id),
    prepared_by text NOT NULL,
    prepared_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    expires_at timestamptz NOT NULL,
    include_unseen boolean NOT NULL,
    require_second boolean NOT NULL DEFAULT false,
    preview_hash text NOT NULL,
    plan jsonb NOT NULL,
    accepted_by text, accepted_at timestamptz, result jsonb
);
CREATE INDEX IF NOT EXISTS ix_stocktake_review ON stocktake_acceptances(stocktake_id,prepared_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS ix_stocktake_accepted ON stocktake_acceptances(stocktake_id) WHERE accepted_at IS NOT NULL;
