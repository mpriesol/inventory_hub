"""Review external warehouse counts, then apply corrections through the FIFO ledger."""
import asyncio
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
from uuid import uuid5
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select, text

from inventory_hub.atomer_inventory_models import AtomerInventoryProfile as Profile, AtomerInventoryRun as Run
from inventory_hub.db_models import Product, Shop, Supplier, SupplierProduct, Warehouse
from inventory_hub.db_models_ext import ProductSupplySource, ShopProduct, StockBalance
from inventory_hub.services import fifo, stock_adjustments, stock_tracking
from inventory_hub.services.atomer_inventory_source import InventoryError, parse
from inventory_hub.services.product_identity import IDENTITY_WRITE_LOCK, RemoteIdentity, load_identity_index
from inventory_hub.stock_adjustment_types import StockAdjustmentApply, StockAdjustmentPreview

PART_SIZE = 50
MAX_AGE = timedelta(hours=24)
LOCAL = ZoneInfo('Europe/Bratislava')


def source_time(value):
    try:
        if 'T' not in value:
            raise ValueError
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo:
            return stamp
        local = stamp.replace(tzinfo=LOCAL)
        if local.utcoffset() == local.replace(fold=1).utcoffset():
            return local
    except ValueError:
        pass
    raise InventoryError('atomer_inventory_source_timestamp', 422)


def profile_data(supplier, warehouse, profile):
    return dict(supplier_code=supplier.code, supplier_name=supplier.name,
                warehouse_code=warehouse.code if warehouse else None,
                source_warehouse=profile.source_warehouse if profile else None,
                brand=profile.brand if profile else None,
                enabled=bool(profile and profile.enabled), revision=profile.revision if profile else 0)


async def options(db):
    rows = await db.execute(select(Supplier, Warehouse, Profile).outerjoin(
        Profile, Profile.supplier_id == Supplier.id).outerjoin(
        Warehouse, Warehouse.id == Profile.warehouse_id).where(Supplier.is_active.is_(True)).order_by(Supplier.name))
    return {**await fifo.options(db), 'profiles': [profile_data(*row) for row in rows]}


async def configure(db, supplier_code, payload, actor):
    supplier = await db.scalar(select(Supplier).where(Supplier.code == supplier_code,
        Supplier.is_active.is_(True)).with_for_update())
    warehouse = await db.scalar(select(Warehouse).where(Warehouse.code == payload.warehouse_code,
                                                        Warehouse.is_active.is_(True)))
    if not supplier or not warehouse:
        raise InventoryError('atomer_inventory_profile_missing', 404)
    profile = await db.get(Profile, supplier.id, with_for_update=True)
    revision = profile.revision if profile else 0
    if revision != payload.expected_revision:
        raise InventoryError('atomer_inventory_profile_changed')
    current = (warehouse.id, payload.source_warehouse, payload.brand, payload.enabled)
    if profile and (profile.warehouse_id, profile.source_warehouse, profile.brand, profile.enabled) == current:
        return profile_data(supplier, warehouse, profile)
    if profile is None:
        profile = Profile(supplier_id=supplier.id)
        db.add(profile)
    profile.warehouse_id, profile.source_warehouse, profile.brand, profile.enabled = current
    profile.revision, profile.actor, profile.changed_at = revision + 1, actor, fifo.now()
    await db.flush()
    return profile_data(supplier, warehouse, profile)


async def active_profile(db, supplier_code):
    found = (await db.execute(select(Supplier, Warehouse, Profile)
        .join(Profile, Profile.supplier_id == Supplier.id).join(Warehouse, Warehouse.id == Profile.warehouse_id)
        .where(Supplier.code == supplier_code, Supplier.is_active.is_(True), Warehouse.is_active.is_(True),
               Profile.enabled.is_(True)))).one_or_none()
    if not found:
        raise InventoryError('atomer_inventory_profile_missing', 409)
    return found


def stock_signature(physical, reserved, quarantined, last_id, tracked):
    return [fifo.number(physical), fifo.number(reserved), fifo.number(quarantined), last_id, tracked]


async def catalogue_matches(db, source_rows, brand):
    if not brand:
        return {}
    prefix = brand.casefold() + ' | '
    codes = sorted({r['code'] for r in source_rows if r['code'] and not r['source_issue']
                    and r['name'].casefold().startswith(prefix)})
    direct, canonical = {}, {}
    for start in range(0, len(codes), 500):
        wanted = set(codes[start:start + 500])
        rows = await db.execute(select(ShopProduct.external_code, Product.sku, Product.id, ShopProduct.shared_stock)
            .select_from(ShopProduct).join(Shop, Shop.id == ShopProduct.shop_id).join(Product, Product.id == ShopProduct.product_id)
            .where(Shop.code == 'xtrek', Shop.is_active.is_(True), ShopProduct.retired_at.is_(None),
                   or_(ShopProduct.external_code.in_(wanted), Product.sku.in_(wanted))))
        for external_code, sku, product_id, shared in rows:
            for code, matches in ((external_code, direct), (sku, canonical)):
                if code in wanted:
                    # The warehouse gives no sale-unit factor or native variant ID.
                    matches[code] = product_id if code not in matches and external_code and not shared else None
    # An exact catalogue code takes precedence. The shared resolver checks it
    # against the canonical SKU; duplicate catalogue owners supply no proof.
    return {code: product_id for code, product_id in (canonical | direct).items() if product_id is not None}


async def project(db, source_rows, supplier, warehouse, profile, source_at):
    catalogue = await catalogue_matches(db, source_rows, profile.brand)
    identities = {r['code']: RemoteIdentity(0, code=r['code'], supplier_id=supplier.id, supplier_sku=r['code'],
                                          expected_product_id=catalogue.get(r['code']))
                  for r in source_rows if r['code']}
    index = await load_identity_index(db, 0, list(identities.values()), local=True)
    resolved = {key: index.resolve(identity) for key, identity in identities.items()}
    claims = Counter(r.product_id for r in resolved.values() if r.product_id)
    ids = sorted(claims)
    scope, configured_scope, balances = set(), set(), {}
    catalogue_ids = set(catalogue.values())
    membership = or_(Product.supplier_id == supplier.id, func.stock_sync_in_supplier_scope(supplier.code, Product.id))
    if profile.brand:
        membership = or_(membership, func.lower(func.btrim(Product.brand)) == profile.brand.lower())
    other_supply = select(ProductSupplySource.id).join(SupplierProduct, SupplierProduct.id == ProductSupplySource.supplier_product_id).where(
        ProductSupplySource.product_id == Product.id, ProductSupplySource.is_active.is_(True),
        SupplierProduct.supplier_id != supplier.id).exists()
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        legacy_scope = and_(Product.id.in_(sorted(catalogue_ids.intersection(chunk))), Product.supplier_id.is_(None),
                            Product.source_supplier_product_id.is_(None), func.coalesce(func.btrim(Product.brand), '') == '',
                            ~other_supply)
        eligible = await db.execute(select(Product.id, membership.label('configured')).where(
            Product.id.in_(chunk), Product.is_active.is_(True), or_(membership, legacy_scope)))
        for product_id, configured in eligible:
            scope.add(product_id)
            if configured:
                configured_scope.add(product_id)
        found = await db.execute(select(StockBalance.product_id, StockBalance.qty_on_hand, StockBalance.qty_reserved,
            StockBalance.qty_quarantined, StockBalance.last_movement_id, StockBalance.last_movement_at,
            stock_tracking.confirmed_stock().label('tracked')).where(
            StockBalance.product_id.in_(chunk), StockBalance.warehouse_id == warehouse.id))
        balances.update((row.product_id, row) for row in found)

    rows = []
    for raw in source_rows:
        row = {**raw, 'status': 'blocked', 'reason': raw['source_issue'], 'product_id': None, 'sku': None,
               'hub_quantity': None, 'reserved': None, 'quarantined': None, 'signature': None}
        resolution = resolved.get(row['code'])
        pid = resolution.product_id if resolution else None
        if not row['reason'] and not pid:
            row['reason'] = 'identity_conflict' if resolution and resolution.status == 'conflict' else 'identity_missing'
        in_scope = pid in scope and (pid in configured_scope or catalogue.get(row['code']) == pid)
        if pid and not in_scope:
            row.update(status='outside_scope', reason='outside_scope')
        if in_scope:
            product, balance = index.products[pid], balances.get(pid)
            tracked = bool(balance and balance.tracked)
            sig = (stock_signature(balance.qty_on_hand, balance.qty_reserved, balance.qty_quarantined,
                                   balance.last_movement_id, tracked) if balance else
                   stock_signature(None, None, None, None, False))
            row.update(product_id=pid, sku=product.sku, hub_quantity=sig[0] if tracked else None,
                       reserved=sig[1], quarantined=sig[2], signature=sig)
            if claims[pid] > 1 or resolution.matched_by == 'canonical_redirect':
                row['reason'] = 'identity_conflict'
            elif product.item_type != 'stock' or product.stock_unit != row['unit']:
                row['reason'] = row['reason'] or 'unit_mismatch'
            elif not row['reason']:
                desired = Decimal(row['quantity'])
                if tracked and desired == balance.qty_on_hand:
                    row['status'] = 'unchanged'
                elif tracked and balance.last_movement_at and balance.last_movement_at > source_at:
                    row['reason'] = 'hub_stock_newer'
                elif balance and (desired < balance.qty_reserved + balance.qty_quarantined
                                  or not tracked and (balance.qty_reserved or balance.qty_quarantined)):
                    row['reason'] = 'stock_committed'
                else:
                    row['status'] = 'ready'
        rows.append(row)
    return rows


def summary(run):
    document = run.document
    result = list(item for part in run.results.values() for item in part['items'])
    return dict(id=str(run.id), supplier_code=document['supplier_code'], source_warehouse=document['source_warehouse'],
                warehouse_code=document['warehouse_code'], source_at=run.source_at.isoformat(),
                source_sha256=run.source_sha256, created_at=run.created_at.isoformat(), preview_hash=run.preview_hash,
                parts=document['parts'], counts=document['counts'], completed_parts=sorted(map(int, run.results)),
                adopted=sum(r['status'] == 'adopted' for r in result),
                rejected=sum(r['status'] == 'rejected' for r in result), expired=run.source_at + MAX_AGE <= fifo.now())


async def prepare(db, request_id, supplier_code, source_at, raw, actor):
    source_at = source_time(source_at)
    if not fifo.now() - MAX_AGE < source_at <= fifo.now():
        raise InventoryError('atomer_inventory_source_timestamp', 422)
    sha = hashlib.sha256(raw).hexdigest()
    await db.execute(text('SELECT pg_advisory_xact_lock(:key)'),
                     {'key': int(fifo.digest(['atomer-inventory', str(request_id)])[:15], 16)})
    previous = await db.get(Run, request_id)
    if previous:
        if (previous.document['supplier_code'], previous.source_at, previous.source_sha256) != (supplier_code, source_at, sha):
            raise InventoryError('atomer_inventory_request_conflict')
        return summary(previous)
    supplier, warehouse, profile = await active_profile(db, supplier_code)
    source_rows, other = await asyncio.to_thread(parse, raw, profile.source_warehouse)
    rows = await project(db, source_rows, supplier, warehouse, profile, source_at)
    counts = dict(Counter(row['status'] for row in rows))
    counts['other_warehouses'] = other
    counts['negative_to_zero'] = sum(bool(r['product_id'] and r['source_quantity'] and
                                         r['source_quantity'].startswith('-') and r['quantity'] == '0') for r in rows)
    document = dict(supplier_code=supplier.code, warehouse_code=warehouse.code, source_warehouse=profile.source_warehouse,
                    rows=rows, counts=counts, parts=(counts.get('ready', 0) + PART_SIZE - 1) // PART_SIZE)
    run = Run(id=request_id, supplier_id=supplier.id, warehouse_id=warehouse.id, source_at=source_at, source_sha256=sha,
              profile_revision=profile.revision, document=document, preview_hash=fifo.digest(document), results={},
              created_at=fifo.now(), actor=actor)
    db.add(run)
    await db.flush()
    return summary(run)


async def latest(db, supplier_code):
    run = await db.scalar(select(Run).join(Supplier, Supplier.id == Run.supplier_id).where(
        Supplier.code == supplier_code).order_by(Run.created_at.desc(), Run.id.desc()).limit(1))
    return summary(run) if run else None


async def find_run(db, identifier, *, lock=False):
    run = await db.get(Run, identifier, with_for_update=lock)
    if run is None:
        raise InventoryError('atomer_inventory_run_missing', 404)
    return run


async def page(db, identifier, offset, limit, view):
    run = await find_run(db, identifier)
    outcomes = {r['product_id']: r for part in run.results.values() for r in part['items']}
    rows = [r for r in run.document['rows'] if (
        view == 'all' or view == r['status'] or view == 'scope' and r['status'] != 'outside_scope')]
    items = [{k: v for k, v in row.items() if k not in ('signature', 'source_issue')}
             | {'outcome': outcomes.get(row['product_id'])} for row in rows[offset:offset + limit]]
    return {**summary(run), 'items': items, 'total': len(rows), 'offset': offset, 'limit': limit}


async def adopt_row(db, run, row, actor):
    identifier = uuid5(run.id, f'product:{row["product_id"]}')
    payload = StockAdjustmentPreview(request_id=identifier, sku=row['sku'], warehouse_code=run.document['warehouse_code'],
        counted_quantity=row['quantity'], counted_at=run.source_at, source_reference=f'Atomer Fakturačný sklad / {run.id}',
        operator_name=actor, reason='Prevzatie exportu fakturačného skladu Atomer', evidence_kind='owner_adoption')
    prepared = await stock_adjustments.preview(db, payload, commit=False)
    snapshot = prepared['preview']['snapshot']
    balance = snapshot['balance'] or {}
    signature = stock_signature(balance.get('qty_on_hand'), balance.get('qty_reserved'), balance.get('qty_quarantined'),
                                snapshot['last_movement_id'], snapshot['tracking_confirmed'])
    if snapshot['product_id'] != row['product_id'] or signature != row['signature']:
        raise fifo.FifoError('atomer_inventory_row_changed')
    result = await stock_adjustments.apply(db, identifier, StockAdjustmentApply(preview_hash=prepared['preview_hash'],
        confirmed=True, quantities_verified=True, costs_documented=True), commit=False)
    return {k: result[k] for k in ('adjustment_id', 'movement_id', 'delta')}


async def adopt(db, identifier, payload, actor):
    if not payload.confirmed:
        raise InventoryError('atomer_inventory_confirmation_required', 422)
    run = await find_run(db, identifier, lock=True)
    key = str(payload.part)
    if run.preview_hash != payload.preview_hash or fifo.digest(run.document) != run.preview_hash:
        raise InventoryError('atomer_inventory_preview_changed')
    if key in run.results:
        return run.results[key]
    if run.source_at + MAX_AGE <= fifo.now():
        raise InventoryError('atomer_inventory_source_timestamp')
    if payload.part >= run.document['parts']:
        raise InventoryError('atomer_inventory_part_missing', 422)
    supplier, warehouse, _ = await active_profile(db, run.document['supplier_code'])
    profile = await db.get(Profile, run.supplier_id, with_for_update=True, populate_existing=True)
    if not profile or not profile.enabled or profile.revision != run.profile_revision or warehouse.id != run.warehouse_id:
        raise InventoryError('atomer_inventory_profile_changed')
    await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': IDENTITY_WRITE_LOCK})
    resolved = await project(db, run.document['rows'], supplier, warehouse, profile, run.source_at)
    fresh = {r['line']: r for r in resolved}
    ready = [row for row in run.document['rows'] if row['status'] == 'ready']
    partition = ready[payload.part * PART_SIZE:(payload.part + 1) * PART_SIZE]
    items = []
    for row in sorted(partition, key=lambda value: value['product_id']):
        product_id = row['product_id']
        try:
            if any(fresh[row['line']][field] != row[field] for field in ('status', 'product_id', 'sku', 'signature')):
                raise fifo.FifoError('atomer_inventory_row_changed')
            async with db.begin_nested():
                result = await adopt_row(db, run, row, actor)
            items.append(dict(product_id=product_id, status='adopted', **result))
        except fifo.FifoError as error:
            items.append(dict(product_id=product_id, status='rejected', error=error.code))
    result = {'part': payload.part, 'items': items, 'actor': actor, 'completed_at': fifo.now().isoformat()}
    run.results = {**run.results, key: result}
    await db.flush()
    return result
