"""Activation evidence and delivery state for native Atomer warehouse movements."""
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from inventory_hub.database import Base


class AtomerWarehouseSync(Base):
    __tablename__ = 'atomer_warehouse_sync'

    supplier_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('atomer_inventory_profiles.supplier_id'), primary_key=True)
    warehouse_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('warehouses.id'))
    remote_warehouse_id: Mapped[int] = mapped_column(BigInteger)
    inventory_revision: Mapped[int] = mapped_column(Integer)
    revision: Mapped[int] = mapped_column(Integer)
    enabled: Mapped[bool] = mapped_column(Boolean)
    scope: Mapped[dict] = mapped_column(JSONB)
    omitted: Mapped[dict] = mapped_column(JSONB)
    remote_cursor: Mapped[int] = mapped_column(BigInteger)
    prepared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(100))
    actor: Mapped[str] = mapped_column(String(100))


class AtomerWarehouseEvent(Base):
    __tablename__ = 'atomer_warehouse_events'

    remote_warehouse_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    direction: Mapped[str] = mapped_column(String(12), primary_key=True)
    source_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    supplier_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('atomer_warehouse_sync.supplier_id'))
    sync_revision: Mapped[int] = mapped_column(Integer)
    product_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('products.id'))
    payload: Mapped[dict] = mapped_column(JSONB)
    fingerprint: Mapped[str] = mapped_column(String(64))
    marker: Mapped[str | None] = mapped_column(String(60), unique=True)
    document_id: Mapped[int | None] = mapped_column(BigInteger)
    movement_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('stock_movements.id'))
    status: Mapped[str] = mapped_column(String(12))
    reason: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
