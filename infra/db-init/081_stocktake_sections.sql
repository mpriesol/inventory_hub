-- A section belongs to one count, not to the permanent warehouse layout.
-- The creation event UUID is also the section identifier.
CREATE TABLE IF NOT EXISTS stocktake_sections (
    stocktake_id uuid NOT NULL REFERENCES stocktakes(id),
    id uuid NOT NULL,
    name text NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 100),
    name_key text NOT NULL,
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    closed_by text,
    closed_at timestamptz,
    PRIMARY KEY (stocktake_id, id),
    UNIQUE (stocktake_id, name_key),
    CHECK ((closed_at IS NULL) = (closed_by IS NULL))
);

-- Only assigned quantities are stored here. Existing counts remain unassigned.
-- The original evidence and subsequent transfers stay in stocktake_events.
CREATE TABLE IF NOT EXISTS stocktake_section_counts (
    stocktake_id uuid NOT NULL,
    line_key text NOT NULL,
    section_id uuid NOT NULL,
    quantity numeric(12,3) NOT NULL CHECK (quantity >= 0),
    PRIMARY KEY (stocktake_id, line_key, section_id),
    FOREIGN KEY (stocktake_id, line_key) REFERENCES stocktake_lines(stocktake_id, line_key),
    FOREIGN KEY (stocktake_id, section_id) REFERENCES stocktake_sections(stocktake_id, id)
);
