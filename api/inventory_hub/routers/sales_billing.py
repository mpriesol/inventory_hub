"""Authenticated xTrek invoicing from its current Atomer order data."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from inventory_hub.access import admin_access
from inventory_hub.adapters.atomer_invoice_order import BillingOrderError
from inventory_hub.database import get_session
from inventory_hub.routers.fifo import NoStoreRoute
from inventory_hub.sales_billing_types import BillingProfileInput, BillingSwitch, CreditIssue, InvoiceIssue, InvoicePreview, OrderNumber
from inventory_hub.services import atomer_order_credentials, invoice_archive, sales_billing as service


router = APIRouter(prefix='/atomer-billing', tags=['atomer-billing'], route_class=NoStoreRoute,
                   dependencies=[Depends(admin_access)])


def actor(request):
    principal = getattr(request.state, 'hub_user', None)
    return f"user:{principal['id']}" if principal and principal.get('id') is not None else 'admin-token'


async def call(db, operation, *, commit=False):
    try:
        result = await operation
        if commit:
            await db.commit()
        return result
    except (BillingOrderError, atomer_order_credentials.AtomerOrderCredentialsError,
            invoice_archive.InvoiceArchiveError) as error:
        await db.rollback()
        raise HTTPException(getattr(error, 'status', 409), detail={'code': error.code,
            'known_unapplied': error.code != 'sales_billing_request_conflict'}) from None


@router.get('/settings')
async def settings(db: AsyncSession = Depends(get_session)):
    return await call(db, service.status(db))


@router.put('/settings')
async def configure(payload: BillingProfileInput, request: Request, db: AsyncSession = Depends(get_session)):
    return await call(db, service.configure(db, payload, actor(request)), commit=True)


@router.put('/mode')
async def switch(payload: BillingSwitch, request: Request, db: AsyncSession = Depends(get_session)):
    return await call(db, service.switch(db, payload, actor(request)), commit=True)


@router.get('/orders/{order_number}/invoice')
async def order_invoice(order_number: OrderNumber, db: AsyncSession = Depends(get_session)):
    identifier = await call(db, service.shop_id(db))
    return await service.current_order_invoice(db, identifier, order_number)


@router.post('/preview')
async def preview(payload: InvoicePreview, db: AsyncSession = Depends(get_session)):
    return await call(db, service.preview(db, payload))


@router.post('/issue')
async def issue(payload: InvoiceIssue, request: Request, db: AsyncSession = Depends(get_session)):
    return await call(db, service.issue(db, payload, actor(request)), commit=True)


@router.get('/invoices/{invoice_id}/credit')
async def credit_options(invoice_id: int, db: AsyncSession = Depends(get_session)):
    return await call(db, service.credit_options(db, invoice_id))


@router.post('/invoices/{invoice_id}/credit')
async def credit(invoice_id: int, payload: CreditIssue, request: Request, db: AsyncSession = Depends(get_session)):
    return await call(db, service.credit(db, invoice_id, payload, actor(request)), commit=True)


@router.get('/operations/{request_id}')
async def operation(request_id: UUID, db: AsyncSession = Depends(get_session)):
    identifier = await call(db, service.shop_id(db))
    result = await call(db, service.recover(db, identifier, request_id))
    if result is None:
        raise HTTPException(404, detail={'code': 'sales_billing_operation_not_found'})
    return result

@router.post('/invoices/{invoice_id}/atomer')
async def attach_linked_order(invoice_id: int, request: Request, db: AsyncSession = Depends(get_session)):
    return await call(db, service.link_existing(db, invoice_id, actor(request)), commit=True)


@router.get('/invoices/{invoice_id}/atomer')
async def linked_order(invoice_id: int, db: AsyncSession = Depends(get_session)):
    from inventory_hub.services.xtrek_delivery import note_status
    return await note_status(db, invoice_id)


@router.post('/invoices/{invoice_id}/atomer/check')
async def check_linked_order(invoice_id: int, db: AsyncSession = Depends(get_session)):
    from inventory_hub.services.xtrek_delivery import note_status, verify_again
    await verify_again(db,invoice_id=invoice_id)
    return await note_status(db,invoice_id)


@router.post('/invoices/{invoice_id}/atomer/retry')
async def retry_linked_order(invoice_id: int, request: Request, db: AsyncSession = Depends(get_session)):
    from inventory_hub.services.xtrek_delivery import note_status, resolve_review
    await resolve_review(db, actor(request), invoice_id=invoice_id)
    return await note_status(db,invoice_id)
