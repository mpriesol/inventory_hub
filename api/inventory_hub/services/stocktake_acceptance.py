"""Preview and post a closed physical count using the existing immutable FIFO adjustment path."""
import json
from datetime import timedelta
from decimal import Decimal
from uuid import UUID, uuid5

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import text

from inventory_hub.services import fifo, stock_adjustments, stocktake_recovery as recovery
from inventory_hub.services.stocktakes import fail, one
from inventory_hub.stock_adjustment_types import StockAdjustmentApply, StockAdjustmentPreview


class Review(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: UUID
    include_unseen: StrictBool = False
    require_second: StrictBool = False


class Accept(BaseModel):
    model_config = ConfigDict(extra='forbid')
    preview_id: UUID
    preview_hash: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirmed: StrictBool


async def header(db, identifier):
    head = await one(db, """SELECT s.*,w.code AS warehouse_code FROM stocktakes s
        JOIN warehouses w ON w.id=s.warehouse_id WHERE s.id=:id FOR UPDATE OF s""", id=identifier)
    if not head:
        fail('missing', 404)
    if head['scope'].get('report_only'):
        fail('report_only')
    if not head['closed_at']:
        fail('close_first')
    if head['report_saved_at']:
        fail('decision_final')
    return head


def public(batch):
    return {key:batch[key] for key in ('id','prepared_by','prepared_at','expires_at','include_unseen','require_second',
            'preview_hash','plan','first_approved_by','first_approved_at','accepted_by','accepted_at','result')}


async def latest(db, identifier):
    batch = await one(db, """SELECT * FROM stocktake_acceptances WHERE stocktake_id=:id AND invalidated_at IS NULL
        ORDER BY (accepted_at IS NOT NULL) DESC,prepared_at DESC LIMIT 1""", id=identifier)
    return public(batch) if batch else None


def adjustment(head, preview_id, row, actor):
    return StockAdjustmentPreview(request_id=uuid5(preview_id, row['key']), sku=row['sku'],
        warehouse_code=head['warehouse_code'], counted_quantity=row['target'], counted_at=head['closed_at'],
        source_reference='stocktake:'+str(head['id']), operator_name=actor,
        reason='Prijatie uzavretej inventúry', cost_status='unknown')


def same_quantity(left, right):
    if left is None or right is None:
        return left is None and right is None
    return Decimal(left) == Decimal(right)


async def candidate(db, head, preview_id, row, actor):
    prepared = await stock_adjustments.preview(db, adjustment(head,preview_id,row,actor), commit=False)
    plan = prepared['preview']
    # The canonical card, physical baseline and movement marker must still agree
    # after acquiring the stock service's locks, including a same-quantity movement.
    marker = await db.scalar(text("""SELECT last_movement_id FROM stock_balances
        WHERE product_id=:pid AND warehouse_id=:wh"""), {'pid':row['product_id'],'wh':head['warehouse_id']})
    before = plan['before_quantity']
    if (plan['product_id'] != row['product_id'] or marker != row['opening_movement'] or
            not same_quantity(before,row['expected']) or
            plan['snapshot']['stock_unit'] != row['unit']):
        raise fifo.FifoError('stocktake_stock_changed')
    return prepared


async def guard_unseen(db, identifier, include_unseen):
    # A positive find may be a missing variant of an otherwise unseen card.
    # Describing it does not identify it. Keep explicit physical counts usable.
    if include_unseen and await db.scalar(text("""SELECT 1 FROM stocktake_lines
        WHERE stocktake_id=:id AND product_id IS NULL AND resolved_key IS NULL AND counted>0 LIMIT 1"""), {'id': identifier}):
        fail('unresolved_finds')


async def review(db, identifier, body, actor):
    head = await header(db, identifier)
    previous = await one(db, 'SELECT * FROM stocktake_acceptances WHERE id=:id', id=body.request_id)
    if previous:
        if previous['invalidated_at']:
            fail('review_changed')
        if (previous['stocktake_id'],previous['prepared_by'],previous['include_unseen']) != (identifier,actor,body.include_unseen):
            fail('request_conflict')
        return public(previous)
    saved = await latest(db, identifier)
    if saved and saved['accepted_at']:
        return saved
    recovery.named(actor)
    await guard_unseen(db, identifier, body.include_unseen)
    if not head['second_approval_required']:
        await db.execute(text('UPDATE stocktakes SET second_approval_required=true WHERE id=:id'), {'id':identifier})
    lines = (await db.execute(text("""SELECT l.line_key AS key,l.product_id,l.sku,l.name,l.ean,l.unit,
        l.expected::text,l.counted::text,l.opening_movement,l.movement_changed,
        t.product_id IS NOT NULL AS tracked,b.last_movement_id AS marker,
        CASE WHEN t.product_id IS NOT NULL THEN coalesce(b.qty_on_hand,0)::text END AS current_quantity
        FROM stocktake_lines l LEFT JOIN stock_tracking t ON t.product_id=l.product_id AND t.warehouse_id=:wh
        LEFT JOIN stock_balances b ON b.product_id=l.product_id AND b.warehouse_id=:wh
        WHERE l.stocktake_id=:id AND l.resolved_key IS NULL ORDER BY l.product_id NULLS LAST,l.line_key"""),
        {'wh':head['warehouse_id'],'id':identifier})).mappings().all()
    plan = {'changes':[], 'exceptions':[], 'unchanged':0}
    at = fifo.now()
    for line in lines:
        row = {k:line[k] for k in ('key','product_id','sku','name','ean','unit','expected','counted','opening_movement')}
        row['target'] = row['counted']
        if row['target'] is None and row['expected'] is not None and Decimal(row['expected']) > 0 and body.include_unseen:
            row['target'] = '0'
        if row['product_id'] is None:
            reason = 'no_card'
        elif row['target'] is None:
            if row['expected'] is not None and Decimal(row['expected']) == 0:
                continue
            reason = 'not_counted'
        elif (line['movement_changed'] or line['marker'] != row['opening_movement'] or
                not same_quantity(line['current_quantity'],row['expected'])):
            reason = 'stocktake_stock_changed'
        elif row['expected'] is not None and Decimal(row['expected']) == Decimal(row['target']):
            plan['unchanged'] += 1
            continue
        else:
            # Preview only. Child adjustment UUIDs become actionable solely inside
            # the final transaction, once this exact plan is confirmed.
            savepoint = await db.begin_nested()
            try:
                entry = await candidate(db, head, body.request_id, row, actor)
                row.update(hash=entry['preview_hash'], delta=entry['preview']['delta'],
                           starts_tracking=entry['preview']['starts_tracking'])
            except fifo.FifoError as error:
                reason = error.code
            else:
                plan['changes'].append(row)
                continue
            finally:
                await savepoint.rollback()
        row.update(reason=reason,current=line['current_quantity'])
        plan['exceptions'].append(row)
    digest = fifo.digest({'stocktake':str(identifier),'preview':str(body.request_id),'plan':plan,'include_unseen':body.include_unseen,'second':True})
    batch = await one(db, """INSERT INTO stocktake_acceptances
        (id,stocktake_id,prepared_by,expires_at,include_unseen,require_second,preview_hash,plan)
        VALUES (:id,:stock,:actor,:expires,:zeros,:second,:digest,CAST(:plan AS jsonb)) RETURNING *""",
        id=body.request_id,stock=identifier,actor=actor,expires=at+timedelta(minutes=30),zeros=body.include_unseen,second=True,
        digest=digest,plan=json.dumps(plan))
    return public(batch)


async def accept(db, identifier, body, actor, *, first=False):
    head = await header(db, identifier)
    if not body.confirmed:
        fail('confirmation', 422)
    batch = await one(db, """SELECT * FROM stocktake_acceptances WHERE id=:id AND stocktake_id=:stock
        FOR UPDATE""", id=body.preview_id,stock=identifier)
    if not batch or batch['invalidated_at'] or batch['preview_hash'] != body.preview_hash:
        fail('review_changed')
    if batch['accepted_at']:
        return public(batch)
    recovery.named(actor)
    recent = await latest(db, identifier)
    if not recent or recent['id'] != batch['id'] or batch['expires_at'] <= fifo.now():
        fail('review_changed')
    # Also protect still-valid previews issued before the new guard existed.
    await guard_unseen(db, identifier, batch['include_unseen'])
    if first:
        if batch['first_approved_at']:
            return public(batch)
        approved = await one(db, """UPDATE stocktake_acceptances SET first_approved_at=clock_timestamp(),
            first_approved_by=:actor,require_second=true WHERE id=:id RETURNING *""", actor=actor,id=batch['id'])
        await recovery.event(db,identifier,batch['id'],'first_approval',actor)
        return public(approved)
    if not batch['first_approved_at']:
        fail('first_approval')
    if actor == batch['first_approved_by']:
        fail('different_approver',403)
    await recovery.start_backup(db,head,batch['id'])
    movements = []
    effects = []
    for row in batch['plan']['changes']:
        try:
            prepared = await candidate(db, head, batch['id'], row, batch['prepared_by'])
            if prepared['preview_hash'] != row['hash']:
                fail('review_changed')
            before = await recovery.state(db,row['product_id'],head['warehouse_id'])
            result = await stock_adjustments.apply(db, prepared['id'], StockAdjustmentApply(
                preview_hash=row['hash'], confirmed=body.confirmed, quantities_verified=body.confirmed,
                costs_documented=body.confirmed), commit=False)
        except fifo.FifoError as error:
            raise HTTPException(409, detail={'code':'stocktake_review_changed','reason':error.code,'sku':row['sku']}) from None
        movements.append({'key':row['key'],'adjustment_id':result['adjustment_id'],'movement_id':result['movement_id']})
        after = await recovery.state(db,row['product_id'],head['warehouse_id'])
        effects.append({**movements[-1], **{k:row[k] for k in ('product_id','sku','name','unit')},
            'from_qty':row['target'],'to_qty':row['expected'],'before':before,'after_hash':fifo.digest(after),
            'started_tracking':after['tracking'] if not before['tracking'] else None})
    await recovery.finish_backup(db,identifier,effects)
    final = {'applied':len(movements),'exceptions':len(batch['plan']['exceptions']),'movements':movements}
    result = await one(db, """UPDATE stocktake_acceptances SET accepted_at=clock_timestamp(),accepted_by=:actor,
        result=CAST(:result AS jsonb) WHERE id=:id RETURNING *""", actor=actor,id=body.preview_id,result=json.dumps(final))
    await recovery.event(db,identifier,body.preview_id,'accept',actor)
    return public(result)
