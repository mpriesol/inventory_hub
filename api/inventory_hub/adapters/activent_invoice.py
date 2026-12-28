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
    source_facts: dict | None = None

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


_SHOP_HEADER = 'Kód Quantity Název produktu Cena/J bez DPH DPH% Celkem'
_PRICE = r'-?\d+(?:\.\d{1,4})?'
_SHOP_LINE = re.compile(rf'(\d{{6}}|dopr\.) (\d+) (.+?) ({_PRICE}) ({_PRICE}) 0 \(0%\) ({_PRICE})')


def _shop_invoice(page):
    # This Czech print uses a decimal point in the table and commas in the recap.
    rows = [' '.join(row.split()) for row in page.splitlines() if row.strip()]
    if (rows[0] != 'Faktura' or not re.fullmatch(r'\d{9}', rows[1])
            or 'Dodavatel: Activent 365 s.r.o.' not in rows or not re.search(r'\bCZ03659496\b', page)
            or re.findall(r'Variabilní symbol:\s*(\d+)\b', page) != [rows[1]]
            or rows.count(_SHOP_HEADER) != 1):
        raise InvoiceParseError(ERROR)
    lines, title = [], ''
    start = rows.index(_SHOP_HEADER) + 1
    for pos in range(start, len(rows)):
        row = rows[pos]
        if row.startswith('Celkem '):
            break
        if re.fullmatch(rf'Původní cena bez DPH: {_PRICE}', row) and lines and not title:
            continue
        match = _SHOP_LINE.fullmatch(row)
        if not match:
            if title or re.match(r'\d+ |dopr\.', row) or '%' in row:
                raise InvoiceParseError(ERROR)
            title = row
            continue
        sku, qty, text, unit, net, gross = match.groups()
        units, price, total = Decimal(qty), Decimal(unit), Decimal(net)
        kind = 'goods' if sku != 'dopr.' else 'discount' if total < 0 else 'freight'
        if (units <= 0 or price * units != total or total != Decimal(gross)
                or kind == 'goods' and price < 0 or bool(title) != text.startswith('Varianta:')
                or kind == 'discount' and not text.startswith('Sleva za platbu předem ')):
            raise InvoiceParseError(ERROR)
        lines.append(ActiventLine(len(lines) + 1, sku, title or text, units, price, Decimal(0),
                                  total, total, line_type=kind))
        title = ''
    else:
        raise InvoiceParseError(ERROR)
    recap = '\n'.join(rows[pos:])
    total = sum(line.net for line in lines)
    if not any(line.line_type == 'goods' for line in lines) or title or total < 0:
        raise InvoiceParseError(ERROR)
    def values(pattern):
        return [amount(v) for v in re.findall(pattern, recap, re.M)]
    gross = values(rf'^Celkem s DPH: ({AMOUNT}) €$')
    rounding = values(rf'^Zaokrouhlení: ({AMOUNT}) €$')
    if (values(rf'^Celkem ({AMOUNT}) 0,00 {AMOUNT}$') != [total]
            or values(rf'^Celkem {AMOUNT} 0,00 ({AMOUNT})$') != [total]
            or values(rf'Celkem bez DPH: ({AMOUNT}) €$') != [total]
            or values(rf'^0% ({AMOUNT}) € 0,00 € {AMOUNT} €$') != [total]
            or values(rf'^0% {AMOUNT} € 0,00 € ({AMOUNT}) €$') != [total]
            or values(rf'^DPH: ({AMOUNT}) €$') != [0] or len(gross) != 2 or gross[0] != total
            or len(rounding) != 1 or abs(rounding[0]) > Decimal('0.50')):
        raise InvoiceParseError(ERROR)
    conflict = total + rounding[0] != gross[1]
    if conflict and (rounding[0] or gross[1] != total.to_integral_value()):
        raise InvoiceParseError(ERROR)
    payable = values(rf'^K zaplacení ({AMOUNT}) €$')
    if 'K zaplacení' in recap and payable != [total if conflict else gross[1]]:
        raise InvoiceParseError(ERROR)
    facts = dict(activent_totals=dict(recap=str(total), rounding=str(rounding[0]),
                                      final=str(gross[1]), conflict=conflict))
    if payable:
        facts['payment'] = dict(amount_due=str(payable[0]))
    verified = payable[0] if payable else gross[1]
    return ActiventInvoice(rows[1], read_date('Datum vystavení', page), read_date('Datum splatnosti', page),
                           total, Decimal(0), verified, tuple(lines), source_facts=facts)


def parse_pages(pages):
    first = pages[0]
    if len(pages) == 1 and _SHOP_HEADER in ' '.join(first.split()):
        return _shop_invoice(first)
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
