"""Availability-only evidence for an exact BIKETREK variant without native inventory tracking."""
from collections import defaultdict

from inventory_hub.services import stock_publication_source as source
from inventory_hub.services.stock_sync_source import batch_groups


def empty_stock(value):
    return value is None or value == ''


def _label(row):
    if 'availability' not in row:
        raise source.SourceError('supplier_availability_unmanaged_fields_missing', 409)
    value = row['availability']
    if value is None or value == '':
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 100 or not value.isprintable():
        raise source.SourceError('supplier_availability_publication_remote_unknown', 422)
    return value


def _parent_rows(response, codes):
    rows = response.get('products') if isinstance(response, dict) else None
    if (not isinstance(rows, list) or not source._messages_ok(response.get('messages'))
            or any(type(response.get(k)) is not int for k in
                   ('current_page', 'number_of_pages', 'current_page_items', 'number_of_items'))
            or response['current_page'] != 1 or response['number_of_pages'] not in ((1,) if rows else (0, 1))
            or response['current_page_items'] != len(rows) or response['number_of_items'] != len(rows)
            or any(not isinstance(row, dict) or not isinstance(row.get('code'), str) for row in rows)):
        raise source.SourceError('stock_publication_invalid_response')
    parents = {r['code']: r for r in rows}
    if len(parents) != len(rows) or not set(parents) <= set(codes):
        raise source.SourceError('stock_publication_identity_changed', 409)
    return parents


def _field_state(row, key):
    if key not in row:
        return 'omitted'
    value = row[key]
    if value is None:
        return 'null'
    if value == '':
        return 'empty_string'
    if key == 'stock':
        try:
            source._quantity(value)
            return 'number'
        except source.SourceError:
            return 'invalid'
    if key == 'can_add_to_basket_yn':
        return 'boolean' if type(value) is bool else 'invalid'
    return 'string' if isinstance(value, str) else 'invalid'


def _from_parent(parent, short, target):
    if parent is None:
        raise source.SourceError('supplier_availability_parent_missing', 409)
    if (not source._messages_ok(parent.get('messages')) or not source._identifier(parent.get('product_id'))
            or parent['product_id'] != target['product_id'] or parent.get('set_yn', False) is not False
            or not isinstance(parent.get('variants'), list)):
        raise source.SourceError('stock_publication_identity_changed', 409)
    # Reject a reused ID as well as a duplicated code within the family's native variant list.
    matches = [leaf for leaf in parent['variants'] if isinstance(leaf, dict)
               and (leaf.get('code') == target['code'] or leaf.get('variant_id') == target['variant_id'])]
    if len(matches) != 1 or not source._messages_ok(matches[0].get('messages')):
        raise source.SourceError('stock_publication_identity_changed', 409)
    detail = matches[0]
    identity = source._identity({**{'product_code': parent['code'], 'product_id': parent['product_id']}, **detail}, target)
    if identity != source._identity(short, target):
        raise source.SourceError('stock_publication_identity_changed', 409)
    evidence = {name + suffix: _field_state(row, key)
                for name, row in [('variant', short), ('variant_detail', detail), ('parent', parent)]
                for suffix, key in [('', 'stock'), ('_basket', 'can_add_to_basket_yn'), ('_availability', 'availability')]}
    try:
        return _empty_variant(identity, parent, detail, short, evidence)
    except source.SourceError as failure:
        failure.stock_observation = evidence
        raise


def _empty_variant(identity, parent, detail, short, evidence):
    if 'stock' not in parent or not ('stock' in detail or 'stock' in short):
        raise source.SourceError('supplier_availability_unmanaged_fields_missing', 409)
    if not empty_stock(detail.get('stock')) or not empty_stock(short.get('stock')):
        raise source.SourceError('supplier_availability_unmanaged_stock_conflict', 409)
    # Parent totals may describe the whole family. Never use them as this variant's quantity.
    if not empty_stock(parent['stock']):
        raise source.SourceError('supplier_availability_parent_stock_set', 409)
    parent_label = _label(parent)
    leaf_label = _label(detail if 'availability' in detail else short)
    if 'availability' in short and _label(short) != leaf_label:
        raise source.SourceError('product_publication_remote_changed', 409)
    if leaf_label and (parent_label or '').casefold() == 'skladom' and leaf_label.casefold() != 'skladom':
        raise source.SourceError('supplier_availability_parent_skladom', 409)
    key = 'can_add_to_basket_yn'
    basket = detail.get(key, short.get(key))
    parent_basket = parent.get(key)
    corroborated = key in short and key in detail and short[key] is detail[key]
    inherited = basket is None and corroborated and type(parent_basket) is bool
    if (type(basket) is not bool and not inherited) or (key in short and short[key] is not basket):
        raise source.SourceError('supplier_availability_remote_visibility_unknown', 422)
    proof = {'parent_stock': None, 'parent_availability': parent_label, key: parent_basket if inherited else basket}
    if corroborated and type(parent_basket) is bool:
        proof['parent_basket'] = parent_basket
    return {'identity': identity, 'options': None, 'leaf': {
        'code': identity['code'], 'stock': None, 'availability': leaf_label or parent_label, 'can_add_to_basket_yn': basket},
        'unmanaged_stock': proof,
        'stock_observation': evidence}


def read_parents(client, short_rows, targets, observations):
    """Complete the thin variant response only for eligible exact targets in this original batch."""
    required = defaultdict(list)
    rows = {row['code']: row for row in short_rows}
    for target in targets:
        code = target['code']
        error = observations[code]
        if (isinstance(error, source.SourceError) and error.code == 'stock_publication_stock_unknown'
                and empty_stock(rows[code].get('stock'))):
            required[target['parent_code']].append(target)
    if not required:
        return
    parent_targets = [{'code': code, 'parent_code': code, 'variant_code': None, 'product_id': items[0]['product_id']}
                      for code, items in required.items()]
    for group in batch_groups(parent_targets):
        codes = [t['code'] for t in group['targets']]
        try:
            response = source._request(client, 'get', 'products', params={
                'codes': ';'.join(codes), 'variants_yn': 'true', 'page': 1, 'current_page_items': 100})
            parents = _parent_rows(response, codes)
        except source.SourceError as failure:
            for code in codes:
                observations.update({target['code']: failure for target in required[code]})
            continue
        for code in codes:
            for target in required[code]:
                leaf = target['code']
                try:
                    observations[leaf] = _from_parent(parents.get(code), rows[leaf], target)
                except source.SourceError as failure:
                    observations[leaf] = failure
