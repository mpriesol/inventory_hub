"""Supplier catalog snapshots. This module never changes local/shop stock."""
from __future__ import annotations

import asyncio
import hashlib
import math
import re
import time
import unicodedata
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import requests
from fastapi import HTTPException
from inventory_hub.file_access import local_feed_path
from sqlalchemy import cast, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH, insert
from sqlalchemy.ext.asyncio import AsyncSession

from inventory_hub import config_io
from inventory_hub.adapters.paul_lange_catalog import parse_catalog
from inventory_hub.adapters.northfinder_catalog import parse_catalog as parse_northfinder
from inventory_hub.adapters.sloger_catalog import parse_catalog as parse_sloger
from inventory_hub.adapters.sk_profi_bike_catalog import parse_catalog as parse_sk_profi_bike
from inventory_hub.adapters.schindler_catalog import parse_catalog as parse_schindler
from inventory_hub.adapters.cyklo_zitny_catalog import parse_catalog as parse_cyklo_zitny
from inventory_hub.adapters.silvini_catalog import parse_catalog as parse_silvini
from inventory_hub.adapters.bike_brothers_catalog import parse_catalog as parse_bike_brothers
from inventory_hub.adapters.zookee_catalog import parse_catalog as parse_zookee
from inventory_hub.adapters.husky_catalog import parse_catalog as parse_husky
from inventory_hub.adapters.ticket_to_the_moon_catalog import parse_catalog as parse_ticket_to_the_moon
from inventory_hub.adapters.ariga_catalog import parse_catalog as parse_ariga
from inventory_hub.adapters.vertone_catalog import parse_catalog as parse_vertone
from inventory_hub.adapters.activent_catalog import parse_catalog as parse_activent
from inventory_hub.adapters.gramino_catalog import parse_catalog as parse_gramino
from inventory_hub.adapters.lasting_catalog import parse_catalog as parse_lasting
from inventory_hub.catalog_types import CatalogDisplayProduct, CatalogPage, CatalogProduct, CatalogRow, CatalogSelection
from inventory_hub.db_models import FeedRunStatus, Product, Shop, Supplier, SupplierFeed, SupplierFeedItemRaw, SupplierFeedRun, SupplierProduct
from inventory_hub.db_models_ext import ShopProduct, ShopProductContent
from inventory_hub.services.catalog_identity import cached_identities, parent_shop_code
from inventory_hub.services.catalog_sort import variant_sort_key


class CatalogError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.status = code, status


PARSERS = {"paul-lange": parse_catalog, "northfinder": parse_northfinder, "sloger": parse_sloger,
           "sk-profi-bike": parse_sk_profi_bike, "schindler": parse_schindler, "cyklo-zitny": parse_cyklo_zitny,
           "silvini": parse_silvini, "bike-brothers": parse_bike_brothers, "zookee": parse_zookee,
           "husky": parse_husky, "ariga": parse_ariga, "lasting": parse_lasting, "gramino": parse_gramino,
           "activent-365": parse_activent, "vertone": parse_vertone,
           "ticket-to-the-moon": parse_ticket_to_the_moon}


def folded(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", value) if not unicodedata.combining(c)).casefold().strip()


def supplier_config(supplier: str) -> dict:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,50}", supplier) or not config_io.supplier_path(supplier).is_file():
        raise CatalogError("supplier_not_found", "Supplier configuration was not found", 404)
    return config_io.load_supplier(supplier, write_back_on_load=False)


def source_config(supplier: str, cfg: dict, feed_key: str, *, require_parser: bool = True) -> tuple[dict, str | None]:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,50}", feed_key):
        raise CatalogError("invalid_feed_key", "Invalid listing feed key")
    source = (cfg.get("feeds", {}).get("sources", {}) or {}).get(feed_key)
    if not isinstance(source, dict) or feed_key == "stock" or source.get("type") == "stock":
        raise CatalogError("listing_feed_not_configured", "Select a configured listing feed")
    if source.get("mode") == "ariga-b2b" and supplier != "ariga":
        raise CatalogError("feed_mode_invalid", "ARIGA B2B is available only for ARIGA", 422)
    parser_name = source.get("catalog_parser") or (cfg.get("adapter_settings", {}).get("catalog") or {}).get("parser")
    if not parser_name and supplier in PARSERS:
        parser_name = supplier
    if source.get("mode") == "ariga-b2b" and parser_name != "ariga":
        raise CatalogError("feed_mode_invalid", "ARIGA B2B requires the ARIGA parser", 422)
    if require_parser and parser_name not in PARSERS:
        raise CatalogError("catalog_parser_unavailable", "A catalog parser is not available for this supplier", 422)
    return source, parser_name


def _source_configured(source: dict) -> bool:
    if source.get("mode") == "ariga-b2b":
        from inventory_hub.services.ariga_b2b import configured
        return configured(source)
    remote = source.get("remote") or {}
    if source.get("mode") != "local" and isinstance(remote.get("urls"), list) and remote["urls"]:
        return True
    location = source.get("local_path") if source.get("mode") == "local" else remote.get("url")
    return bool(isinstance(location, str) and location.strip())


def _download(supplier: str, source: dict, feed_key: str, *, max_elapsed_seconds: float | None = None,
              max_size_bytes: int = 100 * 1024 * 1024, directory: Path | None = None,
              first_index: bool = False) -> Path:
    directory = directory if directory is not None else config_io.supplier_path(supplier).parent / "feeds" / "xml"
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"catalog_{feed_key}_{datetime.now(timezone.utc):%Y%m%dT%H%M%S}_{uuid4().hex[:8]}.xml"
    temporary = destination.with_suffix(".part")
    unpacked = destination.with_suffix(".unpacked.part")
    limit = min(max_size_bytes, 100 * 1024 * 1024)
    started_monotonic = time.monotonic()
    try:
        if source.get("mode") == "ariga-b2b":
            if supplier != "ariga":
                raise CatalogError("feed_mode_invalid", "ARIGA B2B is available only for ARIGA", 422)
            from inventory_hub.services.ariga_b2b import download
            return download(source, destination, max_elapsed_seconds=max_elapsed_seconds, max_size_bytes=limit,
                            first_index=first_index)
        if source.get("mode", "remote") != "local" and "urls" in (source.get("remote") or {}):
            if (source.get("catalog_parser") or supplier) != "sloger":
                raise CatalogError("feed_urls_unsupported", "Multiple listing URLs are supported only by the Sloger parser")
            from inventory_hub.adapters.sloger_feed import aggregate_catalog_sources, SlogerFeedError
            try:
                return aggregate_catalog_sources(
                    source, destination,
                    lambda child, index, size_budget, time_budget: _download(
                        supplier, child, f"{feed_key}_source_{index:02d}",
                        max_elapsed_seconds=time_budget, max_size_bytes=size_budget, directory=directory),
                    max_elapsed_seconds=max_elapsed_seconds, max_size_bytes=limit,
                )
            except SlogerFeedError as error:
                raise CatalogError(error.code, str(error), error.status) from None
        if source.get("mode", "remote") == "local":
            local = Path(source.get("local_path") or "")
            if not local.is_absolute():
                local = config_io.supplier_path(supplier).parent / local
            try:
                local = local_feed_path(config_io.DATA_ROOT, local)
            except HTTPException:
                raise CatalogError("feed_file_missing", "Local feed must be an existing file in a supplier feeds directory", 404) from None
            if local.stat().st_size > limit:
                raise CatalogError("feed_too_large", "Feed exceeds the download size limit", 413)
            temporary.write_bytes(local.read_bytes())
        else:
            remote = source.get("remote") or {}
            url = remote.get("url") or ""
            if not url.startswith(("https://", "http://")):
                raise CatalogError("feed_url_missing", "The listing feed URL is not configured")
            method = str(remote.get("method") or "GET").upper()
            if method not in ("GET", "POST"):
                raise CatalogError("feed_method_invalid", "Feed download supports GET or POST")
            with requests.Session() as session:
                session.headers.update({"User-Agent": "InventoryHub/catalog", **(remote.get("headers") or {})})
                params = dict(remote.get("params") or {})
                auth = remote.get("auth") or {}
                mode = auth.get("mode") or auth.get("type") or "none"
                if mode == "basic":
                    session.auth = (auth.get("basic_user") or auth.get("username") or "", auth.get("basic_pass") or auth.get("password") or "")
                elif mode in ("token", "bearer", "header"):
                    token = auth.get("token") or auth.get("value") or ""
                    session.headers[auth.get("header_name") or auth.get("header") or "Authorization"] = ("Bearer " + token) if mode == "bearer" else token
                elif mode == "cookie":
                    session.headers["Cookie"] = auth.get("cookie") or ""
                elif mode == "query":
                    params[auth.get("name") or "token"] = auth.get("value") or auth.get("token") or ""
                elif mode != "none":
                    raise CatalogError("feed_auth_invalid", "Unsupported feed authentication mode")
                with session.request(method, url, params=params, data=remote.get("body"),
                                     timeout=(15, 120), stream=True,
                                     verify=remote.get("verify_ssl", True)) as response:
                    if response.status_code >= 400:
                        code = {401: "feed_auth_failed", 403: "feed_auth_failed", 404: "feed_not_found", 429: "feed_rate_limited"}.get(response.status_code, "feed_http_error")
                        error = CatalogError(code, f"Feed download returned HTTP {response.status_code}", 502)
                        if response.status_code == 429 and method == "GET" and (source.get("catalog_parser") or supplier) == "sloger":
                            from inventory_hub.adapters.sloger_feed import retry_after_seconds
                            error.retry_after_seconds = retry_after_seconds(response.headers.get("Retry-After"))
                        raise error
                    size = 0
                    with temporary.open("wb") as output:
                        for chunk in response.iter_content(65536):
                            if max_elapsed_seconds is not None and time.monotonic() - started_monotonic > max_elapsed_seconds:
                                raise CatalogError("feed_timeout", "The supplier exceeded the feed download deadline", 504)
                            size += len(chunk)
                            if size > limit:
                                raise CatalogError("feed_too_large", "Feed exceeds the download size limit", 413)
                            output.write(chunk)
        if not temporary.stat().st_size:
            raise CatalogError("feed_empty", "The supplier returned an empty feed", 502)
        with temporary.open("rb") as incoming:
            compressed = incoming.read(2) == b"\x1f\x8b"
        if compressed:
            import gzip
            import zlib
            try:
                size = 0
                with gzip.open(temporary, "rb") as incoming, unpacked.open("wb") as output:
                    while chunk := incoming.read(65536):
                        size += len(chunk)
                        if size > limit:
                            raise CatalogError("feed_too_large", "Expanded feed exceeds the download size limit", 413)
                        if max_elapsed_seconds is not None and time.monotonic() - started_monotonic > max_elapsed_seconds:
                            raise CatalogError("feed_timeout", "The supplier exceeded the feed download deadline", 504)
                        output.write(chunk)
                if not size:
                    raise CatalogError("feed_empty", "The supplier returned an empty feed", 502)
                unpacked.replace(temporary)
            except (gzip.BadGzipFile, EOFError, zlib.error):
                raise CatalogError("feed_download_failed", "The supplier returned a damaged gzip feed", 502) from None
        temporary.replace(destination)
        return destination
    except requests.exceptions.SSLError:
        raise CatalogError("feed_tls_failed", "The supplier TLS certificate could not be verified", 502) from None
    except requests.exceptions.Timeout:
        raise CatalogError("feed_timeout", "The supplier did not deliver the feed within the timeout", 504) from None
    except requests.exceptions.ConnectionError:
        raise CatalogError("feed_connection_failed", "The connection to the supplier failed or was interrupted", 502) from None
    except requests.RequestException:
        # Requests exceptions can contain credentials embedded in URLs.
        raise CatalogError("feed_download_failed", "Could not download the configured supplier feed", 502) from None
    finally:
        temporary.unlink(missing_ok=True)
        unpacked.unlink(missing_ok=True)


def download_catalog_source(supplier: str, feed_key: str = "products") -> dict:
    """Save the configured listing source, even before its parser is available."""
    cfg = supplier_config(supplier)
    source, _ = source_config(supplier, cfg, feed_key, require_parser=False)
    path = _download(supplier, source, feed_key)
    return {"supplier": supplier, "feed_key": feed_key, "status": "downloaded",
            "filename": path.name, "relpath": path.relative_to(config_io.DATA_ROOT).as_posix(),
            "size_bytes": path.stat().st_size, "downloaded_at": datetime.now(timezone.utc)}


async def _feed(db: AsyncSession, supplier: str, cfg: dict, feed_key: str, create: bool = False) -> SupplierFeed | None:
    sup = await db.scalar(select(Supplier).where(Supplier.code == supplier))
    if sup is None and create:
        sup = Supplier(code=supplier, name=cfg.get("name") or supplier,
                       adapter=cfg.get("adapter"), config_path=str(config_io.supplier_path(supplier)))
        db.add(sup)
        await db.flush()
    if sup is None:
        return None
    feed = await db.scalar(select(SupplierFeed).where(SupplierFeed.supplier_id == sup.id, SupplierFeed.code == feed_key))
    if feed is None and create:
        feed = SupplierFeed(supplier_id=sup.id, code=feed_key, name=feed_key,
                            feed_type="products", source_format="xml", mapping_config={})
        db.add(feed)
        await db.flush()
    return feed


def _lock_key(supplier: str) -> int:
    return int.from_bytes(hashlib.sha256(("supplier-catalog:" + supplier).encode()).digest()[:8], "big", signed=True)


async def store_catalog_records(db, feed, run, records, observed_at, *, deactivate_missing=True):
    """Shared atomic catalog upsert; caller holds supplier and identity locks."""
    now = observed_at
    old = {row.supplier_sku: row for row in (await db.execute(
        select(SupplierProduct.id, SupplierProduct.supplier_sku, SupplierProduct.source_feed_id,
               SupplierProduct.attributes["catalog"]["source_hash"].astext.label("source_hash"))
        .where(SupplierProduct.supplier_id == feed.supplier_id)
    )).all()}
    new_count = updated_count = 0
    for start in range(0, len(records), 200):
        chunk = records[start:start + 200]
        values = []
        for product, raw in chunk:
            previous = old.get(product.code)
            if previous and previous.source_feed_id not in (None, feed.id):
                raise CatalogError("catalog_source_conflict", f"Code {product.code} already belongs to another feed", 409)
            new_count += previous is None
            updated_count += bool(previous and previous.source_hash != product.source_hash)
            product.run_id, product.fetched_at = run.id, now
            catalog = product.model_dump(mode="json", exclude={"id", "listed"})
            attrs = {"catalog": catalog, "search_name": folded(product.name),
                     "search_code": folded(product.code), "search_shop_code": folded(product.shop_code)}
            values.append({
                "supplier_id": feed.supplier_id, "supplier_sku": product.code,
                "ean": product.eans[0] if product.eans and not product.import_blockers else None,
                "manufacturer_sku": product.manufacturer_code, "name": product.name,
                "brand": product.brand, "category": product.category if len(product.category or "") <= 255 else None,
                "description": product.description, "images": product.images, "attributes": attrs,
                "supplier_group_code": product.group_code,
                "purchase_price": product.prices.purchase_net, "purchase_currency": product.prices.currency,
                "recommended_price": product.prices.retail_gross,
                "supplier_availability_text": product.availability, "stock_qty": product.supplier_stock,
                "is_active": True, "is_discontinued": False, "source_feed_id": feed.id,
                "last_seen_run_id": run.id, "last_seen_at": now, "updated_at": now,
            })
        statement = insert(SupplierProduct).values(values)
        changes = {key: getattr(statement.excluded, key) for key in values[0] if key not in ("supplier_id", "supplier_sku")}
        # Preserve unrelated attributes created by another Hub workflow.
        changes["attributes"] = SupplierProduct.attributes.op("||")(statement.excluded.attributes)
        id_rows = (await db.execute(statement.on_conflict_do_update(
            constraint="uq_supplier_products_sku", set_=changes
        ).returning(SupplierProduct.id, SupplierProduct.supplier_sku))).all()
        id_map = {row.supplier_sku: row.id for row in id_rows}
        await db.execute(insert(SupplierFeedItemRaw), [{
            "feed_id": feed.id, "run_id": run.id, "item_hash": product.source_hash,
            "raw_data": raw, "processed": True, "processed_at": now,
            "supplier_product_id": id_map[product.code], "fetched_at": now,
        } for product, raw in chunk])
    if deactivate_missing:
        await db.execute(update(SupplierProduct).where(
            SupplierProduct.source_feed_id == feed.id,
            SupplierProduct.last_seen_run_id != run.id,
        ).values(is_active=False))
    return new_count, updated_count


async def upload_masterdata(db, supplier, upload):
    """Use exactly the same indexing and locks as a configured download."""
    from inventory_hub.services import feed_mapping
    if supplier != "ticket-to-the-moon" or not (upload.filename or "").lower().endswith(".xlsx"):
        raise CatalogError("catalog_parse_failed", "Expected a Ticket To The Moon workbook", 422)
    supplier_config(supplier)
    path = await feed_mapping.store_upload(supplier, 'products', upload, limit=12 * 1024 * 1024)
    try:
        return await refresh_catalog(db, supplier, source_path=path, expected_mapping_revision=0)
    except Exception:
        path.unlink(missing_ok=True)
        raise


async def refresh_catalog(db: AsyncSession, supplier: str, feed_key: str = "products", *,
                          source_path: Path | None = None, expected_mapping_revision: int | None = None,
                          max_download_seconds: float | None = None) -> dict:
    from inventory_hub.services import feed_mapping
    from inventory_hub.feed_mapping_types import MappingDefinition
    cfg = supplier_config(supplier)
    if supplier == "husky" and feed_key == "products" and source_path is None:
        from inventory_hub.services.husky_sync import refresh
        from inventory_hub.services.supplier_availability_source import AvailabilityError
        try:
            return await refresh(db, cfg)
        except AvailabilityError as error:
            raise CatalogError(error.code, error.code, error.status) from None
    locked = await db.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": _lock_key(supplier)})
    if not locked:
        raise CatalogError("catalog_refresh_running", "This supplier is already being refreshed", 409)
    started = datetime.now(timezone.utc)
    try:
        feed = await _feed(db, supplier, cfg, feed_key, create=True)
        mapping = await feed_mapping.mapping_row(db, supplier, feed_key)
        if expected_mapping_revision is not None and (mapping.revision if mapping else 0) != expected_mapping_revision:
            raise CatalogError("feed_mapping_conflict", "The mapping changed; reload it before applying", 409)
        native_file = (supplier == "ticket-to-the-moon" and feed_key == "products"
                       and (source_path or (feed.mapping_config or {}).get("mapping_source_path")))
        try:
            source, parser_name = source_config(supplier, cfg, feed_key, require_parser=False)
        except CatalogError as error:
            configured_source = (cfg.get("feeds", {}).get("sources") or {}).get(feed_key) or {}
            if (not (mapping or native_file) or error.code != "listing_feed_not_configured" or feed_key == "stock"
                    or configured_source.get("type") == "stock"):
                raise
            source = {"mode": "local", "local_path": str(source_path or await feed_mapping.source_path(db, supplier, feed_key))}
            parser_name = supplier if supplier in PARSERS else None
        if native_file and parser_name != supplier:
            raise CatalogError("catalog_parse_failed", "Incompatible master data parser", 422)
        if (mapping or native_file) and source_path is None and not _source_configured(source):
            # Supplier normalization can add an empty products-source placeholder.
            # An uploaded mapping source remains usable until a real location is set.
            source = {"mode": "local", "local_path": str(await feed_mapping.source_path(db, supplier, feed_key))}
        if not mapping and parser_name not in PARSERS:
            raise CatalogError("catalog_parser_unavailable", "Configure a product feed mapping for this supplier", 422)
        run_number = (await db.scalar(select(func.max(SupplierFeedRun.run_number)).where(SupplierFeedRun.feed_id == feed.id)) or 0) + 1
        run = SupplierFeedRun(feed_id=feed.id, run_number=run_number, started_at=started, status=FeedRunStatus.running)
        db.add(run)
        await db.flush()
        first_index = {}
        if (parser_name == "ariga" and source.get("mode") == "ariga-b2b"
                and not (source_path or mapping or feed.last_run_id or feed.last_run_at)
                and not await db.scalar(select(SupplierProduct.id).where(
                    SupplierProduct.source_feed_id == feed.id).limit(1))):
            first_index["first_index"] = True
        path = source_path or await asyncio.to_thread(
            _download, supplier, source, feed_key, max_elapsed_seconds=max_download_seconds, **first_index)
        if mapping:
            records = await asyncio.to_thread(feed_mapping.parse_mapped, path, supplier, cfg, feed_key,
                MappingDefinition.model_validate(mapping.definition), mapping.revision, PARSERS.get(parser_name))
        else:
            kwargs = dict(first_index)
            if parser_name == "zookee":
                stock_source = (cfg.get("feeds", {}).get("sources") or {}).get("stock")
                if stock_source and _source_configured(stock_source):
                    kwargs["stock_path"] = await asyncio.to_thread(_download, supplier, stock_source, "stock")
            records = await asyncio.to_thread(PARSERS[parser_name], path, supplier, cfg, feed_key, **kwargs)
        from inventory_hub.services.catalog_variants import normalize_singleton_groups
        normalize_singleton_groups([product for product, _ in records])
        # Order identity/source locks consistently with receiving and local
        # repair. Acquire only after the supplier download/parse has finished.
        from inventory_hub.services.product_identity import IDENTITY_WRITE_LOCK
        await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": IDENTITY_WRITE_LOCK})
        now = datetime.now(timezone.utc)
        new_count, updated_count = await store_catalog_records(db, feed, run, records, now)
        run.status, run.finished_at = FeedRunStatus.completed, now
        run.items_fetched, run.items_new, run.items_updated = len(records), new_count, updated_count
        run.items_unchanged = len(records) - new_count - updated_count
        if parser_name in ("activent-365", "vertone") and getattr(records, "excluded", None):
            run.items_error = sum(records.excluded.values())
            run.error_details = {"excluded_rows": dict(records.excluded)}
        if parser_name == "ariga" and getattr(records, "review_pages", ()):
            run.items_error = len(records.review_pages)
            run.error_details = {"ariga_review_pages": list(records.review_pages)}
        run.source_size_bytes = path.stat().st_size
        feed.last_run_id, feed.last_run_at = run.id, now
        feed.last_run_status, feed.last_run_items_count = FeedRunStatus.completed, len(records)
        feed.mapping_config = {**(feed.mapping_config or {}), "catalog_parser": parser_name,
                               "last_successful_run_id": run.id,
                               "xml_path": path.relative_to(config_io.DATA_ROOT).as_posix()}
        if parser_name == "ariga":
            feed.mapping_config = {**feed.mapping_config,
                                   "ariga_review_pages": list(getattr(records, "review_pages", ()))}
        if source_path is not None:
            feed.mapping_config = {**feed.mapping_config, "mapping_source_path": path.relative_to(config_io.DATA_ROOT).as_posix()}
        elif mapping:
            # A subsequent configured download becomes the latest remapping source.
            feed.mapping_config = {**feed.mapping_config, "mapping_source_path": path.relative_to(config_io.DATA_ROOT).as_posix()}
        if mapping:
            feed.source_format = mapping.definition.get("format", "auto")
        elif parser_name == "ticket-to-the-moon":
            feed.source_format = "xlsx"
        await db.flush()
        from inventory_hub.services.supplier_links import reconcile_source_codes
        link_reports = await reconcile_source_codes(db, supplier, [product.code for product, _raw in records], cfg)
        return {"supplier": supplier, "feed_key": feed_key, "run_id": run.id,
                "status": "completed", "items": len(records), "new": new_count,
                "updated": updated_count, "fetched_at": now,
                "groups": len({p.group_code for p, _ in records if p.group_code}),
                "warnings": sum(bool(p.warnings) for p, _ in records),
                "supplier_links": {"linked": sum(report["linked"] for report in link_reports),
                    "conflicts": sum(len(report["conflicts"]) for report in link_reports)}}
    except Exception as error:
        await db.rollback()
        # Keep the old catalog, but commit a separate failed-run audit record.
        await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _lock_key(supplier)})
        feed = await _feed(db, supplier, cfg, feed_key, create=True)
        number = (await db.scalar(select(func.max(SupplierFeedRun.run_number)).where(SupplierFeedRun.feed_id == feed.id)) or 0) + 1
        code = error.code if isinstance(error, CatalogError) else "catalog_parse_failed"
        db.add(SupplierFeedRun(feed_id=feed.id, run_number=number, started_at=started,
                              finished_at=datetime.now(timezone.utc), status=FeedRunStatus.failed,
                              error_message=code))
        feed.last_run_status = FeedRunStatus.failed
        await db.commit()
        if isinstance(error, CatalogError):
            raise
        raise CatalogError(code, "The feed could not be indexed; the last successful catalog is unchanged", 422) from None


def public_product(row: SupplierProduct, *, detail: bool = False, listed: bool = False,
                   display: bool = False) -> CatalogProduct:
    data = dict((row.attributes or {}).get("catalog") or {})
    if data.get("supplier") == "husky" and "husky_public_stock_only" in data.get("warnings", []):
        # Older snapshots stored public XML flags as supplier availability.
        # Project them as unknown without rewriting the historical evidence.
        data.update(supplier_available=None, supplier_stock=None, supplier_stock_min=None, availability="overíme")
    data.update(id=row.id, listed=listed)
    if not detail:
        for key in ("description", "manufacturer_description", "safety_information", "parameters", "static_parameters",
                    "short_description", "seo_title", "seo_description", "seo_url", "raw_fields", "mapping_provenance", "metadata"):
            data.pop(key, None)
    return (CatalogDisplayProduct if display else CatalogProduct).model_validate(data)


async def listed_codes(db: AsyncSession, shop_code: str | None) -> set[str]:
    if not shop_code:
        return set()
    rows = (await db.execute(select(Product.sku, ShopProduct.external_code)
                            .join(ShopProduct, ShopProduct.product_id == Product.id)
                            .join(Shop, Shop.id == ShopProduct.shop_id)
                            .where(Shop.code == shop_code, ShopProduct.is_listed.is_(True)))).all()
    return {code.casefold() for row in rows for code in row if code}


def _http_url(value) -> str | None:
    if not isinstance(value, str) or any(ord(c) < 32 for c in value):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme in ("https", "http") and parsed.hostname and not parsed.username and not parsed.password:
            return value
    except ValueError:
        pass
    return None


async def attach_shop_links(db: AsyncSession, shop_code: str | None, products: list[CatalogProduct]) -> None:
    """Resolve each parent's local content once; never call the shop API for links."""
    codes = {code for p in products if p.listed for code in
             [p.shop_code, *(m.code for m in p.shop_matches), *(m.parent_code for m in p.shop_matches)] if code}
    if not shop_code or not codes:
        return
    rows = (await db.execute(select(
        Product.sku, ShopProduct.external_code,
        func.coalesce(func.nullif(ShopProduct.parent_code, ""), ShopProduct.external_code).label("content_code"),
    ).select_from(Product).join(ShopProduct, ShopProduct.product_id == Product.id)
        .join(Shop, Shop.id == ShopProduct.shop_id)
        .where(Shop.code == shop_code, ShopProduct.is_listed.is_(True)))).all()
    folded_codes = {code.casefold() for code in codes}
    rows = [row for row in rows if any(code and code.casefold() in folded_codes
                                     for code in (row.sku, row.external_code))]
    if not rows:
        return
    # A legacy parent can contain thousands of variants. Extracting its large JSON
    # through the variant join repeats the same work for every matching variant.
    content = ShopProductContent.data
    parents = (await db.execute(select(
        ShopProductContent.external_code,
        func.jsonb_path_query_first(content, cast('$.descriptions[*] ? (@.language == "sk").url', JSONPATH), type_=JSONB).label("sk_url"),
        content["descriptions"][0]["url"].astext.label("default_url"),
        content["admin_url"].astext.label("admin_url"), content["active_yn"].as_boolean().label("active"),
    ).select_from(ShopProductContent).join(Shop, Shop.id == ShopProductContent.shop_id)
        .where(Shop.code == shop_code, ShopProductContent.external_code.in_({row.content_code for row in rows})))).all()
    by_parent = {row.external_code: row for row in parents}
    links = {code.casefold(): by_parent[row.content_code] for row in rows if row.content_code in by_parent
             for code in (row.sku, row.external_code) if code}
    for product in products:
        row = next((links[code.casefold()] for code in [product.shop_code, *(m.code for m in product.shop_matches),
                    *(m.parent_code for m in product.shop_matches)] if code.casefold() in links), None)
        if product.listed and row is not None:
            product.shop_url = _http_url(row.sk_url) or _http_url(row.default_url)
            product.shop_admin_url = _http_url(row.admin_url)
            product.shop_active = row.active if isinstance(row.active, bool) else None


async def _matches(db: AsyncSession, supplier: str, feed_key: str, *, q: str = "", code: str = "",
                   ean: str = "", manufacturer: str = "", sort: str = "name", shop: str | None = None,
                   listing: str = "all"):
    cfg = supplier_config(supplier)
    feed = await _feed(db, supplier, cfg, feed_key)
    if feed is None:
        source_config(supplier, cfg, feed_key)
    known = await listed_codes(db, shop)
    index = await asyncio.to_thread(cached_identities, shop)
    if feed is None:
        return None, [], known, [], index
    conditions = [SupplierProduct.source_feed_id == feed.id, SupplierProduct.is_active.is_(True),
                  SupplierProduct.attributes.has_key("catalog")]
    if q.strip():
        query = folded(q)
        conditions.append(or_(SupplierProduct.attributes["search_name"].astext.contains(query, autoescape=True),
                              SupplierProduct.attributes["search_code"].astext.contains(query, autoescape=True),
                              SupplierProduct.attributes["search_shop_code"].astext.contains(query, autoescape=True),
                              func.lower(SupplierProduct.manufacturer_sku).contains(q.strip().lower(), autoescape=True),
                              SupplierProduct.attributes["catalog"]["eans"].contains([q.strip()])))
    if code.strip():
        conditions.append(or_(SupplierProduct.attributes["search_code"].astext == folded(code),
                              SupplierProduct.attributes["search_shop_code"].astext == folded(code),
                              func.lower(SupplierProduct.manufacturer_sku) == code.strip().lower()))
    if ean.strip():
        conditions.append(SupplierProduct.attributes["catalog"]["eans"].contains([ean.strip()]))
    if manufacturer:
        conditions.append(SupplierProduct.brand == manufacturer)
    columns = [SupplierProduct.id, SupplierProduct.supplier_group_code]
    if listing in ("listed", "unlisted"):
        if not shop:
            raise CatalogError("shop_required", "Choose a shop for the listing filter")
        data = SupplierProduct.attributes["catalog"]
        columns.extend([data[k].astext.label(k) for k in ("code", "shop_code", "group_code", "variant_relationship")])
        columns.append(data["eans"].label("eans"))
    if listing == "warnings":
        conditions.append(func.jsonb_array_length(SupplierProduct.attributes["catalog"]["warnings"]) > 0)
    order = {"name": SupplierProduct.attributes["search_name"].astext,
             "code": SupplierProduct.supplier_sku, "manufacturer": SupplierProduct.brand}.get(sort)
    if order is None:
        raise CatalogError("invalid_sort", "Supported sorts: name, code, manufacturer")
    rows = (await db.execute(select(*columns)
                            .where(*conditions).order_by(order, SupplierProduct.id))).all()
    if listing in ("listed", "unlisted"):
        # Use the preview's Unicode casefold in both paths. PostgreSQL lower()
        # differs for identifiers such as STRAẞE; only small identity fields are read.
        codes = known | index.codes.keys()
        rows = [row for row in rows if (row.shop_code.casefold() in codes or
                any(ean in index.eans for ean in row.eans) or parent_shop_code(row).casefold() in index.codes) == (listing == "listed")]
    manufacturers = list((await db.scalars(select(SupplierProduct.brand).where(
        SupplierProduct.source_feed_id == feed.id, SupplierProduct.is_active.is_(True),
        SupplierProduct.brand.is_not(None)).distinct().order_by(SupplierProduct.brand))).all())
    return feed, rows, known, manufacturers, index


async def catalog_page(db: AsyncSession, supplier: str, feed_key: str = "products", *,
                       page: int = 1, page_size: int = 50, grouped: bool = True, **filters) -> CatalogPage:
    feed, matches, known, manufacturers, index = await _matches(db, supplier, feed_key, **filters)
    groups: OrderedDict[str, list[int]] = OrderedDict()
    for row in matches:
        key = "group:" + row.supplier_group_code if grouped and row.supplier_group_code else "item:" + str(row.id)
        groups.setdefault(key, []).append(row.id)
    selected = list(groups.items())[(page - 1) * page_size:page * page_size]
    ids = [id for _, group_ids in selected for id in group_ids]
    data = {p.id: p for p in (await db.scalars(select(SupplierProduct).where(SupplierProduct.id.in_(ids)))).all()} if ids else {}
    items = []
    for key, group_ids in selected:
        products = [public_product(data[id], display=True,
            listed=(data[id].attributes["catalog"]["shop_code"].casefold() in known)) for id in group_ids]
        for product in products:
            product.shop_matches = index.matches(product)
            product.listed = product.listed or bool(product.shop_matches)
        is_group = key.startswith("group:")
        if is_group:
            products.sort(key=variant_sort_key)
        items.append(CatalogRow(key=key, product=products[0], is_group=is_group,
                                variants_count=len(products) if is_group else 0,
                                matching_ids=group_ids, variants=products if is_group else []))
    from inventory_hub.services.catalog_hub_identity import attach as attach_hub_identity
    await attach_hub_identity(db, [p for item in items for p in (item.variants or [item.product])], data)
    await attach_shop_links(db, filters.get("shop"), [p for item in items for p in (item.variants or [item.product])])
    from inventory_hub.services.catalog_shop_images import attach as attach_shop_images
    await attach_shop_images(db, supplier, [p for item in items for p in (item.variants or [item.product])])
    return CatalogPage(supplier=supplier, feed_key=feed_key, run_id=feed.last_run_id if feed else None,
                       fetched_at=feed.last_run_at if feed else None, total=len(groups), total_items=len(matches),
                       page=page, page_size=page_size, pages=math.ceil(len(groups) / page_size),
                       manufacturers=manufacturers, items=items, shop_checked_at=index.checked_at)


async def catalog_selection(db: AsyncSession, supplier: str, feed_key: str = "products", **filters) -> CatalogSelection:
    feed, matches, _, _, _ = await _matches(db, supplier, feed_key, **filters)
    return CatalogSelection(supplier=supplier, feed_key=feed_key, run_id=feed.last_run_id if feed else None,
                            ids=[row.id for row in matches], total=len(matches))


async def selected_products(db: AsyncSession, supplier: str, feed_key: str, ids: list[int], run_id: int | None = None) -> list[CatalogProduct]:
    cfg = supplier_config(supplier)
    feed = await _feed(db, supplier, cfg, feed_key)
    if feed is None or (run_id is not None and feed.last_run_id != run_id):
        raise CatalogError("catalog_changed", "The catalog changed; reload your selection", 409)
    rows = (await db.scalars(select(SupplierProduct).where(
        SupplierProduct.id.in_(ids), SupplierProduct.source_feed_id == feed.id,
        SupplierProduct.is_active.is_(True), SupplierProduct.attributes.has_key("catalog")
    ))).all()
    if len(rows) != len(set(ids)):
        raise CatalogError("catalog_items_missing", "Some selected products are no longer in this supplier feed", 409)
    by_id = {row.id: public_product(row, detail=True) for row in rows}
    from inventory_hub.services.catalog_shop_images import attach as attach_shop_images
    await attach_shop_images(db, supplier, list(by_id.values()))
    return await normalize_stored_groups(db, [by_id[id] for id in dict.fromkeys(ids)])


async def normalize_stored_groups(db, products):
    """Also handle catalogs cached before singleton normalization was introduced."""
    from inventory_hub.services.catalog_variants import normalize_singleton_groups
    groups = {p.group_code for p in products if p.group_code and p.variant_relationship == 'explicit'}
    if not groups:
        return products
    rows = (await db.execute(select(Supplier.code, SupplierFeed.code,
        SupplierProduct.supplier_group_code, func.count(SupplierProduct.id))
        .select_from(SupplierProduct)
        .join(Supplier, Supplier.id == SupplierProduct.supplier_id)
        .join(SupplierFeed, SupplierFeed.id == SupplierProduct.source_feed_id)
        .where(Supplier.code.in_({p.supplier for p in products}),
               SupplierFeed.code.in_({p.feed_key for p in products}),
               SupplierProduct.supplier_group_code.in_(groups), SupplierProduct.is_active.is_(True),
               SupplierProduct.attributes.has_key('catalog'))
        .group_by(Supplier.code, SupplierFeed.code, SupplierProduct.supplier_group_code))).all()
    return normalize_singleton_groups(products, {(supplier, feed, group): count for supplier, feed, group, count in rows})


async def catalog_detail(db: AsyncSession, supplier: str, product_id: int, include_variants: bool = True, shop: str | None = None) -> dict:
    supplier_config(supplier)
    row = await db.scalar(select(SupplierProduct).join(Supplier).where(
        SupplierProduct.id == product_id, Supplier.code == supplier, SupplierProduct.attributes.has_key("catalog")))
    if row is None:
        raise CatalogError("catalog_product_missing", "Product was not found in this supplier catalog", 404)
    known = await listed_codes(db, shop)
    product = public_product(row, detail=True, display=True, listed=row.attributes["catalog"]["shop_code"].casefold() in known)
    variants = []
    sources = {row.id: row}
    if include_variants and row.supplier_group_code:
        siblings = (await db.scalars(select(SupplierProduct).where(
            SupplierProduct.source_feed_id == row.source_feed_id,
            SupplierProduct.supplier_group_code == row.supplier_group_code,
            SupplierProduct.is_active.is_(True)).order_by(SupplierProduct.supplier_sku))).all()
        sources.update((p.id, p) for p in siblings)
        variants = [public_product(p, detail=True, display=True,
            listed=p.attributes["catalog"]["shop_code"].casefold() in known) for p in siblings]
        variants.sort(key=variant_sort_key)
    index = await asyncio.to_thread(cached_identities, shop)
    for item in [product, *variants]:
        item.shop_matches = index.matches(item)
        item.listed = item.listed or bool(item.shop_matches)
    from inventory_hub.services.catalog_hub_identity import attach as attach_hub_identity
    await attach_hub_identity(db, [product, *variants], sources)
    await attach_shop_links(db, shop, [product, *variants])
    from inventory_hub.services.catalog_shop_images import attach as attach_shop_images
    await attach_shop_images(db, supplier, [product, *variants])
    raw = await db.scalar(select(SupplierFeedItemRaw.raw_data).where(
        SupplierFeedItemRaw.supplier_product_id == product_id, SupplierFeedItemRaw.run_id == row.last_seen_run_id,
        SupplierFeedItemRaw.raw_data.has_key("xml") if supplier == "husky" else True))
    return {"product": product, "variants": variants, "source_fields": (raw or {}).get("fields", {}),
            "source_xml": (raw or {}).get("xml", ""), "active": row.is_active}


async def catalog_status(db: AsyncSession, supplier: str, feed_key: str = "products") -> dict:
    from inventory_hub.feed_mapping_models import ProductFeedMapping
    cfg = supplier_config(supplier)
    mapped = set((await db.scalars(select(ProductFeedMapping.feed_key).join(Supplier)
                    .where(Supplier.code == supplier, ProductFeedMapping.shop_code == ""))).all())
    sources = []
    for key, source in (cfg.get("feeds", {}).get("sources", {}) or {}).items():
        if key == "stock" or not isinstance(source, dict) or source.get("type") == "stock":
            continue
        try:
            _, parser = source_config(supplier, cfg, key)
        except CatalogError:
            parser = None
        configured = _source_configured(source)
        if not configured and (key in mapped or (supplier == "ticket-to-the-moon" and key == "products")):
            saved = await _feed(db, supplier, cfg, key)
            configured = bool(saved and (saved.mapping_config or {}).get("mapping_source_path"))
        sources.append({"key": key, "name": source.get("name") or key, "supported": parser is not None or key in mapped,
                        "configured": configured})
    if supplier == "ticket-to-the-moon":
        mapped.add("products")
    for key in sorted(mapped - {source["key"] for source in sources}):
        saved = await _feed(db, supplier, cfg, key)
        sources.append({"key": key, "name": key, "supported": True,
                        "configured": bool(saved and (saved.mapping_config or {}).get("mapping_source_path"))})
    feed = await _feed(db, supplier, cfg, feed_key)
    shops = []
    for shop in (await db.scalars(select(Shop).where(Shop.is_active.is_(True)).order_by(Shop.name))).all():
        shop_cfg = config_io.load_shop(shop.code)
        ready = all(shop_cfg.get(key) for key in ("upgates_api_base_url", "upgates_login", "upgates_api_key"))
        shops.append({"code": shop.code, "name": shop.name, "ready": bool(ready)})
    adapter = cfg.get("adapter_settings") or {}
    vat = (adapter.get("vat_rate", adapter.get("vat", cfg.get("vat_rate", 23)))
           if supplier == "sloger" else adapter.get("vat", 23))
    return {"supplier": supplier, "name": cfg.get("name") or supplier, "sources": sources,
            "default_shop": cfg.get("default_shop") or ("biketrek" if supplier == "sloger" else None),
            "feed_key": feed_key, "run_id": feed.last_run_id if feed else None,
            "last_successful_at": feed.last_run_at if feed else None,
            "status": feed.last_run_status.value if feed and feed.last_run_status else "not_downloaded",
            **({"ariga_review_pages": (feed.mapping_config or {}).get("ariga_review_pages", [])}
               if supplier == "ariga" and feed else {}),
            "items": feed.last_run_items_count if feed else 0, "shops": shops,
            "defaults": {"category_code": adapter.get("default_category", "K00090"),
                         "currency": (adapter.get("catalog") or {}).get("currency", "EUR"),
                         "vat_percent": str(vat)}}
