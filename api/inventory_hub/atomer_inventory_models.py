"""Per-supplier scope and immutable imported inventory evidence."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from inventory_hub.database import Base


class AtomerInventoryProfile(Base):
    __tablename__ = 'atomer_inventory_profiles'

    supplier_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('suppliers.id'), primary_key=True)
    warehouse_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('warehouses.id'))
    source_warehouse: Mapped[str] = mapped_column(String(255))
    brand: Mapped[str | None] = mapped_column(String(100))
    enabled: Mapped[bool] = mapped_column(Boolean)
    revision: Mapped[int] = mapped_column(Integer)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor: Mapped[str] = mapped_column(String(100))


class AtomerInventoryRun(Base):
    __tablename__ = 'atomer_inventory_runs'

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    supplier_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('suppliers.id'))
    warehouse_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('warehouses.id'))
    source_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source_sha256: Mapped[str] = mapped_column(String(64))
    profile_revision: Mapped[int] = mapped_column(Integer)
    document: Mapped[dict] = mapped_column(JSONB)
    preview_hash: Mapped[str] = mapped_column(String(64))
    results: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor: Mapped[str] = mapped_column(String(100))
