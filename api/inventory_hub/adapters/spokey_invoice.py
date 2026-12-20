"""Spokey I6 EUR originals. Preserve the printed subtotal separately from cash rounding."""
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from .purchase_pdf import PurchaseInvoice, PurchaseLine, amount, layout_lines, one, read_pdf, require


HEADER = 'Kód Názov produktu PočetCena/jed. Zľava% Základ Celkom'
ROW = re.compile(r'([KS]\d{5,7}|Recycling fee) (.+?)(?: |(?<=[^\W\d_]))'
                 r'([1-9]\d*) (\d+\.\d{2}) (\d{1,2}) (\d+\.\d{2}) (\d+\.\d{2})')
TOTAL = r'(\d+(?: \d{3})*\.\d{2})'


@dataclass(frozen=True)
class Document(PurchaseInvoice):
    source_facts: dict


def _lines(rows):
    items = []
    pending = False
    for row in rows:
        if row.startswith('Recycling fee - '):
            require(pending and re.search(r'\(\d+\.\d{2} EUR / PCE\)$', row))
            continue
        if row.startswith('Colná sadzba: '):
            require(pending)
            pending = False
            continue
        match = ROW.fullmatch(row)
        require(not pending and match)
        code, name = match[1], match[2]
        qty, price, discount, net, gross = map(amount, match.groups()[2:])
        require(price > 0 and qty * price == net == gross)
        fee = code == 'Recycling fee'
        if fee:
            require(name == code and qty == 1 and not discount)
        pending = not fee
        items.append(PurchaseLine(len(items)+1, '' if fee else code, name, qty, price, Decimal(0),
                                  net, gross, line_type='fee' if fee else 'goods', discount_percent=discount))
    require(not pending and any(item.line_type == 'goods' for item in items))
    return tuple(items)


def parse_pages(pages):
    sheets = [layout_lines(page) for page in pages]
    require(sheets and all(sheets))
    number = one(r'^FAKTÚRA číslo (\d{9})(?: \(1/\d+\))?$', sheets[0][0])
    rows = []
    details = None
    for position, sheet in enumerate(sheets, 1):
        suffix = f' ({position}/{len(sheets)})' if len(sheets) > 1 else ''
        require(sheet[0] == f'FAKTÚRA číslo {number}{suffix}' and sheet[-1].startswith('I6 (c) '))
        text = '\n'.join(sheet)
        require('Dodávateľ: IČO: 27860345 IČ DPH: CZ27860345' in sheet
                and re.search(r'^Sídlo: Spokey s\.r\.o\.,', text, re.M)
                and re.search(r'^Fakturovať: bez DPH\b', text, re.M))
        fields = (one(r'^Dátum vystavenia: (\d{2}\.\d{2}\.\d{4})\b', text),
                  one(r'^Splatnosť: (\d{2}\.\d{2}\.\d{4})\b', text),
                  one(r'^Spôsob platby: (Cash on deliv\.|Bank transfer)(?: |$)', text),
                  one(r'^Zoznam objednávok: (\d+)\b', text))
        require(details is None or fields == details)
        details = fields
        ends = [i for i, t in enumerate(sheet) if t.startswith('Celková hodnota faktúry')]
        require(len(ends) == int(position == len(sheets)))
        end = ends[0] if ends else len(sheet)-1
        if HEADER in sheet:
            start = sheet.index(HEADER)
            require(start < end and not any(ROW.fullmatch(t) for t in sheet[:start]))
            rows.extend(sheet[start+1:end])
        else:
            require(position > 1 and ends and not any(ROW.fullmatch(t) for t in sheet))
        require(not any(ROW.fullmatch(t) for t in sheet[end:]))
    issued, due = (datetime.strptime(v, '%d.%m.%Y').date() for v in details[:2])
    lines = _lines(rows)
    net = sum(item.net for item in lines)
    total = amount(one(r'^Celková hodnota faktúry v EUR: ' + TOTAL + '$', text))
    require(issued <= due and 'Zálohovo zaplatené: 0.00' in sheet
            and total == amount(one(r'^Celkom k úhrade: ' + TOTAL + '$', text)))
    if details[2] == 'Cash on deliv.':
        require(total % Decimal('0.05') == 0 and abs(total-net) <= Decimal('0.02'))
    else:
        require(total == net)
    return Document(number, issued, due, net, Decimal(0), total, lines,
                    dict(order_number=details[3], cash_rounding=str(total-net)))


def parse_invoice_pdf(content):
    return read_pdf(content, parse_pages, 'Invalid Spokey invoice')
