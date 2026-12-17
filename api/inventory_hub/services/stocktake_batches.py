"""Versioned stocktake findings for manual hand-off, without stock movements."""
import json
from decimal import Decimal
from uuid import UUID

from inventory_hub.services.stocktake_common import Command, fail, one


class ExportBatch(Command):
    """The request UUID is also the identifier of the downloaded batch."""


FORMAT = 'hub-stocktake-v1'

# Both the history and the current findings must see the same commit, even if a
# colleague confirms a return, moves a unit or exports while we read the queue.
_SNAPSHOT = """
WITH history AS (
    SELECT b.id AS batch_id,b.seq AS number,b.created_at,b.items,r.items AS results
    FROM stocktake_find_batches b LEFT JOIN stocktake_find_results r
        ON r.stocktake_id=b.stocktake_id AND r.batch_id=b.id
    WHERE b.stocktake_id=:id
), latest AS (
    SELECT DISTINCT ON (e.line_key) e.line_key,e.created_at
    FROM stocktake_events e JOIN stocktake_lines l USING(stocktake_id,line_key)
    WHERE e.stocktake_id=:id AND l.find_no IS NOT NULL
    ORDER BY e.line_key,e.event_no DESC NULLS LAST
), locations AS (
    SELECT c.line_key,sum(c.quantity) AS assigned,
        jsonb_agg(jsonb_build_object('name',s.name,'quantity',c.quantity::text)
                  ORDER BY s.created_at,s.id) AS sections
    FROM stocktake_section_counts c JOIN stocktake_lines l USING(stocktake_id,line_key)
    JOIN stocktake_sections s
        ON s.stocktake_id=c.stocktake_id AND s.id=c.section_id
    WHERE c.stocktake_id=:id AND l.find_no IS NOT NULL AND c.quantity>0
    GROUP BY c.line_key
), findings AS (
    SELECT l.find_no,l.version,e.created_at AS updated_at,l.find_kind,l.ean,
        l.name,l.brand,l.category,l.mpn,l.size_label,l.colour,l.note,l.counted::text AS quantity,l.unit,
        coalesce(c.sections,'[]'::jsonb) AS sections,
        (l.counted-coalesce(c.assigned,0))::text AS unassigned,
        l.resolved_key,t.product_id
    FROM stocktake_lines l LEFT JOIN latest e ON e.line_key=l.line_key
    LEFT JOIN locations c ON c.line_key=l.line_key
    LEFT JOIN stocktake_lines t ON t.stocktake_id=l.stocktake_id AND t.line_key=l.resolved_key
    WHERE l.stocktake_id=:id AND l.find_no IS NOT NULL AND (
        l.resolved_key IS NOT NULL OR (
            l.product_id IS NULL AND l.expected_reference IS NULL AND l.counted>0
            AND l.note ~ '[^[:space:]]'
            AND NOT EXISTS (SELECT 1 FROM stocktake_pending_finds p
                WHERE p.stocktake_id=l.stocktake_id AND p.line_key=l.line_key AND p.resolved_at IS NULL)
        )
    )
)
SELECT (SELECT jsonb_agg(h ORDER BY h.number) FROM history h) AS batches,
       (SELECT jsonb_agg(f ORDER BY f.find_no) FROM findings f) AS findings
FROM stocktakes WHERE id=:id"""


async def _state(db, identifier):
    snapshot = await one(db, _SNAPSHOT, id=identifier)
    if not snapshot:
        fail('missing', 404)
    batches, cases, queue = [], [], []
    latest = {}
    for batch in snapshot['batches'] or ():
        batches.append({'batch_id': batch['batch_id'], 'number': batch['number'],
                        'created_at': batch['created_at'], 'count': len(batch['items']),
                        'returned': batch['results'] is not None})
        results = {r['find_no']: r for r in batch['results'] or ()}
        for item in batch['items']:
            latest[item['find_no']] = batch['batch_id'], item, results.get(item['find_no'])

    for item in snapshot['findings'] or ():
        batch_id, previous, result = latest.get(item['find_no'], (None, None, None))
        resolved = item.pop('resolved_key') is not None
        product_id = item.pop('product_id')
        unassigned = item.pop('unassigned')
        if unassigned and Decimal(unassigned) > 0:
            item['sections'].append({'name': None, 'quantity': unassigned})
        if resolved:
            # The live source quantity was transferred, so show the original
            # amount and locations here, not the current total of the target SKU.
            item = previous or item
            status = 'resolved'
        elif previous is None or previous['version'] != item['version']:
            status = 'changed' if previous else 'ready'
            result = None
            queue.append(item)
        else:
            status = result['status'] if result else 'sent'
        cases.append({**item, 'status': status, 'batch_id': batch_id, 'product_id': product_id,
                      'sku': result.get('sku') if result else None,
                      'question': result.get('question') if result else None})
    return {'ready': len(queue), 'batches': batches, 'cases': cases}, queue


async def overview(db, identifier: UUID):
    summary, _ = await _state(db, identifier)
    return summary


def _file(batch):
    return {'format': FORMAT, 'stocktake_id': str(batch['stocktake_id']), 'batch_id': str(batch['id']),
            'number': batch['seq'], 'items': batch['items'],
            'results': [{'find_no': item['find_no'], 'version': item['version'], 'sku': None, 'question': None}
                        for item in batch['items']]}


async def _stored(db, identifier, batch_id):
    return await one(db, """SELECT stocktake_id,id,seq,items,created_by FROM stocktake_find_batches
        WHERE stocktake_id=:id AND id=:batch""", id=identifier, batch=batch_id)


async def batch_file(db, identifier: UUID, batch_id: UUID):
    batch = await _stored(db, identifier, batch_id)
    if not batch:
        fail('batch_missing', 404)
    return _file(batch)


async def export_batch(db, identifier: UUID, body: ExportBatch, actor: str):
    # Use the same lock as scans and transfers. Read the queue *after* obtaining
    # it, so a concurrent operator gets the next ten rather than a duplicate.
    head = await one(db, 'SELECT closed_at FROM stocktakes WHERE id=:id FOR UPDATE', id=identifier)
    if not head:
        fail('missing', 404)
    previous = await _stored(db, identifier, body.request_id)
    if previous:
        if previous['created_by'] != actor:
            fail('request_conflict')
        return _file(previous)
    if head['closed_at']:
        fail('closed')
    summary, queue = await _state(db, identifier)
    if not queue:
        fail('batch_empty')
    number = summary['batches'][-1]['number'] + 1 if summary['batches'] else 1
    saved = await one(db, """INSERT INTO stocktake_find_batches(stocktake_id,id,seq,items,created_by)
        VALUES (:id,:batch,:seq,CAST(:items AS jsonb),:actor) RETURNING stocktake_id,id,seq,items""",
        id=identifier, batch=body.request_id, seq=number, items=json.dumps(queue[:10]), actor=actor)
    return _file(saved)
