"""Read-only Atomer collector. A single DB session lock covers the remote request."""
import asyncio
import logging
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select, text

from inventory_hub import database
from inventory_hub.adapters import atomer_orders as source
from inventory_hub.atomer_order_export_models import AtomerOrderExportRun as Run
from inventory_hub.database import get_session_context
from inventory_hub.services import atomer_order_credentials as credentials, atomer_order_exports as service

WORKER_LOCK = 691432366
logger = logging.getLogger(__name__)
ACCESS_ERRORS = {
    'atomer_order_credentials_not_configured', 'atomer_order_credentials_unavailable',
    'atomer_orders_credentials_missing', 'atomer_orders_authentication_failed',
    'atomer_orders_wrong_shop', 'atomer_orders_unexpected_page', 'atomer_orders_interrupted',
}
SOURCE_ERRORS = ACCESS_ERRORS | {
    'atomer_orders_invalid_window', 'atomer_orders_incomplete', 'atomer_orders_timeout',
    'atomer_orders_too_large', 'atomer_orders_source_unavailable', 'atomer_orders_invalid_export',
    'atomer_orders_xml_action_missing',
}


async def claim(db):
    state = await service.locked_settings(db)
    await service.prune(db)
    # We hold the session lock outside this transaction, so nobody can still own this fetch.
    interrupted = await db.scalar(select(Run).where(Run.status == 'fetching').limit(1))
    if interrupted:
        service.fail(interrupted, 'atomer_orders_interrupted')
        service.pause(state, interrupted.error)
    timestamp = service.now()
    if state.enabled and not state.paused_reason and state.next_run_at and state.next_run_at <= timestamp:
        day = timestamp.astimezone(service.LOCAL).date()
        try:
            await service.queue_locked(db, state, request_id=uuid5(NAMESPACE_URL, f'atomer-orders/daily/{day}/{state.revision}'),
                                       trigger='daily', window='since_checkpoint', receipt_run_id=None, actor='scheduler',
                                       automatic=True)
        except (credentials.AtomerOrderCredentialsError, service.OrderExportError) as exc:
            if exc.code not in ACCESS_ERRORS:
                raise
            service.pause(state, exc.code)
        else:
            state.next_run_at = service.next_midnight(day)
    row = await db.scalar(select(Run).where(Run.status == 'queued').order_by(Run.created_at, Run.id).limit(1))
    if row is None:
        return None
    if state.paused_reason or (row.automatic and not state.enabled):
        service.fail(row, state.paused_reason or 'atomer_orders_disabled')
        return None
    row.status, row.started_at = 'fetching', service.now()
    return row.id, row.date_from, row.date_to


def collect(date_from, date_to):
    login = credentials.load()
    access = {'username': login.username, 'password': login.password.get_secret_value()}
    return source.download_orders(access, date_from, date_to)


async def process(job):
    identifier, date_from, date_to = job
    try:
        result = await asyncio.to_thread(collect, date_from, date_to)
        async with get_session_context() as db:
            state = await service.locked_settings(db)
            row = await db.get(Run, identifier)
            if row.status == 'fetching':
                await service.finish(db, row, state, result)
        return
    except (credentials.AtomerOrderCredentialsError, source.AtomerOrderSourceError, service.OrderExportError) as exc:
        code = exc.code if exc.code in SOURCE_ERRORS else 'atomer_orders_source_unavailable'
    except Exception:
        # Exceptions from browsers, XML or drivers may contain personal information.
        code = 'atomer_orders_source_unavailable'
    async with get_session_context() as db:
        state = await service.locked_settings(db)
        row = await db.get(Run, identifier)
        if row.status == 'fetching':
            service.fail(row, code)
            if code in ACCESS_ERRORS:
                service.pause(state, code)
    logger.warning('Atomer order collection failed (%s)', code)


async def cycle():
    if database._engine is None:
        await database.init_db()
    async with database._engine.connect() as connection:
        locked = await connection.scalar(text('SELECT pg_try_advisory_lock(:key)'), {'key': WORKER_LOCK})
        if not locked:
            return False
        await connection.commit()
        try:
            async with get_session_context() as db:
                job = await claim(db)
            if job:
                await process(job)
            return job is not None
        finally:
            await connection.execute(text('SELECT pg_advisory_unlock(:key)'), {'key': WORKER_LOCK})
            await connection.commit()


async def run():
    while True:
        try:
            worked = await cycle()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning('Atomer order worker unavailable (%s)', type(exc).__name__)
            worked = False
        await asyncio.sleep(1 if worked else 10)
