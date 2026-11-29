"""Durable operator-selected merchandising publications, independent of stock.

A committed sending intent is a fence even across a restart. An uncertain PUT
never becomes retryable merely because a subsequent read happens to match.
"""
from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import and_, case, func, or_, select, text

from inventory_hub.db_models import Product, Shop
from inventory_hub.db_models_ext import ShopProduct
from inventory_hub.product_editor_models import ProductEditorOverride, ProductEditorPublication
from inventory_hub.services import product_editor as editor, product_publication_source as transport
from inventory_hub.services.catalog import CatalogError
from inventory_hub.services.catalog_import import shop_config
from inventory_hub.services.upgates import connection_fingerprint


ERROR = editor.EditorError


def fingerprint(shop):
    try:
        config = shop_config(shop)
        value = connection_fingerprint(config.get('upgates_api_base_url'), config.get('upgates_login'))
    except (CatalogError, OSError, ValueError, TypeError):
        value = None
    if value is None:
        raise ERROR('product_publication_connection_missing', 422)
    return value


def target(row, shop_code):
    shop = next((item for item in row['shops'] if item['shop_code'] == shop_code), None)
    if shop and shop.get('shared_stock'):
        raise ERROR('product_publication_shared_sales', 422)
    mapping = shop.get('mapping') if shop else None
    if not shop or not shop['mapped'] or not mapping:
        raise ERROR('product_publication_mapping_missing', 422)
    code = mapping['variant_code'] if mapping['is_variant'] else mapping['code']
    identity = {'code': code, 'parent_code': mapping['parent_code'] if mapping['is_variant'] else code,
                'variant_code': code if mapping['is_variant'] else None}
    for field, key in (('external_product_id', 'product_id'), ('external_variant_id', 'variant_id')):
        value = mapping.get(field)
        if value is not None:
            if not isinstance(value, str) or not value.isdigit() or int(value) <= 0:
                raise ERROR('product_publication_identity_changed')
            identity[key] = int(value)
    try:
        transport.source._target(identity)
    except transport.source.SourceError as exc:
        raise ERROR(exc.code, exc.status) from None
    return shop, identity


def source_signature(row, shop_code):
    shop, identity = target(row, shop_code)
    return editor._digest({'revision': row['revision'], 'sku': row['sku'], 'eans': row['eans'],
        'attributes': row['attributes'], 'image_url': row['image_url'], 'variant': row['variant'],
        'effective': shop['effective'], 'mapping': shop['mapping'], 'identity': identity})


def summary(record):
    document = record.document
    return {'id': record.id, 'product_id': record.product_id, 'shop_code': document['shop_code'],
        'state': record.state, 'fields': document['fields'], 'revision': document['revision'],
        'before': document['before'], 'after': document['after'], 'payload': document['payload'],
        'expires_at': document['expires_at'], 'error': document.get('error'),
        'observed': document.get('observed'), 'resolution_note': document.get('resolution_note'),
        'price_basis': 'base_list_price_incl_vat', 'keeps_discounts': True,
        **({key: document.get(key) for key in ('workflow', 'source_code', 'hub_sku', 'source_sha256',
             'no_op', 'protected_changes', 'rollback_of')} if document.get('workflow') == 'atomer_content' else {})}


def _transport(document):
    if document.get('workflow') == 'atomer_content':
        from inventory_hub.services import atomer_content_source
        return atomer_content_source
    return transport


async def _read_document(selected, document):
    if document.get('workflow') == 'supplier_availability' and document.get('allow_unmanaged_stock'):
        from inventory_hub.services.supplier_availability_publication import read_document
        return await read_document(document)
    return await selected.read_remote(document['shop_code'], document['identity'], document['fingerprint'],
                                      prices='sale_price_gross' in document['fields'])


def _matches(remote, document, expected):
    selected = _transport(document)
    observed = _observed_values(selected, remote, document)
    if remote['options'] != document['options']:
        return False
    if document.get('workflow') == 'atomer_content':
        from inventory_hub.services.atomer_content import protected_changes
        return selected.compare_values(observed, expected) and not protected_changes(remote, document)
    return observed == expected


def _observed_values(selected, remote, document):
    if document.get('workflow') == 'supplier_availability' and 'parent_basket' in document['before']:
        return selected.field_values(remote, document['fields'], remote['options'], track_parent_basket=True)
    return selected.field_values(remote, document['fields'], remote['options'])


async def _lock(db, product_id, shop_id):
    key = int(editor._digest(['product-publication', product_id, shop_id])[:15], 16)
    await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': key})


async def _inflight(db, product_id, shop_id, except_id=None):
    query = select(ProductEditorPublication.id).where(ProductEditorPublication.product_id == product_id,
        ProductEditorPublication.shop_id == shop_id, ProductEditorPublication.state.in_(('sending', 'uncertain')))
    if except_id:
        query = query.where(ProductEditorPublication.id != except_id)
    if await db.scalar(query):
        raise ERROR('product_publication_inflight')


async def _get(db, identifier, lock=False):
    statement = select(ProductEditorPublication).where(ProductEditorPublication.id == identifier)
    if lock:
        statement = statement.with_for_update()
    record = await db.scalar(statement.execution_options(populate_existing=True))
    if record is None:
        raise ERROR('product_publication_missing', 404)
    return record


async def get(db, identifier):
    return summary(await _get(db, identifier))


async def history(db, product_id):
    # Recovery must remain discoverable even after many newer previews for the
    # other shop. The existing fence admits at most one pending operation per
    # product/shop; keep these ahead of recent history without unbounding reads.
    pending = ProductEditorPublication.state.in_(['sending', 'uncertain'])
    items = (await db.scalars(select(ProductEditorPublication).where(ProductEditorPublication.product_id == product_id)
        .order_by(case((pending, 0), else_=1), ProductEditorPublication.created_at.desc(),
                  ProductEditorPublication.id.desc()).limit(20))).all()
    return {'items': [summary(item) for item in items]}


async def preview(db, product_id, request):
    row = await editor.detail(db, product_id)
    if request.expected_revision != row['revision']:
        raise ERROR('product_editor_changed')
    shop, identity = target(row, request.shop_code)
    shop_id = await db.scalar(select(Shop.id).where(Shop.code == request.shop_code, Shop.is_active.is_(True)))
    await _inflight(db, product_id, shop_id)
    await _assert_mapping(db, row, shop, shop_id)
    frozen_fingerprint = fingerprint(request.shop_code)
    signature = source_signature(row, request.shop_code)
    # No open DB transaction is held across external calls.
    await db.rollback()
    try:
        remote = await transport.read_remote(request.shop_code, identity, frozen_fingerprint,
            prices='sale_price_gross' in request.fields)
        expected_id = shop['mapping']['external_id']
        actual_id = remote['identity']['variant_id'] if identity['variant_code'] else remote['identity']['product_id']
        if expected_id and str(expected_id) != str(actual_id):
            raise ERROR('product_publication_identity_changed')
        patch = transport.build_patch(row, shop, remote, request.fields)
    except transport.source.SourceError as exc:
        raise ERROR(exc.code, exc.status) from None
    current = await editor.detail(db, product_id)
    if source_signature(current, request.shop_code) != signature:
        raise ERROR('product_editor_changed')
    identifier = str(uuid4())
    record = ProductEditorPublication(id=identifier, product_id=product_id, shop_id=shop_id, state='ready',
        document={'shop_code': request.shop_code, 'fields': request.fields, 'revision': row['revision'],
            'signature': signature, 'identity': remote['identity'], 'fingerprint': frozen_fingerprint,
            'options': remote['options'], 'desired_values': editor.publication_values(row['common'], row['variant'], shop['effective']), 'expires_at': (editor.now() + timedelta(minutes=30)).isoformat(), **patch})
    db.add(record)
    await db.commit()
    return summary(record)


async def send(db, identifier):
    record = await _get(db, identifier)
    product_id, shop_id, document = record.product_id, record.shop_id, deepcopy(record.document)
    selected = _transport(document)
    if record.state != 'ready':
        return summary(record)  # repeated browser requests never send another PUT
    if document.get('workflow') == 'supplier_availability' and document.get('allow_unmanaged_stock'):
        from inventory_hub.services.supplier_availability_publication import send_batch
        await send_batch(db, [identifier])
        return summary(await _get(db, identifier))
    await db.rollback()
    if editor.now().isoformat() > document['expires_at']:
        raise ERROR('product_publication_expired')
    if fingerprint(document['shop_code']) != document['fingerprint']:
        raise ERROR('product_publication_target_changed')
    try:
        remote = await selected.read_remote(document['shop_code'], document['identity'], document['fingerprint'],
                prices='sale_price_gross' in document['fields'])
        if not _matches(remote, document, document['before']):
            raise ERROR('product_publication_remote_changed')
    except transport.source.SourceError as exc:
        raise ERROR(exc.code, exc.status) from None
    await _lock(db, product_id, shop_id)
    record = await _get(db, identifier, lock=True)
    if record.state != 'ready':
        return summary(record)
    await _inflight(db, product_id, shop_id, identifier)
    # Freeze source state under the same identity lock used by import/save.
    await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': editor.IDENTITY_WRITE_LOCK})
    if document.get('workflow') == 'atomer_content':
        from inventory_hub.services.atomer_content import validate_local
        await validate_local(db, record, document)
    else:
        current = await editor.detail(db, product_id)
        current_shop, _ = target(current, document['shop_code'])
        await _assert_mapping(db, current, current_shop, shop_id)
        if source_signature(current, document['shop_code']) != document['signature']:
            raise ERROR('product_editor_changed')
    from inventory_hub.services.merchandising_write_guard import require_target_available
    if document.get('workflow') == 'supplier_availability':
        from inventory_hub.services.supplier_availability_publication import validate
        await validate(db, document, product_id)
    try:
        await require_target_available(db, document['shop_code'], document['identity']['parent_code'], publication_id=record.id, availability='availability' in document['fields'])
    except CatalogError as exc:
        raise ERROR('product_publication_inflight', exc.status) from None
    record.state, record.updated_at = 'sending', editor.now()
    await db.commit()  # durable intent before one possible remote side effect
    error, state, observed = None, 'uncertain', None
    try:
        # Re-check after the durable fence closes the cross-request stale-read race.
        remote = await selected.read_remote(document['shop_code'], document['identity'], document['fingerprint'],
                prices='sale_price_gross' in document['fields'])
        if not _matches(remote, document, document['before']):
            state, error = 'rejected', 'product_publication_remote_changed'
        else:
            await selected.write_once(document['shop_code'], document['identity'], document['fingerprint'], document['payload'])
            remote = await selected.read_remote(document['shop_code'], document['identity'], document['fingerprint'],
                prices='sale_price_gross' in document['fields'])
            observed = selected.field_values(remote, document['fields'], document['options'])
            if document.get('workflow') == 'atomer_content':
                from inventory_hub.services.atomer_content import protected_changes
                document['protected_changes'] = protected_changes(remote, document)
            if _matches(remote, document, document['after']):
                state = 'completed'
            else:
                error = 'product_publication_readback_mismatch'
    except transport.source.SourceError as exc:
        error = exc.code
        # Even GET/readback errors after an acknowledged write remain uncertain.
        # Conservative fence is intentional; no automatic repeat follows.
    await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': editor.IDENTITY_WRITE_LOCK})
    record = await _get(db, identifier, lock=True)
    if record.state != 'sending':
        return summary(record)
    if state == 'completed':
        if document.get('workflow') == 'atomer_content':
            from inventory_hub.services.atomer_content import record_receipt
            await record_receipt(db, document, remote)
        else:
            await _record_receipt(db, product_id, identifier, document)
    record.state, record.updated_at = state, editor.now()
    record.document = {**document, 'error': error, 'observed': observed}
    await db.commit()
    return summary(record)


async def resolve(db, identifier, request):
    record = await _get(db, identifier)
    if record.state not in ('sending', 'uncertain'):
        return summary(record)
    if record.state == 'sending' and editor.now() - record.updated_at < timedelta(minutes=5):
        raise ERROR('product_publication_still_sending')
    document, product_id = deepcopy(record.document), record.product_id
    selected = _transport(document)
    await db.rollback()
    try:
        remote = await _read_document(selected, document)
        observed = _observed_values(selected, remote, document)
    except transport.source.SourceError as exc:
        raise ERROR(exc.code, exc.status) from None
    await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': editor.IDENTITY_WRITE_LOCK})
    record = await _get(db, identifier, lock=True)
    if record.state not in ('sending', 'uncertain'):
        return summary(record)
    matches = _matches(remote, document, document['after'])
    if document.get('workflow') == 'atomer_content':
        from inventory_hub.services.atomer_content import protected_changes
        document['protected_changes'] = protected_changes(remote, document)
    if matches:
        if document.get('workflow') == 'atomer_content':
            from inventory_hub.services.atomer_content import record_receipt
            await record_receipt(db, document, remote)
        else:
            await _record_receipt(db, product_id, identifier, document)
    record.state = 'completed' if matches else 'resolved'
    record.updated_at = editor.now()
    record.document = {**document, 'observed': observed, 'resolution_note': request.note,
        'original_request_settled': True, 'resolved_at': editor.now().isoformat()}
    await db.commit()
    return summary(record)


async def refresh_attributes(db, product_id):
    """Read one mapped leaf, enrich missing canonical axes; never PUT or scan siblings."""
    from inventory_hub.db_models_ext import ProductVariantAttribute
    from inventory_hub.services.upgates import variant_attributes
    row = await editor.detail(db, product_id)
    shops = sorted((s for s in row['shops'] if s['mapped'] and s.get('mapping', {}).get('is_variant')),
                   key=lambda s: (s['shop_code'] != 'xtrek', s['shop_code']))
    if not shops:
        raise ERROR('product_publication_mapping_missing', 422)
    shop_code = shops[0]['shop_code']
    shop, identity = target(row, shop_code)
    frozen_fingerprint = fingerprint(shop_code)
    expected_mapping = deepcopy(shop['mapping'])
    await db.rollback()
    try:
        remote = await transport.read_remote(shop_code, identity, frozen_fingerprint)
    except transport.source.SourceError as exc:
        raise ERROR(exc.code, exc.status) from None
    expected_id = expected_mapping['external_id']
    if expected_id and str(expected_id) != str(remote['identity']['variant_id']):
        raise ERROR('product_publication_identity_changed')
    attrs = variant_attributes(remote['leaf'])
    if not attrs:
        raise ERROR('product_editor_attributes_unavailable', 422)
    await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': editor.IDENTITY_WRITE_LOCK})
    current = await editor.detail(db, product_id)
    current_shop, _ = target(current, shop_code)
    if current_shop['mapping'] != expected_mapping:
        raise ERROR('product_publication_identity_changed')
    existing = set(await db.scalars(select(ProductVariantAttribute.attribute_name)
        .where(ProductVariantAttribute.product_id == product_id)))
    for position, attribute in enumerate(attrs):
        if attribute['name'] not in existing:
            db.add(ProductVariantAttribute(product_id=product_id, attribute_name=attribute['name'],
                attribute_value=attribute['value'], display_order=position))
    await db.commit()
    return await editor.detail(db, product_id)


async def _record_receipt(db, product_id, identifier, document):
    await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': editor.IDENTITY_WRITE_LOCK})
    override = await db.scalar(select(ProductEditorOverride).where(ProductEditorOverride.product_id == product_id)
        .with_for_update().execution_options(populate_existing=True))
    if override is None:
        return
    data = deepcopy(override.data)
    receipts = data.setdefault('published', {}).setdefault(document['shop_code'], {})
    for field in document['fields']:
        receipts[field] = {'value': document['desired_values'][field], 'publication_id': identifier,
                           'verified_at': editor.now().isoformat()}
    override.data, override.updated_at = data, editor.now()


async def _assert_mapping(db, row, shop, shop_id):
    """Reject case aliases and multiply owned leaf IDs before any remote write."""
    mapping = shop['mapping']
    code = mapping['variant_code'] if mapping['is_variant'] else mapping['code']
    leaf_code = ShopProduct.external_code
    duplicates = [func.lower(leaf_code) == code.lower()]
    if mapping['external_id']:
        duplicates.append(and_(ShopProduct.is_variant == mapping['is_variant'], ShopProduct.native_id == mapping['external_id']))
    duplicate = await db.scalar(select(ShopProduct.id).where(ShopProduct.shop_id == shop_id,
        ShopProduct.product_id != row['id'], or_(*duplicates)).limit(1))
    sku_alias = await db.scalar(select(Product.id).where(Product.id != row['id'], func.lower(Product.sku) == row['sku'].lower()).limit(1))
    if duplicate or sku_alias:
        raise ERROR('product_publication_identity_changed')
