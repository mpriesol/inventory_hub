"""Authenticated import and review of Atomer invoicing warehouse counts."""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from inventory_hub.access import admin_access, operator_access
from inventory_hub.atomer_inventory_types import AdoptInput, Code, ProfileInput
from inventory_hub.database import get_session
from inventory_hub.routers.atomer_availability import actor
from inventory_hub.routers.stock_publication import NoStoreRoute
from inventory_hub.services import atomer_inventory as service
from inventory_hub.services.atomer_inventory_source import InventoryError, MAX_BYTES

router = APIRouter(prefix='/atomer-inventory', tags=['atomer-inventory'], route_class=NoStoreRoute,
                   dependencies=[Depends(operator_access)])


async def call(operation):
    try:
        return await operation
    except InventoryError as error:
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


@router.post('/runs/{run_id}/adopt', dependencies=[Depends(admin_access)])
async def adopt(run_id: UUID, payload: AdoptInput, request: Request, db: AsyncSession = Depends(get_session)):
    return await call(service.adopt(db, run_id, payload, actor(request)))
