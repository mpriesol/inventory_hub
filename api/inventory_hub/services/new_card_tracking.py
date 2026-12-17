"""Start tracking at zero only on genuinely new physical leaves after explicit cutover."""
from fastapi import HTTPException
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncSession

from inventory_hub.db_models import Product
from inventory_hub.services import stock_tracking
from inventory_hub.services.stock_balances import lock_stock_balances
from inventory_hub.services.stock_publication_gate import StockPublicationHoldError
from inventory_hub.settings import settings


def new_card_zero_configured() -> bool:
    return bool(settings.NEW_CARD_ZERO_STOCKTAKE_ID or settings.NEW_CARD_ZERO_WAREHOUSE.strip())


async def _approved_cutover(db, stocktake_id, warehouse_code):
    if not stocktake_id or not warehouse_code:
        raise HTTPException(409, detail={"code": "new_card_cutover_invalid"})
    # Acceptance and restoration both take UPDATE on the stocktake. Check
    # their outcome in a fresh statement after our SHARE lock is granted.
    warehouse = await db.scalar(text("""
        SELECT s.warehouse_id FROM stocktakes s JOIN warehouses w ON w.id=s.warehouse_id
        WHERE s.id=:stocktake AND w.code=:warehouse AND w.is_active
          AND s.closed_at IS NOT NULL AND s.scope->>'kind'='full'
          AND s.scope->>'report_only' IS DISTINCT FROM 'true' AND s.report_saved_at IS NULL
        FOR SHARE OF s,w
    """), {"stocktake": stocktake_id, "warehouse": warehouse_code})
    acceptance = warehouse and await db.scalar(text("""
        SELECT a.id FROM stocktake_acceptances a
        JOIN stocktake_backups b ON b.stocktake_id=a.stocktake_id AND b.acceptance_id=a.id
        WHERE a.stocktake_id=:stocktake AND a.invalidated_at IS NULL
          AND a.require_second AND a.first_approved_at IS NOT NULL
          AND a.first_approved_by LIKE 'user:%' AND a.accepted_by LIKE 'user:%'
          AND a.first_approved_by <> a.accepted_by AND a.accepted_at <= transaction_timestamp()
          AND NOT EXISTS (SELECT FROM stocktake_restores r
                          WHERE r.stocktake_id=a.stocktake_id AND r.approved_at IS NOT NULL)
    """), {"stocktake": stocktake_id})
    if not acceptance:
        raise HTTPException(409, detail={"code": "new_card_cutover_invalid"})
    return warehouse, acceptance


async def add_new_cards(db: AsyncSession, products: list[Product]) -> None:
    """Insert and flush in the caller's transaction. Never accept existing card IDs."""
    if any(p.id is not None or not inspect(p).transient for p in products):
        raise ValueError("new_card_requires_transient_product")
    if not new_card_zero_configured() or all(p.item_type == "service" for p in products):
        db.add_all(products)
        await db.flush()
        return

    # A misconfigured cutover or a warehouse hold must not leave a half-created
    # card behind, even if a batch importer catches the failure and continues.
    async with db.begin_nested():
        warehouse, acceptance = await _approved_cutover(db, settings.NEW_CARD_ZERO_STOCKTAKE_ID,
            settings.NEW_CARD_ZERO_WAREHOUSE.strip())
        db.add_all(products)
        await db.flush()
        ids = {p.id for p in products if p.item_type == "stock"}
        try:
            balances, created = await lock_stock_balances(db, ids, warehouse)
        except StockPublicationHoldError as error:
            raise HTTPException(error.status, detail={"code": error.code}) from None
        if created != ids or any(balance.qty_on_hand for balance in balances.values()):
            raise HTTPException(409, detail={"code": "new_card_balance_exists"})
        for product_id in sorted(ids):
            await stock_tracking.activate(db, balances[product_id], source_type="new_card_zero",
                source_id=str(acceptance), operator_name="system:new_card_zero")
