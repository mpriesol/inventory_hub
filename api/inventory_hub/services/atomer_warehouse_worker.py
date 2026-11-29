"""An optional worker. A stored send may be verified again, never sent again."""
import asyncio
import logging
from decimal import Decimal

from sqlalchemy import select, text

from inventory_hub import database
from inventory_hub.adapters import atomer_warehouse as source
from inventory_hub.atomer_inventory_models import AtomerInventoryProfile
from inventory_hub.atomer_warehouse_models import AtomerWarehouseEvent as Event, AtomerWarehouseSync as Sync
from inventory_hub.database import get_session_context
from inventory_hub.db_models import MovementType, Supplier, Warehouse
from inventory_hub.db_models_ext import StockMovement
from inventory_hub.services import atomer_warehouse_credentials as credentials, atomer_warehouse_sync as service
from inventory_hub.services import fifo, stock_tracking

WORKER_LOCK = 691432368
logger = logging.getLogger(__name__)


async def portal(warehouse_id, name, action):
    return await asyncio.to_thread(source.call, credentials.load(), warehouse_id, name, action)


async def active(db, supplier_id, revision, *, lock=False):
    state = await db.get(Sync, supplier_id, with_for_update=lock, populate_existing=True)
    if not state or not state.enabled or state.revision != revision:
        return None
    profile = await db.get(AtomerInventoryProfile, supplier_id, populate_existing=True)
    supplier = await db.get(Supplier, supplier_id)
    warehouse = await db.get(Warehouse, state.warehouse_id)
    if (not profile or not profile.enabled or profile.revision != state.inventory_revision
            or profile.warehouse_id != state.warehouse_id or not supplier or not supplier.is_active
            or not warehouse or not warehouse.is_active):
        raise source.WarehouseError('profile_changed')
    return state, profile, warehouse


async def process_issues(db, state, warehouse):
    rows = (await db.scalars(service.queue(state, 'inbound', ('queued',))
        .order_by(Event.document_id, Event.source_id).limit(40))).all()
    for row in rows:
        try:
            async with db.begin_nested():
                await service.book_issue(db, state, row, warehouse.code)
        except (source.WarehouseError, fifo.FifoError) as error:
            service.update(row, 'blocked', error.code)


async def claim_receipt(db, state, warehouse):
    rows = (await db.scalars(service.queue(state, 'outbound', ('queued',)).order_by(Event.source_id).limit(40))).all()
    for row in rows:
        blockers = await service.product_blockers(db, state, row)
        if 'blocked' in blockers:
            service.update(row, 'blocked', 'atomer_warehouse_product_review')
        if blockers:
            continue
        try:
            product, _, balance = await fifo._product_scope(db, product_id=row.product_id, warehouse_code=warehouse.code, lock=True)
            mapped = state.scope.get(row.payload['code'])
            if (not mapped or product.sku != mapped['sku'] or product.stock_unit != mapped['unit'] or not balance
                    or not await stock_tracking.is_confirmed(db, product.id, state.warehouse_id)):
                raise source.WarehouseError('card_identity')
            uncertain_local = await db.scalar(service.hub_movements(state).with_only_columns(StockMovement.id)
                .where(StockMovement.product_id == product.id, StockMovement.id > mapped['last_id'],
                       StockMovement.movement_type != MovementType.RECEIVING_IN).limit(1))
            if uncertain_local is not None:
                raise source.WarehouseError('local_movement_review')
            source.check_quantity(Decimal(row.payload['quantity']), row.payload['unit'])
        except (source.WarehouseError, fifo.FifoError) as error:
            service.update(row, 'blocked', error.code)
            continue
        service.update(row, 'sending')
        return service.key(state, 'outbound', row.source_id), row.marker, row.payload.copy()
    return None


def send(driver, marker, payload):
    recovered = driver.find_receipt(marker)
    if recovered is not None:
        return recovered
    return driver.submit_receipt(marker, payload['code'], payload['unit'],
                                 Decimal(payload['quantity']), Decimal(payload['unit_cost']))


async def deliver(job, remote, name, *, recover, sessions, access):
    key, marker, payload = job
    try:
        received = await access(remote, name, lambda driver: driver.find_receipt(marker) if recover else send(driver, marker, payload))
        problem = 'atomer_warehouse_receipt_unconfirmed' if received is None else None
    except source.WarehouseError as error:
        received, problem = None, error.code
    async with sessions() as db:
        row = await db.get(Event, key, with_for_update=True)
        if row and row.status in service.OPEN_RECEIPT:
            if service.receipt_matches(row, received, name):
                service.update(row, 'applied', document=received.head.id)
            elif received is not None:
                service.update(row, 'blocked', 'atomer_warehouse_receipt_conflict')
            else:
                service.update(row, 'uncertain', problem)


async def process(supplier_id, revision, *, sessions=get_session_context, access=portal):
    async with sessions() as db:
        loaded = await active(db, supplier_id, revision)
        if not loaded:
            return
        state, profile, _ = loaded
        remote, name, after = state.remote_warehouse_id, profile.source_warehouse, state.remote_cursor
    checkpoint, documents = await access(remote, name, lambda driver: driver.changes(after))
    async with sessions() as db:
        loaded = await active(db, supplier_id, revision, lock=True)
        if not loaded:
            return
        state, profile, warehouse = loaded
        await service.ingest(db, state, profile, checkpoint, documents)
        await service.queue_receipts(db, state)
        await process_issues(db, state, warehouse)
        pending = await db.scalar(service.queue(state, 'outbound', service.OPEN_RECEIPT)
                                   .order_by(Event.updated_at, Event.source_id).limit(1))
        recovery = (service.key(state, 'outbound', pending.source_id), pending.marker, pending.payload.copy()) if pending else None
        state.last_checked_at, state.last_error = fifo.now(), None
    if recovery:
        await deliver(recovery, remote, name, recover=True, sessions=sessions, access=access)
    async with sessions() as db:
        loaded = await active(db, supplier_id, revision, lock=True)
        if not loaded:
            return
        state, _, warehouse = loaded
        outgoing = await claim_receipt(db, state, warehouse)
    # A send claimed before disable may finish. Its audit is committed even
    # after switching to Hub-only. All subsequent claims require an active row.
    if outgoing:
        await deliver(outgoing, remote, name, recover=False, sessions=sessions, access=access)


async def cycle():
    if database._engine is None:
        await database.init_db()
    async with database._engine.connect() as connection:
        locked = await connection.scalar(text('SELECT pg_try_advisory_lock(:key)'), {'key': WORKER_LOCK})
        await connection.commit()
        if not locked:
            return False
        try:
            async with get_session_context() as db:
                state = await db.scalar(select(Sync).where(Sync.enabled.is_(True), Sync.next_check_at <= fifo.now())
                    .order_by(Sync.next_check_at, Sync.supplier_id).limit(1).with_for_update())
                if not state:
                    return False
                state.next_check_at = fifo.now() + service.POLL
                supplier_id, revision = state.supplier_id, state.revision
            try:
                await process(supplier_id, revision)
            except source.WarehouseError as error:
                async with get_session_context() as db:
                    state = await db.get(Sync, supplier_id, with_for_update=True)
                    if state and state.enabled and state.revision == revision:
                        state.last_error = error.code
                logger.warning('Atomer warehouse synchronization did not finish (%s)', error.code)
            return True
        finally:
            await connection.execute(text('SELECT pg_advisory_unlock(:key)'), {'key': WORKER_LOCK})
            await connection.commit()


async def run():
    while True:
        try:
            worked = await cycle()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # Browser/network exceptions can include unrelated private content.
            logger.warning('Atomer warehouse worker unavailable (%s)', type(error).__name__)
            worked = False
        await asyncio.sleep(1 if worked else 10)
