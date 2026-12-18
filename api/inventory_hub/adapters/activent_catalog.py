"""Activent partner XML. A validated GTIN is a feed key, never a generated Hub SKU."""
from collections import Counter
from decimal import Decimal
import hashlib
import re

from lxml import etree

from inventory_hub.adapters.pl_feed_convert import _get_text
from inventory_hub.catalog_types import CatalogParameter, CatalogPrices, CatalogProduct
from inventory_hub.services.feed_mapping_source import MAX_RECORDS, xml_fields
from inventory_hub.services.product_identity import barcode_keys
from inventory_hub.supplier_prefix import canonical_supplier_sku, get_supplier_prefix


class Entries(list):
    def __init__(self):
        super().__init__()
        self.excluded = Counter()


def _rows(path):
    tree = etree.parse(str(path), etree.XMLParser(resolve_entities=False, no_network=True,
                                                  load_dtd=False, remove_comments=True))
    root = tree.getroot()
    if tree.docinfo.doctype or root.tag != "feed" or not 0 < len(root) <= MAX_RECORDS:
        raise ValueError("Invalid Activent feed")
    keys, rows = Counter(), []
    for entry in root:
        tags = {child.tag for child in entry}
        if (entry.tag != "entry" or len(tags) != len(entry) or any(len(child) for child in entry)
                or not {"Produkt", "u_brand", "extra_EAN_EAN", "extra_EAN_Varianta", "availability"} <= tags):
            raise ValueError("Unexpected Activent entry structure")
        code = _get_text(entry, "extra_EAN_EAN")
        key = next(iter(barcode_keys([code])), None) if re.fullmatch(r"[0-9]{8}|[0-9]{12,14}", code) else None
        if key:
            keys[key] += 1
        rows.append((entry, code, key))
    for entry, code, key in rows:
        reason = None
        if not code:
            reason = "missing"
        elif not key:
            reason = "invalid"
        elif keys[key] != 1:
            # Duplicated EANs can carry inconsistent prices. Do not choose a row.
            reason = "duplicate"
        elif not _get_text(entry, "Produkt") or not _get_text(entry, "u_brand"):
            reason = "incomplete"
        raw = _get_text(entry, "availability")
        yield entry, code, raw, reason


def read_stock(path):
    for _, code, raw, reason in _rows(path):
        error = None
        if reason:
            error = ("supplier_availability_duplicate_identity" if reason == "duplicate"
                     else "supplier_availability_invalid_identity")
        elif raw and not re.fullmatch(r"[0-9]{1,9}", raw):
            error = "supplier_availability_invalid_quantity"
        yield code, raw, error


def parse_catalog(path, supplier, cfg, feed_key="products"):
    prefix = get_supplier_prefix(cfg)
    result = Entries()
    for entry, code, raw, reason in _rows(path):
        if reason:
            result.excluded[reason] += 1
            continue
        model = _get_text(entry, "Produkt")
        variant = _get_text(entry, "extra_EAN_Varianta")
        brand = _get_text(entry, "u_brand")
        if brand.casefold() in ("3fvision", "3f-vision"):
            brand = "3F Vision"
        title = _get_text(entry, "Popis").replace("<varianta>", "").strip() or model
        axes = []
        if variant and variant != "-":
            axes.append(CatalogParameter(name="Variant", value=variant))
            title = f"{title} · {variant}"
        # No explicit parent ID or MPN. Keep the original variant without
        # inventing groups, sizes or colors from its punctuation.
        stock = Decimal(raw) if re.fullmatch(r"[0-9]{1,9}", raw) else None
        xml = etree.tostring(entry, encoding="unicode", with_tail=False)
        product = CatalogProduct(
            supplier=supplier, feed_key=feed_key, code=code, eans=[code],
            shop_code=canonical_supplier_sku(prefix, code), name=title, brand=brand,
            category=_get_text(entry, "category") or None, variant_attributes=axes,
            parameters=[CatalogParameter(name="Produkt", value=model)],
            supplier_available=stock > 0 if stock is not None else None,
            supplier_stock=stock, supplier_stock_raw=raw or None,
            # Keep both price lists and availability7d in raw XML only.
            prices=CatalogPrices(currency="EUR"),
            warnings=["missing_retail_price"] + (["supplier_stock_unverified"] if stock is None else []),
            source_hash=hashlib.sha256(xml.encode()).hexdigest(),
        )
        result.append((product, {"xml": xml, "fields": xml_fields(entry)}))
    if not result:
        raise ValueError("Activent feed contains no unambiguous items")
    return result
