"""Compare retained native order evidence for one receipt. The result is read-only."""
import asyncio
from dataclasses import dataclass, field
from decimal import Decimal, localcontext

from sqlalchemy import select

from inventory_hub.adapters import atomer_orders
from inventory_hub.atomer_order_export_models import AtomerOrderExportRun as Run
from inventory_hub.services import atomer_order_exports as exports
from inventory_hub.services.atomer_order_items import order_rows
from inventory_hub.services.identifiers import ProductIdentifierService


KINDS = ('first_seen', 'not_observed_after', 'status_changed', 'item_added', 'item_removed',
         'quantity_changed', 'unresolved')
MAX_ROWS = 50_000  # Per original, including invalid rows.


@dataclass
class Item:
    quantity: Decimal = Decimal(0)
    eans: dict[str, str] = field(default_factory=dict)


@dataclass
class Order:
    state: str | None = None
    items: dict[str, Item] = field(default_factory=dict)
    items_valid: bool = True


def snapshot(content, expected_count):
    if content is None and expected_count == 0:
        return {}
    try:
        root = atomer_orders.parse_order_xml(content)
    except atomer_orders.AtomerOrderSourceError:
        raise exports.OrderExportError('atomer_orders_comparison_source') from None
    if len(root) != expected_count or len(root) > MAX_ROWS:
        raise exports.OrderExportError('atomer_orders_comparison_source')
    orders = {}
    row_count = 0
    # COUNT accepts up to 40 characters. Combining large integers with fractions stays exact.
    with localcontext() as context:
        context.prec = 90
        for element in root:
            order = Order()
            orders[element.findtext('ORDER_NUMBER').strip()] = order
            for row in order_rows(element):
                row_count += 1
                if row_count > MAX_ROWS:
                    raise exports.OrderExportError('atomer_orders_comparison_source')
                order.state = row['state']
                if any(issue not in ('order_state_invalid', 'repeated_code') for issue in row['issues']):
                    order.items_valid = False
                    continue
                item = order.items.setdefault(row['code'], Item())
                item.quantity += Decimal(row['quantity'])
                if row['ean']:
                    item.eans[ProductIdentifierService.gtin_key(row['ean'])] = row['ean']
    return orders


def event(kind, number, *, code=None, ean=None, before=None, after=None, reason=None,
          before_state=None, after_state=None):
    return {'kind': kind, 'order_number': number, 'code': code, 'ean': ean, 'reason': reason,
            'before_quantity': format(before, 'f') if before is not None else None,
            'after_quantity': format(after, 'f') if after is not None else None,
            'before_state': before_state, 'after_state': after_state}


def line_events(number, before, after):
    if not before.items_valid or not after.items_valid:
        yield event('unresolved', number, reason='items_invalid')
        return

    # An EAN distinguishes conflicting codes. It never silently replaces the native catalogue code.
    eans_by_code = {}
    codes_by_ean = {}
    for items in (before.items, after.items):
        for code, item in items.items():
            eans_by_code.setdefault(code, {}).update(item.eans)
            for ean in item.eans:
                codes_by_ean.setdefault(ean, set()).add(code)
    for code in sorted(eans_by_code):
        eans = eans_by_code[code]
        if len(eans) > 1 or any(len(codes_by_ean[ean]) > 1 for ean in eans):
            yield event('unresolved', number, code=code, reason='identity_conflict')
            continue
        old, new = before.items.get(code), after.items.get(code)
        ean = next(iter(eans.values()), None)
        if old is None:
            yield event('item_added', number, code=code, ean=ean, after=new.quantity)
        elif new is None:
            yield event('item_removed', number, code=code, ean=ean, before=old.quantity)
        elif old.quantity != new.quantity:
            yield event('quantity_changed', number, code=code, ean=ean, before=old.quantity, after=new.quantity)


def observations(before, after):
    for number in sorted(before.keys() | after.keys()):
        old, new = before.get(number), after.get(number)
        if old is None:
            yield event('first_seen', number, after_state=new.state)
        elif new is None:
            yield event('not_observed_after', number, before_state=old.state)
        else:
            if old.state is None or new.state is None:
                yield event('unresolved', number, reason='state_invalid')
            elif old.state != new.state:
                yield event('status_changed', number, before_state=old.state, after_state=new.state)
            yield from line_events(number, old, new)


def compare(before, after, offset, limit):
    counts = dict.fromkeys(KINDS, 0)
    items, total = [], 0
    for observation in observations(before, after):
        counts[observation['kind']] += 1
        if offset <= total < offset + limit:
            items.append(observation)
        total += 1
    return dict(offset=offset, limit=limit, total=total, counts=counts, items=items)


def baseline_query(after):
    # The operator requests the after-export when the manual import is complete.
    # A before-export still running then cannot serve as its baseline.
    return (select(Run).where(Run.receipt_run_id == after.receipt_run_id, Run.trigger == 'before_import',
                              Run.status == 'completed', Run.completed_at <= after.created_at)
            .order_by(Run.completed_at.desc(), Run.created_at.desc(), Run.id.desc()).limit(1))


def validate_window(run):
    if (run.window != 'since_checkpoint' or not run.started_at or not run.completed_at
            or not run.created_at <= run.started_at <= run.completed_at
            or not run.date_from <= run.started_at.astimezone(exports.LOCAL).date()
            or not run.completed_at.astimezone(exports.LOCAL).date() <= run.date_to):
        raise exports.OrderExportError('atomer_orders_comparison_window')


async def retained(db, run):
    if run.completed_at + exports.RETENTION <= exports.now():
        raise exports.OrderExportError('atomer_orders_original_unavailable', 410)
    content = None
    if run.source_sha256:
        content, _, _ = await exports.download(db, run.id)
    return await asyncio.to_thread(snapshot, content, run.order_count)


async def page(db, run_id, *, offset, limit):
    after = await exports.required(db, run_id)
    if after.trigger != 'after_import' or after.status != 'completed' or not after.receipt_run_id:
        raise exports.OrderExportError('atomer_orders_comparison_scope')
    validate_window(after)
    before = await db.scalar(baseline_query(after))
    if before is None:
        raise exports.OrderExportError('atomer_orders_comparison_baseline')
    validate_window(before)
    if after.date_from > before.started_at.astimezone(exports.LOCAL).date():
        raise exports.OrderExportError('atomer_orders_comparison_window')
    before_orders = await retained(db, before)
    after_orders = await retained(db, after)
    changes = await asyncio.to_thread(compare, before_orders, after_orders, offset, limit)
    return {'after_run_id': after.id, 'before_run_id': before.id, 'receipt_run_id': after.receipt_run_id, **changes}
