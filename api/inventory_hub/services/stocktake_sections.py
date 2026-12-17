"""Per-count locations. All changes run under the existing stocktake header lock."""
from decimal import Decimal
from typing import Annotated, Literal
import unicodedata
from uuid import UUID

from pydantic import Field, StringConstraints
from sqlalchemy import text

from inventory_hub.services.stocktake_common import Command, fail, one


class CreateSection(Command):
    action: Literal['create_section']
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100,
                                           pattern=r'^[^\x00-\x1f\x7f]+$')]


class CloseSection(Command):
    action: Literal['close_section']
    section_id: UUID


class MoveSection(Command):
    action: Literal['move_section']
    key: str = Field(min_length=1, max_length=120)
    version: int = Field(ge=0)
    from_section_id: UUID | None
    to_section_id: UUID
    quantity: Decimal = Field(gt=0, max_digits=12, decimal_places=3)


async def overview(db, identifier):
    rows = await db.execute(text("""
        SELECT s.id,s.name,s.created_at,s.created_by,s.closed_at,s.closed_by,
               coalesce(t.totals,'{}'::jsonb) AS totals
          FROM stocktake_sections s LEFT JOIN (
              SELECT section_id,jsonb_object_agg(unit,amount::text) AS totals FROM (
                  SELECT c.section_id,l.unit,sum(c.quantity) AS amount
                    FROM stocktake_section_counts c JOIN stocktake_lines l USING(stocktake_id,line_key)
                   WHERE c.stocktake_id=:id AND c.quantity>0 AND l.resolved_key IS NULL
                   GROUP BY c.section_id,l.unit
              ) quantities GROUP BY section_id
          ) t ON t.section_id=s.id
         WHERE s.stocktake_id=:id ORDER BY s.created_at,s.id
    """), {'id':identifier})
    return rows.mappings().all()


async def create(db, identifier, body, actor):
    name_key = unicodedata.normalize('NFC', ' '.join(body.name.casefold().split()))
    row = await one(db, """INSERT INTO stocktake_sections(stocktake_id,id,name,name_key,created_by)
        VALUES (:id,:section,:name,:name_key,:actor)
        ON CONFLICT (stocktake_id,name_key) DO NOTHING RETURNING id""",
        id=identifier, section=body.request_id, name=body.name, name_key=name_key, actor=actor)
    if not row:
        fail('section_duplicate')


async def ensure_open(db, identifier, section_id):
    # Once any section is used, stale clients must not silently add unassigned units.
    if section_id is None:
        if await db.scalar(text('SELECT 1 FROM stocktake_sections WHERE stocktake_id=:id LIMIT 1'),
                           {'id':identifier}):
            fail('section_required')
        return
    row = await one(db, 'SELECT closed_at FROM stocktake_sections WHERE stocktake_id=:id AND id=:section',
                    id=identifier, section=section_id)
    if not row:
        fail('section_missing')
    if row['closed_at']:
        fail('section_closed')


async def close(db, identifier, body, actor):
    await ensure_open(db, identifier, body.section_id)
    pending = await one(db, """SELECT 1 FROM stocktake_pending_finds f JOIN stocktake_events e
        ON e.stocktake_id=f.stocktake_id AND e.request_id=f.scan_id
        WHERE f.stocktake_id=:id AND f.resolved_at IS NULL AND e.payload->>'section_id'=:section LIMIT 1""",
        id=identifier, section=str(body.section_id))
    if pending:
        fail('pending_find')
    await db.execute(text("""UPDATE stocktake_sections SET closed_at=clock_timestamp(),closed_by=:actor
        WHERE stocktake_id=:id AND id=:section"""), {'id':identifier, 'section':body.section_id, 'actor':actor})


async def add(db, identifier, key, section_id, delta):
    """Apply a scan, correction or one leg of a transfer. Never change stock."""
    if section_id is None or not delta:
        return
    params = {'id':identifier, 'key':key, 'section':section_id, 'delta':delta}
    if delta < 0:
        row = await one(db, """UPDATE stocktake_section_counts SET quantity=quantity+:delta
            WHERE stocktake_id=:id AND line_key=:key AND section_id=:section AND quantity+:delta>=0
            RETURNING quantity""", **params)
        if not row:
            fail('section_quantity')
    else:
        await db.execute(text("""INSERT INTO stocktake_section_counts(stocktake_id,line_key,section_id,quantity)
            VALUES (:id,:key,:section,:delta) ON CONFLICT (stocktake_id,line_key,section_id)
            DO UPDATE SET quantity=stocktake_section_counts.quantity+excluded.quantity"""), params)


async def move(db, identifier, body, line):
    # A closed section cannot be scanned or recounted, but it can receive or
    # release a previously counted quantity. Never rewrite the scan or total.
    if body.from_section_id == body.to_section_id:
        fail('section_same', 422)
    if not await db.scalar(text('SELECT 1 FROM stocktake_sections WHERE stocktake_id=:id AND id=:section'),
                           {'id':identifier,'section':body.to_section_id}):
        fail('section_missing')
    if body.from_section_id is None and Decimal(line['unassigned']) < body.quantity:
        fail('section_quantity')
    await add(db, identifier, body.key, body.from_section_id, -body.quantity)
    await add(db, identifier, body.key, body.to_section_id, body.quantity)
    await db.execute(text("""UPDATE stocktake_lines SET version=version+1
        WHERE stocktake_id=:id AND line_key=:key"""), {'id':identifier, 'key':body.key})
