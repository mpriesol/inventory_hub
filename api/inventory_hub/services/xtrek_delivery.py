"""Durable outbound work. A claimed write is only read back after interruption."""

import asyncio
import json
import logging
from datetime import timedelta
from sqlalchemy import select, text
from inventory_hub import database
from inventory_hub.database import get_session_context
from inventory_hub.atomer_availability_models import AtomerAvailabilityRun as Run
from inventory_hub.adapters import atomer_delivery
from inventory_hub.services import (
    atomer_availability as availability,
    atomer_daily_feed,
    atomer_order_credentials,
)

Error = availability.ExportError
LOCK = 691432371
log = logging.getLogger(__name__)


async def settings(db):
    record = (
        (await db.execute(text("SELECT daily,revision,last_error FROM xtrek_delivery_settings WHERE id=1")))
        .mappings()
        .first()
    )
    return dict(record or {"daily": False, "revision": 0})


async def configure(db, revision, daily, actor):
    if daily:
        require_login()
    await db.execute(text("INSERT INTO xtrek_delivery_settings(id) VALUES(1) ON CONFLICT DO NOTHING"))
    result = await db.execute(
        text("""UPDATE xtrek_delivery_settings SET daily=:daily,revision=revision+1,
        actor=:actor,changed_at=now() WHERE id=1 AND revision=:rev"""),
        dict(daily=daily, rev=revision, actor=actor),
    )
    if result.rowcount != 1:
        raise Error("xtrek_settings_changed")
    if not daily:
        await db.execute(
            text("""UPDATE xtrek_deliveries SET status='review',error='paused',updated_at=now()
            WHERE actor='daily' AND status='queued'""")
        )
    return await settings(db)


def require_login():
    try:
        return atomer_order_credentials.load()
    except atomer_order_credentials.AtomerOrderCredentialsError:
        raise Error("xtrek_credentials_missing") from None


async def catalog_status(db, run_id):
    rows = (
        (
            await db.execute(
                text("""SELECT status,count(*) AS n FROM xtrek_deliveries
        WHERE run_id=:run GROUP BY status"""),
                {"run": run_id},
            )
        )
        .mappings()
        .all()
    )
    issues = (
        (
            await db.execute(
                text("""SELECT target,error,checked_at IS NOT NULL AND error='not_observed' AS can_close FROM xtrek_deliveries
        WHERE run_id=:run AND status='review' ORDER BY id LIMIT 25"""),
                {"run": run_id},
            )
        )
        .mappings()
        .all()
    )
    return {"counts": {r["status"]: r["n"] for r in rows}, "issues": [dict(r) for r in issues]}


async def queue_catalog(db, run_id, actor, *, automatic=False, revision=None):
    run = await db.get(Run, run_id, with_for_update=True)
    if run and run.status == "ready" and revision is not None and run.trigger != "daily":
        from inventory_hub.atomer_availability_types import ExportInput

        await availability.export(db, run_id, ExportInput(expected_revision=revision), actor=actor)
    if not run or run.status != "exported":
        raise Error("xtrek_export_required")
    if (await catalog_status(db, run_id))["counts"]:
        return await catalog_status(db, run_id)
    require_login()
    await availability.validate_preview_source(db, run)
    src = {r["code"]: r for r in run.document["source"]}
    projections = await availability.projections(db, src, run.warehouse_id)
    if availability.projection_hash(projections, run.product_ids) != run.document.get(
        "publication_hash", run.document["projection_hash"]
    ):
        raise Error("atomer_availability_stock_changed")
    rows = run.document["rows"]
    allowed = await atomer_daily_feed.eligible_codes(db, rows)
    jobs = []
    for r in sorted(rows, key=lambda r: r["kind"] != "parent"):
        if r["code"] not in allowed or r["status"] != "changed" or not r.get("include_in_export", True):
            continue
        before, after = {}, {}
        for k in ("availability", "visibility"):
            old, new = r["current_" + k], r["proposed_" + k]
            if old is not None and new is not None and old != new:
                before[k], after[k] = old, new
        if not after:
            continue
        group = (
            {k: v for k, v in projections.items() if src[k]["parent_code"] == r["code"]}
            if r["kind"] == "parent"
            else {r["code"]: projections[r["code"]]}
        )

        def identity(key):
            return {field: src[key][field] for field in ("code", "ean", "parent_code")}

        payload = dict(
            kind="catalog",
            code=r["code"],
            parent=r.get("parent_code"),
            ean=src[r["code"]].get("ean"),
            before=before,
            after=after,
            source=[identity(k) for k in group],
            fingerprint=availability.projection_hash(group),
            warehouse=run.warehouse_id,
        )
        if r["kind"] == "parent":
            payload["source"].append(identity(r["code"]))
        jobs.append({"run": run.id, "target": r["code"], "payload": json.dumps(payload), "actor": actor})
    if jobs:
        await db.execute(
            text("""INSERT INTO xtrek_deliveries(run_id,target,payload,actor)
            VALUES(:run,:target,CAST(:payload AS jsonb),:actor) ON CONFLICT(run_id,target) DO NOTHING"""),
            jobs,
        )
    elif not automatic:
        raise Error("xtrek_no_eligible")
    return await catalog_status(db, run_id)


async def queue_note(db, invoice, order_number, number, actor):
    payload = {
        "kind": "note",
        "order": order_number,
        "note": f"Hub · {number} · https://hub.biketrek.sk/invoices/{invoice}",
    }
    await db.execute(
        text("""INSERT INTO xtrek_deliveries(invoice_id,target,payload,actor)
        VALUES(:id,:ord,CAST(:body AS jsonb),:actor) ON CONFLICT(invoice_id) DO NOTHING"""),
        {"id": invoice, "ord": order_number, "body": json.dumps(payload), "actor": actor},
    )


async def note_status(db, invoice):
    row = (
        (
            await db.execute(
                text(
                    "SELECT status,error,checked_at IS NOT NULL AND error='not_observed' AS can_retry FROM xtrek_deliveries WHERE invoice_id=:id"
                ),
                {"id": invoice},
            )
        )
        .mappings()
        .first()
    )
    return dict(row) if row else {"status": "not_requested", "error": None}


async def verify_again(db, *, run_id=None, invoice_id=None):
    await db.execute(
        text("""UPDATE xtrek_deliveries SET status='verify',updated_at=now()
        WHERE (run_id=:run OR invoice_id=:invoice) AND status='review'"""),
        {"run": run_id, "invoice": invoice_id},
    )


async def resolve_review(db, actor, *, run_id=None, target=None, invoice_id=None):
    # Retire one catalogue intent; a fresh preview supplies the next desired value.
    # An invoice note is immutable and repeatable only after an explicit negative readback.
    status = "queued" if invoice_id is not None else "closed"
    result = await db.execute(
        text("""UPDATE xtrek_deliveries
        SET status=:status, reviewed_by=:actor, reviewed_at=now(), checked_at=NULL, updated_at=now(), error=NULL
        WHERE ((run_id=:run AND target=:target) OR invoice_id=:invoice)
          AND status='review' AND checked_at IS NOT NULL AND error='not_observed'"""),
        dict(status=status, actor=actor, run=run_id, target=target, invoice=invoice_id),
    )
    return result.rowcount == 1


async def schedule(db):
    # Record every considered daily snapshot once. Enabling the switch never releases an older backlog.
    cfg = (
        (await db.execute(text("SELECT * FROM xtrek_delivery_settings WHERE id=1 FOR UPDATE")))
        .mappings()
        .first()
    )
    if not cfg or not cfg["daily"]:
        return
    r = await db.scalar(
        select(Run.id)
        .where(Run.trigger == "daily", Run.status == "exported", Run.completed_at >= cfg["changed_at"])
        .order_by(Run.completed_at.desc(), Run.id.desc())
        .limit(1)
    )
    if not r or cfg["last_run"] == r:
        return
    try:
        async with db.begin_nested():
            await queue_catalog(db, r, "daily", automatic=True)
        err = None
    except Error as exc:
        err = exc.code
    await db.execute(
        text("UPDATE xtrek_delivery_settings SET last_run=:id,last_error=:err WHERE id=1"),
        {"id": r, "err": err},
    )


async def claim(db):
    row = (
        (
            await db.execute(
                text("""SELECT * FROM xtrek_deliveries WHERE status IN ('queued','verify','sending')
        ORDER BY CASE WHEN invoice_id IS NOT NULL THEN 0 ELSE 1 END,id LIMIT 1 FOR UPDATE SKIP LOCKED""")
            )
        )
        .mappings()
        .first()
    )
    if not row:
        return None
    job = row["payload"]
    verify = row["status"] != "queued"
    if not verify and job["kind"] == "catalog":
        source = {r["code"]: r for r in job["source"]}
        values = await availability.projections(db, source, job["warehouse"])
        stale = (
            availability.projection_hash(values) != job["fingerprint"]
            or row["created_at"] + timedelta(days=1) < availability.now()
        )
        parent = job.get("parent")
        blocked_parent = parent and await db.scalar(
            text("""SELECT EXISTS(SELECT 1 FROM xtrek_deliveries
            WHERE run_id=:run AND target=:target AND status<>'verified')"""),
            {"run": row["run_id"], "target": parent},
        )
        prior = await db.scalar(
            text("""SELECT EXISTS(SELECT 1 FROM xtrek_deliveries WHERE target=:target
            AND run_id IS NOT NULL AND id<:id AND error IN ('not_observed','uncertain') AND status='review')"""),
            {"target": row["target"], "id": row["id"]},
        )
        if stale or blocked_parent or prior:
            await finish(
                db,
                row["id"],
                "hub_changed" if stale else "parent_pending" if blocked_parent else "earlier_uncertain",
            )
            return {"skip": True}
    await db.execute(
        text("UPDATE xtrek_deliveries SET status='sending',updated_at=now() WHERE id=:id"),
        {"id": row["id"]},
    )
    return {"id": row["id"], "payload": job, "verify": verify}


async def finish(db, identifier, error, *, checked=False):
    await db.execute(
        text("""UPDATE xtrek_deliveries SET status=:status,error=:error,checked_at=CASE WHEN :checked THEN now() ELSE NULL END,updated_at=now()
        WHERE id=:id"""),
        dict(id=identifier, status="review" if error else "verified", error=error, checked=checked),
    )


async def cycle():
    # Session-level lock spans the remote call. The committed sending state survives a process crash.
    if database._engine is None:
        await database.init_db()
    async with database._engine.connect() as conn:
        if not await conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK}):
            return False
        try:
            async with get_session_context() as db:
                await schedule(db)
                job = await claim(db)
            if not job or job.get("skip"):
                return bool(job)
            try:
                auth = require_login()
                await asyncio.to_thread(
                    atomer_delivery.send,
                    {"username": auth.username, "password": auth.password.get_secret_value()},
                    job["payload"],
                    job["verify"],
                )
                error = None
            except atomer_delivery.DeliveryError as exc:
                error = exc.code
            except Error:
                error = "credentials"
            except Exception:
                error = "uncertain"
            async with get_session_context() as db:
                await finish(db, job["id"], error, checked=job["verify"])
            return True
        finally:
            await conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK})
            await conn.commit()


async def run():
    while True:
        try:
            worked = await cycle()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("xTrek delivery worker unavailable (%s)", type(exc).__name__)
            worked = False
        await asyncio.sleep(1 if worked else 15)
