"""One durable parent-target claim shared by AI, manual and FIFO cost publishers.

Call immediately before recording a sending intent and commit that intent in
the same transaction. The shared identity lock serializes the publication checks
and claim; sending/uncertain rows keep the fence after the transaction exits.
"""
from sqlalchemy import func, or_, select, text

from inventory_hub.ai_content_models import AiJob
from inventory_hub.db_models import Shop
from inventory_hub.db_models_ext import ShopProduct
from inventory_hub.product_editor_models import AtomerVariantRepair, ProductEditorPublication
from inventory_hub.stock_sync_models import StockSyncItem, StockSyncSettings
from inventory_hub.fifo_cost_models import FifoCostPublication
from inventory_hub.services.catalog import CatalogError
from inventory_hub.services.product_identity import IDENTITY_WRITE_LOCK


async def require_target_available(db, shop_code, parent_code, *, publication_id=None, ai_job_id=None, fifo_publication_id=None, availability=False, availability_product_id=None):
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": IDENTITY_WRITE_LOCK})
    if shop_code == "xtrek":
        inflight = select(AtomerVariantRepair.id).where(
            func.lower(AtomerVariantRepair.parent_code) == parent_code.lower(),
            AtomerVariantRepair.state.in_(("sending", "uncertain", "deferred")))
        if await db.scalar(inflight.limit(1)) is not None:
            raise CatalogError("merchandising_target_inflight", "Verify the pending Atomer variant repair first.", 409)
    if availability:
        if publication_id is None:
            from inventory_hub.services.supplier_availability_publication import owns_target
            if await owns_target(db, shop_code, parent_code):
                raise CatalogError('supplier_availability_managed_by_supplier', 'Supplier synchronization owns availability for this product.', 409)
        mappings = select(ShopProduct.id).where(ShopProduct.shop_id == StockSyncSettings.shop_id,
            ShopProduct.is_listed.is_(True),
            func.lower(func.coalesce(func.nullif(ShopProduct.parent_code, ''), ShopProduct.external_code)) == parent_code.lower(),
            func.stock_sync_in_supplier_scope(StockSyncSettings.supplier_code, ShopProduct.product_id))
        if availability_product_id is not None:
            # The supplier publisher verifies an exact leaf. Other variants on a
            # shared POS parent need only the transient parent write fence below.
            mappings = mappings.where(ShopProduct.product_id == availability_product_id)
        owned = await db.scalar(select(StockSyncSettings.shop_id).join(Shop, Shop.id == StockSyncSettings.shop_id)
            .where(Shop.code == shop_code, StockSyncSettings.authorized.is_(True),
                   or_(StockSyncSettings.supplier_code.is_(None), mappings.exists())).limit(1))
        pending_parent = StockSyncItem.target['parent_code'].astext
        pending_stock = await db.scalar(select(StockSyncItem.id).join(Shop, Shop.id == StockSyncItem.shop_id)
            .where(Shop.code == shop_code, StockSyncItem.status.in_(("sending", "uncertain")),
                   or_(pending_parent.is_(None), func.lower(pending_parent) == parent_code.lower())).limit(1))
        if owned is not None or pending_stock is not None:
            raise CatalogError("ai_availability_managed_by_stock",
                "Stock synchronization owns this shop's availability. Exclude availability from the AI update.", 409)
    # Parent scope is deliberately conservative: a POS umbrella is not a
    # canonical product family, but concurrent PUTs still share its remote row.
    publications = select(ProductEditorPublication.id).join(Shop, Shop.id == ProductEditorPublication.shop_id).where(
        Shop.code == shop_code,
        func.lower(ProductEditorPublication.document["identity"]["parent_code"].astext) == parent_code.lower(),
        ProductEditorPublication.state.in_(("sending", "uncertain")),
    )
    if publication_id is not None:
        publications = publications.where(ProductEditorPublication.id != publication_id)
    jobs = select(AiJob.id).where(
        AiJob.context["shop"].astext == shop_code,
        func.lower(AiJob.context["code"].astext) == parent_code.lower(),
        AiJob.context["update_preview"]["state"].astext.in_(("sending", "uncertain")),
    )
    if ai_job_id is not None:
        jobs = jobs.where(AiJob.id != ai_job_id)
    fifo_costs = select(FifoCostPublication.id).join(Shop, Shop.id == FifoCostPublication.shop_id).where(
        Shop.code == shop_code, FifoCostPublication.kind == "product",
        func.lower(FifoCostPublication.document["identity"]["parent_code"].astext) == parent_code.lower(),
        FifoCostPublication.status.in_(("sending", "uncertain")),
    )
    if fifo_publication_id is not None:
        fifo_costs = fifo_costs.where(FifoCostPublication.id != fifo_publication_id)
    if (await db.scalar(publications.limit(1)) is not None or await db.scalar(jobs.limit(1)) is not None
            or await db.scalar(fifo_costs.limit(1)) is not None):
        raise CatalogError("merchandising_target_inflight",
            "Another update of this shop product is sending or unresolved. Resolve its original request first.", 409)


async def require_availability_authority_available(db, shop_code, *, supplier_code=None):
    """Claim stock ownership before any shop/warehouse locks; commit with settings."""
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": IDENTITY_WRITE_LOCK})
    from inventory_hub.services.supplier_availability_publication import policies
    if any(policy['shop_code'] == shop_code and (supplier_code is None or supplier_code == owner)
           for owner, policy, _ in policies()):
        raise CatalogError('supplier_availability_publication_enabled', 'Disable supplier availability publication before assigning overlapping stock authority.', 409)
    pending = await db.scalar(select(AiJob.id).where(
        AiJob.context["shop"].astext == shop_code,
        AiJob.context["update_preview"]["fields"].contains(["availability"]),
        AiJob.context["update_preview"]["state"].astext.in_(("sending", "uncertain")),
    ).limit(1))
    if pending is not None:
        raise CatalogError("stock_sync_ai_availability_inflight",
            "An AI availability update is sending or unresolved. Resolve its original request before assigning stock authority.", 409)

async def require_scoped_stock_target_available(db, shop, parent_code):
    """A newly linked supplier card must also wait for prior remote intents."""
    parent = parent_code.lower()
    editing = select(ProductEditorPublication.id).where(
        ProductEditorPublication.shop_id == shop.id,
        func.lower(ProductEditorPublication.document['identity']['parent_code'].astext) == parent,
        ProductEditorPublication.state.in_(('sending', 'uncertain')),
    )
    ai = select(AiJob.id).where(AiJob.context['shop'].astext == shop.code,
        func.lower(AiJob.context['code'].astext) == parent,
        AiJob.context['update_preview']['fields'].contains(['availability']),
        AiJob.context['update_preview']['state'].astext.in_(('sending', 'uncertain')))
    if await db.scalar(editing.limit(1)) is not None or await db.scalar(ai.limit(1)) is not None:
        raise CatalogError('merchandising_target_inflight', 'Resolve the pending product update first.', 409)
