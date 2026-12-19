"""Operator observations, separate from connector configuration and yearly lists."""
from datetime import datetime, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from inventory_hub.db_models_ext import SyncLog

KIND = "invoice_b2b_review"


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    subject: str = Field(min_length=1, max_length=300)
    status: Literal["list", "order", "list_only", "not_found", "login", "unknown"]


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    snapshot: str = Field(pattern=r"^[0-9a-f]{32}$")
    expected: int = Field(ge=0)
    changes: list[Observation] = Field(min_length=1, max_length=200)
    confirmed: Literal[True]


def configured(code, download):
    """Only supported invoice adapters. Do not infer this from a catalog login."""
    if code not in ("northfinder", "paul-lange", "zookee") or download.get("strategy") != code + "-web":
        return False
    login = download["web"]["login"]
    form = all(isinstance(login.get(k), str) and login[k].strip() for k in ("username", "password"))
    if code == "zookee":
        company = str(download.get("buyer_company_id") or "").strip()
        return form and len(company) == 8 and company.isascii() and company.isdecimal()
    if login.get("mode") == "cookie":
        return bool(str(login.get("cookie") or "").strip())
    return form


async def current(db):
    last = await db.scalar(select(SyncLog).where(SyncLog.sync_type == KIND)
                           .order_by(SyncLog.id.desc()).limit(1))
    return (last.id, last.metadata_["observations"]) if last else (0, {})


async def save(db, payload, entry, actor, configs):
    from inventory_hub.services.invoice_progress import supplier_roster

    def require(ok):
        if not ok:
            raise HTTPException(409, detail={"code": "readiness_snapshot_expired"})

    require(entry and entry[0]["portal_revision"] == payload.expected)
    snapshot = {row["subject"]: row["name"] for row in entry[0]["items"]}
    await db.execute(text("SELECT pg_advisory_xact_lock(691432280)"))
    revision, prior = await current(db)
    require(revision == payload.expected)
    owners = await supplier_roster(db, configs.values())
    observations = prior.copy()
    now = datetime.now(timezone.utc)
    checked = now.astimezone(ZoneInfo("Europe/Bratislava")).date().isoformat()
    seen = set()
    for change in payload.changes:
        key = change.subject
        require(key in snapshot and key in owners and not owners[key]["service"]
                and owners[key]["name"] == snapshot[key] and key not in seen)
        seen.add(key)
        observations[key] = dict(status=change.status, checked=checked)
    log = SyncLog(sync_type=KIND, direction="inbound", target_type="supplier", target_code="all",
                  status="completed", items_total=len(seen), items_success=len(seen),
                  metadata_=dict(observations=observations, actor=actor), started_at=now, finished_at=now)
    db.add(log)
    await db.flush()
    revision = log.id
    await db.commit()
    return dict(revision=revision)
