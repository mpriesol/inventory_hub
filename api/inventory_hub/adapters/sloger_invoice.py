"""Sloger EUR invoices. The tax recap is per rate, not per rounded line."""
import re
from collections import defaultdict
from decimal import Decimal

from inventory_hub.services.product_identity import barcode_keys

from .purchase_pdf import PurchaseLine, cents, domestic_invoice, layout_lines, one, read_pdf, require

ERROR = 'Unsupported or inconsistent Sloger invoice'
MONEY = r'\d+\.\d\d'
PRICE = re.compile(rf' (\d+)(?: (ks|pár|páry|párov|sada|bal\.))? (-?{MONEY}) € '
                   rf'(\d+) % (-?{MONEY}) € (-?{MONEY}) €$')
ITEM = re.compile(r'(.+?)(?: \(ID \d+\) (Prevedenie: .+?))? \(ID \d+, '
                  r'Kód produktu: ([A-Za-z0-9._/-]+(?: [A-Za-z0-9._/-]+)?), EAN: (\d{13})\)')
SERVICES = {'Poštovné a balné': 'freight', 'Dobierka': 'fee', 'Zľava': 'discount'}


def _line(sequence, name, prices):
    item = ITEM.fullmatch(name)
    require(item or name in SERVICES)
    sku = ean = ''
    kind = SERVICES.get(name, 'goods')
    if item:
        title, variant, sku, ean = item.groups()
        require(barcode_keys([ean]) and 'Kód produktu:' not in title and 'EAN:' not in title)
        # A long identifier can wrap after a hyphen in the description column.
        require(' ' not in sku or '- ' in sku)
        sku = sku.replace('- ', '-')
        name = title + (' ' + variant if variant else '')
    units, unit, cost, rate, gross_unit, gross = prices
    qty, price, vat = map(Decimal, (units, cost, rate))
    net = qty * price
    factor = 1 + vat / 100
    require(qty > 0 and vat in (19, 23) and (unit is not None if item else qty == 1)
            and (price < 0 if kind == 'discount' else price >= 0)
            and cents(price * factor) == Decimal(gross_unit) and cents(net * factor) == Decimal(gross))
    return PurchaseLine(sequence, sku, name, qty, price, vat, net, Decimal(gross), ean,
                        line_type=kind, unit=unit, source_facts={'printed_unit_gross': gross_unit})


def _rows(body):
    rows, parts, prices = [], [], None
    # Included recycling charges may wrap over two lines. Never add them again.
    table = re.sub(r'(?: -)?[ \n]Cena zahŕňa recyklačný[ \n]poplatok \d+\.\d{1,2} €(?=\n|$)',
                   '', '\n'.join(body))
    for line in table.splitlines():
        match = PRICE.search(line)
        if match:
            require(prices is None)
            prices, line = match.groups(), line[:match.start()]
        parts.append(line)
        require(len(parts) <= 16)
        if (line.endswith(')') and 'EAN:' in ' '.join(parts)) or line in SERVICES:
            require(prices)
            rows.append(_line(len(rows) + 1, ' '.join(parts), prices))
            parts, prices = [], None
    require(not parts and prices is None and sum(r.line_type == 'freight' for r in rows) == 1)
    return rows


def parse_pages(pages):
    first = '\n'.join(layout_lines(pages[0]))
    number = one(r'^DODÁVATEĽ: Faktúra (\d{10})$', first)
    require('\nSLOGER, j.s.a.\n' in first and re.search(r'\bIČ DPH: SK2120802464\b', first))
    body = []
    for index, page in enumerate(pages, 1):
        lines = layout_lines(page)
        require(lines[-1] == f'Strana {index}/{len(pages)}' and lines[-2].startswith('Vystavil: SLOGER, j.s.a.'))
        headings = [i for i, line in enumerate(lines) if line.startswith('Názov a popis položky Počet Jednotka ')]
        require(len(headings) == 1 or (not headings and index > 1 and index == len(pages)))
        start = 0
        if headings:
            start = headings[0] + 2
            require(lines[start-1] in ('bez DPH s DPH', 'bez DPH s DPH DPH'))
            if index > 1:
                require(lines[:start-2] in ([], ['Jedn. Jedn. Celkom s']))
        body.extend(lines[start:-2])
    end, = [i for i, line in enumerate(body) if line.startswith('Spôsob dodania:') and line.endswith('Základ DPH Výška DPH')]
    rows = _rows(body[:end])
    recap = '\n'.join(body[end:])
    bases = defaultdict(Decimal)
    for row in rows:
        bases[row.vat] += row.net
    rates = re.findall(rf'DPH (\d+)% ({MONEY}) € ({MONEY}) €$', recap, re.M)
    require(len(rates) == len(bases) and {Decimal(r[0]) for r in rates} == set(bases))
    net = tax = Decimal(0)
    for rate, base, due in rates:
        require(bases[Decimal(rate)] == Decimal(base) and cents(Decimal(base) * Decimal(rate) / 100) == Decimal(due))
        net += Decimal(base)
        tax += Decimal(due)
    if len(rates) > 1 or 'Celkom ' in recap:
        require(tuple(map(Decimal, one(rf'^Celkom ({MONEY}) € ({MONEY}) €$', recap))) == (net, tax))
    gross = Decimal(one(rf'^Celková suma: ({MONEY}) €$', recap))
    return domestic_invoice(number, first, 'Dátum vystavenia', net, tax, gross, rows)


def parse_invoice_pdf(content):
    return read_pdf(content, parse_pages, ERROR)
