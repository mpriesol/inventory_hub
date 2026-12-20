"""Husky SK Helios purchase invoices with two printed discount columns."""
import re
from decimal import Decimal, ROUND_HALF_EVEN, ROUND_HALF_UP

from inventory_hub.services.product_identity import barcode_keys

from .purchase_pdf import PurchaseLine, amount, cents, domestic_invoice, layout_lines, one, read_pdf, require

ERROR = 'Unsupported or inconsistent Husky SK invoice'
MONEY = r'\d+(?: \d{3})*,\d\d'
ITEM = re.compile(r'(\d+) (CAM|WAN|TEX|SLU) ([A-Za-z0-9._/-]+) (.+)')
PRICE = re.compile(rf'(\d+,00)( ks)? ({MONEY}) ({MONEY}) (\d+) 0 ({MONEY}) ({MONEY}) 23 ({MONEY})')
TOTAL = re.compile(rf'(\d+,00) ({MONEY}) ({MONEY}) ({MONEY})')


def _line(sequence, article, extra, prices):
    require(article and int(article[1]) == sequence and prices)
    _, group, sku, title = article.groups()
    count, unit, list_price, before, rate, discounted, net, gross = prices.groups()
    qty, price, before, rate, printed, net, gross = map(amount, (count, list_price, before, rate, discounted, net, gross))
    factor = 1 - rate / 100
    # Helios can round a half-cent in the unit column differently from the line.
    raw = price * factor
    require(qty > 0 and qty * price == before and 0 <= rate < 100 and cents(before * factor) == net
            and printed in (cents(raw), raw.quantize(Decimal('.01'), rounding=ROUND_HALF_EVEN))
            and cents(net * Decimal('1.23')) == gross)
    facts = {'printed_unit_net': str(printed), 'group': group}
    ean, kind = '', 'freight'
    if group == 'SLU':
        require((sku, title) in (('OST-0001', 'Dopravné kurier'), ('OST-0003', 'UPS Kurier NK'))
                and qty == 1 and (extra is None or re.fullmatch(r'\d{1,5}', extra)))
        facts['service_code'], sku = sku, ''
    else:
        identity = re.fullmatch(r'(\d{13})(?: (.+))?', extra or '')
        require(identity and barcode_keys([identity[1]]) and unit and net > 0)
        ean, kind = identity[1], 'goods'
        if identity[2]:
            title += ' ' + identity[2]
    cost = (net / qty).quantize(Decimal('.0001'), rounding=ROUND_HALF_UP)
    return PurchaseLine(sequence, sku, title, qty, cost, Decimal(23), net, gross, ean,
                        line_type=kind, unit='ks' if unit else None, unit_price_before_discount=price,
                        discount_percent=rate, source_facts=facts)


def parse_pages(pages):
    first = '\n'.join(layout_lines(pages[0]))
    number = one(r'Poradové č\. faktúry: (310\d{6})$', first)
    require('Dodávateľ : HUSKY SK, s.r.o.' in first and re.search(r'IČ DPH : *SK2020449453\b', first))
    rows, summary = [], None
    for index, page in enumerate(pages, 1):
        lines = layout_lines(page)
        require(lines[0] == 'F A K T Ú R A' and lines[-1] == f'Faktúra : {number} Strana: {index} / {len(pages)}')
        if index > 1:
            require(one(r'Variabilný symbol : (\d+)$', '\n'.join(lines)) == number)
        starts = [i for i, line in enumerate(lines) if line.startswith('riadok Označenie Popis dodávky ')]
        if not starts:
            require(index > 1 and index == len(pages) and summary and not any(PRICE.fullmatch(line) for line in lines))
            continue
        require(not summary and len(starts) == 1 and lines[starts[0]+1].startswith('č. Množstvo MJ '))
        table = lines[starts[0]+2:-1]
        require(re.fullmatch(r'Dodací list \d+', table[0]))
        i = 1
        while i < len(table):
            if totals := TOTAL.fullmatch(table[i]):
                summary = tuple(map(amount, totals.groups()))
                require(not any(PRICE.fullmatch(line) or ITEM.fullmatch(line) for line in table[i+1:]))
                break
            if table[i].startswith(('Spracované systémom Helios ', 'Zpracováno systémem Helios ')):
                require(i == len(table)-1 and index < len(pages))
                break
            article = ITEM.fullmatch(table[i])
            i += 1
            require(i < len(table))
            extra = None
            if not PRICE.fullmatch(table[i]):
                extra = table[i]
                i += 1
            require(i < len(table))
            rows.append(_line(len(rows) + 1, article, extra, PRICE.fullmatch(table[i])))
            i += 1
    text = '\n'.join(line for page in pages for line in layout_lines(page))
    net, tax, gross = map(amount, one(rf'^Základná sadzba 23 ({MONEY}) ({MONEY}) ({MONEY})$', text))
    require(summary == (sum(r.qty for r in rows), sum(r.qty * r.unit_price_before_discount for r in rows), net, gross)
            and gross == sum(r.gross for r in rows) == amount(one(rf'Celkom k úhrade EUR ({MONEY})$', text)))
    return domestic_invoice(number, first, 'Dátum vyhotovenia dokladu', net, tax, gross, rows)


def parse_invoice_pdf(content):
    return read_pdf(content, parse_pages, ERROR)
