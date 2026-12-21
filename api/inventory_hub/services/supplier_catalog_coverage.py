"""Read-only coverage of the latest indexed supplier catalogues by active stock cards."""
from sqlalchemy import and_, case, func, select, tuple_

from inventory_hub.db_models import (
    FeedRunStatus, Product, Supplier, SupplierFeed, SupplierFeedRun, SupplierProduct,
)
from inventory_hub.db_models_ext import ProductSupplySource
from inventory_hub.services.canonical_products import current_product_condition


def _empty():
    return {"total": None, "linked": None, "missing": None, "as_of": None, "source": "unavailable"}


def _include(result, source, reported, identified, linked, observed):
    # One supplier SKU belongs to at most one catalogue source. When multiple
    # sources contribute, show the oldest observation the aggregate relies on.
    result["total"] = (result["total"] or 0) + reported
    result["linked"] = (result["linked"] or 0) + linked
    if not result["as_of"] or observed < result["as_of"]:
        result["as_of"] = observed
    if reported != identified or result["source"].endswith("_partial"):
        # A skipped feed row or B2B quote outside the joined catalogue may
        # already have a card. Its presence cannot be decided by subtraction.
        result["source"] = source + "_partial"
        result["missing"] = None
    else:
        result["source"] = source
        result["missing"] = result["total"] - result["linked"]


def active_offers():
    """Current supplier links used for both catalogue and e-shop coverage."""
    return (
        select(SupplierProduct.id.label("offer_id"), SupplierProduct.supplier_id,
               Product.id.label("card_id"))
        .join(ProductSupplySource, ProductSupplySource.supplier_product_id == SupplierProduct.id)
        .join(Product, Product.id == ProductSupplySource.product_id)
        .where(ProductSupplySource.is_active, SupplierProduct.is_active,
               ~SupplierProduct.is_discontinued, Product.is_active, Product.item_type == "stock",
               current_product_condition())
        .cte("active_offers")
    )


async def catalog_coverage(db, supplier_codes: set[str], *, detail=None) -> dict[str, dict]:
    result = {code: {"cards": 0, "feed": _empty(), "b2b": _empty()} for code in supplier_codes}
    if not supplier_codes:
        return result

    links = active_offers()
    cards = (
        select(links.c.supplier_id, func.count(links.c.card_id.distinct()).label("cards"))
        .group_by(links.c.supplier_id).subquery()
    )
    # ZOOKEE's importer appends stock-only identities to the product catalogue.
    # They are valid supply links, but are absent from the listing XML.
    parser = SupplierFeed.mapping_config["catalog_parser"].astext
    stock_only = case(
        (parser == "zookee", SupplierProduct.attributes["catalog"]["warnings"].contains(["stock_feed_only"])),
        else_=False,
    )
    for code, count in await db.execute(select(Supplier.code, cards.c.cards)
            .join(cards, cards.c.supplier_id == Supplier.id)
            .where(Supplier.code.in_(supplier_codes), Supplier.is_active)):
        result[code]["cards"] = count
    # Group by manufacturer as part of the same pass. Reconcile retained and
    # skipped rows against each run once, never against every brand separately.
    included = stock_only.is_not(True)
    fields = [
        Supplier.code, SupplierFeed.id.label("feed_id"), SupplierFeed.last_run_at,
        parser.label("parser"), SupplierFeedRun.items_fetched,
        SupplierFeedRun.error_details["husky_b2b_count"].label("quotes"),
        SupplierFeedRun.error_details["excluded_rows"].label("excluded"),
        SupplierProduct.brand, func.count(SupplierProduct.id).label("indexed"),
        func.count(SupplierProduct.id).filter(stock_only).label("extra"),
        func.count(links.c.card_id).filter(included).label("linked"),
    ]
    if detail is not None:
        evidence = (SupplierProduct.stock_qty.is_not(None)
                    | SupplierProduct.attributes["catalog"]["supplier_available"].astext.in_(["true", "false"])
                    | SupplierProduct.attributes["catalog"]["supplier_stock_min"].astext.is_not(None))
        # The importer normalizes single-SKU groups. For older snapshots check
        # the full run as well, never the filtered brand or the linked subset.
        # With many historical runs PostgreSQL can estimate one current row
        # and rescan a grouped LEFT JOIN for every offer. Keep membership
        # independent of the outer query so it can build a hashed set instead.
        family = (SupplierProduct.source_feed_id, SupplierProduct.last_seen_run_id,
                  SupplierProduct.supplier_group_code)
        grouped = (select(*family).correlate(None)
                   .where(SupplierProduct.source_feed_id.is_not(None),
                          SupplierProduct.last_seen_run_id.is_not(None),
                          SupplierProduct.supplier_group_code != '')
                   .group_by(*family).having(func.count() > 1))
        variant = included & tuple_(*family).in_(grouped) & (
            SupplierProduct.attributes["catalog"]["variant_relationship"].astext == "explicit")
        fields.extend([
            func.count(SupplierProduct.id).filter(variant).label("variants"),
            func.count(links.c.card_id).filter(variant).label("linked_variants"),
            func.array_agg(links.c.card_id).filter(variant, links.c.card_id.is_not(None)).label("variant_ids"),
            func.array_agg(SupplierProduct.supplier_group_code.distinct()).filter(variant).label("families"),
            func.bool_or(included & evidence).label("has_stock"),
            func.array_agg(SupplierProduct.id).filter(
                included, SupplierProduct.id.is_not(None), links.c.card_id.is_(None)).label("missing_ids"),
        ])
    query = (
        select(*fields).select_from(SupplierFeed)
        .join(Supplier, Supplier.id == SupplierFeed.supplier_id)
        .join(SupplierFeedRun, and_(SupplierFeedRun.id == SupplierFeed.last_run_id,
                                    SupplierFeedRun.feed_id == SupplierFeed.id))
        .outerjoin(SupplierProduct, and_(SupplierProduct.source_feed_id == SupplierFeed.id,
                                         SupplierProduct.supplier_id == SupplierFeed.supplier_id,
                                         SupplierProduct.last_seen_run_id == SupplierFeedRun.id))
        .outerjoin(links, links.c.offer_id == SupplierProduct.id)
        .where(Supplier.code.in_(supplier_codes), Supplier.is_active,
               SupplierFeed.is_active, SupplierFeed.feed_type == "products", SupplierFeed.code != "stock",
               SupplierFeedRun.status == FeedRunStatus.completed, SupplierFeed.last_run_at.is_not(None))
        .group_by(Supplier.id, SupplierFeed.id, SupplierFeedRun.id, SupplierProduct.brand)
    )
    runs = {}
    for row in await db.execute(query):
        totals = runs.setdefault(row.feed_id, [row, 0, 0, 0])
        totals[1] += row.indexed
        totals[2] += row.extra
        totals[3] += row.linked
        if detail is not None and row.indexed > row.extra:
            detail.variant_cards.update(row.variant_ids or ())
            if row.has_stock and row.parser not in ("husky", "ariga", "sloger"):
                detail.availability.add(row.code)
            targets = ["b2b"] if row.parser == "ariga" else ["feed"]
            if row.parser == "husky" and row.quotes is not None:
                targets.append("b2b")
            for target in targets:
                detail.record(row.code, row.brand, target, row.indexed - row.extra,
                              row.linked, row.missing_ids, variants=row.variants,
                              linked_variants=row.linked_variants,
                              families=((row.feed_id, group) for group in row.families or ()))
    for row, indexed, extra, linked in runs.values():
        supplier = result[row.code]
        observed = row.last_run_at.isoformat()
        if row.parser in ("activent-365", "vertone") and row.excluded:
            totals = supplier["feed"].setdefault("excluded", {})
            for reason, count in row.excluded.items():
                totals[reason] = totals.get(reason, 0) + count
        if row.parser == "ariga":
            _include(supplier["b2b"], "b2b", row.items_fetched, indexed, linked, observed)
            continue
        _include(supplier["feed"], "catalog", row.items_fetched - extra, indexed - extra, linked, observed)
        if row.parser == "husky" and row.quotes is not None:
            _include(supplier["b2b"], "b2b", row.quotes, indexed, linked, observed)
    return result
