-- NULL preserves an existing whole-shop policy. An active source link defines
-- membership independently of current supplier quantity or catalogue availability.
ALTER TABLE stock_sync_settings ADD COLUMN IF NOT EXISTS supplier_code VARCHAR(50)
    REFERENCES suppliers(code) ON DELETE RESTRICT;

CREATE OR REPLACE FUNCTION stock_sync_in_supplier_scope(scope_code VARCHAR, card_id BIGINT)
RETURNS BOOLEAN LANGUAGE sql STABLE AS $$
 SELECT scope_code IS NULL OR EXISTS (
   SELECT 1 FROM product_supply_sources link
   JOIN supplier_products offer ON offer.id = link.supplier_product_id
   JOIN suppliers supplier ON supplier.id = offer.supplier_id
   WHERE link.product_id = card_id AND link.is_active AND supplier.is_active
     AND supplier.code = scope_code
 );
$$;

CREATE OR REPLACE FUNCTION stock_sync_mark_dirty(p_product BIGINT, p_warehouse BIGINT)
RETURNS VOID LANGUAGE plpgsql AS $$
BEGIN
 INSERT INTO stock_sync_dirty (shop_id, product_id, warehouse_id)
 SELECT DISTINCT sp.shop_id, p_product, p_warehouse
 FROM shop_products sp
 JOIN stock_sync_settings ss ON ss.shop_id = sp.shop_id AND ss.warehouse_id = p_warehouse
 JOIN shops s ON s.id = sp.shop_id
 JOIN products p ON p.id = sp.product_id
 WHERE sp.product_id = p_product AND sp.is_listed AND p.item_type = 'stock'
   AND stock_sync_in_supplier_scope(ss.supplier_code, p_product)
   AND s.is_active AND s.platform = 'upgates' AND ss.enabled AND ss.authorized AND ss.protocol = 'delta_v1'
 ORDER BY sp.shop_id
 ON CONFLICT (shop_id, product_id, warehouse_id) DO UPDATE
 SET generation = stock_sync_dirty.generation + 1, changed_at = now(),
     next_attempt_at = LEAST(stock_sync_dirty.next_attempt_at, now());
END $$;
