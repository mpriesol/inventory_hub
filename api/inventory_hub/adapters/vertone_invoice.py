"""Vertone EUR originals contain descriptions, never infer a SKU from a name."""
import re
from dataclasses import replace
from decimal import Decimal

from .purchase_pdf import PurchaseLine, amount, one, read_pdf, validated
from .sk_profi_bike_invoice import InvoiceParseError

ERROR = 'Unsupported or inconsistent Vertone invoice'
HEADER = r'Označení dodávky +Množství +J\.cena +Sleva +Cena +%DPH +DPH +Celkem'
MONEY = r'\d+(?: \d{3})*,\d{2}'
ROW = re.compile(rf' *(.+?) {{2,}}(\d+)(?: +(ks|pár|sa|bal))? +({MONEY}) +({MONEY}) +0% +0,00 +({MONEY}) *')
FREIGHT = {'.Obchodní balík', '.DPD na adresu VOC SK', '.DPD na adresu VOC',
           'Faktúra so splatnosťou - DPD na adresu', 'Doprava'}


def parse_pages(pages):
    if not 1 <= len(pages) <= 2:
        raise InvoiceParseError(ERROR)
    first = pages[0]
    number = one(r'^ *VERTONE s\.r\.o\. +FAKTURA - DAŇOVÝ DOKLAD č\. +(\d{9}) *$', first)
    if (not re.search(r'DIČ: +CZ09568719\b', first) or one(r'Variabilní symbol: +(\d+)', first) != number
            or 'Rekapitulace DPH v Kč:' not in pages[-1] or not re.search(HEADER, first)):
        raise InvoiceParseError(ERROR)
    if len(pages) == 2:
        # Only the currency recap may spill over. Never ignore a second table of goods.
        prefix = pages[1].split('Rekapitulace DPH v Kč:', 1)[0].strip()
        table, _, notes = prefix.partition('Těšíme se na další spolupráci.')
        if (not re.fullmatch(HEADER, table.strip()) or re.search(r'\d+,\d\d|%|Součet položek', notes)
                or one(r'Strana 2 dokladu +(\d+)', pages[1]) != number):
            raise InvoiceParseError(ERROR)
    marker = 'Fakturujeme Vám zboží dle Vaší objednávky:'
    if first.count(marker) != 1 or first.count('Součet položek') != 1:
        raise InvoiceParseError(ERROR)
    body, _, totals = first.split(marker)[1].partition('Součet položek')
    recap = one(rf'^\s*({MONEY}) +0,00 +({MONEY})\s+CELKEM K ÚHRADĚ +Částky jsou uvedeny v +EUR +({MONEY}) *$', totals)
    if len(set(map(amount, recap))) != 1:
        raise InvoiceParseError(ERROR)
    body = re.sub(r'^\s*\d{8}(?:, *\d{8})* *\n', '', body, count=1)
    rows = []
    for line in body.splitlines():
        if not line.strip():
            continue
        match = ROW.fullmatch(line)
        if not match:
            if not rows or len(line.rstrip()) > 60 or '%' in line or re.search(r'\d+,\d\d +\d+,', line):
                raise InvoiceParseError(ERROR)
            rows[-1] = replace(rows[-1], title=rows[-1].title + ' ' + ' '.join(line.split()))
            continue
        title, qty, unit, price, net, gross = match.groups()
        title = ' '.join(title.split())
        qty, price, net = Decimal(qty), amount(price), amount(net)
        if not title or qty <= 0 or qty * price != net or net != amount(gross):
            raise InvoiceParseError(ERROR)
        rows.append(PurchaseLine(len(rows) + 1, '', title, qty, price, Decimal(0), net, net, unit=unit))
    for index, row in enumerate(rows):
        if row.title in FREIGHT:
            rows[index] = replace(row, line_type='freight')
        elif not row.unit:
            raise InvoiceParseError(ERROR)
        elif 'použitý vzorek' in row.title.casefold():
            rows[index] = replace(row, line_type='sample')
    return validated(number, first, amount(recap[2]), rows)


def parse_invoice_pdf(content):
    return read_pdf(content, parse_pages, ERROR)
