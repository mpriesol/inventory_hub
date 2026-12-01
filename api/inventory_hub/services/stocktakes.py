"""Count against a frozen warehouse snapshot, independently of stock posting."""
import json
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import text

from inventory_hub.services.product_identity import RemoteIdentity, load_identity_index, verified_barcodes


class Create(BaseModel):
    request_id: UUID
    warehouse_id: int = Field(gt=0)


ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=160)]


class Command(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: UUID


class Scan(Command):
    action: Literal['scan']
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r'^[0-9]+$')]


class Edit(Command):
    action: Literal['edit']
    key: str = Field(min_length=1, max_length=120)
    version: int = Field(ge=0)
    quantity: Decimal = Field(ge=0, max_digits=12, decimal_places=3)
    name: ShortText | None = None
    brand: ShortText | None = None
    size_label: ShortText | None = None
    colour: ShortText | None = None
    note: str | None = Field(default=None, max_length=500)


class Close(Command):
    action: Literal['close']
    revision: int = Field(ge=0)


def fail(code, status=409):
    raise HTTPException(status, detail={'code': 'stocktake_' + code})


HEADER = """SELECT s.id,s.warehouse_id,w.name AS warehouse,s.started_at,s.closed_at,s.revision
            FROM stocktakes s JOIN warehouses w ON w.id=s.warehouse_id"""
LINE = """SELECT line_key AS key,product_id,sku,name,brand,category,unit,ean,size_label,colour,note,
                 expected::text,counted::text,version,movement_changed FROM stocktake_lines"""


async def one(db, sql, **params):
    return (await db.execute(text(sql), params)).mappings().one_or_none()


async def list_sessions(db):
    result = await db.execute(text(HEADER + ' ORDER BY (s.closed_at IS NULL) DESC,s.started_at DESC'))
    return result.mappings().all()


async def detail(db, identifier):
    head = await one(db, HEADER + ' WHERE s.id=:id FOR SHARE OF s', id=identifier)
    if not head:
        fail('missing', 404)
    result = await db.execute(text(LINE + """ WHERE stocktake_id=:id AND (expected>0 OR counted IS NOT NULL)
            ORDER BY name NULLS LAST,sku NULLS LAST,line_key"""), {'id': identifier})
    return {**head, 'lines': result.mappings().all()}


async def create(db, body, actor):
    # The UUID is the session's immutable creation identity. An identical retry
    # returns the original snapshot, even after stock has subsequently moved.
    inserted = await one(db, """INSERT INTO stocktakes(id,warehouse_id,started_by)
        SELECT :id,id,:actor FROM warehouses WHERE id=:wh AND is_active
        ON CONFLICT (id) DO NOTHING RETURNING id""", id=body.request_id, wh=body.warehouse_id, actor=actor)
    if not inserted:
        original = await one(db, 'SELECT warehouse_id,started_by FROM stocktakes WHERE id=:id', id=body.request_id)
        if not original:
            fail('warehouse', 422)
        if original['warehouse_id'] != body.warehouse_id or original['started_by'] != actor:
            fail('request_conflict')
        return await detail(db, body.request_id)
    # A single SELECT establishes the census, including explicitly confirmed zeros.
    await db.execute(text("""INSERT INTO stocktake_lines
        (stocktake_id,line_key,product_id,sku,name,brand,category,unit,expected,opening_movement)
        SELECT :id,'p:'||p.id,p.id,p.sku,p.name,coalesce(p.brand,g.brand),coalesce(p.category,g.category),
               p.stock_unit,coalesce(b.qty_on_hand,0),b.last_movement_id
        FROM stock_tracking t JOIN products p ON p.id=t.product_id
        LEFT JOIN product_groups g ON g.id=p.group_id
        LEFT JOIN stock_balances b ON b.product_id=t.product_id AND b.warehouse_id=t.warehouse_id
        WHERE t.warehouse_id=:wh AND p.item_type='stock'
        AND NOT EXISTS (SELECT 1 FROM product_canonical_aliases a WHERE a.retired_product_id=p.id)"""),
        {'id': body.request_id, 'wh': body.warehouse_id})
    return await detail(db, body.request_id)


async def scan(db, identifier, code):
    # A code already counted as unknown keeps its original evidence, even if a
    # new card is created mid-count. Multiple known barcodes share a card row.
    unknown_key = 'e:' + code
    existing = await one(db, 'SELECT line_key FROM stocktake_lines WHERE stocktake_id=:id AND line_key=:key',
                         id=identifier, key=unknown_key)
    product = None
    if not existing and verified_barcodes((code,)):
        identity = RemoteIdentity(0, barcodes=(code,))
        index = await load_identity_index(db, 0, [identity], local=True)
        product = index.products.get(index.resolve(identity).product_id)
        if product and product.item_type != 'stock':
            fail('nonstock', 422)
    key = f'p:{product.id}' if product else unknown_key
    await db.execute(text("""INSERT INTO stocktake_lines
        (stocktake_id,line_key,product_id,sku,name,brand,category,unit,ean,counted,version)
        VALUES (:id,:key,:pid,:sku,:name,:brand,:category,:unit,:ean,1,1)
        ON CONFLICT (stocktake_id,line_key) DO UPDATE SET counted=coalesce(stocktake_lines.counted,0)+1,
            ean=coalesce(stocktake_lines.ean,excluded.ean), version=stocktake_lines.version+1"""),
        {'id': identifier, 'key': key, 'pid': product.id if product else None,
         'sku': product.sku if product else None, 'name': product.name if product else None,
         'brand': product.brand if product else None, 'category': product.category if product else None,
         'unit': product.stock_unit if product else 'pcs', 'ean': code})
    return key


async def edit(db, identifier, body):
    line = await one(db, LINE + ' WHERE stocktake_id=:id AND line_key=:key', id=identifier, key=body.key)
    if not line or line['version'] != body.version:
        fail('changed')
    if line['unit'] != 'm' and body.quantity != body.quantity.to_integral_value():
        fail('whole_units', 422)
    fields = ['counted=:qty', 'version=version+1']
    params = {'qty': body.quantity, 'id': identifier, 'key': body.key}
    if line['product_id'] is None:
        for field in ('name', 'brand', 'size_label', 'colour', 'note'):
            if field in body.model_fields_set:
                fields.append(f'{field}=:{field}')
                params[field] = getattr(body, field) or None
    await db.execute(text('UPDATE stocktake_lines SET ' + ','.join(fields) +
                          ' WHERE stocktake_id=:id AND line_key=:key'), params)
    return body.key


async def apply(db, identifier, body, actor):
    head = await one(db, HEADER + ' WHERE s.id=:id FOR UPDATE OF s', id=identifier)
    if not head:
        fail('missing', 404)
    payload = body.model_dump(mode='json', exclude_unset=True)
    prior = await one(db, 'SELECT payload,line_key FROM stocktake_events WHERE stocktake_id=:id AND request_id=:rid',
                      id=identifier, rid=body.request_id)
    key = None
    if prior:
        if prior['payload'] != payload:
            fail('request_conflict')
        key = prior['line_key']
    else:
        if head['closed_at']:
            fail('closed')
        if isinstance(body, Close):
            if body.revision != head['revision']:
                fail('changed')
            await db.execute(text("""UPDATE stocktake_lines l SET movement_changed=true
                WHERE l.stocktake_id=:id AND l.product_id IS NOT NULL AND EXISTS (
                    SELECT 1 FROM stock_balances b WHERE b.warehouse_id=:wh AND b.product_id=l.product_id
                    AND b.last_movement_id IS DISTINCT FROM l.opening_movement)"""),
                {'id':identifier, 'wh':head['warehouse_id']})
            await db.execute(text('UPDATE stocktakes SET closed_at=now(),closed_by=:actor WHERE id=:id'),
                             {'id':identifier, 'actor':actor})
        elif isinstance(body, Scan):
            key = await scan(db, identifier, body.code)
        else:
            key = await edit(db, identifier, body)
        await db.execute(text('UPDATE stocktakes SET revision=revision+1 WHERE id=:id'), {'id':identifier})
        await db.execute(text("""INSERT INTO stocktake_events(stocktake_id,request_id,payload,actor,line_key)
            VALUES (:id,:rid,CAST(:payload AS jsonb),:actor,:key)"""),
            {'id':identifier,'rid':body.request_id,'payload':json.dumps(payload),'actor':actor,'key':key})
    line = await one(db, LINE + ' WHERE stocktake_id=:id AND line_key=:key', id=identifier, key=key) if key else None
    return {'revision':head['revision'] + (0 if prior else 1), 'replayed':bool(prior), 'line':line}
