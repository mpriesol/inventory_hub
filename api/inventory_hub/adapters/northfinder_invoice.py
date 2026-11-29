"""Northfinder Money S5 invoices with original financial and net receipt lines."""
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import io
import re

from pypdf import PdfReader

from inventory_hub.adapters.northfinder_invoice_details import parse_document_details
from inventory_hub.adapters.sk_profi_bike_invoice import Invoice, InvoiceLine, InvoiceParseError


_CENT = Decimal('0.01')
_INTEGER = r'(?:[0-9]{1,3}(?: [0-9]{3})+|[0-9]+)'
_AMOUNT = rf'-? *{_INTEGER},[0-9]{{2}}'
_PRICE = rf'-? *{_INTEGER},[0-9]{{2,4}}'
_PERCENT = r'[0-9]{1,3}(?:,[0-9]{1,2})?'
_NUMBER = re.compile(r'^ *(FAKTÚRA VYSTAVENÁ č\.(?: - INVOICE no\.:)?|DOBROPIS č\.) +([0-9]{1,30}) *$', re.M)
_HEADER = re.compile(
    r'^ *Kód +(?:Popis produktu|Označenie dodávky) +Množstvo +MJ +(?:Jedn\. cena|Cena) +Zľava +'
    r'Cena po zľave +Sadzba +Základ +Celkom s DPH *$', re.M)
_EN_HEADER = re.compile(r'^ *Code +Product description +Quantity +CU +Price +Discou +Final Price +VAT Rat +Total NET +Total with VAT *$')
_TABLE_TOTAL = re.compile(r'^ *Celkom(?: / Total)?:.*$', re.M)
_PRINT_FOOTER = re.compile(r'^ *(?:Vytlačil\(a\):[^\n]*?)?Process by +Money S5(?: +Vystavil:[^\n]*)? *$', re.M)
_PAGE_NUMBER = re.compile(r'^ *(?:Vytlačil\(a\):[^\n]*? +)?([0-9]+)/([0-9]+)(?: +Vystavil:[^\n]*)? *$', re.M)
_TOTAL = re.compile(rf'^ *CELKOM(?: / TOTAL)? +({_AMOUNT}) +({_AMOUNT}) +({_AMOUNT})(?: +[^\n]*)?$', re.M)
_EUR_TOTAL = re.compile(rf'Celková čiastka(?: / Total amount)? +({_AMOUNT}) +EUR *(?:\n|$)')
_ROW = re.compile(
    rf'^ *(?P<code>[A-Za-z0-9-]{{1,100}}) {{2,}}(?P<title>\S.*?) {{2,}}'
    rf'(?P<quantity>-? *{_INTEGER}(?:,[0-9]{{1,3}})?) +(?:(?P<unit>ks|pcs|pr) +)?'
    rf'(?P<price>{_PRICE}) +(?P<discount>{_PERCENT}) *% +(?P<final>{_PRICE}) +'
    rf'(?P<vat>{_PERCENT}) *% +(?P<net>{_AMOUNT}) +(?P<gross>{_AMOUNT}) +EUR *$')
_GOODS_CODE = re.compile(r'[0-9]+-[0-9]+-[0-9]+')
_ROW_START = re.compile(rf'^ *(?:{_GOODS_CODE.pattern}|ART[0-9]+) +\S', re.M)
_SHIPPING = 'ART00784'
_DISCOUNT = 'ART00930'


@dataclass(frozen=True, kw_only=True)
class NorthfinderLine(InvoiceLine):
    unit: str | None
    unit_price_before_discount: Decimal
    discount_percent: Decimal
    line_type: str
    source_facts: dict = field(default_factory=dict)


@dataclass(frozen=True, kw_only=True)
class NorthfinderInvoice(Invoice):
    document_type: str
    source_facts: dict

    @property
    def referenced_invoice_numbers(self):
        return tuple(self.source_facts.get('referenced_invoice_numbers', ()))

    @property
    def receiving_lines(self):
        if self.document_type == 'credit_note':
            return ()
        return tuple(line for line in self.lines if line.line_type == 'goods')

    def fingerprint(self):
        # Bind the full printed invoice and its physical receiving projection.
        return hashlib.sha256(super().fingerprint().encode('ascii') + self.csv_bytes()).hexdigest()


def _decimal(value):
    return Decimal(value.replace(' ', '').replace(',', '.'))


def _money(value):
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _date(header, label):
    values = re.findall(rf'{label}: *(\d{{2}}\.\d{{2}}\.\d{{4}})(?![0-9])', header)
    if len(values) != 1:
        raise InvoiceParseError('Northfinder: chýba jednoznačný dátum faktúry.')
    try:
        return datetime.strptime(values[0], '%d.%m.%Y').date()
    except ValueError:
        raise InvoiceParseError('Northfinder: neplatný dátum faktúry.') from None


def _row(match, number, *, credit):
    code, title = match['code'], ' '.join(match['title'].split())
    qty, price, discount, final, vat, printed_net, gross = (
        _decimal(match[name]) for name in ('quantity', 'price', 'discount', 'final', 'vat', 'net', 'gross'))
    if (not 0 < abs(qty) < 10**9 or (qty < 0) != credit or max(abs(price), abs(final)) >= 10**8
            or max(abs(printed_net), abs(gross)) >= 10**12 or len(title) > 2000
            or not 0 <= discount <= 100 or not 0 <= vat <= 100):
        raise InvoiceParseError('Northfinder: neplatná hodnota položky.')
    net = printed_net
    extra_facts = {}
    if code == _DISCOUNT:
        kind = 'discount'
        valid = (not credit and title.casefold() in ('zľava', 'zľava - discount', 'discount')
                 and gross < 0 and final != 0 and printed_net != 0)
        # Some Money S5 documents print this deduction unsigned in the net
        # columns, but signed in the gross column, VAT recap and journal.
        if valid and printed_net > 0 and price > 0 and final > 0:
            net = -printed_net
            extra_facts['printed_line_total_without_vat'] = str(printed_net)
        else:
            valid = valid and price < 0 and final < 0 and printed_net < 0
    elif code == _SHIPPING:
        kind = 'shipping'
        valid = (title.casefold() in ('doprava', 'doprava - shipping', 'doprava - transport')
                 and not credit and 0 <= final <= price and net >= 0)
    else:
        kind = 'goods'
        valid = (_GOODS_CODE.fullmatch(code) and 0 <= abs(final) <= price
                 and ((final <= 0 and net <= 0) if credit else (final >= 0 and net >= 0)))
    if not valid:
        raise InvoiceParseError('Northfinder: neznámy druh položky alebo neplatná cena.')
    # Money S5 rounds either the unit price or the extended line amount first.
    # Keep the printed unit price for receipt and the printed total for finance.
    exact = abs(price) * (1 - discount / 100)
    direct = _money(abs(qty) * abs(final)) == abs(net) and _money(exact) == _money(abs(final))
    extended = _money(abs(qty) * exact) == abs(net) and _money(abs(net / qty)) == _money(abs(final))
    if not (direct or extended) or _money(net * (1 + vat / 100)) != gross:
        raise InvoiceParseError('Northfinder: nesúhlasí množstvo, cena po zľave alebo DPH riadka.')
    return NorthfinderLine(number, code, title, qty, final, vat, net, gross, unit=match['unit'],
                           unit_price_before_discount=price, discount_percent=discount,
                           line_type=kind, source_facts=extra_facts)


def _table_lines(rows, lines, credit):
    title_columns = None
    for row in rows:
        match = _ROW.fullmatch(row) if len(row) <= 4000 else None
        if match:
            lines.append(_row(match, len(lines) + 1, credit=credit))
            # Quantity is right aligned. The continuation starts in the title
            # column and must end before the quantity or any financial column.
            title_columns = (match.start('title'), match.start('quantity'))
            continue
        start = len(row) - len(row.lstrip())
        if (title_columns and title_columns[0] <= start < title_columns[1]
                and len(row.rstrip()) <= title_columns[1] and not re.search(r'[€%]|\bEUR\b', row)):
            title = f"{lines[-1].title} {' '.join(row.split())}"
            if len(title) <= 2000:
                lines[-1] = replace(lines[-1], title=title)
                continue
        raise InvoiceParseError('Northfinder: neúplný alebo neznámy riadok faktúry.')


_CREDIT_REFERENCE = re.compile(
    r'\bDobropis k (?:faktúre|fa)\.? *(?:č\.?)? *:? *([0-9]{1,30}(?: *, *[0-9]{1,30})*)\b', re.I)


def parse_invoice_pages(pages):
    if not 1 <= len(pages) <= 100:
        raise InvoiceParseError('Northfinder: podporované sú čitateľné PDF do 100 strán.')
    lines, summary_pages, number = [], [], None
    issued = due = document_type = document_label = None
    pages = [page.replace('\xa0', ' ').replace('\u202f', ' ').replace('−', '-') for page in pages]
    for page_no, page in enumerate(pages, 1):
        headers, numbers = list(_HEADER.finditer(page)), _NUMBER.findall(page)
        marker = _PAGE_NUMBER.findall(page)
        table_totals = list(_TABLE_TOTAL.finditer(page))
        if (len(numbers) != 1 or len(table_totals) > 1
                or marker != [(str(page_no), str(len(pages)))]
                or (number is not None and numbers[0] != (document_label, number))):
            raise InvoiceParseError('Northfinder: chýba strana, tabuľka alebo číslo dokladu nesúhlasí.')
        if summary_pages:
            if headers or table_totals:
                raise InvoiceParseError('Northfinder: tovarová tabuľka pokračuje za svojím súčtom.')
            summary_pages.append(page)
            continue
        endings = table_totals or list(_PRINT_FOOTER.finditer(page))
        if (len(headers) != 1 or len(endings) != 1 or endings[0].start() <= headers[0].end()
                or (page_no == len(pages) and not table_totals)):
            raise InvoiceParseError('Northfinder: neúplná tovarová tabuľka.')
        if page_no == 1:
            header = page[:headers[0].start()]
            if not re.search(r'^ *NORTHFINDER +a\.s\.', header, re.M) or not re.search(r'\b35933011\b', header):
                raise InvoiceParseError('PDF nie je rozpoznaná faktúra Northfinder.')
            document_label, number = numbers[0]
            document_type = 'credit_note' if document_label == 'DOBROPIS č.' else 'invoice'
            issued = _date(header, r'Dátum vystavenia(?: / Issuing)?')
            due = _date(header, r'Dátum splatnosti(?: / Maturity)?')
        body = page[headers[0].end():endings[0].start()].strip('\n')
        table = [row for row in body.splitlines() if row.strip()]
        if table and _EN_HEADER.fullmatch(table[0]):
            table.pop(0)
        if not table or len(lines) + len(table) > 10000:
            raise InvoiceParseError('Northfinder: tabuľka neobsahuje podporovaný počet riadkov.')
        _table_lines(table, lines, document_type == 'credit_note')
        if table_totals:
            summary_pages.append(page[table_totals[0].end():])
    summary = '\n'.join(summary_pages)
    if _ROW_START.search(summary):
        raise InvoiceParseError('Northfinder: tovarová položka je uvedená za súčtom tabuľky.')
    totals, euro_totals = _TOTAL.findall(summary), _EUR_TOTAL.findall(summary)
    if len(totals) != 1 or len(euro_totals) != 1:
        raise InvoiceParseError('Northfinder: chýba jednoznačný súhrn faktúry v EUR.')
    net, vat, gross = map(_decimal, totals[0])
    bases, line_taxes = defaultdict(Decimal), defaultdict(Decimal)
    for line in lines:
        bases[line.vat] += line.net
        line_taxes[line.vat] += line.gross - line.net
    # Money S5 can round VAT once per rate instead of summing printed line VAT.
    rate_vat = sum(_money(base * rate / 100) for rate, base in bases.items())
    line_vat = sum(line_taxes.values())
    signed_totals = gross <= net <= 0 if document_type == 'credit_note' else 0 <= net <= gross
    if (not signed_totals or abs(gross) >= 10**12 or net + vat != gross or sum(bases.values()) != net
            or vat not in (rate_vat, line_vat) or _decimal(euro_totals[0]) != gross):
        raise InvoiceParseError('Northfinder: súčty faktúry a DPH nesúhlasia s položkami.')
    facts = parse_document_details(pages)
    table_summary = facts.get('table_summary', {})
    if table_summary.get('printed_amounts'):
        # S5 excludes postage and document-wide discounts from the printed quantity.
        goods_quantity = sum(line.qty for line in lines if line.line_type == 'goods')
        if Decimal(table_summary['quantity']) != goods_quantity:
            raise InvoiceParseError('Northfinder: súčet množstiev nesúhlasí s tovarovými položkami.')
    breakdown = facts.get('vat_breakdown', [])
    if breakdown:
        seen_rates = set()
        printed_vat = Decimal(0)
        for tax_row in breakdown:
            rate, base, tax, total = (Decimal(tax_row[key]) for key in ('rate', 'net', 'vat', 'gross'))
            if (rate in seen_rates or base != bases.get(rate, 0) or base + tax != total
                    or tax not in (_money(base * rate / 100), line_taxes.get(rate, 0))):
                raise InvoiceParseError('Northfinder: rozpis DPH nezodpovedá položkám.')
            seen_rates.add(rate)
            printed_vat += tax
        if not bases.keys() <= seen_rates or printed_vat != vat:
            raise InvoiceParseError('Northfinder: neúplný rozpis DPH.')
    if document_type == 'credit_note':
        references = [ref.strip() for page in pages for group in _CREDIT_REFERENCE.findall(page)
                      for ref in group.split(',')]
        if references:
            facts['referenced_invoice_numbers'] = list(dict.fromkeys(references))
    invoice = NorthfinderInvoice(number, issued, due, net, vat, gross, tuple(lines),
                                 document_type=document_type, source_facts=facts)
    if document_type == 'invoice' and not invoice.receiving_lines:
        raise InvoiceParseError('Northfinder: faktúra nemá tovarové položky.')
    return invoice


def parse_invoice_pdf(content):
    if not content.startswith(b'%PDF-') or len(content) > 20 * 1024 * 1024:
        raise InvoiceParseError('Očakáva sa pôvodné textové PDF Northfinder do 20 MB.')
    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted or not 1 <= len(reader.pages) <= 100:
            raise ValueError()
        pages = [page.extract_text(extraction_mode='layout') for page in reader.pages]
    except Exception:
        raise InvoiceParseError('Northfinder: PDF nie je čitateľná textová faktúra.') from None
    return parse_invoice_pages(pages)
