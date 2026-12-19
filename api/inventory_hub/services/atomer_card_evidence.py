"""Read-only checks shared by administrator-confirmed imports of existing xTrek SKUs."""
import hashlib
from collections import Counter

from sqlalchemy import text

from inventory_hub.services import atomer_source_state
from inventory_hub.services.identifiers import ProductIdentifierService
from inventory_hub.services.product_identity import RemoteIdentity, barcode_keys, load_identity_index


async def complete_export(db):
    source = (await db.execute(text("""
        SELECT content,source_sha256,imported_at FROM atomer_availability_admin_sources WHERE id=1 AND complete FOR SHARE
    """))).first()
    if source and hashlib.sha256(source.content).hexdigest() == source.source_sha256:
        return source
    return None


class Evidence:
    def __init__(self, content):
        self.admin = atomer_source_state.parse_admin(content)
        self.ids, self.owners, self.codes = Counter(), Counter(), Counter()
        self.parents = set()
        for code, item in self.admin.items():
            self.ids.update(item.get('internal_ids', [item.get('internal_id')]))
            self.owners.update(barcode_keys(item.get('all_eans', [item.get('ean')])))
            self.codes[code.casefold()] += 1
            if item.get('parent'):
                self.parents.add(item['parent'].casefold())

    def unique(self, code):
        item = self.admin.get(code)
        return bool(item and self.codes[code.casefold()] == 1 and not item.get('conflict')
                    and item.get('has_catalog_code') and item.get('internal_id') and not item.get('internal_ids')
                    and self.ids[item['internal_id']] == 1 and code not in self.admin.quarantined_identifiers)

    def leaf(self, code, ean):
        if not self.unique(code) or code.casefold() in self.parents:
            return False
        item = self.admin[code]
        return bool(item['ean'] == ean and barcode_keys([ean]) and self.owners[ProductIdentifierService.gtin_key(ean)] == 1
                    and not (set(ProductIdentifierService.gtin_equivalents(ean)) & self.admin.quarantined_identifiers)
                    and code not in self.admin.quarantined_parents and item['parent'] not in self.admin.quarantined_parents
                    and 0 < len(item['name']) <= 500)


async def unclaimed(db, pairs):
    """Call under the Hub identity write lock on apply, before creating any card."""
    identities = [RemoteIdentity(0, sku, barcodes=(ean,)) for sku, ean in pairs]
    index = await load_identity_index(db, 0, identities, local=True)
    if any(index.resolve(identity).status != 'unresolved' for identity in identities):
        return False
    values = {v for _, ean in pairs for v in ProductIdentifierService.gtin_equivalents(ean)}
    values.update(code.casefold() for code, _ in pairs)
    return not await db.scalar(text("""
        SELECT EXISTS(SELECT 1 FROM product_identifiers WHERE lower(value)=ANY(CAST(:values AS text[])))
            OR EXISTS(SELECT 1 FROM product_sku_identities WHERE source_code_fold=ANY(CAST(:values AS text[])))
            OR EXISTS(SELECT 1 FROM product_editor_overrides
                      WHERE data->'variant'->'eans' ?| CAST(:values AS text[]))
            OR EXISTS(SELECT 1 FROM shop_products WHERE lower(external_code)=ANY(CAST(:values AS text[])))
            OR EXISTS(SELECT 1 FROM products WHERE lower(sku)=ANY(CAST(:values AS text[])))
    """), {'values': sorted(values)})
