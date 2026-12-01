"""Operator-only physical counts. No stock or shop publication from this route."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from inventory_hub.access import operator_access
from inventory_hub.database import get_session
from inventory_hub.routers.product_editor import NoStoreRoute
from inventory_hub.routers.mixed_receiving import actor
from inventory_hub.services import stocktakes as service

router = APIRouter(prefix='/stocktakes', tags=['stocktakes'], route_class=NoStoreRoute,
                   dependencies=[Depends(operator_access)])


@router.get('')
async def history(db: AsyncSession = Depends(get_session)):
    return await service.list_sessions(db)


@router.post('')
async def create(body: service.Create, request: Request, db: AsyncSession = Depends(get_session)):
    return await service.create(db, body, actor(request))


@router.get('/categories')
async def categories(warehouse_id: Annotated[int, Query(gt=0)], db: AsyncSession = Depends(get_session)):
    return await service.categories(db, warehouse_id)


@router.get('/preview')
async def preview(warehouse_id: Annotated[int, Query(gt=0)], q: Annotated[str, Query(max_length=200)] = '',
                  category: Annotated[str | None, Query(max_length=255)] = None,
                  offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=100)] = 25,
                  db: AsyncSession = Depends(get_session)):
    return await service.preview(db, warehouse_id, q, category, offset, limit)


@router.get('/{identifier}')
async def detail(identifier: UUID, db: AsyncSession = Depends(get_session)):
    return await service.detail(db, identifier)


@router.post('/{identifier}/events')
async def event(identifier: UUID, body: Annotated[service.Scan | service.Edit | service.Close, Body(discriminator='action')],
                request: Request, db: AsyncSession = Depends(get_session)):
    return await service.apply(db, identifier, body, actor(request))
