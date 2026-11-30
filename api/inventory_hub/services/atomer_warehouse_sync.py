"""Durable cutover and movement journal for the optional All4Net connector."""
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import BigInteger, column, func, or_, select, values

from inventory_hub.adapters import atomer_warehouse as source
from inventory_hub.adapters.atomer_warehouse import WarehouseError
from inventory_hub.atomer_inventory_models import AtomerInventoryProfile, AtomerInventoryRun
from inventory_hub.atomer_warehouse_models import AtomerWarehouseEvent as Event, AtomerWarehouseSync as Sync
from inventory_hub.db_models import MovementType, Product, Supplier
from inventory_hub.db_models_ext import StockBalance, StockMovement
from inventory_hub.services import atomer_inventory, fifo, stock_tracking

PREVIEW_AGE = timedelta(minutes=15)
POLL = timedelta(seconds=45)
IMPORT_REF = 'atomer_fiscal_issue'
MARKER = 'HUB-STOCK-'
OPEN_RECEIPT = ('sending', 'uncertain')


def evidence_stamp(value):
    return value.isoformat() if value else None


async def state_for(db, supplier_code):
    return await db.scalar(select(Sync).join(Supplier, Supplier.id == Sync.supplier_id)
                           .where(Supplier.code == supplier_code))


async def status(db, supplier_code, configured):
    state = await state_for(db, supplier_code)
    if state is None:
        return {'configured': configured, 'revision': 0, 'enabled': False}
    records = await db.execute(select(Event.direction, Event.status, func.count())
        .where(Event.supplier_id == state.supplier_id).group_by(Event.direction, Event.status))
    events = {f'{direction}_{kind}': count for direction, kind, count in records}
    recent = (await db.scalars(select(Event).where(Event.supplier_id == state.supplier_id)
        .order_by(Event.updated_at.desc(), Event.source_id.desc()).limit(20))).all()
    return {'configured': configured, 'revision': state.revision, 'enabled': state.enabled,
        'remote_warehouse_id': state.remote_warehouse_id, 'prepared_at': evidence_stamp(state.prepared_at),
        'activatable': bool(not state.enabled and state.prepared_at and fifo.now() - state.prepared_at < PREVIEW_AGE
                            and state.scope), 'last_checked_at': evidence_stamp(state.last_checked_at),
        'last_error': state.last_error, 'included': len(state.scope), 'omitted': state.omitted,
        'counts': events, 'events': [{'direction': r.direction, 'source_id': str(r.source_id),
            'document_id': str(r.document_id) if r.document_id else None, 'code': r.payload['code'],
            'status': r.status, 'reason': r.reason} for r in recent]}


async def opening_candidates(db, supplier_code, run_id, codes):
    supplier, warehouse, profile = await atomer_inventory.active_profile(db, supplier_code)
    run = await db.get(AtomerInventoryRun, run_id)
    if (run is None or run.supplier_id != supplier.id or run.warehouse_id != warehouse.id
            or run.profile_revision != profile.revision or run.document.get('scope') == 'all_linked'):
        raise WarehouseError('invalid_baseline')
    selected = set(codes)
    rows = {r['code']: r for r in run.document['rows'] if r['status'] in ('ready', 'unchanged') and r['product_id']
            and (not selected or r['code'] in selected)}
    if not rows or selected - rows.keys():
        raise WarehouseError('invalid_baseline')
    return supplier, warehouse, profile, rows


async def balances(db, warehouse_id, product_ids, *, lock=False):
    rows = {}
    for start in range(0, len(product_ids), 500):
        statement = select(Product, StockBalance, stock_tracking.confirmed_stock().label('tracked')).join(
            StockBalance, StockBalance.product_id == Product.id).where(
            StockBalance.warehouse_id == warehouse_id, Product.id.in_(product_ids[start:start + 500]))
        if lock:
            statement = statement.with_for_update(of=StockBalance)
        rows.update((p.id, (p, balance, tracked)) for p, balance, tracked in await db.execute(statement))
    return rows


def card_matches(candidate, local):
    if local is None:
        return False
    product, _, tracked = local
    return (tracked and product.is_active and product.item_type == 'stock'
            and product.sku == candidate['sku'] and product.stock_unit == candidate['unit'])


async def prepare(db, supplier, warehouse, profile, rows, remote_id, checkpoint, cards, revision, actor):
    # Lock the inventory profile even on the first prepare, before a sync row exists.
    revision_now = await db.scalar(select(AtomerInventoryProfile.revision)
        .where(AtomerInventoryProfile.supplier_id == supplier.id).with_for_update())
    if profile.revision != revision_now:
        raise WarehouseError('profile_changed')
    state = await db.get(Sync, supplier.id, with_for_update=True, populate_existing=True)
    if (state.revision if state else 0) != revision or (state and state.enabled):
        raise WarehouseError('profile_changed')
    uncertain = await db.scalar(select(Event.source_id).where(Event.supplier_id == supplier.id,
        Event.direction == 'outbound', Event.status.in_(OPEN_RECEIPT)).limit(1))
    if uncertain is not None:
        raise WarehouseError('receipt_unresolved')
    locals_by_id = await balances(db, warehouse.id, sorted({r['product_id'] for r in rows.values()}))
    by_code = {}
    for card in cards:
        by_code.setdefault(card.code, []).append(card)
    scope, omitted = {}, Counter()
    for code, row in rows.items():
        local = locals_by_id.get(row['product_id'])
        matches = by_code.get(code, [])
        if not card_matches(row, local) or len(matches) != 1 or matches[0].unit != row['unit']:
            omitted['identity'] += 1
        elif matches[0].quantity < 0 or matches[0].quantity != local[1].qty_on_hand:
            omitted['quantity'] += 1
        else:
            card, balance = matches[0], local[1]
            scope[code] = {'product_id': row['product_id'], 'sku': row['sku'], 'unit': row['unit'],
                           'card_id': card.id, 'quantity': fifo.number(card.quantity), 'last_id': balance.last_movement_id or 0}
    if state is None:
        state = Sync(supplier_id=supplier.id)
        db.add(state)
    state.warehouse_id, state.remote_warehouse_id = warehouse.id, remote_id
    state.inventory_revision, state.revision, state.enabled = profile.revision, revision + 1, False
    state.scope, state.omitted, state.remote_cursor = scope, dict(omitted), checkpoint
    state.prepared_at, state.next_check_at, state.last_error, state.actor = fifo.now(), None, None, actor
    await db.flush()
    return state


async def switch(db, supplier_code, revision, enabled, actor):
    supplier_id = await db.scalar(select(Supplier.id).where(Supplier.code == supplier_code))
    state = await db.get(Sync, supplier_id, with_for_update=True, populate_existing=True) if supplier_id else None
    if state is None or state.revision != revision:
        raise WarehouseError('profile_changed')
    if enabled and not state.enabled:
        if not state.scope or not state.prepared_at or fifo.now() - state.prepared_at >= PREVIEW_AGE:
            raise WarehouseError('invalid_baseline')
        profile = await db.get(AtomerInventoryProfile, supplier_id)
        if not profile.enabled or profile.revision != state.inventory_revision:
            raise WarehouseError('profile_changed')
        local = await balances(db, state.warehouse_id, sorted(row['product_id'] for row in state.scope.values()), lock=True)
        for row in state.scope.values():
            found = local.get(row['product_id'])
            if (not card_matches(row, found) or fifo.number(found[1].qty_on_hand) != row['quantity']
                    or (found[1].last_movement_id or 0) != row['last_id']):
                raise WarehouseError('baseline_changed')
    if enabled != state.enabled or not enabled and state.prepared_at is not None:
        state.enabled, state.revision, state.actor = enabled, state.revision + 1, actor
        state.next_check_at = fifo.now() if enabled else None
        if not enabled:
            state.prepared_at = None
    await db.flush()
    return state


def key(state, direction, source_id):
    return state.remote_warehouse_id, direction, source_id


def update(row, status, reason=None, *, document=None, movement=None):
    row.status, row.reason, row.updated_at = status, reason, fifo.now()
    if document is not None:
        row.document_id = document
    if movement is not None:
        row.movement_id = movement


async def record(db, state, direction, source_id, product_id, payload, *, reason=None, document=None):
    fingerprint = fifo.digest(payload)
    row = await db.get(Event, key(state, direction, source_id))
    if row is not None:
        if row.fingerprint != fingerprint:
            update(row, 'blocked', 'atomer_warehouse_document_changed')
        return row
    row = Event(remote_warehouse_id=state.remote_warehouse_id, direction=direction, source_id=source_id,
        supplier_id=state.supplier_id, sync_revision=state.revision, product_id=product_id,
        payload=payload, fingerprint=fingerprint, marker=MARKER + uuid4().hex if direction == 'outbound' and not reason else None,
        document_id=document, status='blocked' if reason else 'queued', reason=reason,
        created_at=fifo.now(), updated_at=fifo.now())
    db.add(row)
    await db.flush()
    return row


def receipt_matches(row, document, warehouse):
    if (document is None or document.head.kind != 'receipt' or document.reference != row.marker
            or document.head.note != row.marker or len(document.movements) != 1):
        return False
    line = document.movements[0]
    return (line.warehouse == warehouse and line.code == row.payload['code'] and line.unit == row.payload['unit']
            and line.quantity == Decimal(row.payload['quantity']))


async def ingest(db, state, profile, checkpoint, documents):
    newest = max((doc.head.id for doc in documents), default=state.remote_cursor)
    if checkpoint != newest or checkpoint < state.remote_cursor:
        raise WarehouseError('incomplete')
    for doc in sorted(documents, key=lambda item: item.head.id):
        if doc.head.id <= state.remote_cursor:
            continue
        if doc.reference.startswith(MARKER):
            outbound = await db.scalar(select(Event).where(Event.marker == doc.reference,
                Event.remote_warehouse_id == state.remote_warehouse_id))
            if outbound and receipt_matches(outbound, doc, profile.source_warehouse):
                update(outbound, 'applied', document=doc.head.id)
                continue
            if outbound:
                update(outbound, 'blocked', 'atomer_warehouse_receipt_conflict')
        for line in sorted(doc.movements, key=lambda item: item.id):
            mapped = state.scope.get(line.code)
            if line.warehouse != profile.source_warehouse or mapped is None:
                continue
            reason = 'atomer_warehouse_remote_movement_review' if doc.head.kind != 'issue' else None
            if line.unit != mapped['unit']:
                reason = 'atomer_warehouse_card_identity'
            await record(db, state, 'inbound', line.id, mapped['product_id'],
                {'code': line.code, 'unit': line.unit, 'quantity': fifo.number(line.quantity), 'document': doc.head.id},
                reason=reason, document=doc.head.id)
    state.remote_cursor = checkpoint


def hub_movements(state):
    return select(StockMovement).where(StockMovement.warehouse_id == state.warehouse_id,
        or_(StockMovement.reference_type.is_(None), StockMovement.reference_type != IMPORT_REF))


async def queue_receipts(db, state):
    cutover = values(column('product_id', BigInteger), column('last_id', BigInteger), name='cutover').data(
        [(r['product_id'], r['last_id']) for r in state.scope.values()])
    by_product = {row['product_id']: (code, row) for code, row in state.scope.items()}
    known = select(Event.source_id).where(Event.remote_warehouse_id == state.remote_warehouse_id,
        Event.direction == 'outbound', Event.source_id == StockMovement.id).exists()
    movements = (await db.scalars(hub_movements(state).join(cutover,
        (StockMovement.product_id == cutover.c.product_id) & (StockMovement.id > cutover.c.last_id))
        .where(~known).order_by(StockMovement.id).limit(40))).all()
    for movement in movements:
        code, mapped = by_product[movement.product_id]
        reason = None
        if movement.movement_type != MovementType.RECEIVING_IN or movement.quantity <= 0:
            reason = 'atomer_warehouse_local_movement_review'
        elif movement.unit_cost is None or movement.unit_cost < 0:
            reason = 'atomer_warehouse_cost_missing'
        await record(db, state, 'outbound', movement.id, movement.product_id,
            {'code': code, 'unit': mapped['unit'], 'quantity': fifo.number(movement.quantity),
             'unit_cost': fifo.number(movement.unit_cost)}, reason=reason)


async def product_blockers(db, state, event):
    return set(await db.scalars(select(Event.status).distinct().where(Event.remote_warehouse_id == state.remote_warehouse_id,
        Event.sync_revision == state.revision, Event.supplier_id == state.supplier_id,
        Event.product_id == event.product_id, Event.status.in_(('blocked', 'uncertain', 'sending')),
        or_(Event.direction != event.direction, Event.source_id != event.source_id))))


async def book_issue(db, state, event, warehouse_code):
    mapped = state.scope.get(event.payload['code'])
    if mapped is None or mapped['product_id'] != event.product_id:
        raise WarehouseError('card_identity')
    product, warehouse, balance = await fifo._product_scope(db, product_id=event.product_id,
                                                            warehouse_code=warehouse_code, lock=True)
    if (not balance or product.sku != mapped['sku'] or product.stock_unit != mapped['unit']
            or not await stock_tracking.is_confirmed(db, product.id, warehouse.id)):
        raise WarehouseError('card_identity')
    # Native issues may correspond to sales already booked in Hub. A change
    # outside the connector's known Hub receipts requires review of this SKU.
    competing = await db.scalar(hub_movements(state).with_only_columns(StockMovement.id).where(
        StockMovement.product_id == product.id, StockMovement.id > mapped['last_id'],
        StockMovement.movement_type != MovementType.RECEIVING_IN).limit(1))
    blockers = await product_blockers(db, state, event)
    if competing is not None or 'blocked' in blockers:
        raise WarehouseError('local_movement_review')
    if blockers:
        return
    quantity = -Decimal(event.payload['quantity'])
    if quantity <= 0 or quantity > balance.qty_available:
        raise WarehouseError('quantity_committed')
    source.check_quantity(quantity, product.stock_unit)
    line = f'{state.remote_warehouse_id}:{event.source_id}'
    plan = await fifo.plan_issue(db, balance, [{'line_key': line, 'quantity': quantity}], lock=True)
    if plan is None:
        raise fifo.FifoError('fifo_cutover_required')
    movement = StockMovement(product_id=product.id, warehouse_id=warehouse.id,
        movement_type=MovementType.ADJUSTMENT_OUT, quantity=-quantity, reference_type=IMPORT_REF,
        reference_id=str(event.document_id), reference_source=line, idempotency_key=f'atomer-fiscal:{line}',
        created_by='atomer-warehouse-sync', created_at=fifo.now(), unit_cost_currency='EUR', fx_rate_to_eur=Decimal(1))
    await fifo.apply_issue(db, balance, movement, plan['allocations'])
    balance.last_movement_id, balance.last_movement_at = movement.id, movement.created_at
    update(event, 'applied', movement=movement.id)


def queue(state, direction, statuses):
    return select(Event).where(Event.supplier_id == state.supplier_id, Event.sync_revision == state.revision,
        Event.remote_warehouse_id == state.remote_warehouse_id, Event.direction == direction, Event.status.in_(statuses))
