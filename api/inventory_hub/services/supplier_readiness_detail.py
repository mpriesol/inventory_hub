"""Read-only evidence grouped by supplier and brand. Never creates an identity."""
from collections import Counter, defaultdict
from datetime import date

from sqlalchemy import select, text

from inventory_hub.db_models import Supplier, SupplierProduct
from inventory_hub.services.sku_policy import brand_key, list_brands


class Breakdown:
    def __init__(self):
        self.names = {}
        self.brands = {}
        self.owners = {}
        self.labels = defaultdict(set)
        self.cards = defaultdict(dict)
        self.counts = Counter()
        self.gaps = defaultdict(list)
        self.documents = defaultdict(set)
        self.availability = set()

    async def register(self, db, codes):
        names = defaultdict(set)
        for code, name in await db.execute(select(Supplier.code, Supplier.name).where(Supplier.is_active)):
            names[brand_key(name)].add(code)
            names[brand_key(code)].add(code)
        self.names = {name: next(iter(ids)) for name, ids in names.items() if len(ids) == 1}
        for item in (await list_brands(db))["brands"]:
            if item["kind"] != "brand":
                continue
            label = item["name"]
            for alias in [label, *item["aliases"]]:
                self.brands[brand_key(alias)] = label
            for source in item["suppliers"]:
                code = self.names.get(brand_key(source["name"]))
                if code in codes:
                    self.labels[code].add(label)
                    if len(item["suppliers"]) == 1:
                        self.owners[label] = code

    def brand(self, name):
        name = " ".join((name or "").split())
        return self.brands.setdefault(brand_key(name), name)

    def card(self, code, name, card_id, linked):
        label = self.brand(name)
        previous = self.cards[code].get(card_id)
        if previous:
            label = previous[0] or label
            linked = previous[1] or linked
        self.cards[code][card_id] = (label, linked)

    def record(self, code, name, source, total, linked, gaps=()):
        label = self.brand(name)
        self.labels[code].add(label)
        key = (code, label, source)
        self.counts[key] += total
        self.counts[(*key, "linked")] += linked
        if gaps:
            self.gaps[key].extend(gaps)

    async def invoices(self, db, year):
        # A document can contain more than one brand. Only use identified lines.
        rows = await db.execute(text("""
            SELECT DISTINCT s.code, u.id, p.brand
            FROM uploaded_invoices u JOIN suppliers s ON s.id=u.supplier_id
            JOIN uploaded_invoice_lines l ON l.invoice_id=u.id
            JOIN products p ON p.id=l.matched_product_id
            WHERE u.direction='purchase' AND NOT u.is_service_invoice AND u.archived_at IS NULL
              AND u.document_type='invoice' AND u.is_parsed AND u.items_count>0
              AND u.invoice_date >= :start AND u.invoice_date < :end AND p.brand IS NOT NULL
        """), {"start": date(year, 1, 1), "end": date(year + 1, 1, 1)})
        for code, document, name in rows:
            if label := self.brand(name):
                self.labels[code].add(label)
                self.documents[code, label].add(document)

    def rows(self, code, coverage):
        for card_id, (label, linked) in self.cards[code].items():
            self.labels[code].add(label)
            self.counts[code, label, "cards"] += 1
            self.counts[code, label, "linked_cards"] += int(linked)
        coverage["linked_cards"] = coverage["cards"]
        coverage["cards"] = len(self.cards[code])
        rows = []
        for label in sorted(self.labels[code], key=lambda s: (not s, s.casefold())):
            result = {k: self.counts[code, label, k] for k in ("cards", "linked_cards")}
            for source in ("feed", "b2b", "xtrek", "biketrek"):
                data = coverage[source]
                total = self.counts[code, label, source]
                linked = self.counts[code, label, source, "linked"]
                unknown = data["total"] is None or data["source"].endswith("_partial")
                if not total and source in ("xtrek", "biketrek") and data.get("partial"):
                    unknown = True
                result[source] = dict(data, total=None if unknown and not total else total,
                                      linked=linked if total or not unknown else None,
                                      missing=None if unknown else total - linked)
            rows.append(dict(name=label, coverage=result, invoices=len(self.documents[code, label]) or None))
        return rows


async def gap_page(db, gaps, supplier, source, brand, offset):
    """Page the same observation as the counters. Large catalogues retain only IDs."""
    selected = [group for (code, name, key), group in gaps.items()
                if supplier == code and source == key and (brand is None or brand == name)]
    total = sum(len(group) for group in selected)
    page = []
    for group in selected:
        page.extend(group[offset:offset + 50 - len(page)])
        offset = max(0, offset - len(group))
        if len(page) == 50:
            break
    if source in ("feed", "b2b") and page:
        fields = await db.execute(select(SupplierProduct.id, SupplierProduct.supplier_sku,
                                         SupplierProduct.name, SupplierProduct.ean)
                                  .join(Supplier, Supplier.id == SupplierProduct.supplier_id)
                                  .where(Supplier.code == supplier, SupplierProduct.id.in_(page)))
        offers = {item.id: (item.supplier_sku, item.name, item.ean, "unlinked") for item in fields}
        page = [offers.get(key, ("—", "", "", "changed")) for key in page]
    return {"total": total, "items": [dict(code=sku, name=name, ean=ean, reason=reason)
                                      for sku, name, ean, reason in page]}
