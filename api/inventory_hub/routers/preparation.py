"""Operator-only inventory preparation, separate from stock operations."""
from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from inventory_hub.access import operator_access
from inventory_hub.database import get_session
from inventory_hub.routers.mixed_receiving import actor
from inventory_hub.services import preparation as service

router = APIRouter(prefix="/priprava", tags=["Preparation"], dependencies=[Depends(operator_access)])


@router.get("")
async def schedule(db: AsyncSession = Depends(get_session)):
    return await service.snapshot(db)


@router.post("/events")
async def record(body: service.Command, request: Request,
                 db: AsyncSession = Depends(get_session, scope="function")):
    return await service.apply(db, body, actor(request))
