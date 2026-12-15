"""Count against a frozen warehouse snapshot, independently of stock posting."""
import json
import unicodedata
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import text

from inventory_hub.services.product_identity import RemoteIdentity, load_identity_index, verified_barcodes


class CountScope(BaseModel):
    model_config = ConfigDict(extra='forbid')
    report_only: Literal[True] | None = None


class FullScope(CountScope):
    kind: Literal['full'] = 'full'


class ItemScope(CountScope):
    kind: Literal['items']
    product_ids: list[Annotated[int, Field(gt=0)]] = Field(min_length=1)

    @field_validator('product_ids')
    @classmethod
    def normalize_selection(cls, values):
        return sorted(set(values))


class CategoryScope(CountScope):
    kind: Literal['category']
    category: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class Create(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: UUID
    warehouse_id: int = Field(gt=0)
    scope: Annotated[FullScope | ItemScope | CategoryScope, Field(discriminator='kind')] = Field(default_factory=FullScope)


ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=160)]


class Command(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: UUID


class Scan(Command):
    action: Literal['scan']
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r'^[0-9]+$')]


class DescribeFind(Command):
    action: Literal['describe_find']
    scan_id: UUID
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    name: ShortText | None = None
    brand: ShortText | None = None
    size_label: ShortText | None = None
    colour: ShortText | None = None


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


class ExpectedNote(Command):
    action: Literal['expected']
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    reference: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)]
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r'^[0-9]+$')] | None = None
    quantity: int = Field(gt=0, le=999999999)


class Close(Command):
    action: Literal['close']
    revision: int = Field(ge=0)


class Decision(Command):
    action: Literal['save_report','resume']
    revision: int = Field(ge=0)


def fail(code, status=409):
    raise HTTPException(status, detail={'code': 'stocktake_' + code})


HEADER = """SELECT s.id,s.warehouse_id,w.name AS warehouse,w.code AS warehouse_code,s.started_at,s.closed_at,
            s.report_saved_at,s.report_saved_by,s.revision,s.scope,
            (SELECT a.accepted_at FROM stocktake_acceptances a WHERE a.stocktake_id=s.id AND a.accepted_at IS NOT NULL) AS accepted_at
            FROM stocktakes s JOIN warehouses w ON w.id=s.warehouse_id"""
LINE = """SELECT line_key AS key,product_id,sku,name,brand,category,unit,ean,size_label,colour,note,
                 family_key,family_name,family_code,search_codes,expected_reference,expected::text,counted::text,version,movement_changed FROM stocktake_lines"""
FAMILY = """ FROM stocktake_catalog_cards c JOIN products owner ON owner.id=c.product_id
             LEFT JOIN product_groups family ON family.id=owner.group_id """
WAREHOUSE = """
            LEFT JOIN stock_tracking t ON t.product_id=c.product_id AND t.warehouse_id=:wh
            LEFT JOIN stock_balances b ON b.product_id=t.product_id AND b.warehouse_id=t.warehouse_id
            WHERE (c.is_active OR t.product_id IS NOT NULL) """
CARDS = " FROM stocktake_catalog_cards c " + WAREHOUSE
EXPECTED = "CASE WHEN t.product_id IS NOT NULL THEN coalesce(b.qty_on_hand,0) END"


async def categories(db, warehouse_id):
    rows = await db.execute(text("SELECT DISTINCT c.category" + CARDS +
        " AND nullif(btrim(c.category),'') IS NOT NULL ORDER BY c.category"), {'wh': warehouse_id})
    return rows.scalars().all()


async def preview(db, warehouse_id, query, category, offset, limit):
    tokens = ''.join(ch for ch in unicodedata.normalize('NFKD', query.lower())
                     if not unicodedata.combining(ch)).split()
    conditions = []
    params = {'wh': warehouse_id, 'offset': offset, 'limit': limit + 1}
    if category is not None:
        conditions.append('c.category=:category')
        params['category'] = category
    if tokens:
        conditions.append("""NOT EXISTS (SELECT 1 FROM unnest(CAST(:tokens AS text[])) word
            WHERE strpos(translate(lower(concat_ws(' ',c.name,c.sku,array_to_string(c.search_codes,' '))),
                'áäčďéěíĺľňóôŕřšťúůýž','aacdeeillnoorrstuuyz'),word)=0)""")
        params['tokens'] = tokens
    sql = "SELECT c.product_id,c.sku,c.name,c.ean,c.unit,(" + EXPECTED + ")::text AS expected" + CARDS
    if conditions:
        sql += ' AND ' + ' AND '.join(conditions)
    rows = (await db.execute(text(sql + """ ORDER BY (coalesce(b.qty_on_hand,0)>0) DESC,
        c.name,c.sku,c.product_id OFFSET :offset LIMIT :limit"""), params)).mappings().all()
    return {'items': rows[:limit], 'has_more': len(rows) > limit}


async def one(db, sql, **params):
    return (await db.execute(text(sql), params)).mappings().one_or_none()


async def list_sessions(db):
    result = await db.execute(text(HEADER + ' ORDER BY (s.closed_at IS NULL) DESC,s.started_at DESC'))
    return result.mappings().all()


async def detail(db, identifier):
    head = await one(db, HEADER + ' WHERE s.id=:id FOR SHARE OF s', id=identifier)
    if not head:
        fail('missing', 404)
    result = await db.execute(text(LINE + """ WHERE stocktake_id=:id
            ORDER BY name NULLS LAST,sku NULLS LAST,line_key"""), {'id': identifier})
    last_key = await db.scalar(text("""SELECT line_key FROM stocktake_events
        WHERE stocktake_id=:id AND payload->>'action'='scan' ORDER BY event_no DESC NULLS LAST,created_at DESC LIMIT 1"""), {'id': identifier})
    return {**head, 'lines': result.mappings().all(), 'last_scan_key': last_key,
            'pending_finds': await pending_finds(db, identifier)}


async def pending_finds(db, identifier):
    return (await db.execute(text("""SELECT f.scan_id,f.line_key AS key,f.actor,l.ean
        FROM stocktake_pending_finds f JOIN stocktake_lines l USING(stocktake_id,line_key)
        WHERE f.stocktake_id=:id AND f.resolved_at IS NULL ORDER BY f.line_key,f.scan_id"""),
        {'id':identifier})).mappings().all()


async def describe_find(db, identifier, body, actor):
    find = await one(db, """UPDATE stocktake_pending_finds SET resolved_by=:actor,resolved_at=clock_timestamp()
        WHERE stocktake_id=:id AND scan_id=:scan AND resolved_at IS NULL RETURNING line_key""",
        id=identifier, scan=body.scan_id, actor=actor)
    if not find:
        fail('find_resolved')
    params = body.model_dump(include={'name','brand','size_label','colour','note'})
    line = await one(db, """UPDATE stocktake_lines SET note=:note,name=coalesce(:name,name),
        brand=coalesce(:brand,brand),size_label=coalesce(:size_label,size_label),colour=coalesce(:colour,colour),
        version=version+1 WHERE stocktake_id=:id AND line_key=:key RETURNING counted""",
        id=identifier, key=find['line_key'], **{k:v or None for k,v in params.items()})
    return find['line_key'], line['counted']


async def create(db, body, actor):
    scope = body.scope
    params = {'id': body.request_id, 'wh': body.warehouse_id}
    inserted = await one(db, """INSERT INTO stocktakes(id,warehouse_id,started_by,scope)
        SELECT :id,id,:actor,CAST(:scope AS jsonb) FROM warehouses WHERE id=:wh AND is_active
        ON CONFLICT (id) DO NOTHING RETURNING id""", **params, actor=actor, scope=scope.model_dump_json(exclude_none=True))
    if not inserted:
        original = await one(db, 'SELECT warehouse_id,started_by,scope FROM stocktakes WHERE id=:id', id=body.request_id)
        if not original:
            fail('warehouse', 422)
        if (original['warehouse_id'], original['started_by'], original['scope']) != (body.warehouse_id, actor, scope.model_dump(exclude_none=True)):
            fail('request_conflict')
        return await detail(db, body.request_id)
    if isinstance(scope, ItemScope):
        where = 'c.product_id=ANY(CAST(:ids AS bigint[]))'
        params['ids'] = scope.product_ids
    elif isinstance(scope, CategoryScope):
        where = 'c.category=:category'
        params['category'] = scope.category
    else:
        where = 't.product_id IS NOT NULL'
    # Freeze membership, identity and the confirmed physical balance in one snapshot.
    inserted_count = await db.scalar(text("""WITH captured AS (
        INSERT INTO stocktake_lines (stocktake_id,line_key,product_id,sku,name,brand,category,unit,
            expected,opening_movement,ean,family_key,search_codes,family_name,family_code)
        SELECT :id,'p:'||c.product_id,c.product_id,c.sku,c.name,c.brand,c.category,c.unit,""" +
        EXPECTED + ",b.last_movement_id,c.ean,c.family_key,c.search_codes,family.name,family.code" + FAMILY + WAREHOUSE + ' AND ' + where +
        " RETURNING 1) SELECT count(*) FROM captured"), params)
    if ((isinstance(scope, ItemScope) and inserted_count != len(scope.product_ids))
            or (isinstance(scope, CategoryScope) and not inserted_count)):
        fail('scope_changed', 409)
    return await detail(db, body.request_id)


async def scan(db, identifier, code, scope_kind):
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
    # Resolve using the normal barcode identity rules. The locked session header
    # serializes this membership check with every scan, edit and close.
    updated = await one(db, """UPDATE stocktake_lines SET counted=coalesce(counted,0)+1,
        ean=coalesce(ean,:code),
        search_codes=CASE WHEN :code=ANY(search_codes) THEN search_codes ELSE array_append(search_codes,:code) END,
        version=version+1 WHERE stocktake_id=:id AND line_key=:key
        RETURNING counted,version""", id=identifier, key=key, code=code)
    if updated:
        before = None if updated['version'] == 1 else updated['counted'] - 1
        return key, before
    if product and scope_kind != 'full':
        fail('outside_scope', 422)
    if product:
        created = await one(db, """INSERT INTO stocktake_lines
            (stocktake_id,line_key,product_id,sku,name,brand,category,unit,ean,family_key,search_codes,family_name,family_code,counted,version)
            SELECT :id,:key,c.product_id,c.sku,c.name,c.brand,c.category,c.unit,:ean,c.family_key,c.search_codes,family.name,family.code,1,1"""
            + FAMILY + " WHERE c.product_id=:pid RETURNING line_key",
            id=identifier, key=key, ean=code, pid=product.id)
        if not created:
            fail('changed')
    else:
        await db.execute(text("""INSERT INTO stocktake_lines(stocktake_id,line_key,unit,ean,counted,version)
            VALUES (:id,:key,'pcs',:ean,1,1)"""), {'id': identifier, 'key': key, 'ean': code})
    return key, None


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
    return body.key, line['counted']


async def expected_note(db, identifier, body):
    # This is explicit external evidence, never a warehouse balance. Keep a
    # found EAN and its counted quantity if the operator adds the evidence later.
    key = 'e:'+body.code if body.code else 'm:'+str(body.request_id)
    if body.code and verified_barcodes((body.code,)):
        identity = RemoteIdentity(0,barcodes=(body.code,))
        index = await load_identity_index(db,0,[identity],local=True)
        resolution = index.resolve(identity)
        if resolution.product_id or resolution.candidate_product_ids:
            fail('use_card', 422)
    previous = await one(db, """SELECT counted,expected_reference FROM stocktake_lines
        WHERE stocktake_id=:id AND line_key=:key""",id=identifier,key=key)
    if previous and previous['expected_reference']:
        fail('reference_exists')
    await db.execute(text("""INSERT INTO stocktake_lines(stocktake_id,line_key,name,ean,unit,expected,expected_reference,counted,version)
        VALUES (:id,:key,:name,:ean,'pcs',:qty,:ref,0,1)
        ON CONFLICT (stocktake_id,line_key) DO UPDATE SET name=excluded.name,expected=excluded.expected,
        expected_reference=excluded.expected_reference,version=stocktake_lines.version+1"""),
        {'id':identifier,'key':key,'name':body.name,'ean':body.code,'qty':body.quantity,'ref':body.reference})
    return key, previous['counted'] if previous else None


async def apply(db, identifier, body, actor):
    head = await one(db, HEADER + ' WHERE s.id=:id FOR UPDATE OF s', id=identifier)
    if not head:
        fail('missing', 404)
    payload = body.model_dump(mode='json', exclude_unset=True)
    prior = await one(db, 'SELECT payload,line_key FROM stocktake_events WHERE stocktake_id=:id AND request_id=:rid',
                      id=identifier, rid=body.request_id)
    key = before = None
    if prior:
        if prior['payload'] != payload:
            fail('request_conflict')
        key = prior['line_key']
    else:
        if isinstance(body, Decision):
            # The subquery of the locking header read may predate a concurrent
            # acceptance. Read the receipt again while holding the header lock.
            posted = await db.scalar(text('SELECT 1 FROM stocktake_acceptances WHERE stocktake_id=:id AND accepted_at IS NOT NULL'), {'id':identifier})
            if not head['closed_at'] or head['report_saved_at'] or posted:
                fail('decision_final')
            if body.revision != head['revision']:
                fail('changed')
            await db.execute(text("""UPDATE stocktake_acceptances SET invalidated_at=clock_timestamp()
                WHERE stocktake_id=:id AND invalidated_at IS NULL AND accepted_at IS NULL"""), {'id':identifier})
            if body.action=='resume':
                await db.execute(text('UPDATE stocktakes SET closed_at=NULL,closed_by=NULL WHERE id=:id'),{'id':identifier})
            else:
                await db.execute(text("""UPDATE stocktakes SET report_saved_at=clock_timestamp(),report_saved_by=:actor
                    WHERE id=:id"""),{'id':identifier,'actor':actor})
        elif head['closed_at']:
            fail('closed')
        elif isinstance(body, Close):
            if await pending_finds(db, identifier):
                fail('pending_find')
            if body.revision != head['revision']:
                fail('changed')
            await db.execute(text("""UPDATE stocktake_lines l SET movement_changed=true
                WHERE l.stocktake_id=:id AND l.product_id IS NOT NULL AND EXISTS (
                    SELECT 1 FROM stock_balances b WHERE b.warehouse_id=:wh AND b.product_id=l.product_id
                    AND b.last_movement_id IS DISTINCT FROM l.opening_movement)"""),
                {'id':identifier, 'wh':head['warehouse_id']})
            await db.execute(text('UPDATE stocktakes SET closed_at=now(),closed_by=:actor WHERE id=:id'),
                             {'id':identifier, 'actor':actor})
        elif isinstance(body, ExpectedNote):
            key, before = await expected_note(db, identifier, body)
        elif isinstance(body, Scan):
            if await one(db, """SELECT scan_id FROM stocktake_pending_finds
                WHERE stocktake_id=:id AND actor=:actor AND resolved_at IS NULL""", id=identifier, actor=actor):
                fail('pending_find')
            key, before = await scan(db, identifier, body.code, head['scope']['kind'])
            if key.startswith('e:'):
                await db.execute(text("""INSERT INTO stocktake_pending_finds(stocktake_id,scan_id,actor,line_key)
                    VALUES (:id,:scan,:actor,:key)"""), {'id':identifier,'scan':body.request_id,'actor':actor,'key':key})
        elif isinstance(body, DescribeFind):
            key, before = await describe_find(db, identifier, body, actor)
        else:
            key, before = await edit(db, identifier, body)
        await db.execute(text('UPDATE stocktakes SET revision=revision+1 WHERE id=:id'), {'id':identifier})
        await db.execute(text("""INSERT INTO stocktake_events(stocktake_id,request_id,payload,actor,line_key,event_no,before_count,after_count)
            VALUES (:id,:rid,CAST(:payload AS jsonb),:actor,:key,:seq,:before,
                (SELECT counted FROM stocktake_lines WHERE stocktake_id=:id AND line_key=:key))"""),
            {'id':identifier,'rid':body.request_id,'payload':json.dumps(payload),'actor':actor,'key':key,
             'seq':head['revision']+1,'before':before})
    line = await one(db, LINE + ' WHERE stocktake_id=:id AND line_key=:key', id=identifier, key=key) if key else None
    return {'revision':head['revision'] + (0 if prior else 1), 'replayed':bool(prior), 'line':line,
            'pending_finds':await pending_finds(db,identifier)}


async def journal(db, identifier, before, limit):
    if not await one(db, 'SELECT id FROM stocktakes WHERE id=:id', id=identifier):
        fail('missing', 404)
    sql = """SELECT e.event_no,e.created_at,coalesce(nullif(u.display_name,''),u.username,e.actor) AS actor,e.payload->>'action' AS action,
             e.payload->>'code' AS scanned_code,e.payload->>'reference' AS expected_reference,
             e.payload->>'note' AS note,
             CASE WHEN e.payload->>'action'='expected' THEN e.payload->>'quantity' END AS documented_quantity,e.line_key,l.sku,l.name,l.ean,l.unit,
             e.before_count::text,e.after_count::text
             FROM stocktake_events e LEFT JOIN stocktake_lines l
             ON l.stocktake_id=e.stocktake_id AND l.line_key=e.line_key
             LEFT JOIN hub_users u ON e.actor='user:'||u.id
             WHERE e.stocktake_id=:id"""
    params = {'id':identifier,'limit':limit+1}
    if before is not None:
        sql += ' AND e.event_no<:before'
        params['before'] = before
    rows = (await db.execute(text(sql+' ORDER BY e.event_no DESC NULLS LAST LIMIT :limit'), params)).mappings().all()
    return {'items':rows[:limit], 'has_more':len(rows)>limit}
