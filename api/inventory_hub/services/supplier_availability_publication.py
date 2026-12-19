"""Opt-in supplier/brand/shop availability, reusing the durable editor publisher.

No stock field is sent. A supplier observation is never an own-stock balance.
Every attempt is audited; sending/uncertain intents fence the original target.
"""
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from sqlalchemy import select, exists, func, String, text, case, literal, or_, tuple_, update
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.orm import aliased

from inventory_hub import config_io
from inventory_hub.database import get_session_context
from inventory_hub.db_models import Product, Shop, Supplier, SupplierProduct, SupplierFeed, Warehouse
from inventory_hub.db_models_ext import ProductSupplySource, ShopProduct, StockBalance
from inventory_hub.order_stock_models import OrderStockPolicy
from inventory_hub.product_editor_models import ProductEditorPublication
from inventory_hub.services import product_publication as publication, product_editor as editor
from inventory_hub.services import product_publication_source as transport
from inventory_hub.services import supplier_availability as availability
from inventory_hub.services.stock_evidence import physical_stock_evidence
from inventory_hub.services.catalog import CatalogError
from inventory_hub.supplier_availability_models import SupplierAvailabilityObservation, SupplierAvailabilitySettings
from inventory_hub.supplier_availability_delivery_models import SupplierAvailabilityDelivery as Delivery

WORKFLOW = 'supplier_availability'
# A new daily feed is not permission to repeat a known-invalid target. Only safe
# pre-write failures get a delayed retry; uncertain writes retain the old fence.
RETRYABLE = frozenset({'stock_publication_source_unavailable', 'stock_publication_rate_limited',
    'product_publication_remote_changed', 'product_editor_changed', 'product_publication_expired',
    'supplier_availability_publication_stale', 'supplier_availability_publication_changed',
    'supplier_availability_feed_failed'})


def _correct_feed(fact, setting):
    return exists(select(SupplierFeed.id).where(SupplierFeed.id == fact.feed_id,
        SupplierFeed.code == setting.feed_key)).correlate(fact, setting)


def _missing(fact, setting):
    return ((fact.raw['source'].astext == availability.ABSENCE_SOURCE) &
            setting.last_success_at.is_not(None) & _correct_feed(fact, setting))


def _effective_available(fact, setting):
    fresh = ((fact.observed_at <= editor.now()) & (fact.expires_at > editor.now()) &
             (fact.observed_at + setting.freshness_seconds * text("interval '1 second'") > editor.now()) &
             _correct_feed(fact, setting))
    # Previously saved Husky public XML flags are not wholesale evidence.
    return case((fact.raw['source'].astext == 'husky_public_stock', None),
                (fresh, fact.available), else_=None)


def _json_object(values):
    return func.jsonb_build_object(*[part for key, value in values.items()
                                    for part in (literal(key, type_=String), value)])


def _mapping_context(mapping):
    return {'mapping_id': mapping.id, 'code': mapping.external_code, 'parent_code': mapping.parent_code,
        'product_id': mapping.external_product_id, 'variant_id': mapping.external_variant_id,
        'is_variant': mapping.is_variant, 'cached_own_stock': mapping.shop_stock > 0,
        'cached_label': mapping.shop_availability}


def _available_alternative():
    link, item, source = (aliased(model) for model in (ProductSupplySource, SupplierProduct, Supplier))
    fact, setting = (aliased(model) for model in (SupplierAvailabilityObservation, SupplierAvailabilitySettings))
    return exists(select(link.id).join(item, item.id == link.supplier_product_id)
        .join(source, source.id == item.supplier_id).join(setting, setting.supplier_id == source.id)
        .join(fact, (fact.supplier_id == source.id) & (fact.supplier_sku == item.supplier_sku))
        .where(link.product_id == Product.id, source.id != Supplier.id, source.is_active.is_(True),
               link.is_active.is_(True), link.orderable.is_(True), item.is_active.is_(True),
               item.is_discontinued.is_(False), _effective_available(fact, setting).is_(True))
        ).correlate(Product, Supplier)


def _confirmed_local_stock(product_id, shop_id):
    """A boolean only with physical evidence in this shop's selected warehouse."""
    free = StockBalance.qty_on_hand - StockBalance.qty_reserved - StockBalance.qty_quarantined
    return (select(free > 0).select_from(StockBalance)
        .join(OrderStockPolicy, OrderStockPolicy.warehouse_id == StockBalance.warehouse_id)
        .join(Warehouse, Warehouse.id == StockBalance.warehouse_id)
        .where(OrderStockPolicy.shop_id == shop_id, StockBalance.product_id == product_id,
               Warehouse.is_active.is_(True), free >= 0, StockBalance.qty_quarantined >= 0,
               *(q == func.trunc(q) for q in (StockBalance.qty_on_hand, StockBalance.qty_reserved, StockBalance.qty_quarantined)),
               physical_stock_evidence())
        .correlate(Product, Shop).scalar_subquery())


def _context(policy, cfg, fingerprint, supplier):
    """SQL value compared before any remote read; feed timestamps/counts excluded."""
    values = {'supplier': Supplier.code, 'supplier_sku': SupplierProduct.supplier_sku,
        'available': _effective_available(SupplierAvailabilityObservation, SupplierAvailabilitySettings),
        'policy': literal(editor._digest({k: v for k, v in policy.items() if k != 'allow_unmanaged_stock'}), type_=String),
        'labels': literal(editor._digest((cfg.get('adapter_settings') or {}).get('availability') or {}), type_=String),
        'connection': literal(fingerprint, type_=String)}
    missing = case((_missing(SupplierAvailabilityObservation, SupplierAvailabilitySettings), _json_object({
        'missing_visibility': SupplierAvailabilitySettings.missing_visibility,
        'missing_availability': SupplierAvailabilitySettings.missing_availability,
        'alternative_available': _available_alternative()})), else_=_json_object({}))
    if supplier == 'vertone':
        fact = SupplierAvailabilityObservation
        # A change from one to two units changes the label even if both are available.
        verified = values['available'].is_(True) & (fact.quantity_kind == 'exact') & (fact.quantity >= 2)
        extra = case((values['available'].is_(None) | verified, _json_object({})),
                     else_=_json_object({'stock_rule': 'verify'}))
        missing = missing.op('||')(extra)
    if supplier == 'northfinder':
        fact = SupplierAvailabilityObservation
        effective = values['available']
        measured = fact.quantity_kind.in_(('exact', 'minimum')) & (fact.quantity >= 1)
        # Keep the existing context for 2+ available units so a new threshold
        # cannot replay the whole catalogue. Match northfinder_stock_rule.
        rule = case((effective.is_(True) & measured & (fact.quantity >= 2), None),
                    (effective.is_(True) & measured, 'single'),
                    (effective.is_(False) & (fact.quantity_kind == 'exact') & (fact.quantity == 0), 'zero'),
                    (effective.is_not(None), 'unquantified'), else_=None)
        extra = case((rule == 'zero', _json_object({'stock_rule': 'zero', 'alternative_available': _available_alternative()})),
                     (rule.is_not(None), _json_object({'stock_rule': rule})), else_=_json_object({}))
        local_stock = _confirmed_local_stock(Product.id, Shop.id)
        local = case((local_stock.is_(True), _json_object({'local_stock': True})),
                     (Delivery.confirmed['local_stock_label'].astext.is_not(None) & local_stock.is_(None),
                      _json_object({'local_stock_unknown': True})), else_=_json_object({}))
        missing = missing.op('||')(extra).op('||')(local)
    mapping = aliased(ShopProduct)
    scope = (mapping.product_id == Product.id, mapping.shop_id == Shop.id)
    shared = exists(select(mapping.id).where(*scope,
        or_(mapping.id != ShopProduct.id, mapping.shared_stock.is_(True)))).correlate(Product, Shop, ShopProduct)
    mappings = select(func.jsonb_agg(aggregate_order_by(_json_object({**_mapping_context(mapping),
        'shared_stock': mapping.shared_stock, 'is_listed': mapping.is_listed}), mapping.id)))\
        .where(*scope).correlate(Product, Shop).scalar_subquery()
    # One delivery belongs to the whole card/shop. Comparing its different sale
    # leaves individually would alternate permanent rejections on every tick.
    # Keep ordinary contexts byte-for-byte equivalent to avoid a blanket recheck.
    return case((shared, _json_object({**values, 'mappings': mappings})),
                else_=_json_object({**values, **_mapping_context(ShopProduct)})).op('||')(missing)


async def _remember(db, record):
    """Save delivery result without acknowledging a failed or ambiguous intent."""
    context = record.document.get('delivery_context')
    if context is None:
        return
    delivery = await db.get(Delivery, (record.product_id, record.shop_id), with_for_update=True)
    if delivery is None or delivery.publication_id != record.id:
        return
    delivery.state, delivery.updated_at = record.state, editor.now()
    delivery.retry_at = (editor.now() + timedelta(days=1) if record.state == 'rejected'
                         and record.document.get('error') in RETRYABLE else None)
    if record.state == 'resolved':
        # Explicit operator settlement permits a new safe preview, not a replay.
        delivery.retry_at = editor.now()
    if record.state == 'completed':
        delivery.confirmed = deepcopy(context)
        if record.document.get('visibility_restore'):
            delivery.confirmed['visibility_restore'] = deepcopy(record.document['visibility_restore'])
        if record.document.get('local_stock_label'):
            delivery.confirmed['local_stock_label'] = deepcopy(record.document['local_stock_label'])
        delivery.confirmed_label = record.document.get('after', {}).get('availability')
        delivery.confirmed_at = editor.now()


async def invalidate_targets(db, product_ids, shop_id=None):
    """Queue a bounded local recheck; never release sending/uncertain fences."""
    if not product_ids:
        return
    statement = update(Delivery).where(Delivery.product_id.in_(product_ids),
        Delivery.state.not_in(('sending', 'uncertain', 'ready')))
    if shop_id is not None:
        statement = statement.where(Delivery.shop_id == shop_id)
    await db.execute(statement.values(retry_at=editor.now()))


async def request_recheck(db, supplier, payload):
    supplier_row = await db.scalar(select(Supplier).where(Supplier.code == supplier))
    settings = await db.get(SupplierAvailabilitySettings, supplier_row.id, with_for_update=True) if supplier_row else None
    if settings is None or settings.revision != payload.expected_revision:
        raise availability.AvailabilityError('supplier_availability_changed')
    policy = next((policy for code, policy, _cfg in policies() if code == supplier), None)
    if policy is None:
        raise availability.AvailabilityError('supplier_availability_publication_disabled')
    shop_id = await db.scalar(select(Shop.id).where(Shop.code == policy['shop_code'], Shop.is_active.is_(True)))
    # Only exact supplier/target states may be rechecked. In-flight intents cannot
    # be released by this endpoint, even if their supplier setting is changed.
    statement = update(Delivery).where(Delivery.product_id.in_(payload.product_ids),
        Delivery.shop_id == shop_id, Delivery.desired['supplier'].astext == supplier,
        Delivery.state.in_(('completed', 'rejected', 'resolved')))
    if payload.expected_publication_ids is not None:
        if (supplier != 'northfinder' or policy['shop_code'] != 'biketrek' or policy['brands'] != ['NORTHFINDER']
                or not policy.get('allow_unmanaged_stock')):
            raise availability.AvailabilityError('supplier_availability_publication_preview_changed', 409)
        record = ProductEditorPublication
        unsettled = aliased(ProductEditorPublication)
        expected = list(zip(payload.product_ids, payload.expected_publication_ids, strict=True))
        statement = statement.where(Delivery.state == 'rejected', Delivery.retry_at.is_(None),
            tuple_(Delivery.product_id, Delivery.publication_id).in_(expected),
            exists(select(record.id).where(record.id == Delivery.publication_id, record.state == 'rejected',
                record.document['workflow'].astext == WORKFLOW,
                func.nullif(record.document['identity']['variant_code'].astext, '').is_not(None),
                or_(record.document['failure_stage'].astext.is_(None),
                    record.document['failure_stage'].astext.in_(('local_validation', 'preview_read', 'before_write'))),
                record.document['error'].astext.in_(('stock_publication_invalid_quantity', 'stock_publication_stock_unknown',
                                                    'supplier_availability_remote_visibility_unknown')))),
            ~exists(select(unsettled.id).where(unsettled.product_id == Delivery.product_id,
                unsettled.shop_id == Delivery.shop_id, unsettled.state.in_(('sending', 'uncertain')))))
    async with db.begin_nested():
        result = await db.execute(statement.values(retry_at=editor.now()))
        if payload.expected_publication_ids is not None and result.rowcount != len(payload.product_ids):
            raise availability.AvailabilityError('supplier_availability_publication_preview_changed', 409)
    return {'supplier': supplier, 'shop_code': policy['shop_code'], 'queued': result.rowcount}


def current_publications(supplier, shop_code):
    """One outcome per card/channel; an unresolved intent outranks later errors."""
    return select(ProductEditorPublication.id, ProductEditorPublication.product_id,
        ProductEditorPublication.shop_id, ProductEditorPublication.state,
        ProductEditorPublication.created_at, ProductEditorPublication.updated_at,
        ProductEditorPublication.document,
        func.row_number().over(partition_by=(ProductEditorPublication.product_id, ProductEditorPublication.shop_id),
            order_by=(case((ProductEditorPublication.state.in_(('sending', 'uncertain')), 0), else_=1),
                      ProductEditorPublication.created_at.desc(), ProductEditorPublication.id.desc())).label('position'))\
        .where(ProductEditorPublication.document['workflow'].astext == WORKFLOW,
               ProductEditorPublication.document['supplier'].astext == supplier,
               ProductEditorPublication.document['shop_code'].astext == shop_code).subquery()


async def publication_status(db, supplier, offset=0, limit=50, state=None, error=None):
    """Local diagnostics only: complete counts and bounded current outcomes."""
    supplier_row = await db.scalar(select(Supplier).where(Supplier.code == supplier))
    settings = await db.get(SupplierAvailabilitySettings, supplier_row.id) if supplier_row else None
    # Diagnostic reads must not acquire/create the prefix registry used by
    # load_supplier, even when it is called with write_back_on_load=False.
    try:
        cfg = config_io._norm_supplier(config_io._read_supplier_json(config_io.supplier_path(supplier)))
    except (ValueError, OSError):
        raise availability.AvailabilityError('supplier_availability_publication_disabled') from None
    policy = (cfg.get('adapter_settings') or {}).get('availability_publication') or {}
    if not policy.get('shop_code'):
        raise availability.AvailabilityError('supplier_availability_publication_disabled')
    latest = current_publications(supplier, policy['shop_code'])
    current = select(latest).where(latest.c.position == 1).subquery()
    code = current.c.document['error'].astext
    grouped = (await db.execute(select(current.c.state, code.label('error'), func.count().label('count'))
        .group_by(current.c.state, code).order_by(current.c.state, code))).all()
    counts = {}
    for outcome, _code, amount in grouped:
        counts[outcome] = counts.get(outcome, 0) + amount
    conditions = []
    if state is not None:
        conditions.append(current.c.state == state)
    if error is not None:
        conditions.append(code == error)
    total = await db.scalar(select(func.count()).select_from(current).where(*conditions))
    fenced = exists(select(ProductEditorPublication.id).where(
        ProductEditorPublication.product_id == current.c.product_id,
        ProductEditorPublication.shop_id == current.c.shop_id,
        ProductEditorPublication.state.in_(('sending', 'uncertain'))))
    rows = (await db.execute(select(current, Product.sku, Delivery.retry_at,
        Delivery.publication_id.label('delivery_publication_id'), fenced.label('fenced'))
        .join(Product, Product.id == current.c.product_id)
        .outerjoin(Delivery, (Delivery.product_id == current.c.product_id) & (Delivery.shop_id == current.c.shop_id))
        .where(*conditions).order_by(current.c.product_id, current.c.shop_id).offset(offset).limit(limit))).mappings().all()
    items = []
    for row in rows:
        document = row['document']
        failure_stage = document.get('failure_stage')
        if failure_stage not in ('local_validation', 'preview_read', 'before_write', 'after_write'):
            failure_stage = None
        identity = document.get('identity') or {}
        items.append({'product_id': row['product_id'], 'sku': row['sku'], 'publication_id': row['id'],
            'is_variant': bool(identity.get('variant_code')) if 'variant_code' in identity else None,
            'state': row['state'], 'error': availability._safe_error(document.get('error')),
            'failure_stage': failure_stage, 'created_at': row['created_at'],
            'updated_at': row['updated_at'], 'retry_at': row['retry_at'],
            'recheck_eligible': row['state'] in ('completed', 'rejected', 'resolved') and not row['fenced']
                and row['delivery_publication_id'] == row['id'] and settings is not None and policy.get('enabled') is True,
            'known_prewrite_failure': row['state'] == 'rejected'})
    return {'supplier': supplier, 'shop_code': policy['shop_code'], 'enabled': policy.get('enabled') is True,
        'allow_unmanaged_stock': policy.get('allow_unmanaged_stock') is True, 'outcome_scope': 'latest_recorded_supplier_shop',
        'settings_revision': settings.revision if settings else None, 'counts': counts,
        'errors': [{'state': outcome, 'error': availability._safe_error(code), 'count': amount}
                   for outcome, code, amount in grouped], 'total': total, 'offset': offset, 'limit': limit, 'items': items,
        'external_read_enabled': False, 'external_write_enabled': False}


def policies(*, read_only=False):
    result = []
    for path in sorted((config_io.DATA_ROOT / 'suppliers').glob('*/config.json')):
        try:
            cfg = (config_io._norm_supplier(config_io._read_supplier_json(path)) if read_only
                   else config_io.load_supplier(path.parent.name, write_back_on_load=False))
            policy = (cfg.get('adapter_settings') or {}).get('availability_publication') or {}
            if policy.get('enabled') is True:
                result.append((path.parent.name, policy, cfg))
        except (ValueError, OSError):
            continue
    return result


def _selected_source(configured):
    """One effective eligible source per card/shop, using projection priorities."""
    item, supplier = aliased(SupplierProduct), aliased(Supplier)
    link, setting = aliased(ProductSupplySource), aliased(SupplierAvailabilitySettings)
    fact = aliased(SupplierAvailabilityObservation)
    effective = _effective_available(fact, setting)
    scopes = [((supplier.code == code) & (Shop.code == policy['shop_code']) &
               func.upper(item.brand).in_(policy['brands'])) for code, policy, _cfg in configured]
    return (select(item.id).join(supplier, supplier.id == item.supplier_id)
        .join(link, link.supplier_product_id == item.id).join(setting, setting.supplier_id == supplier.id)
        .join(fact, (fact.supplier_id == supplier.id) & (fact.supplier_sku == item.supplier_sku))
        .where(link.product_id == Product.id,
            link.is_active.is_(True), link.orderable.is_(True), or_(item.is_active.is_(True), _missing(fact, setting)),
            item.is_discontinued.is_(False), supplier.is_active.is_(True), setting.enabled.is_(True),
            or_(*scopes)).order_by(case((effective.is_(True), 0), (effective.is_(False), 1),
                (setting.last_error.is_not(None), 2), (_missing(fact, setting), 3), else_=4),
                link.is_primary.desc(), link.priority, item.id)
        .limit(1).correlate(Product, Shop).scalar_subquery())


def desired_label(remote_stock, available, labels, current_label=None, missing_label=None, *, unmanaged=False):
    # Preserve own stock priority using the existing shop's exact quantity;
    # this mode deliberately does not assume Hub authority over that quantity.
    stock = None if unmanaged else transport.source._quantity(remote_stock)
    if str(current_label or '').strip().casefold() == 'skladom':
        return current_label
    if stock is not None and int(stock) > 0:
        return 'SKLADOM'
    if missing_label is not None:
        return missing_label
    if available is True:
        return labels.get('orderable')
    if available is False:
        return labels.get('unavailable', 'overíme')
    return labels.get('unknown', 'overíme')


def missing_policy(observed):
    if observed.get('status') == 'missing_feed_item':
        return {'label': observed['label'], 'visibility': observed['missing_visibility']}
    return None


def alternative_label(offer, supplier):
    if offer.get('available') is True and offer.get('supplier') != supplier:
        return offer['label']
    return None


def visibility_patch(remote, archive, previous, fingerprint):
    """Restore only the flag this publisher changed on this exact target."""
    identity, leaf = remote['identity'], remote['leaf']
    variant = identity['variant_code'] is not None
    field = 'can_add_to_basket_yn' if variant else 'archived_yn'
    managed = previous and previous['identity'] == identity and previous['fingerprint'] == fingerprint
    if not archive and not managed:
        return {}, None
    current = leaf.get(field)
    proof = remote.get('unmanaged_stock', {})
    if managed and previous.get('inherited_basket') and current is not False:
        # Someone changed the explicit closure we owned. Its receipt no longer grants a restoration.
        previous, managed = None, False
        if not archive:
            return {}, None
    if variant and current is None and type(proof.get('parent_basket')) is bool:
        if not archive or not proof['parent_basket']:
            return {}, None
        return {field: False}, {'identity': identity, 'fingerprint': fingerprint, 'before': None, 'inherited_basket': True}
    if managed and previous.get('inherited_basket') and not archive and type(proof.get('parent_basket')) is not bool:
        raise transport.source.SourceError('supplier_availability_remote_visibility_unknown', 422)
    if type(current) is not bool:
        raise transport.source.SourceError('supplier_availability_remote_visibility_unknown', 422)
    closed = not variant
    if archive:
        restore = previous if managed else (
            {'identity': identity, 'fingerprint': fingerprint, 'before': current} if current != closed else None)
        return {field: closed}, restore
    return {field: previous['before']}, None


def unmanaged_feed_band(observed):
    if not observed.get('fresh') or not observed.get('expires_at'):
        return None
    try:
        quantity = Decimal(str(observed.get('quantity')))
    except InvalidOperation:
        return None
    if not quantity.is_finite():
        return None
    rule, kind = observed.get('stock_rule'), observed.get('quantity_kind')
    if observed.get('suggested_visibility') is True and observed.get('available') is True:
        if rule == 'single' and kind == 'exact' and quantity == 1:
            return 'single'
        if rule is None and kind in ('minimum', 'exact') and quantity >= 2:
            return 'many'
    if (observed.get('suggested_visibility') is False and observed.get('available') is False
            and rule == 'zero' and kind == 'exact' and quantity == 0):
        return 'zero'
    return None


def require_unmanaged_feed(document):
    expiry = document.get('unmanaged_feed_expires_at')
    if not document.get('unmanaged_feed_band') or not expiry or datetime.fromisoformat(expiry) <= editor.now():
        raise transport.source.SourceError('supplier_availability_unmanaged_feed_unverified', 409)


def publication_label(remote, document, labels):
    current = None if document.get('release_local_stock_label') else remote['leaf'].get('availability')
    missing = document.get('missing_policy')
    fallback = document.get('alternative_label') or (missing['label'] if missing else None)
    rule = document.get('stock_rule')
    if document.get('local_stock') is True:
        fallback = 'SKLADOM'
    elif fallback is None and rule:
        fallback = labels.get('unavailable') if rule == 'zero' else None
        fallback = fallback or labels.get('unknown', 'overíme')
    unmanaged = 'unmanaged_stock' in remote
    if unmanaged:
        if not document.get('allow_unmanaged_stock'):
            raise transport.source.SourceError('stock_publication_stock_unknown', 409)
        if document.get('local_stock') is not True and str(current or '').strip().casefold() != 'skladom':
            require_unmanaged_feed(document)
    return desired_label(remote['leaf'].get('stock'), document['supplier_available'], labels, current, fallback,
                         unmanaged=unmanaged)


async def eligible_source(db, product_id, supplier, brands, sku=None):
    query = select(SupplierProduct).join(Supplier, Supplier.id == SupplierProduct.supplier_id)
    if sku is not None:
        query = query.where(SupplierProduct.supplier_sku == sku)
    missing = exists(select(SupplierAvailabilityObservation.supplier_id).join(
        SupplierAvailabilitySettings, SupplierAvailabilitySettings.supplier_id == SupplierAvailabilityObservation.supplier_id)
        .where(SupplierAvailabilityObservation.supplier_id == SupplierProduct.supplier_id,
               SupplierAvailabilityObservation.supplier_sku == SupplierProduct.supplier_sku,
               _missing(SupplierAvailabilityObservation, SupplierAvailabilitySettings)))
    return await db.scalar(query
        .where(Supplier.code == supplier, Supplier.is_active.is_(True),
            or_(SupplierProduct.is_active.is_(True), missing),
            SupplierProduct.is_discontinued.is_(False), func.upper(SupplierProduct.brand).in_(brands),
            exists(select(ProductSupplySource.id).where(ProductSupplySource.product_id == product_id,
                    ProductSupplySource.supplier_product_id == SupplierProduct.id,
                    ProductSupplySource.is_active.is_(True), ProductSupplySource.orderable.is_(True))))
        .order_by(SupplierProduct.id))


async def validate(db, document, product_id):
    supplier = document['supplier']
    configured = next(((policy, cfg) for code, policy, cfg in policies() if code == supplier), None)
    if configured is None:
        raise editor.EditorError('supplier_availability_publication_disabled')
    policy, cfg = configured
    if (policy['shop_code'] != document['shop_code'] or editor._digest(policy) != document['policy_hash']
            or document.get('labels_hash', editor._digest((cfg.get('adapter_settings') or {}).get('availability') or {})) != editor._digest((cfg.get('adapter_settings') or {}).get('availability') or {})):
        raise editor.EditorError('supplier_availability_publication_changed')
    source = await eligible_source(db, product_id, supplier, policy['brands'], document['supplier_sku'])
    if source is None or source.supplier_sku != document['supplier_sku'] or (source.brand or '').upper() not in policy['brands']:
        raise editor.EditorError('supplier_availability_publication_changed')
    observed = await availability.source_observation(db, supplier, source.supplier_sku)
    if observed.get('last_error'):
        raise editor.EditorError('supplier_availability_feed_failed')
    if supplier == 'northfinder':
        local_stock = await db.scalar(select(_confirmed_local_stock(product_id, Shop.id)).where(Shop.code == policy['shop_code']))
        if local_stock is not document.get('local_stock'):
            raise editor.EditorError('supplier_availability_publication_stale')
    effective = observed['available'] if observed['fresh'] else None
    if effective is not document['supplier_available'] or observed.get('stock_rule') != document.get('stock_rule'):
        raise editor.EditorError('supplier_availability_publication_stale')
    if document.get('allow_unmanaged_stock') and unmanaged_feed_band(observed) != document.get('unmanaged_feed_band'):
        raise editor.EditorError('supplier_availability_publication_stale')
    observed_policy = missing_policy(observed)
    if observed_policy != document.get('missing_policy'):
        raise editor.EditorError('supplier_availability_publication_stale')
    if observed_policy or observed.get('stock_rule') == 'zero':
        offer = (await availability.project(db, [product_id]))[product_id]
        if alternative_label(offer, supplier) != document.get('alternative_label'):
            raise editor.EditorError('supplier_availability_publication_changed')
    if document.get('delivery_context') is not None:
        winner = await db.scalar(select(_selected_source(policies())).select_from(Product).join(Shop, Shop.code == document['shop_code'])
                                 .where(Product.id == product_id))
        if winner != source.id:
            raise editor.EditorError('supplier_availability_publication_changed')


async def owns_target(db, shop_code, parent_code):
    for supplier, policy, cfg in policies():
        if policy['shop_code'] != shop_code:
            continue
        rows = await db.scalars(select(ShopProduct.product_id).join(Shop, Shop.id == ShopProduct.shop_id)
            .where(Shop.code == shop_code, case((ShopProduct.is_variant, ShopProduct.parent_code),
                else_=ShopProduct.external_code) == parent_code, ShopProduct.is_listed.is_(True)))
        for product_id in rows:
            source = await eligible_source(db, product_id, supplier, policy['brands'])
            if source and (source.brand or '').upper() in policy['brands']:
                return True
    return False


async def _reject_target(db, product_id, shop_id, supplier, sku, run_id, policy, desired_context):
    """Record a known local failure once, without releasing any write fence."""
    await db.rollback()
    await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': editor.IDENTITY_WRITE_LOCK})
    fenced = await db.scalar(select(ProductEditorPublication.id).where(
        ProductEditorPublication.product_id == product_id, ProductEditorPublication.shop_id == shop_id,
        ProductEditorPublication.state.in_(('sending', 'uncertain'))).limit(1))
    if fenced:
        await db.rollback()
        return False
    row = await editor.detail(db, product_id)
    try:
        publication.target(row, policy['shop_code'])
    except editor.EditorError as failure:
        code = failure.code
    else:
        # A concurrent identity repair gets a fresh candidate on the next pass.
        await db.rollback()
        return False
    delivery = await db.get(Delivery, (product_id, shop_id), with_for_update=True)
    if delivery is not None and delivery.desired == desired_context and (
            delivery.retry_at is None or delivery.retry_at > editor.now()):
        await db.rollback()
        return False
    identifier = str(uuid4())
    document = {'workflow': WORKFLOW, 'supplier': supplier, 'supplier_sku': sku, 'source_run_id': run_id,
        'policy_hash': desired_context['policy'], 'labels_hash': desired_context['labels'],
        'shop_code': policy['shop_code'], 'fields': ['availability'], 'revision': row['revision'],
        'identity': None, 'signature': None, 'fingerprint': desired_context['connection'], 'options': None,
        'expires_at': (editor.now() + timedelta(minutes=5)).isoformat(), 'before': {}, 'after': {}, 'payload': {},
        'supplier_available': desired_context['available'], 'delivery_context': desired_context,
        'error': code, 'failure_stage': 'local_validation'}
    db.add(ProductEditorPublication(id=identifier, product_id=product_id, shop_id=shop_id,
                                    state='rejected', document=document))
    await db.flush()
    if delivery is None:
        db.add(Delivery(product_id=product_id, shop_id=shop_id, desired=desired_context,
                        publication_id=identifier, state='rejected', retry_at=None))
    else:
        delivery.desired, delivery.publication_id = desired_context, identifier
        delivery.state, delivery.retry_at, delivery.updated_at = 'rejected', None, editor.now()
    await db.commit()
    return True


def policy_targets(statement, supplier, policy, configured):
    """The same locally eligible mapped leaves for the operator preview and worker."""
    linked = exists(select(ProductSupplySource.id).where(ProductSupplySource.product_id == Product.id,
        ProductSupplySource.supplier_product_id == SupplierProduct.id,
        ProductSupplySource.is_active.is_(True), ProductSupplySource.orderable.is_(True)))
    return (statement.select_from(Product)
        .join(ShopProduct, ShopProduct.product_id == Product.id).join(Shop, Shop.id == ShopProduct.shop_id)
        .join(SupplierProduct, linked).join(Supplier, Supplier.id == SupplierProduct.supplier_id)
        .join(SupplierAvailabilitySettings, SupplierAvailabilitySettings.supplier_id == Supplier.id)
        .join(SupplierAvailabilityObservation, (SupplierAvailabilityObservation.supplier_id == Supplier.id) &
              (SupplierAvailabilityObservation.supplier_sku == SupplierProduct.supplier_sku))
        .where(SupplierProduct.id == _selected_source(configured),
            Supplier.is_active.is_(True), func.upper(SupplierProduct.brand).in_(policy['brands']),
            Supplier.code == supplier, Shop.code == policy['shop_code'], Shop.is_active.is_(True),
            ShopProduct.is_listed.is_(True), SupplierAvailabilitySettings.enabled.is_(True),
            ShopProduct.native_id.op('~')('^[1-9][0-9]{0,19}$'),
            Product.item_type == "stock", Product.stock_unit != "m", SupplierAvailabilitySettings.last_error.is_(None),
            or_(SupplierProduct.is_active.is_(True), _missing(SupplierAvailabilityObservation, SupplierAvailabilitySettings)),
            SupplierProduct.is_discontinued.is_(False)))


async def cycle():
    configured = policies()
    if not configured:
        return False
    async with get_session_context() as db:
        # Manual uncertain-write settlement goes through the shared publisher.
        # Adopt its result locally; no API call and no claim that a retry is safe
        # until the original intent has actually been settled.
        changed = (await db.scalars(select(ProductEditorPublication).join(Delivery,
            Delivery.publication_id == ProductEditorPublication.id).where(
                Delivery.state != ProductEditorPublication.state).limit(100))).all()
        for record in changed:
            await _remember(db, record)
        await db.commit()
        ready = await db.scalar(select(ProductEditorPublication).where(
            ProductEditorPublication.document['workflow'].astext == WORKFLOW,
            ProductEditorPublication.state == 'ready').order_by(ProductEditorPublication.created_at).limit(1))
        if ready is not None:
            supplier = ready.document['supplier']
            shop_id = ready.shop_id
            identifiers = list(await db.scalars(select(ProductEditorPublication.id).where(
                ProductEditorPublication.document['workflow'].astext == WORKFLOW,
                ProductEditorPublication.document['supplier'].astext == supplier,
                ProductEditorPublication.document['fingerprint'].astext == ready.document['fingerprint'],
                ProductEditorPublication.shop_id == shop_id,
                ProductEditorPublication.state == 'ready').order_by(ProductEditorPublication.created_at).limit(20)))
            await send_batch(db, identifiers)
            return True
    for supplier, policy, cfg in configured:
        async with get_session_context() as db:
            # Process one bounded batch of exact mapped leaves per tick. Prior
            # attempts for this observation, including rejections, are not loops.
            try:
                fingerprint = publication.fingerprint(policy['shop_code'])
            except editor.EditorError:
                continue
            context = _context(policy, cfg, fingerprint, supplier)
            fenced = exists(select(ProductEditorPublication.id).where(
                ProductEditorPublication.product_id == Product.id, ProductEditorPublication.shop_id == Shop.id,
                ProductEditorPublication.state.in_(('sending', 'uncertain'))))
            candidates = (await db.execute(policy_targets(select(Product.id, Shop.id, SupplierProduct.supplier_sku,
                    SupplierProduct.brand, SupplierAvailabilityObservation.run_id, context), supplier, policy, configured)
                .outerjoin(Delivery, (Delivery.product_id == Product.id) & (Delivery.shop_id == Shop.id))
                .where(or_(Delivery.product_id.is_(None), Delivery.desired.is_distinct_from(context),
                           Delivery.retry_at <= editor.now()), ~fenced)
                .distinct().order_by(Product.id).limit(20))).all()
            contexts, rejected = [], False
            for product_id, shop_id, sku, brand, run_id, desired_context in candidates:
                if (brand or '').upper() not in policy['brands']:
                    continue
                fenced = await db.scalar(select(ProductEditorPublication.id).where(
                    ProductEditorPublication.product_id == product_id, ProductEditorPublication.shop_id == shop_id,
                    ProductEditorPublication.state.in_(('sending', 'uncertain'))).limit(1))
                if fenced:
                    continue
                row = await editor.detail(db, product_id)
                try:
                    _, identity = publication.target(row, policy['shop_code'])
                except editor.EditorError:
                    rejected = await _reject_target(db, product_id, shop_id, supplier, sku, run_id,
                                                    policy, desired_context) or rejected
                    continue
                contexts.append((product_id, shop_id, sku, run_id, row, identity, desired_context))
            if contexts:
                await db.rollback()
                remotes, remote_error = {}, None
                try:
                    allow_unmanaged = unmanaged_enabled(supplier, policy)
                    remotes = await read_batch(policy['shop_code'], [{'identity': context[5], 'supplier': supplier,
                        'allow_unmanaged_stock': allow_unmanaged} for context in contexts], fingerprint)
                except transport.source.SourceError as failure:
                    remote_error = failure
                identifiers = []
                for product_id, shop_id, sku, run_id, row, identity, desired_context in contexts:
                    identifiers.append(await _prepare_and_send(db, product_id, shop_id, supplier, sku, run_id, policy, cfg,
                        row=row, remote=remotes.get(identity['code']), remote_error=remote_error or (
                            transport.source.SourceError('stock_publication_source_missing', 409)
                            if identity['code'] not in remotes else None), send=False,
                        desired_context=desired_context))
                await send_batch(db, identifiers)
                return True
            if rejected:
                return True
    return False


async def _prepare_and_send(db, product_id, shop_id, supplier, sku, run_id, policy, cfg, *, row=None, remote=None, remote_error=None, send=True, desired_context=None):
    row = row or await editor.detail(db, product_id)
    shop, identity = publication.target(row, policy['shop_code'])
    fingerprint = publication.fingerprint(policy['shop_code'])
    document = {'workflow': WORKFLOW, 'supplier': supplier, 'supplier_sku': sku, 'source_run_id': run_id,
        'policy_hash': editor._digest(policy), 'labels_hash': editor._digest((cfg.get('adapter_settings') or {}).get('availability') or {}), 'shop_code': policy['shop_code'], 'fields': ['availability'],
        'revision': row['revision'], 'signature': publication.source_signature(row, policy['shop_code']),
        'identity': identity, 'fingerprint': fingerprint, 'options': None,
        'expires_at': (editor.now() + timedelta(minutes=5)).isoformat(), 'before': {}, 'after': {}, 'payload': {},
        'error': 'supplier_availability_preparing'}
    if unmanaged_enabled(supplier, policy):
        document['allow_unmanaged_stock'] = True
    if desired_context is not None:
        document['delivery_context'] = desired_context
    if supplier == 'northfinder':
        document['local_stock'] = await db.scalar(select(_confirmed_local_stock(product_id, shop_id)))
    observation = await availability.source_observation(db, supplier, sku)
    document['supplier_available'] = observation['available'] if observation['fresh'] else None
    if document.get('allow_unmanaged_stock'):
        document['unmanaged_feed_band'] = unmanaged_feed_band(observation)
        document['unmanaged_feed_expires_at'] = observation.get('expires_at')
    if observation.get('stock_rule'):
        document['stock_rule'] = observation['stock_rule']
    missing = missing_policy(observation)
    if missing:
        document['missing_policy'] = missing
    if missing or observation.get('stock_rule') == 'zero':
        document['alternative_label'] = alternative_label(row.get('supplier_availability') or {}, supplier)
    prior = await db.get(Delivery, (product_id, shop_id))
    restore = (prior.confirmed or {}).get('visibility_restore') if prior else None
    owned_label = (prior.confirmed or {}).get('local_stock_label') if prior and supplier == 'northfinder' else None
    identifier = str(uuid4())
    record = ProductEditorPublication(id=identifier, product_id=product_id, shop_id=shop_id, state='rejected', document=document)
    # Durable diagnostics for read/validation failures; no sending claim yet.
    db.add(record)
    if desired_context is not None:
        await db.flush()
        delivery = await db.get(Delivery, (product_id, shop_id), with_for_update=True)
        if delivery is None:
            delivery = Delivery(product_id=product_id, shop_id=shop_id, desired=desired_context,
                                publication_id=identifier, state='rejected', retry_at=editor.now() + timedelta(minutes=5))
            db.add(delivery)
        else:
            delivery.desired, delivery.publication_id = desired_context, identifier
            delivery.state, delivery.retry_at, delivery.updated_at = 'rejected', editor.now() + timedelta(minutes=5), editor.now()
    await db.commit()
    failure_stage = 'local_validation'
    try:
        if desired_context is not None and ((desired_context.get('local_stock') is True) != (document.get('local_stock') is True)
                or desired_context['available'] is not document['supplier_available']
                or desired_context.get('stock_rule') != document.get('stock_rule')):
            raise editor.EditorError('supplier_availability_publication_stale')
        await validate(db, document, product_id)
        await db.rollback()
        failure_stage = 'preview_read'
        if remote_error is not None:
            raise remote_error
        if isinstance(remote, transport.source.SourceError):
            raise remote
        if remote is None:
            remote = await read_document(document) if document.get('allow_unmanaged_stock') else (
                await transport.read_remote(policy['shop_code'], identity, fingerprint))
        actual_id = remote['identity']['variant_id'] if identity['variant_code'] else remote['identity']['product_id']
        if not shop['mapping']['external_id'] or str(actual_id) != str(shop['mapping']['external_id']):
            raise editor.EditorError('product_publication_identity_changed')
        unmanaged = 'unmanaged_stock' in remote
        if supplier == 'northfinder':
            binding = {'identity': remote['identity'], 'fingerprint': fingerprint}
            parent_in_stock = False
            if unmanaged:
                binding['unmanaged_stock'] = True
                parent_in_stock = str(remote['unmanaged_stock'].get('parent_availability') or '').strip().casefold() == 'skladom'
            currently_in_stock = str(remote['leaf'].get('availability') or '').strip().casefold() == 'skladom'
            owns_current = owned_label == binding and currently_in_stock and not parent_in_stock
            if owns_current and document['local_stock'] is False:
                document['release_local_stock_label'] = True
            elif owns_current or (document['local_stock'] is True and not currently_in_stock and
                    (unmanaged or int(transport.source._quantity(remote['leaf'].get('stock'))) == 0)):
                document['local_stock_label'] = binding
        desired = publication_label(remote, document, (cfg.get('adapter_settings') or {}).get('availability') or {})
        if desired is None:
            raise editor.EditorError('supplier_availability_publication_stale')
        protected = desired.strip().casefold() == 'skladom' or bool(document.get('alternative_label'))
        archive = not protected and (observation.get('stock_rule') == 'zero'
                                     or bool(missing and missing['visibility'] == 'archive'))
        # Do not reopen a previously closed Northfinder leaf on stale, missing
        # or Boolean-only evidence. Keep its original restoration proof.
        if unmanaged and ((protected and document.get('local_stock') is not True)
                          or (archive and observation.get('stock_rule') != 'zero')):
            # Preserve pre-existing SKLADOM/basket. A confirmed physical receipt may restore only
            # a previous closure with this publisher's exact native identity and connection.
            flags = {}
        elif supplier == 'northfinder' and not archive and not protected and observation.get('suggested_visibility') is not True:
            flags = {}
        else:
            flags, restore = visibility_patch(remote, archive, restore, fingerprint)
        fields = ['availability', *flags]
        leaf = {'code': identity['code'], 'availability': desired, **flags}
        payload = leaf if identity['variant_code'] is None else {'code': identity['parent_code'], 'variants': [leaf]}
        track_parent_basket = unmanaged and (remote['leaf']['can_add_to_basket_yn'] is None
            or ('can_add_to_basket_yn' in flags and flags['can_add_to_basket_yn'] is None))
        before = transport.field_values(remote, fields, None, track_parent_basket=track_parent_basket)
        desired_values = {'availability': desired, **flags}
        after = {**before, **desired_values}
        if track_parent_basket and 'can_add_to_basket_yn' in flags:
            raw = flags['can_add_to_basket_yn']
            after['effective_basket'] = before['parent_basket'] if raw is None else raw
        document.update(identity=remote['identity'], fields=fields, before=before, after=after,
                        desired_values=desired_values, payload={'products': [payload]}, error=None, visibility_restore=restore)
        record = await publication._get(db, identifier, lock=True)
        record.document = document
        record.state = 'completed' if before == document['after'] else 'ready'
        await _remember(db, record)
        await db.commit()
        if record.state == 'ready' and send:
            await publication.send(db, identifier)
            record = await publication._get(db, identifier)
            await _remember(db, record)
            await db.commit()
    except (CatalogError, transport.source.SourceError, editor.EditorError) as error:
        await db.rollback()
        record = await publication._get(db, identifier, lock=True)
        if record.state in ('ready', 'rejected'):
            record.state = 'rejected'
            record.document = {**deepcopy(record.document), 'error': error.code, 'failure_stage': failure_stage}
            await _remember(db, record)
            await db.commit()
    return identifier


def unmanaged_enabled(supplier, policy):
    return (supplier == 'northfinder' and policy.get('shop_code') == 'biketrek'
            and policy.get('allow_unmanaged_stock') is True)


async def read_batch(shop, documents, fingerprint):
    targets = [document['identity'] for document in documents]
    if shop == 'biketrek' and all(d.get('supplier') == 'northfinder' and d.get('allow_unmanaged_stock') is True
                                  for d in documents):
        return await transport.read_availability_many(shop, targets, fingerprint, allow_unmanaged_stock=True)
    return await transport.read_availability_many(shop, targets, fingerprint)


async def read_document(document):
    records = await read_batch(document['shop_code'], [document], document['fingerprint'])
    remote = records.get(document['identity']['code'])
    if isinstance(remote, transport.source.SourceError):
        raise remote
    if remote is None:
        raise transport.source.SourceError('stock_publication_source_missing', 409)
    return remote


async def send_batch(db, identifiers):
    """Share reads/one PUT while retaining every existing per-leaf durable fence."""
    if len(identifiers) > 20 or len(set(identifiers)) != len(identifiers):
        raise editor.EditorError('supplier_availability_invalid_batch', 422)
    records = [await publication._get(db, identifier) for identifier in identifiers]
    records = [record for record in records if record.state == 'ready' and record.document.get('workflow') == WORKFLOW]
    if not records:
        return
    documents = {record.id: deepcopy(record.document) for record in records}
    first = next(iter(documents.values()))
    shop, fingerprint = first['shop_code'], first['fingerprint']
    for document in documents.values():
        variant = document['identity']['variant_code'] is not None
        visibility = 'can_add_to_basket_yn' if variant else 'archived_yn'
        if (document['shop_code'] != shop or document['fingerprint'] != fingerprint
                or document['fields'] not in (['availability'], ['availability', visibility])):
            raise editor.EditorError('supplier_availability_invalid_batch', 422)
    await db.rollback()
    try:
        # Source/config/revisions are checked under the same identity lock as
        # every other publisher. No network call is made while holding it.
        await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': editor.IDENTITY_WRITE_LOCK})
        for identifier, document in documents.items():
            record = await publication._get(db, identifier, lock=True)
            if record.state != 'ready' or editor.now().isoformat() > document['expires_at']:
                raise editor.EditorError('product_publication_expired')
            if publication.fingerprint(shop) != fingerprint:
                raise editor.EditorError('product_publication_target_changed')
            await validate(db, document, record.product_id)
            current = await editor.detail(db, record.product_id)
            current_shop, _ = publication.target(current, shop)
            await publication._assert_mapping(db, current, current_shop, record.shop_id)
            if publication.source_signature(current, shop) != document['signature']:
                raise editor.EditorError('product_editor_changed')
            from inventory_hub.services.merchandising_write_guard import require_target_available
            await require_target_available(db, shop, document['identity']['parent_code'], publication_id=identifier,
                                           availability=True, availability_product_id=record.product_id)
        # All claims are checked before any is marked sending; sibling variants
        # in this exact envelope do not block one another's shared parent.
        for identifier in documents:
            record = await publication._get(db, identifier, lock=True)
            record.state, record.updated_at = 'sending', editor.now()
            await _remember(db, record)
        await db.commit()
    except (editor.EditorError, CatalogError) as error:
        await db.rollback()
        for identifier in documents:
            record = await publication._get(db, identifier, lock=True)
            if record.state == 'ready':
                record.state = 'rejected'
                record.document = {**record.document, 'error': error.code, 'failure_stage': 'local_validation'}
                await _remember(db, record)
        await db.commit()
        return
    outcomes, pending, write_started = {}, {}, False
    try:
        before = await read_batch(shop, list(documents.values()), fingerprint)
        labels_by_supplier = {supplier: (cfg.get('adapter_settings') or {}).get('availability') or {}
                              for supplier, _policy, cfg in policies()}
        for identifier, document in documents.items():
            try:
                remote = before.get(document['identity']['code'])
                if isinstance(remote, transport.source.SourceError):
                    raise remote
                if remote is None:
                    raise transport.source.SourceError('stock_publication_source_missing', 409)
                if (publication._observed_values(transport, remote, document) != document['before']
                        or publication_label(remote, document, labels_by_supplier.get(document['supplier'], {}))
                        != document['after']['availability']):
                    raise transport.source.SourceError('product_publication_remote_changed', 409)
                pending[identifier] = document
            except transport.source.SourceError as failure:
                outcomes[identifier] = ('rejected', failure.code, None, 'before_write')
        if pending:
            items = [{'identity': d['identity'], **{field: d['after'][field] for field in d['fields']},
                      'restore_inherited_basket': 'parent_basket' in d['before']
                      and 'can_add_to_basket_yn' in d['fields'] and d['after']['can_add_to_basket_yn'] is None}
                     for d in pending.values()]
            write_started = True
            if len(items) == 1:
                document = next(iter(pending.values()))
                await transport.write_once(shop, document['identity'], fingerprint, document['payload'])
            else:
                await transport.write_availability_batch_once(shop, items, fingerprint)
            observed = await read_batch(shop, list(pending.values()), fingerprint)
            for identifier, document in pending.items():
                try:
                    remote = observed.get(document['identity']['code'])
                    if isinstance(remote, transport.source.SourceError):
                        raise remote
                    if remote is None:
                        raise transport.source.SourceError('stock_publication_source_missing', 409)
                    value = publication._observed_values(transport, remote, document)
                    outcomes[identifier] = (('completed', None, value, None) if value == document['after'] else
                        ('uncertain', 'product_publication_readback_mismatch', value, 'after_write'))
                except transport.source.SourceError as failure:
                    outcomes[identifier] = ('uncertain', failure.code, None, 'after_write')
    except transport.source.SourceError as failure:
        for identifier in documents:
            outcomes.setdefault(identifier, ('uncertain' if write_started else 'rejected', failure.code, None,
                                            'after_write' if write_started else 'before_write'))
    await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': editor.IDENTITY_WRITE_LOCK})
    for identifier, document in documents.items():
        record = await publication._get(db, identifier, lock=True)
        if record.state != 'sending':
            continue
        state, error, value, failure_stage = outcomes[identifier]
        if state == 'completed':
            await publication._record_receipt(db, record.product_id, identifier, document)
        record.state = state
        record.updated_at = editor.now()
        record.document = {**document, 'observed': value, 'error': error, 'failure_stage': failure_stage}
        await _remember(db, record)
    await db.commit()
