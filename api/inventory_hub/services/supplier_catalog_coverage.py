"""Read-only coverage of the latest indexed supplier catalogues by active stock cards."""
from sqlalchemy import and_, case, func, select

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


async def catalog_coverage(db, supplier_codes: set[str]) -> dict[str, dict]:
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
    runs = (
        select(SupplierFeed.supplier_id, SupplierFeed.last_run_at, parser.label("parser"),
               SupplierFeedRun.items_fetched, SupplierFeedRun.error_details["husky_b2b_count"].label("quotes"),
               func.count(SupplierProduct.id).label("indexed"),
               func.count(SupplierProduct.id).filter(stock_only).label("extra"),
               func.count(links.c.card_id).filter(stock_only.is_not(True)).label("linked"))
        .select_from(SupplierFeed)
        .join(SupplierFeedRun, and_(SupplierFeedRun.id == SupplierFeed.last_run_id,
                                    SupplierFeedRun.feed_id == SupplierFeed.id))
        .outerjoin(SupplierProduct, and_(SupplierProduct.source_feed_id == SupplierFeed.id,
                                         SupplierProduct.supplier_id == SupplierFeed.supplier_id,
                                         SupplierProduct.last_seen_run_id == SupplierFeedRun.id))
        .outerjoin(links, links.c.offer_id == SupplierProduct.id)
        .where(SupplierFeed.is_active, SupplierFeed.feed_type == "products", SupplierFeed.code != "stock",
               SupplierFeedRun.status == FeedRunStatus.completed, SupplierFeed.last_run_at.is_not(None))
        .group_by(SupplierFeed.id, SupplierFeedRun.id)
        .subquery()
    )
    query = (
        select(Supplier.code, cards.c.cards, runs)
        .outerjoin(cards, cards.c.supplier_id == Supplier.id)
        .outerjoin(runs, runs.c.supplier_id == Supplier.id)
        .where(Supplier.code.in_(supplier_codes), Supplier.is_active)
    )
    for row in await db.execute(query):
        supplier = result[row.code]
        supplier["cards"] = row.cards or 0
        if row.last_run_at is None:
            continue
        observed = row.last_run_at.isoformat()
        if row.parser == "ariga":
            # The native ARIGA parser accepts complete B2B scrapes only.
            _include(supplier["b2b"], "b2b", row.items_fetched, row.indexed, row.linked, observed)
            continue
        _include(supplier["feed"], "catalog", row.items_fetched - row.extra,
                 row.indexed - row.extra, row.linked, observed)
        if row.parser == "husky" and row.quotes is not None:
            # With B2B enabled Husky indexes only uniquely joined PRODUCTNOs.
            _include(supplier["b2b"], "b2b", row.quotes, row.indexed, row.linked, observed)
    return result
