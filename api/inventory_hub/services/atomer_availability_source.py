"""Exact Atomer source evidence for availability exports; no remote writes."""

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
import io
import csv

from lxml import etree
from inventory_hub.adapters.atomer_content import (
    _preflight,
    _text,
    MAX_ROWS,
    AtomerSourceError,
)
from inventory_hub.services.atomer_source_state import (
    parse_admin,
    flag,
    native_catalog_code,
    _admin_refs,
)
from inventory_hub.services.atomer_new_source import _csv, named


class ExportError(ValueError):
    def __init__(self, code, status=409):
        self.code, self.status = code, status
        super().__init__(code)


def safe_text(value, maximum=255):
    return (
        isinstance(value, str)
        and len(value) <= maximum
        and not any(ord(c) < 32 or ord(c) == 127 for c in value)
    )


def image_url(value):
    try:
        parsed = urlsplit(value or "")
        return (
            value
            if parsed.scheme in ("http", "https")
            and parsed.hostname
            and not parsed.username
            and not parsed.password
            else None
        )
    except ValueError:
        return None


def northfinder_brand(*labels):
    supplied = {v.strip().casefold() for v in labels if v and v.strip()}
    return supplied == {"northfinder"} if supplied else None


def price_fields(node):
    # Optional pricing must never prevent an availability import.
    fields = {}
    for key, tags in {"gross": ("PRICE_VAT",), "original": ("PRICE_OLD",), "vat": ("VAT",),
                      "currency": ("CURRENCY", "CURRENCY_ID")}.items():
        values = {n.text.strip() for tag in tags for n in node.findall(tag)
                  if not len(n) and n.text and 0 < len(n.text.strip()) <= 32}
        if len(values) == 1:
            fields[key] = values.pop()
    return fields


def admin_price(rows, buyers):
    fields = {}
    for key, label in {"gross": "Bežná cena", "net": "Bežná cena bez DPH", "original": "Stará cena",
                       "vat": "DPH", "currency": "Mena"}.items():
        values = {named(r, label).strip() for r in rows}
        if len(values) == 1 and (value := values.pop()) and len(value) <= 32:
            fields[key] = value
    # Keep one coherent observation. Never combine older admin prices with a buyers discount.
    if buyers.get("gross"):
        return {**buyers, "currency": buyers.get("currency") or fields.get("currency")}
    return fields or buyers


def parse_buyers(raw):
    stream = io.BytesIO(raw)
    digest, _ = _preflight(stream)
    rows, total, root = {}, 0, None
    try:
        for event, node in etree.iterparse(
            stream,
            events=("start", "end"),
            resolve_entities=False,
            load_dtd=False,
            no_network=True,
            huge_tree=False,
        ):
            if root is None:
                root = node
                if root.tag != "PRODUCTS":
                    raise ExportError("atomer_availability_invalid_buyers", 422)
            if event != "end" or node is root or node.getparent() is not root:
                continue
            total += 1
            if total > MAX_ROWS or node.tag != "PRODUCT":
                raise ExportError("atomer_availability_invalid_buyers", 422)
            code, parent = (_text(node, tag) for tag in ("PRODUCT_ID", "PARENT_ID"))
            if not code:
                raise ExportError("atomer_availability_missing_code", 422)
            value = dict(
                code=code,
                parent_code=parent,
                name=_text(node, "PRODUCT_NAME"),
                brand=_text(node, "MANUFACTURER").strip(),
                northfinder_brand=northfinder_brand(_text(node, "MANUFACTURER")),
                ean=_text(node, "EAN"),
                image=image_url(_text(node, "MAIN_IMAGE")),
                current_visibility=flag(_text(node, "VISIBILITY")),
                sale_price=price_fields(node),
                current_availability=_text(node, "AVAILABILITY").strip(),
                reasons=[],
            )
            if any(
                not safe_text(v) or v != v.strip() for v in (code, parent, value["ean"])
            ):
                value["reasons"].append("source_identity_invalid")
            if not safe_text(value["current_availability"], 100):
                value["reasons"].append("source_availability_invalid")
            if code in rows:
                rows[code]["reasons"] = ["source_duplicate_code"]
            else:
                rows[code] = value
            node.clear()
            while node.getprevious() is not None:
                del root[0]
    except (etree.XMLSyntaxError, AtomerSourceError):
        raise ExportError("atomer_availability_invalid_buyers", 422) from None
    if not rows:
        raise ExportError("atomer_availability_empty_source", 422)
    for row in rows.values():
        if row["parent_code"] == row["code"] or rows.get(row["parent_code"], {}).get(
            "parent_code"
        ):
            row["reasons"].append("source_parent_invalid")
    return digest, rows


def apply_admin(buyers, raw, complete, *, capture=None):
    """The administrative export supplies exact catalog codes and parent state.

    Its current commercial cells take precedence over the periodically generated
    buyers feed. Conflicting identity evidence never silently changes ownership.
    """
    index = parse_admin(raw)
    if complete and (
        index.quarantined or index.quarantined_identifiers or index.quarantined_parents
    ):
        raise ExportError("atomer_availability_admin_incomplete", 422)
    try:
        decoded = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        decoded = raw.decode("cp1250")
    delimiter = (
        csv.Sniffer().sniff(decoded.splitlines()[0], delimiters=";\t,").delimiter
    )
    header = next(csv.reader(io.StringIO(decoded), delimiter=delimiter))
    if header.count("Dodacia doba") != 1:
        raise ExportError("atomer_availability_admin_availability_missing", 422)
    cells, native_cells = defaultdict(list), defaultdict(list)
    native_rows = []
    for row in _csv(raw):
        code = native_catalog_code(
            named(row, "Kat. číslo"),
            named(row, "Kat. číslo rodiča"),
            named(row, "EAN kód"),
        )
        if capture is not None:
            native_rows.append((code, row))
        if code:
            cells[code].append(row)
        native = named(row, "Interné číslo").strip()
        if native:
            native_cells[native].append(row)
    refs = _admin_refs(index)
    result = {} if complete else {k: dict(v) for k, v in buyers.items()}
    for code, item in index.items():
        native_ids = item.get("internal_ids", (item.get("internal_id"),))
        raw_rows = [
            row
            for native in native_ids
            if native
            for row in native_cells.get(native, [])
        ]
        raw_rows = raw_rows or cells.get(code, [])
        if not raw_rows:
            if complete:
                raise ExportError("atomer_availability_admin_incomplete", 422)
            continue
        availability = {named(r, "Dodacia doba").strip() for r in raw_rows}
        pictures = {image_url(named(r, "Obrázky").split("|")[0]) for r in raw_rows}
        export_codes = {named(r, "Kat. číslo") for r in raw_rows}
        export_parents = {named(r, "Kat. číslo rodiča") for r in raw_rows}
        before = buyers.get(code, {})
        problems = []
        # Internal row IDs establish ancestry, never a replacement import SKU.
        if not item.get("has_catalog_code") or export_codes != {code}:
            problems.append("source_identity_invalid")
        if (
            item.get("conflict")
            or item.get("visibility_conflict")
            or len(availability) != 1
            or len(export_parents) != 1
        ):
            problems.append("source_duplicate_code")
        if (
            before
            and item.get("ean")
            and before.get("ean")
            and item["ean"] != before["ean"]
        ):
            problems.append("source_identity_conflict")
        parent = item.get("parent")
        if parent:
            parent = refs.get(parent, parent)
        if parent is None:
            problems.append("source_parent_unknown")
        value = next(iter(availability)) if len(availability) == 1 else ""
        if not safe_text(value, 100):
            problems.append("source_availability_invalid")
        export_parent = (
            next(iter(export_parents), "") if len(export_parents) == 1 else ""
        )
        if not safe_text(export_parent) or code in index.quarantined_identifiers:
            problems.append("source_identity_invalid")
        admin_brand = northfinder_brand(*(named(r, "Výrobca") for r in raw_rows))
        claims = {v for v in (before.get("northfinder_brand"), admin_brand) if v is not None}
        result[code] = dict(
            northfinder_brand=(claims == {True}) if claims else None,
            code=code,
            parent_code=parent or "",
            export_parent_code=export_parent,
            name=item.get("name") or before.get("name") or code,
            brand=item.get("brand") or before.get("brand") or "",
            ean=item.get("ean") or before.get("ean") or "",
            image=next(iter(pictures)) if len(pictures) == 1 else before.get("image"),
            sale_price=admin_price(raw_rows, before.get("sale_price") or {}),
            current_visibility=item.get("visibility"),
            current_availability=value,
            reasons=problems,
        )
    if complete and (
        not result
        or any(
            r["parent_code"] and r["parent_code"] not in result for r in result.values()
        )
    ):
        raise ExportError("atomer_availability_admin_incomplete", 422)
    if capture is not None:
        # Preserve individually identifiable observations when a legacy catalogue
        # code cannot represent its native rows faithfully (including codes absent from the index).
        capture["native_rows"] = len(native_rows)
        capture["native_labels"] = sum(bool(named(row, "Dodacia doba").strip()) for _, row in native_rows)
        def cell(row, name):
            value = named(row, name)
            # Some legacy cells contain interleaved NULs. JSONB cannot store U+0000.
            return {"utf8_hex": value.encode().hex()} if "\x00" in value else value

        capture["exceptions"] = [
            dict(native=cell(row, "Interné číslo"), code=cell(row, "Kat. číslo"),
                 parent=cell(row, "Kat. číslo rodiča"), ean=cell(row, "EAN kód"),
                 availability=cell(row, "Dodacia doba"), visible=cell(row, "Viditeľný"))
            for code, row in native_rows if not code or code not in result or result[code]["reasons"]
        ]
    return result


def desired_values(row, quantity, offer, override=None):
    """Known own pieces win; unknown own stock must not become a zero."""
    override = {k: v for k, v in (override or {}).items() if k in ("label", "visible")}
    if quantity is None and override:
        return (override.get("visible", row["current_visibility"]),
                override.get("label", row["current_availability"]), None)
    if quantity is None:
        return (
            row["current_visibility"],
            row["current_availability"],
            "stock_unconfirmed",
        )
    try:
        qty = Decimal(quantity)
    except (InvalidOperation, TypeError):
        return row["current_visibility"], row["current_availability"], "stock_invalid"
    if not qty.is_finite() or qty < 0:
        return row["current_visibility"], row["current_availability"], "stock_invalid"
    if qty > 0:
        return override.get("visible", True), override.get("label", "SKLADOM"), None
    visibility = row["current_visibility"]
    if offer.get("fresh") and offer.get("suggested_visibility") is not None:
        visibility = offer["suggested_visibility"]
    visibility = override.get("visible", visibility)
    if "label" in override:
        return visibility, override["label"], None
    if offer.get("fresh") and offer.get("available") is not None:
        label = offer.get("label") or ("do 5 dní" if offer["available"] else "overíme")
        return visibility, label, None
    # Missing, expired or contradictory evidence must not rewrite a known shop
    # promise into a fallback. Operators can still choose a registered value.
    return visibility, row["current_availability"], "supplier_evidence_unknown"


def needs_visible_parent(row):
    if row.get("opening_held") and "visibility" not in row.get("manual_fields", {}):
        return False
    if (row["status"] in ("blocked", "unmatched") or not row.get("include_in_export", True)
            or row["proposed_visibility"] is not True):
        return False
    qty = row.get("qty_available")
    return (
        (qty is not None and (Decimal(qty) > 0 or row.get("supplier_suggested_visibility") is True))
        or row.get("manual_fields", {}).get("visibility") is True
        or (row.get("availability_override") or {}).get("visible") is True
    )


def assemble(source, projections, selected_ids=None):
    """Build parents and sellable rows without inventing absent source records."""
    parents = {
        r["parent_code"]
        for r in source.values()
        if r["parent_code"] and r["parent_code"] != r["code"]
    }
    result = []
    selected = set(selected_ids) if selected_ids is not None else None
    for code, original in source.items():
        if code in parents:
            continue
        row = dict(original, reasons=list(original["reasons"]))
        state = projections.get(code, {})
        if selected is not None and state.get("product_id") not in selected:
            continue
        row.update(
            kind="variant" if row["parent_code"] else "standalone",
            product_id=state.get("product_id"),
            sku=state.get("sku"),
            qty_available=state.get("quantity"),
            proposed_visibility=row["current_visibility"],
            proposed_availability=row["current_availability"],
            include_in_export=True,
            manual_override=any(k in (state.get("availability_override") or {}) for k in ("label", "visible")),
            availability_override=state.get("availability_override"),
            apply_to_every_export=False,
            opening_held=bool(state.get("opening_held")),
            supplier_suggested_visibility=(state.get("offer", {}).get("suggested_visibility")
                                           if state.get("offer", {}).get("fresh") else None),
            supplier_status=state.get("offer", {}).get("status"),
            supplier_reason=state.get("offer", {}).get("reason"),
            supplier_source=state.get("offer", {}).get("source"),
            warnings=[],
        )
        if row["reasons"]:
            row["status"] = "blocked"
        elif not state.get("product_id"):
            row["status"] = "blocked" if state.get("reason") else "unmatched"
            row["reasons"] = [state.get("reason") or "hub_product_missing"]
        elif state.get("reason"):
            row["status"] = "blocked"
            row["reasons"] = [state["reason"]]
        elif row["opening_held"]:
            if row["current_visibility"] is None or not row["current_availability"]:
                row.update(status="blocked", reasons=["source_state_unknown"])
            else:
                row["status"] = "unchanged"
        else:
            visibility, label, error = desired_values(
                row, state.get("quantity"), state.get("offer", {}), state.get("availability_override")
            )
            row.update(proposed_visibility=visibility, proposed_availability=label)
            if error == "supplier_evidence_unknown":
                row["warnings"] = [error]
                error = None
            if error:
                row["status"] = "blocked"
                row["reasons"] = [error]
            elif row["current_visibility"] is None or not row["current_availability"]:
                row["status"] = "blocked"
                row["reasons"] = ["source_state_unknown"]
            else:
                row["status"] = (
                    "changed"
                    if (visibility, label)
                    != (row["current_visibility"], row["current_availability"])
                    else "unchanged"
                )
        result.append(row)
    by_parent = defaultdict(list)
    for row in result:
        if row["parent_code"] and row["parent_code"] != row["code"]:
            by_parent[row["parent_code"]].append(row)
    for code, children in by_parent.items():
        original = source.get(code)
        parent = dict(
            original
            or dict(
                code=code,
                parent_code="",
                name=code,
                ean="",
                image=None,
                current_visibility=None,
                current_availability="",
                reasons=["source_parent_missing"],
            )
        )
        parent.update(
            kind="parent",
            product_id=None,
            sku=None,
            qty_available=None,
            proposed_visibility=parent["current_visibility"],
            proposed_availability=parent["current_availability"],
            status="context",
            include_in_export=True,
            manual_override=False,
            apply_to_every_export=False,
            warnings=[],
        )
        enable = any(needs_visible_parent(child) for child in children)
        if (
            enable
            and original
            and not parent["reasons"]
            and parent["current_visibility"] is False
        ):
            parent.update(proposed_visibility=True, status="changed")
        for child in children:
            child.update(
                parent_name=parent["name"],
                parent_image=parent["image"],
                parent_visibility=parent["current_visibility"],
            )
            if (
                child["current_visibility"] is False
                and child["proposed_visibility"] is True
                and (
                    not original
                    or parent["reasons"]
                    or parent["current_visibility"] is None
                )
            ):
                child.update(
                    status="blocked",
                    reasons=[*child["reasons"], "parent_state_unknown"],
                )
        result.append(parent)
    return sorted(
        result,
        key=lambda r: (r["parent_code"] or r["code"], r["kind"] != "parent", r["code"]),
    )


def summarize(rows):
    counts = Counter(r["status"] for r in rows)
    return dict(
        total=len(rows),
        changed=counts["changed"],
        blocked=counts["blocked"],
        unmatched=counts["unmatched"],
        unchanged=counts["unchanged"],
        exportable=sum(r["status"] == "changed" and r.get("include_in_export", True) for r in rows),
        excluded=sum(not r.get("include_in_export", True) for r in rows),
        warning_rows=sum(bool(r.get("warnings")) for r in rows),
        manual_overrides=sum(bool(r.get("manual_override")) for r in rows),
    )
