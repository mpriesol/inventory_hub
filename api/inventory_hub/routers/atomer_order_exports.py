"""Private read-only Atomer order reports, with separate access to customer XML."""
import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from fastapi.routing import APIRoute
from pydantic import StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from inventory_hub.access import admin_access, operator_access
from inventory_hub.atomer_order_export_types import (
    CredentialStatus, ExportSettings, ExportSettingsInput, OrderComparisonPage, OrderExportRequest, OrderExportRun, OrderItemPage, RunHistory,
)
from inventory_hub.database import get_session
from inventory_hub.routers.atomer_availability import actor
from inventory_hub.services import atomer_order_comparison, atomer_order_credentials as credentials
from inventory_hub.services import atomer_order_exports as exports, atomer_order_items

MAX_REQUEST_BYTES = 16 * 1024
PRIVATE_HEADERS = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'}


def private_error(status, code):
    return HTTPException(status, detail={'code': code, 'message': code}, headers=dict(PRIVATE_HEADERS))


class PrivateOrderExportRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request):
            try:
                if request.method in ('PUT', 'POST'):
                    received = 0
                    receive = request.receive

                    async def bounded_receive():
                        nonlocal received
                        message = await receive()
                        received += len(message.get('body', b''))
                        if received > MAX_REQUEST_BYTES:
                            raise private_error(413, 'atomer_order_request_too_large')
                        return message

                    request = Request(request.scope, receive=bounded_receive)
                response = await original(request)
            except RequestValidationError:
                # FastAPI validation details can contain both raw login fields.
                raise private_error(422, 'atomer_order_request_invalid') from None
            except ResponseValidationError:
                raise private_error(500, 'atomer_order_result_invalid') from None
            except (exports.OrderExportError, credentials.AtomerOrderCredentialsError) as error:
                raise private_error(error.status, error.code) from None
            except HTTPException as error:
                error.headers = {**(error.headers or {}), **PRIVATE_HEADERS}
                raise
            response.headers.update(PRIVATE_HEADERS)
            return response
        return handler


router = APIRouter(prefix='/atomer-order-exports', tags=['atomer-order-exports'], route_class=PrivateOrderExportRoute,
                   dependencies=[Depends(operator_access)])


@router.get('/settings', response_model=ExportSettings)
async def settings(db: AsyncSession = Depends(get_session)):
    return await exports.options(db)


@router.put('/settings', response_model=ExportSettings, dependencies=[Depends(admin_access)])
async def configure(payload: ExportSettingsInput, request: Request, db: AsyncSession = Depends(get_session)):
    return await exports.configure(db, expected_revision=payload.expected_revision, enabled=payload.enabled,
                                   actor=actor(request))


@router.put('/credentials', response_model=CredentialStatus, dependencies=[Depends(admin_access)])
def save_credentials(payload: credentials.AtomerOrderCredentials):
    return credentials.save(payload)


@router.post('/runs', status_code=202, response_model=OrderExportRun)
async def queue(payload: OrderExportRequest, request: Request, db: AsyncSession = Depends(get_session)):
    return await exports.enqueue(db, request_id=payload.request_id, trigger=payload.trigger, window=payload.window,
                                 receipt_run_id=payload.receipt_run_id, actor=actor(request))


@router.get('/runs', response_model=RunHistory)
async def history(receipt_run_id: UUID | None = None, db: AsyncSession = Depends(get_session)):
    return await exports.list_runs(db, receipt_run_id=receipt_run_id)


@router.get('/runs/{run_id}', response_model=OrderExportRun)
async def detail(run_id: UUID, db: AsyncSession = Depends(get_session)):
    return await exports.get_run(db, run_id)


ItemCode = Annotated[str, StringConstraints(min_length=1, max_length=100, pattern=r'^[^\x00-\x1f\x7f]+$')]


@router.get('/runs/{run_id}/items', response_model=OrderItemPage)
async def order_items(run_id: UUID, code: Annotated[list[ItemCode] | None, Query(max_length=100)] = None,
                      order_number: Annotated[ItemCode | None, Query()] = None,
                      offset: Annotated[int, Query(ge=0)] = 0,
                      limit: Annotated[int, Query(ge=1, le=200)] = 50, db: AsyncSession = Depends(get_session)):
    return await atomer_order_items.page(db, run_id, codes=code or [], offset=offset, limit=limit, order_number=order_number)


@router.get('/runs/{run_id}/comparison', response_model=OrderComparisonPage)
async def compare(run_id: UUID, offset: Annotated[int, Query(ge=0)] = 0,
                  limit: Annotated[int, Query(ge=1, le=100)] = 50, db: AsyncSession = Depends(get_session)):
    return await atomer_order_comparison.page(db, run_id, offset=offset, limit=limit)


@router.get('/runs/{run_id}/original', dependencies=[Depends(admin_access)])
async def original_xml(run_id: UUID, db: AsyncSession = Depends(get_session)):
    content, filename, checksum = await exports.download(db, run_id)
    if not re.fullmatch(r'[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,160}\.xml', filename):
        filename = f'atomer-orders-{run_id}.xml'
    if not re.fullmatch(r'[a-f0-9]{64}', checksum):
        raise private_error(500, 'atomer_order_result_invalid')
    return Response(content, media_type='application/xml', headers={
        'Content-Disposition': f'attachment; filename="{filename}"', 'X-Content-SHA256': checksum,
        'Content-Security-Policy': "default-src 'none'; sandbox",
    })
