"""Lossless inventory backups and audited reversal of the exact accepted FIFO effects."""
import json
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import uuid5

from fastapi import HTTPException
from sqlalchemy import select, text

from inventory_hub.db_models import MovementType
from inventory_hub.db_models_ext import StockMovement
from inventory_hub.fifo_models import FifoAllocation, FifoState
from inventory_hub.services import fifo, stock_tracking
from inventory_hub.services.stocktakes import fail, one


def named(actor):
    if not actor.startswith('user:'):
        fail('named_approver', 403)


async def event(db, identifier, request_id, action, actor):
    revision = await db.scalar(text('UPDATE stocktakes SET revision=revision+1 WHERE id=:id RETURNING revision'), {'id':identifier})
    await db.execute(text("""INSERT INTO stocktake_events(stocktake_id,request_id,event_no,payload,actor)
        VALUES (:id,:rid,:number,CAST(:payload AS jsonb),:actor)"""),
        {'id':identifier,'rid':uuid5(request_id,action),'number':revision,
         'payload':json.dumps({'action':action,'preview_id':str(request_id)}),'actor':actor})


async def start_backup(db, head, acceptance_id):
    # One database snapshot for all scoped cards, including unchanged and excluded rows.
    await db.execute(text("""INSERT INTO stocktake_backups(stocktake_id,acceptance_id,baseline)
        SELECT :id,:aid,coalesce(jsonb_agg(jsonb_build_object('key',l.line_key,'sku',l.sku,'name',l.name,
            'ean',l.ean,'unit',l.unit,'opening',CASE WHEN l.product_id IS NOT NULL THEN l.expected::text END,'counted',l.counted::text,
            'before',CASE WHEN t.product_id IS NOT NULL THEN coalesce(b.qty_on_hand,0)::text END)
            ORDER BY l.line_key),'[]'::jsonb)
        FROM stocktake_lines l LEFT JOIN stock_tracking t ON t.product_id=l.product_id AND t.warehouse_id=:wh
        LEFT JOIN stock_balances b ON b.product_id=l.product_id AND b.warehouse_id=:wh
        WHERE l.stocktake_id=:id AND l.resolved_key IS NULL"""),
        {'id':head['id'],'aid':acceptance_id,'wh':head['warehouse_id']})


async def state(db, pid, wh):
    # Decode SQL numerics as decimal strings. Large historical costs must survive a JSON round trip.
    raw = await db.scalar(text("""SELECT jsonb_build_object(
        'balance',(SELECT to_jsonb(b)-'updated_at'-'created_at' FROM stock_balances b
                   WHERE b.product_id=:p AND b.warehouse_id=:w),
        'tracking',(SELECT to_jsonb(t) FROM stock_tracking t WHERE t.product_id=:p AND t.warehouse_id=:w),
        'fifo',(SELECT to_jsonb(s) FROM fifo_states s WHERE s.product_id=:p AND s.warehouse_id=:w),
        'last',(SELECT max(id) FROM stock_movements WHERE product_id=:p AND warehouse_id=:w),
        'layers',(SELECT coalesce(jsonb_agg(jsonb_build_array(id,quantity_remaining::text,cost_revision,unit_cost::text,
                  cost_status,stock_status,root_cost_layer_id,physical_received_at) ORDER BY id),'[]')
                  FROM fifo_layers WHERE product_id=:p AND warehouse_id=:w),
        'commitments',(SELECT coalesce(jsonb_agg(id ORDER BY id),'[]') FROM reservations
                  WHERE product_id=:p AND warehouse_id=:w AND status IN ('reserved','backorder'))
        )::text"""), {'p':pid,'w':wh})
    return json.loads(raw, parse_float=str)


async def finish_backup(db, identifier, effects):
    await db.execute(text('UPDATE stocktake_backups SET effects=CAST(:data AS jsonb) WHERE stocktake_id=:id'),
                     {'id':identifier,'data':json.dumps(effects)})


async def backup(db, identifier):
    return await one(db, """SELECT stocktake_id,acceptance_id,captured_at,baseline,
        coalesce((SELECT jsonb_agg(jsonb_build_object('sku',e->'sku','name',e->'name','unit',e->'unit',
          'from_qty',e->'from_qty','to_qty',e->'to_qty') ORDER BY ord)
          FROM jsonb_array_elements(b.effects) WITH ORDINALITY AS effect(e,ord)),'[]') AS changes,
        (SELECT to_jsonb(r) FROM stocktake_restores r WHERE r.stocktake_id=b.stocktake_id
         ORDER BY (r.approved_at IS NOT NULL) DESC,r.prepared_at DESC LIMIT 1) AS restore
        FROM stocktake_backups b WHERE stocktake_id=:id""",id=identifier)


async def locked_backup(db, identifier):
    data = await one(db, """SELECT b.*,s.warehouse_id,w.code AS warehouse_code FROM stocktakes s
        JOIN stocktake_backups b ON b.stocktake_id=s.id JOIN warehouses w ON w.id=s.warehouse_id
        WHERE s.id=:id FOR UPDATE OF s""",id=identifier)
    if not data:
        fail('no_backup',404)
    return data


async def verify_effect(db, batch, effect):
    product, _, balance = await fifo._product_scope(db, product_id=effect['product_id'],
        warehouse_code=batch['warehouse_code'],lock=True)
    observed = await state(db,product.id,batch['warehouse_id'])
    if (balance is None or product.sku != effect['sku'] or product.stock_unit != effect['unit'] or
            fifo.digest(observed) != effect['after_hash']):
        raise fifo.FifoError('stocktake_restore_changed')
    return balance


async def review_restore(db, identifier, request_id, actor):
    named(actor)
    batch = await locked_backup(db,identifier)
    existing = await one(db,'SELECT * FROM stocktake_restores WHERE id=:id',id=request_id)
    if existing:
        if existing['stocktake_id'] != identifier or existing['prepared_by'] != actor:
            fail('request_conflict')
        return existing
    completed = await one(db,'SELECT * FROM stocktake_restores WHERE stocktake_id=:id AND approved_at IS NOT NULL',id=identifier)
    if completed:
        return completed
    plan = []
    for effect in batch['effects']:
        row = {k:effect[k] for k in ('sku','name','unit','from_qty','to_qty')}
        try:
            await verify_effect(db,batch,effect)
        except fifo.FifoError as error:
            row['blocked'] = error.code
        plan.append(row)
    digest = fifo.digest({'backup':str(batch['acceptance_id']),'request':str(request_id),'plan':plan})
    return await one(db,"""INSERT INTO stocktake_restores(id,stocktake_id,prepared_by,expires_at,preview_hash,plan)
        VALUES (:rid,:id,:actor,:expires,:digest,CAST(:plan AS jsonb)) RETURNING *""",rid=request_id,id=identifier,
        actor=actor,expires=fifo.now()+timedelta(minutes=30),digest=digest,plan=json.dumps(plan))


def reversal(batch, effect, actor, suffix, quantity):
    return StockMovement(idempotency_key=f"stocktake-restore:{batch['acceptance_id']}:{effect['product_id']}:{suffix}",
        product_id=effect['product_id'],warehouse_id=batch['warehouse_id'],
        movement_type=MovementType.ADJUSTMENT_IN if quantity>0 else MovementType.ADJUSTMENT_OUT,
        quantity=quantity,unit_cost_currency='EUR',fx_rate_to_eur=Decimal(1),
        reference_type='stocktake_restore',reference_id=str(batch['stocktake_id']),
        reference_source=effect['adjustment_id'],notes='Obnova stavu pred prijatím inventúry',created_by=actor,created_at=fifo.now())


async def undo_movement(db, batch, effect, balance, actor):
    original = await db.get(StockMovement,effect['movement_id'])
    move = reversal(batch,effect,actor,'count',-original.quantity)
    layers = {layer.id:layer for layer in await fifo._layers(db,balance,lock=True)}
    if original.quantity > 0:
        # A surplus created this particular layer. Consuming older FIFO stock would change its cost.
        layer = next((item for item in layers.values() if item.receipt_movement_id == original.id),None)
        if layer is None or layer.quantity_remaining != original.quantity:
            fail('restore_changed')
        await fifo.apply_issue(db,balance,move,[{'layer_id':layer.id,'quantity':fifo.number(original.quantity),
            'quantity_before':fifo.number(layer.quantity_remaining),'unit_cost':fifo.number(layer.unit_cost),
            'cost_status':layer.cost_status,'cost_revision':layer.cost_revision,
            'total_cost':fifo.number(fifo.allocation_cost(layer.quantity_remaining,original.quantity,layer.unit_cost))}])
    else:
        # Restore the original receipt lots in place, retaining their FIFO order, source and cost.
        allocations = (await db.scalars(select(FifoAllocation).where(FifoAllocation.issue_movement_id==original.id)
            .order_by(FifoAllocation.sequence).with_for_update())).all()
        if sum((a.quantity for a in allocations),fifo.ZERO) != move.quantity:
            fail('restore_changed')
        for allocation in allocations:
            layer = layers.get(allocation.layer_id)
            if (not layer or allocation.returned_quantity or
                    layer.quantity_remaining + allocation.quantity != allocation.quantity_before):
                fail('restore_changed')
            layer.quantity_remaining += allocation.quantity
            allocation.returned_quantity += allocation.quantity
        balance.qty_on_hand += move.quantity
        fifo_state = await fifo.lock_state(db,balance)
        fifo_state.revision += 1
        await fifo.revalue(db,balance,fifo_state)
        move.total_cost,move.unit_cost = original.total_cost,original.unit_cost
        move.balance_after,move.avg_cost_after = balance.qty_on_hand,balance.avg_cost
        db.add(move)
        await db.flush()
    balance.last_movement_id,balance.last_movement_at = move.id,move.created_at
    return move.id


async def restore_registry(db, batch, effect, balance, actor):
    before = effect['before']
    saved = before['balance']
    moves = []
    if not before['tracking']:
        # The active registry is a current-state pointer. Its full original evidence
        # and the immutable closing movement are kept in the inventory backup.
        tracking = await stock_tracking.get(db,balance.product_id,balance.warehouse_id)
        if not tracking or tracking.source_type != 'stock_adjustment' or tracking.source_id != effect['adjustment_id']:
            fail('restore_changed')
        await stock_tracking.validate_start(db,balance)
        legacy = Decimal(saved['qty_on_hand']) if saved else fifo.ZERO
        if legacy:
            move = reversal(batch,effect,actor,'legacy',legacy)
            move.balance_after = legacy
            move.unit_cost = move.avg_cost_after = saved['avg_cost']
            move.total_cost = saved['total_value']
            db.add(move)
            await db.flush()
            balance.last_movement_id,balance.last_movement_at = move.id,move.created_at
            moves.append(move.id)
        await db.delete(tracking)
        balance.qty_on_hand = legacy
    old_state = before['fifo']
    current = await fifo.lock_state(db,balance)
    if current and not old_state:
        await db.delete(current)
    elif current and not before['tracking']:
        current.revision += 1
        current.activation_kind = old_state['activation_kind']
        current.activated_at = datetime.fromisoformat(old_state['activated_at'])
        current.cutover_id = old_state['cutover_id']
    if saved is None:
        await db.delete(balance)
    else:
        for field in ('avg_cost','total_value','last_purchase_price'):
            value = saved[field]
            setattr(balance,field,Decimal(value) if value is not None else None)
        balance.last_purchase_at = datetime.fromisoformat(saved['last_purchase_at']) if saved['last_purchase_at'] else None
    await db.flush()
    return moves


async def confirm_restore(db, identifier, body, actor):
    named(actor)
    if not body.confirmed:
        fail('confirmation',422)
    batch = await locked_backup(db,identifier)
    preview = await one(db,'SELECT * FROM stocktake_restores WHERE id=:rid AND stocktake_id=:id FOR UPDATE',
                        rid=body.preview_id,id=identifier)
    if not preview or preview['preview_hash'] != body.preview_hash:
        fail('review_changed')
    if preview['approved_at']:
        return preview
    if preview['prepared_by'] == actor:
        fail('different_approver',403)
    latest_id = await db.scalar(text("""SELECT id FROM stocktake_restores WHERE stocktake_id=:id
        ORDER BY (approved_at IS NOT NULL) DESC,prepared_at DESC LIMIT 1"""),{'id':identifier})
    if latest_id != preview['id'] or preview['expires_at'] <= fifo.now():
        fail('review_changed')
    if any(row.get('blocked') for row in preview['plan']):
        fail('restore_changed')
    movements = []
    for effect in batch['effects']:
        try:
            balance = await verify_effect(db,batch,effect)
            if effect['movement_id'] is not None:
                movements.append(await undo_movement(db,batch,effect,balance,actor))
            movements.extend(await restore_registry(db,batch,effect,balance,actor))
        except fifo.FifoError as error:
            raise HTTPException(409,detail={'code':'stocktake_restore_changed','sku':effect['sku'],'reason':error.code}) from None
    result = {'restored':len(batch['effects']),'movements':movements}
    await event(db,identifier,body.preview_id,'restore',actor)
    return await one(db,"""UPDATE stocktake_restores SET approved_by=:actor,approved_at=clock_timestamp(),
        result=CAST(:result AS jsonb) WHERE id=:rid RETURNING *""",actor=actor,result=json.dumps(result),rid=body.preview_id)
