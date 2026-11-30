"""Compare a later observed catalogue with the actual rows of an earlier CSV."""
from datetime import datetime

from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH
from inventory_hub.services.atomer_catalog_opening import opening_id
from inventory_hub.atomer_availability_models import AtomerAvailabilityRun as Run


def compare(rows, previous, exported_at, *, recorded_only=False):
    exported = {r["code"]: r for r in previous
                if r.get("status") == "changed" and r.get("include_in_export", True)}
    for row in rows:
        if recorded_only and row.get("unconfirmed_export_at") != exported_at.isoformat():
            continue
        old = exported.get(row["code"])
        if not old or old.get("kind") != row.get("kind") or old.get("parent_code") != row.get("parent_code"):
            continue
        if row.get("status") in {"blocked", "unmatched", "context"} or row.get("reasons"):
            continue
        if old.get("product_id") != row.get("product_id") or old.get("ean") != row.get("ean"):
            continue
        fields = {}
        for field in ("visibility", "availability"):
            before, wanted = old.get("current_" + field), old.get("proposed_" + field)
            if before is None or before == "" or wanted is None or before == wanted:
                continue
            if row.get("current_" + field) == before and (recorded_only or row.get("proposed_" + field) == wanted):
                fields[field] = wanted
        if fields:
            row["unconfirmed_export_at"] = exported_at.isoformat()
            row["unconfirmed_fields"] = fields


async def observe(db, run, rows, fetched_at, coverage, *, recorded_only=False):
    # An uploaded admin file may have supplied the catalogue cells well before
    # the buyers download. Only compare against exports preceding both sources.
    observed_at = min(fetched_at, datetime.fromisoformat(coverage["admin_source_at"])) if coverage.get("admin_source_at") else fetched_at
    cutover = await db.scalar(select(Run.created_at).where(Run.id == opening_id(run.warehouse_id)))
    after_opening = [Run.completed_at >= cutover] if cutover and fetched_at >= cutover else []
    prior = (await db.execute(select(Run.completed_at,
        func.jsonb_path_query_array(Run.document["rows"], cast('$[*] ? (@.status == "changed")', JSONPATH), type_=JSONB)).where(
        Run.warehouse_id == run.warehouse_id, Run.id != run.id,
        Run.receiving_batch_id.is_(None), Run.product_ids.is_(None), Run.status == "exported",
        Run.export_hash.is_not(None), Run.completed_at < observed_at, *after_opening,
    ).order_by(Run.completed_at.desc(), Run.id.desc()).limit(1))).first()
    if prior and prior[1]:
        compare(rows, prior[1], prior[0], recorded_only=recorded_only)
    return sum(bool(r.get("unconfirmed_export_at")) for r in rows)
