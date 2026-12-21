"""Read-only identity resolution shared by shop pulls, orders, catalog and receiving.

New BIKETREK and xTrek products share canonical codes. Existing explicit shop
mappings may use different codes and take precedence, then an exact SKU or registered old SKU,
then validated EAN/UPC (including equivalent GTIN representations).
Conflicting evidence is reported. Only an audited one-hop canonical redirect
can project a retired owner onto an existing current card; history stays raw.
"""
from __future__ import annotations

from collections import defaultdict
from copy import copy
from dataclasses import dataclass, field

from sqlalchemy import select, func, text, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from inventory_hub.db_models import IdentifierType, Product, ProductIdentifier
from inventory_hub.db_models_ext import ShopProduct
from inventory_hub.services.identifiers import ProductIdentifierService
from inventory_hub.services import sale_units
from inventory_hub.services.canonical_products import aliases_for


# Shared with catalog_import.register_created; callers hold it for mapping writes.
IDENTITY_WRITE_LOCK = 643128702193
VERIFIED_BARCODE_TYPES = (IdentifierType.ean, IdentifierType.upc)


def verified_barcodes(values) -> tuple[str, ...]:
    """Preserve exact strings/leading zeros; never promote an unverified barcode."""
    result = []
    for raw in values or ():
        for value, kind in ProductIdentifierService.split_compound_ean(str(raw or "")):
            if value.isascii() and value.strip("0") and kind in VERIFIED_BARCODE_TYPES and value not in result:
                result.append(value)
    return tuple(result)


def barcode_keys(values) -> set[str]:
    """Comparison keys only; source and persisted barcode strings stay intact."""
    return {ProductIdentifierService.gtin_key(value) for value in verified_barcodes(values)}


@dataclass(frozen=True)
class RemoteIdentity:
    shop_id: int
    code: str = ""
    is_variant: bool | None = None
    external_id: str | None = None
    parent_code: str | None = None
    barcodes: tuple[str, ...] = ()
    # Local receiving/catalog evidence; not an alternative product identity.
    supplier_id: int | None = None
    supplier_sku: str = ""
    expected_product_id: int | None = None
    external_product_id: str | None = None


@dataclass
class IdentityResolution:
    status: str
    product_id: int | None = None
    matched_by: str | None = None
    candidate_product_ids: list[int] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    mapping_id: int | None = None


def possible_base_code(sku: str) -> str | None:
    """A missing shop prefix is a collision signal only. Never resolve a card from it."""
    prefix, separator, code = sku.partition("-")
    if separator and 2 <= len(prefix) <= 6 and prefix.isascii() and prefix.isalpha() and code:
        return code.casefold()
    return None


async def flag_prefix_collisions(db, families, index, *, selected=None, canonical_skus=None):
    """Hold only proposed allocations. An independently resolved SKU or GTIN still wins."""
    proposed = defaultdict(list)
    for family in families:
        for identity, _ in family["leaves"]:
            if selected is not None and identity.code not in selected:
                continue
            if index.resolve(identity).status == "unresolved":
                sku = (canonical_skus or {}).get(identity.code, identity.code)
                proposed[sku.casefold()].append(family)
    for code, candidates in (await prefix_collisions(db, proposed)).items():
        for family in proposed[code]:
            family["reasons"].add("possible_sku_prefix_duplicate")
            family.setdefault("prefix_candidates", set()).update(candidates)


async def prefix_collisions(db, proposed):
    """Compare proposed SKU keys in both directions, including within the current batch."""
    if not proposed:
        return {}
    held = defaultdict(set)
    owners = defaultdict(set)
    for pid, code in await db.execute(text("""
        SELECT id, sku FROM products
        UNION ALL SELECT product_id, value FROM product_identifiers WHERE identifier_type='internal_sku'
        UNION ALL SELECT product_id, external_code FROM shop_products WHERE external_code IS NOT NULL
    """)):
        if code:
            owners[code.casefold()].add(pid)
    for code in owners.keys() | set(proposed):
        base = possible_base_code(code)
        if not base or (base not in owners and base not in proposed):
            continue
        for target, alternate in ((code, base), (base, code)):
            if target in proposed:
                held[target].update(owners.get(alternate, ()))
    return held


def mapping_code(mapping: ShopProduct) -> str:
    return str((mapping.external_code) or "").strip()


class IdentityIndex:
    def __init__(self, shop_id: int, products=(), mappings=(), identifiers=(), *, shared_product_ids=(), canonical_aliases=None):
        self.shop_id = shop_id
        self.canonical_aliases = dict(canonical_aliases or {})
        owner = lambda pid: self.canonical_aliases.get(pid, pid)
        self.shared_product_ids = set(shared_product_ids)
        self.original_products = {row.id: row for row in products}
        self.products = {pid: row for pid, row in self.original_products.items() if pid not in self.canonical_aliases}
        self.by_sku = defaultdict(set)
        self.exact_sku = defaultdict(set)
        for row in self.original_products.values():
            self.by_sku[row.sku.casefold()].add(owner(row.id))
            self.exact_sku[row.sku].add(owner(row.id))
        self.by_code = defaultdict(list)
        self.by_external_id = defaultdict(list)
        self.by_product = defaultdict(list)
        self.by_barcode = defaultdict(set)
        self.product_barcodes = defaultdict(set)
        self.by_supplier_sku = defaultdict(set)
        self.by_internal_sku = defaultdict(set)
        self.exact_internal_sku = defaultdict(set)
        for mapping in mappings:
            if getattr(mapping, 'shared_stock', False):
                self.shared_product_ids.add(mapping.product_id)
            self.add_mapping(mapping)
        for identifier in identifiers:
            product_id = owner(identifier.product_id)
            if identifier.identifier_type == IdentifierType.internal_sku:
                self.by_internal_sku[identifier.value.casefold()].add(product_id)
                self.exact_internal_sku[identifier.value].add(product_id)
            if identifier.identifier_type == IdentifierType.supplier_sku:
                self.by_supplier_sku[(identifier.supplier_id, identifier.value)].add(product_id)
            if (identifier.identifier_type in VERIFIED_BARCODE_TYPES
                    and verified_barcodes((identifier.value,))):
                self.by_barcode[identifier.value].add(product_id)
                self.product_barcodes[product_id].add(identifier.value)

    def add_mapping(self, mapping: ShopProduct) -> None:
        """Index a committed-to-the-current-transaction mapping after a family succeeds."""
        if mapping.shop_id != self.shop_id or getattr(mapping, 'retired_at', None) is not None:
            return
        self.by_product[mapping.product_id].append(mapping)
        code = mapping_code(mapping)
        if code:
            self.by_code[code.casefold()].append(mapping)
        if mapping.native_id and mapping.native_id != "None":
            self.by_external_id[(bool(mapping.is_variant), str(mapping.native_id))].append(mapping)

    def without_mappings(self, mapping_ids: set[int]) -> "IdentityIndex":
        """Review a replacement while retaining every other identity conflict.

        The caller must separately verify deletion and lock/revalidate the exact
        excluded mapping before changing it. This method never writes data.
        """
        result = copy(self)
        for field in ("by_code", "by_external_id", "by_product"):
            setattr(result, field, defaultdict(list, {key: [row for row in rows if row.id not in mapping_ids]
                for key, rows in getattr(self, field).items()}))
        return result

    def resolve(self, identity: RemoteIdentity) -> IdentityResolution:
        if identity.shop_id != self.shop_id:
            raise ValueError("Identity belongs to another shop")
        if identity.expected_product_id in self.canonical_aliases:
            return IdentityResolution('conflict', reasons=['product_retired'],
                candidate_product_ids=sorted({identity.expected_product_id,
                    self.canonical_aliases[identity.expected_product_id]}))
        code = identity.code.strip()
        codes = self.by_code.get(code.casefold(), []) if code else []
        remote_ids = self.by_external_id.get((identity.is_variant, identity.external_id), []) \
            if identity.external_id and identity.is_variant is not None else []
        mappings = {row.id: row for row in [*codes, *remote_ids]}
        barcodes = set(verified_barcodes(identity.barcodes))
        barcode_ids = set().union(*(self.by_barcode.get(value, set()) for raw in barcodes
                                   for value in ProductIdentifierService.gtin_equivalents(raw)))
        incoming_barcode_keys = barcode_keys(barcodes)
        if len(mappings) == 1:
            sale_mapping = next(iter(mappings.values()))
            try:
                sale_proof = sale_units.mapping_fields(sale_mapping)
            except sale_units.SaleUnitError:
                sale_proof = {}
            if sale_proof and (not barcodes or incoming_barcode_keys <= barcode_keys(
                    getattr(sale_mapping, "sale_barcodes", None))):
                # Confirmed sale GTINs belong to this sales representation;
                # canonical-card GTIN lookup is a different unit namespace.
                barcode_ids = set()
        mapped_ids = {row.product_id for row in mappings.values()}
        sku_ids = self.by_sku.get(code.casefold(), set()) if code else set()
        exact_sku_ids = (self.exact_sku.get(code, set()) | {pid for pid in sku_ids
            if getattr(self.products.get(pid), 'sku', None) == code}) if code else set()
        alias_ids = self.by_internal_sku.get(code.casefold(), set()) if code else set()
        exact_alias_ids = self.exact_internal_sku.get(code, set()) if code else set()
        supplier_ids = self.by_supplier_sku.get((identity.supplier_id, identity.supplier_sku.strip()), set()) \
            if identity.supplier_id and identity.supplier_sku.strip() else set()
        expected_ids = {identity.expected_product_id} if identity.expected_product_id is not None else set()
        candidates = sorted(mapped_ids | barcode_ids | sku_ids | alias_ids | supplier_ids | expected_ids)

        def conflict(reason):
            return IdentityResolution("conflict", candidate_product_ids=candidates, reasons=[reason])

        if expected_ids and identity.expected_product_id not in self.products:
            return conflict("assigned_product_missing")
        if mapped_ids.intersection(self.canonical_aliases):
            return conflict('product_retired')
        if len(supplier_ids) > 1:
            return conflict("supplier_identifier_conflict")
        evidence = [ids for ids in (mapped_ids, barcode_ids, sku_ids, alias_ids, supplier_ids, expected_ids) if ids]
        if (supplier_ids or expected_ids) and len(set().union(*evidence)) > 1:
            return conflict("assigned_product_changed" if expected_ids else "supplier_identifier_conflict")
        # SQLAlchemy applies the active=True default at INSERT, so an
        # unpersisted Product can have None here. Only explicit False is an
        # inactive fact; do not turn absent/default metadata into a conflict.
        if any(getattr(self.products.get(product_id), "is_active", None) is False for product_id in candidates):
            return conflict("inactive_product")
        if len(mappings) > 1:
            return conflict("ambiguous_shop_mapping")
        if len(barcode_ids) > 1:
            return conflict("identifier_conflict")
        if len(sku_ids | alias_ids) > 1 or alias_ids != exact_alias_ids:
            return conflict("unmapped_sku_collision")
        if mappings:
            mapping = next(iter(mappings.values()))
            if (identity.is_variant is not None and identity.is_variant != mapping.is_variant
                    or code and mapping_code(mapping) != code
                    or identity.external_id and mapping.native_id not in (None, "", "None", identity.external_id)
                    or identity.parent_code and mapping.parent_code not in (None, "", identity.parent_code)
                    or identity.external_product_id and mapping.external_product_id not in (None, "", identity.external_product_id)):
                return conflict("mapping_identity_changed")
            if (sku_ids | alias_ids) and (sku_ids | alias_ids) != {mapping.product_id}:
                return conflict("mapping_identifier_conflict")
            try:
                sale_proof = sale_units.mapping_fields(mapping)
            except sale_units.SaleUnitError:
                return conflict("sale_factor_invalid")
            # A verified sale pack has its own GTIN, distinct from the base
            # piece's identifiers. Only an explicit reviewed mapping supplies
            # that relation; barcode-only discovery remains unchanged.
            if sale_proof:
                product = self.products.get(mapping.product_id)
                if (getattr(product, "item_type", "stock") != "stock"
                        or getattr(product, "stock_unit", "pcs") != "pcs"):
                    return conflict("shared_stock_sale_piece_card_required")
                stored_barcodes = set(verified_barcodes(getattr(mapping, "sale_barcodes", None)))
                if barcodes and (not stored_barcodes or not incoming_barcode_keys <= barcode_keys(stored_barcodes)):
                    return conflict("mapping_identifier_conflict")
            else:
                if barcode_ids and barcode_ids != {mapping.product_id}:
                    return conflict("mapping_identifier_conflict")
                stored_barcodes = self.product_barcodes.get(mapping.product_id, set())
            if barcodes and stored_barcodes and not incoming_barcode_keys.intersection(barcode_keys(stored_barcodes)):
                return conflict("mapping_identifier_conflict")
            return IdentityResolution("mapped", mapping.product_id, "shop_mapping", [mapping.product_id],
                                      mapping_id=mapping.id)
        if self.shop_id and self.shared_product_ids.intersection(candidates):
            # A piece card may carry legacy package SKU/GTIN evidence. A new
            # shop representation needs its own explicit factor, even factor1.
            return conflict('shared_stock_sale_requires_group_workflow')
        if sku_ids or alias_ids:
            if exact_sku_ids != sku_ids:
                return conflict("unmapped_sku_collision")
            product_id = next(iter(exact_sku_ids or exact_alias_ids))
            if barcode_ids and barcode_ids != {product_id}:
                return conflict("identifier_conflict")
            stored_barcodes = self.product_barcodes.get(product_id, set())
            if barcodes and stored_barcodes and not incoming_barcode_keys.intersection(barcode_keys(stored_barcodes)):
                return conflict("identifier_conflict")
            if self.by_product.get(product_id):
                return conflict("local_mapping_conflict")
            return IdentityResolution("identified", product_id, "shared_sku" if sku_ids else "internal_sku", [product_id])
        if barcode_ids:
            product_id = next(iter(barcode_ids))
            if self.by_product.get(product_id):
                return conflict("local_mapping_conflict")
            return IdentityResolution("identified", product_id, "validated_barcode", [product_id])
        local_ids = supplier_ids or expected_ids
        if local_ids:
            product_id = next(iter(local_ids))
            stored_barcodes = self.product_barcodes.get(product_id, set())
            if barcodes and stored_barcodes and not incoming_barcode_keys.intersection(barcode_keys(stored_barcodes)):
                return conflict("identifier_conflict")
            return IdentityResolution("identified", product_id,
                "supplier_sku" if supplier_ids else "assigned_product", [product_id])
        return IdentityResolution("unresolved")


async def load_identity_index(
    db: AsyncSession, shop_id: int, identities: list[RemoteIdentity], *, local: bool = False,
) -> IdentityIndex:
    """Batch reads only: no network, mappings, products or identifiers are written.

    local=True omits shop mappings for receiving/catalog evidence while reusing
    the exact same SKU/barcode conflict rules.
    """
    if any(identity.shop_id != shop_id for identity in identities):
        raise ValueError("All identities must belong to the requested shop")
    mappings = [] if local else list((await db.execute(select(ShopProduct).where(ShopProduct.shop_id == shop_id))).scalars())
    codes = sorted({identity.code.strip().lower() for identity in identities if identity.code.strip()})
    values = sorted({value for identity in identities for raw in verified_barcodes(identity.barcodes)
                     for value in ProductIdentifierService.gtin_equivalents(raw)})
    identifiers = []
    products = {}
    for start in range(0, len(values), 500):
        rows = await db.execute(select(ProductIdentifier).where(
            ProductIdentifier.identifier_type.in_(VERIFIED_BARCODE_TYPES),
            ProductIdentifier.value.in_(values[start:start + 500]),
        ))
        identifiers.extend(rows.scalars())
    supplier_codes = sorted({(identity.supplier_id, identity.supplier_sku.strip()) for identity in identities
                             if identity.supplier_id and identity.supplier_sku.strip()})
    for start in range(0, len(supplier_codes), 500):
        rows = await db.execute(select(ProductIdentifier).where(
            ProductIdentifier.identifier_type == IdentifierType.supplier_sku,
            tuple_(ProductIdentifier.supplier_id, ProductIdentifier.value).in_(supplier_codes[start:start + 500]),
        ))
        identifiers.extend(rows.scalars())
    for start in range(0, len(codes), 500):
        rows = await db.execute(select(ProductIdentifier).where(
            ProductIdentifier.identifier_type == IdentifierType.internal_sku,
            func.lower(ProductIdentifier.value).in_(codes[start:start + 500]),
        ))
        identifiers.extend(rows.scalars())
        rows = await db.execute(select(Product).where(func.lower(Product.sku).in_(codes[start:start + 500])))
        products.update((row.id, row) for row in rows.scalars())
    assigned_ids = {identity.expected_product_id for identity in identities if identity.expected_product_id is not None}
    missing_ids = sorted(({row.product_id for row in mappings} | {row.product_id for row in identifiers} | assigned_ids) - products.keys())
    for start in range(0, len(missing_ids), 500):
        rows = await db.execute(select(Product).where(Product.id.in_(missing_ids[start:start + 500])))
        products.update((row.id, row) for row in rows.scalars())
    aliases = await aliases_for(db, products.keys())
    related_ids = sorted((set(aliases) | set(aliases.values())) - products.keys())
    for start in range(0, len(related_ids), 500):
        products.update((row.id, row) for row in await db.scalars(select(Product).where(
            Product.id.in_(related_ids[start:start + 500]))))
    # Include SKU-only candidates before loading stored barcodes: an unowned
    # incoming EAN must still conflict with that product's different known EAN.
    product_ids = sorted(products)
    shared_product_ids = set()
    for start in range(0, len(product_ids), 500):
        rows = await db.execute(select(ProductIdentifier).where(
            ProductIdentifier.identifier_type.in_(VERIFIED_BARCODE_TYPES),
            ProductIdentifier.product_id.in_(product_ids[start:start + 500]),
        ))
        identifiers.extend(rows.scalars())
        if not local:
            rows = await db.execute(select(ShopProduct.product_id).where(
                ShopProduct.product_id.in_(product_ids[start:start + 500]), ShopProduct.shared_stock.is_(True)))
            shared_product_ids.update(rows.scalars())
    return IdentityIndex(shop_id, products.values(), mappings, identifiers,
        shared_product_ids=shared_product_ids, canonical_aliases=aliases)
