"""Adventure Menu ABRA Flexi EUR invoices. Prices and piece counts come from the PDF."""
import re
from dataclasses import replace
from decimal import Decimal

from inventory_hub.services.product_identity import barcode_keys

from .invoice_isdoc import extract_pdf, field, fields, read_invoice
from .purchase_pdf import PurchaseLine, amount, layout_lines, one, read_pdf, require, validated
from .sk_profi_bike_invoice import InvoiceParseError


ERROR = 'Unsupported or inconsistent Adventure Menu invoice'
HEADER = 'Označení dodávky Množství MJ Cena za MJ Sazba DPH Základ [€] DPH [€] Celkem [€]'
PACKING = 'Označení Počet balení Balení'
ROUNDING = 'Zaokrouhleno 0,00 0,00 0,00 0,00'
MONEY = r'\d+(?: \d{3})*,\d{2}'
ROW = re.compile(rf'(?:(.+?) )?(\d+,00) (?:(ks/pcs|KS) )?({MONEY}) 0,00 ({MONEY}) 0,00 ({MONEY})')
CODE = re.compile(r'([A-Z0-9]+(?:/CZ)?)(?: (\d+,00) (CT|box)(?: (\d+))?)?')
STANDS = {'M016': 'Dřevěný stojan CZ', 'M026': 'Dvojitý dřevěný stojan CZ'}


def _line(index, match, code):
    title, count, unit, price, net, gross = match.groups()
    sku, packs, packing, lot = code.groups()
    count, price, net = amount(count), amount(price), amount(net)
    require(title and count > 0 and count * price == net == amount(gross))
    facts = {}
    if packs:
        require(amount(packs) > 0)
        facts.update(package_count=str(amount(packs)), package_unit=packing)
        if lot:
            facts['lot'] = lot
    if sku in ('DOPRAVA', 'PLATBA'):
        require(not unit and not packs and count == 1)
        require(title.startswith('GLS - Balíky') if sku == 'DOPRAVA' else title == 'Faktura')
        kind = 'freight' if sku == 'DOPRAVA' else 'fee'
    elif sku in STANDS:
        require(unit and not net and title == STANDS[sku])
        kind = 'sample'
    else:
        require(unit and price > 0 and re.fullmatch(r'\d+(?:/CZ)?', sku))
        kind = 'goods'
    return PurchaseLine(index, sku, title, count, price, Decimal(0), net, net,
                        line_type=kind, unit=unit, source_facts=facts)


def parse_pages(pages):
    require(pages)
    first = '\n'.join(layout_lines(pages[0]))
    number = one(r'^Faktura B2B EU (FE\d{6,7})$', first)
    require('Adventure Menu s.r.o.' in first and re.search(r'\bDIČ: CZ01632523\b', first))
    rows = []
    for index, page in enumerate(pages, 1):
        lines = layout_lines(page)
        require(lines and lines[0] == f'Faktura B2B EU {number}' and lines.count(HEADER) == 1)
        require(lines.pop() == f'Vytištěno systémem ABRA Flexi. Stránka {index}')
        if lines[-1] == 'Vytiskl: API':
            lines.pop()
        start = lines.index(HEADER) + 1
        require(lines[start] in (PACKING, PACKING + ' Expirace Šarže'))
        body = lines[start + 1:]
        if index == len(pages):
            require(body.count(ROUNDING) == 1)
            end = body.index(ROUNDING)
            recap = '\n'.join(body[end + 1:])
            body = body[:end]
        cursor = 0
        while cursor < len(body):
            text = body[cursor]
            cursor += 1
            if not ROW.fullmatch(text) and cursor < len(body):
                text += ' ' + body[cursor]
                cursor += 1
            match = ROW.fullmatch(text)
            code = CODE.fullmatch(body[cursor]) if cursor < len(body) else None
            require(match and code)
            rows.append(_line(len(rows) + 1, match, code))
            cursor += 1
    net, gross = one(rf'^Celkem: ({MONEY}) 0,00 ({MONEY})$', recap)
    total = amount(gross)
    require(amount(net) == total == amount(one(rf'Celkem k úhradě ({MONEY})$', recap)))
    require(one(rf'^Zálohy ({MONEY})$', recap) == '0,00')
    require(amount(one(rf'Zbývá uhradit \[€\] ({MONEY})$', recap)) == total)
    return validated(number, first, total, rows, issued_label='Vystaveno')


def _with_catalogue_facts(invoice, xml):
    root = read_invoice(xml)
    require(field(root, 'DocumentType') == '1' and field(root, 'ID') == invoice.number)
    require(field(root, 'AccountingSupplierParty/Party/PartyIdentification/ID') == '01632523')
    require(field(root, 'IssueDate') == invoice.issue_date.isoformat())
    require(field(root, 'PaymentMeans/Payment/Details/PaymentDueDate') == invoice.due_date.isoformat())
    require(field(root, 'ForeignCurrencyCode') == 'EUR' and field(root, 'LocalCurrencyCode') == 'CZK')
    for key in ('TaxExclusiveAmountCurr', 'TaxInclusiveAmountCurr', 'PayableAmountCurr'):
        require(Decimal(field(root, 'LegalMonetaryTotal/' + key)) == invoice.gross)
    items = fields(root, 'InvoiceLines/InvoiceLine')
    require(len(items) == len(invoice.lines) + 1)
    rows = []
    for index, item in enumerate(items):
        # ABRA's UnitPrice and unsuffixed line amounts are CZK, including local rounding.
        net = Decimal(field(item, 'LineExtensionAmountCurr'))
        require(net == Decimal(field(item, 'LineExtensionAmountTaxInclusiveCurr')))
        require(Decimal(field(item, 'LineExtensionTaxAmount')) == 0)
        title = ' '.join(field(item, 'Item/Description').split())
        code = field(item, 'Item/SellersItemIdentification/ID', allow_empty=True)
        if index == len(invoice.lines):
            require(title == 'Zaokrouhleno' and not code and net == 0 and not fields(item, 'InvoicedQuantity'))
            break
        row = invoice.lines[index]
        require(code == row.sku and title == row.title and net == row.net)
        require(Decimal(field(item, 'InvoicedQuantity')) == row.qty)
        ean = field(item, 'Item/CatalogueItemIdentification/ID', optional=True, allow_empty=True)
        if ean:
            require(re.fullmatch(r'[0-9]{13}', ean) and barcode_keys([ean]))
            # The catalogue ID can denote a different pack from the consumer GTIN.
            # Keep it out of identity resolution and the piece-level receiving CSV.
            row = replace(row, source_facts={**row.source_facts, 'isdoc_catalogue_id': ean})
        rows.append(row)
    return replace(invoice, lines=tuple(rows))


def parse_invoice_pdf(content):
    invoice = read_pdf(content, parse_pages, ERROR)
    try:
        xml = extract_pdf(content, 'Adventure Menu', optional=True)
        return invoice if xml is None else _with_catalogue_facts(invoice, xml)
    except Exception as exc:
        raise InvoiceParseError(ERROR) from exc
