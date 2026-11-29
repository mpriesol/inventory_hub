"""Issue a shop's sales documents into the common archive in one transaction."""
import asyncio
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
import json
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
    if order['buyer']['business_hint']:
        raise BillingOrderError('business_case_review')
    if order['currency'] != 'EUR' or order['buyer']['country'] != 'SK' or order['ship_to'] != 'SK':
        raise BillingOrderError('tax_case_review')
    if not order['lines'] or not order['gross']:
        raise BillingOrderError('tax_case_review')
    rates = vat_groups(order['lines'])
    return {'order_number': order['number'], 'order_placed': order['placed'], 'status': order['status'],
            'has_proforma': order['has_proforma'], 'delivered_on': request.delivered_on, 'due_on': request.due_on,
            'issued_on': day, 'currency': order['currency'], 'net': order['net'], 'gross': order['gross'], 'rates': rates,
            'issuer': current['issuer'], 'buyer': order['buyer'], 'lines': order['lines'],
            'profile_revision': current['revision']}


async def preview(db, request, *, source=load_order):
    current = await profile(db, await shop_id(db))
    if not current:
        raise BillingOrderError('profile_missing')
    await db.rollback()  # Remote reads are never performed inside a locked transaction.
    values = snapshot(await source(request.order_number), current, request, today())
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
                         renderer=sales_invoice_pdf.render):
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
        (request_id,shop_id,invoice_id,order_number,issuer_vat_id,document_number,correction_of,request_hash,issued_by,issued_at)
        VALUES(:request,:shop,:invoice,:order,:vat,:number,:correction,:hash,:actor,now())'''),
        {'request': request_id, 'shop': identifier, 'invoice': record['id'], 'order': values['order_number'],
         'vat': values['issuer']['vat_id'], 'number': number, 'correction': correction['id'] if correction else None,
         'hash': request_hash, 'actor': actor})
    return {'invoice_id': record['id'], 'number': number}


async def issue(db, request, actor, *, source=load_order, renderer=sales_invoice_pdf.render):
    identifier = await shop_id(db)
    request_hash = fifo.digest(request.model_dump(mode='json'))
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
    if await db.scalar(text('''SELECT EXISTS(SELECT 1 FROM hub_sales_issued_documents
        WHERE shop_id=:shop AND order_number=:order AND correction_of IS NULL)'''),
        {'shop': identifier, 'order': request.order_number}):
        raise BillingOrderError('order_already_invoiced')
    values = snapshot(order, current, request, day)
    if fifo.digest(serializable(values)) != request.preview_hash:
        raise BillingOrderError('preview_changed')
    return await store_document(db, identifier, current, values, request.request_id, request_hash, actor, renderer=renderer)


async def credit(db, invoice_id, request, actor, *, renderer=sales_invoice_pdf.render):
    identifier = await shop_id(db)
    request_hash = fifo.digest([invoice_id, request.model_dump(mode='json')])
    current = await profile(db, identifier, lock=True)
    if saved := await recover(db, identifier, request.request_id, request_hash):
        return saved
    if not current or not current['enabled']:
        raise BillingOrderError('issuing_disabled')
    original = (await db.execute(text('''SELECT doc.request_id,doc.document_number,doc.order_number,
        archive.document_facts,archive.invoice_date,archive.currency,archive.total_without_vat,archive.total_with_vat
        FROM hub_sales_issued_documents doc JOIN uploaded_invoices archive ON archive.id=doc.invoice_id
        WHERE doc.shop_id=:shop AND doc.invoice_id=:invoice AND doc.correction_of IS NULL'''),
        {'shop': identifier, 'invoice': invoice_id})).mappings().first()
    if not original:
        raise BillingOrderError('original_not_found')
    facts = original['document_facts']
    if facts['issuer']['vat_id'] != current['issuer']['vat_id']:
        raise BillingOrderError('issuer_changed')
    if await db.scalar(text('SELECT EXISTS(SELECT 1 FROM hub_sales_issued_documents WHERE correction_of=:id)'),
                       {'id': original['request_id']}):
        raise BillingOrderError('correction_already_issued')
    lines = (await db.execute(text('''SELECT line_number,supplier_sku,product_name,quantity,unit_price,vat_rate,
        total_price,total_price_with_vat,raw_data FROM uploaded_invoice_lines WHERE invoice_id=:id ORDER BY line_number'''),
        {'id': invoice_id})).mappings().all()
    items = [{'position': line['line_number'], 'code': line['supplier_sku'], 'description': line['product_name'],
        'kind': line['raw_data']['source_facts']['kind'], 'quantity': -line['quantity'],
        'unit_net': line['unit_price'], 'rate': line['vat_rate'], 'net': -line['total_price'],
        'gross': -line['total_price_with_vat']} for line in lines]
    correction = {'id': original['request_id'], 'invoice_id': invoice_id, 'number': original['document_number'],
                  'issued_on': original['invoice_date'], 'reason': request.reason}
    values = {key: facts[key] for key in ('buyer', 'issuer', 'order_placed', 'delivered_on')}
    values.update(order_number=original['order_number'], currency=original['currency'], lines=items,
                  net=-original['total_without_vat'], gross=-original['total_with_vat'],
                  due_on=None, issued_on=today(), rates=vat_groups(items))
    return await store_document(db, identifier, current, values, request.request_id, request_hash, actor,
                                correction=correction, renderer=renderer)
