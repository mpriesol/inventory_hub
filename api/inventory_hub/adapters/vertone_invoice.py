"""Vertone EUR invoices. Verify the embedded ISDOC against the printed original."""
import re
from dataclasses import dataclass, replace
from decimal import Decimal

from io import BytesIO

from pypdf import PdfReader

from inventory_hub.services.product_identity import barcode_keys

from .invoice_isdoc import field, fields, read_invoice
from .purchase_pdf import PurchaseInvoice, PurchaseLine, amount, one, read_pdf, validated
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


@dataclass(frozen=True)
class VerifiedInvoice(PurchaseInvoice):
    source_facts: dict


def _require(ok):
    if not ok:
        raise InvoiceParseError(ERROR)


def with_isdoc(pdf, content):
    root = read_invoice(content)
    for path, expected in {
        'DocumentType': '1', 'AccountingSupplierParty/Party/PartyIdentification/ID': '09568719',
        'ID': pdf.number, 'IssueDate': pdf.issue_date.isoformat(), 'ForeignCurrencyCode': 'EUR',
        'PaymentMeans/Payment/Details/PaymentDueDate': pdf.due_date.isoformat(),
        'PaymentMeans/Payment/Details/VariableSymbol': pdf.number,
    }.items():
        _require(field(root, path) == expected)
    for name in ('TaxExclusiveAmountCurr', 'TaxInclusiveAmountCurr', 'PayableAmountCurr'):
        _require(Decimal(field(root, 'LegalMonetaryTotal/' + name)) == pdf.net)
    for name in ('PaidDepositsAmountCurr', 'PayableRoundingAmountCurr'):
        _require(Decimal(field(root, 'LegalMonetaryTotal/' + name)) == 0)
    # UnitPrice is denominated in CZK. Use only the EUR totals (Curr) and
    # the independently checked EUR price from the printed PDF.
    rows, extras = [], []
    for line in fields(root, 'InvoiceLines/InvoiceLine'):
        qty = Decimal(field(line, 'InvoicedQuantity'))
        net = Decimal(field(line, 'LineExtensionAmountCurr'))
        _require(qty > 0 and qty.is_finite() and net.is_finite()
                 and Decimal(field(line, 'LineExtensionAmountTaxInclusiveCurr')) == net
                 and Decimal(field(line, 'LineExtensionTaxAmount')) == 0)
        title = ' '.join(field(line, 'Item/Description').split())
        code = field(line, 'Item/SellersItemIdentification/ID', optional=True, allow_empty=True)
        gtin = field(line, 'Item/CatalogueItemIdentification/ID', optional=True, allow_empty=True)
        # Only known zero-value extras absent from the printed table are
        # retained as ISDOC evidence. They never add a receivable line.
        sticker = title.casefold().startswith('samolepka ') and not gtin
        chalk = title == '.Maglajz' and not code and gtin and barcode_keys([gtin])
        if (net == 0 and (sticker or chalk)
                and (len(rows) >= len(pdf.lines) or pdf.lines[len(rows)].title != title)):
            extra = dict(description=title, quantity=str(qty), code=code)
            if gtin:
                extra['ean'] = gtin
            extras.append(extra)
            continue
        _require(len(rows) < len(pdf.lines))
        row = pdf.lines[len(rows)]
        _require((title, qty, net) == (row.title, row.qty, row.net))
        if row.line_type == 'goods':
            _require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ._/-]{0,99}', code)
                     and re.fullmatch(r'[0-9]{8}|[0-9]{12,14}', gtin) and barcode_keys([gtin]))
            row = replace(row, sku=code, ean=gtin)
        rows.append(row)
    _require(len(rows) == len(pdf.lines))
    return VerifiedInvoice(pdf.number, pdf.issue_date, pdf.due_date, pdf.net, pdf.vat, pdf.gross, tuple(rows),
                           {'vertone_isdoc': True, 'unprinted_free_items': extras})


def parse_invoice_pdf(content):
    invoice = read_pdf(content, parse_pages, ERROR)
    try:
        attachments = PdfReader(BytesIO(content)).attachments
        docs = [data for name, values in attachments.items() if name.lower().endswith('.isdoc') for data in values]
        if not docs:
            return invoice
        _require(len(docs) == 1)
        return with_isdoc(invoice, docs[0])
    except Exception as exc:
        raise InvoiceParseError(ERROR) from exc
