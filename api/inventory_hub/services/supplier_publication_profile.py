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
    if current and {**current, 'enabled': True} != policy:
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
        'enabled': bool(current and current['enabled']), 'card_count': len({r.id for r in targets}),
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
    if result['enabled'] == request.enabled:
        return result
    if request.enabled and result['blockers']:
        raise AvailabilityError(result['blockers'][0], 409)
    try:
        config_io.set_availability_publication(supplier_code, current, {
            'enabled': request.enabled, 'shop_code': request.shop_code, 'brands': result['brands']})
    except SupplierPrefixError as error:
        raise AvailabilityError(error.code, error.status) from None
    return await preview(db, supplier_code, request.shop_code, request.brands)
