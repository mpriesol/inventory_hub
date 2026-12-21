"""Read-only inventory preparation from the same local sources as supplier readiness."""
import asyncio
from collections import Counter, defaultdict
from dataclasses import dataclass
import re

from sqlalchemy import select, text

from inventory_hub import config_io
from inventory_hub.adapters.sk_profi_bike_invoice import skp_service_kind
from inventory_hub.db_models import Shop
from inventory_hub.services import atomer_source_state, supplier_shop_coverage as shops
from inventory_hub.services.atomer_card_evidence import Evidence, complete_export
from inventory_hub.services.identifiers import ProductIdentifierService
from inventory_hub.services.product_identity import possible_base_code, verified_barcodes
from inventory_hub.services.product_links import folded
from inventory_hub.services.sku_policy import brand_key
from inventory_hub.services.supplier_readiness import Breakdown, connections

gtin = ProductIdentifierService.gtin_key
NOT_GOODS = re.compile(r'\b(?:postovne|doprava|dopravne|sluzba|poukaz|poukazka|zlavovy kupon|'
                       r'darcekovy kupon|dobierka|nepouzivat|nepouzivajte|do not use|shipping)\b')


def goods(name):
    return bool(name and name.strip() and len(name) <= 500 and not NOT_GOODS.search(folded(name)))


def normalized(name, brand):
    label = re.sub(r'[^\w]+', ' ', folded(name or '')).strip()
    prefix = re.sub(r'[^\w]+', ' ', folded(brand or '')).strip()
    return label.removeprefix(prefix + ' ').strip()


def configurations():
    codes = [p.parent.name for p in (config_io.DATA_ROOT / 'suppliers').glob('*/config.json')
             if re.fullmatch(r'[A-Za-z0-9_-]{1,50}', p.parent.name)]
    return {k: v for k, v in connections(codes).items() if v.is_active and not v.config_error}


@dataclass(frozen=True)
class Leaf:
    shop: str
    sku: str
    name: str
    ean: str
    brand: str
    supplier: str
    native: str
    parent: str
    valid: bool
    product_id: str = ''


def _physical(snapshot, shop, registry, proof):
    if not snapshot:
        return
    refs = atomer_source_state._admin_refs(proof.admin) if shop == 'xtrek' and proof else {}
    for identity, manufacturer, labels, conflict, name in snapshot[2]:
        sku, parent = identity.code, identity.parent_code or ''
        brand = registry.brand(manufacturer)
        owners = {registry.names.get(brand_key(s)) for s in labels}
        if brand in registry.owners:
            # Unknown shop labels can be resolved by a reviewed rule. A known
            # competing supplier still blocks automatic identity creation.
            if brand in registry.preferred:
                owners.discard(None)
            owners.add(registry.owners[brand])
        values = verified_barcodes(identity.barcodes)
        ean = values[0] if len(values) == 1 else ''
        native = identity.external_id
        valid = (not conflict and len(owners) < 2 and None not in owners
                 and (not any(identity.barcodes) or len(values) == 1 and
                      all(gtin(x) == gtin(ean) for x in identity.barcodes)))
        if shop == 'xtrek':
            valid = valid and proof is not None and proof.leaf(sku, ean)
            if valid:
                row = proof.admin[sku]
                native = row['internal_id']
                parent = refs.get(parent, parent)
                raw = row['parent'] or ''
                owner = proof.admin.get(parent, {})
                valid = (parent is not None and row['name'] == name and refs.get(raw, raw) == parent
                         and registry.brand(row['brand'] or owner.get('brand')) == brand
                         and (not parent or (proof.unique(parent) and not owner['parent']
                              and registry.brand(owner['brand']) == brand)))
        yield Leaf(shop, sku, name, ean, brand, next(iter(owners), '') or '', str(native or ''), parent,
                   bool(valid and native and brand and len(brand) <= 100 and goods(name)
                        and 0 < len(sku) <= 100 and sku.strip() == sku and sku.isprintable()
                        and ';' not in sku), str(identity.external_product_id or ''))


async def shop_evidence(db, registry):
    stores = dict((await db.execute(select(Shop.code, Shop.id).where(Shop.code.in_(('xtrek','biketrek'))))).all())
    shop_id = stores.get('biketrek')
    bike = await asyncio.to_thread(shops._biketrek, shop_id, strict=True) if shop_id else None
    new = await asyncio.to_thread(shops._xtrek_upgates, stores.get('xtrek'), strict=True)
    source = await complete_export(db)
    proof = await asyncio.to_thread(Evidence, source.content) if source else None
    trek = await shops._xtrek(db)
    by_key, by_sku, unmarked = defaultdict(list), defaultdict(set), defaultdict(list)
    # A previous shop association, even a retired one, is evidence against a new owner.
    claimed = set()
    for sid, parent, native in await db.execute(text("""
            SELECT shop_id, external_product_id, external_variant_id FROM shop_products
    """)):
        if native or parent:
            claimed.add((sid, bool(native), str(native or parent)))
    for shop, snapshot, sid in (('xtrek', trek, None), ('xtrek_upgates', new, stores.get('xtrek')),
                                ('biketrek', bike, shop_id)):
        for row in _physical(snapshot, shop, registry, proof):
            key = gtin(row.ean)
            by_sku[row.sku.casefold()].add(key)
            if row.parent:
                by_sku[row.parent.casefold()].add(None)
            if sid and (sid, bool(row.parent), row.native) in claimed:
                by_sku[row.sku.casefold()].add('claimed')
            if key:
                by_key[key].append(row)
            else:
                unmarked[row.sku.casefold()].append(row)
    return by_key, by_sku, unmarked


async def invoice_evidence(db):
    """Retain the actual invoice references, never derive a manufacturer code or GTIN from them."""
    matches, by_code = defaultdict(set), defaultdict(set)
    rows = await db.execute(text("""
        SELECT s.code, l.supplier_sku, l.ean, l.barcode_values, l.matched_product_id, l.product_name
        FROM uploaded_invoice_lines l JOIN uploaded_invoices u ON l.invoice_id=u.id
        JOIN suppliers s ON s.id=u.supplier_id
        WHERE u.direction='purchase' AND u.document_type='invoice' AND u.archived_at IS NULL
          AND u.is_parsed AND NOT u.is_service_invoice AND s.is_active AND l.quantity>0
    """))
    for s, code, ean, values, pid, name in rows:
        if not goods(name) or skp_service_kind(s, code, name):
            continue
        keys = {gtin(x) for x in verified_barcodes([ean, *(values or [])])}
        if len(keys) == 1:
            matches[s, next(iter(keys))].add((code, pid))
        if code:
            by_code[s, code].add((next(iter(keys)) if len(keys) == 1 else None, pid, name))
    return matches, by_code


class Index:
    def __init__(self):
        self.registry = Breakdown()
        self.owners = defaultdict(set)
        self.taken = set()
        self.names = set()
        self.card_skus = {}
        self.held = set()
        self.origins = defaultdict(set)
        self.existing = set()
        self.stats = defaultdict(Counter)

    def reserved(self, row, key):
        claims = self.origins.get(row.id, set()) | self.aliases.get((row.supplier_id, row.code), set())
        return row.id in self.held or bool(claims and (
            not gtin(row.ean) or len(claims) != 1 or claims != self.owners.get(key)))

    async def load(self, db):
        self.configs = await asyncio.to_thread(configurations)
        inactive = set(await db.scalars(text("SELECT code FROM suppliers WHERE NOT is_active")))
        for code in inactive:
            self.configs.pop(code, None)
        await self.registry.register(db, set(self.configs), self.configs.values())
        self.prefix = dict((await db.execute(text("SELECT name,code FROM sku_brands WHERE NOT archived AND kind='brand'"))).all())
        self.by_gtin, self.by_sku, self.unmarked = await shop_evidence(db, self.registry)
        self.invoices, self.by_invoice_code = await invoice_evidence(db)
        for row in await db.execute(text("""
                SELECT p.id,p.sku,p.brand,p.name,p.source_supplier_product_id, p.is_active,
                       p.item_type,p.stock_unit,o.data->'variant'->'eans' AS manual
                FROM products p LEFT JOIN product_editor_overrides o ON o.product_id=p.id
        """)):
            self.taken.add(row.sku.casefold())
            self.card_skus[row.sku] = row.id
            self.names.add((self.registry.brand(row.brand), normalized(row.name, row.brand)))
            if row.source_supplier_product_id:
                self.origins[row.source_supplier_product_id].add(row.id)
            if row.is_active and row.item_type == 'stock' and row.stock_unit == 'pcs':
                self.existing.add(row.id)
            for value in (row.manual if isinstance(row.manual, list) else []):
                if gtin(value):
                    self.owners[gtin(value)].add(row.id)
        self.aliases = defaultdict(set)
        for row in await db.execute(text("SELECT product_id,identifier_type,supplier_id,value FROM product_identifiers")):
            self.taken.add(row.value.casefold())
            if row.identifier_type in ('ean', 'upc') and gtin(row.value):
                self.owners[gtin(row.value)].add(row.product_id)
            if row.identifier_type == 'supplier_sku':
                self.aliases[row.supplier_id, row.value].add(row.product_id)
        self.taken.update(await db.scalars(text("""
            SELECT lower(external_code) FROM shop_products WHERE external_code IS NOT NULL
            UNION SELECT source_code_fold FROM product_sku_identities
        """)))
        self.bases = {base for value in self.taken | self.by_sku.keys() if (base := possible_base_code(value))}
        self.occupied = set()
        self.linked = set()
        for pid, sid, oid, active in await db.execute(text("""
            SELECT l.product_id,p.supplier_id,p.id,l.is_active FROM product_supply_sources l
            JOIN supplier_products p ON p.id=l.supplier_product_id
        """)):
            self.occupied.add((pid, sid))
            (self.linked if active else self.held).add(oid)

    def shop(self, key):
        leaves = self.by_gtin[key]
        if (not all(x.valid for x in leaves) or len({x.shop for x in leaves}) != len(leaves)
                or len({x.brand for x in leaves}) != 1 or len({x.sku for x in leaves}) != 1
                or len({x.supplier for x in leaves if x.supplier}) > 1
                or self.by_sku[leaves[0].sku.casefold()] != {key}):
            return None
        return max(leaves, key=lambda x: (bool(x.supplier), x.shop != 'xtrek'))

    def free(self, key, sku, name, brand):
        # A shop may have added its prefix to a SKU already used by the
        # other shop. This is a reason to hold the proposal, never a match.
        base = possible_base_code(sku)
        if sku.casefold() in self.bases or base and (base in self.taken or base in self.by_sku):
            return False
        return (not self.owners.get(key) and sku.casefold() not in self.taken
                and (brand, normalized(name, brand)) not in self.names
                and self.by_sku.get(sku.casefold(), {key}) == {key})
