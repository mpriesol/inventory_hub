"""Operator-only local edits with safe validation and durable save recovery."""
from typing import Annotated, Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession
from inventory_hub.access import operator_access
from inventory_hub.database import get_session
from inventory_hub.product_editor_types import ProductEditorSaveRequest, ProductCardCreateRequest
from inventory_hub.services import product_editor as service


class NoStoreRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()
        async def handler(request):
            try:
                response = await original(request)
            except HTTPException as error:
                error.headers = {**(error.headers or {}), "Cache-Control": "no-store"}
                raise
            except RequestValidationError:
                response = JSONResponse(status_code=422, content={"detail": {"code": "product_editor_invalid_request",
                                                                            "message": "product_editor_invalid_request"}})
            response.headers["Cache-Control"] = "no-store"
            return response
        return handler


router = APIRouter(prefix="/product-editor", tags=["product-editor"], route_class=NoStoreRoute,
                   dependencies=[Depends(operator_access)])
WarehouseCode = Annotated[str | None, Query(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,49}$")]


async def _call(operation):
    try:
        return await operation
    except service.EditorError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.code,
            **({"reasons": error.reasons} if error.reasons else {}),
            **({"candidate_product_ids": error.candidate_product_ids} if error.candidate_product_ids else {})}) from None


@router.get("/options")
async def options(db: AsyncSession = Depends(get_session)):
    return await _call(service.options(db))


@router.get("/products")
async def products(q: Annotated[str, Query(max_length=200)] = "", brand: Annotated[str | None, Query(max_length=100)] = None,
    shop_code: Annotated[str | None, Query(pattern=r"^[a-z0-9][a-z0-9_-]{0,49}$")] = None,
    warehouse_code: WarehouseCode = None, page: Annotated[int, Query(ge=1, le=1000000)] = 1,
    page_size: Annotated[int, Query(ge=25, le=100)] = 50, sort: Literal["group_sku", "sku", "name"] = "group_sku",
    stock_scope: Literal["all", "confirmed", "unconfirmed", "in_stock"] = "all",
    activity: Literal["all", "active", "inactive"] = "all",
    supplier_link: Literal["all", "linked", "unlinked"] = "all",
    availability_override: Literal["all", "manual", "automatic"] = "all",
    direction: Literal["asc", "desc"] = "asc", db: AsyncSession = Depends(get_session)):
    if page_size not in (25, 50, 100):
        raise HTTPException(422, detail={"code": "product_editor_invalid_request", "message": "product_editor_invalid_request"})
    return await _call(service.list_products(db, q=q, brand=brand, shop_code=shop_code, warehouse_code=warehouse_code,
        page=page, page_size=page_size, sort=sort, direction=direction, stock_scope=stock_scope,
        activity=activity, supplier_link=supplier_link, availability_override=availability_override))


@router.post("/products")
async def create_product(payload: ProductCardCreateRequest, request: Request, db: AsyncSession = Depends(get_session)):
    user = getattr(request.state, "hub_user", None)
    actor = f"user:{user['id']}" if user and user.get("id") is not None else "operator-token"
    return await _call(service.create_card(db, payload, actor=actor))


@router.get("/products/resolve")
async def resolve_product(sku: Annotated[str, Query(min_length=1, max_length=100)],
    warehouse_code: WarehouseCode = None, db: AsyncSession = Depends(get_session)):
    return await _call(service.detail_by_sku(db, sku, warehouse_code=warehouse_code))


@router.get("/products/{product_id}")
async def product(product_id: int, warehouse_code: WarehouseCode = None, db: AsyncSession = Depends(get_session)):
    return await _call(service.card_detail(db, product_id, warehouse_code=warehouse_code))


@router.post("/save")
async def save(payload: ProductEditorSaveRequest, db: AsyncSession = Depends(get_session)):
    return await _call(service.save(db, payload))


@router.get("/saves/{request_id}")
async def saved(request_id: UUID, db: AsyncSession = Depends(get_session)):
    return await _call(service.get_save(db, str(request_id)))


# Publication is explicit and selected-field only; ordinary save remains local.
from inventory_hub.product_editor_types import PublicationPreviewRequest, PublicationSendRequest, PublicationResolveRequest
from inventory_hub.services import product_publication


@router.post("/products/{product_id}/publication/preview")
async def publication_preview(product_id: int, payload: PublicationPreviewRequest, db: AsyncSession = Depends(get_session)):
    return await _call(product_publication.preview(db, product_id, payload))


@router.get("/products/{product_id}/price-overview")
async def price_overview(product_id: int, warehouse_code: str | None = None, db: AsyncSession = Depends(get_session)):
    from inventory_hub.services import stock_card_prices
    return await _call(stock_card_prices.overview(db, product_id, warehouse_code))


@router.get("/products/{product_id}/publications")
async def publications(product_id: int, db: AsyncSession = Depends(get_session)):
    return await _call(product_publication.history(db, product_id))


@router.get("/products/{product_id}/availability-status")
async def availability_status(product_id: int, db: AsyncSession = Depends(get_session)):
    from inventory_hub.services import product_availability_history
    return await _call(product_availability_history.status(db, product_id))


@router.get("/publications/{publication_id}")
async def publication(publication_id: UUID, db: AsyncSession = Depends(get_session)):
    return await _call(product_publication.get(db, str(publication_id)))


@router.post("/publications/{publication_id}/send")
async def publication_send(publication_id: UUID, payload: PublicationSendRequest, db: AsyncSession = Depends(get_session)):
    return await _call(product_publication.send(db, str(publication_id)))


@router.post("/publications/{publication_id}/resolve")
async def publication_resolve(publication_id: UUID, payload: PublicationResolveRequest, db: AsyncSession = Depends(get_session)):
    return await _call(product_publication.resolve(db, str(publication_id), payload))


@router.post("/products/{product_id}/refresh-attributes")
async def refresh_attributes(product_id: int, db: AsyncSession = Depends(get_session)):
    return await _call(product_publication.refresh_attributes(db, product_id))
