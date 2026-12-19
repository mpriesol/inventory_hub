"""Ticket To The Moon GmbH. English Odoo originals, EUR, intra-EU goods."""
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import re

from .purchase_pdf import PurchaseInvoice, PurchaseLine, amount, one, read_pdf
from .sk_profi_bike_invoice import InvoiceParseError

ERROR = 'Unsupported or inconsistent Ticket To The Moon invoice'
DATE = r'\d{2}/\d{2}/\d{4}'
MONEY = r'(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}'
LINE = re.compile(
    r'(.+?) (\d+(?:\.00)?) (Unit\(s\) )?(?:Indonesia )?(\d+\.\d{3}) '
    rf'(?:(\d+\.\d{{3}}) )?i\. g\. L\. (0% )?({MONEY}) €')
ITEM = re.compile(r'\[(TM[A-Z0-9._-]+)] (.+)')
SHIPPING = {'B2B Delivery', 'Delivery Costs EU'}


def require(value):
    if not value:
        raise InvoiceParseError(ERROR)


def _line(n, raw, tail, discounts):
    match = LINE.fullmatch(raw)
    require(match)
    title, qty, unit, price, rate, tax, net = match.groups()
    require(discounts == (rate is not None))
    # Narrow tables wrap the unit, tax and end of the name onto the next line.
    if not tax:
        require(tail.endswith('0%'))
        tail = tail[:-2].strip()
    if not unit:
        require(tail.endswith('Unit(s)'))
        tail = tail[:-7].strip()
    require(not tail or not any(token in tail for token in ('€', '[', 'Unit(s)', '%')))
    title = (title + ' ' + tail).strip()
    qty, price, rate, net = amount(qty), amount(price), amount(rate or '0'), Decimal(net.replace(',', ''))
    cost = price * (1 - rate / 100)
    require(qty > 0 and rate <= 100 and (qty * cost).quantize(Decimal('.01'), rounding=ROUND_HALF_UP) == net)
    sku, kind, facts = '', 'freight', {}
    if title not in SHIPPING:
        item = ITEM.fullmatch(title)
        require(item and len(item[1]) <= 100)
        sku, title = item.groups()
        kind = 'goods' if net > 0 else 'sample'
        facts = {'brand': 'Ticket to the Moon'}
    return PurchaseLine(n, sku, title, qty, cost.quantize(Decimal('.0001'), rounding=ROUND_HALF_UP),
                        Decimal(0), net, net, unit='Unit(s)', line_type=kind, source_facts=facts,
                        unit_price_before_discount=price, discount_percent=rate if discounts else None)


def _dates(first):
    # Both layouts use US dates. Newer originals put only the issue date on line two.
    dates = one(r'^Invoice Date([^\n]*)\n([^\n]+)$', first)
    if 'Due Date ' in dates[0]:
        due = one(rf'Due Date ({DATE})\b', dates[0])
        issued = one(rf'^({DATE})$', dates[1])
    else:
        require('Due Date:' in dates[0])
        issued, due = one(rf'^({DATE}) ({DATE})\b', dates[1])
    return tuple(datetime.strptime(value, '%m/%d/%Y').date() for value in (issued, due))


def parse_pages(pages):
    lines = []
    for pos, page in enumerate(pages, 1):
        # The PDF font maps the symbol for "Unique" to NUL. Keep the printed name.
        page = page.replace('Unique (\x00)', 'Unique')
        raw = [' '.join(x.split()) for x in page.splitlines() if x.strip()]
        require(raw and raw[0] == 'TICKET TO THE MOON GmbH' and 'VAT: DE340315680' in raw
                and raw[-1] == f'Page: {pos} / {len(pages)}' and '\x00' not in page)
        text = '\n'.join(raw)
        heading = one(r'^(DESCRIPTION.*QUANTITY.*TAXES.*)$', text)
        if pos == 1:
            number = one(r'^Invoice (INV(?:\d{9}|/\d{4}/\d{5}))$', text)
            issued, due = _dates(text)
            require(due >= issued and number.replace('/', '')[3:7] == str(issued.year))
            discounts = 'DISC.%' in heading
        else:
            require('Invoice INV' not in text and discounts == ('DISC.%' in heading))
        body = raw[raw.index(heading)+1:]
        if body[0] in ('PRICEPRICE', 'PRICE'):
            body = body[1:]
        if pos == len(pages):
            def money(label):
                return Decimal(one(rf'(?:^| ){label} ({MONEY}) €$', text).replace(',', ''))

            total = money('Total(?:Total)?')
            require(total > 0 and money('Untaxed Amount(?:Untaxed Amount)?') == total
                    and money('Tax') == 0 and 'tax free intracommunity delivery' in text)
            stop = next(i for i, line in enumerate(body) if 'Untaxed Amount' in line)
            require(not any(s.startswith('[') for s in body[stop:]))
        else:
            stop = next(i for i, line in enumerate(body) if line.startswith('Bank details:'))
        i = 0
        while i < stop:
            row = body[i]
            i += 1
            tail = ''
            if i < stop and '€' not in body[i]:
                tail = body[i]
                i += 1
            lines.append(_line(len(lines) + 1, row, tail, discounts))
    require(lines and any(line.line_type == 'goods' for line in lines)
            and sum(line.net for line in lines) == total)
    return PurchaseInvoice(number, issued, due, total, Decimal(0), total, tuple(lines))


def parse_invoice_pdf(content):
    return read_pdf(content, parse_pages, ERROR)
