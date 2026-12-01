-- Preserve the identity and lookup codes used by each warehouse count.
ALTER TABLE stocktakes ADD COLUMN IF NOT EXISTS scope jsonb NOT NULL DEFAULT '{"kind":"full"}';
ALTER TABLE stocktake_lines ADD COLUMN IF NOT EXISTS family_key text;
ALTER TABLE stocktake_lines ADD COLUMN IF NOT EXISTS search_codes text[] NOT NULL DEFAULT '{}';

CREATE INDEX IF NOT EXISTS ix_stocktake_shop_codes ON shop_products(product_id)
    WHERE retired_at IS NULL AND external_code IS NOT NULL;

CREATE OR REPLACE VIEW stocktake_catalog_cards AS
SELECT p.id AS product_id, p.sku, p.name, p.is_active, p.stock_unit AS unit,
       coalesce(nullif(btrim(p.brand),''),nullif(btrim(g.brand),'')) AS brand,
       coalesce(nullif(btrim(p.category),''),nullif(btrim(g.category),'')) AS category,
       coalesce('g:'||p.group_id,'p:'||p.id) AS family_key,
       codes.ean, array_remove(codes.identifiers || ARRAY[g.code,g.name] || ARRAY(
           SELECT sp.external_code FROM shop_products sp WHERE sp.product_id=p.id
             AND sp.retired_at IS NULL AND sp.external_code IS NOT NULL
       ), NULL) AS search_codes
FROM products p LEFT JOIN product_groups g ON g.id=p.group_id
LEFT JOIN LATERAL (
    SELECT (array_agg(i.value ORDER BY i.is_primary DESC,i.id)
              FILTER (WHERE i.identifier_type IN ('ean','upc')))[1] AS ean,
           coalesce(array_agg(DISTINCT i.value), ARRAY[]::text[]) AS identifiers
    FROM (
        SELECT p.id AS id UNION ALL SELECT a.retired_product_id FROM product_canonical_aliases a
        WHERE a.canonical_product_id=p.id
    ) owner JOIN product_identifiers i ON i.product_id=owner.id
) codes ON true
WHERE p.item_type='stock' AND NOT EXISTS (
    SELECT 1 FROM product_canonical_aliases a WHERE a.retired_product_id=p.id
);

-- Earlier counts already have immutable quantities. Fill missing lookup metadata once.
UPDATE stocktake_lines l SET family_key=c.family_key, search_codes=c.search_codes,
    ean=coalesce(l.ean,c.ean)
FROM stocktake_catalog_cards c WHERE l.family_key IS NULL AND l.product_id=c.product_id;

CREATE INDEX IF NOT EXISTS ix_stocktake_last_scan ON stocktake_events(stocktake_id,created_at DESC)
    WHERE payload->>'action'='scan';
