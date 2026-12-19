"""Reviewed brand responsibility. A preference is not a product supply link."""
from datetime import datetime, timezone
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy import select, text

from inventory_hub.db_models import Supplier
from inventory_hub.db_models_ext import SyncLog
from inventory_hub.services.product_identity import IDENTITY_WRITE_LOCK
from inventory_hub.services.sku_policy import brand_key

KIND = 'brand_suppliers'


class Rule(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=255)
    supplier: str | None = Field(pattern=r'^[a-zA-Z0-9_-]{1,50}$')
    links_only: StrictBool


class Change(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    snapshot: str = Field(pattern=r'^[0-9a-f]{32}$')
    expected: StrictInt = Field(ge=0)
    changes: list[Rule] = Field(min_length=1, max_length=200)
    confirmed: Literal[True]


async def current(db):
    last = await db.scalar(select(SyncLog).where(SyncLog.sync_type == KIND)
                           .order_by(SyncLog.id.desc()).limit(1))
    return dict(revision=last.id, rules=last.metadata_['rules']) if last else dict(revision=0, rules={})


async def save(db, payload, entry, configs, actor):
    from inventory_hub.services import invoice_archive, invoice_progress

    def require(ok):
        if not ok:
            raise HTTPException(409, detail={'code': 'readiness_snapshot_expired'})

    require(entry and entry[0]['brand_assignments']['revision'] == payload.expected)
    report = entry[0]
    names = {row['name'] for row in report['unassigned_brands'] if row['name']}
    names.update(b['name'] for item in report['items'] for b in item['brands'] if b['name'])
    active = {item['code'] for item in report['items'] if item['card'] == 'active'}
    await db.execute(text('SELECT pg_advisory_xact_lock(:k)'), dict(k=IDENTITY_WRITE_LOCK))
    state = await current(db)
    require(state['revision'] == payload.expected)
    rules = state['rules'].copy()
    names.update(rule['name'] for rule in rules.values())
    seen, codes = set(), set()
    for change in payload.changes:
        key = brand_key(change.name)
        require(key and change.name in names and key not in seen)
        seen.add(key)
        if change.supplier is None:
            require(key in rules and not change.links_only)
            del rules[key]
            continue
        cfg = configs.get(change.supplier)
        require(cfg and cfg.is_active and not cfg.config_error and cfg.code in active)
        codes.add(cfg.code)
        rules[key] = change.model_dump()

    # Keep an existing invoice checklist under its stable owner, including its
    # historical reference lists. Never infer a merger from a similar name.
    pending = {item['name'].casefold() for item in report['items'] if item['card'] == 'pending'}
    owners = (await db.execute(select(Supplier.code, Supplier.name))).all()
    aliases = []
    try:
        for code in sorted(codes):
            cfg = configs[code]
            require((await invoice_archive.resolve_supplier(db, code)).is_active)
            if cfg.name.casefold() in pending:
                matching = {c.code for c in configs.values() if c.name.casefold() == cfg.name.casefold()}
                matching.update(o.code for o in owners if o.name.casefold() == cfg.name.casefold())
                require(matching == {code})
                aliases.append(invoice_progress.Name(name=cfg.name, code=code))
        if aliases:
            await invoice_progress.add_names(db, configs.values(),
                invoice_progress.Roster(kind='goods', names=aliases), actor)
    except invoice_archive.InvoiceArchiveError as exc:
        raise HTTPException(409, detail={'code': 'readiness_snapshot_expired'}) from exc
    now = datetime.now(timezone.utc)
    log = SyncLog(sync_type=KIND, direction='inbound', target_type='supplier', target_code='all',
                  status='completed', items_total=len(seen), items_success=len(seen),
                  metadata_=dict(rules=rules, actor=actor), started_at=now, finished_at=now)
    db.add(log)
    await db.flush()
    revision = log.id
    await db.commit()
    return dict(revision=revision)
