"""Read-only evidence grouped by supplier and brand. Never creates an identity."""
from collections import Counter, defaultdict
from datetime import date

from sqlalchemy import select, text

from inventory_hub.db_models import Product, Supplier, SupplierProduct
from inventory_hub.services.sku_policy import brand_key, list_brands

SHOPS = ("xtrek", "xtrek_upgates", "biketrek")
SOURCES = ("feed", "b2b", *SHOPS)


def item_counts(total, linked, missing, variants, linked_variants):
    """Split only observed item rows. A grouping header is not a second saleable item."""
    def split(count, children):
        if count is None or children is None or not 0 <= children <= count:
            return None
        return dict(parents=count - children, variants=children)

    return dict(total=split(total, variants), linked=split(linked, linked_variants),
                missing=split(missing, variants - linked_variants if variants is not None else None))


class Breakdown:
    def __init__(self):
        self.names = {}
        self.shop_labels = {}
        self.brands = {}
        self.owners = {}
        self.preferred = {}
        self.links_only = set()
        self.assignments = dict(revision=0, rules={})
        self.labels = defaultdict(set)
        self.cards = defaultdict(dict)
        self.variant_cards = set()
        self.families = defaultdict(set)
        self.shop_audit = {}
        self.counts = Counter()
        self.gaps = defaultdict(list)
        self.documents = defaultdict(set)
        self.availability = set()
        self.unassigned = {}

    def unassigned_brands(self):
        """Group the exact unassigned leaves by shop manufacturer, without guessing from a card."""
        names = {name for counts in self.unassigned.values() for name, _, _ in counts}

        def coverage(shop, name):
            counts = self.unassigned.get(shop)
            if counts is None:
                return None
            linked = counts[name, True, True] + counts[name, True, False]
            missing = counts[name, False, True] + counts[name, False, False]
            variants = counts[name, True, True] + counts[name, False, True]
            return dict(total=linked + missing, linked=linked,
                        split=item_counts(linked + missing, linked, missing, variants, counts[name, True, True]))

        shops = [k for k in SHOPS if k != "xtrek_upgates" or k in self.unassigned]
        rows = [dict(name=name, **{k: coverage(k, name) for k in shops}) for name in names]
        return sorted(rows, key=lambda row: (
            -sum(row[shop]["total"] for shop in shops if row[shop]), row["name"].casefold()))

    async def register(self, db, codes, connections=()):
        names = defaultdict(set)
        inactive = set()
        connections = tuple(connections)
        for code, name, enabled in await db.execute(select(Supplier.code, Supplier.name, Supplier.is_active)):
            if not enabled:
                inactive.add(code)
                continue
            names[brand_key(name)].add(code)
            names[brand_key(code)].add(code)
        # Registered brands exist before a first invoice or feed creates the DB owner.
        for connection in connections:
            if (connection.code in codes and connection.code not in inactive
                    and connection.is_active and not connection.config_error):
                names[brand_key(connection.name)].add(connection.code)
                names[brand_key(connection.code)].add(connection.code)
        self.names = {name: next(iter(ids)) for name, ids in names.items() if len(ids) == 1}
        self.shop_labels = dict(self.names)
        legacy = brand_key("Vavrys (Primus nové)")
        if legacy not in names and self.names.get("vavrys") == "vavrys":
            self.shop_labels[legacy] = "vavrys"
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

        from inventory_hub.services.supplier_brand_rules import current
        self.assignments = await current(db)
        active = {cfg.code for cfg in connections if cfg.is_active and not cfg.config_error}
        valid = (active if connections else set(self.names.values())) - inactive
        for rule in self.assignments['rules'].values():
            label, code = self.brand(rule['name']), rule['supplier']
            if rule['links_only']:
                self.links_only.add(label)
            if code in codes and code in valid:
                self.preferred[label] = self.owners[label] = code
                self.labels[code].add(label)

    def brand(self, name):
        name = " ".join((name or "").split())
        return self.brands.setdefault(brand_key(name), name)

    def shop_supplier(self, name, brand):
        key = brand_key(name)
        return (self.shop_labels if brand == "Primus" else self.names).get(key)

    def card(self, code, name, card_id, linked):
        label = self.brand(name)
        previous = self.cards[code].get(card_id)
        if previous:
            label = previous[0] or label
            linked = previous[1] or linked
        self.cards[code][card_id] = (label, linked)

    def record(self, code, name, source, total, linked, gaps=(), *, variants=0, linked_variants=0,
               families=(), mapped=0):
        label = self.brand(name)
        self.labels[code].add(label)
        key = (code, label, source)
        self.counts[key] += total
        self.counts[(*key, "linked")] += linked
        self.counts[(*key, "variants")] += variants
        self.counts[(*key, "linked_variants")] += linked_variants
        self.families[key].update(families)
        self.counts[(*key, "mapped")] += mapped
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

    async def preview_catalogs(self, db, catalogs):
        """Only hydrate possible owners and blocked rows, never all catalogue descriptions."""
        from inventory_hub.services.product_identity import barcode_keys

        ids = {oid for key, items in self.gaps.items() if key[2] in ("feed", "b2b") for oid in items}
        if not ids:
            return
        # Mirror the three paths in catalog_hub_identity.attach. The prefilter
        # can exclude only rows without any identifier or supply owner.
        existing = set()
        for value in await db.scalars(text(
                "SELECT value FROM product_identifiers WHERE identifier_type IN ('ean','upc')")):
            existing.update(barcode_keys((value,)))
        possible = set()
        query = text("""
            SELECT o.id, o.ean, o.attributes->'catalog'->'eans' AS eans,
                   o.attributes->'catalog'->'import_blockers' AS blockers,
                   o.is_active AND NOT o.is_discontinued AND o.attributes ? 'catalog' AS current_row,
                   a.supplier_id IS NOT NULL OR l.supplier_product_id IS NOT NULL AS claimed
              FROM supplier_products o
              LEFT JOIN (SELECT DISTINCT supplier_id,value FROM product_identifiers
                         WHERE identifier_type='supplier_sku') a
                ON a.supplier_id=o.supplier_id AND a.value=btrim(o.supplier_sku)
              LEFT JOIN product_supply_sources l ON l.supplier_product_id=o.id
             WHERE o.id=ANY(CAST(:ids AS bigint[]))
        """)
        for row in await db.execute(query, {"ids": list(ids)}):
            ids.discard(row.id)
            if (not row.current_row or row.claimed or row.blockers
                    or existing.intersection(barcode_keys((row.ean, *(row.eans or ()))))):
                possible.add(row.id)
        possible.update(ids)
        for code, coverage in catalogs.items():
            for source in ("feed", "b2b"):
                # The established review workflows consume the complete item
                # tuples. Other catalogues retain just IDs for negative lookups.
                scan = None if code in ("activent-365", "vertone") else possible
                await self.preview_feed(db, code, coverage, source=source, possible=scan)

    async def preview_feed(self, db, code, coverage, *, source="feed", possible=None):
        """Reuse the catalog projection. A suggestion never counts as an active supply link."""
        from inventory_hub.services import catalog, catalog_hub_identity

        keys = [key for key in self.gaps if key[0] == code and key[2] == source]
        ids = [offer for key in keys for offer in self.gaps[key]]
        if not ids:
            return
        if possible is not None:
            ids = [oid for oid in ids if oid in possible]
        candidates, counts = {}, Counter()
        for start in range(0, len(ids), 500):
            rows = await db.scalars(select(SupplierProduct).join(Supplier).where(
                Supplier.code == code, SupplierProduct.id.in_(ids[start:start + 500])))
            sources = {row.id: row for row in rows}
            offers = [catalog.public_product(row, display=True) for row in sources.values()
                      if row.is_active and not row.is_discontinued and (row.attributes or {}).get("catalog")]
            await catalog_hub_identity.attach(db, offers, sources)
            matched = {offer.hub_product_id for offer in offers if offer.hub_product_id}
            active = set(await db.scalars(select(Product.id).where(
                Product.id.in_(matched), Product.is_active, Product.item_type == "stock"))) if matched else set()
            for offer in offers:
                reason = "unresolved"
                if offer.hub_identity_status == "conflict" or offer.import_blockers:
                    reason = "conflict"
                elif offer.hub_product_id in active:
                    reason = "candidate"
                    counts[offer.hub_product_id] += 1
                candidates[offer.id] = (offer, reason)
        summary = Counter()
        for key in keys:
            items = []
            for item in self.gaps[key]:
                if possible is not None and item not in possible:
                    summary["unresolved"] += 1
                    items.append(item)
                    continue
                offer, reason = candidates.get(item, (None, "changed"))
                if offer is None:
                    items.append(("—", "", "", reason, None))
                else:
                    if reason == "candidate" and counts[offer.hub_product_id] != 1:
                        reason = "conflict"
                    items.append((offer.code, offer.name, next(iter(offer.eans), ""), reason,
                                  offer.hub_sku if reason == "candidate" else None))
                summary[reason] += 1
            self.gaps[key] = sorted(items, key=lambda row:
                (2, "", row) if isinstance(row, int) else (int(row[3] != "conflict"), row[1], row[0]))
        coverage[source]["preview"] = dict(summary)

    def _split(self, code, labels, coverage):
        def count(*path):
            return sum(self.counts[code, label, *path] for label in labels)

        coverage["card_split"] = item_counts(coverage["cards"], coverage["linked_cards"], None,
                                             count("variants"), count("linked_variants"))
        for source in SOURCES:
            if source not in coverage:
                continue
            data = coverage[source]
            if data["source"] == "hub_links":
                # A fallback is a count of listed links, with no brand-level snapshot.
                if data["linked"] is None:
                    data.pop("split", None)
                continue
            observed = data["total"] == count(source) and not data["source"].endswith("_partial")
            data["families"] = (len(set().union(*(self.families[code, label, source] for label in labels)))
                                if observed and not count(source, "unknown_parent") else None)
            if data["source"] == "upgates_cache":
                data["mapped"] = count(source, "mapped")
            data["split"] = item_counts(data["total"], data["linked"], data["missing"],
                                        count(source, "variants") if observed else None,
                                        count(source, "linked_variants"))

    def rows(self, code, coverage):
        for card_id, (label, linked) in self.cards[code].items():
            self.labels[code].add(label)
            self.counts[code, label, "cards"] += 1
            self.counts[code, label, "linked_cards"] += int(linked)
            if card_id in self.variant_cards:
                self.counts[code, label, "variants"] += 1
                self.counts[code, label, "linked_variants"] += int(linked)
        coverage["linked_cards"] = coverage["cards"]
        coverage["cards"] = len(self.cards[code])
        self._split(code, self.labels[code], coverage)
        rows = []
        for label in sorted(self.labels[code], key=lambda s: (not s, s.casefold())):
            result = {k: self.counts[code, label, k] for k in ("cards", "linked_cards")}
            for source in SOURCES:
                if source not in coverage:
                    continue
                data = coverage[source]
                total = self.counts[code, label, source]
                linked = self.counts[code, label, source, "linked"]
                unknown = data["total"] is None or data["source"].endswith("_partial")
                if not total and source in SHOPS and data.get("partial"):
                    unknown = True
                result[source] = dict(data, total=None if unknown and not total else total,
                                      linked=linked if total or not unknown else None,
                                      missing=None if unknown else total - linked)
            for source in ("feed", "b2b"):
                if "preview" in coverage.get(source, {}):
                    result[source]["preview"] = dict(Counter(
                        "unresolved" if isinstance(item, int) else item[3]
                        for item in self.gaps.get((code, label, source), ())))
                    result[source].pop("excluded", None)
            self._split(code, [label], result)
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
        ids = [item for item in page if isinstance(item, int)]
        fields = await db.execute(select(SupplierProduct.id, SupplierProduct.supplier_sku,
                                         SupplierProduct.name, SupplierProduct.ean)
                                  .join(Supplier, Supplier.id == SupplierProduct.supplier_id)
                                  .where(Supplier.code == supplier, SupplierProduct.id.in_(ids)))
        offers = {item.id: (item.supplier_sku, item.name, item.ean, "unresolved", None) for item in fields}
        page = [offers.get(key, ("—", "", "", "changed", None)) if isinstance(key, int) else key for key in page]
        return {"total": total, "items": [dict(code=sku, name=name, ean=ean, reason=reason, hub_sku=hub_sku)
                                          for sku, name, ean, reason, hub_sku in page]}
    return {"total": total, "items": [dict(code=sku, name=name, ean=ean, reason=reason)
                                      for sku, name, ean, reason in page]}
