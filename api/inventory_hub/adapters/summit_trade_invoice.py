"""Summit Trade's Czech VAT-exempt EUR purchase invoices."""
import re
from decimal import Decimal

from inventory_hub.services.identifiers import ProductIdentifierService

from .purchase_pdf import PurchaseLine, amount, cents, layout_lines, one, read_pdf, require, validated


HEADER = 'Označení dodávky Množství DPH bez DPH Sleva DPH DPH'
MONEY = r'[0-9]+\.[0-9]{2}'
ROW = re.compile(rf'(.+?) ([1-9][0-9]*) (ks|Pár) ({MONEY}) (?:({MONEY}) % )?({MONEY}) ({MONEY})')
TOTAL = re.compile(rf'QR platba Celkem včetně DPH \(EUR\): ({MONEY})')


def _item(index, match, details):
    name, quantity, unit, original, discount, price, net = match.groups()
    quantity, original, price, net = map(amount, (quantity, original, price, net))
    discount = amount(discount) if discount else None
    require(price > 0 and quantity * price == net)
    if discount is None:
        require(original == price)
    else:
        require(0 <= discount < 100 and cents(original * (100 - discount) / 100) == price)
    sku = ean = ''
    facts = {}
    freight = re.fullmatch(r'Dopravné \(([0-9]+,[0-9]{2}) €\)', name)
    if freight or name == 'Doprava: Dobírka':
        require(not details and quantity == 1 and unit == 'ks' and discount is None)
        if freight:
            require(amount(freight[1]) == price)
        kind = 'freight' if freight else 'fee'
    else:
        kind = 'goods'
        require(1 <= len(details) <= 2)
        if len(details) == 2:
            require(re.fullmatch(r'-[0-9]+cm', details[0]) and name[-1].isdigit())
            name += details[0]
        code = re.fullmatch(r'EAN: ([0-9]{13})([A-Z]?)', details[-1])
        require(code and code[1].strip('0') and ProductIdentifierService.is_valid_ean13_checksum(code[1]))
        if code[2]:
            # A shared numeric stem with a colour suffix is not the unit GTIN.
            sku = code[1] + code[2]
            facts['printed_identifier'] = sku
        else:
            ean = code[1]
    return PurchaseLine(index, sku, name, quantity, price, Decimal(0), net, net, ean=ean,
                        line_type=kind, unit=unit, unit_price_before_discount=original,
                        discount_percent=discount, source_facts=facts)


def parse_pages(pages):
    require(pages)
    data = [layout_lines(page) for page in pages]
    first = '\n'.join(data[0])
    require(len(data[0]) > 4 and 'SUMMIT TRADE, s.r.o.' in first and re.search(r'\bDIČ: CZ29400015\b', first))
    number = one(r'^FAKTURA - DAŇOVÝ DOKLAD Číslo faktury: ([0-9]+)$', first)
    require(re.fullmatch(r'Číslo prodejní objednávky: [0-9]+', data[0][1])
            and re.fullmatch(r'Číslo dodacího listu: [A-Z0-9]+', data[0][2]))
    body = []
    for index, lines in enumerate(data, 1):
        require(len(lines) > 4 and lines[:3] == data[0][:3] and lines[3] == f'Strana: {index} / {len(data)}')
        if index == 1:
            require(lines.count(HEADER) == 1)
            lines = lines[lines.index(HEADER) + 1:]
        else:
            lines = lines[4:]
            if lines and lines[0] == HEADER:
                lines = lines[1:]
        require(lines)
        body.extend(lines)
    total = amount(one('^' + TOTAL.pattern + '$', '\n'.join(body)))
    end = next(i for i, line in enumerate(body) if TOTAL.fullmatch(line))
    recap = body[end + 1:]
    if recap and recap[0] == 'NEPLATIT!':
        recap = recap[1:]
    require(len(recap) >= 4 and recap[:2] == ['Daňová rekapitulace (EUR)', 'DPH % Základ DPH Částka DPH Celkem'])
    require(recap[2] == f'0 {total} 0.00 {total}'
            and recap[3].endswith('Dodání zboží osvobozené od daně podle §64 zákona o DPH.'))
    require(not any(ROW.fullmatch(s) or s.startswith('EAN:') or re.match(r'^\d+ ', s) for s in recap[4:]))
    rows = []
    pos = 0
    while pos < end:
        row = ROW.fullmatch(body[pos])
        require(row)
        pos += 1
        start = pos
        while pos < end and not ROW.fullmatch(body[pos]):
            pos += 1
        rows.append(_item(len(rows) + 1, row, body[start:pos]))
    dates = re.sub(r'(\d{1,2})\. (\d{1,2})\. (\d{4})\b',
                   lambda m: f'{int(m[1]):02}.{int(m[2]):02}.{m[3]}', first)
    return validated(number, dates, total, rows)


def parse_invoice_pdf(content):
    return read_pdf(content, parse_pages, 'Unsupported or inconsistent Summit Trade invoice')
