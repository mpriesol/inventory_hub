"""Daily and receipt-scoped availability CSVs, never a physical/shop writer."""

import asyncio
from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import csv
import hashlib
import io
import json

from sqlalchemy import select, text, func
from inventory_hub import config_io
from inventory_hub.atomer_availability_models import (
    AtomerFeedAccess,
    AtomerAvailabilitySettings as Settings,
    AtomerAvailabilityRun as Run,
    AtomerAvailabilityAdminSource as AdminSource,
)
from inventory_hub.atomer_availability_types import ExportInput, Override, RowFilter
from inventory_hub.db_models import IdentifierType, Product, ProductIdentifier, Warehouse
from inventory_hub.db_models_ext import StockBalance, ShopProduct
from inventory_hub.services import catalog, supplier_availability, availability_catalog, atomer_daily_feed, atomer_delivery_check
from inventory_hub.services import atomer_catalog_opening
from inventory_hub.services.atomer_availability_review import editable, filter_rows, selected_rows
from inventory_hub.services.canonical_products import effective_product_ids
from inventory_hub.services.product_identity import RemoteIdentity, VERIFIED_BARCODE_TYPES, barcode_keys, load_identity_index
from inventory_hub.services.stock_evidence import physical_stock_evidence
from inventory_hub.services.atomer_availability_source import (
    ExportError,
    parse_buyers,
    apply_admin,
    assemble,
    needs_visible_parent,
    summarize,
)

SETTINGS_LOCK = 691432255
SOURCE_KEY = "atomer_availability"
MAX_SOURCE = 100 * 1024 * 1024


def now():
    return datetime.now(timezone.utc)


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            default=str,
        ).encode()
    ).hexdigest()


def source_config():
    return config_io.load_shop("xtrek", write_back_on_load=False).get(SOURCE_KEY) or {}


async def warehouse(db, code=None, identifier=None):
    query = select(Warehouse).where(Warehouse.is_active.is_(True))
    query = (
        query.where(Warehouse.id == identifier)
        if identifier
        else (
            query.where(Warehouse.code == code)
            if code
            else query.where(Warehouse.is_default.is_(True))
        )
    )
    row = await db.scalar(query)
    if row is None:
        raise ExportError("atomer_availability_warehouse_missing", 422)
    return row


def dto(run):
    doc = run.document or {}
    available = (
        run.download_available
        if hasattr(run, "download_available")
        else run.csv_content is not None
    )
    return dict(
        id=run.id,
        warehouse_id=run.warehouse_id,
        status=run.status,
        revision=run.revision,
        trigger=run.trigger,
        receiving_batch_id=run.receiving_batch_id,
        created_at=run.created_at,
        source_fetched_at=run.source_fetched_at,
        source_sha256=run.source_sha256,
        uses_saved_source=bool(doc.get("source_origin_run_id")),
        completed_at=run.completed_at,
        error=run.error,
        summary=doc.get("summary") or {},
        opening=doc.get("opening"),
        coverage=doc.get("coverage") or {},
        warnings=doc.get("warnings") or [],
        missing_products=doc.get("missing_products") or [],
        download_available=available,
        download_url=(
            f"/api/atomer-availability/runs/{run.id}/download" if available else None
        ),
    )


def metadata_query():
    """Do not transfer full catalogs or CSV bytes for status/history screens."""
    return select(
        Run.id,
        Run.warehouse_id,
        Run.status,
        Run.revision,
        Run.trigger,
        Run.receiving_batch_id,
        Run.created_at,
        Run.source_fetched_at,
        Run.source_sha256,
        Run.completed_at,
        Run.error,
        Run.csv_content.is_not(None).label("download_available"),
        func.jsonb_build_object(
            "summary",
            Run.document["summary"],
            "opening",
            Run.document["opening"],
            "coverage",
            Run.document["coverage"],
            "warnings",
            Run.document["warnings"],
            "missing_products",
            Run.document["missing_products"],
            "source_origin_run_id",
            Run.document["source_origin_run_id"],
        ).label("document"),
    )


async def latest_saved_source(db, config_hash):
    return (await db.execute(
        select(Run.id, Run.source_fetched_at).where(
            Run.status.in_(("ready", "exported")), Run.trigger != "opening",
            Run.source_fetched_at.is_not(None), Run.document.has_key("source"),
            ~Run.document.has_key("source_origin_run_id"),
            Run.document["source_config_hash"].astext == config_hash,
        ).order_by(Run.source_fetched_at.desc(), Run.created_at.desc(), Run.id.desc()).limit(1)
    )).first()


async def options(db):
    setting = await db.get(Settings, 1)
    cfg = source_config()
    wh = await db.get(Warehouse, setting.warehouse_id) if setting else None
    latest = (
        await db.execute(metadata_query().order_by(Run.created_at.desc()).limit(1))
    ).first()
    target = wh or await db.scalar(select(Warehouse).where(Warehouse.is_default.is_(True), Warehouse.is_active.is_(True)))
    opening = await db.scalar(select(Run.document["opening"]).where(Run.id == atomer_catalog_opening.opening_id(target.id))) if target else None
    saved_source = await latest_saved_source(db, digest(cfg)) if cfg.get("export_url") else None
    values = dict(
        opening=opening,
        northfinder_feed_access=atomer_daily_feed.access_info(await db.get(AtomerFeedAccess, 1)),
        revision=setting.revision if setting else 0,
        enabled=bool(setting and setting.enabled),
        warehouse_code=wh.code if wh else None,
        source_configured=bool(cfg.get("export_url")),
        admin_source_configured=bool(cfg.get("admin_export_url")),
        admin_complete=bool(setting and setting.admin_complete),
        source_format="buyers",
        interval_seconds=86400,
        latest_run=dto(latest) if latest else None,
        saved_source_at=saved_source.source_fetched_at if saved_source else None,
        warehouses=[
            dict(code=w.code, name=w.name)
            for w in await db.scalars(
                select(Warehouse)
                .where(Warehouse.is_active.is_(True))
                .order_by(Warehouse.name)
            )
        ],
    )
    for name in ("last_started_at", "last_completed_at", "last_error", "next_run_at"):
        values[name] = getattr(setting, name, None)
    uploaded = (
        await db.execute(
            select(AdminSource.imported_at, AdminSource.complete).where(
                AdminSource.id == 1
            )
        )
    ).first()
    values["admin_upload"] = (
        dict(
            imported_at=uploaded.imported_at,
            complete=uploaded.complete,
            fresh=uploaded.imported_at + timedelta(days=1) > now(),
        )
        if uploaded
        else None
    )
    return values


async def configure(db, payload):
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": SETTINGS_LOCK})
    row = await db.get(Settings, 1, with_for_update=True)
    request_hash = digest(payload.model_dump(mode="json"))
    if row and row.last_request_id == str(payload.request_id):
        if row.last_request_hash != request_hash:
            raise ExportError("atomer_availability_request_conflict")
        return await options(db)
    if (row.revision if row else 0) != payload.expected_revision:
        raise ExportError("atomer_availability_settings_changed")
    wh = await warehouse(db, payload.warehouse_code)
    cfg = source_config()
    if payload.feed_url:
        cfg["export_url"] = payload.feed_url
    if payload.admin_export_url is not None:
        cfg["admin_export_url"] = payload.admin_export_url
    if payload.enabled and not cfg.get("export_url"):
        raise ExportError("atomer_availability_source_missing", 422)
    # This namespace never changes the existing xTrek Upgates source fields.
    config_io.save_shop("xtrek", {SOURCE_KEY: cfg})
    if row is None:
        row = Settings(id=1, warehouse_id=wh.id, revision=0)
        db.add(row)
    row.warehouse_id, row.enabled, row.admin_complete = (
        wh.id,
        payload.enabled,
        payload.admin_complete,
    )
    row.revision += 1
    row.last_request_id, row.last_request_hash = str(payload.request_id), request_hash
    row.next_run_at = now()
    row.last_error = None
    await db.flush()
    return await options(db)


async def upload_admin(db, raw, complete):
    if not raw or len(raw) > MAX_SOURCE:
        raise ExportError("atomer_availability_source_size", 422)
    # Validate fully before replacing an existing usable snapshot.
    await asyncio.to_thread(apply_admin, {}, raw, complete)
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": SETTINGS_LOCK})
    row = await db.get(AdminSource, 1, with_for_update=True)
    checksum = hashlib.sha256(raw).hexdigest()
    if (
        row
        and row.source_sha256 == checksum
        and row.complete == complete
        and row.imported_at + timedelta(days=1) > now()
    ):
        return dict(
            source_sha256=row.source_sha256,
            imported_at=row.imported_at,
            complete=row.complete,
        )
    if row is None:
        row = AdminSource(id=1)
        db.add(row)
    row.content, row.complete, row.source_sha256, row.imported_at = (
        raw,
        complete,
        checksum,
        now(),
    )
    await db.flush()
    return dict(
        source_sha256=row.source_sha256,
        imported_at=row.imported_at,
        complete=row.complete,
    )


async def enqueue(db, payload, trigger="manual", *, actor=None):
    identifier = str(payload.request_id)
    # Serialize duplicate request creation and replay across API processes.
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": SETTINGS_LOCK})
    request_hash = digest(payload.model_dump(mode="json", exclude=set() if payload.use_saved_source else {"use_saved_source"}))
    old = await db.get(Run, identifier)
    if old:
        if old.request_hash != request_hash:
            raise ExportError("atomer_availability_request_conflict")
        return dto(old)
    cfg = source_config()
    if not cfg.get("export_url"):
        raise ExportError("atomer_availability_source_missing", 422)
    ids = payload.product_ids
    code = payload.warehouse_code
    if payload.receiving_batch_id:
        from inventory_hub.services.mixed_receiving import get_export_scope

        scope = await get_export_scope(db, str(payload.receiving_batch_id))
        if ids is not None or code is not None and code != scope["warehouse_code"]:
            raise ExportError("atomer_availability_receipt_scope_invalid", 422)
        ids, code = scope["product_ids"], scope["warehouse_code"]
        trigger = "receiving"
    saved = await latest_saved_source(db, digest(cfg)) if payload.use_saved_source else None
    if payload.use_saved_source and not saved:
        raise ExportError("atomer_availability_saved_source_missing", 422)
    setting = await db.get(Settings, 1)
    wh = await warehouse(
        db, code, setting.warehouse_id if setting and not code else None
    )
    run = Run(
        id=identifier,
        request_hash=request_hash,
        warehouse_id=wh.id,
        trigger=trigger,
        receiving_batch_id=(
            str(payload.receiving_batch_id) if payload.receiving_batch_id else None
        ),
        product_ids=ids,
        status="queued",
        revision=1,
        document={"source_origin_run_id": saved.id} if saved else {},
        created_at=now(),
    )
    db.add(run)
    await db.flush()
    if trigger == "receiving" and actor and not saved:
        from inventory_hub.services.atomer_order_exports import enqueue_for_receipt_if_enabled
        await enqueue_for_receipt_if_enabled(db, receipt_run_id=run.id, actor=actor)
    return dto(run)


async def list_runs(db, limit=30, *, receiving_batch_id=None):
    history = metadata_query().order_by(Run.created_at.desc(), Run.id.desc()).limit(limit)
    if receiving_batch_id:
        rows = (await db.execute(history.where(Run.receiving_batch_id == receiving_batch_id))).all()
        return {"items": [dto(r) for r in rows]}
    rows = list(
        (await db.execute(history)).all()
    )
    successful = (
        metadata_query()
        .where(Run.status == "exported", Run.csv_content.is_not(None))
        .order_by(Run.completed_at.desc(), Run.id.desc())
        .limit(1)
    )
    latest = (await db.execute(successful)).first()
    latest_global = (
        await db.execute(
            successful.where(
                Run.product_ids.is_(None), Run.receiving_batch_id.is_(None)
            )
        )
    ).first()
    for retained in (latest, latest_global):
        if retained and retained.id not in {r.id for r in rows}:
            rows.append(retained)
    return {"items": [dto(r) for r in rows]}


async def get_run(db, identifier, offset=0, limit=100, view="all", filters=None, sort="code", direction="asc"):
    run = await db.get(Run, identifier)
    if run is None:
        raise ExportError("atomer_availability_run_missing", 404)
    all_rows = (run.document or {}).get("rows", [])
    filters = filters or RowFilter(view=view)
    result = dto(run)
    if run.receiving_batch_id and run.status in ("ready", "exported"):
        all_rows = receipt_quantity_rows(all_rows)
        counts = Counter(row.get("receipt_quantity_status") for row in all_rows)
        result["summary"] = {
            **result["summary"],
            "quantity_exportable": counts["eligible"],
            "quantity_blocked": counts["blocked"],
            "quantity_excluded": counts["excluded"],
        }
    # Earlier previews only recorded a timestamp. Recover field evidence from
    # the previous immutable CSV, never infer it from a new proposal alone.
    if run.source_fetched_at:
        missing_evidence = any(r.get("unconfirmed_export_at") and "unconfirmed_fields" not in r for r in all_rows)
        if "delivery_check" not in (run.document or {}) or missing_evidence:
            all_rows = [dict(row) for row in all_rows]
            await atomer_delivery_check.observe(db, run, all_rows, run.source_fetched_at, result["coverage"],
                                                recorded_only="delivery_check" in (run.document or {}))
        pending = [r for r in all_rows if r.get("unconfirmed_export_at")]
        result["summary"] = {
            **result["summary"], "unconfirmed": len(pending),
            "pending_products": sum(r["kind"] != "parent" for r in pending),
            "pending_linked": sum(r["kind"] != "parent" and bool(r.get("product_id")) for r in pending),
            "pending_availability": sum("availability" in r.get("unconfirmed_fields", {}) for r in pending),
            "pending_visibility": sum("visibility" in r.get("unconfirmed_fields", {}) for r in pending),
            "pending_unknown": sum(not r.get("unconfirmed_fields") for r in pending),
        }
    rows, matching = filter_rows(all_rows, filters, sort, direction)
    can_edit = run.status == "ready" and run.trigger not in ("daily", "opening")
    matched_codes = {r["code"] for r in matching}
    return {
        **result,
        "view": filters.view,
        "rows": [dict(r, editable=can_edit and editable(r), matches_filter=r["code"] in matched_codes,
                      include_in_export=r.get("include_in_export", True),
                      manual_override=bool(r.get("manual_override")),
                      apply_to_every_export=bool(r.get("apply_to_every_export")))
                 for r in rows[offset : offset + limit]],
        "total": len(rows),
        "matched_total": len(matching),
        "selectable_total": sum(editable(r) for r in matching) if can_edit else 0,
        "offset": offset,
        "availability_options": await availability_catalog.active_labels(db),
        "filter_options": {"availability": sorted({
            r[k] for r in all_rows for k in ("current_availability", "proposed_availability") if r.get(k)
        })},
    }


async def validate_labels(db, labels):
    try:
        await availability_catalog.validate_labels(db, labels)
    except availability_catalog.CatalogError as error:
        raise ExportError(error.code, error.status) from None


async def get_edit(db, identifier, request_id):
    run = await db.get(Run, identifier)
    if run is None:
        raise ExportError("atomer_availability_run_missing", 404)
    saved = (run.document or {}).get("edit_requests", {}).get(str(request_id))
    if saved is None:
        raise ExportError("atomer_availability_edit_missing", 404)
    return saved["result"]


async def edit(db, identifier, payload, actor="operator-token"):
    run = await db.get(Run, identifier, with_for_update=True)
    if run is None:
        raise ExportError("atomer_availability_run_missing", 404)
    doc = deepcopy(run.document or {})
    request_id, request_hash = str(payload.request_id), digest(payload.model_dump(mode="json"))
    requests = doc.setdefault("edit_requests", {})
    if request_id in requests:
        if requests[request_id]["hash"] != request_hash:
            raise ExportError("atomer_availability_request_conflict")
        return requests[request_id]["result"]
    if run.status != "ready" or run.trigger in ("daily", "opening") or run.revision != payload.expected_revision:
        raise ExportError("atomer_availability_preview_changed")
    if run.source_fetched_at + timedelta(minutes=30) < now():
        raise ExportError("atomer_availability_preview_expired")
    changes = payload.changes.model_dump(exclude_none=True)
    if "availability" in changes:
        await validate_labels(db, [changes["availability"]])
    if payload.selection.all_filtered and payload.selection.filter.view == "unconfirmed" and "delivery_check" not in doc:
        doc["delivery_check"] = await atomer_delivery_check.observe(db, run, doc["rows"], run.source_fetched_at, doc.get("coverage", {}))
    chosen = selected_rows(doc.get("rows", []), payload.selection)
    if not payload.selection.all_filtered and {r["code"] for r in chosen} != set(payload.selection.codes) - set(payload.selection.excluded_codes):
        raise ExportError("atomer_availability_override_blocked", 422)
    accepted = [r for r in chosen if editable(r)]
    overrides = [Override(code=r["code"], **changes) for r in accepted]
    doc["rows"] = edited_rows(doc.get("rows", []), overrides)
    doc["summary"] = summarize(doc["rows"])
    if not any("supplier_evidence_unknown" in r.get("warnings", []) for r in doc["rows"]):
        doc["warnings"] = [w for w in doc.get("warnings", []) if w != "supplier_evidence_unknown"]
    run.revision += 1
    result = dict(id=run.id, revision=run.revision, request_id=request_id,
                  updated=len(accepted), skipped=len(chosen) - len(accepted),
                  skipped_persistent=sum(not r.get("product_id") for r in accepted)
                      if changes.get("apply_to_every_export") else 0)
    requests[request_id] = dict(hash=request_hash, result=result, actor=actor,
                                at=now().isoformat(), changes=changes,
                                codes=[r["code"] for r in accepted])
    run.document = doc
    await db.flush()
    return result


async def receipt_leaves(db, leaves, product_ids):
    """Find candidates by the same local SKU and GTIN evidence as the resolver."""
    owners = await effective_product_ids(db, product_ids)
    codes = {sku.strip().casefold() for sku in await db.scalars(select(Product.sku).where(Product.id.in_(owners)))}
    barcodes = set()
    for kind, value in await db.execute(select(ProductIdentifier.identifier_type, ProductIdentifier.value).where(
        ProductIdentifier.product_id.in_(owners),
        ProductIdentifier.identifier_type.in_((*VERIFIED_BARCODE_TYPES, IdentifierType.internal_sku)),
    )):
        if kind == IdentifierType.internal_sku:
            codes.add(value.casefold())
        else:
            barcodes.update(barcode_keys((value,)))
    return {code: row for code, row in leaves.items()
            if code.strip().casefold() in codes or barcodes and barcodes.intersection(barcode_keys((row["ean"],)))}


async def projections(db, source, warehouse_id, receipt_product_ids=None):
    parents = {
        r["parent_code"]
        for r in source.values()
        if r["parent_code"] and r["parent_code"] != r["code"]
    }
    leaves = {k: r for k, r in source.items() if k not in parents}
    if receipt_product_ids is not None:
        leaves = await receipt_leaves(db, leaves, receipt_product_ids)
    identities = [
        RemoteIdentity(shop_id=0, code=k, barcodes=(r["ean"],))
        for k, r in leaves.items()
    ]
    index = await load_identity_index(db, 0, identities, local=True)
    resolved = {identity.code: index.resolve(identity) for identity in identities}
    if receipt_product_ids is not None:
        scope = set(receipt_product_ids)
        resolved = {code: result for code, result in resolved.items() if result.product_id in scope}
    product_ids = sorted({r.product_id for r in resolved.values() if r.product_id})
    balances = {}
    shared = set()
    offers = {}
    overrides = {}
    for start in range(0, len(product_ids), 500):
        chunk = product_ids[start : start + 500]
        balances.update(
            (r.product_id, r)
            for r in (
                await db.execute(
                    select(
                        StockBalance.product_id,
                        StockBalance.qty_on_hand,
                        StockBalance.qty_reserved,
                        StockBalance.qty_quarantined,
                        StockBalance.last_movement_id,
                        physical_stock_evidence().label("confirmed"),
                    ).where(
                        StockBalance.product_id.in_(chunk),
                        StockBalance.warehouse_id == warehouse_id,
                    )
                )
            ).all()
        )
        shared.update(
            await db.scalars(
                select(ShopProduct.product_id).where(
                    ShopProduct.product_id.in_(chunk),
                    ShopProduct.shared_stock.is_(True),
                )
            )
        )
        offers.update(await supplier_availability.project(db, chunk))
        overrides.update(await availability_catalog.get_product_overrides(db, chunk))
    result = {}
    for code, resolution in resolved.items():
        pid = resolution.product_id
        value = dict(
            last_movement_id=balances[pid].last_movement_id if pid in balances else None,
            product_id=pid,
            sku=index.products[pid].sku if pid else None,
            quantity=None,
            offer=offers.get(pid, {}),
            availability_override=overrides.get(pid),
            reason=None,
        )
        if resolution.status == "conflict":
            value["reason"] = "identity_conflict"
        elif pid:
            product = index.products[pid]
            balance = balances.get(pid)
            if product.item_type != "stock" or product.stock_unit != "pcs":
                value["reason"] = "stock_unit_unsupported"
            elif pid in shared:
                value["reason"] = "shared_sale_mapping_required"
            elif balance and balance.confirmed:
                qty = (
                    balance.qty_on_hand - balance.qty_reserved - balance.qty_quarantined
                )
                if (
                    qty < 0
                    or qty != qty.to_integral_value()
                    or balance.qty_reserved < 0
                    or balance.qty_quarantined < 0
                ):
                    value["reason"] = "stock_invalid"
                else:
                    value["quantity"] = str(qty)
        result[code] = value
    await atomer_catalog_opening.attach(db, source, result, warehouse_id)
    return result


def projection_hash(values, ids=None):
    chosen = set(ids) if ids is not None else None
    return digest(
        {
            k: dict(
                product_id=v["product_id"],
                sku=v["sku"],
                quantity=v["quantity"],
                reason=v["reason"],
                offer={
                    **{f: v["offer"].get(f) for f in ("fresh", "available", "label", "status", "reason")},
                    **({"suggested_visibility": v["offer"]["suggested_visibility"]}
                       if v["offer"].get("suggested_visibility") is not None else {}),
                },
                availability_override=v.get("availability_override"),
                **({"opening_held": True} if v.get("opening_held") else {}),
            )
            for k, v in values.items()
            if chosen is None or v["product_id"] in chosen
        }
    )


def fetch_source(cfg):
    # Reuse the bounded downloader and sanitised errors, but store only in this
    # export's own private directory. No supplier registry is created.
    directory = config_io.shop_path("xtrek").parent / "exports" / "atomer-sources"
    result = {}
    for key in ("export_url", "admin_export_url"):
        if not cfg.get(key):
            continue
        path = catalog._download(
            "xtrek",
            {"mode": "remote", "remote": {"url": cfg[key]}},
            "atomer-" + key,
            max_elapsed_seconds=180,
            max_size_bytes=MAX_SOURCE,
            directory=directory,
        )
        try:
            result[key] = path.read_bytes()
        finally:
            path.unlink(missing_ok=True)
    if "export_url" not in result:
        raise ExportError("atomer_availability_source_missing", 422)
    return result


async def prepare(db, run, raws, source_at, config_hash):
    if digest(source_config()) != config_hash:
        raise ExportError("atomer_availability_source_changed")
    sha, source = await asyncio.to_thread(parse_buyers, raws["export_url"])
    buyers_count = len(source)
    settings = await db.get(Settings, 1)
    warnings = []
    admin_raw = raws.get("admin_export_url")
    admin_at = source_at if admin_raw else None
    admin_upload_sha = None
    complete = bool(settings and settings.admin_complete)
    if not admin_raw:
        uploaded = await db.get(AdminSource, 1)
        if uploaded and uploaded.imported_at + timedelta(days=1) > source_at:
            admin_raw, admin_at, complete = (
                uploaded.content,
                uploaded.imported_at,
                uploaded.complete,
            )
            admin_upload_sha = uploaded.source_sha256
        elif uploaded:
            warnings.append("admin_upload_stale")
    capture = {} if admin_raw and run.trigger == "manual" and run.product_ids is None else None
    if admin_raw:
        source = await asyncio.to_thread(apply_admin, source, admin_raw, complete, capture=capture)
    missing = {
        r["parent_code"]
        for r in source.values()
        if r["parent_code"] and r["parent_code"] not in source
    }
    source_blocked_rows = sum(bool(row["reasons"]) for row in source.values())
    if source_blocked_rows:
        warnings.append("source_rows_blocked")
    if not admin_raw or not complete:
        warnings.append("hidden_catalog_coverage_unverified")
    if missing:
        warnings.append("parent_visibility_unverified")
    provenance = dict(
        buyers_count=buyers_count,
        coverage=dict(
            kind=("admin_complete" if admin_raw and complete else "admin_partial" if admin_raw else "buyers_only"),
            hidden_rows=sum(r["current_visibility"] is False for r in source.values()),
            source_blocked_rows=source_blocked_rows,
            missing_parents=len(missing),
            admin_source_at=admin_at.isoformat() if admin_at else None,
        ),
        admin_source_sha256=hashlib.sha256(admin_raw).hexdigest() if admin_raw else None,
        source_config_hash=config_hash,
        admin_upload_sha=admin_upload_sha,
    )
    await prepare_preview(db, run, source, source_at, sha, provenance, warnings, capture)


async def prepare_from_saved(db, run):
    origin_id = run.document["source_origin_run_id"]
    origin = await db.get(Run, origin_id)
    if not origin or not origin.source_fetched_at or not origin.document.get("source"):
        raise ExportError("atomer_availability_saved_source_missing")
    document = origin.document
    if document.get("source_config_hash") != digest(source_config()):
        raise ExportError("atomer_availability_source_changed")
    provenance = {key: document.get(key) for key in (
        "buyers_count", "coverage", "admin_source_sha256", "source_config_hash", "admin_upload_sha",
    )}
    provenance["coverage"] = provenance["coverage"] or {}
    provenance["source_origin_run_id"] = origin_id
    warnings = [key for key in document.get("warnings", []) if key in {
        "admin_upload_stale", "source_rows_blocked", "hidden_catalog_coverage_unverified", "parent_visibility_unverified",
    }]
    source = {row["code"]: row for row in document["source"]}
    await prepare_preview(db, run, source, origin.source_fetched_at, origin.source_sha256, provenance, warnings)


async def prepare_preview(db, run, source, source_at, sha, provenance, warnings, capture=None):
    values = await projections(db, source, run.warehouse_id, run.product_ids if run.receiving_batch_id else None)
    if capture is not None:
        capture["input_hash"] = digest({code: atomer_catalog_opening.inputs(state) for code, state in values.items()})
    rows = assemble(source, values, run.product_ids)
    if any("supplier_evidence_unknown" in row.get("warnings", []) for row in rows):
        warnings.append("supplier_evidence_unknown")
    if run.product_ids is not None:
        present = {r["product_id"] for r in rows if r.get("product_id")}
        if set(run.product_ids) - present:
            warnings.append("received_products_missing_from_source")
    missing_ids = sorted(
        set(run.product_ids or [])
        - {r["product_id"] for r in rows if r.get("product_id")}
    )
    missing_products = (
        [
            dict(id=p.id, sku=p.sku, name=p.name)
            for p in await db.scalars(
                select(Product).where(Product.id.in_(missing_ids))
            )
        ]
        if missing_ids
        else []
    )
    run.document = dict(
        **provenance,
        source=list(source.values()),
        catalog_capture=capture,
        rows=rows,
        summary=summarize(rows),
        warnings=warnings,
        missing_products=missing_products,
        projection_hash=projection_hash(values, run.product_ids),
        missing_product_ids=missing_ids,
    )
    unconfirmed = await atomer_delivery_check.observe(db, run, rows, source_at, run.document["coverage"])
    run.document = {**run.document, "delivery_check": unconfirmed,
                    "summary": {**run.document["summary"], "unconfirmed": unconfirmed}}
    run.source_fetched_at, run.source_sha256, run.status = source_at, sha, "ready"
    run.revision += 1
    await db.flush()


def edited_rows(rows, overrides):
    result = deepcopy(rows)
    by_code = {r["code"]: r for r in result}
    for override in overrides:
        row = by_code.get(override.code)
        if row is None or not editable(row):
            raise ExportError("atomer_availability_override_blocked", 422)
        fields = row.setdefault("manual_fields", {})
        if override.visibility is not None:
            row["proposed_visibility"] = override.visibility
            fields["visibility"] = override.visibility
        if override.availability is not None:
            row["proposed_availability"] = override.availability
            fields["availability"] = override.availability
            row["warnings"] = [w for w in row.get("warnings", []) if w != "supplier_evidence_unknown"]
        if override.include_in_export is not None:
            row["include_in_export"] = override.include_in_export
        if override.apply_to_every_export is not None:
            row["apply_to_every_export"] = bool(override.apply_to_every_export and row.get("product_id"))
            if row["apply_to_every_export"] and not fields:
                fields.update(availability=row["proposed_availability"], visibility=row["proposed_visibility"])
        if fields and row.get("reasons") == ["stock_unconfirmed"]:
            row["reasons"] = []
            row["status"] = "unchanged"
            row["warnings"] = [*row.get("warnings", []), "stock_unconfirmed_manual"]
        row["manual_override"] = bool(fields or any(k in (row.get("availability_override") or {}) for k in ("label", "visible")))
    # Respect explicit per-export parent decisions. Otherwise reveal the known
    # parent only when a visible stocked leaf actually needs it.
    for parent in (r for r in result if r["kind"] == "parent"):
        if (
            "visibility" in parent.get("manual_fields", {})
            or parent["current_visibility"] is None
            or parent["reasons"]
        ):
            continue
        children = [r for r in result if r["parent_code"] == parent["code"]]
        show = any(needs_visible_parent(child) for child in children)
        parent["proposed_visibility"] = True if show else parent["current_visibility"]
    for row in result:
        parent = by_code.get(row.get("parent_code"))
        if (row["kind"] == "variant" and row["status"] not in ("blocked", "unmatched")
                and row["current_visibility"] is False and row["proposed_visibility"] is True
                and (not parent or parent["current_visibility"] is None or parent["reasons"])):
            raise ExportError("atomer_availability_override_blocked", 422)
        if (
            row["status"] in ("blocked", "unmatched")
            or row["current_visibility"] is None
            or row["reasons"]
        ):
            continue
        row["status"] = (
            "changed"
            if (row["proposed_visibility"], row["proposed_availability"])
            != (row["current_visibility"], row["current_availability"])
            else "unchanged"
        )
    return result


def write_csv(headers, records):
    stream = io.StringIO(newline="")
    writer = csv.writer(
        stream, delimiter=";", quoting=csv.QUOTE_ALL, lineterminator="\r\n"
    )
    writer.writerow(headers)
    writer.writerows(records)
    return stream.getvalue().encode("utf-8-sig")


def csv_bytes(rows):
    return write_csv(
        ["Katalógové číslo", "Katalógové číslo rodiča", "Viditeľnosť", "Dodacia doba"],
        (
            [row["code"], row.get("export_parent_code", row["parent_code"]),
             int(row["proposed_visibility"]), row["proposed_availability"]]
            for row in rows if row["status"] == "changed" and row.get("include_in_export", True)
        ),
    )


def receipt_quantity_rows(rows):
    """One physical identity per sellable Atomer code, regardless of inclusion or label delta."""
    products = Counter(row["product_id"] for row in rows if row.get("product_id"))
    result = []
    for row in rows:
        if row["kind"] == "parent":
            result.append(row)
            continue
        reason = next(iter(row.get("reasons") or []), None)
        if not reason and products[row.get("product_id")] > 1:
            reason = "product_multiple_atomer_codes"
        if not reason and row.get("qty_available") is None:
            reason = "stock_unconfirmed"
        if reason or row["status"] in ("blocked", "unmatched"):
            state = "blocked"
        elif row.get("include_in_export", True):
            state = "eligible"
        else:
            state = "excluded"
        result.append(dict(row, receipt_quantity_status=state, receipt_quantity_reason=reason))
    return result


async def validate_preview_source(db, run):
    if run.source_fetched_at + timedelta(minutes=30) < now():
        raise ExportError("atomer_availability_preview_expired")
    if run.document["source_config_hash"] != digest(source_config()):
        raise ExportError("atomer_availability_source_changed")
    if run.document.get("admin_upload_sha"):
        uploaded = await db.get(AdminSource, 1)
        if (
            not uploaded
            or uploaded.source_sha256 != run.document["admin_upload_sha"]
            or uploaded.imported_at + timedelta(days=1) <= now()
        ):
            raise ExportError("atomer_availability_source_changed")


async def receipt_quantities(db, identifier, payload):
    if not payload.sales_paused or not payload.orders_reconciled:
        raise ExportError("atomer_receipt_confirmation_required", 422)
    run = await db.get(Run, identifier, with_for_update=True)
    if run is None:
        raise ExportError("atomer_availability_run_missing", 404)
    if run.status not in ("ready", "exported") or run.revision != payload.expected_revision:
        raise ExportError("atomer_availability_preview_changed")
    if run.trigger != "receiving" or not run.receiving_batch_id or not run.product_ids:
        raise ExportError("atomer_receipt_quantities_unavailable", 422)
    await validate_preview_source(db, run)
    settings = await db.get(Settings, 1)
    target = await warehouse(db, identifier=settings.warehouse_id if settings else None)
    if target.id != run.warehouse_id:
        raise ExportError("atomer_receipt_warehouse_mismatch", 422)

    source = {r["code"]: r for r in run.document["source"]}
    current = await projections(db, source, run.warehouse_id, run.product_ids)
    scope = set(run.product_ids)
    snapshot = {
        r["code"]: (r["product_id"], r["sku"], r["qty_available"])
        for r in run.document["rows"] if r.get("product_id") in scope
    }
    live = {
        code: (v["product_id"], v["sku"], v["quantity"])
        for code, v in current.items() if v["product_id"] in scope
    }
    if snapshot != live:
        raise ExportError("atomer_availability_stock_changed")
    records = [
        [row["code"], row.get("export_parent_code", row["parent_code"]), int(Decimal(row["qty_available"]))]
        for row in receipt_quantity_rows(run.document["rows"])
        if row.get("receipt_quantity_status") == "eligible" and row["product_id"] in scope
    ]
    if not records:
        raise ExportError("atomer_receipt_quantities_unavailable", 422)
    content = write_csv(["Katalógové číslo", "Katalógové číslo rodiča", "Počet kusov"], records)
    return content, f"atomer-pocet-kusov-{run.receiving_batch_id}-{run.id[:8]}.csv", hashlib.sha256(content).hexdigest()


async def export(db, identifier, payload, actor="operator-token"):
    run = await db.get(Run, identifier, with_for_update=True)
    if run is None:
        raise ExportError("atomer_availability_run_missing", 404)
    intent = digest(payload.model_dump(mode="json"))
    if run.status == "exported":
        if run.export_hash != intent:
            raise ExportError("atomer_availability_export_immutable")
        return dto(run)
    if run.status != "ready" or run.trigger == "opening" or run.revision != payload.expected_revision or (run.trigger == "daily" and payload.overrides):
        raise ExportError("atomer_availability_preview_changed")
    await validate_preview_source(db, run)
    original = {r["code"]: r for r in run.document["source"]}
    receipt_scope = run.product_ids if run.receiving_batch_id else None
    values = await projections(db, original, run.warehouse_id, receipt_scope)
    if projection_hash(values, run.product_ids) != run.document["projection_hash"]:
        raise ExportError("atomer_availability_stock_changed")
    await validate_labels(db, [o.availability for o in payload.overrides if o.availability is not None])
    rows = edited_rows(run.document["rows"], payload.overrides)
    persistent = {}
    for row in rows:
        if not (row.get("apply_to_every_export") and row.get("include_in_export", True) and editable(row)):
            continue
        fields = row.get("manual_fields", {})
        change = {"product_id": row["product_id"],
                  "expected_revision": (row.get("availability_override") or {}).get("revision", 0)}
        if "availability" in fields:
            change["label"] = row["proposed_availability"]
        if "visibility" in fields:
            change["visible"] = row["proposed_visibility"]
        if not ({"label", "visible"} & change.keys()):
            continue
        previous = persistent.get(row["product_id"])
        if previous and previous != change:
            raise ExportError("atomer_availability_persistent_conflict", 422)
        persistent[row["product_id"]] = change
    parents = {r["code"]: r for r in rows if r["kind"] == "parent"}
    for row in rows:
        parent = parents.get(row.get("parent_code"))
        if (editable(row) and row.get("include_in_export", True) and row["status"] == "changed"
                and row["current_visibility"] is False and row["proposed_visibility"] is True
                and parent and parent["current_visibility"] is False
                and parent["proposed_visibility"] is True and not parent.get("include_in_export", True)):
            raise ExportError("atomer_availability_parent_excluded", 422)
    if persistent:
        try:
            await availability_catalog.apply_product_overrides(
                db, list(persistent.values()), request_id=run.id, actor=actor
            )
        except availability_catalog.CatalogError as error:
            raise ExportError(error.code, error.status) from None
    content = csv_bytes(rows)
    run.document = {
        **run.document,
        "rows": rows,
        "publication_hash": (projection_hash(await projections(db, original, run.warehouse_id, receipt_scope), run.product_ids)
                             if persistent else run.document["projection_hash"]),
        "summary": {**summarize(rows), **({"unconfirmed": run.document["delivery_check"]} if "delivery_check" in run.document else {})},
        "overrides": [o.model_dump(exclude_none=True) for o in payload.overrides],
        "warnings": [w for w in run.document.get("warnings", [])
                     if w != "supplier_evidence_unknown" or any("supplier_evidence_unknown" in r.get("warnings", []) for r in rows)],
    }
    if run.trigger == "daily" and run.receiving_batch_id is None and run.product_ids is None:
        run.document = {**run.document, "northfinder_feed": await atomer_daily_feed.daily_snapshot(db, rows)}
    run.csv_content, run.csv_sha256, run.export_hash = (
        content,
        hashlib.sha256(content).hexdigest(),
        intent,
    )
    run.status, run.completed_at = "exported", now()
    run.revision += 1
    await db.flush()
    await prune(db)
    return dto(run)


async def prune(db):
    # A receipt-scoped file cannot replace the last full catalog export, nor
    # another receipt. Retain each scope until the same or a full scope succeeds.
    superseded = """
        old.status='exported' AND old.completed_at<:cutoff AND EXISTS (
            SELECT 1 FROM atomer_availability_runs newer
            WHERE newer.status='exported' AND newer.csv_content IS NOT NULL
                AND (newer.completed_at, newer.id) > (old.completed_at, old.id)
                AND (
                    (newer.product_ids IS NULL AND newer.receiving_batch_id IS NULL)
                    OR (newer.product_ids IS NOT DISTINCT FROM old.product_ids
                        AND newer.receiving_batch_id IS NOT DISTINCT FROM old.receiving_batch_id)
                )
        )
    """
    await db.execute(
        text(f"""
            UPDATE atomer_availability_runs old SET csv_content=NULL
            WHERE {superseded} AND old.csv_content IS NOT NULL
        """),
        {"cutoff": now() - timedelta(days=7)},
    )
    # Exact changed rows, decisions and hashes remain as immutable audit evidence.
    await db.execute(
        text(f"""
            UPDATE atomer_availability_runs old
            SET document = (old.document - 'source' - 'northfinder_feed') || jsonb_build_object(
                'rows', jsonb_path_query_array(old.document->'rows', '$[*] ? (@.status == "changed")'),
                'archived', true,
                'warnings', COALESCE(old.document->'warnings', '[]'::jsonb)
                    || '["history_details_compacted"]'::jsonb)
            WHERE {superseded} AND old.document ? 'source'
                AND NOT COALESCE((old.document->>'archived')::boolean, false)
        """),
        {"cutoff": now() - timedelta(days=7)},
    )


async def download(db, identifier):
    run = await db.get(Run, identifier)
    if run is None or run.csv_content is None:
        raise ExportError("atomer_availability_download_missing", 404)
    if hashlib.sha256(run.csv_content).hexdigest() != run.csv_sha256:
        raise ExportError("atomer_availability_download_invalid")
    return (
        run.csv_content,
        f"atomer-dostupnost-{run.created_at:%Y%m%d-%H%M%S}-{run.id[:8]}.csv",
        run.csv_sha256,
    )
