"""Count against a frozen warehouse snapshot, independently of stock posting."""
import json
import unicodedata
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import text

from inventory_hub.services import stocktake_findings as findings, stocktake_sections as sections
from inventory_hub.services.product_identity import RemoteIdentity, load_identity_index, verified_barcodes
from inventory_hub.services.stocktake_common import Command, ShortText, fail, one
from inventory_hub.services.stocktake_findings import DescribeFind, pending_finds
from inventory_hub.services.stocktake_sections import CloseSection, CreateSection, MoveSection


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


class Scan(Command):
    action: Literal['scan']
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r'^[0-9]+$')] | None
    separate_find: bool = False
    ambiguous: bool = False
    section_id: UUID | None = None


class Edit(Command):
    action: Literal['edit']
    key: str = Field(min_length=1, max_length=120)
    version: int = Field(ge=0)
    quantity: Decimal = Field(ge=0, max_digits=12, decimal_places=3)
    section_id: UUID | None = None
    name: ShortText | None = None
    brand: ShortText | None = None
    category: ShortText | None = None
    mpn: ShortText | None = None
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


HEADER = """SELECT s.id,s.warehouse_id,w.name AS warehouse,w.code AS warehouse_code,s.started_at,s.closed_at,
            s.report_saved_at,s.report_saved_by,s.revision,s.scope,s.practice,
            (SELECT a.accepted_at FROM stocktake_acceptances a WHERE a.stocktake_id=s.id AND a.accepted_at IS NOT NULL) AS accepted_at
            FROM stocktakes s JOIN warehouses w ON w.id=s.warehouse_id"""
LINE = """SELECT line_key AS key,product_id,sku,name,brand,category,unit,ean,size_label,colour,note,
                 find_no,find_kind,mpn,family_key,family_name,family_code,search_codes,expected_reference,
                 expected::text,counted::text,version,movement_changed,
                 coalesce(section_counts,'{}'::jsonb) AS section_counts,
                 (coalesce(counted,0)-coalesce(assigned,0))::text AS unassigned
            FROM stocktake_lines LEFT JOIN (
                SELECT stocktake_id,line_key,jsonb_object_agg(section_id,quantity::text) AS section_counts,
                       sum(quantity) AS assigned
                  FROM stocktake_section_counts WHERE stocktake_id=:id AND quantity>0
                 GROUP BY stocktake_id,line_key
            ) locations USING(stocktake_id,line_key)
            WHERE resolved_key IS NULL"""
FAMILY = """ FROM stocktake_catalog_cards c JOIN products owner ON owner.id=c.product_id
             LEFT JOIN product_groups family ON family.id=owner.group_id """
WAREHOUSE = """
            LEFT JOIN stock_tracking t ON t.product_id=c.product_id AND t.warehouse_id=:wh
            LEFT JOIN stock_balances b ON b.product_id=c.product_id AND b.warehouse_id=:wh
            WHERE (c.is_active OR t.product_id IS NOT NULL) """
CARDS = " FROM stocktake_catalog_cards c " + WAREHOUSE
EXPECTED = "CASE WHEN t.product_id IS NOT NULL THEN coalesce(b.qty_on_hand,0) END"


async def categories(db, warehouse_id):
    rows = await db.execute(text("SELECT DISTINCT c.category" + CARDS +
        " AND nullif(btrim(c.category),'') IS NOT NULL ORDER BY c.category"), {'wh': warehouse_id})
    return rows.scalars().all()


TrackingFilter = Literal['all', 'confirmed', 'unconfirmed', 'zero', 'positive']


async def preview(db, warehouse_id, query, category, offset, limit, tracking: TrackingFilter = 'all'):
    tokens = ''.join(ch for ch in unicodedata.normalize('NFKD', query.lower())
                     if not unicodedata.combining(ch)).split()
    conditions = []
    params = {'wh': warehouse_id, 'offset': offset, 'limit': limit + 1}
    if tracking == 'confirmed':
        conditions.append('t.product_id IS NOT NULL')
    elif tracking == 'unconfirmed':
        conditions.append('t.product_id IS NULL')
    elif tracking == 'zero':
        conditions.append('t.product_id IS NOT NULL AND coalesce(b.qty_on_hand,0)=0')
    elif tracking == 'positive':
        conditions.append('t.product_id IS NOT NULL AND b.qty_on_hand>0')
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
    rows = (await db.execute(text(sql + """ ORDER BY (t.product_id IS NOT NULL AND coalesce(b.qty_on_hand,0)>0) DESC,
        c.name,c.sku,c.product_id OFFSET :offset LIMIT :limit"""), params)).mappings().all()
    result = {'items': rows[:limit], 'has_more': len(rows) > limit}
    # Counts describe the chosen warehouse, never just a page of search results.
    # Restrict the extra aggregate to the initial page without a text filter.
    if not offset and not tokens and category is None:
        result['coverage'] = await one(db, """SELECT count(*) AS total,
            count(t.product_id) AS confirmed,
            count(*) FILTER (WHERE t.product_id IS NULL) AS unconfirmed,
            count(t.product_id) FILTER (WHERE coalesce(b.qty_on_hand,0)=0) AS zero,
            count(t.product_id) FILTER (WHERE b.qty_on_hand>0) AS positive""" + CARDS, wh=warehouse_id)
    return result


async def list_sessions(db):
    result = await db.execute(text(HEADER + ' ORDER BY (s.closed_at IS NULL) DESC,s.started_at DESC'))
    return result.mappings().all()


async def detail(db, identifier):
    head = await one(db, HEADER + ' WHERE s.id=:id FOR SHARE OF s', id=identifier)
    if not head:
        fail('missing', 404)
    result = await db.execute(text(LINE + """ AND stocktake_id=:id
            ORDER BY name NULLS LAST,sku NULLS LAST,line_key"""), {'id': identifier})
    last_key = await db.scalar(text("""SELECT coalesce(l.resolved_key,e.line_key) FROM stocktake_events e
        LEFT JOIN stocktake_lines l USING(stocktake_id,line_key)
        WHERE e.stocktake_id=:id AND e.payload->>'action'='scan'
        ORDER BY e.event_no DESC NULLS LAST,e.created_at DESC LIMIT 1"""), {'id': identifier})
    return {**head, 'lines': result.mappings().all(), 'last_scan_key': last_key,
            'sections': await sections.overview(db, identifier),
            'pending_finds': await pending_finds(db, identifier)}


async def create(db, body, actor, *, practice=False):
    scope = body.scope
    if practice and not scope.report_only:
        fail('batch_practice')
    params = {'id': body.request_id, 'wh': body.warehouse_id}
    inserted = await one(db, """INSERT INTO stocktakes(id,warehouse_id,started_by,scope,practice)
        SELECT :id,id,:actor,CAST(:scope AS jsonb),:practice FROM warehouses WHERE id=:wh AND is_active
        ON CONFLICT (id) DO NOTHING RETURNING id""", **params, actor=actor, practice=practice,
        scope=scope.model_dump_json(exclude_none=True))
    if not inserted:
        original = await one(db, 'SELECT warehouse_id,started_by,scope,practice FROM stocktakes WHERE id=:id', id=body.request_id)
        if not original:
            fail('warehouse', 422)
        if original['practice'] != practice:
            fail('batch_practice')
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
    # Always capture the last movement, including a historical restore.
    # Only a tracked card contributes a physical quantity to the snapshot.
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


async def add_unexpected_card(db, identifier, product_id, ean, quantity):
    # Late arrivals in a full count have no confirmed opening snapshot.
    # Scans and explicit finding links use the same frozen card metadata.
    created = await one(db, """INSERT INTO stocktake_lines
        (stocktake_id,line_key,product_id,sku,name,brand,category,unit,ean,family_key,search_codes,family_name,family_code,counted,version)
        SELECT :id,:key,c.product_id,c.sku,c.name,c.brand,c.category,c.unit,:ean,c.family_key,c.search_codes,
               family.name,family.code,:qty,1"""
        + FAMILY + " WHERE c.product_id=:pid AND c.is_active RETURNING line_key",
        id=identifier, key=f'p:{product_id}', ean=ean, pid=product_id, qty=quantity)
    if not created:
        fail('changed')


async def scan(db, identifier, body, scope_kind, event_no):
    code = body.code
    if not code:
        if body.ambiguous:
            fail('find_code', 422)
        return await findings.add_find(db, identifier, body, event_no, 'no_code')
    # Preserve the first unresolved identity even when a card is added mid-count.
    existing = await one(db, """SELECT find_kind,find_no,expected_reference,unit,counted,resolved_key FROM stocktake_lines
        WHERE stocktake_id=:id AND line_key=:key""", id=identifier, key='e:' + code)
    # Linking one physical finding is never an EAN assignment. Ask the live
    # resolver again, retaining the old e: key exclusively for the journal.
    unresolved = existing and not existing['resolved_key']
    ambiguous = body.ambiguous or (unresolved and existing['find_kind'] == 'ambiguous')
    product = None
    if not unresolved and not ambiguous and verified_barcodes((code,)):
        identity = RemoteIdentity(0, barcodes=(code,))
        index = await load_identity_index(db, 0, [identity], local=True)
        resolution = index.resolve(identity)
        ambiguous = len(resolution.candidate_product_ids) > 1
        product = index.products.get(resolution.product_id)
        if product and product.item_type != 'stock':
            fail('nonstock', 422)
    if not product or ambiguous:
        return await findings.add_find(db, identifier, body, event_no,
                                       'ambiguous' if ambiguous else 'unknown', existing)
    key = f'p:{product.id}'
    # Resolve using the normal barcode identity rules. The locked session header
    # serializes this membership check with every scan, edit and close.
    updated = await one(db, """WITH prior AS (
        SELECT counted AS previous_count FROM stocktake_lines WHERE stocktake_id=:id AND line_key=:key
    ) UPDATE stocktake_lines SET counted=coalesce(counted,0)+1,
        ean=coalesce(ean,:code),
        search_codes=CASE WHEN :code=ANY(search_codes) THEN search_codes ELSE array_append(search_codes,:code) END,
        version=version+1 FROM prior WHERE stocktake_id=:id AND line_key=:key
        RETURNING prior.previous_count""", id=identifier, key=key, code=code)
    if updated:
        return key, updated['previous_count']
    if scope_kind != 'full':
        fail('outside_scope', 422)
    await add_unexpected_card(db, identifier, product.id, code, 1)
    return key, None


async def edit(db, identifier, body):
    # A transfer and an absolute edit both require the current line version.
    line = await one(db, LINE + ' AND stocktake_id=:id AND line_key=:key', id=identifier, key=body.key)
    if not line or line['version'] != body.version:
        fail('changed')
    if line['unit'] != 'm' and body.quantity != body.quantity.to_integral_value():
        fail('whole_units', 422)
    if line['product_id'] is None and await db.scalar(text("""SELECT 1 FROM stocktake_pending_finds
            WHERE stocktake_id=:id AND line_key=:key AND resolved_at IS NULL LIMIT 1"""),
            {'id':identifier,'key':body.key}):
        fail('pending_find')
    if isinstance(body, MoveSection):
        await sections.move(db, identifier, body, line)
        return body.key, line['counted']
    await sections.ensure_open(db, identifier, body.section_id)
    quantity = body.quantity
    if body.section_id:
        # An absolute edit applies to this section only. Preserve every other
        # operator's allocations and any earlier unassigned units.
        delta = quantity - Decimal(line['section_counts'].get(str(body.section_id), '0'))
        quantity = Decimal(line['counted'] or '0') + delta
        if quantity >= 1_000_000_000:
            fail('section_quantity', 422)
        await sections.add(db, identifier, body.key, body.section_id, delta)
        # Finding nothing in one section cannot attest absence everywhere.
        # Removing the last scan puts a card back on the uncounted list.
        if line['product_id'] is not None and not quantity and (
                line['counted'] is None or Decimal(line['counted']) > 0):
            quantity = None
    fields = ['counted=:qty', 'version=version+1']
    params = {'qty': quantity, 'id': identifier, 'key': body.key}
    if line['product_id'] is None:
        note = body.note if 'note' in body.model_fields_set else line['note']
        if line['find_no'] and quantity > 0 and not (note or '').strip():
            fail('find_note', 422)
        for field in ('name', 'brand', 'size_label', 'colour', 'category', 'mpn', 'note'):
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
    previous = await one(db, """SELECT counted,expected_reference,resolved_key FROM stocktake_lines
        WHERE stocktake_id=:id AND line_key=:key""",id=identifier,key=key)
    if previous and previous['resolved_key']:
        fail('find_resolved')
    if previous and previous['expected_reference']:
        fail('reference_exists')
    # ExpectedNote is in pieces. Never arbitrarily pick one of several
    # variants with this print, or compare pieces with metres/pairs/packs.
    if previous and await db.scalar(text("""SELECT 1 FROM stocktake_lines l
        WHERE l.stocktake_id=:id AND l.product_id IS NULL AND l.resolved_key IS NULL AND l.ean=:ean AND
            (l.line_key<>:key OR l.find_kind='ambiguous' OR l.unit<>'pcs' OR EXISTS (
                SELECT 1 FROM stocktake_pending_finds f WHERE f.stocktake_id=l.stocktake_id
                AND f.line_key=l.line_key AND f.resolved_at IS NULL)) LIMIT 1"""),
        {'id':identifier, 'key':key, 'ean':body.code}):
        fail('find_reference', 422)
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
    prior = await one(db, """SELECT e.payload,coalesce(l.resolved_key,e.line_key) AS line_key
                      FROM stocktake_events e LEFT JOIN stocktake_lines l USING(stocktake_id,line_key)
                      WHERE e.stocktake_id=:id AND e.request_id=:rid""",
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
        elif isinstance(body, CreateSection):
            await sections.create(db, identifier, body, actor)
        elif isinstance(body, CloseSection):
            await sections.close(db, identifier, body, actor)
        elif isinstance(body, Scan):
            if await one(db, """SELECT scan_id FROM stocktake_pending_finds
                WHERE stocktake_id=:id AND actor=:actor AND resolved_at IS NULL""", id=identifier, actor=actor):
                fail('pending_find')
            await sections.ensure_open(db, identifier, body.section_id)
            key, before = await scan(db, identifier, body, head['scope']['kind'], head['revision'] + 1)
            await sections.add(db, identifier, key, body.section_id, 1)
            if key.startswith(('e:', 'f:')):
                await db.execute(text("""INSERT INTO stocktake_pending_finds(stocktake_id,scan_id,actor,line_key)
                    VALUES (:id,:scan,:actor,:key)"""), {'id':identifier,'scan':body.request_id,'actor':actor,'key':key})
        elif isinstance(body, DescribeFind):
            key, before = await findings.describe_find(db, identifier, body, actor)
        else:
            key, before = await edit(db, identifier, body)
        await db.execute(text('UPDATE stocktakes SET revision=revision+1 WHERE id=:id'), {'id':identifier})
        await db.execute(text("""INSERT INTO stocktake_events(stocktake_id,request_id,payload,actor,line_key,event_no,before_count,after_count)
            VALUES (:id,:rid,CAST(:payload AS jsonb),:actor,:key,:seq,:before,
                (SELECT counted FROM stocktake_lines WHERE stocktake_id=:id AND line_key=:key))"""),
            {'id':identifier,'rid':body.request_id,'payload':json.dumps(payload),'actor':actor,'key':key,
             'seq':head['revision']+1,'before':before})
    line = await one(db, LINE + ' AND stocktake_id=:id AND line_key=:key', id=identifier, key=key) if key else None
    return {'revision':head['revision'] + (0 if prior else 1), 'replayed':bool(prior), 'line':line,
            'sections':await sections.overview(db,identifier),
            'pending_finds':await pending_finds(db,identifier)}


async def journal(db, identifier, before, limit):
    if not await one(db, 'SELECT id FROM stocktakes WHERE id=:id', id=identifier):
        fail('missing', 404)
    sql = """SELECT e.event_no,e.created_at,coalesce(nullif(u.display_name,''),u.username,e.actor) AS actor,e.payload->>'action' AS action,
             e.payload->>'code' AS scanned_code,e.payload->>'reference' AS expected_reference,
             e.payload->>'note' AS note,l.find_no,l.find_kind,
             e.payload->>'sku' AS linked_sku,e.payload->>'question' AS question,
             s.name AS section_name,src.name AS from_section_name,dst.name AS to_section_name,
             CASE WHEN e.payload->>'action'='move_section' THEN e.payload->>'quantity' END AS moved_quantity,
             CASE WHEN e.payload->>'action'='expected' THEN e.payload->>'quantity' END AS documented_quantity,e.line_key,l.sku,l.name,l.ean,l.unit,
             e.before_count::text,e.after_count::text
             FROM stocktake_events e LEFT JOIN stocktake_lines l
             ON l.stocktake_id=e.stocktake_id AND l.line_key=e.line_key
             LEFT JOIN stocktake_events scan ON scan.stocktake_id=e.stocktake_id AND scan.request_id=
                 CASE WHEN e.payload->>'action'='describe_find' THEN CAST(e.payload->>'scan_id' AS uuid) END
             LEFT JOIN stocktake_sections s ON s.stocktake_id=e.stocktake_id AND s.id::text=
                 CASE WHEN e.payload->>'action'='create_section' THEN e.request_id::text
                      ELSE coalesce(e.payload->>'section_id',scan.payload->>'section_id') END
             LEFT JOIN stocktake_sections src ON src.stocktake_id=e.stocktake_id AND src.id::text=e.payload->>'from_section_id'
             LEFT JOIN stocktake_sections dst ON dst.stocktake_id=e.stocktake_id AND dst.id::text=e.payload->>'to_section_id'
             LEFT JOIN hub_users u ON e.actor='user:'||u.id
             WHERE e.stocktake_id=:id"""
    params = {'id':identifier,'limit':limit+1}
    if before is not None:
        sql += ' AND e.event_no<:before'
        params['before'] = before
    rows = (await db.execute(text(sql+' ORDER BY e.event_no DESC NULLS LAST LIMIT :limit'), params)).mappings().all()
    return {'items':rows[:limit], 'has_more':len(rows)>limit}
