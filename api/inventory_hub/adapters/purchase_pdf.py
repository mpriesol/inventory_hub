"""Common validation for layout-based purchase invoices."""
import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO

from pypdf import PdfReader

from .sk_profi_bike_invoice import Invoice, InvoiceLine, InvoiceParseError


@dataclass(frozen=True)
class PurchaseLine(InvoiceLine):
    line_type: str = 'goods'
    unit: str | None = None
    unit_price_before_discount: Decimal | None = None
    discount_percent: Decimal | None = None
    source_facts: dict = field(default_factory=dict)


class PurchaseInvoice(Invoice):
    @property
    def receiving_lines(self):
        return tuple(row for row in self.lines if row.line_type == 'goods' and (row.ean or row.sku))


def amount(value):
    return Decimal(value.replace(' ', '').replace(',', '.'))


def one(pattern, text):
    matches = re.findall(pattern, text, re.M)
    if len(matches) != 1:
        raise InvoiceParseError('Missing or ambiguous invoice field')
    return matches[0]


def validated(number, first, total, lines, *, issued_label='Datum vystavení'):
    def read_date(label):
        value = one(label + r':\s*(\d{2}\.\d{2}\.\d{4})\b', first)
        try:
            return datetime.strptime(value, '%d.%m.%Y').date()
        except ValueError as exc:
            raise InvoiceParseError('Invalid invoice date') from exc

    issued = read_date(issued_label)
    due = read_date('Datum splatnosti')
    if (due < issued or total <= 0 or sum(row.net for row in lines) != total
            or sorted(row.number for row in lines) != list(range(1, len(lines) + 1))
            or not any(row.line_type in ('goods', 'sample') for row in lines)):
        raise InvoiceParseError('Inconsistent purchase invoice')
    return PurchaseInvoice(number, issued, due, total, Decimal(0), total, tuple(lines))


def read_pdf(content, parser, error):
    if not content.startswith(b'%PDF-') or len(content) > 20 * 1024 * 1024:
        raise InvoiceParseError(error)
    try:
        reader = PdfReader(BytesIO(content))
        if reader.is_encrypted or not 1 <= len(reader.pages) <= 100:
            raise InvoiceParseError(error)
        return parser([page.extract_text(extraction_mode='layout').replace('\xa0', ' ') for page in reader.pages])
    except Exception as exc:
        raise InvoiceParseError(error) from exc


def layout_lines(page):
    return [' '.join(line.split()) for line in page.splitlines() if line.strip()]


def cents(value):
    return value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def require(condition):
    if not condition:
        raise InvoiceParseError('Inconsistent purchase invoice')


def domestic_invoice(number, first, issued_label, net, tax, gross, lines):
    def date_for(label):
        value = one(label + r' *: *(\d{1,2}\. *\d{1,2}\. *\d{4})\b', first)
        return datetime.strptime(value.replace(' ', ''), '%d.%m.%Y').date()

    issued, due = date_for(issued_label), date_for('Dátum splatnosti')
    require(due >= issued and gross > 0 and net + tax == gross
            and sum(row.net for row in lines) == net and any(row.line_type == 'goods' for row in lines))
    return PurchaseInvoice(number, issued, due, net, tax, gross, tuple(lines))
