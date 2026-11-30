"""Authenticated import and review of Atomer invoicing warehouse counts."""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from inventory_hub.access import admin_access, operator_access
from inventory_hub.atomer_inventory_types import AdoptInput, Code, ProfileInput
from inventory_hub.atomer_warehouse_types import WarehousePreview, WarehouseToggle
from inventory_hub.adapters.atomer_warehouse import WarehouseError
from inventory_hub.database import get_session
from inventory_hub.routers.atomer_availability import actor
from inventory_hub.routers.stock_publication import NoStoreRoute
from inventory_hub.services import atomer_inventory as service
from inventory_hub.services import atomer_warehouse_credentials as warehouse_credentials
from inventory_hub.services import atomer_warehouse_sync as warehouse_sync
from inventory_hub.services import atomer_warehouse_worker as warehouse_worker
from inventory_hub.services.atomer_order_credentials import AtomerOrderCredentials
from inventory_hub.services.atomer_inventory_source import InventoryError, MAX_BYTES

router = APIRouter(prefix='/atomer-inventory', tags=['atomer-inventory'], route_class=NoStoreRoute,
                   dependencies=[Depends(operator_access)])


async def call(operation):
    try:
        return await operation
    except (InventoryError, WarehouseError) as error:
        raise HTTPException(error.status, detail={'code': error.code, 'message': error.code}) from None


@router.get('/options')
async def options(db: AsyncSession = Depends(get_session)):
    return await service.options(db)


@router.put('/profiles/{supplier_code}', dependencies=[Depends(admin_access)])
async def configure(supplier_code: Code, payload: ProfileInput, request: Request,
                    db: AsyncSession = Depends(get_session)):
    return await call(service.configure(db, supplier_code, payload, actor(request)))


@router.get('/latest')
async def latest(supplier_code: Code, db: AsyncSession = Depends(get_session)):
    return await service.latest(db, supplier_code)


@router.post('/runs', dependencies=[Depends(admin_access)])
async def prepare(request: Request, supplier_code: Annotated[Code, Form()], request_id: Annotated[UUID, Form()],
                  source_at: Annotated[str, Form(max_length=50)], file: Annotated[UploadFile, File()],
                  db: AsyncSession = Depends(get_session)):
    try:
        return await call(service.prepare(db, request_id, supplier_code, source_at, await file.read(MAX_BYTES + 1),
                                          actor(request)))
    finally:
        await file.close()


@router.get('/runs/{run_id}')
async def page(run_id: UUID, view: Literal['all', 'scope', 'ready', 'unchanged', 'blocked'] = 'scope',
               offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=200)] = 50,
               db: AsyncSession = Depends(get_session)):
    return await call(service.page(db, run_id, offset, limit, view))


@router.post('/runs/{run_id}/all-linked', dependencies=[Depends(admin_access)])
async def all_linked_preview(run_id: UUID, request: Request, db: AsyncSession = Depends(get_session)):
    return await call(service.all_linked_preview(db, run_id, actor(request)))


@router.post('/runs/{run_id}/adopt', dependencies=[Depends(admin_access)])
async def adopt(run_id: UUID, payload: AdoptInput, request: Request, db: AsyncSession = Depends(get_session)):
    return await call(service.adopt(db, run_id, payload, actor(request)))


def credential_status():
    try:
        return warehouse_credentials.read() is not None
    except WarehouseError:
        return False


@router.put('/automation/credentials', dependencies=[Depends(admin_access)])
async def automation_credentials(payload: AtomerOrderCredentials):
    try:
        return warehouse_credentials.save(payload)
    except WarehouseError as error:
        raise HTTPException(error.status, detail={'code': error.code, 'message': error.code}) from None


@router.get('/automation/{supplier_code}')
async def automation_status(supplier_code: Code, db: AsyncSession = Depends(get_session)):
    return await warehouse_sync.status(db, supplier_code, credential_status())


@router.post('/automation/{supplier_code}/preview', dependencies=[Depends(admin_access)])
async def automation_preview(supplier_code: Code, payload: WarehousePreview, request: Request,
                             db: AsyncSession = Depends(get_session)):
    supplier, warehouse, profile, rows = await call(
        warehouse_sync.opening_candidates(db, supplier_code, payload.run_id, payload.codes))
    checkpoint, cards = await call(warehouse_worker.portal(payload.remote_warehouse_id, profile.source_warehouse,
                                                           lambda driver: driver.snapshot()))
    await call(warehouse_sync.prepare(db, supplier, warehouse, profile, rows, payload.remote_warehouse_id,
        checkpoint, cards, payload.expected_revision, actor(request)))
    return await warehouse_sync.status(db, supplier_code, credential_status())


@router.put('/automation/{supplier_code}', dependencies=[Depends(admin_access)])
async def automation_toggle(supplier_code: Code, payload: WarehouseToggle, request: Request,
                            db: AsyncSession = Depends(get_session)):
    if payload.enabled and (not payload.confirmed or not credential_status()):
        raise HTTPException(422, detail={'code': 'atomer_warehouse_confirmation_required'})
    await call(warehouse_sync.switch(db, supplier_code, payload.expected_revision, payload.enabled, actor(request)))
    return await warehouse_sync.status(db, supplier_code, credential_status())
