"""Preview and switch an existing supplier label publisher on a reviewed scope."""
from datetime import timedelta

from sqlalchemy import select, text

from inventory_hub import config_io
from inventory_hub.config_normalize import normalize_availability_publication
from inventory_hub.db_models import Product, Shop, Supplier
from inventory_hub.db_models_ext import ShopProduct
from inventory_hub.services import product_editor, supplier_availability_publication as publisher
from inventory_hub.services.product_identity import IDENTITY_WRITE_LOCK
from inventory_hub.services.supplier_availability_source import AvailabilityError
from inventory_hub.stock_sync_models import StockSyncSettings
from inventory_hub.supplier_availability_models import SupplierAvailabilitySettings
from inventory_hub.supplier_prefix import SupplierPrefixError


async def _preview(db, supplier_code, shop_code, brands):
    try:
        policy = normalize_availability_publication({'enabled': True, 'shop_code': shop_code, 'brands': brands})
    except ValueError:
        raise AvailabilityError('supplier_availability_invalid', 422) from None
    path = config_io.supplier_path(supplier_code)
    try:
        raw = config_io._read_supplier_json(path)
        cfg = config_io._norm_supplier(raw) if raw else {}
    except (OSError, ValueError, TypeError):
        raise AvailabilityError('supplier_availability_source_missing', 422) from None
    supplier = await db.scalar(select(Supplier).where(Supplier.code == supplier_code))
    shop = await db.scalar(select(Shop).where(Shop.code == shop_code, Shop.platform == 'upgates', Shop.is_active.is_(True)))
    if not raw or supplier is None or shop is None:
        raise AvailabilityError('supplier_availability_source_missing', 404)
    current = cfg['adapter_settings'].get('availability_publication')
    # Never repurpose the profile of an unrelated brand or shop from a quick switch.
    if current and (current['shop_code'], current['brands']) != (policy['shop_code'], policy['brands']):
        raise AvailabilityError('supplier_availability_publication_scope_conflict', 409)
    configured = [row for row in publisher.policies(read_only=True) if row[0] != supplier_code]
    configured.append((supplier_code, policy, cfg))
    targets = (await db.execute(publisher.policy_targets(select(Product.id, ShopProduct.id.label('mapping_id'),
        ShopProduct.is_variant, ShopProduct.external_code, ShopProduct.parent_code,
        ShopProduct.external_product_id, ShopProduct.external_variant_id), supplier_code, policy, configured)
        .distinct().order_by(ShopProduct.id))).all()
    blockers = []
    feed = await db.get(SupplierAvailabilitySettings, supplier.id)
    if (not supplier.is_active or feed is None or not feed.enabled or feed.last_error or not feed.last_success_at
            or feed.last_success_at + timedelta(seconds=feed.freshness_seconds) <= product_editor.now()):
        blockers.append('supplier_availability_feed_not_ready')
    authority = (await db.execute(select(StockSyncSettings.authorized, StockSyncSettings.supplier_code)
                                  .where(StockSyncSettings.shop_id == shop.id))).one_or_none()
    if authority and authority.authorized and authority.supplier_code in (None, supplier_code):
        blockers.append('supplier_availability_stock_authority')
    try:
        fingerprint = publisher.publication.fingerprint(shop_code)
    except product_editor.EditorError:
        fingerprint = None
        blockers.append('supplier_availability_source_missing')
    result = {'supplier': supplier_code, 'shop_code': shop_code, 'brands': policy['brands'],
        'enabled': bool(current and current['enabled']), 'allow_unmanaged_stock': bool(current and current.get('allow_unmanaged_stock')), 'card_count': len({r.id for r in targets}),
        'simple_count': sum(not r.is_variant for r in targets), 'variant_count': sum(r.is_variant for r in targets),
        'blockers': blockers}
    result['preview_token'] = product_editor._digest({'preview': result, 'current': current, 'target': fingerprint,
        'members': [list(row) for row in targets], 'feed_revision': feed.revision if feed else None,
        'labels': cfg['adapter_settings'].get('availability')})
    return result, current


async def preview(db, supplier_code, shop_code, brands):
    return (await _preview(db, supplier_code, shop_code, brands))[0]


async def configure(db, supplier_code, request):
    # The two authority modes and the worker's final send claim share this lock.
    await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': IDENTITY_WRITE_LOCK})
    result, current = await _preview(db, supplier_code, request.shop_code, request.brands)
    if result['preview_token'] != request.expected_preview:
        raise AvailabilityError('supplier_availability_publication_preview_changed', 409)
    previous = result['allow_unmanaged_stock']
    unmanaged = request.allow_unmanaged_stock if 'allow_unmanaged_stock' in request.model_fields_set else previous
    if unmanaged and (supplier_code != 'northfinder' or request.shop_code != 'biketrek' or result['brands'] != ['NORTHFINDER']):
        raise AvailabilityError('supplier_availability_publication_scope_conflict', 409)
    if result['enabled'] == request.enabled and previous == unmanaged:
        return result
    if request.enabled and result['blockers'] and (not result['enabled'] or (unmanaged and not previous)):
        raise AvailabilityError(result['blockers'][0], 409)
    try:
        config_io.set_availability_publication(supplier_code, current, {
            'enabled': request.enabled, 'shop_code': request.shop_code, 'brands': result['brands'], 'allow_unmanaged_stock': unmanaged})
    except SupplierPrefixError as error:
        raise AvailabilityError(error.code, error.status) from None
    return await preview(db, supplier_code, request.shop_code, request.brands)


def _stock_states(observation):
    allowed = {'null', 'empty_string', 'omitted', 'number', 'invalid', 'boolean', 'string'}
    fields = {name + suffix for name in ('variant', 'variant_detail', 'parent')
              for suffix in ('', '_basket', '_availability')}
    return {k: v for k, v in (observation or {}).items() if k in fields and isinstance(v, str) and v in allowed}


async def stock_evidence(db, supplier_code, product_id):
    """Read one mapped variant using the same source and boundaries as the label worker."""
    configured = publisher.policies(read_only=True)
    policy = next((p for code, p, _ in configured if code == supplier_code), None)
    if supplier_code != 'northfinder' or not policy or (policy['shop_code'], policy['brands']) != ('biketrek', ['NORTHFINDER']):
        raise AvailabilityError('supplier_availability_publication_disabled', 409)
    shop_code = policy['shop_code']
    target = (await db.execute(publisher.policy_targets(select(Shop.id, ShopProduct.id), supplier_code, policy, configured)
                              .where(Product.id == product_id, ShopProduct.is_variant.is_(True)).distinct())).all()
    if len(target) != 1:
        raise AvailabilityError('product_publication_mapping_missing', 404)
    try:
        row = await product_editor.detail(db, product_id)
        mapping, identity = publisher.publication.target(row, shop_code)
        await publisher.publication._assert_mapping(db, row, mapping, target[0][0])
        if not identity.get('variant_code') or not identity.get('variant_id'):
            raise AvailabilityError('stock_publication_identity_unverified', 409)
        fingerprint = publisher.publication.fingerprint(shop_code)
        own_pieces = await db.scalar(select(publisher._confirmed_local_stock(product_id, target[0][0])))
        await db.rollback()
        observed = await publisher.transport.read_availability_many(shop_code, [identity], fingerprint,
                                                                   allow_unmanaged_stock=True)
        base = {'supplier': supplier_code, 'shop_code': shop_code, 'product_id': product_id,
                'allow_unmanaged_stock': policy.get('allow_unmanaged_stock') is True, 'positive_confirmed_own_stock': own_pieces,
                'external_write_enabled': False}
        remote = observed.get(identity['code'])
        if isinstance(remote, publisher.transport.source.SourceError):
            states = _stock_states(getattr(remote, 'stock_observation', None))
            if states:
                return {**base, 'identity': identity, 'error': remote.code, 'stock_observation': states}
            raise remote
        if remote is None:
            raise AvailabilityError('stock_publication_source_missing', 404)
        source = remote['identity']
        if any(source.get(k) != v for k, v in identity.items()):
            raise AvailabilityError('product_publication_identity_changed', 409)
    except (product_editor.EditorError, publisher.transport.source.SourceError) as error:
        raise AvailabilityError(error.code, error.status) from None
    leaf = remote['leaf']
    unmanaged = remote.get('unmanaged_stock') or {}
    return {**base, 'identity': {k: source[k] for k in ('code', 'parent_code', 'variant_code', 'variant_id', 'product_id')},
            'error': None,
            'unmanaged': bool(unmanaged), 'stock': leaf['stock'], 'availability': leaf['availability'],
            'can_add_to_basket_yn': leaf.get('can_add_to_basket_yn'),
            'effective_basket': unmanaged.get('can_add_to_basket_yn', leaf.get('can_add_to_basket_yn')),
            'parent_basket': unmanaged.get('parent_basket'),
            'parent_availability': unmanaged.get('parent_availability'),
            'stock_observation': _stock_states(remote.get('stock_observation'))}
