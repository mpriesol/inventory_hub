"""H3 exercise. Use the normal count events but never allow inventory posting."""
from uuid import UUID, uuid4, uuid5

from pydantic import Field
from sqlalchemy import text

from inventory_hub.services import stocktake_batches, stocktakes
from inventory_hub.services.stocktake_common import Command, fail, one


class Practice(Command):
    warehouse_id: int = Field(gt=0, strict=True)
    product_id: int = Field(gt=0, strict=True)


# Fictional descriptions only. The first find uses the selected card's name.
_EXAMPLES = (
    (None, None, None),
    ('Cyklistická prilba', None, 'modrá'),
    ('Dres s krátkym rukávom', 'M', 'čierny'),
    ('Dres s krátkym rukávom', 'L', 'čierny'),
    ('Cyklistická bunda', 'S', 'žltá'),
    ('Čiapka pod prilbu', None, 'biela'),
    ('Fľaša na bicykel', '500 ml', 'zelená'),
    ('Fľaša na bicykel', '750 ml', 'zelená'),
    ('Košík na fľašu', None, 'čierny'),
    ('Sedlová taška', 'M', 'sivá'),
    ('Predné svetlo', None, 'čierne'),
    ('Zadné svetlo', None, 'červené'),
)


def _first_scan(identifier: UUID) -> UUID:
    return uuid5(identifier, 'practice-first-scan')


async def create_practice(db, body: Practice, actor: str):
    identifier = body.request_id
    start = stocktakes.Create(request_id=identifier, warehouse_id=body.warehouse_id,
        scope={'kind': 'items', 'product_ids': [body.product_id], 'report_only': True})
    # Header, marker and generated events must become visible together. The
    # ordinary creation path checks mode, actor, warehouse and scope on replay.
    async with db.begin_nested():
        existing = await one(db, 'SELECT practice FROM stocktakes WHERE id=:id', id=identifier)
        if existing and not existing['practice']:
            fail('batch_practice')
        if not existing and not await db.scalar(text("""
            SELECT p.id FROM products p JOIN stocktake_catalog_cards c ON c.product_id=p.id
             WHERE p.id=:pid AND p.is_active AND p.item_type='stock' AND p.stock_unit='pcs'
             FOR SHARE OF p
        """), {'pid': body.product_id}):
            fail('batch_practice')
        session = await stocktakes.create(db, start, actor, practice=True)
        if session['revision']:
            return session

        for index, (name, size, colour) in enumerate(_EXAMPLES):
            if index in (0, 6):
                section = stocktakes.CreateSection(action='create_section', request_id=uuid4(),
                    name='Skúška - Predajňa' if index == 0 else 'Skúška - Sklad')
                await stocktakes.apply(db, identifier, section, actor)
            scan = stocktakes.Scan(action='scan', code=None, section_id=section.request_id,
                request_id=_first_scan(identifier) if index == 0 else uuid4())
            await stocktakes.apply(db, identifier, scan, actor)
            description = stocktakes.DescribeFind(action='describe_find', request_id=uuid4(),
                scan_id=scan.request_id, name=name or session['lines'][0]['name'][:160],
                size_label=size, colour=colour, quantity=5 if index == 0 else 1, unit='pcs',
                note='Skúšobný nález bez kódu. Zodpovedá vybranej karte.' if index == 0
                     else 'Skúšobný nález bez kódu. Treba skontrolovať štítok.')
            await stocktakes.apply(db, identifier, description, actor)
            if index == 5:
                await stocktakes.apply(db, identifier, stocktakes.CloseSection(
                    action='close_section', request_id=uuid4(), section_id=section.request_id), actor)
        return await stocktakes.detail(db, identifier)


async def sample_file(db, identifier: UUID, batch_id: UUID):
    # Anchor the answer to the original scan, never the first row of each
    # download. Later edits, re-exports and the two-item remainder keep IDs.
    sample = await one(db, """
        SELECT e.event_no AS find_no, l.sku
          FROM stocktakes s JOIN stocktake_events e ON e.stocktake_id=s.id AND e.request_id=:scan
          JOIN stocktake_lines l ON l.stocktake_id=s.id AND l.line_key='p:'||(s.scope->'product_ids'->>0)
         WHERE s.id=:id AND s.practice AND s.scope->>'kind'='items'
           AND s.scope->>'report_only'='true' AND l.unit='pcs'
    """, id=identifier, scan=_first_scan(identifier))
    if not sample or not sample['sku']:
        fail('batch_practice')
    document = await stocktake_batches.batch_file(db, identifier, batch_id)
    for answer in document['results']:
        if answer['find_no'] == sample['find_no']:
            answer['sku'] = sample['sku']
        else:
            answer['question'] = 'Aký model alebo označenie variantu vidíte na štítku?'
    return document
