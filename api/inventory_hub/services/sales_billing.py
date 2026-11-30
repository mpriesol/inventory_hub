"""Issue a shop's sales documents into the common archive in one transaction."""
import asyncio
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
import json
import re
from zoneinfo import ZoneInfo

from sqlalchemy import select, text

from inventory_hub.adapters import atomer_invoice_order, atomer_orders
from inventory_hub.adapters.atomer_invoice_order import BillingOrderError
from inventory_hub.db_models import Shop
from inventory_hub.services import atomer_order_credentials, fifo, invoice_archive, sales_invoice_pdf, shop_invoice_sync


LOCAL = ZoneInfo('Europe/Bratislava')
ISSUER_SHOP = 'xtrek'
VAT_RATES = {Decimal(5), Decimal(19), Decimal(23)}


def today():
    return datetime.now(LOCAL).date()


def serializable(value):
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


async def shop_id(db, *, lock=False):
    query = select(Shop.id).where(Shop.code == ISSUER_SHOP, Shop.is_active.is_(True))
    identifier = await db.scalar(query.with_for_update() if lock else query)
    if identifier is None:
        raise BillingOrderError('shop_unavailable')
    return identifier


async def link_existing(db, invoice_id, actor):
    from inventory_hub.services import xtrek_delivery
    row = (await db.execute(text("""SELECT order_number, document_number
        FROM hub_sales_issued_documents WHERE invoice_id=:invoice AND shop_id=:shop"""),
        {'invoice': invoice_id, 'shop': await shop_id(db)})).mappings().first()
    if row is None:
        raise BillingOrderError('invoice_missing')
    await xtrek_delivery.queue_note(db, invoice_id, row['order_number'], row['document_number'], actor)
    return await xtrek_delivery.note_status(db, invoice_id)


async def profile(db, identifier, *, lock=False):
    query = 'SELECT * FROM hub_sales_billing_profiles WHERE shop_id=:shop'
    return (await db.execute(text(query + (' FOR UPDATE' if lock else '')), {'shop': identifier})).mappings().first()


async def status(db):
    try:
        configured = atomer_order_credentials.status()['configured']
    except atomer_order_credentials.AtomerOrderCredentialsError:
        configured = False
    record = await profile(db, await shop_id(db))
    if record is None:
        return {'revision': 0, 'enabled': False, 'source_configured': configured}
    return {**{key: record[key] for key in ('revision', 'enabled', 'series', 'first_serial', 'starts_on', 'issuer')},
            'source_configured': configured}


async def configure(db, payload, actor):
    identifier = await shop_id(db, lock=True)
    previous = await profile(db, identifier, lock=True)
    if (previous['revision'] if previous else 0) != payload.revision:
        raise BillingOrderError('profile_changed')
    if previous and previous['enabled']:
        raise BillingOrderError('pause_to_edit')
    await db.execute(text('''INSERT INTO hub_sales_billing_profiles
        (shop_id,revision,enabled,starts_on,issuer,series,first_serial,updated_at,updated_by)
        VALUES(:shop,:new_revision,FALSE,:starts_on, CAST(:issuer AS jsonb),:series,:first_serial,now(),:actor)
        ON CONFLICT(shop_id) DO UPDATE SET revision=EXCLUDED.revision, starts_on=EXCLUDED.starts_on,
          issuer=EXCLUDED.issuer, series=EXCLUDED.series, first_serial=EXCLUDED.first_serial,
          updated_at=EXCLUDED.updated_at, updated_by=EXCLUDED.updated_by'''),
        {**payload.model_dump(exclude={'issuer'}), 'shop': identifier, 'new_revision': payload.revision + 1,
         'issuer': payload.issuer.model_dump_json(), 'actor': actor})
    return await status(db)


async def switch(db, payload, actor):
    identifier = await shop_id(db)
    current = await profile(db, identifier, lock=True)
    if not current or current['revision'] != payload.revision:
        raise BillingOrderError('profile_changed')
    if payload.enabled:
        if not payload.old_issuer_stopped:
            raise BillingOrderError('cutover_confirmation_required')
        atomer_order_credentials.load()
    if current['enabled'] != payload.enabled:
        await db.execute(text('''UPDATE hub_sales_billing_profiles SET revision=revision+1,enabled=:enabled,
            updated_at=now(),updated_by=:actor WHERE shop_id=:shop'''),
            {'enabled': payload.enabled, 'actor': actor, 'shop': identifier})
    return await status(db)


async def load_order(order_number):
    auth = atomer_order_credentials.load()
    try:
        return await asyncio.to_thread(atomer_invoice_order.read,
            {'username': auth.username, 'password': auth.password.get_secret_value()}, order_number)
    except atomer_orders.AtomerOrderSourceError as error:
        raise BillingOrderError('source_unavailable') from error


def vat_groups(lines):
    groups = defaultdict(lambda: [Decimal(0), Decimal(0)])
    for row in lines:
        rate = row['rate']
        if rate not in VAT_RATES and (row['net'] or row['gross']):
            raise BillingOrderError('tax_case_review')
        key = format(rate.normalize(), 'f')
        groups[key][0] += row['net']
        groups[key][1] += row['gross'] - row['net']
    return dict(sorted(groups.items()))


def domestic_buyer(buyer):
    if not buyer['business_hint']:
        return 'consumer'
    ids = buyer['ids']
    if (not re.fullmatch(r'\d{8}', ids.get('IČO', '')) or len(buyer['lines']) < 4
            or 'DIČ' in ids and not re.fullmatch(r'\d{10}', ids['DIČ'])
            or 'IČ DPH' in ids and not re.fullmatch(r'SK\d{10}', ids['IČ DPH'])):
        raise BillingOrderError('business_case_review')
    return 'business'


def require_delivery_support(customer_type, supplied_on):
    if customer_type == 'business' and supplied_on >= date(2027, 1, 1):
        raise BillingOrderError('electronic_delivery_required')


def edited_order(order, edits):
    buyer = order['buyer']
    if edits.buyer:
        edit = edits.buyer
        ids = {key: value for key, value in (('IČO', edit.company_id), ('DIČ', edit.tax_id),
                                              ('IČ DPH', edit.vat_id)) if value}
        buyer = {**buyer, 'lines': [edit.name, edit.street, edit.postal_city, 'Slovensko'],
                 'ids': ids, 'business_hint': buyer['business_hint'] or bool(ids)}
    by_position = {r.position: r for r in edits.lines}
    lines = []
    for original in order['lines']:
        edit = by_position.pop(original['position'], None)
        if edit is None:
            lines.append(original)
            continue
        sign = -1 if original['kind'] == 'discount' else 1
        net = sign * atomer_invoice_order.money(edit.quantity * edit.unit_net)
        lines.append({**original, 'description': edit.description, 'quantity': edit.quantity,
                      'unit_net': sign * edit.unit_net, 'rate': Decimal(edit.rate), 'net': net,
                      'gross': atomer_invoice_order.money(net * (1 + Decimal(edit.rate) / 100))})
    if by_position:
        raise BillingOrderError('draft_line_missing')
    return {**order, 'buyer': buyer, 'lines': lines, 'gross': sum(r['gross'] for r in lines),
            'net': sum(r['net'] for r in lines)}


def snapshot(order, current, request, day):
    if order['number'] != request.order_number:
        raise BillingOrderError('source_order_conflict')
    if order['has_legacy_invoice']:
        raise BillingOrderError('already_issued_externally')
    if 'stornovaná objednávka' in order['status'].casefold() or 'zmazaná objednávka' in order['status'].casefold():
        raise BillingOrderError('order_cancelled')
    if order['placed'] < current['starts_on']:
        raise BillingOrderError('before_cutover')
    if not order['placed'] <= request.delivered_on <= day or request.due_on < day:
        raise BillingOrderError('dates_review')
    if order['currency'] != 'EUR' or order['buyer']['country'] != 'SK' or order['ship_to'] != 'SK':
        raise BillingOrderError('tax_case_review')
    original = fifo.digest(serializable(order))
    if request.edits:
        order = edited_order(order, request.edits)
    customer_type = domestic_buyer(order['buyer'])
    require_delivery_support(customer_type, request.delivered_on)
    if not order['lines'] or order['gross'] <= 0:
        raise BillingOrderError('tax_case_review')
    rates = vat_groups(order['lines'])
    return {'order_number': order['number'], 'order_placed': order['placed'], 'status': order['status'],
            'has_proforma': order['has_proforma'], 'delivered_on': request.delivered_on, 'due_on': request.due_on,
            'issued_on': day, 'currency': order['currency'], 'net': order['net'], 'gross': order['gross'], 'rates': rates,
            'issuer': current['issuer'], 'buyer': order['buyer'], 'lines': order['lines'],
            'profile_revision': current['revision'], 'customer_type': customer_type, 'source_hash': original,
            'manual_reason': request.edits.reason if request.edits else None}


async def current_order_invoice(db, identifier, order):
    row = (await db.execute(text("""SELECT doc.invoice_id, doc.document_number AS number
        FROM hub_sales_issued_documents doc
        WHERE doc.shop_id=:shop AND doc.order_number=:order
          AND (doc.correction_of IS NULL OR doc.is_replacement)
          AND NOT EXISTS(SELECT 1 FROM hub_sales_issued_documents next
                         WHERE next.correction_of=doc.request_id AND next.is_replacement)"""),
        {'shop': identifier, 'order': order})).mappings().one_or_none()
    return dict(row) if row else None


async def replacement_basis(db, identifier, request, issuer):
    old, rows = await credit_basis(db, identifier, request.replacement.invoice_id)
    if (old['order_number'] != request.order_number or old['document_facts']['issuer']['vat_id'] != issuer['vat_id']):
        raise BillingOrderError('original_not_found')
    current = await current_order_invoice(db, identifier, request.order_number)
    if not current or current['invoice_id'] != request.replacement.invoice_id:
        raise BillingOrderError('already_replaced')
    if any(r['used_net'] != r['net'] or r['used_gross'] != r['gross']
           or r['kind'] != 'discount' and r['used'] != r['quantity'] for r in rows):
        raise BillingOrderError('credit_original_first')
    return {'id': str(old['request_id']), 'invoice_id': request.replacement.invoice_id,
            'number': old['document_number'], 'issued_on': old['invoice_date'], 'reason': request.replacement.reason}


async def preview(db, request, *, source=load_order):
    identifier = await shop_id(db)
    current = await profile(db, identifier)
    if not current:
        raise BillingOrderError('profile_missing')
    await db.rollback()  # Remote reads are never performed inside a locked transaction.
    values = snapshot(await source(request.order_number), current, request, today())
    if request.replacement:
        values['replaces'] = await replacement_basis(db, identifier, request, current['issuer'])
    result = serializable(values)
    return {**result, 'preview_hash': fifo.digest(result)}


async def recover(db, identifier, request_id, request_hash=None):
    saved = (await db.execute(text('''SELECT invoice_id,document_number,request_hash
        FROM hub_sales_issued_documents WHERE request_id=:request AND shop_id=:shop'''),
        {'request': request_id, 'shop': identifier})).mappings().first()
    if not saved:
        return None
    if request_hash is not None and saved['request_hash'] != request_hash:
        raise BillingOrderError('request_conflict')
    return {'invoice_id': saved['invoice_id'], 'number': saved['document_number']}


async def next_number(db, current, issuer, day):
    series = current['series']
    serial = await db.scalar(text('''INSERT INTO hub_sales_invoice_series (issuer_vat_id,series,fiscal_year,last_serial)
        VALUES(:vat,:series,:year,:first) ON CONFLICT(issuer_vat_id,series,fiscal_year)
        DO UPDATE SET last_serial=hub_sales_invoice_series.last_serial+1
        WHERE hub_sales_invoice_series.last_serial<999999 RETURNING last_serial'''),
        {'vat': issuer['vat_id'], 'series': series, 'year': day.year,
         'first': current['first_serial'] if day.year == current['starts_on'].year else 1})
    if serial is None:
        raise BillingOrderError('number_series_finished')
    return f'{series}-{day.year}-{serial:06}'


async def store_document(db, identifier, current, values, request_id, request_hash, actor, *, correction=None,
                         link_to_order=False, renderer=sales_invoice_pdf.render):
    number = await next_number(db, current, values['issuer'], values['issued_on'])
    if await db.scalar(text("SELECT EXISTS(SELECT 1 FROM uploaded_invoices WHERE direction='sale' AND invoice_number=:number)"),
                       {'number': number}):
        raise BillingOrderError('number_series_conflict')
    content = await asyncio.to_thread(renderer, values, number, correction=correction)
    lines = [{'line_number': index, 'source_line_key': str(row['position']), 'product_name': row['description'],
              'supplier_sku': row['code'], 'quantity': row['quantity'], 'unit_price': row['unit_net'],
              'vat_rate': row['rate'], 'total_price': row['net'], 'total_price_with_vat': row['gross'],
              'source_facts': {'kind': row['kind']}} for index, row in enumerate(values['lines'], 1)]
    lines = await shop_invoice_sync.bind_lines(db, identifier, lines,
        [{'type': 'product' if row['kind'] == 'goods' else row['kind']} for row in values['lines']])
    details = {key: values[key] for key in ('buyer', 'issuer', 'order_number', 'order_placed', 'delivered_on', 'rates')}
    details.update(issued_by_hub=True, delivery_date=values['delivered_on'])
    details.update({key: values[key] for key in ('customer_type','source_hash','manual_reason') if values.get(key)})
    if values.get('replaces'):
        details['replaces'] = {key: value for key, value in values['replaces'].items() if key != 'id'}
    if correction:
        details['correction'] = {key: correction[key] for key in ('number', 'issued_on', 'reason', 'invoice_id')}
    record = await invoice_archive.ingest_invoice(db, direction='sale', source_kind='shop',
        shop_id=identifier, source_key=f'hub-sales:{request_id}', actor=actor,
        source_data={'origin': 'hub-sales', 'order_number': values['order_number']},
        source_fingerprint=fifo.digest(serializable([number, values, details])),
        metadata={'invoice_number': number, 'invoice_date': values['issued_on'], 'due_date': values['due_on'],
            'document_type': 'credit_note' if correction else 'invoice', 'currency': values['currency'],
            'total_amount': values['gross'], 'total_with_vat': values['gross'], 'total_without_vat': values['net'],
            'vat_amount': values['gross'] - values['net'], 'document_facts': serializable(details)},
        lines=lines, files=[{'filename': f'{number}.pdf', 'content': content}])
    await db.execute(text('''INSERT INTO hub_sales_issued_documents
        (request_id,shop_id,invoice_id,order_number,issuer_vat_id,document_number,correction_of,is_replacement,request_hash,issued_by,issued_at)
        VALUES(:request,:shop,:invoice,:order,:vat,:number,:correction,:is_replacement,:hash,:actor,now())'''),
        {'request': request_id, 'shop': identifier, 'invoice': record['id'], 'order': values['order_number'],
         'vat': values['issuer']['vat_id'], 'number': number, 'correction': correction['id'] if correction else values.get('replaces', {}).get('id'),
         'is_replacement': bool(values.get('replaces')),
         'hash': request_hash, 'actor': actor})
    if link_to_order:
        from inventory_hub.services.xtrek_delivery import queue_note
        await queue_note(db, record['id'], values['order_number'], number, actor)
    return {'invoice_id': record['id'], 'number': number}


async def issue(db, request, actor, *, source=load_order, renderer=sales_invoice_pdf.render):
    identifier = await shop_id(db)
    request_hash = fifo.digest(request.model_dump(mode='json', exclude_none=True, exclude=set() if request.link_to_order else {'link_to_order'}))
    if saved := await recover(db, identifier, request.request_id, request_hash):
        return saved
    current = await profile(db, identifier)
    if not current or not current['enabled']:
        raise BillingOrderError('issuing_disabled')
    await db.rollback()
    order = await source(request.order_number)
    current = await profile(db, identifier, lock=True)
    if saved := await recover(db, identifier, request.request_id, request_hash):
        return saved
    day = today()
    if not current or not current['enabled'] or current['starts_on'] > day:
        raise BillingOrderError('issuing_disabled')
    replacement = None
    if request.replacement:
        replacement = await replacement_basis(db, identifier, request, current['issuer'])
    elif await current_order_invoice(db, identifier, request.order_number):
        raise BillingOrderError('order_already_invoiced')
    values = snapshot(order, current, request, day)
    if replacement:
        values['replaces'] = replacement
    if request.customer_type != values['customer_type']:
        raise BillingOrderError('business_case_review')
    if fifo.digest(serializable(values)) != request.preview_hash:
        raise BillingOrderError('preview_changed')
    return await store_document(db, identifier, current, values, request.request_id, request_hash, actor, link_to_order=request.link_to_order, renderer=renderer)


async def credit_basis(db, identifier, invoice_id):
    original = (await db.execute(text("""SELECT doc.request_id,doc.document_number,doc.order_number,
        archive.document_facts,archive.invoice_date,archive.currency
        FROM hub_sales_issued_documents doc JOIN uploaded_invoices archive ON archive.id=doc.invoice_id
        WHERE doc.shop_id=:shop AND doc.invoice_id=:invoice AND (doc.correction_of IS NULL OR doc.is_replacement)"""),
        {'shop': identifier, 'invoice': invoice_id})).mappings().first()
    if not original:
        raise BillingOrderError('original_not_found')
    rows = (await db.execute(text("""SELECT l.line_number AS position,l.supplier_sku AS code,
        l.product_name AS description,l.quantity,l.unit_price AS unit_net,l.vat_rate AS rate,
        l.total_price AS net,l.total_price_with_vat AS gross,l.raw_data->'source_facts'->>'kind' AS kind,
        COALESCE(-r.quantity,0) AS used, COALESCE(-r.net,0) AS used_net,COALESCE(-r.gross,0) AS used_gross
        FROM uploaded_invoice_lines l LEFT JOIN (
          SELECT cl.source_line_key,sum(cl.quantity) quantity,sum(cl.total_price) net,sum(cl.total_price_with_vat) gross
          FROM uploaded_invoice_lines cl JOIN hub_sales_issued_documents cd ON cd.invoice_id=cl.invoice_id
          WHERE cd.correction_of=:original AND NOT cd.is_replacement GROUP BY cl.source_line_key
        ) r ON r.source_line_key=CAST(l.line_number AS text)
        WHERE l.invoice_id=:id ORDER BY l.line_number"""),
        {'original': original['request_id'], 'id': invoice_id})).mappings().all()
    return original, rows


async def credit_options(db, invoice_id):
    _, rows = await credit_basis(db, await shop_id(db), invoice_id)
    return [{'position': r['position'], 'description': r['description'], 'quantity': r['quantity'],
             'remaining': r['quantity'] - r['used'], 'amount_remaining': r['gross'] - r['used_gross']}
            for r in rows if r['kind'] != 'discount']


def credit_items(rows, selected):
    """Round cumulative credits against original line totals so the last return settles every cent."""
    choices = None if selected is None else {x.position: x.quantity for x in selected}
    if choices is not None and len(choices) != len(selected):
        raise BillingOrderError('credit_quantity')
    items, goods = [], defaultdict(lambda: [Decimal(0), Decimal(0)])
    def append(row, qty, net, gross):
        items.append({**{k: row[k] for k in ('position','code','description','kind','unit_net','rate')},
                      'quantity': -qty, 'net': -net, 'gross': -gross})
    for r in rows:
        if r['kind'] == 'discount':
            continue
        remaining = r['quantity'] - r['used']
        take = remaining if choices is None else choices.pop(r['position'], Decimal(0))
        if not 0 <= take <= remaining:
            raise BillingOrderError('credit_quantity')
        ratio = (r['used'] + take) / r['quantity']
        net, gross = (atomer_invoice_order.money(r[k] * ratio) - r['used_'+k] for k in ('net','gross'))
        if take:
            append(r, take, net, gross)
        if r['kind'] == 'goods':
            goods[r['rate']][0] += r['gross']
            goods[r['rate']][1] += r['used_gross'] + gross
    if choices:
        raise BillingOrderError('credit_quantity')
    if not items:
        raise BillingOrderError('correction_already_issued')
    for r in rows:
        if r['kind'] != 'discount':
            continue
        base, credited = goods[r['rate']]
        if not base and selected:
            raise BillingOrderError('discount_review')
        ratio = min(Decimal(1), credited / base) if base else Decimal(1)
        net, gross = (atomer_invoice_order.money(r[k] * ratio) - r['used_'+k] for k in ('net','gross'))
        if net or gross:
            qty = (r['quantity']*ratio).quantize(Decimal('0.001')) - r['used']
            append(r, qty, net, gross)
    if sum(r['gross'] for r in items) >= 0:
        raise BillingOrderError('discount_review')
    return sorted(items, key=lambda r: r['position'])


async def credit(db, invoice_id, request, actor, *, renderer=sales_invoice_pdf.render):
    identifier = await shop_id(db)
    request_hash = fifo.digest([invoice_id, request.model_dump(mode='json', exclude_none=True, exclude=set() if request.link_to_order else {'link_to_order'})])
    current = await profile(db, identifier, lock=True)
    if saved := await recover(db, identifier, request.request_id, request_hash):
        return saved
    if not current or not current['enabled']:
        raise BillingOrderError('issuing_disabled')
    original, rows = await credit_basis(db, identifier, invoice_id)
    facts = original['document_facts']
    if facts['issuer']['vat_id'] != current['issuer']['vat_id']:
        raise BillingOrderError('issuer_changed')
    day = today()
    # Hub-origin PDFs follow the original supply period, including a later credit.
    require_delivery_support(facts.get('customer_type', 'consumer'), date.fromisoformat(facts['delivered_on']))
    items = credit_items(rows, request.lines)
    correction = {'id': original['request_id'], 'invoice_id': invoice_id, 'number': original['document_number'],
                  'issued_on': original['invoice_date'], 'reason': request.reason}
    values = {key: facts[key] for key in ('buyer', 'issuer', 'order_placed', 'delivered_on')}
    values.update(order_number=original['order_number'], currency=original['currency'], lines=items,
                  customer_type=facts.get('customer_type','consumer'), net=sum(r['net'] for r in items),
                  gross=sum(r['gross'] for r in items), due_on=None, issued_on=day, rates=vat_groups(items))
    return await store_document(db, identifier, current, values, request.request_id, request_hash, actor,
                                correction=correction, link_to_order=request.link_to_order, renderer=renderer)
