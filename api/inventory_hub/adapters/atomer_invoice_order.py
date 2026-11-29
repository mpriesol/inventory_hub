"""Fiscal facts printed on the verified xTrek order detail."""
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import re

from bs4 import BeautifulSoup

from inventory_hub.adapters import atomer_orders as source


class BillingOrderError(ValueError):
    def __init__(self, reason):
        self.code = 'sales_billing_' + reason
        super().__init__(self.code)


CENT = Decimal('0.01')
COUNTRIES = {
    'slovensko': 'SK', 'slovenská republika': 'SK', 'slovakia': 'SK',
    'česká republika': 'CZ', 'česko': 'CZ', 'czechia': 'CZ',
}
PRICE = re.compile(r'([-−]?[0-9]{1,8}(?:[,.][0-9]{1,4})?)\s*(€|EUR|Kč|CZK)')
TAX_ID = re.compile(r'^(IČO|DIČ|IČ DPH)\s*:?\s*([A-Z0-9 ]+)$', re.I)


def text(element, limit=250):
    value = ' '.join(element.get_text(' ', strip=True).split()) if element else ''
    if not value or len(value) > limit or not value.isprintable():
        raise BillingOrderError('source_incomplete')
    return value


def required(parent, selector):
    matches = parent.select(selector, limit=2)
    if len(matches) != 1:
        raise BillingOrderError('source_incomplete')
    return matches[0]


def money(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def decimal(value):
    return Decimal(value.replace('−', '-').replace(',', '.'))


def price(parent, selector):
    raw = text(required(parent, selector), 40)
    match = PRICE.fullmatch(raw.replace('\u00a0', '').replace('\u202f', '').replace(' ', ''))
    if not match:
        raise BillingOrderError('source_amount_invalid')
    return decimal(match[1]), 'EUR' if match[2] in ('€', 'EUR') else 'CZK'


def amount(parent, selector, currency):
    value, actual = price(parent, selector)
    if actual != currency:
        raise BillingOrderError('source_currency_conflict')
    return value


def numeric(parent, selector, pattern):
    raw = text(required(parent, selector), 30)
    match = re.fullmatch(pattern, raw)
    if not match:
        raise BillingOrderError('source_amount_invalid')
    return decimal(match[1])


def address(detail, selector):
    box = required(detail, selector)
    # Atomer uses BR between address lines and may put whitespace in text nodes.
    for br in box.find_all('br'):
        br.replace_with('\n')
    lines = [' '.join(row.split()) for row in box.get_text().split('\n') if row.strip()]
    countries = [(index, COUNTRIES[value.casefold()]) for index, value in enumerate(lines) if value.casefold() in COUNTRIES]
    if len(countries) != 1 or not 3 <= countries[0][0] <= 6:
        raise BillingOrderError('source_address_review')
    position, country = countries[0]
    identifiers, business_hint = {}, position != 3
    address_lines = []
    for value in lines[:position + 1]:
        if not value.isprintable() or len(value) > 200:
            raise BillingOrderError('source_address_review')
        if match := TAX_ID.fullmatch(value):
            identifiers[match[1].upper()] = match[2].replace(' ', '')
        else:
            address_lines.append(value)
    for value in lines[position + 1:]:
        if match := TAX_ID.fullmatch(value):
            identifiers[match[1].upper()] = match[2].replace(' ', '')
        elif re.match(r'(?i)^(?:IČO|DIČ|IČ\s*DPH|firma|spoločnosť)\b', value):
            business_hint = True
    return {'lines': address_lines, 'country': country, 'ids': identifiers,
            'business_hint': business_hint or bool(identifiers)}


def item(row, currency, position):
    quantity = numeric(row, '.wCount', r'([0-9]{1,7}(?:[,.][0-9]{1,3})?)')
    net, gross = amount(row, '.wPriceWoVAT', currency), amount(row, '.wPriceWVAT', currency)
    tax = numeric(row, '.wVAT', r'([0-9]{1,2}(?:[,.][0-9]{1,2})?)\s*%')
    if quantity <= 0 or net < 0 or gross < net:
        raise BillingOrderError('source_amount_invalid')
    catalog = row.select_one('.catalog-id')
    return {'position': position, 'kind': 'goods', 'description': text(required(row, '.tdNazov')),
            'code': text(catalog, 100) if catalog and catalog.get_text(strip=True) else None,
            'quantity': quantity, 'rate': tax, 'printed_net': net, 'printed_gross': gross}


def extended(items, *, per_unit):
    return [{**row, 'unit_net': row['printed_net'] if per_unit else (row['printed_net'] / row['quantity']).quantize(
                 Decimal('0.0001'), rounding=ROUND_HALF_UP),
             'net': money(row['printed_net'] * row['quantity']) if per_unit else row['printed_net'],
             'gross': money(row['printed_gross'] * row['quantity']) if per_unit else row['printed_gross']} for row in items]


def supplemental(cart, currency, position, kind, net_field, vat_field, gross_field, sign=1):
    net, gross = amount(cart, net_field, currency), amount(cart, gross_field, currency)
    if net * gross < 0 or sign == 1 and min(net, gross) < 0 or abs(gross) < abs(net):
        raise BillingOrderError('source_amount_invalid')
    net, gross = sign * abs(net), sign * abs(gross)
    if net == gross == 0:
        return None
    tax = numeric(cart, vat_field, r'([0-9]{1,2}(?:[,.][0-9]{1,2})?)\s*%')
    label = text(required(cart, net_field).find_parent('tr').select_one('td.first'), 150)
    return {'position': position, 'kind': kind, 'description': label, 'code': None, 'quantity': Decimal(1),
            'rate': tax, 'unit_net': net, 'net': net, 'gross': gross}


def sum_money(lines, key):
    return sum((row[key] for row in lines), Decimal(0))


def parse(html, order_number):
    if len(html) > source.MAX_HTML:
        raise BillingOrderError('source_incomplete')
    document = BeautifulSoup(html, 'html.parser')
    if text(document.title) != source.PROJECT_TITLE:
        raise BillingOrderError('source_incomplete')
    detail = required(document, '.detailObjednavky')
    head = required(detail, ':scope > .hlavicka')
    label = text(required(head, '.item.cislo'))
    if re.findall(r'(?<!\d)\d+(?!\d)', label) != [order_number]:
        raise BillingOrderError('source_order_conflict')
    dates = re.findall(r'\b(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})\b', text(required(head, ':scope > span.item:not([class*="item "])')))
    if len(dates) != 1:
        raise BillingOrderError('source_incomplete')
    try:
        placed = datetime.strptime(re.sub(r'\s+', '', dates[0]), '%d.%m.%Y').date()
    except ValueError:
        raise BillingOrderError('source_incomplete') from None
    cart = required(detail, '#nakupny-kosik')
    gross, currency = price(cart, '.trCenaKUhrade .editSumaSDPH')
    net = amount(cart, '.trCenaKUhrade .editSumaBezDPH', currency)
    goods_net = amount(cart, '.editTovarSumaBezDPH', currency)
    goods_gross = amount(cart, '.editTovarSumaSDPH', currency)
    products = cart.select('tr.trTovar', limit=251)
    if not 1 <= len(products) <= 250:
        raise BillingOrderError('source_incomplete')
    items = [item(row, currency, position) for position, row in enumerate(products, 1)]
    candidates = [rows for rows in (extended(items, per_unit=True), extended(items, per_unit=False))
                  if (sum_money(rows, 'net'), sum_money(rows, 'gross')) == (goods_net, goods_gross)]
    if not candidates or len(candidates) == 2 and candidates[0] != candidates[1]:
        raise BillingOrderError('source_amount_conflict')
    lines = candidates[0]
    for kind, selectors, sign in (
        ('payment', ('.editSumaPlatbaBezDPH', '.editSumaPlatbaDPH', '.editSumaPlatbaSDPH'), 1),
        ('shipping', ('.editSumaDopravaBezDPH', '.editDopravaDPH', '.editSumaDopravaSDPH'), 1),
        ('discount', ('.editZlavaBezDph', '.editZlavaDph', '.editZlavaSDph'), -1),
    ):
        row = supplemental(cart, currency, len(lines) + 1, kind, *selectors, sign=sign)
        if row is not None:
            lines.append(row)
    if (sum_money(lines, 'net'), sum_money(lines, 'gross')) != (net, gross) or not 0 <= net <= gross:
        raise BillingOrderError('source_amount_conflict')
    linked = document.select_one(f'input[name="chbOznacObjednavka{order_number}"]')
    legacy_row = linked.find_parent('tr') if linked else None
    scopes = [detail, *([legacy_row] if legacy_row else [])]
    links = [a.get('href', '') for scope in scopes for a in scope.select('a[href]')]
    selected_state = text(required(head, '.zmena_stavu select[name=cbStavObjednavky] option[selected]'))
    return {'number': order_number, 'placed': placed, 'currency': currency, 'net': net, 'gross': gross,
            'buyer': address(detail, '#addrInvoice > div'), 'ship_to': address(detail, '#addrDelivery > div')['country'],
            'has_legacy_invoice': any('tlacFakturu' in href for href in links),
            'has_proforma': any('tlacPredfakturu' in href for href in links),
            'status': selected_state,
            'lines': [{key: value for key, value in row.items() if not key.startswith('printed_')} for row in lines]}


def read(credentials, order_number):
    return parse(source.read_order_html(credentials, order_number), order_number)
