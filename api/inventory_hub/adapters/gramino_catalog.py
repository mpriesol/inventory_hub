"""Gramino's DexShell partner XML. Sale and purchase prices come from EUR sources."""
from collections import defaultdict
from decimal import Decimal
import hashlib
import re

from lxml import etree

from inventory_hub.adapters.paul_lange_catalog import http_url
from inventory_hub.adapters.pl_feed_convert import _get_text
from inventory_hub.catalog_types import CatalogParameter, CatalogPrices, CatalogProduct
from inventory_hub.services.feed_mapping_source import MAX_RECORDS, xml_fields
from inventory_hub.supplier_prefix import canonical_supplier_sku, get_supplier_prefix


def parse_catalog(path, supplier, cfg, feed_key="products"):
    tree = etree.parse(str(path), etree.XMLParser(resolve_entities=False, no_network=True,
                                                  load_dtd=False, remove_comments=True))
    root = tree.getroot()
    if tree.docinfo.doctype or root.tag != "data" or not 0 < len(root) <= MAX_RECORDS:
        raise ValueError("Invalid Gramino data/post feed")

    parents, leaves = {}, []
    ids, codes = set(), set()
    for item in root:
        if item.tag != "post" or len({child.tag for child in item}) != len(item):
            raise ValueError("Unexpected or ambiguous Gramino row")
        row_id, code = _get_text(item, "id"), _get_text(item, "sku")
        kind, parent = _get_text(item, "producttype"), _get_text(item, "parentproductid")
        name = _get_text(item, "title")
        if not row_id or row_id in ids or not name or len(name) > 500:
            raise ValueError("Missing or duplicate Gramino identity or invalid title")
        ids.add(row_id)
        if not code and kind == "variable" and parent == "0" and row_id.startswith("prod_"):
            parents[row_id] = name
            continue
        if not code or len(code) > 100 or code in codes:
            raise ValueError("Missing or duplicate Gramino supplier SKU")
        if kind == "simple" and parent in ("0", ""):
            parent = None
        elif kind != "variable" or parent in ("0", ""):
            raise ValueError("Invalid Gramino product relationship")
        codes.add(code)
        leaves.append((item, code, name, parent))

    if not leaves:
        raise ValueError("Gramino feed contains no sellable items")
    prefix = get_supplier_prefix(cfg)
    # The previously retained Hub sample contains explicit axes on every child
    # and preserves the parent IDs but omits their headers.
    retained_sample = not parents and all(not parent or item.find("axes/axis") is not None
                                          for item, _, _, parent in leaves)
    groups = defaultdict(list)
    result = []
    for item, code, name, parent in leaves:
        if parent and parent not in parents and not retained_sample:
            raise ValueError("Gramino variant references a missing parent")
        if name.split(maxsplit=1)[0].casefold() != "dexshell":
            raise ValueError("Expected the Gramino DexShell partner catalog")
        product, raw = _product(item, code, name, parent, parents.get(parent), supplier, prefix, feed_key)
        if parent:
            groups[parent].append(product)
        result.append((product, raw))

    for variants in groups.values():
        choices = {tuple((a.name, a.value) for a in p.variant_attributes) for p in variants}
        if len(variants) > 1 and (len(choices) != len(variants) or () in choices):
            for product in variants:
                product.warnings.append("missing_variant_attributes")
                product.import_blockers.append("missing_variant_attributes")
    return result


def _product(item, code, name, parent, parent_name, supplier, prefix, feed_key):
    warnings = ["missing_retail_price"]
    stock = _get_text(item, "stock")
    if stock and not re.fullmatch(r"[0-9]{1,9}", stock):
        raise ValueError("Invalid Gramino stock quantity")
    count = Decimal(stock) if stock else None
    if count is None:
        warnings.append("supplier_stock_unverified")
    ean = _get_text(item, "ean")
    if ean and not re.fullmatch(r"(?:[0-9]{8}|[0-9]{12,14})", ean):
        raise ValueError("Invalid Gramino EAN")
    if not ean:
        warnings.append("missing_ean")

    images = list(dict.fromkeys(url.strip() for url in _get_text(item, "imageurl").split("|") if url.strip()))
    url = _get_text(item, "permalink")
    if any(not http_url(link) for link in images) or (url and not http_url(url)):
        raise ValueError("Invalid Gramino image or product URL")
    if not images:
        warnings.append("missing_images")

    axes = [CatalogParameter(name=label, value=value)
            for label, field in (("Farba", "produktbarva"), ("Veľkosť", "produktvelikost"))
            if (value := _get_text(item, field))]
    xml = etree.tostring(item, encoding="unicode", with_tail=False)
    fields = xml_fields(item)
    # A mapped parentproductid must also see the standalone sentinel as empty.
    # Preserve the supplier row verbatim alongside the mapping representation.
    if not parent:
        fields["parentproductid"] = [""]
    product = CatalogProduct(
        supplier=supplier, feed_key=feed_key, code=code, shop_code=canonical_supplier_sku(prefix, code),
        name=name, brand="DexShell", group_code=parent, group_name=(parent_name or name) if parent else None,
        variant_attributes=axes if parent else [], parameters=[] if parent else axes,
        variant_relationship="explicit" if parent else "not_provided",
        description=_get_text(item, "content"), short_description=_get_text(item, "excerpt"),
        url=url or None, images=images, eans=[ean] if ean else [],
        supplier_stock=count, supplier_stock_raw=stock or None,
        supplier_available=count > 0 if count is not None else None, availability=_get_text(item, "stockstatus") or None,
        prices=CatalogPrices(currency="EUR"), warnings=warnings,
        source_hash=hashlib.sha256((xml + "\0" + (parent_name or "")).encode()).hexdigest(),
    )
    return product, {"source_xml": xml, "fields": fields}
