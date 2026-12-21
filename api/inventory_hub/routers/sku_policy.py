"""Authenticated brand registry and read-only shared SKU preview."""
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from inventory_hub.access import operator_access
from inventory_hub.database import get_session
from inventory_hub.routers.product_editor import NoStoreRoute
from inventory_hub.sku_policy_types import BrandAliasCreate, BrandCreate, BrandRemove, BrandUpdate, SkuPreviewRequest
from inventory_hub.sku_migration_types import SkuMigrationPreviewRequest
from inventory_hub.services import sku_policy as service


router = APIRouter(prefix="/sku-policy", tags=["sku-policy"], route_class=NoStoreRoute,
                   dependencies=[Depends(operator_access)])


def _actor(request):
    user = getattr(request.state, "hub_user", None)
    return f"user:{user['id']}" if user and user.get("id") is not None else "operator-token"


async def _call(operation):
    try:
        return await operation
    except service.SkuPolicyError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.code,
            "reasons": error.reasons, "candidate_product_ids": error.candidate_product_ids}) from None


@router.get("/brands")
async def brands(include_archived: bool = False, db: AsyncSession = Depends(get_session)):
    return await _call(service.list_brands(db, include_archived=include_archived))


@router.post("/brands")
async def create_brand(payload: BrandCreate, request: Request, db: AsyncSession = Depends(get_session)):
    result = await _call(service.create_brand(db, payload, actor=_actor(request)))
    await db.commit()
    return result


@router.put("/brands/{brand_id}")
async def update_brand(brand_id: int, payload: BrandUpdate, request: Request, db: AsyncSession = Depends(get_session)):
    result = await _call(service.update_brand(db, brand_id, payload, actor=_actor(request)))
    await db.commit()
    return result


@router.post("/brands/{brand_id}/remove")
async def remove_brand(brand_id: int, payload: BrandRemove, db: AsyncSession = Depends(get_session)):
    result = await _call(service.remove_brand(db, brand_id, payload.expected))
    await db.commit()
    return result


@router.post("/brands/{brand_id}/restore")
async def restore_brand(brand_id: int, payload: BrandRemove, db: AsyncSession = Depends(get_session)):
    result = await _call(service.restore_brand(db, brand_id, payload.expected))
    await db.commit()
    return result


@router.post("/brands/{brand_id}/aliases")
async def add_alias(brand_id: int, payload: BrandAliasCreate, request: Request,
                    db: AsyncSession = Depends(get_session)):
    result = await _call(service.add_brand_alias(db, brand_id, payload, actor=_actor(request)))
    await db.commit()
    return result


@router.post("/preview")
async def preview(payload: SkuPreviewRequest, db: AsyncSession = Depends(get_session)):
    return await _call(service.preview_sku(db, payload.sku_identity, barcodes=payload.barcodes,
        supplier_id=payload.supplier_id, supplier_sku=payload.supplier_sku,
        expected_product_id=payload.expected_product_id, sku=payload.sku, item_type=payload.item_type))


@router.get("/dependencies")
async def sku_dependencies(product_id: list[int] = Query(min_length=1, max_length=20),
                           db: AsyncSession = Depends(get_session)):
    from inventory_hub.services import sku_migration
    if any(pid < 1 or pid > 9223372036854775807 for pid in product_id):
        raise HTTPException(422, detail={"code": "invalid_product_id"})
    return await sku_migration.dependencies(db, sorted(set(product_id)))


@router.post("/migration-preview")
async def migration_preview(payload: SkuMigrationPreviewRequest, db: AsyncSession = Depends(get_session)):
    from inventory_hub.services import sku_migration
    return await _call(sku_migration.preview(db, payload))
