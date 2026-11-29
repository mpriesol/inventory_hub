"""Comparable issuer identifiers for externally issued documents."""
import re
import unicodedata

from sqlalchemy import text


VAVRYS_ISSUER_KEYS = frozenset(('vavrysczsro', 'vavryssksro'))


def indexed_invoice_key(supplier, entry):
    if supplier == 'vavrys':
        return str(entry.get('number') or '')
    return str(entry.get('original_number') or entry.get('number') or entry.get('invoice_id') or '')


def issuer_key(value):
    plain = unicodedata.normalize("NFKD", value.casefold())
    return re.sub(r"[^a-z0-9]+", "", plain)


async def related_purchase_invoices(db, row, numbers):
    """Resolve printed credit references on read without applying a settlement."""
    if row['direction'] != 'purchase' or row['document_type'] != 'credit_note' or not numbers:
        return []
    found = (await db.execute(text("""
        SELECT invoice_number, COUNT(*) AS matches, MIN(id) AS invoice_id
        FROM uploaded_invoices
        WHERE direction='purchase' AND document_type='invoice' AND supplier_id=:supplier
          AND issuer_key IS NOT DISTINCT FROM CAST(:issuer AS text)
          AND invoice_number=ANY(CAST(:numbers AS text[]))
        GROUP BY invoice_number
    """), {'supplier': row['supplier_id'], 'issuer': row['issuer_key'], 'numbers': list(numbers)})).mappings()
    matches = {item['invoice_number']: item for item in found}
    result = []
    for number in dict.fromkeys(numbers):
        match = matches.get(number)
        if not match:
            status, invoice_id = 'missing', None
        elif match['matches'] == 1:
            status, invoice_id = 'matched', match['invoice_id']
        else:
            status, invoice_id = 'ambiguous', None
        result.append({'invoice_number': number, 'invoice_id': invoice_id, 'status': status})
    return result
