"""Paginated evidence from one retained original. Only compare fields printed on Atomer orders."""
import asyncio
from collections import Counter
from decimal import Decimal
import re

from inventory_hub.adapters import atomer_orders
from inventory_hub.services import atomer_order_exports as exports
from inventory_hub.services.identifiers import ProductIdentifierService


def field(element, name, max_length, optional=False):
    matches = element.findall(name)
    if not matches and optional:
        return None, True
    if len(matches) != 1 or len(matches[0]):
        return None, False
    value = (matches[0].text or '').strip()
    if not value:
        return None, optional
    if len(value) > max_length or not value.isprintable():
        return None, False
    return value, True


def item_row(item, number, state, position, order_issues):
    issues = list(order_issues)
    code, code_ok = field(item, 'ID', 100)
    if not code_ok:
        issues.append('code_invalid')
    ean, ean_ok = field(item, 'EAN_CODE', 14, optional=True)
    if not ean_ok or (ean and ProductIdentifierService.gtin_key(ean) is None):
        ean = None
        issues.append('ean_invalid')
    value, _ = field(item, 'COUNT', 40)
    quantity = None
    if value and re.fullmatch(r'[0-9]+(?:[.,][0-9]+)?', value):
        amount = Decimal(value.replace(',', '.'))
        if amount > 0:
            quantity = format(amount, 'f')
            if '.' in quantity:
                quantity = quantity.rstrip('0').rstrip('.')
    if quantity is None:
        issues.append('quantity_invalid')
    return {'order_number': number, 'state': state, 'line_ref': position,
            'code': code, 'ean': ean, 'quantity': quantity, 'issues': issues}


def order_rows(order):
    number = order.findtext('ORDER_NUMBER').strip()
    state, state_ok = field(order, 'STATUS', 100)
    issues = [] if state_ok else ['order_state_invalid']
    blocks = order.findall('ITEMS')
    if len(blocks) != 1 or not len(blocks[0]):
        yield {'order_number': number, 'state': state, 'line_ref': None, 'code': None,
               'ean': None, 'quantity': None, 'issues': [*issues, 'items_invalid']}
        return
    # Atomer gives the catalogue code, not a stable order-line ID. The ordinal is evidence in this XML only.
    counts = Counter(field(item, 'ID', 100)[0] for item in blocks[0] if item.tag == 'ITEM')
    for position, item in enumerate(blocks[0], 1):
        if item.tag != 'ITEM':
            yield {'order_number': number, 'state': state, 'line_ref': position, 'code': None,
                   'ean': None, 'quantity': None, 'issues': [*issues, 'items_invalid']}
            continue
        row = item_row(item, number, state, position, issues)
        if row['code'] and counts[row['code']] > 1:
            row['issues'].append('repeated_code')
        yield row


def page_from_original(content, expected_count, codes, offset, limit, *, order_number=None):
    try:
        root = atomer_orders.parse_order_xml(content)
    except atomer_orders.AtomerOrderSourceError:
        raise exports.OrderExportError('atomer_orders_invalid_export', 409) from None
    if len(root) != expected_count:
        raise exports.OrderExportError('atomer_orders_incomplete', 409)
    items, source_total, matched_total, issue_count, complete = [], 0, 0, 0, True
    for order in root:
        for row in order_rows(order):
            source_total += 1
            if row['issues']:
                issue_count += 1
                if any(issue != 'repeated_code' for issue in row['issues']):
                    complete = False
            if (codes and row['code'] not in codes) or (order_number and row['order_number'] != order_number):
                continue
            if offset <= matched_total < offset + limit:
                items.append(row)
            matched_total += 1
    return dict(items=items, source_total=source_total, matched_total=matched_total,
                issue_count=issue_count, complete=complete)


async def page(db, run_id, *, codes, offset, limit, order_number=None):
    run = await exports.get_run(db, run_id)
    if run['status'] != 'completed':
        raise exports.OrderExportError('atomer_orders_items_not_ready', 409)
    digest = run['source_sha256']
    if run['order_count'] == 0 and digest is None:
        result = dict(items=[], source_total=0, matched_total=0, issue_count=0, complete=True)
    else:
        content, _, digest = await exports.download(db, run_id)
        result = await asyncio.to_thread(page_from_original, content, run['order_count'], set(codes), offset, limit,
                                         order_number=order_number)
    return {'run_id': run_id, 'source_sha256': digest, 'offset': offset, 'limit': limit, **result}
