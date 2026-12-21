"""Lasting's separate catalog and exact variant stock feeds."""
from collections import Counter, defaultdict
from copy import deepcopy
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import re

from lxml import etree

from inventory_hub.adapters.paul_lange_catalog import _number, _source_fields, http_url
from inventory_hub.adapters.pl_feed_convert import _get_text
from inventory_hub.catalog_types import CatalogParameter, CatalogPrices, CatalogProduct
from inventory_hub.services.catalog_variants import normalize_singleton_groups
from inventory_hub.supplier_prefix import canonical_supplier_sku, get_supplier_prefix


def _shop(path):
    tree = etree.parse(str(path), etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))
    root = tree.getroot()
    if (tree.docinfo.doctype or root.tag != "SHOP" or not 0 < len(root) <= 100000
            or any(item.tag != "SHOPITEM" for item in root)):
        raise ValueError("Invalid Lasting SHOP feed")
    return root


def read_stock(path):
    root = _shop(path)
    if not any(item.find("QUANTITY") is not None for item in root):
        raise ValueError("Expected the Lasting stock feed with QUANTITY")
    for item in root:
        code = _get_text(item, "CODE")
        count = _get_text(item, "QUANTITY") or None
        issue = None
        if not code or len(item.findall("CODE")) != 1:
            issue = "supplier_availability_invalid_identity"
        elif len(item.findall("QUANTITY")) > 1 or (count is not None and not re.fullmatch(r"[0-9]+", count)):
            issue = "supplier_availability_invalid_quantity"
        yield code, count, issue


def _prices(item, adapter, warnings):
    if _get_text(item, "CURRENCY") not in ("€", "EUR"):
        raise ValueError("Unsupported Lasting catalog currency")
    amount = adapter.get("vat_rate")
    vat = Decimal(str(amount)) if amount is not None else None
    if vat is not None and (not vat.is_finite() or not 0 <= vat <= 100):
        raise ValueError("Invalid configured Lasting destination VAT")
    values = {"currency": "EUR", "vat_percent": vat}
    if vat is None:
        warnings.append("missing_vat")
    options = adapter.get("catalog") or {}
    for kind, tag in (("purchase", "PRICE"), ("retail", "MOC")):
        basis = options.get(f"{kind}_price_basis")
        if basis is None:
            warnings.append("price_basis_unconfirmed")
            continue
        if basis not in ("net", "gross"):
            raise ValueError("Invalid Lasting price basis")
        value = _number(item, tag, warnings, price=True)
        if value is None:
            continue
        values[f"{kind}_{basis}"] = value
        if vat is not None:
            factor = 1 + vat / 100
            other = value * factor if basis == "net" else value / factor
            values[f"{kind}_{'gross' if basis == 'net' else 'net'}"] = other.quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP)
    if not values.get("retail_gross"):
        warnings.append("missing_retail_price")
    return CatalogPrices(**values)


def confirmed_article(source, raw):
    """Owner-confirmed Lasting B2B VARIANT_CODE, checked against the exact saved leaf."""
    from inventory_hub.services.identifiers import ProductIdentifierService

    if (source.get("supplier") != "lasting" or source.get("feed_key") != "products"
            or source.get("brand") != "Lasting" or source.get("import_blockers") or not source.get("run_id")
            or not isinstance(raw, dict) or raw.get("source_row_count") != 1):
        return None
    xml = raw.get("xml")
    if (not isinstance(xml, str) or not xml
            or hashlib.sha256((xml + "1").encode()).hexdigest() != source.get("source_hash")):
        return None
    try:
        node = etree.fromstring(xml.encode(), etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))
    except (ValueError, etree.XMLSyntaxError):
        return None
    if (node.tag != "SHOPITEM" or node.getroottree().docinfo.doctype
            or any(len(node.findall(tag)) != 1 for tag in ("CODE", "MANUFACTURER", "PRODUCTNAME", "VARIANT"))
            or _get_text(node, "MANUFACTURER").casefold() != "lasting"
            or _get_text(node, "PRODUCTNAME") != source.get("name")):
        return None
    variant = node.find("VARIANT")
    if any(len(variant.findall(tag)) != 1 for tag in
           ("VARIANT_CODE", "VARIANT_EAN", "VARIANT_NAME", "VARIANT_COLOR")):
        return None
    code = _get_text(variant, "VARIANT_CODE")
    group = _get_text(node, "CODE")
    ean = _get_text(variant, "VARIANT_EAN")
    size, color = _get_text(variant, "VARIANT_NAME"), _get_text(variant, "VARIANT_COLOR")
    if (not group or not code or not size or not color or code in (group, ean) or len(code) > 97
            or not code.isprintable() or ";" in code or source.get("code") != code
            or source.get("manufacturer_code") != code or source.get("eans") != [ean]
            or not ProductIdentifierService.gtin_key(ean)):
        return None
    # A single physical offer retains its fixed axes as ordinary parameters.
    grouped = source.get("variant_relationship") == "explicit"
    if source.get("group_code") != (group if grouped else None):
        return None
    fields = source.get("variant_attributes" if grouped else "parameters") or []
    for label, value in (("Veľkosť", size), ("Farba", color)):
        if [a.get("value") for a in fields if a.get("name") == label] != [value]:
            return None
    return {"brand": "Lasting", "source_code": code, "code_kind": "manufacturer", "leaf_confirmed": True,
            "source_ref": f"lasting:products:{source['run_id']}:SHOPITEM/VARIANT/VARIANT_CODE:{source['source_hash']}"}


def parse_catalog(path, supplier, cfg, feed_key="products"):
    prefix = get_supplier_prefix(cfg)
    adapter = cfg.get("adapter_settings") or {}
    physical = defaultdict(list)
    by_code = defaultdict(list)
    for item in _shop(path):
        family = _get_text(item, "CODE")
        name = _get_text(item, "PRODUCTNAME")
        brand = _get_text(item, "MANUFACTURER")
        variants = item.findall("VARIANT")
        if name.casefold().startswith("dárková poukázka "):
            continue
        if (not family or len(family) > 100 or not name or len(name) > 500 or not variants
                or brand.casefold() != "lasting"):
            raise ValueError("Invalid Lasting product family")
        for variant in variants:
            code = _get_text(variant, "VARIANT_CODE")
            if not code or len(code) > 100 or len(variant.findall("VARIANT_CODE")) != 1:
                raise ValueError("Invalid Lasting variant code")
            size = _get_text(variant, "VARIANT_NAME")
            colour = _get_text(variant, "VARIANT_COLOR")
            row = (item, variant, family, name, size, colour)
            physical[family].append(row)
            by_code[code].append(row)
    if not by_code or sum(map(len, by_code.values())) > 100000:
        raise ValueError("Invalid Lasting variant count")

    family_names = {key: max((row[3] for row in rows), key=len) for key, rows in physical.items()}
    conflicting_axes = {key for key, rows in physical.items() if len(rows) > 1
                        and (any(not row[4] for row in rows) or len({row[4:] for row in rows}) != len(rows))}
    output = []
    for code, matches in by_code.items():
        item, variant, family, name, size, colour = matches[0]
        warnings = ["supplier_stock_unverified"]
        blockers = []
        if len(matches) > 1:
            blockers.append("duplicate_supplier_code")
        if family in conflicting_axes:
            blockers.append("missing_variant_attributes")
        image = http_url(_get_text(item, "IMGURL"))
        ean = _get_text(variant, "VARIANT_EAN")
        if not re.fullmatch(r"(?:[0-9]{8}|[0-9]{12,14})", ean):
            warnings.append("missing_ean")
            ean = ""
        if not image:
            warnings.append("missing_images")
        axes = [CatalogParameter(name=label, value=value) for label, value in (("Veľkosť", size), ("Farba", colour)) if value]
        try:
            prices = _prices(item, adapter, warnings)
        except InvalidOperation:
            raise ValueError("Invalid Lasting price configuration") from None
        product = CatalogProduct(supplier=supplier, feed_key=feed_key, code=code, name=name,
            shop_code=canonical_supplier_sku(prefix, code), manufacturer_code=code, brand="Lasting",
            group_code=family, group_name=family_names[family], variant_attributes=axes,
            variant_relationship="explicit", images=[image] if image else [], eans=[ean] if ean else [],
            description=_get_text(item, "DESCRIPTION_LONG"), short_description=_get_text(item, "DESCRIPTION"),
            category=_get_text(item, "CATEGORY") or None, prices=prices,
            warnings=list(dict.fromkeys([*warnings, *blockers])), import_blockers=blockers)
        node = deepcopy(item)
        for option in node.findall("VARIANT"):
            node.remove(option)
        node.append(deepcopy(variant))
        xml = etree.tostring(node, encoding="unicode", with_tail=False)
        product.source_hash = hashlib.sha256((xml + str(len(matches))).encode()).hexdigest()
        output.append((product, {"xml": xml, "fields": _source_fields(node), "source_row_count": len(matches)}))
    normalize_singleton_groups([product for product, _ in output])
    return output
