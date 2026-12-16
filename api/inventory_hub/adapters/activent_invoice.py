"""Activent 365 Altus VARIO EUR purchase invoices and turnover credits."""
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from io import BytesIO
import re

from pypdf import PdfReader

from inventory_hub.adapters.sk_profi_bike_invoice import Invoice, InvoiceLine, InvoiceParseError


AMOUNT = r'-?\d+(?: \d{3})*,\d{2}'
DATE = r'(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})'
NUMBERS = re.compile(rf'^\s*(\d+)\s+(?:(?:{AMOUNT})\s+(?:\d+(?:,\d+)?%\s+)?)?({AMOUNT})\s+0%\s+({AMOUNT})\s+({AMOUNT})\s*$')
ERROR = 'Activent 365: neúplný alebo nezhodný doklad EUR.'


def amount(value):
    return Decimal(value.replace(' ', '').replace(',', '.'))


def read_date(label, header):
    match = re.search(label + r':\s*' + DATE, header)
    if not match:
        raise InvoiceParseError(ERROR)
    return datetime.strptime(re.sub(r'\s', '', match[1]), '%d.%m.%Y').date()


@dataclass(frozen=True)
class ActiventLine(InvoiceLine):
    line_type: str = 'goods'


@dataclass(frozen=True)
class ActiventInvoice(Invoice):
    document_type: str = 'invoice'

    @property
    def receiving_lines(self):
        return tuple(line for line in self.lines if line.line_type == 'goods')


def read_table(page, credit, start, previous_header):
    rows = page.strip().splitlines()
    headers = [i for i, row in enumerate(rows) if re.search(r'(Category.*Description.*PLU.*Quantity|Kategorie.*Popis.*Kat\. číslo.*Množství)', row)]
    if len(headers) == 1:
        header = rows[headers[0]]
        row_start = headers[0] + 2
    elif not headers and previous_header:
        header, row_start = previous_header, 1
    else:
        raise InvoiceParseError(ERROR)
    desc = re.search(r'Description|Popis', header).start()
    sku = re.search(r'PLU|Kat\. číslo', header).start()
    qty = re.search(r'Quantity|Množství', header).start()
    lines = []
    for row in rows[row_start:]:
        if not row.strip():
            continue
        if re.match(r'^\s*(?:Total:|Celkem:|To be continued on page|Pokračování na straně)', row):
            break
        # The PDF positions values against the printed headings. Line continuations
        # can wrap the category, description or PLU independently.
        category = row[:desc].strip()
        title = ' '.join(row[desc:sku].split())
        code = ' '.join(row[sku:qty].split())
        values = row[qty:]
        if not values.strip() and lines:
            previous = lines[-1]
            lines[-1] = replace(previous, title=' '.join(filter(None, (previous.title, title))),
                                sku=' '.join(filter(None, (previous.sku, code))))
            continue
        data = NUMBERS.fullmatch(values)
        if not data or not title:
            raise InvoiceParseError(ERROR)
        units, net_price, gross_price, total = map(amount, data.groups())
        fee = code.casefold() == 'dopr.' or category.casefold() in ('doprava', 'freight')
        kind = 'discount' if credit or fee and total < 0 else 'freight' if fee else 'goods'
        if (units <= 0 or kind == 'goods' and (not code or net_price < 0)
                or abs(gross_price * units - total) > units * Decimal('.01')):
            raise InvoiceParseError(ERROR)
        signed = -1 if credit else 1
        lines.append(ActiventLine(start + len(lines) + 1, code, title, units, signed * net_price, Decimal(0),
                                  signed * total, signed * total, line_type=kind))
    return lines, header


def parse_pages(pages):
    first = pages[0]
    identity = re.search(r'^\s*(Invoice|Faktura|Credit Memo) +(\d{9})\s*$', first, re.M)
    if (not identity or not re.search(r'^(?:Supplier:\s+Customer:|Dodavatel:\s+Odběratel:)\s*\nActivent 365 s\.r\.o\.', first, re.M)
            or not re.search(r'\bCZ03659496\b', first)
            or not re.search(r'(?:Document no\.|Číslo dokladu):\s*' + identity[2] + r'\b', first)):
        raise InvoiceParseError(ERROR)
    credit = identity[1] == 'Credit Memo'
    lines = []
    previous_header = None
    for i, page in enumerate(pages, 1):
        if (not re.search(r'^\s*' + identity[1] + ' +' + identity[2] + r'\s*$', page, re.M)
                or not re.search(rf'\b(?:Page {i} of {len(pages)}|Strana {i} z {len(pages)})\b', page)):
            raise InvoiceParseError(ERROR)
        page_lines, previous_header = read_table(page, credit, len(lines), previous_header)
        lines.extend(page_lines)
    summary = re.findall(rf'^\s*(?:Total|Celkem):\s+(\d+)\s+({AMOUNT})\s*$', pages[-1], re.M)
    recap = re.findall(rf'^\s*0%\s+{AMOUNT}\s+0,00\s+(?:Total|Celkem):\s+({AMOUNT})\s+EUR\s*$', pages[-1], re.M)
    if len(summary) != 1 or len(recap) != 1:
        raise InvoiceParseError(ERROR)
    qty, printed = summary[0]
    gross = amount(printed) * (-1 if credit else 1)
    if (not lines or amount(printed) < 0 or amount(printed) != amount(recap[0]) or sum(r.qty for r in lines) != Decimal(qty)
            or gross != sum(r.gross for r in lines) or not credit and not any(r.line_type == 'goods' for r in lines)):
        raise InvoiceParseError(ERROR)
    return ActiventInvoice(identity[2], read_date(r'(?:Issue date|Datum vystavení)', first),
                           read_date(r'(?:Due for payment|Datum splatnosti)', first),
                           gross, Decimal(0), gross, tuple(lines), 'credit_note' if credit else 'invoice')


def parse_invoice_pdf(content):
    if not content.startswith(b'%PDF-') or len(content) > 20 * 1024 * 1024:
        raise InvoiceParseError(ERROR)
    try:
        reader = PdfReader(BytesIO(content))
        if reader.is_encrypted or not 1 <= len(reader.pages) <= 100:
            raise InvoiceParseError(ERROR)
        return parse_pages([page.extract_text(extraction_mode='layout') for page in reader.pages])
    except Exception as exc:
        raise InvoiceParseError(ERROR) from exc
