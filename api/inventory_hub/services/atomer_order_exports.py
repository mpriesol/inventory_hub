"""Durable, private reads of native xTrek orders. No warehouse or order-ledger writes."""
from datetime import UTC, date, datetime, time, timedelta
import hashlib
import logging
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select, text

from inventory_hub.atomer_availability_models import AtomerAvailabilityRun
from inventory_hub.atomer_order_export_models import (
    AtomerOrderExportFile as Original, AtomerOrderExportRun as Run, AtomerOrderExportSettings as Settings,
)
from inventory_hub.services import atomer_order_credentials as credentials

LOCAL = ZoneInfo('Europe/Bratislava')
SETTINGS_LOCK = 691432266
RETENTION = timedelta(days=7)
logger = logging.getLogger(__name__)


class OrderExportError(Exception):
    def __init__(self, code, status=409):
        self.code, self.status = code, status
        super().__init__(code)


def now():
    return datetime.now(UTC)


def next_midnight(day: date):
    return datetime.combine(day + timedelta(days=1), time.min, tzinfo=LOCAL).astimezone(UTC)


def dto(run):
    return {
        'id': str(run.id), 'trigger': run.trigger, 'window': run.window, 'status': run.status,
        'receipt_run_id': run.receipt_run_id, 'date_from': run.date_from, 'date_to': run.date_to,
        'timezone': LOCAL.key, 'created_at': run.created_at, 'started_at': run.started_at,
        'completed_at': run.completed_at, 'error': run.error, 'order_count': run.order_count,
        'source_sha256': run.source_sha256, 'expires_at': run.expires_at,
        'download_available': bool(run.source_sha256 and run.expires_at and run.expires_at > now()),
    }


async def locked_settings(db):
    await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': SETTINGS_LOCK})
    state = await db.get(Settings, 1, populate_existing=True)
    if not state:
        state = Settings(id=1, revision=0, enabled=False, actor='system')
        db.add(state)
        await db.flush()
    return state


def recent():
    return select(Run).order_by(Run.created_at.desc(), Run.id.desc())


async def options(db):
    state = await db.get(Settings, 1)
    latest = await db.scalar(recent().limit(1))
    try:
        configured = credentials.status()['configured']
    except credentials.AtomerOrderCredentialsError:
        configured = False
    return {'enabled': bool(state and state.enabled), 'revision': state.revision if state else 0,
            'next_run_at': state.next_run_at if state else None, 'checkpoint_at': state.checkpoint_at if state else None,
            'paused_reason': state.paused_reason if state else None, 'credentials_configured': configured,
            'latest_run': dto(latest) if latest else None}


async def configure(db, *, expected_revision, enabled, actor):
    state = await locked_settings(db)
    if expected_revision != state.revision:
        raise OrderExportError('atomer_orders_revision_conflict')
    if enabled and not credentials.status()['configured']:
        raise OrderExportError('atomer_order_credentials_not_configured')
    if enabled and (not state.enabled or state.paused_reason or not state.next_run_at):
        state.next_run_at = now()
        if state.coverage_start is None:
            state.coverage_start = state.next_run_at.astimezone(LOCAL).date()
    if not enabled:
        state.next_run_at = None
    state.enabled, state.paused_reason, state.actor = enabled, None, actor
    state.revision += 1
    await db.flush()
    return await options(db)


async def check_receipt_scope(db, identifier):
    from inventory_hub.services.mixed_receiving import get_export_scope
    from fastapi import HTTPException
    preview = (await db.execute(select(AtomerAvailabilityRun.receiving_batch_id, AtomerAvailabilityRun.product_ids)
                               .where(AtomerAvailabilityRun.id == identifier,
                                      AtomerAvailabilityRun.trigger == 'receiving'))).one_or_none()
    if not preview or not preview.receiving_batch_id or not preview.product_ids:
        raise OrderExportError('atomer_orders_receipt_not_found', 404)
    try:
        scope = await get_export_scope(db, preview.receiving_batch_id)
    except HTTPException:
        raise OrderExportError('atomer_orders_receipt_not_found', 404) from None
    if set(preview.product_ids) != set(scope['product_ids']):
        raise OrderExportError('atomer_orders_receipt_not_found', 404)


async def queue_locked(db, state, *, request_id, trigger, window, receipt_run_id, actor, automatic):
    identifier = UUID(str(request_id))
    receipt = str(receipt_run_id) if receipt_run_id is not None else None
    previous = await db.get(Run, identifier)
    if previous:
        if (previous.trigger, previous.window, previous.receipt_run_id, previous.automatic) != (trigger, window, receipt, automatic):
            raise OrderExportError('atomer_orders_request_conflict')
        return previous
    if receipt:
        await check_receipt_scope(db, receipt)
    if state.paused_reason:
        raise OrderExportError('atomer_orders_paused')
    if not credentials.status()['configured']:
        raise OrderExportError('atomer_order_credentials_not_configured')
    timestamp = now()
    day = timestamp.astimezone(LOCAL).date()
    # Retain the first attempted day even if the first download fails for several days.
    if state.coverage_start is None:
        state.coverage_start = day
    first = state.checkpoint_at.astimezone(LOCAL).date() if state.checkpoint_at else state.coverage_start
    row = Run(id=identifier, trigger=trigger, window=window, receipt_run_id=receipt, automatic=automatic,
              actor=actor, status='queued', date_from=day if window == 'today' else min(first, day), date_to=day,
              created_at=timestamp)
    db.add(row)
    await db.flush()
    return row


async def enqueue(db, *, request_id, trigger, actor, window=None, receipt_run_id=None):
    window = window or ('today' if trigger == 'manual' else 'since_checkpoint')
    if (trigger not in ('manual', 'before_import', 'after_import') or window not in ('today', 'since_checkpoint')
            or (trigger != 'manual' and window != 'since_checkpoint') or (trigger == 'manual' and receipt_run_id)):
        raise OrderExportError('atomer_orders_invalid_request', 422)
    state = await locked_settings(db)
    return dto(await queue_locked(db, state, request_id=request_id, trigger=trigger, window=window,
                                  receipt_run_id=receipt_run_id, actor=actor, automatic=False))


async def enqueue_for_receipt_if_enabled(db, *, receipt_run_id, actor):
    # Optional collection never rolls back the caller's receiving or availability preview.
    try:
        async with db.begin_nested():
            state = await locked_settings(db)
            if not state.enabled or state.paused_reason or not credentials.status()['configured']:
                return None
            identifier = uuid5(NAMESPACE_URL, f'atomer-orders/before-import/{receipt_run_id}')
            return dto(await queue_locked(db, state, request_id=identifier, trigger='before_import',
                                          window='since_checkpoint', receipt_run_id=receipt_run_id, actor=actor, automatic=True))
    except Exception as exc:
        logger.warning('Optional Atomer order collection could not be queued (%s)', type(exc).__name__)
        return None


async def list_runs(db, *, receipt_run_id=None):
    query = recent()
    if receipt_run_id is not None:
        query = query.where(Run.receipt_run_id == str(receipt_run_id))
    return {'items': [dto(row) for row in await db.scalars(query.limit(100))]}


async def required(db, identifier):
    row = await db.get(Run, UUID(str(identifier)))
    if row is None:
        raise OrderExportError('atomer_orders_not_found', 404)
    return row


async def get_run(db, run_id):
    return dto(await required(db, run_id))


async def driver(db):
    # Avoid sending customer XML to SQLAlchemy statement/parameter logging, even with DB_ECHO.
    connection = await db.connection()
    return (await connection.get_raw_connection()).driver_connection


async def download(db, run_id):
    row = await required(db, run_id)
    if not dto(row)['download_available']:
        raise OrderExportError('atomer_orders_original_unavailable', 410 if row.source_sha256 else 409)
    conn = await driver(db)
    content = await conn.fetchval('SELECT content FROM atomer_order_export_files WHERE run_id=$1 AND expires_at>$2',
                                  row.id, now())
    if content is None:
        raise OrderExportError('atomer_orders_original_unavailable', 410)
    if hashlib.sha256(content).hexdigest() != row.source_sha256:
        raise OrderExportError('atomer_orders_original_unavailable', 503)
    return content, f'atomer-objednavky-{row.date_from}-{row.date_to}-{row.id}.xml', row.source_sha256


async def prune(db):
    await db.execute(delete(Original).where(Original.expires_at <= now()))


def fail(row, reason):
    row.status, row.error, row.completed_at = 'failed', reason, now()


def pause(state, code):
    if state.paused_reason != code:
        state.revision += 1
    state.paused_reason, state.next_run_at = code, None


async def finish(db, row, state, result):
    timestamp = now()
    raw, count = result.content, result.order_count
    if type(count) is not int or count < 0 or (raw is None and count) or (raw is not None and (not isinstance(raw, bytes) or not raw)):
        raise OrderExportError('atomer_orders_invalid_export')
    if raw is not None:
        row.expires_at = timestamp + RETENTION
        row.source_sha256 = hashlib.sha256(raw).hexdigest()
        conn = await driver(db)
        await conn.execute('INSERT INTO atomer_order_export_files(run_id, expires_at, content) VALUES ($1,$2,$3)',
                           row.id, row.expires_at, raw)
    row.status, row.completed_at, row.order_count = 'completed', timestamp, count
    # A queued request can execute after midnight. It never covers changes beyond its requested end.
    upper = min(row.started_at, next_midnight(row.date_to) - timedelta(microseconds=1))
    first = state.checkpoint_at.astimezone(LOCAL).date() if state.checkpoint_at else state.coverage_start
    if row.date_from <= first and (not state.checkpoint_at or upper > state.checkpoint_at):
        state.checkpoint_at = upper
