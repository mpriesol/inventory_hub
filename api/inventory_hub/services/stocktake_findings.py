"""Unresolved physical finds. All writes run under the stocktake header lock."""
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints
from sqlalchemy import text

from inventory_hub.services import stocktake_sections
from inventory_hub.services.stocktake_common import Command, ShortText, fail, one


class DescribeFind(Command):
    action: Literal['describe_find']
    scan_id: UUID
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    name: ShortText | None = None
    brand: ShortText | None = None
    size_label: ShortText | None = None
    colour: ShortText | None = None
    category: ShortText | None = None
    mpn: ShortText | None = None
    quantity: Decimal = Field(default=Decimal(1), gt=0, max_digits=12, decimal_places=3)
    unit: Literal['pcs', 'pair', 'pack', 'm'] | None = None


async def add_find(db, identifier, body, event_no, kind, existing=None):
    # The first unknown EAN can still match documented evidence. Further
    # findings, even with the same code, must not inherit another size's note.
    key = 'e:' + body.code if body.code else None
    if existing and existing['resolved_key']:
        # A previous link classified one physical finding, never this scan.
        key = existing = None
    if existing:
        merge_legacy = (not body.separate_find and kind == 'unknown'
                        and existing['unit'] == 'pcs' and not body.section_id)
        uncounted_reference = existing['expected_reference'] and not existing['counted'] and kind == 'unknown'
        if (merge_legacy or uncounted_reference) and not await db.scalar(text("""
            SELECT 1 FROM stocktake_pending_finds
            WHERE stocktake_id=:id AND line_key=:key AND resolved_at IS NULL
        """), {'id': identifier, 'key': key}):
            await db.execute(text("""UPDATE stocktake_lines SET counted=coalesce(counted,0)+1,
                find_kind=:kind,find_no=coalesce(find_no,:seq),version=version+1
                WHERE stocktake_id=:id AND line_key=:key"""),
                {'id': identifier, 'key': key, 'kind': kind, 'seq': event_no})
            return key, existing['counted']
        key = None
    key = key or 'f:' + str(body.request_id)
    await db.execute(text("""INSERT INTO stocktake_lines
        (stocktake_id,line_key,unit,ean,counted,version,find_no,find_kind)
        VALUES (:id,:key,'pcs',:ean,1,1,:seq,:kind)"""),
        {'id': identifier, 'key': key, 'ean': body.code, 'seq': event_no, 'kind': kind})
    return key, None


_PENDING = """SELECT f.scan_id,f.line_key AS key,f.actor,l.ean,l.find_no,l.find_kind,
    l.unit,e.payload->>'section_id' AS section_id,
    coalesce(l.expected_reference IS NULL AND e.before_count IS NULL AND l.find_no=e.event_no,false)
        AS can_change_unit
"""
_UNRESOLVED = """
    FROM stocktake_pending_finds f JOIN stocktake_lines l USING(stocktake_id,line_key)
    LEFT JOIN stocktake_events e ON e.stocktake_id=f.stocktake_id AND e.request_id=f.scan_id
    WHERE f.stocktake_id=:id AND f.resolved_at IS NULL AND l.resolved_key IS NULL"""


async def pending_finds(db, identifier):
    return (await db.execute(text(_PENDING + _UNRESOLVED + ' ORDER BY l.find_no NULLS FIRST,f.scan_id'),
                             {'id': identifier})).mappings().all()


async def describe_find(db, identifier, body, actor):
    find = await one(db, _PENDING + ',l.counted' + _UNRESOLVED + ' AND f.scan_id=:scan',
                     id=identifier, scan=body.scan_id)
    if not find:
        fail('find_resolved')
    unit = body.unit or find['unit']
    if unit != find['unit'] and not find['can_change_unit']:
        fail('find_unit', 422)
    if unit != 'm' and body.quantity != body.quantity.to_integral_value():
        fail('whole_units', 422)
    # The scan already contributed one unit. Do not overwrite another
    # operator's count on a legacy line, even when resuming an old dialog.
    delta = body.quantity - 1
    if find['counted'] + delta > Decimal('999999999.999'):
        fail('find_quantity', 422)
    fields = body.model_dump(include={'name', 'brand', 'size_label', 'colour', 'note', 'category', 'mpn'})
    await db.execute(text("""UPDATE stocktake_lines
        SET counted=counted+:delta,unit=:unit,note=:note,name=coalesce(:name,name),
            brand=coalesce(:brand,brand),size_label=coalesce(:size_label,size_label),
            colour=coalesce(:colour,colour),category=coalesce(:category,category),
            mpn=coalesce(:mpn,mpn),version=version+1
        WHERE stocktake_id=:id AND line_key=:key"""),
        {'id': identifier, 'key': find['key'], 'delta': delta, 'unit': unit,
         **{k: v or None for k, v in fields.items()}})
    section = UUID(find['section_id']) if find['section_id'] else None
    await stocktake_sections.add(db, identifier, find['key'], section, delta)
    await db.execute(text("""UPDATE stocktake_pending_finds SET resolved_by=:actor,resolved_at=clock_timestamp()
        WHERE stocktake_id=:id AND scan_id=:scan"""), {'id': identifier, 'scan': body.scan_id, 'actor': actor})
    return find['key'], find['counted']
