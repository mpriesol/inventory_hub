"""Opt-in local reconciliation. State, results and audit receipts survive process restarts."""
import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from inventory_hub import config_io, operation_log
from inventory_hub.database import get_session_context
from inventory_hub.db_models_ext import SyncLog
from inventory_hub.services.product_identity import IDENTITY_WRITE_LOCK
from inventory_hub.services.product_links import digest
from inventory_hub.settings import settings
from . import plan, write

KIND = 'inventory_matching'
LEADER = 67470201031
CONTROL = 67470201032


def now():
    return datetime.now(timezone.utc)


class Command(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    action: Literal['preview', 'once', 'enable', 'stop', 'schedule']
    expected: int = Field(ge=0)
    minutes: int = Field(default=5, ge=1, le=1440)
    hours: int = Field(default=24, ge=1, le=168)
    preview: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')


async def current(db, *, lock=False):
    if lock:
        await db.execute(text('SELECT pg_advisory_xact_lock(:k)'), dict(k=CONTROL))
    return await db.scalar(select(SyncLog).where(SyncLog.sync_type == KIND).order_by(SyncLog.id.desc()).limit(1)
                           .execution_options(populate_existing=True))


def public(row):
    if not row:
        return {'id':0, 'state':'off', 'enabled':False, 'minutes':5, 'hours':24}
    # Historical batch metadata can also contain "skipped". Only persisted
    # counters are authoritative, including when a run is still in progress.
    fields = ('enabled', 'minutes', 'hours', 'preview', 'changed', 'linked', 'created',
              'stats', 'cumulative', 'rescan')
    return dict(id=row.id, state=row.status, total=row.items_total, done=row.items_success+row.items_skipped,
                skipped=row.items_skipped, error=row.error_message, started=row.started_at, finished=row.finished_at,
                **{k: row.metadata_[k] for k in fields if k in row.metadata_})


def record(db, status, data, total=0):
    row = SyncLog(sync_type=KIND, direction='inbound', target_type='supplier', target_code='all',
                  status=status, metadata_=data, items_total=total, started_at=now())
    db.add(row)
    return row


async def command(db, payload, actor):
    old = await current(db, lock=True)
    state = public(old)
    if state['id'] != payload.expected or payload.hours * 60 < payload.minutes:
        raise HTTPException(409, detail={'code':'matching_state_changed'})
    action = payload.action
    data = dict(minutes=payload.minutes, hours=payload.hours, actor=actor, enabled=False,
                cumulative=state.get('cumulative', {}))
    if action == 'stop' and old:
        old.status, old.finished_at = 'stopped', now()
        old.metadata_ = {**old.metadata_, 'enabled':False, 'stopped_by':actor}
        row = old
    elif action == 'schedule' and state['enabled'] and state['state'] == 'watching':
        row = old
        row.metadata_ = {**old.metadata_, **data, 'enabled':True, 'checked':0}
    elif action == 'preview' and state['state'] not in ('checking','applying','queued','watching'):
        row = record(db,'checking',data)
    elif (action in ('once','enable') and state['state']=='ready' and payload.preview
          and state['preview']==payload.preview):
        data.update(preview=payload.preview, enabled=action=='enable', stats=state['stats'])
        row = record(db,'queued',data,state['total'])
    else:
        raise HTTPException(409, detail={'code':'matching_state_changed'})
    await db.flush()
    result = public(row)
    await db.commit()
    return result


def files_stamp():
    root = config_io.DATA_ROOT / 'suppliers'
    cache = settings.INVENTORY_DATA_ROOT
    from pathlib import Path
    directory = Path(cache) / 'shops' / 'biketrek' / 'cache'
    files = [*root.glob('*/config.json'), directory / 'upgates_products.json',
             Path(cache) / 'shops' / 'xtrek' / 'cache' / 'upgates_products.json',
             *(directory / 'atomer-card-catalog-v1').glob('*.sqlite3*')]
    return [(str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in sorted(files)
            if p.is_file() and not p.name.endswith('-shm')]


async def stamp(db, *, include_cards=True):
    # No remote calls. A full pass also catches in-place changes without a new row ID.
    fields = """
        (SELECT max(id) FROM sync_log WHERE sync_type='brand_suppliers'),
        (SELECT max(last_run_id) FROM supplier_feeds WHERE feed_type='products'),
        (SELECT max(updated_at) FROM supplier_feeds WHERE feed_type='products'),
        (SELECT jsonb_agg(jsonb_build_array(v.supplier_id,v.revision,v.last_success_at,v.last_error,
                   v.running_run_id,f.is_active) ORDER BY v.supplier_id)
           FROM supplier_availability_settings v JOIN supplier_feeds f
           ON f.supplier_id=v.supplier_id AND f.code=v.feed_key WHERE f.feed_type='stock'),
        (SELECT max(updated_at) FROM product_feed_mappings),
        (SELECT max(id) FROM uploaded_invoice_lines),
        (SELECT max(updated_at) FROM uploaded_invoices),
        (SELECT max(updated_at) FROM suppliers),
        (SELECT max(created_at) FROM sku_brand_aliases),
        (SELECT source_sha256 FROM atomer_availability_admin_sources WHERE id=1 AND complete),
        (SELECT max(source_fetched_at) FROM atomer_availability_runs WHERE status IN ('ready','exported')),
        (SELECT max(imported_at) FROM atomer_progress_sources),
        (SELECT max(updated_at) FROM product_editor_overrides),
        (SELECT max(updated_at) FROM shop_products)
    """
    if include_cards:
        fields += """, (SELECT max(id) FROM product_identifiers), (SELECT max(updated_at) FROM products),
                        (SELECT max(updated_at) FROM product_supply_sources)"""
    values = (await db.execute(text('SELECT '+fields))).one()
    return digest(['availability-evidence-v7', [str(x) for x in values], await asyncio.to_thread(files_stamp)])


async def due(db, row):
    if row.status != 'watching' or not row.metadata_['enabled']:
        return False
    data, at = row.metadata_, now()
    full = at >= row.finished_at + timedelta(hours=data['hours'])
    if not full and at.timestamp() < data['checked'] + 60 * data['minutes']:
        return False
    if not full and await stamp(db) == data['stamp']:
        row.metadata_ = dict(data, checked=at.timestamp())
        return False
    record(db, 'queued', {k:data[k] for k in ('enabled','actor','minutes','hours','cumulative')})
    return True


async def process(run_id, session=get_session_context):
    async with session() as db:
        row = await current(db)
        if not row or row.id != run_id or row.status not in ('checking','queued'):
            return
        before = await stamp(db)
        context = await stamp(db, include_cards=False)
        items, stats = await plan.build(db)
        if before != await stamp(db):
            raise write.Changed()
    preview = digest([before, items])
    async with session() as db:
        row = await current(db, lock=True)
        if row.id != run_id or row.status not in ('checking','queued'):
            return
        requested = row.metadata_.get('preview')
        data = dict(row.metadata_, preview=preview, stats=stats)
        row.items_total = len(items)
        row.metadata_ = data
        if row.status == 'checking' or requested and requested != preview:
            row.status, row.finished_at = 'ready', now()
            row.metadata_ = dict(data, enabled=False, changed=bool(requested))
            return
        row.status = 'applying'
    totals = Counter()
    accumulated = {supplier:Counter(values) for supplier, values in data.get('cumulative', {}).items()}
    # A new owner or source may appear between pages. Stop using the old plan
    # immediately. Compare card state before each page, excluding our own writes.
    expected = before
    for pos in range(0, len(items), 25):
        async with session() as db:
            row = await current(db, lock=True)
            if row.id != run_id or row.status != 'applying':
                return
            await db.execute(text('SELECT pg_advisory_xact_lock(:k)'), dict(k=IDENTITY_WRITE_LOCK))
            if await stamp(db) != expected:
                raise write.Changed()
            batch = items[pos:pos+25]
            delta, receipts = await write.page(db, batch, run_id, data['actor'])
            totals.update(delta)
            for receipt in receipts:
                counts = stats[receipt['supplier']]
                if 'skipped' in receipt:
                    counts['skipped'] = counts.get('skipped', 0) + 1
                else:
                    for key, yes in [('saved_links', receipt.get('offer_id')), ('saved_cards',receipt['source']!='link')]:
                        counts[key] = counts.get(key, 0) + int(bool(yes))
                        accumulated.setdefault(receipt['supplier'], Counter())[key] += int(bool(yes))
            row.items_skipped += delta['skipped']
            row.items_success += len(batch) - delta['skipped']
            # Recheck external sources before committing, including the shop files.
            if await stamp(db, include_cards=False) != context:
                raise write.Changed()
            expected = await stamp(db)
            row.metadata_ = dict(data, stats=stats, cumulative={k:dict(v) for k,v in accumulated.items()},
                                 linked=totals['linked'], created=totals['created'])
        await asyncio.sleep(.08)
    async with session() as db:
        row = await current(db, lock=True)
        if row.id != run_id or row.status != 'applying':
            return
        row.status = 'watching' if data['enabled'] else 'completed'
        row.finished_at = now()
        row.metadata_ = dict(row.metadata_, stamp=expected, checked=now().timestamp())


async def cycle(session=get_session_context):
    # Only the leader holds this separate lock. Never hold the identity lock for a scan.
    async with session() as leader:
        if not await leader.scalar(text('SELECT pg_try_advisory_xact_lock(:k)'),dict(k=LEADER)):
            return
        async with session() as db:
            row = await current(db, lock=True)
            if not row:
                return
            if row.status == 'watching':
                await due(db, row)
                return
            if row.status == 'applying':
                # Previous process stopped between transactions. Do not replay an old plan.
                row.status, row.finished_at = 'interrupted', now()
                row.metadata_ = dict(row.metadata_, enabled=False)
                return
            if row.status not in ('checking','queued'):
                return
            run_id = row.id
        try:
            await process(run_id, session)
        except Exception as error:
            if not isinstance(error, write.Changed):
                operation_log.emit('inventory_match_failed', level='error', error_code=type(error).__name__)
            async with session() as db:
                row = await current(db, lock=True)
                if row.id == run_id and row.status in ('applying','checking','queued'):
                    if (isinstance(error, write.Changed) and row.metadata_['enabled']
                            and (row.status == 'applying' or not row.metadata_.get('preview'))):
                        # No replay of a stale plan. Re-scan on the next scheduled check.
                        row.status, row.finished_at = 'watching', now()
                        row.metadata_ = dict(row.metadata_, rescan=True, stamp='', checked=now().timestamp())
                        return
                    row.error_message, row.finished_at = type(error).__name__, now()
                    row.status = 'interrupted' if isinstance(error, write.Changed) else 'failed'
                    row.metadata_ = dict(row.metadata_, enabled=False)


async def run():
    while True:
        try:
            await cycle()
        except Exception as error:
            operation_log.emit('inventory_match_check_failed', level='error', error_code=type(error).__name__)
        await asyncio.sleep(5)
