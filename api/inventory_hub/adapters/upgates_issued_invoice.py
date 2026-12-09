"""Read printed commercial values from an identified Slovak Upgates EUR invoice."""
from datetime import datetime
from decimal import Decimal
from io import BytesIO
import re

from pypdf import PdfReader


class PrintedInvoiceError(ValueError):
    pass


def printed_eur(cell):
    cell = cell.strip().replace('\xa0', ' ')
    if not re.fullmatch(r'-?(?:\d+|\d{1,3}(?: \d{3})+)(?:,\d{1,4})? *€', cell):
        raise PrintedInvoiceError()
    return Decimal(cell[:-1].replace(' ', '').replace(',', '.'))


def extract_text(content):
    reader = PdfReader(BytesIO(content))
    if reader.is_encrypted or not 1 <= len(reader.pages) <= 40:
        raise PrintedInvoiceError()
    return '\n'.join(page.extract_text(extraction_mode='layout') or '' for page in reader.pages)


def printed_facts(body, number):
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    if f'Faktúra {number}' not in lines or 'Upgates' not in body:
        raise PrintedInvoiceError()
    def printed_date(label):
        matches = set(re.findall(re.escape(label) + r':\s*(\d{2}\.\d{2}\.\d{4})', body))
        if len(matches) != 1:
            raise PrintedInvoiceError()
        return datetime.strptime(matches.pop(), '%d.%m.%Y').date().isoformat()
    def unique_total(label):
        amounts = [printed_eur(line[len(label):]) for line in lines if line.startswith(label)]
        if len(amounts) != 1:
            raise PrintedInvoiceError()
        return amounts[0]

    rows, totals, in_items = [], [], False
    for line in lines:
        cells = re.split(r'\s{2,}', line)
        if cells == ['Položka', 'Množstvo', 'Jedn. cena', 'DPH', 'Cena (bez DPH)', 'Cena s DPH']:
            in_items = True
        elif line.startswith('Celková cena:'):
            in_items = False
        elif in_items and len(cells) == 6:
            quantity = re.fullmatch(r'(-?\d+(?:,\d+)?)\s+(.+)', cells[1])
            rate = re.fullmatch(r'(\d+(?:,\d+)?)\s*%', cells[3])
            if not quantity or not rate:
                raise PrintedInvoiceError()
            rows.append({'name':cells[0], 'quantity':quantity[1].replace(',', '.'), 'unit':quantity[2],
                         'vat':rate[1].replace(',', '.'), 'price_per_unit_without_vat':str(printed_eur(cells[2])),
                         'price_without_vat':str(printed_eur(cells[4])), 'price_with_vat':str(printed_eur(cells[5]))})
        elif cells[0] == 'Celkom' and len(cells) == 4:
            totals.append(tuple(printed_eur(c) for c in cells[1:]))
    if len(totals) != 1 or not rows:
        raise PrintedInvoiceError()
    net, tax, gross = totals[0]
    if (gross != unique_total('Celková cena:') or net + tax != gross
            or sum(Decimal(row['price_with_vat']) for row in rows) != gross
            or sum(Decimal(row['price_without_vat']) for row in rows) != net):
        raise PrintedInvoiceError()
    return {'date_of_issuance':printed_date('Dátum vystavenia'), 'date_of_expiration':printed_date('Dátum splatnosti'),
            'total_without_vat':str(net), 'total_with_vat':str(gross), 'items':rows}
