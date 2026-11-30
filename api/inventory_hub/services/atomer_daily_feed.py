"""One optional downstream reader for the Northfinder availability/visibility delta."""
from collections import defaultdict
from datetime import timedelta
import hashlib
import secrets

from sqlalchemy import and_, func, or_, select, text
from inventory_hub.atomer_availability_models import (
    AtomerAvailabilityAdminSource, AtomerAvailabilityRun as Run,
    AtomerAvailabilitySettings as Settings, AtomerFeedAccess,
)
from inventory_hub.db_models import Product
from inventory_hub.services.atomer_availability_source import ExportError, needs_visible_parent

FEED_PATH = "/atomer-feeds/northfinder/availability.csv"
USERNAME = "northfinder"


def access_info(record):
    return {"enabled": bool(record and record.secret_hash), "revision": record.revision if record else 0,
            "path": "/api" + FEED_PATH}


async def configure_access(db, payload, actor):
    from inventory_hub.services.atomer_availability import now
    await db.execute(text("SELECT pg_advisory_xact_lock(691432164)"))
    record = await db.get(AtomerFeedAccess, 1, with_for_update=True)
    if (record.revision if record else 0) != payload.expected_revision:
        raise ExportError("atomer_availability_settings_changed")
    if record is None:
        record = AtomerFeedAccess(id=1, revision=0)
        db.add(record)
    # Only this admin response receives the generated password. A lost response
    # can be recovered by checking the new revision and rotating explicitly.
    password = secrets.token_urlsafe(48) if payload.enabled else None
    record.secret_hash = hashlib.sha256(password.encode("ascii")).hexdigest() if password else None
    record.actor, record.changed_at = actor, now()
    record.revision += 1
    await db.flush()
    result = access_info(record)
    if password:
        result.update(username=USERNAME, password=password)
    return result


async def eligible_codes(db, rows):
    ids = sorted({r["product_id"] for r in rows if r.get("product_id")})
    cards = set()
    brand = func.lower(func.btrim(func.coalesce(Product.brand, "")))
    for start in range(0, len(ids), 500):
        cards.update(await db.scalars(select(Product.id).where(
            Product.id.in_(ids[start:start + 500]), Product.is_active.is_(True),
            or_(brand == USERNAME, and_(brand == "", func.stock_sync_in_supplier_scope(USERNAME, Product.id))),
        )))
    leaves_by_parent = defaultdict(list)
    parents = {r["code"]: r for r in rows if r["kind"] == "parent"}
    for row in rows:
        if row["kind"] != "parent":
            leaves_by_parent[row.get("parent_code") or ""].append(row)

    accepted = set()
    for parent_code, leaves in leaves_by_parent.items():
        parent = parents.get(parent_code)
        reference_only = bool(parent and parent["reasons"] == ["source_parent_missing"])
        if parent_code and (
            not parent or (parent["reasons"] and not reference_only) or parent.get("northfinder_brand") is False
            or any(r.get("northfinder_brand") is False
                   or (r.get("product_id") and r["product_id"] not in cards) for r in leaves)
            or (parent.get("northfinder_brand") is not True and
                any(r.get("northfinder_brand") is not True for r in leaves))
        ):
            continue
        scoped = [
            r for r in leaves if r.get("product_id") in cards and r["status"] in ("changed", "unchanged")
            and (r.get("northfinder_brand") is True or (parent and parent.get("northfinder_brand") is True))
            and r.get("northfinder_brand") is not False
        ]
        accepted.update(r["code"] for r in scoped)
        # Buyers often carries the exact parent address only on its sellable variant.
        # A verified leaf can be updated without publishing a synthetic parent.
        if parent and not reference_only and any(needs_visible_parent(r) for r in scoped):
            accepted.add(parent["code"])
    return accepted


async def daily_snapshot(db, rows):
    from inventory_hub.services.atomer_availability import csv_bytes
    accepted = await eligible_codes(db, rows)
    if not accepted:
        return None
    content = csv_bytes(r for r in rows if r["code"] in accepted)
    return {"csv": content.decode("utf-8-sig"), "sha256": hashlib.sha256(content).hexdigest()}


async def download(db, supplied_digest):
    from inventory_hub.services.atomer_availability import digest, now, source_config
    record = await db.get(AtomerFeedAccess, 1)
    if not record or not record.secret_hash or not secrets.compare_digest(record.secret_hash, supplied_digest):
        raise ExportError("atomer_feed_access_required", 401)
    settings = await db.get(Settings, 1)
    at = now()
    if not settings or not settings.enabled or not settings.next_run_at or settings.next_run_at <= at:
        raise ExportError("atomer_feed_not_current", 503)
    # Inspect the *latest attempt*, including queued/failed. A good historical
    # file must never mask an interrupted or unsuccessful newer collection.
    latest = (await db.execute(select(Run.status, Run.warehouse_id, Run.source_fetched_at, Run.completed_at,
        Run.document["northfinder_feed"].label("feed"),
        Run.document["source_config_hash"].astext.label("source_config_hash"),
        Run.document["admin_upload_sha"].astext.label("admin_upload_sha"))
        .where(Run.trigger == "daily", Run.receiving_batch_id.is_(None), Run.product_ids.is_(None))
        .order_by(Run.created_at.desc(), Run.id.desc()).limit(1))).first()
    if (not latest or latest.status != "exported" or latest.warehouse_id != settings.warehouse_id
            or not latest.source_fetched_at or not latest.completed_at
            or not at - timedelta(days=1) < latest.source_fetched_at <= latest.completed_at <= at
            or latest.source_config_hash != digest(source_config()) or not latest.feed):
        raise ExportError("atomer_feed_not_current", 503)
    if latest.admin_upload_sha:
        admin = (await db.execute(select(AtomerAvailabilityAdminSource.source_sha256,
            AtomerAvailabilityAdminSource.imported_at).where(AtomerAvailabilityAdminSource.id == 1))).first()
        if not admin or admin.source_sha256 != latest.admin_upload_sha or admin.imported_at + timedelta(days=1) <= at:
            raise ExportError("atomer_feed_not_current", 503)
    content = latest.feed["csv"].encode("utf-8-sig")
    checksum = hashlib.sha256(content).hexdigest()
    if checksum != latest.feed["sha256"]:
        raise ExportError("atomer_feed_not_current", 503)
    return content, "atomer-northfinder-dostupnost.csv", checksum
