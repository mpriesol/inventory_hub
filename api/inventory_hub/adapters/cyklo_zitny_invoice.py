"""Cyklo Žitný POHODA, VAT-exempt EUR delivery. Never use the CZK recap."""
import re
from decimal import Decimal

from .purchase_pdf import PurchaseLine, amount, layout_lines, one, read_pdf, require, validated

ERROR = 'Unsupported or inconsistent Cyklo Žitný invoice'
MONEY = r'\d+,\d\d'
ROW = re.compile(rf'(.+) (\d+)( ks)? ({MONEY}) ({MONEY}) 0% 0,00 ({MONEY})')
HEADING = 'Označení dodávky Množství J.cena Sleva Cena %DPH DPH Celkem'


def _line(sequence, match, continuation):
    name, count, unit, price, net, gross = match.groups()
    title = ' '.join([name, *continuation])
    item = re.fullmatch(r'([A-Za-z0-9._/-]+):(.+)', title)
    qty, price, net = map(amount, (count, price, net))
    require(qty > 0 and qty * price == net == amount(gross))
    if item:
        require(unit and price > 0 and item[2].strip())
        return PurchaseLine(sequence, item[1], item[2].strip(), qty, price, Decimal(0), net, net, unit='ks')
    require(title == 'DPD kurýr - platba online kartou' and not unit and qty == 1)
    return PurchaseLine(sequence, '', title, qty, price, Decimal(0), net, net, line_type='freight')


def parse_pages(pages):
    first = '\n'.join(layout_lines(pages[0]))
    number = one(r'^CYKLO ŽITNÝ, s\.r\.o\. FAKTURA - DAŇOVÝ DOKLAD č\. (\d{2}FV\d+)$', first)
    require(re.search(r'\bDIČ: CZ27930009\b', first) and one(r'Variabilní symbol: (\d+)\b', first) == number.replace('FV', ''))
    require(len(pages) in (1, 2) and first.count(HEADING) == 1)
    if len(pages) == 2:
        second = layout_lines(pages[1])
        require(second[0] == HEADING and second[-1].endswith('Strana 2 dokladu ' + number)
                and not any(ROW.fullmatch(s) for s in second))
    text = '\n'.join('\n'.join(layout_lines(page)) for page in pages)
    require('Dodání zboží je osvobozeno od DPH dle § 64 zákona o DPH.' in text)
    total = amount(one(rf'^CELKEM K ÚHRADĚ Částky jsou uvedeny v EUR ({MONEY})$', text))
    subtotal = one(rf'^Součet položek ({MONEY}) 0,00 ({MONEY})$', first)
    require(all(amount(value) == total for value in subtotal))
    table = first.split(HEADING)[1].split('Součet položek')[0].strip().splitlines()
    require(table[0] == 'Fakturujeme Vám zboží dle Vaší objednávky:')
    rows, current, more = [], None, []
    for line in table[1:]:
        match = ROW.fullmatch(line)
        if match:
            if current:
                rows.append(_line(len(rows) + 1, current, more))
            current, more = match, []
        else:
            require(current and '%' not in line and ':' not in line and not re.search(r'\d+,\d\d ', line))
            more.append(line)
    require(current)
    rows.append(_line(len(rows) + 1, current, more))
    return validated(number, first, total, rows)


def parse_invoice_pdf(content):
    return read_pdf(content, parse_pages, ERROR)
