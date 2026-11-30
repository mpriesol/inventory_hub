CREATE TABLE IF NOT EXISTS xtrek_delivery_settings (
    id integer PRIMARY KEY CHECK(id=1), daily boolean NOT NULL DEFAULT false,
    revision integer NOT NULL DEFAULT 0, actor text, changed_at timestamptz NOT NULL DEFAULT now(), last_run text, last_error text
);
CREATE TABLE IF NOT EXISTS xtrek_deliveries (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id varchar(36) REFERENCES atomer_availability_runs(id) ON DELETE RESTRICT,
    invoice_id bigint REFERENCES uploaded_invoices(id) ON DELETE RESTRICT,
    target text NOT NULL, payload jsonb NOT NULL, actor text NOT NULL,
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','sending','verify','verified','review','closed')),
    checked_at timestamptz, reviewed_at timestamptz, reviewed_by text,
    error text, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((run_id IS NULL) <> (invoice_id IS NULL)),
    UNIQUE(run_id,target), UNIQUE(invoice_id)
);
CREATE INDEX IF NOT EXISTS ix_xtrek_delivery_work ON xtrek_deliveries(status,id) WHERE status IN ('queued','sending','verify');
