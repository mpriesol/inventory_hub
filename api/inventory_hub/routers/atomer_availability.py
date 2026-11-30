"""Atomer previews, CSV downloads and explicit outbound delivery."""

import hashlib
import re
from pydantic import BaseModel, Field, StrictBool
from typing import Annotated, Literal
from uuid import UUID
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    UploadFile,
    File,
    Form,
    Response,
    Request,
)
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from inventory_hub.access import admin_access, operator_access
from inventory_hub.database import get_session
from inventory_hub.routers.stock_publication import NoStoreRoute
from inventory_hub.atomer_availability_types import Configure, RunInput, ExportInput, EditInput, RowFilter, ReviewView, ReceiptQuantityInput, FeedAccessInput
from inventory_hub.services import atomer_catalog_opening, atomer_availability as service, atomer_daily_feed as feed, xtrek_delivery as delivery

router = APIRouter(
    prefix="/atomer-availability",
    tags=["atomer-availability"],
    route_class=NoStoreRoute,
    dependencies=[Depends(operator_access)],
)


feed_router = APIRouter(tags=["atomer-availability"], route_class=NoStoreRoute)
feed_basic = HTTPBasic(auto_error=False, realm="Atomer Northfinder")


def feed_auth_required():
    return HTTPException(401, detail={"code": "atomer_feed_access_required"},
                         headers={"WWW-Authenticate": 'Basic realm="Atomer Northfinder"'})


def feed_digest(credentials: HTTPBasicCredentials | None = Depends(feed_basic)):
    if (not credentials or credentials.username != feed.USERNAME
            or not re.fullmatch(r"[a-zA-Z0-9_-]{64}", credentials.password)):
        raise feed_auth_required()
    return hashlib.sha256(credentials.password.encode("ascii")).hexdigest()


@feed_router.get(feed.FEED_PATH)
async def daily_northfinder_csv(credential: str = Depends(feed_digest), db: AsyncSession = Depends(get_session)):
    try:
        return csv_response(await feed.download(db, credential))
    except service.ExportError as error:
        if error.status == 401:
            raise feed_auth_required() from None
        raise HTTPException(error.status, detail={"code": error.code}) from None


async def call(operation):
    try:
        return await operation
    except service.ExportError as error:
        raise HTTPException(
            error.status,
            detail={"code": error.code, "message": error.code, "known_unapplied": True},
        ) from None


@router.get("/overview")
async def overview(db: AsyncSession = Depends(get_session)):
    from inventory_hub.services.xtrek_overview import overview as read_overview
    return await call(read_overview(db))


@router.get("/options")
async def options(db: AsyncSession = Depends(get_session)):
    return await call(service.options(db))


@router.post("/configure", dependencies=[Depends(admin_access)])
async def configure(payload: Configure, db: AsyncSession = Depends(get_session)):
    return await call(service.configure(db, payload))


@router.post("/source/admin", dependencies=[Depends(admin_access)])
async def upload_admin(
    file: UploadFile = File(...),
    complete: bool = Form(False),
    db: AsyncSession = Depends(get_session),
):
    raw = await file.read(service.MAX_SOURCE + 1)
    try:
        return await call(service.upload_admin(db, raw, complete))
    except (ValueError, TypeError):
        raise HTTPException(
            422,
            detail={
                "code": "atomer_availability_invalid_admin",
                "message": "atomer_availability_invalid_admin",
            },
        ) from None


@router.post("/runs")
async def enqueue(payload: RunInput, request: Request, db: AsyncSession = Depends(get_session)):
    return await call(service.enqueue(db, payload, actor=actor(request)))


@router.get("/runs")
async def list_runs(receiving_batch_id: UUID | None = None, db: AsyncSession = Depends(get_session)):
    return await call(service.list_runs(db, receiving_batch_id=str(receiving_batch_id) if receiving_batch_id else None))


@router.get("/runs/{run_id}")
async def get_run(
    run_id: UUID,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    view: ReviewView = "all",
    search: Annotated[str, Query(max_length=255)] = "",
    kind: Literal["all", "parent", "variant", "standalone"] = "all",
    status: Literal["all", "changed", "unchanged", "context", "blocked", "unmatched"] = "all",
    visibility: Literal["all", "visible", "hidden", "unknown"] = "all",
    current_visibility: Literal["all", "visible", "hidden", "unknown"] = "all",
    proposed_visibility: Literal["all", "visible", "hidden", "unknown"] = "all",
    availability: Annotated[str | None, Query(max_length=100)] = None,
    current_availability: Annotated[str | None, Query(max_length=100)] = None,
    proposed_availability: Annotated[str | None, Query(max_length=100)] = None,
    include_in_export: bool | None = None,
    manual_override: bool | None = None,
    sort: Literal["code", "name", "sku", "ean", "current_availability", "proposed_availability",
                  "current_visibility", "proposed_visibility", "qty_available", "status",
                  "include_in_export", "manual_override"] = "code",
    direction: Literal["asc", "desc"] = "asc",
    db: AsyncSession = Depends(get_session),
):
    filters = RowFilter(view=view, search=search, kind=kind, status=status, visibility=visibility,
                        current_visibility=current_visibility, proposed_visibility=proposed_visibility,
                        availability=availability, current_availability=current_availability,
                        proposed_availability=proposed_availability,
                        include_in_export=include_in_export, manual_override=manual_override)
    return await call(service.get_run(db, str(run_id), offset, limit, filters=filters, sort=sort, direction=direction))


def actor(request):
    user = getattr(request.state, "hub_user", None)
    return f"user:{user['id']}" if user and user.get("id") is not None else "operator-token"


@router.post("/northfinder-feed/access", dependencies=[Depends(admin_access)])
async def configure_northfinder_feed(payload: FeedAccessInput, request: Request, db: AsyncSession = Depends(get_session)):
    return await call(feed.configure_access(db, payload, actor(request)))


class OpeningInput(BaseModel):
    expected_revision: int = Field(strict=True, ge=1)


@router.post("/runs/{run_id}/opening", dependencies=[Depends(admin_access)])
async def adopt_opening(run_id: UUID, payload: OpeningInput, request: Request, db: AsyncSession = Depends(get_session)):
    return await call(atomer_catalog_opening.adopt(db, str(run_id), payload.expected_revision, actor(request)))


@router.get("/products/{product_id}/opening")
async def product_opening(product_id: int, warehouse: str | None = None, db: AsyncSession = Depends(get_session)):
    return await call(atomer_catalog_opening.product(db, product_id, warehouse))


@router.post("/runs/{run_id}/edit")
async def edit(run_id: UUID, payload: EditInput, request: Request, db: AsyncSession = Depends(get_session)):
    return await call(service.edit(db, str(run_id), payload, actor=actor(request)))


@router.get("/runs/{run_id}/edits/{request_id}")
async def edit_result(run_id: UUID, request_id: UUID, db: AsyncSession = Depends(get_session)):
    return await call(service.get_edit(db, str(run_id), str(request_id)))


@router.post("/runs/{run_id}/export")
async def export(
    run_id: UUID, payload: ExportInput, request: Request, db: AsyncSession = Depends(get_session)
):
    return await call(service.export(db, str(run_id), payload, actor=actor(request)))


@router.get("/runs/{run_id}/download")
async def download(run_id: UUID, db: AsyncSession = Depends(get_session)):
    return csv_response(await call(service.download(db, str(run_id))))


@router.post("/runs/{run_id}/receipt-quantities")
async def receipt_quantities(run_id: UUID, payload: ReceiptQuantityInput, db: AsyncSession = Depends(get_session)):
    return csv_response(await call(service.receipt_quantities(db, str(run_id), payload)))


def csv_response(file):
    content, filename, checksum = file
    return Response(
        content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-SHA256": checksum,
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


class DirectSettings(BaseModel):
    revision: int = Field(ge=0)
    daily: StrictBool


@router.get('/delivery/settings')
async def delivery_settings(db: AsyncSession = Depends(get_session)):
    return await delivery.settings(db)


@router.put('/delivery/settings', dependencies=[Depends(admin_access)])
async def delivery_config(cfg: DirectSettings, request: Request, db: AsyncSession = Depends(get_session)):
    return await call(delivery.configure(db,cfg.revision,cfg.daily,actor(request)))


@router.get('/runs/{run_id}/delivery')
async def delivery_status(run_id: UUID, db: AsyncSession = Depends(get_session)):
    return await delivery.catalog_status(db,str(run_id))


class DirectRun(BaseModel):
    expected_revision: int | None = Field(default=None, ge=1)


@router.post('/runs/{run_id}/delivery', dependencies=[Depends(admin_access)])
async def queue_delivery(run_id: UUID, payload: DirectRun, request: Request, db: AsyncSession = Depends(get_session)):
    return await call(delivery.queue_catalog(db,str(run_id),actor(request),revision=payload.expected_revision))


@router.post('/runs/{run_id}/delivery/check', dependencies=[Depends(admin_access)])
async def check_delivery(run_id: UUID, db: AsyncSession = Depends(get_session)):
    await delivery.verify_again(db,run_id=str(run_id))
    return await delivery.catalog_status(db,str(run_id))


class CloseDelivery(BaseModel):
    target: str = Field(min_length=1,max_length=255)


@router.post('/runs/{run_id}/delivery/close', dependencies=[Depends(admin_access)])
async def close_delivery(run_id: UUID, body: CloseDelivery, request: Request, db: AsyncSession = Depends(get_session)):
    await delivery.resolve_review(db,actor(request),run_id=str(run_id),target=body.target)
    return await delivery.catalog_status(db,str(run_id))
