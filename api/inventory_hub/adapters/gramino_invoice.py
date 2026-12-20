"""Gramino ABRA Flexi invoices, EUR only. The CZK exchange rate is not a product price."""
import re
from decimal import Decimal

from .purchase_pdf import PurchaseLine, amount, cents, layout_lines, one, read_pdf, require, validated

HEADING = 'Označení dodávky Množství MJ Cena za MJ Sazba DPH Základ [€] DPH [€] Celkem [€]'
MONEY = r'\d+(?: \d{3})*,\d{2}'
VALUES = re.compile(rf'(?:(.+) )?(\d+,00)( KS)? (\d+,\d{{2,4}}) 0,00 ({MONEY}) 0,00 ({MONEY})')
LIST_PRICE = re.compile(rf'Před slevou: ({MONEY}) ({MONEY}) 0,00 ({MONEY})')
SHIPPING = {'DPD Pickup – výdejní místo', 'Doprava zdarma (preferovaný způsob připište do poznámky)'}


def _items(table, discount):
    items = []
    i = 0
    while i < len(table):
        match = VALUES.fullmatch(table[i])
        if match:
            name = match[1]
        else:
            name = table[i]
            i += 1
            require(i < len(table) and not re.search(r'\d+,\d{2}|Před slevou:|Celkem:', name))
            match = VALUES.fullmatch(table[i])
            require(match and not match[1])
        i += 1
        qty, price, net, gross = map(amount, (match[2], match[4], match[5], match[6]))
        require(name and qty > 0 and cents(qty * price) == net == gross)
        if match[3]:
            require(price > 0 and net > 0 and name not in SHIPPING and i < len(table)
                    and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,95}', table[i]))
            sku = table[i]
            i += 1
        else:
            require(name in SHIPPING and qty == 1 and price == 0)
            sku = ''
        before = None
        if discount is not None:
            require(i < len(table))
            original = LIST_PRICE.fullmatch(table[i])
            require(original)
            before, base, full = map(amount, original.groups())
            require(qty * before == base == full and before * (1 - discount / 100) == price)
            i += 1
        items.append(PurchaseLine(len(items) + 1, sku, name, qty, price, Decimal(0), net, gross,
                                  line_type='goods' if sku else 'freight', unit='ks' if sku else None,
                                  unit_price_before_discount=before, discount_percent=discount))
    return items


def parse_pages(pages):
    sheets = [layout_lines(p) for p in pages]
    require(sheets and all(len(p) >= 3 for p in sheets))
    first = '\n'.join(sheets[0])
    number = one(r'^Faktura - daňový doklad (VF1-\d{4,8}/\d{4})$', first)
    require(re.search(r'^Gramino s\.r\.o\.(?: |$)', first, re.M)
            and re.search(r'^IČO: 05769884, DIČ: CZ05769884\b', first, re.M))
    body = []
    for index, page in enumerate(sheets, 1):
        require(page[0] == f'Faktura - daňový doklad {number}'
                and page[-1] == f'Vytištěno systémem ABRA Flexi. Stránka {index}')
        if HEADING in page:
            start = page.index(HEADING)
            require(page.count(HEADING) == 1 and page[start + 1] == 'Označení'
                    and (index == 1 or start == 1)
                    and not any(VALUES.fullmatch(line) for line in page[:start]))
            body.extend(page[start + 2:-1])
        else:
            require(index > 1 and index == len(sheets) and body and body[-1].startswith('Celkem:'))
            body.extend(page[1:-1])

    # Require the full recap, including the printed EUR amount. No payment is inferred.
    text = '\n'.join(body)
    base, gross = one(rf'^Celkem: ({MONEY}) 0,00 ({MONEY})$', text)
    total = amount(gross)
    split = body.index(f'Celkem: {base} 0,00 {gross}')
    summary = body[split + 1:]
    require(amount(base) == total and len(summary) in (4, 6)
            and re.fullmatch(rf'Kurz \d+,\d{{4}} CZK za 1 € Celkem k úhradě {re.escape(gross)}', summary[-4])
            and summary[-3:] == ['Zálohy 0,00', f'Zbývá uhradit [€] {gross}', 'Razítko a podpis'])
    discount = None
    if len(summary) == 6:
        discount = amount(one(r'^Sleva dokladu \[%\]: (\d{1,2},\d{2})$', summary[1]))
        require(0 < discount < 100)
    items = _items(body[:split], discount)
    if discount is not None:
        before = amount(one(rf'^Celkem před slevou: ({MONEY})$', summary[0]))
        require(sum(x.unit_price_before_discount * x.qty for x in items) == before)
    return validated(number, first, total, items, issued_label='Vystaveno')


def parse_invoice_pdf(content):
    return read_pdf(content, parse_pages, 'Unsupported or inconsistent Gramino invoice')
