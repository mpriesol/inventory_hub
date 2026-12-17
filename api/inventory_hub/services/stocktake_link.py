"""Reclassify one physical finding inside a locked count. Never change stock or identifiers."""
from collections.abc import Mapping
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text

from inventory_hub.services.fifo import digest
from inventory_hub.services.product_identity import IDENTITY_WRITE_LOCK, RemoteIdentity, load_identity_index
from inventory_hub.services.stocktake_common import fail, one
from inventory_hub.services.stocktakes import add_unexpected_card


async def plan_link(db, identifier: UUID, head: Mapping, line: Mapping, sku: str,
                    additional: Decimal = Decimal(0)) -> dict:
    """Preview an explicit SKU. Counts can grow concurrently between preview and import."""
    if head['closed_at']:
        fail('closed')
    if line['stocktake_id'] != identifier or line['product_id'] is not None or line['resolved_key']:
        fail('find_resolved')
    if line['expected_reference'] is not None or line['expected'] is not None:
        fail('find_reference', 422)
    if not line['counted']:
        fail('find_quantity', 422)
    if await db.scalar(text("""SELECT 1 FROM stocktake_pending_finds
        WHERE stocktake_id=:id AND line_key=:key AND resolved_at IS NULL LIMIT 1"""),
        {'id':identifier, 'key':line['line_key']}):
        fail('pending_find')

    # Match the catalog writers' lock order before any product row locks.
    await db.execute(text('SELECT pg_advisory_xact_lock_shared(:key)'), {'key':IDENTITY_WRITE_LOCK})
    # The catalog view excludes services and retired owners. Accept only the
    # current exact SKU, never an old SKU or a case-insensitive suggestion.
    card = await one(db, """SELECT c.product_id,c.sku,c.name,c.unit,c.ean,c.brand,c.family_key,
            l.product_id AS in_scope,l.sku AS frozen_sku,l.unit AS frozen_unit,l.counted
        FROM stocktake_catalog_cards c JOIN products p ON p.id=c.product_id
        LEFT JOIN stocktake_lines l ON l.stocktake_id=:id AND l.line_key='p:'||c.product_id
        WHERE c.sku=:sku AND c.is_active FOR SHARE OF p""", id=identifier, sku=sku)
    if not card:
        fail('link_card')
    if card['in_scope'] is None:
        if head['scope']['kind'] != 'full':
            fail('outside_scope', 422)
    elif card['sku'] != card['frozen_sku'] or card['unit'] != card['frozen_unit']:
        fail('link_changed')
    if card['unit'] != line['unit']:
        fail('find_unit', 422)
    # Preview includes earlier proposed links to this SKU. During application
    # those amounts already contribute to the locked destination line.
    if line['counted'] + additional + (card['counted'] or 0) >= 1_000_000_000:
        fail('find_quantity', 422)

    # A listed owner must match, even for an equivalent UPC/EAN. Where
    # several variants share a code the explicit SKU must be one of them.
    code = RemoteIdentity(0, code=sku)
    barcode = RemoteIdentity(0, barcodes=(line['ean'],) if line['ean'] else ())
    index = await load_identity_index(db, 0, [code, barcode], local=True)
    if index.resolve(code).product_id != card['product_id']:
        fail('link_card')
    owners = index.resolve(barcode).candidate_product_ids
    if owners and card['product_id'] not in owners:
        fail('link_code')
    result = {k:card[k] for k in ('product_id','sku','name','unit','ean','brand')}
    result['identity_hash'] = digest({'family':card['family_key'], 'owners':sorted(owners),
        'barcodes':sorted(index.product_barcodes.get(card['product_id'], ()))})
    return result


async def apply_link(db, identifier, head, line, card) -> None:
    """Called under the stocktake header lock. Caller owns the transaction and journal."""
    if await plan_link(db, identifier, head, line, card['sku']) != card:
        fail('link_changed')
    params = {'id':identifier, 'source':line['line_key'], 'target':f"p:{card['product_id']}"}
    # Keep the original quantities and sections as immutable evidence. Only
    # the destination contributes to the active count, report and approval.
    saved = await one(db, """UPDATE stocktake_lines SET resolved_key=:target,version=version+1
        WHERE stocktake_id=:id AND line_key=:source AND resolved_key IS NULL AND version=:version
        RETURNING counted""", **params, version=line['version'])
    if not saved:
        fail('find_resolved')
    target = await one(db, """UPDATE stocktake_lines SET counted=coalesce(counted,0)+:qty,version=version+1
        WHERE stocktake_id=:id AND line_key=:target RETURNING product_id""", **params, qty=saved['counted'])
    if not target:
        await add_unexpected_card(db, identifier, card['product_id'], card['ean'], saved['counted'])
    # A location is unchanged by identifying its contents, even if it is
    # closed. The unassigned remainder follows automatically via the total.
    await db.execute(text("""INSERT INTO stocktake_section_counts(stocktake_id,line_key,section_id,quantity)
        SELECT stocktake_id,:target,section_id,quantity FROM stocktake_section_counts
        WHERE stocktake_id=:id AND line_key=:source AND quantity>0
        ON CONFLICT (stocktake_id,line_key,section_id)
        DO UPDATE SET quantity=stocktake_section_counts.quantity+excluded.quantity"""), params)
