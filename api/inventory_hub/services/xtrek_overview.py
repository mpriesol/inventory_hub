"""Operational state for the xTrek workspace without exposing credentials or buyer data."""
from sqlalchemy import select, func
from inventory_hub.adapters.atomer_invoice_order import BillingOrderError
from inventory_hub.atomer_availability_models import AtomerAvailabilityRun as Run
from inventory_hub.atomer_inventory_models import AtomerInventoryProfile as Profile
from inventory_hub.atomer_warehouse_models import AtomerWarehouseSync as Sync, AtomerWarehouseEvent as Event
from inventory_hub.db_models import Supplier
from inventory_hub.services import atomer_availability as availability, atomer_order_exports, sales_billing, xtrek_delivery


async def overview(db):
    cfg = await availability.options(db)
    latest = (await db.execute(availability.metadata_query().where(
        Run.receiving_batch_id.is_(None), Run.product_ids.is_(None), Run.status == 'exported'
    ).order_by(Run.completed_at.desc(), Run.id.desc()).limit(1))).first()
    exported = availability.dto(latest) if latest else None
    if latest and 'unconfirmed' not in exported['summary']:
        # Older snapshots predate the compact observation count.
        exported['summary'] = (await availability.get_run(db, latest.id, limit=1))['summary']
    review = (await db.execute(availability.metadata_query().where(
        Run.receiving_batch_id.is_(None), Run.product_ids.is_(None), Run.status.in_(("ready", "exported"))
    ).order_by(Run.created_at.desc(), Run.id.desc()).limit(1))).first()
    pending = availability.dto(review)["summary"].get("unconfirmed") if review else None
    movements = select(func.max(Event.updated_at)).where(
        Event.supplier_id == Supplier.id, Event.status == 'applied').correlate(Supplier).scalar_subquery()
    profiles = (await db.execute(select(Supplier.code, Supplier.name, Sync.enabled, Sync.last_checked_at,
        movements.label('last_movement_at')).join(Profile, Profile.supplier_id == Supplier.id)
        .outerjoin(Sync, Sync.supplier_id == Supplier.id).order_by(Supplier.name))).all()
    orders = await atomer_order_exports.options(db)
    try:
        billing = await sales_billing.status(db)
    except BillingOrderError as exc:
        if exc.code != 'sales_billing_shop_unavailable':
            raise
        billing = {'enabled': False, 'source_configured': orders['credentials_configured']}
    direct = await xtrek_delivery.settings(db)
    return dict(direct_daily=direct['daily'], daily=cfg['enabled'], next_run_at=cfg['next_run_at'], last_csv=exported, pending=pending,
                suppliers=[dict(code=r.code, name=r.name, automatic=bool(r.enabled),
                                last_checked_at=r.last_checked_at, last_movement_at=r.last_movement_at) for r in profiles],
                orders=dict(configured=orders['credentials_configured'], enabled=orders['enabled'],
                            checkpoint=orders['checkpoint_at'], paused=bool(orders['paused_reason'])),
                billing=dict(enabled=billing['enabled'], issuer=bool(billing.get('issuer')),
                             series=bool(billing.get('series') and billing.get('starts_on')),
                             source=billing['source_configured']))
