"""One-time local opening of xTrek catalogue promises for a Hub warehouse."""
from collections import Counter, defaultdict
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select, text

from inventory_hub.atomer_availability_models import AtomerAvailabilityRun as Run
from inventory_hub.atomer_inventory_models import AtomerInventoryRun
from inventory_hub.services.atomer_availability_source import ExportError, assemble, summarize


def opening_id(warehouse_id):
    return str(uuid5(NAMESPACE_URL, f"inventory-hub:xtrek:catalog-opening:{warehouse_id}"))


def inputs(state):
    """Changes that can affect the promise. Refresh timestamps and price edits cannot."""
    quantity = state.get("quantity")
    override = state.get("availability_override") or {}
    offer = state.get("offer") or {}
    return dict(
        product_id=state.get("product_id"), movement=state.get("last_movement_id"),
        quantity=quantity, reason=state.get("reason"),
        override={k: override[k] for k in ("label", "visible", "updated_at") if k in override},
        supplier=([offer.get("available"), offer.get("label"), offer.get("suggested_visibility")]
                  if quantity is not None and Decimal(quantity) == 0 and offer.get("fresh")
                  and offer.get("available") is not None else None),
    )


async def attach(db, source, values, warehouse_id):
    if not values:
        return
    entries = Run.document["entries"]
    query = select(entries).where(Run.id == opening_id(warehouse_id))
    if len(values) == 1:  # Direct delivery workers recheck one variant at a time.
        code = next(iter(values))
        entry = await db.scalar(query.with_only_columns(entries[code]))
        if entry:
            apply_entries({code: entry}, source, values)
    else:
        found = await db.scalar(query)
        if found:
            apply_entries(found, source, values)


def apply_entries(entries, source, values):
    for code, state in values.items():
        entry = entries.get(code)
        if not entry or not entry.get("inputs"):
            continue
        if entry["ean"] and source[code].get("ean") and entry["ean"] != source[code]["ean"]:
            continue
        current = inputs(state)
        # Losing fresh supplier evidence is not a newer delivery promise.
        if current["supplier"] is None:
            current["supplier"] = entry["inputs"]["supplier"]
        if current == entry["inputs"]:
            state["opening_held"] = True


def attach_fiscal_observations(stock, rows, cards):
    native = stock.document["rows"]
    accepted = {item["product_id"] for part in stock.results.values()
                for item in part["items"] if item["status"] == "adopted"}
    code_counts = Counter(r["code"] for r in native)
    by_code = {r["code"]: r for r in native if r["code"] and code_counts[r["code"]] == 1}
    by_card = {r["product_id"]: r for r in native if r.get("product_id")
               and (r["status"] == "unchanged" or r["status"] == "ready" and r["product_id"] in accepted)}
    for item in rows:
        fiscal = by_code.get(item["code"]) or by_card.get(item.get("product_id"))
        if fiscal and fiscal.get("quantity") is not None:
            item["fiscal_quantity"] = fiscal["quantity"]
            item["fiscal_unit"] = fiscal["unit"]
    indexed = {r["code"]: r for r in rows if "fiscal_quantity" in r}
    for variants in cards.values():
        for variant in variants:
            row = indexed.get(variant["code"])
            if row:
                variant.update(fiscal_quantity=row["fiscal_quantity"], fiscal_unit=row["fiscal_unit"])


async def adopt(db, identifier, revision, actor):
    from inventory_hub.services import atomer_availability as service

    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": service.SETTINGS_LOCK})
    run = await db.get(Run, identifier, with_for_update=True)
    if run is None:
        raise ExportError("atomer_availability_run_missing", 404)
    key = opening_id(run.warehouse_id)
    previous = await db.get(Run, key)
    if previous:
        if previous.document.get("opening", {}).get("source_run") != identifier:
            raise ExportError("atomer_opening_already_saved")
        return service.dto(previous)
    if (run.status != "ready" or run.trigger != "manual" or run.product_ids is not None
            or run.receiving_batch_id or run.revision != revision):
        raise ExportError("atomer_availability_preview_changed")
    setting = await db.get(service.Settings, 1)
    target = await service.warehouse(db, identifier=setting.warehouse_id if setting else run.warehouse_id)
    if target.id != run.warehouse_id:
        raise ExportError("atomer_availability_warehouse_missing", 422)
    await service.validate_preview_source(db, run)
    capture = run.document.get("catalog_capture")
    if not run.document.get("admin_source_sha256") or not capture:
        raise ExportError("atomer_opening_catalog_required", 422)
    source = {r["code"]: r for r in run.document["source"]}
    if not source or capture["native_rows"] < run.document.get("buyers_count", 0):
        raise ExportError("atomer_opening_catalog_required", 422)
    values = await service.projections(db, source, run.warehouse_id)
    if capture.get("input_hash") != service.digest({code: inputs(state) for code, state in values.items()}):
        raise ExportError("atomer_availability_stock_changed")
    # Only copy observed catalogue cells. A preview can contain arbitrary operator edits.
    entries, cards = {}, defaultdict(list)
    for code, row in source.items():
        state = values.get(code)
        entry = dict(availability=row["current_availability"], visible=row["current_visibility"],
                     ean=row.get("ean"), parent=row["parent_code"])
        if state is not None and not row["reasons"]:
            entry["inputs"] = inputs(state)
            if state["product_id"] and state["reason"] not in ("identity_conflict", "shared_sale_mapping_required"):
                cards[str(state["product_id"])].append(dict(code=code, availability=entry["availability"],
                                                          visible=entry["visible"]))
        entries[code] = entry
    apply_entries(entries, source, values)
    rows = assemble(source, values)
    stock = await db.scalar(select(AtomerInventoryRun).where(
        AtomerInventoryRun.warehouse_id == run.warehouse_id,
        AtomerInventoryRun.document["scope"].astext == "all_linked",
    ).order_by(AtomerInventoryRun.source_at.desc(), AtomerInventoryRun.created_at.desc()).limit(1))
    fiscal = None
    if stock and all(str(n) in stock.results for n in range(stock.document["parts"])):
        attach_fiscal_observations(stock, rows, cards)
        fiscal = dict(id=str(stock.id), at=stock.source_at.isoformat(), warehouse=stock.document["source_warehouse"],
                      rows=len(stock.document["rows"]))
    stamp = service.now()
    opening = dict(id=key, warehouse_id=run.warehouse_id, source_run=run.id, codes=len(entries), labels=sum(bool(e["availability"]) for e in entries.values()),
                   native_rows=capture["native_rows"], native_labels=capture["native_labels"],
                   cards=len(cards), fiscal=fiscal, actor=actor, saved_at=stamp.isoformat())
    saved = Run(id=key, request_hash=service.digest(dict(source=identifier, sha=run.document["admin_source_sha256"])),
                warehouse_id=run.warehouse_id, trigger="opening", status="ready", revision=1,
                created_at=stamp, completed_at=stamp, source_fetched_at=run.source_fetched_at,
                source_sha256=run.source_sha256, document=dict(
                    opening=opening, entries=entries, cards=dict(cards), rows=rows, delivery_check=0,
                    native_exceptions=capture["exceptions"],
                    summary={**summarize(rows), "unconfirmed": 0}, coverage=run.document["coverage"],
                    admin_source_sha256=run.document["admin_source_sha256"]))
    db.add(saved)
    await db.flush()
    return service.dto(saved)


async def product(db, product_id, warehouse):
    from inventory_hub.services.atomer_availability import warehouse as get_warehouse
    wh = await get_warehouse(db, warehouse)
    saved = (await db.execute(select(Run.created_at, Run.document["cards"][str(product_id)]).where(
        Run.id == opening_id(wh.id)))).first()
    return dict(saved_at=saved[0] if saved else None, items=(saved[1] or []) if saved else [])
