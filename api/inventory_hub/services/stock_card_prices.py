"""Observed shop prices and read-only FIFO costs for one stock card."""
import re
from decimal import Decimal, InvalidOperation

from sqlalchemy import select, text

from inventory_hub.db_models import Product
from inventory_hub.services import atomer_availability, fifo_cost_projection as fifo
from inventory_hub.services.canonical_products import effective_product_ids
from inventory_hub.services.product_editor import EditorError, _warehouse
from inventory_hub.services.product_identity import RemoteIdentity, load_identity_index, verified_barcodes
from inventory_hub.services.product_trace import saved_shop_options


def amount(value):
    try:
        result = Decimal(str(value).strip().replace(',', '.'))
    except (ValueError, InvalidOperation):
        return None
    return result if result.is_finite() and 0 <= result <= Decimal('999999999999') else None


def currency(value):
    return value.upper() if isinstance(value, str) and re.fullmatch(r'[A-Za-z]{3}', value) else None


def pricing(gross=None, old=None, net=None, vat=None, iso=None):
    gross, old, net, vat = map(amount, (gross, old, net, vat))
    if vat is not None and vat <= 100:
        factor = 1 + vat / 100
        if gross is None and net is not None:
            gross = net * factor
        if net is None and gross is not None:
            net = gross / factor
        if gross is not None and net is not None and abs(gross - net * factor) > Decimal('.02'):
            net = None
    return dict(gross=gross, original=old if gross is not None and old is not None and old > gross else None,
                net=net, currency=currency(iso))


def upgates_price(groups, options, action=None):
    groups = [g for g in groups or [] if isinstance(g, dict)]
    candidates = [g for g in groups if g.get('language') == 'sk']
    if not candidates and len(groups) == 1 and not groups[0].get('language'):
        candidates = groups
    if len(candidates) != 1:
        return pricing()
    g = candidates[0]
    langs = {l.get('currency') for l in options.get('languages', []) if l.get('code') == g.get('language')}
    iso = g.get('currency') or (next(iter(langs)) if len(langs) == 1 else None)
    lists = [p for p in g.get('pricelists', []) if isinstance(p, dict)]
    defaults = [p['name'] for p in options.get('pricelists', []) if p.get('default') and p.get('name')]
    public = [p for p in lists if p.get('name') in defaults or p.get('default_yn') is True]
    if not public and len(lists) == 1 and not defaults:
        public = lists
    item = public[0] if len(public) == 1 else {}
    vat = amount(g.get('vat'))
    basis = options.get('prices_with_vat')
    def to_gross(value):
        raw = amount(value)
        if raw is not None and isinstance(basis, bool):
            if basis:
                return raw
            if vat is not None and vat <= 100:
                return raw * (1 + vat / 100)
        return None
    gross = amount(item.get('price_with_vat', g.get('price_with_vat')))
    net = amount(item.get('price_without_vat', g.get('price_without_vat')))
    original = to_gross(item.get('price_original'))
    gross = amount(item.get('price_with_vat', g.get('price_with_vat')))
    net = amount(item.get('price_without_vat', g.get('price_without_vat')))
    discount = amount(item.get('product_discount_real'))
    regular = None
    if original is not None and discount is not None and discount <= 100:
        regular = original * (100 - discount) / 100
    sale = to_gross(item.get('price_sale'))
    active_sale = action is True and sale is not None and sale > 0
    if gross is None and net is None:
        if active_sale:
            gross = sale
        elif action is False or sale is None or sale == 0:
            gross = regular
    # Upgates price_common can be another retailer's comparison price.
    # The price before a special offer can already include regular discounts.
    previous = regular if active_sale and regular is not None else original
    return dict(pricing(gross, previous, net, vat, iso), list_gross=original)


def cost_view(rows):
    empty = dict(next_cost=None, average_cost=None)
    if not rows or not rows[0][6]:
        return empty
    product, warehouse, balance, state = rows[0][:4]
    if not balance or balance.qty_available <= 0:
        return empty
    layers = [r[4] for r in rows if r[4] is not None]
    roots = {r[5].id: r[5] for r in rows if r[5] is not None}
    try:
        evidence = fifo.project_product(product, warehouse, balance, state, layers, roots)
    except fifo.FifoCostProjectionError:
        return empty
    usable = [l for l in layers if l.stock_status == 'available' and l.quantity_remaining > 0]
    # Reservations have no layer assignment. Each unreserved unit represents the
    # same mix of unquarantined confirmed layers until an actual FIFO issue.
    average = None
    if all(l.cost_status == 'known' and l.unit_cost is not None and l.root_cost_layer_id in roots and
           roots[l.root_cost_layer_id].unit_cost == l.unit_cost and roots[l.root_cost_layer_id].cost_status == 'known' for l in usable):
        average = sum(l.unit_cost*l.quantity_remaining for l in usable) / sum(l.quantity_remaining for l in usable)
    return dict(next_cost=Decimal(evidence['unit_cost']), average_cost=average)


def offer(code, visible, factor, price, cost):
    net = price.pop('net')
    unit_cost = cost * factor if cost is not None and factor is not None else None
    margin = markup = None
    if net is not None and unit_cost is not None and price['currency'] == 'EUR':
        profit = net - unit_cost
        margin = profit * 100 / net if net else None
        markup = profit * 100 / unit_cost if unit_cost else None
    return dict(code=code, visible=visible, factor=factor, **price, margin=margin, markup=markup)


SHOP_ROWS = """SELECT s.code AS shop_code,sp.external_code AS code,sp.is_listed,sp.sale_to_stock_factor AS factor,
    sp.shared_stock,sp.last_pull_at,c.data->'active_yn' AS parent_visible,
    (CASE WHEN sp.is_variant THEN v.leaf ELSE c.data END)->'active_yn' AS visible,
    (CASE WHEN sp.is_variant THEN v.leaf ELSE c.data END)->'prices' AS prices,
    coalesce(v.leaf->'action_currently_yn',c.data->'action_currently_yn') AS action
    FROM shop_products sp JOIN shops s ON s.id=sp.shop_id
    LEFT JOIN shop_product_content c ON c.shop_id=sp.shop_id
      AND c.external_code=CASE WHEN sp.is_variant THEN sp.parent_code ELSE sp.external_code END
    LEFT JOIN LATERAL (SELECT jsonb_path_query_first(c.data,'$.variants[*] ? (@.code == $code)',
        jsonb_build_object('code',sp.external_code)) AS leaf) v ON sp.is_variant
    WHERE sp.product_id=:id AND sp.retired_at IS NULL ORDER BY s.code,sp.external_code"""


async def native_offers(db, cfg, product, mappings, next_cost):
    saved = await atomer_availability.latest_saved_source(db, atomer_availability.digest(cfg))
    result = dict(source='Atomer', observed_at=saved.source_fetched_at if saved else None, present=None, offers=[])
    if not saved:
        return result
    owners = await effective_product_ids(db, [product.id])
    identity_rows = (await db.execute(text("""SELECT identifier_type::text AS kind,value FROM product_identifiers
        WHERE product_id=ANY(:owners) AND identifier_type IN ('ean','upc','internal_sku')"""), {'owners':list(owners)})).mappings().all()
    codes = set(await db.scalars(select(Product.sku).where(Product.id.in_(owners))))
    codes.update(r['value'] for r in identity_rows if r['kind'] == 'internal_sku')
    eans = verified_barcodes(r['value'] for r in identity_rows if r['kind'] != 'internal_sku')
    candidates = (await db.execute(text("""WITH src AS MATERIALIZED (
        SELECT document->'source' AS data,document #>> '{coverage,kind}' AS coverage FROM atomer_availability_runs WHERE id=:rid)
        SELECT src.coverage,x.row,CASE WHEN x.row->>'parent_code'<>'' THEN
            jsonb_path_query_first(src.data,'$[*] ? (@.code == $p).current_visibility',
                                   jsonb_build_object('p',x.row->>'parent_code')) END AS parent_visible
        FROM src LEFT JOIN LATERAL (
          SELECT item AS row FROM jsonb_array_elements(src.data) item WHERE item->>'code'=ANY(:codes)
          OR (item->>'ean' ~ '^[0-9]{8,14}$' AND ltrim(item->>'ean','0')=ANY(:eans))
        ) x ON true"""), {'rid':saved.id,'codes':list(codes),'eans':[e.lstrip('0') for e in eans]})).mappings().all()
    rows = [r for r in candidates if r['row']]
    if not rows:
        result['present'] = False if candidates and candidates[0]['coverage'] == 'admin_complete' else None
        return result
    identities = [RemoteIdentity(0, code=r['row']['code'], barcodes=(r['row'].get('ean') or '',)) for r in rows]
    index = await load_identity_index(db, 0, identities, local=True)
    for r, ident in zip(rows, identities):
        item = r['row']
        if item.get('reasons') or index.resolve(ident).product_id != product.id:
            continue
        visible = item.get('current_visibility')
        if r['parent_visible'] is False:
            visible = False
        elif visible is True and item.get('parent_code') and r['parent_visible'] is None:
            visible = None
        raw = item.get('sale_price') or {}
        factor = next((m['factor'] for m in mappings if m['code'] == ident.code), None) if any(m['shared_stock'] for m in mappings) else Decimal(1)
        result['offers'].append(offer(ident.code,visible,factor,
            pricing(raw.get('gross'),raw.get('original'),raw.get('net'),raw.get('vat'),raw.get('currency')),next_cost))
    result['present'] = presence(result['offers'])
    return result


def presence(records):
    if any(r['visible'] is True for r in records):
        return True
    if records and all(r['visible'] is False for r in records):
        return False
    return None


async def overview(db, product_id, warehouse_code):
    product = await db.get(Product, product_id)
    if product is None:
        raise EditorError('product_editor_product_missing', 404)
    wh = await _warehouse(db, warehouse_code)
    costs = cost_view(await fifo.product_cost_rows(db, product.id, wh['id'])) if wh and product.item_type=='stock' else cost_view([])
    mappings = (await db.execute(text(SHOP_ROWS), {'id':product_id})).mappings().all()
    shops = {}
    for code in ('biketrek','xtrek'):
        rows = [r for r in mappings if r['shop_code']==code]
        if code == 'xtrek' and (cfg := atomer_availability.source_config()).get('export_url'):
            shops[code] = await native_offers(db,cfg,product,rows,costs['next_cost'])
            continue
        options = saved_shop_options(code)
        records = [offer(r['code'], False if not r['is_listed'] or r['parent_visible'] is False else r['visible'],
                         r['factor'],upgates_price(r['prices'],options,r['action']), costs['next_cost']) for r in rows]
        shops[code] = dict(source='Upgates', observed_at=max((r['last_pull_at'] for r in rows if r['last_pull_at']),default=None),
                           present=presence(records), offers=records)
    return {**costs, 'shops':shops}
