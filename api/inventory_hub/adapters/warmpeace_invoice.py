"""Pavel Habětín / Warmpeace. The reference identifies a model, not a variant."""
import re
from dataclasses import replace
from decimal import Decimal, ROUND_HALF_UP

from inventory_hub.services.product_identity import barcode_keys

from .purchase_pdf import PurchaseLine, amount, one, read_pdf, validated
from .sk_profi_bike_invoice import InvoiceParseError

ERROR = 'Unsupported or inconsistent Warmpeace invoice'
MONEY = r'\d+(?: \d{3})*,\d{2}'
HEADER = re.compile(r'^ *# +EAN +Pol\. cel\. +Ref\.č\. +Popis zboží +Počet +Cena/ks +(?:Sleva +)?Cena *\n +sazebníku +celkem *$', re.M)
PREFIX = rf' *(\d+)\. *(?:(\d{{13}}) +(\d{{8}}) +)?(\S+) +(.+?) +({MONEY}) +({MONEY}) +'
ROW = re.compile(PREFIX + rf'({MONEY}) +({MONEY}) *')
NO_DISCOUNT = re.compile(PREFIX + rf'()({MONEY}) *')


def parse_pages(pages):
    if not pages:
        raise InvoiceParseError(ERROR)
    first = pages[0]
    number = one(r'^ *FAKTURA č\. +(\d{9}) *$', first)
    if (not re.search(r'Pavel Habětín +s\.r\.o\.', first) or not re.search(r'DIČ: +CZ26432315\b', first)
            or 'Reverse charge' not in pages[-1]):
        raise InvoiceParseError(ERROR)
    rows = []
    for index, page in enumerate(pages, 1):
        footer = one(r'^(FVZG\d+\.FR3 .*?Page +\d+ / \d+ +of invoice no\. +\d+) *$', page)
        if (not footer.endswith('of invoice no. ' + number)
                or not re.search(rf'Page +{index} / {len(pages)} +of', footer) or len(HEADER.findall(page)) != 1):
            raise InvoiceParseError(ERROR)
        header = HEADER.search(page)
        title_column = header.group().index('Popis zboží')
        pattern = ROW if 'Sleva' in header.group() else NO_DISCOUNT
        body = page[header.end():page.index(footer)]
        if index == len(pages):
            body, sep, totals = body.partition('Cena celkem:')
            if not sep or re.search(r'^\s*\d+\.', totals, re.M):
                raise InvoiceParseError(ERROR)
            net, gross = one(rf'^\s*({MONEY}) EUR\s+- Zaplacená záloha: +0,00 EUR\s+Celkem k úhradě: +({MONEY}) EUR *$', totals)
            if amount(net) != amount(gross):
                raise InvoiceParseError(ERROR)
            total = amount(net)
        previous = len(rows)
        for line in body.splitlines():
            if not line.strip():
                continue
            match = pattern.fullmatch(line)
            if not match:
                if len(rows) == previous or re.search(r'\d+,\d\d|^\s*\d+\.', line):
                    raise InvoiceParseError(ERROR)
                row = rows[-1]
                if not line[:title_column].strip():
                    rows[-1] = replace(row, title=row.title + ' ' + ' '.join(line.split()))
                elif row.line_type == 'freight' and re.fullmatch('Z[0-9]+', line.strip()):
                    rows[-1] = replace(row, source_facts={'reference': row.source_facts['reference'] + ' ' + line.strip()})
                else:
                    raise InvoiceParseError(ERROR)
                continue
            no, ean, tariff, ref, name, qty, price, discount, net = match.groups()
            if pattern is NO_DISCOUNT and re.search(r' \d+,\d\d$', name):
                raise InvoiceParseError(ERROR)
            # In layout extraction the wrapped GLS zone can collide with
            # the next line's model reference. Keep the two facts separate.
            if (ean and re.fullmatch(r'[0-9]{4}Z[0-9]+', ref) and len(rows) > previous
                    and rows[-1].line_type == 'freight' and rows[-1].source_facts == {'reference': 'GLS'}):
                rows[-1] = replace(rows[-1], source_facts={'reference': 'GLS ' + ref[4:]})
                ref = ref[:4]
            title = ' '.join(name.split())
            freight = title.startswith('DOPRAVA - ') and ref == 'GLS'
            if (freight and ean) or (not freight and (not ean or not barcode_keys([ean]))):
                raise InvoiceParseError(ERROR)
            qty, price, discount, net = map(amount, (qty, price, discount or '0', net))
            if (qty <= 0 or qty != qty.to_integral_value() or discount > 100 or
                    (qty * price * (1 - discount / 100)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP) != net):
                raise InvoiceParseError(ERROR)
            cost = (net / qty).quantize(Decimal('.0001'), rounding=ROUND_HALF_UP)
            rows.append(PurchaseLine(int(no), '', title, qty, cost, Decimal(0), net, net, ean or '',
                                     line_type='freight' if freight else 'goods',
                                     unit_price_before_discount=price, discount_percent=discount,
                                     source_facts={'reference': ref, **({'tariff': tariff} if tariff else {})}))
    printed = sum(row.net for row in rows)
    # Some documents round once on the invoice instead of summing the
    # individually rounded positions. Reproduce both calculations exactly.
    if total != printed:
        exact = sum(r.qty * r.unit_price_before_discount * (1 - r.discount_percent / 100) for r in rows)
        if (total <= 0 or abs(total - printed) != Decimal('.01')
                or exact.quantize(Decimal('.01'), rounding=ROUND_HALF_UP) != total):
            raise InvoiceParseError(ERROR)
    return replace(validated(number, first, printed, rows), net=total, gross=total)


def parse_invoice_pdf(content):
    return read_pdf(content, parse_pages, ERROR)
