"""Printed document facts shared by the Slovak and bilingual Money S5 layouts."""
import re
from datetime import datetime

from inventory_hub.adapters.sk_profi_bike_invoice import InvoiceParseError


_DATE = r'\d{2}\.\d{2}\.\d{4}'
_MONEY = r'-? *(?:\d{1,3}(?: \d{3})+|\d+),\d{2}'
_PARTY_IDS = (
    ('company_id', r'IČO(?: / Reg\.No\.)?'),
    ('tax_id', r'DIČ(?: / VAT ID)?'),
    ('vat_id', r'IČ DPH(?: / Reg\.No\.VAT)?'),
)
_VAT_ROW = re.compile(
    rf'^ *(?:nulová|znížená|základná)(?: / \w+)? +(\d+(?:,\d+)?)% +'
    rf'({_MONEY}) +({_MONEY}) +({_MONEY})(?= +\D| *$)', re.I | re.M,
)
_JOURNAL_ROW = re.compile(rf'^ *(\d+) +(.+?) {{2,}}({_DATE}) +(\d+) +(\d+) +({_MONEY}) *$')


def _clean(value):
    return ' '.join(value.split())


def _number(value):
    return value.replace(' ', '').replace(',', '.')


def _date(value):
    try:
        return datetime.strptime(value, '%d.%m.%Y').date().isoformat()
    except ValueError:
        raise InvoiceParseError('Northfinder: neplatný dátum na doklade.') from None


def _field(target, key, pattern, text, convert=_clean):
    match = re.search(pattern, text, re.M)
    if match and match[1].strip():
        target[key] = convert(match[1])


def _party_ids(party, text):
    for key, label in _PARTY_IDS:
        _field(party, key, rf'\b{label} *: *([A-Z0-9]+)', text)


def _header_facts(header):
    # Party blocks occupy a separate right-hand column even on rows where the
    # order or shipping method at the left is empty. Never consume that address
    # as a payment symbol or order number.
    rows = header.splitlines()
    delivery_label = re.search(r'^(.*?)(?:Adresa dodania|Dodacia adresa / Delivery address)', header, re.M)
    boundary = len(delivery_label[1]) if delivery_label else None
    left_rows = [row[:boundary] for row in rows]
    left = '\n'.join(left_rows)
    parties = {}
    supplier = {}
    _party_ids(supplier, left)
    issuer = re.search(r'^ *(NORTHFINDER +a\.s\.)', left, re.M)
    if issuer:
        supplier['name'] = _clean(issuer[1])
    if delivery_label and issuer:
        identity = re.search(r'^.*?\bIČO(?: / Reg\.No\.)? *:', left, re.M)
        if identity:
            split = identity[0].index('IČO')
            company_lines = left[issuer.end():].splitlines()
            address = []
            register = []
            for row in company_lines:
                # The two columns touch in some versions of the printout.
                parts = re.split(r'(?:Tel|Email)\.? *:', row, maxsplit=1)
                value = _clean(parts[0] if len(parts) > 1 else row[:split])
                if not value:
                    continue
                if value.startswith(('Customer service', 'Zákaznícke služby', 'Symboly')):
                    break
                if register or value.startswith('Spoločnosť je zapísaná'):
                    register.append(value)
                else:
                    address.append(value)
            if address:
                supplier['address_lines'] = address
            if register:
                supplier['registration_text'] = ' '.join(register)
    _field(supplier, 'phone', r'Tel\.? *: *([+0-9][0-9 ]*)', left)
    _field(supplier, 'email', r'Email\.? *: *(\S+)', left)
    _field(supplier, 'customer_service', r'(?:Customer service|Zákaznícke služby / Customer service): *([^\n]+)', left)
    if supplier:
        parties['supplier'] = supplier
    if boundary is not None:
        role = None
        for row, prefix in zip(rows, left_rows):
            cell = _clean(row[boundary:])
            if prefix.strip() == 'Symboly':
                role = 'recipient'
            if cell.startswith(('Adresa dodania', 'Dodacia adresa / Delivery address')):
                role = 'delivery'
            elif cell.startswith('Fakturačná adresa'):
                role = 'buyer'
            elif cell.startswith('Obchodná adresa'):
                role = 'business'
            elif role and cell:
                party = parties.setdefault(role, {})
                if re.match(r'^(?:IČO|DIČ|IČ DPH)\b', cell):
                    _party_ids(parties.setdefault('buyer', {}), cell)
                elif 'name' not in party:
                    party['name'] = cell
                else:
                    party.setdefault('address_lines', []).append(cell)

    facts = {'parties': parties} if parties else {}
    _field(facts, 'order_number', r'Objednávka(?: / Order:)? +([^\n]+)', left)
    _field(facts, 'delivery_method', r'Sp\. dopravy(?: / Transport:)? +([^\n]+)', left)
    _field(facts, 'delivery_date', rf'Dátum dodania(?: / Fulfilment)?: *({_DATE})', left, _date)
    payment = {}
    for key, label in (('constant_symbol', 'Konštantný'), ('variable_symbol', 'Variabilný'), ('specific_symbol', 'Špecifický')):
        _field(payment, key, rf'^ *{label}(?: symbol / [A-Za-z .]+?)? +(\d+)\b', left)
    _field(payment, 'method', r'Sp\. platby(?: / Payment:)? +([^\n]+)', left)
    _field(payment, 'iban', r'^ *([A-Z]{2}\d{2}[A-Z0-9]{11,30}) *$', left)
    _field(payment, 'bic', r'SWIFT: *([A-Z0-9]{8}(?:[A-Z0-9]{3})?)\b', left)
    if payment:
        facts['payment'] = payment
    return facts


def _accounting(text):
    heading = re.search(r'^ *Zaúčtovanie\b.*$', text, re.M)
    if not heading:
        return {}
    info = {}
    _field(info, 'date', rf'Dátum účt\. prípadu(?: / Date of acc\. Transaction)?: *({_DATE})', heading[0], _date)
    _field(info, 'symbol', r'Párovací symbol(?: / Matching symbol)?:+ *([^\n]*?) +Dátum', heading[0])
    segment = re.split(r'^ *(?:Poznámka|Sadzba DPH|Process by|Vytlačil\(a\):)', text[heading.end():], maxsplit=1, flags=re.M)[0]
    entries = []
    for row in segment.splitlines():
        match = _JOURNAL_ROW.fullmatch(row)
        if match:
            row_id, description, date, debit, credit, amount = match.groups()
            entries.append(dict(row_id=row_id, description=_clean(description), date=_date(date),
                                debit_account=debit, credit_account=credit, amount=_number(amount)))
        elif entries and row.strip():
            if not row.startswith(' '):
                raise InvoiceParseError('Northfinder: neúplný riadok zaúčtovania.')
            entries[-1]['description'] += ' ' + _clean(row)
    if entries:
        info['entries'] = entries
    return info


def parse_document_details(pages):
    """JSON-native printed values; a missing field is omitted, including unknown balances."""
    header = re.split(r'^ *Kód +', pages[0], maxsplit=1, flags=re.M)[0]
    facts = _header_facts(header)
    text = '\n'.join(pages)
    total = re.search(r'^ *Celkom(?: / Total)?: +(-? *\d+(?:,\d+)?)\b([^\n]*)$', text, re.M)
    if total:
        facts['table_summary'] = {'quantity': _number(total[1])}
        amounts = re.findall(rf'({_MONEY}) +EUR\b', total[2])
        if amounts:
            facts['table_summary']['printed_amounts'] = list(map(_number, amounts))
    accounting = _accounting(text)
    if accounting:
        facts['accounting'] = accounting
    breakdown = [dict(zip(('rate', 'net', 'vat', 'gross'), map(_number, row))) for row in _VAT_ROW.findall(text)]
    if breakdown:
        facts['vat_breakdown'] = breakdown
    _field(facts, 'document_discount_percent', rf'Zľava(?: v %| / Discount %:) +({_MONEY}) *$', text, _number)
    payment = facts.get('payment', {})
    for key, label in (('amount_prepaid', r'Uhradené zálohou(?: / Settled [A-Za-z ]*)?'),
                       ('amount_due', r'Zostáva uhradiť(?: / Remains to be settled:)?')):
        _field(payment, key, rf'{label} +({_MONEY}) +EUR *$', text, _number)
    if payment:
        facts['payment'] = payment
    _field(facts, 'notes', r'^ *Poznámka *\n([\s\S]*?)(?=^ *(?:Sadzba DPH|Vytlačil\(a\):|Process by)|\Z)', text)
    _field(facts, 'printed_by', r'Vytlačil\(a\): *([^\n]+?)(?: {2,}|$)', text)
    _field(facts, 'issued_by', r'Vystavil: *([^\n]+?)(?: {2,}|$)', text)
    if re.search(r'^ *Doklad slúži zároveň ako dodací list\b', text, re.M):
        facts['also_delivery_note'] = True
    return facts
