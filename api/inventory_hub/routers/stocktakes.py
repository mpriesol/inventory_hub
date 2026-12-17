"""Operator counts, reviewed stock corrections and audited inventory recovery."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from inventory_hub.access import operator_access
from inventory_hub.database import get_session
from inventory_hub.routers.product_editor import NoStoreRoute
from inventory_hub.routers.mixed_receiving import actor
from inventory_hub.services import stocktake_acceptance as acceptance, stocktake_recovery as recovery, stocktakes as service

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
                  tracking: service.TrackingFilter = 'all',
                  offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=100)] = 25,
                  db: AsyncSession = Depends(get_session)):
    return await service.preview(db, warehouse_id, q, category, offset, limit, tracking)


@router.get('/{identifier}')
async def detail(identifier: UUID, db: AsyncSession = Depends(get_session)):
    return await service.detail(db, identifier)


@router.get('/{identifier}/journal')
async def journal(identifier: UUID, before: Annotated[int | None, Query(gt=0)] = None,
                  limit: Annotated[int, Query(ge=1, le=100)] = 30, db: AsyncSession = Depends(get_session)):
    return await service.journal(db, identifier, before, limit)


@router.post('/{identifier}/events')
async def event(identifier: UUID, body: Annotated[
                    service.Scan | service.Edit | service.DescribeFind | service.ExpectedNote | service.Close |
                    service.Decision | service.CreateSection | service.CloseSection | service.MoveSection,
                    Body(discriminator='action')],
                request: Request, db: AsyncSession = Depends(get_session, scope='function')):
    return await service.apply(db, identifier, body, actor(request))


@router.get('/{identifier}/acceptance')
async def last_review(identifier: UUID, db: AsyncSession = Depends(get_session)):
    return await acceptance.latest(db, identifier)


@router.post('/{identifier}/acceptance/preview')
async def review(identifier: UUID, body: acceptance.Review, request: Request, db: AsyncSession = Depends(get_session)):
    return await acceptance.review(db, identifier, body, actor(request))


@router.post('/{identifier}/acceptance/confirm')
async def accept(identifier: UUID, body: acceptance.Accept, request: Request, db: AsyncSession = Depends(get_session)):
    return await acceptance.accept(db, identifier, body, actor(request))


@router.post('/{identifier}/acceptance/approve')
async def approve(identifier: UUID, body: acceptance.Accept, request: Request, db: AsyncSession = Depends(get_session)):
    return await acceptance.accept(db, identifier, body, actor(request), first=True)


@router.get('/{identifier}/backup')
async def backup(identifier: UUID, db: AsyncSession = Depends(get_session)):
    return await recovery.backup(db, identifier)


@router.post('/{identifier}/restore/preview')
async def restore_preview(identifier: UUID, body: service.Command, request: Request, db: AsyncSession = Depends(get_session)):
    return await recovery.review_restore(db, identifier, body.request_id, actor(request))


@router.post('/{identifier}/restore/confirm')
async def restore(identifier: UUID, body: acceptance.Accept, request: Request, db: AsyncSession = Depends(get_session)):
    return await recovery.confirm_restore(db, identifier, body, actor(request))
