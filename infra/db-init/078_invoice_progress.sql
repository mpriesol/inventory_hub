-- Private working names only. No changes to supplier configuration or commercial records.
CREATE TABLE IF NOT EXISTS invoice_progress_names (
    id BIGSERIAL PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('goods', 'service')),
    name_key TEXT NOT NULL,
    name VARCHAR(150) NOT NULL,
    aliases TEXT[] NOT NULL DEFAULT '{}',
    supplier_code VARCHAR(50),
    actor TEXT NOT NULL,
    added_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (kind, name_key),
    CHECK (kind = 'goods' OR supplier_code IS NULL)
);
CREATE UNIQUE INDEX IF NOT EXISTS invoice_progress_one_name ON invoice_progress_names (supplier_code)
    WHERE supplier_code IS NOT NULL;

-- Only an explicitly confirmed supplier statement changes the reference list.
CREATE TABLE IF NOT EXISTS invoice_progress_lists (
    id BIGSERIAL PRIMARY KEY,
    subject TEXT NOT NULL,
    year SMALLINT NOT NULL CHECK (year BETWEEN 2000 AND 2100),
    through DATE NOT NULL CHECK (EXTRACT(YEAR FROM through) = year),
    source TEXT NOT NULL CHECK (source IN ('owner','b2b','email','combined')),
    entries JSONB NOT NULL CHECK (jsonb_typeof(entries) = 'array'),
    actor TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS invoice_progress_latest ON invoice_progress_lists (year, subject, id DESC);
