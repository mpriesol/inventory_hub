"""TotalOutdoor Helios Inuvio, EUR. Commodity codes are scoped to this supplier."""
import re
from decimal import Decimal, ROUND_HALF_UP

from .purchase_pdf import PurchaseLine, amount, one, read_pdf, validated
from .sk_profi_bike_invoice import InvoiceParseError

ERROR = 'Unsupported or inconsistent Total Outdoor invoice'
TITLE = 'D A Ň O V Ý D O K L A D FAKTURA '
HEADING = ['řádek Označení Popis dodávky Země původu Hmotnost',
           'č. Množství MJ Jednotková cena Celková cena Sleva % DPH % Celkem s DPH']
MONEY = r'\d+(?: \d{3})*,\d\d'
ITEM = re.compile(rf'(\d+) ([A-Za-z0-9][A-Za-z0-9._/-]*) (.+) ([A-Z]{{2}}) ({MONEY})')
SERVICE = re.compile(r'(\d+) (Dopravné(?:-shipping)? CZ|Doběrečné) 0,00')
PRICE = re.compile(rf'(.+?) (\d+,00)(?: (ks))? ({MONEY}) ({MONEY})(?: (\d+,\d\d))? 0 ({MONEY})')


def require(ok):
    if not ok:
        raise InvoiceParseError(ERROR)


def _body(pages, number):
    # The brand, quantity and price may be on the next page. A final page can
    # also contain only the grand total or the reverse-charge declaration.
    result = []
    for index, page in enumerate(pages, 1):
        raw = [line for line in page.splitlines() if line.strip()]
        lines = [' '.join(line.split()) for line in raw]
        require(len(lines) >= 6 and lines[0] == TITLE + number and
                re.match(r'^Dodavatel : TotalOutdoor s\.r\.o\b', lines[1]) and
                lines[-2].startswith('Zpracováno systémem Helios Inuvio ') and
                lines[-1].endswith(f'Faktura : {number} Strana: {index} / {len(pages)}'))
        if index == 1:
            require(lines.count(HEADING[0]) == 1)
            start = lines.index(HEADING[0])
        else:
            start = 3
        body = lines[start:-2]
        if body[:2] == HEADING:
            body = body[2:]
        else:
            require(index == len(pages) and index > 1 and body and
                    body[0].startswith(('Fakturace celkem ', 'Plnění je osvobozeno')))
        for original, line in zip(raw[-2-len(body):-2], body, strict=True):
            if line.startswith('Objednávka:'):
                continue
            if ITEM.fullmatch(line) and not SERVICE.fullmatch(line):
                # A blank code must not turn the first word of the description into a SKU.
                code = re.match(r' *[0-9]+ +([^ ]+) {2,}', original)
                require(code and code.start(1) < 16)
            result.append(line)
    return result


def _line(sequence, article, prices):
    item, service = ITEM.fullmatch(article), SERVICE.fullmatch(article)
    match = PRICE.fullmatch(prices)
    require((item or service) and match and int((service or item)[1]) == sequence)
    brand, qty, unit, price, before, discount, net = match.groups()
    if service:
        require(brand == 'Služby' and not discount)
        title = service[2].removesuffix(' CZ')
        sku, facts = '', {}
        line_type = 'fee' if title == 'Doběrečné' else 'freight'
    else:
        require(brand != 'Služby' and unit == 'ks' and len(item[2]) <= 100)
        sku, title, line_type = item[2], brand + ' | ' + item[3], 'goods'
        facts = {'brand': brand, 'country': item[4], 'printed_weight': item[5]}
    qty, price, before, net = map(amount, (qty, price, before, net))
    rate = amount(discount) if discount else Decimal(0)
    require(qty > 0 and qty * price == before and rate <= 100 and
            (before * (1 - rate / 100)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP) == net)
    cost = (net / qty).quantize(Decimal('.0001'), rounding=ROUND_HALF_UP)
    return PurchaseLine(sequence, sku, title, qty, cost, Decimal(0), net, net, unit=unit,
                        line_type=line_type, unit_price_before_discount=price,
                        discount_percent=rate if discount else None, source_facts=facts)


def parse_pages(pages):
    require(pages)
    first = '\n'.join(' '.join(line.split()) for line in pages[0].splitlines())
    number = one(r'Variabilní symbol : (\d{9})\b', first)
    require(re.search(r'\bDIČ: CZ26451875\b', first))
    body = _body(pages, number)
    require(len(body) >= 7 and body[-1] == 'VAT shall be payable by customer.'
            and body[-2].startswith('2006/112/ES ') and body[-3].startswith('Plnění je osvobozeno od DPH '))
    total = amount(one(rf'^Fakturace celkem EUR ({MONEY})$', body[-4]))
    units, before, net = map(amount, one(rf'^({MONEY}) ({MONEY}) ({MONEY})$', body[-5]))
    body = body[:-5]
    require(len(body) % 2 == 0)
    rows = [_line(i // 2 + 1, body[i], body[i + 1]) for i in range(0, len(body), 2)]
    require(total == net and sum(r.qty for r in rows) == units
            and sum(r.unit_price_before_discount * r.qty for r in rows) == before)
    return validated(number, first.replace('Datum vystavení daňového dokladu :', 'Datum vystavení:')
                     .replace('Datum splatnosti :', 'Datum splatnosti:'), total, rows)


def parse_invoice_pdf(content):
    return read_pdf(content, parse_pages, ERROR)
