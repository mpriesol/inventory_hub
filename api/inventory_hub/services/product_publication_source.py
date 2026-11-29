"""Selected merchandising fields on one exact Upgates leaf, with one PUT only."""
import asyncio
from copy import deepcopy
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from inventory_hub.services import stock_publication_source as source
from inventory_hub.services.upgates import variant_attributes


def _read(client, target):
    variant = target['variant_code'] is not None
    result = source._request(client, 'get', 'products/variants' if variant else 'products',
        params={'variant_codes' if variant else 'codes': target['code'], 'page': 1, 'current_page_items': 100,
                **({} if variant else {'variants_yn': False})})
    row = source._one(result, 'variants' if variant else 'products')
    # Shared identity validation also rejects sets/parents posing as physical leaves.
    identity = source._identity(row, target)
    return {'identity': identity, 'leaf': row}


def _options(client, *, read=None):
    options = {}
    for resource in ('config', 'languages', 'pricelists'):
        try:
            options[resource] = (read or source._request)(client, 'get', resource).get(resource)
        except source.SourceError as exc:
            exc.catalog_resource = resource
            raise
    config = options['config'] or {}
    languages = options['languages']
    lists = options['pricelists']
    if (not isinstance(config, dict) or not isinstance(config.get('prices_with_vat_yn'), bool)
            or not isinstance(languages, list) or not isinstance(lists, list)):
        raise source.SourceError('product_publication_price_settings_unknown', 422)
    language = [v for v in languages if isinstance(v, dict) and v.get('language_id') == 'sk' and v.get('active_yn') is True]
    defaults = [v for v in lists if isinstance(v, dict) and v.get('default_yn') is True and isinstance(v.get('name'), str)]
    if len(language) != 1 or language[0].get('currency_id') != 'EUR' or len(defaults) != 1:
        raise source.SourceError('product_publication_price_settings_unknown', 422)
    return {'prices_with_vat': config['prices_with_vat_yn'], 'language': 'sk', 'currency': 'EUR', 'pricelist': defaults[0]['name']}


def _read_remote(shop, target, fingerprint, prices):
    client = source._client(shop, fingerprint)
    try:
        result = _read(client, source._target(target))
        result['options'] = _options(client) if prices else None
        # JSONB and API responses store exact decimals as strings, never floats.
        return plain(result)
    finally:
        client.session.close()


def plain(value):
    if isinstance(value, Decimal):
        return format(value, 'f')
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [plain(item) for item in value]
    return value


async def read_remote(shop, target, fingerprint, prices=False):
    return await asyncio.to_thread(_read_remote, shop, target, fingerprint, prices)


def _availability_observations(payload, targets):
    """Validate one complete filtered page, then isolate exact leaf failures.

    The documented page counts describe returned rows, not the requested codes.
    A missing leaf is an error for that code; it is never an empty stock value.
    Orderability is unrelated to this availability-only workflow.
    """
    key = 'variants' if targets[0]['variant_code'] is not None else 'products'
    if not isinstance(payload, dict) or not source._messages_ok(payload.get('messages')):
        raise source.SourceError('stock_publication_invalid_response')
    rows = payload.get(key)
    metadata = [payload.get(field) for field in ('current_page', 'current_page_items', 'number_of_items', 'number_of_pages')]
    if (not isinstance(rows, list) or any(type(value) is not int for value in metadata)
            or metadata[:3] != [1, len(rows), len(rows)]
            or metadata[3] not in ((0, 1) if not rows else (1,))
            or len(rows) > len(targets)
            or any(not isinstance(row, dict) or not isinstance(row.get('code'), str) for row in rows)):
        raise source.SourceError('stock_publication_invalid_response')
    by_code = {row['code']: row for row in rows}
    if len(by_code) != len(rows) or not set(by_code) <= {target['code'] for target in targets}:
        raise source.SourceError('stock_publication_identity_changed', 409)
    result = {}
    for target in targets:
        code = target['code']
        if code not in by_code:
            result[code] = source.SourceError('stock_publication_source_missing', 409)
            continue
        try:
            row = by_code[code]
            single = {key: [row], 'current_page': 1, 'current_page_items': 1,
                      'number_of_items': 1, 'number_of_pages': 1}
            observed = source._observation(single, target)
            if not isinstance(row.get('availability'), str):
                raise source.SourceError('supplier_availability_publication_remote_unknown', 422)
            result[code] = {'identity': observed['identity'], 'options': None,
                'leaf': {'code': code, 'stock': observed['quantity'], 'availability': row['availability'],
                         'archived_yn': row.get('archived_yn'), 'can_add_to_basket_yn': row.get('can_add_to_basket_yn')}}
        except source.SourceError as error:
            result[code] = error
    return result


def _read_availability_many(shop, targets, fingerprint, *, allow_unmanaged_stock=False):
    from inventory_hub.services.stock_sync_source import batch_groups, _consistent_identities
    groups = batch_groups(targets)
    client = source._client(shop, fingerprint)
    try:
        result = {}
        for group in groups:
            # One request per bounded kind/filter group. No per-leaf fallback,
            # network retry, or parsing of an incomplete page as success.
            payload = source._request(client, 'get', group['path'], params={
                group['filter']: ';'.join(target['code'] for target in group['targets']),
                'page': 1, 'current_page_items': 100})
            try:
                observations = _availability_observations(payload, group['targets'])
                if allow_unmanaged_stock and shop == 'biketrek' and group['path'] == 'products/variants':
                    from inventory_hub.services.northfinder_unmanaged_stock import read_parents
                    read_parents(client, payload['variants'], group['targets'], observations)
                result.update(observations)
            except source.SourceError as error:
                result.update({target['code']: error for target in group['targets']})
        valid = {code: {'observation': {'identity': value['identity']}}
                 for code, value in result.items() if not isinstance(value, source.SourceError)}
        try:
            _consistent_identities(valid)
        except source.SourceError as error:
            result.update({code: error for code in valid})
        return result
    finally:
        client.session.close()


async def read_availability_many(shop, targets, fingerprint, *, allow_unmanaged_stock=False):
    """Return a remote observation or a safe SourceError for each exact code."""
    return await asyncio.to_thread(_read_availability_many, shop, targets, fingerprint, allow_unmanaged_stock=allow_unmanaged_stock)


def money(value):
    try:
        if value is None or isinstance(value, bool):
            raise ValueError
        result = Decimal(str(value))
        if not result.is_finite() or result < 0 or result > Decimal('9999999999.99'):
            raise ValueError
        return result
    except (ValueError, InvalidOperation):
        raise source.SourceError('product_publication_price_unknown', 422) from None


def field_values(remote, fields, options, *, track_parent_basket=False):
    leaf = remote['leaf']
    values = {}
    if 'availability' in fields:
        if 'unmanaged_stock' in remote:
            proof = remote['unmanaged_stock']
            values.update(availability=leaf['availability'], remote_stock=None,
                          parent_stock=proof['parent_stock'], parent_availability=proof['parent_availability'],
                          can_add_to_basket_yn=leaf['can_add_to_basket_yn'])
            if track_parent_basket:
                if type(proof.get('parent_basket')) is not bool:
                    raise source.SourceError('supplier_availability_remote_visibility_unknown', 422)
                values['parent_basket'] = proof['parent_basket']
                values['effective_basket'] = proof['can_add_to_basket_yn']
        else:
            if not isinstance(leaf.get('availability'), str):
                raise source.SourceError('supplier_availability_publication_remote_unknown', 422)
            values.update(availability=leaf['availability'], remote_stock=source._quantity(leaf.get('stock')))
    for field in ('archived_yn', 'can_add_to_basket_yn'):
        if field in fields:
            if field == 'can_add_to_basket_yn' and 'effective_basket' in values:
                continue
            if type(leaf.get(field)) is not bool:
                raise source.SourceError('supplier_availability_remote_visibility_unknown', 422)
            values[field] = leaf[field]
    if 'name' in fields:
        values['name'] = next((r.get('title') for r in leaf.get('descriptions', []) if r.get('language') == 'sk'), None)
    if 'visible' in fields:
        values['visible'] = leaf.get('active_yn')
    if 'ean' in fields:
        values['ean'] = leaf.get('ean') or ''
    if 'attributes' in fields:
        values['attributes'] = sorted(variant_attributes(leaf), key=lambda a: a['name'])
    if 'image_url' in fields:
        image = leaf.get('image')
        values['image_url'] = (image.get('url') if isinstance(image, dict) else image) or next((r.get('url')
            for r in leaf.get('images', []) if r.get('main_yn') is True), None)
    if 'sale_price_gross' in fields:
        price = next((p for p in leaf.get('prices', []) if p.get('language') == options['language']), {})
        lists = [p for p in price.get('pricelists', []) if p.get('name') == options['pricelist']]
        if len(lists) != 1:
            raise source.SourceError('product_publication_price_unknown', 422)
        vat = money(price.get('vat'))
        if vat > 100:
            raise source.SourceError('product_publication_price_unknown', 422)
        original = money(lists[0].get('price_original'))
        values['sale_price_gross'] = format((original if options['prices_with_vat'] else original * (1 + vat / 100)).quantize(Decimal('.01')), 'f')
        # Discounts/action prices remain untouched, and participate in stale checks.
        values['price_original'] = format(original.quantize(Decimal('.01')), 'f')
        values['vat'] = format(vat.quantize(Decimal('.01')), 'f')
        values['product_discount'] = format(money(lists[0]['product_discount']).normalize(), 'f') if lists[0].get('product_discount') is not None else None
        values['price_sale'] = format(money(lists[0]['price_sale']).quantize(Decimal('.01')), 'f') if lists[0].get('price_sale') is not None else None
    return values


def build_patch(row, shop, remote, fields):
    options = remote['options']
    identity = remote['identity']
    before = field_values(remote, fields, options)
    after = deepcopy(before)
    leaf = {'code': identity['code']}
    for field in fields:
        if field == 'name':
            if identity['variant_code'] is not None:
                raise source.SourceError('product_publication_variant_name_unsupported', 422)
            after[field] = shop['effective']['name']
            leaf['descriptions'] = [{'language': 'sk', 'title': after[field]}]
        elif field == 'visible':
            value = shop['effective']['visible']
            if type(value) is not bool:
                raise source.SourceError('product_publication_visibility_unknown', 422)
            after[field] = leaf['active_yn'] = value
        elif field == 'ean':
            if len(row['eans']) > 1:
                raise source.SourceError('product_publication_multiple_barcodes', 422)
            after[field] = leaf['ean'] = row['eans'][0] if row['eans'] else ''
        elif field == 'attributes':
            if identity['variant_code'] is None:
                raise source.SourceError('product_publication_parent_attributes_unsupported', 422)
            after[field] = sorted(row['attributes'], key=lambda a: a['name'])
            leaf['parameters'] = [{'descriptions': [{'language': 'sk', 'name': a['name']}],
                'values': [{'descriptions': [{'language': 'sk', 'value': a['value']}]}]} for a in row['attributes']]
        elif field == 'image_url':
            if not row['image_url']:
                raise source.SourceError('product_publication_image_unknown', 422)
            if identity['variant_code'] is None:
                raise source.SourceError('product_publication_parent_image_unsupported', 422)
            after[field] = row['image_url']
            leaf['image'] = {'url': row['image_url']}
        elif field == 'sale_price_gross':
            gross = money(shop['effective']['sale_price_gross'])
            vat = money(before['vat'])
            if row['variant']['vat_rate'] is not None and money(row['variant']['vat_rate']) != vat:
                raise source.SourceError('product_publication_vat_changed', 409)
            original = (gross if options['prices_with_vat'] else gross / (1 + vat / 100)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
            # Float is used only at the JSON-number boundary after decimal calculation.
            leaf['prices'] = [{'language': 'sk', 'pricelists': [{'name': options['pricelist'], 'price_original': float(original)}]}]
            after[field] = format((original if options['prices_with_vat'] else original * (1 + vat / 100)).quantize(Decimal('.01')), 'f')
            after['price_original'] = format(original.quantize(Decimal('.01')), 'f')
    product = leaf if identity['variant_code'] is None else {'code': identity['parent_code'], 'variants': [leaf]}
    return {'payload': {'products': [product]}, 'before': before, 'after': after}


def _write(shop, identity, fingerprint, payload):
    client = source._client(shop, fingerprint)
    try:
        result = source._request(client, 'put', 'products', payload=payload)
        if not source._acknowledged(result, identity):
            raise source.SourceError('product_publication_write_unconfirmed', uncertain=True)
    finally:
        client.session.close()


async def write_once(shop, identity, fingerprint, payload):
    await asyncio.to_thread(_write, shop, identity, fingerprint, payload)


def _availability_batch(items):
    """One availability/visibility envelope, grouping variants by their real parent."""
    if not 1 <= len(items) <= 20:
        raise source.SourceError('supplier_availability_invalid_batch', 422)
    products, identities = {}, []
    for item in items:
        identity = source._target(item['identity'], frozen=True)
        label = item['availability']
        if not isinstance(label, str) or not 0 < len(label) <= 100 or any(ord(c) < 32 for c in label):
            raise source.SourceError('supplier_availability_invalid_batch', 422)
        leaf = {'code': identity['code'], 'availability': label}
        flag = 'archived_yn' if identity['variant_code'] is None else 'can_add_to_basket_yn'
        if flag in item:
            restoring = (flag == 'can_add_to_basket_yn' and item[flag] is None
                         and item.get('restore_inherited_basket') is True)
            if type(item[flag]) is not bool and not restoring:
                raise source.SourceError('supplier_availability_invalid_batch', 422)
            leaf[flag] = item[flag]
        if identity['variant_code'] is None:
            if identity['code'] in products:
                raise source.SourceError('supplier_availability_invalid_batch', 422)
            products[identity['code']] = leaf
        else:
            parent = products.setdefault(identity['parent_code'], {'code': identity['parent_code'], 'variants': []})
            if 'variants' not in parent or any(v['code'] == leaf['code'] for v in parent['variants']):
                raise source.SourceError('supplier_availability_invalid_batch', 422)
            parent['variants'].append(leaf)
        identities.append(identity)
    return {'products': list(products.values())}, identities


def _write_availability_batch(shop, items, fingerprint):
    payload, identities = _availability_batch(items)
    client = source._client(shop, fingerprint)
    try:
        result = source._request(client, 'put', 'products', payload=payload)
        rows = result.get('products') if isinstance(result, dict) else None
        if (not isinstance(rows, list) or len(rows) != len(payload['products'])
                or any(not isinstance(row, dict) for row in rows)
                or {r.get('code') for r in rows} != {r['code'] for r in payload['products']}):
            raise source.SourceError('product_publication_write_unconfirmed', uncertain=True)
        for identity in identities:
            matches = [r for r in rows if r.get('code') == identity['parent_code']]
            if len(matches) != 1:
                raise source.SourceError('product_publication_write_unconfirmed', uncertain=True)
            parent = deepcopy(matches[0])
            if identity['variant_code'] is not None:
                variants = parent.get('variants')
                expected = next(p['variants'] for p in payload['products'] if p['code'] == identity['parent_code'])
                if (not isinstance(variants, list) or len(variants) != len(expected)
                        or any(not isinstance(v, dict) for v in variants)
                        or {v.get('code') for v in variants} != {v['code'] for v in expected}):
                    raise source.SourceError('product_publication_write_unconfirmed', uncertain=True)
                parent['variants'] = [v for v in variants if v.get('code') == identity['code']]
            if not source._acknowledged({**result, 'products': [parent]}, identity):
                raise source.SourceError('product_publication_write_unconfirmed', uncertain=True)
    finally:
        client.session.close()


async def write_availability_batch_once(shop, items, fingerprint):
    # Caller commits all sending intents before this one possible side effect.
    await asyncio.to_thread(_write_availability_batch, shop, items, fingerprint)
