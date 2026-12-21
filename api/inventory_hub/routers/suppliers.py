# -*- coding: utf-8 -*-
"""
Suppliers Router - v2.0
Full CRUD, version history, URL validation, invoice upload
"""
from __future__ import annotations

import os
import asyncio
import re
import json
import shutil
import hashlib
import requests as _requests_module
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Dict, Any, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, UploadFile, File, Form, Query, Request
from inventory_hub.access import admin_access, operator_access
from inventory_hub.database import get_session
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel, Field

from inventory_hub.services import invoice_portals, readiness_cards, supplier_brand_rules
from inventory_hub.services.inventory_matching import job as matching
from inventory_hub.settings import settings
from inventory_hub.config_normalize import (
    SupplierPriceCoefficientError,
    normalize_supplier_availability,
    normalize_supplier_price_coefficients,
)
from inventory_hub.config_io import (
    load_supplier as _load_supplier,
    save_supplier as _save_supplier,
    save_supplier_history as _save_to_history,
    supplier_prefix_status,
    supplier_path,
    DATA_ROOT,
)
from inventory_hub.supplier_prefix import SupplierPrefixError, get_supplier_prefix
from inventory_hub.config_secrets import ConfigSecretError, config_patch, public_config

from inventory_hub.adapters.pl_feed_convert import convert_xml_to_upgates

router = APIRouter(tags=["suppliers"])

# -----------------------------------------------------------------------------
# Constants
# -----------------------------------------------------------------------------


# -----------------------------------------------------------------------------
# Pydantic Models
# -----------------------------------------------------------------------------
class SupplierSummary(BaseModel):
    """Summary info for supplier list"""
    code: str
    name: str
    is_active: bool
    product_prefix: str
    product_prefix_locked: bool = False
    product_prefix_lock_reason: Optional[str] = None
    config_error: Optional[str] = None
    invoice_count: int
    listing_feed_keys: list[str] = Field(default_factory=list)
    feed_mode: str  # "remote" | "local" | "none"
    download_strategy: str  # "web" | "manual" | "api" | "disabled"
    last_invoice_date: Optional[str] = None
    last_feed_sync: Optional[str] = None


class SupplierHistoryEntry(BaseModel):
    """Single history version entry"""
    version: str  # timestamp-based filename
    timestamp: str  # ISO format
    size_bytes: int
    changes_summary: Optional[str] = None


class ValidationResult(BaseModel):
    """Result of config validation"""
    valid: bool
    errors: List[str]
    warnings: List[str]
    feed_url_reachable: Optional[bool] = None
    login_url_reachable: Optional[bool] = None


class SupplierCreateRequest(BaseModel):
    """Request to create new supplier"""
    code: str
    name: str
    product_prefix: str = ""
    download_strategy: str = "manual"


# -----------------------------------------------------------------------------
# Helper Functions
# -----------------------------------------------------------------------------
def _prefix_http_error(error: SupplierPrefixError) -> HTTPException:
    return HTTPException(status_code=error.status, detail={"code": error.code, "message": str(error)})


def io_load_supplier(supplier: str, write_back_on_load: bool = True) -> Dict[str, Any]:
    try:
        return _load_supplier(supplier, write_back_on_load=write_back_on_load)
    except SupplierPrefixError as error:
        raise _prefix_http_error(error) from None


def io_save_supplier(supplier: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
    try:
        _validate_price_coefficients(cfg)
        return _save_supplier(supplier, cfg)
    except SupplierPrefixError as error:
        raise _prefix_http_error(error) from None


def _validate_price_coefficients(cfg: Dict[str, Any]) -> None:
    if cfg.get("default_shop") not in (None, "", "biketrek", "xtrek"):
        raise HTTPException(status_code=422, detail={"code": "invalid_default_shop", "message": "Choose BIKETREK or xTrek"})
    try:
        adapter = cfg.get("adapter_settings") or {}
        if isinstance(adapter, dict):
            normalize_supplier_price_coefficients(adapter.get("price_coefficients"))
        if "price_coefficients" in cfg:
            normalize_supplier_price_coefficients(cfg["price_coefficients"])
    except SupplierPriceCoefficientError as error:
        raise HTTPException(status_code=422, detail={"code": "invalid_price_coefficient", "message": str(error)}) from None


def _config_response(supplier: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
    try:
        return {**public_config(cfg), **supplier_prefix_status(supplier)}
    except SupplierPrefixError as error:
        raise _prefix_http_error(error) from None


def _suppliers_root() -> Path:
    """Root directory for all suppliers"""
    return DATA_ROOT / "suppliers"


def _supplier_dir(supplier: str) -> Path:
    """Directory for specific supplier"""
    return supplier_path(supplier).parent


def _history_dir(supplier: str) -> Path:
    """History directory for supplier configs"""
    return _supplier_dir(supplier) / "config_history"


def _invoices_csv_dir(supplier: str) -> Path:
    """Invoices CSV directory"""
    return _supplier_dir(supplier) / "invoices" / "csv"


def _invoices_pdf_dir(supplier: str) -> Path:
    """Invoices PDF directory"""
    return _supplier_dir(supplier) / "invoices" / "pdf"


def _index_path(supplier: str) -> Path:
    """Invoice index path"""
    return _supplier_dir(supplier) / "invoices" / "index.latest.json"


def _sanitize_code(code: str) -> str:
    """Sanitize supplier code to safe directory name"""
    code = code.lower().strip()
    code = re.sub(r'\s+', '-', code)
    code = re.sub(r'[^a-z0-9\-_]', '', code)
    return code or "unnamed"


def _list_supplier_codes() -> List[str]:
    """List all supplier codes from filesystem"""
    root = _suppliers_root()
    if not root.exists():
        return []

    codes = []
    for item in root.iterdir():
        if item.is_dir() and not item.name.startswith('.'):
            cfg_path = item / "config.json"
            if cfg_path.exists():
                codes.append(item.name)

    return sorted(codes)


def _count_invoices(supplier: str) -> int:
    """Count CSV invoices for supplier"""
    csv_dir = _invoices_csv_dir(supplier)
    if not csv_dir.exists():
        return 0
    return len([f for f in csv_dir.iterdir() if f.suffix.lower() == '.csv'])


def _get_last_invoice_date(supplier: str) -> Optional[str]:
    """Get date of most recent invoice"""
    index_path = _index_path(supplier)
    if not index_path.exists():
        return None

    try:
        data = json.loads(index_path.read_text(encoding='utf-8'))
        invoices = data.get('invoices', [])
        if invoices:
            sorted_inv = sorted(invoices, key=lambda x: x.get('date', ''), reverse=True)
            if sorted_inv:
                return sorted_inv[0].get('date')
    except Exception:
        pass

    return None


def _get_feed_mode(cfg: Dict[str, Any]) -> str:
    """Extract feed mode from config"""
    feeds = cfg.get('feeds', {})
    current_key = feeds.get('current_key', 'products')
    sources = feeds.get('sources', {})
    source = sources.get(current_key, {})
    return source.get('mode', 'none')


def _get_download_strategy(cfg: Dict[str, Any]) -> str:
    """Extract download strategy from config"""
    invoices = cfg.get('invoices', {})
    download = invoices.get('download', {})
    return download.get('strategy', 'manual')


def _get_product_prefix(cfg: Dict[str, Any]) -> str:
    """Extract product code prefix from config"""
    return get_supplier_prefix(cfg)


def _get_supplier_name(cfg: Dict[str, Any], code: str) -> str:
    """Extract supplier name from config or derive from code"""
    name = cfg.get('name', '')
    if name:
        return name
    return '-'.join(word.capitalize() for word in code.split('-'))


def _list_history(supplier: str) -> List[SupplierHistoryEntry]:
    """List all history versions for supplier"""
    history_dir = _history_dir(supplier)
    if not history_dir.exists():
        return []

    entries = []
    for f in sorted(history_dir.iterdir(), reverse=True):
        if f.suffix != '.json':
            continue

        try:
            ts_str = f.stem
            pattern = '%Y-%m-%dT%H-%M-%S-%f' if len(ts_str) > 19 else '%Y-%m-%dT%H-%M-%S'
            ts = datetime.strptime(ts_str, pattern)
            iso_ts = ts.isoformat() + 'Z'
        except Exception:
            iso_ts = f.stem

        entries.append(SupplierHistoryEntry(
            version=f.stem,
            timestamp=iso_ts,
            size_bytes=f.stat().st_size,
            changes_summary=None
        ))

    return entries


def _load_history_version(supplier: str, version: str) -> Dict[str, Any]:
    """Load specific history version"""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", version):
        raise HTTPException(status_code=400, detail="Invalid history version")
    history_file = _history_dir(supplier) / f"{version}.json"
    if not history_file.exists():
        raise HTTPException(status_code=404, detail=f"History version '{version}' not found")

    try:
        return json.loads(history_file.read_text(encoding='utf-8'))
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to load configuration history") from None


async def _validate_url(url: str, timeout: float = 5.0) -> bool:
    """Validate URL is reachable"""
    if not url or not url.startswith(('http://', 'https://')):
        return False

    try:
        import httpx
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.head(url, follow_redirects=True)
            return resp.status_code < 500
    except Exception:
        return False


def _validate_config_syntax(cfg: Dict[str, Any]) -> ValidationResult:
    """Validate config structure and required fields"""
    errors = []
    warnings = []

    feeds = cfg.get('feeds', {})
    if not isinstance(feeds, dict):
        errors.append("'feeds' must be an object")
    else:
        sources = feeds.get('sources', {})
        if not isinstance(sources, dict):
            errors.append("'feeds.sources' must be an object")

        current_key = feeds.get('current_key', '')
        if current_key and current_key not in sources:
            warnings.append(f"'feeds.current_key' ({current_key}) not found in sources")

    invoices = cfg.get('invoices', {})
    if not isinstance(invoices, dict):
        errors.append("'invoices' must be an object")
    else:
        download = invoices.get('download', {})
        strategy = download.get('strategy', '')
        if strategy not in ('', 'web', 'manual', 'api', 'disabled', 'paul-lange-web', 'northfinder-web', 'zookee-web'):
            warnings.append(f"Unknown download strategy: '{strategy}'")

        if strategy in ('web', 'paul-lange-web', 'northfinder-web'):
            web = download.get('web', {})
            login = web.get('login', {})
            if not login.get('login_url'):
                warnings.append("Web strategy requires 'login_url' to be set")
            if not login.get('username'):
                warnings.append("Web strategy requires 'username' to be set")

    adapter = cfg.get('adapter_settings', {})
    if not isinstance(adapter, dict):
        errors.append("'adapter_settings' must be an object")
    else:
        try:
            _validate_price_coefficients(cfg)
        except HTTPException as error:
            errors.append(error.detail['message'])

    return ValidationResult(
        valid=len(errors) == 0,
        errors=errors,
        warnings=warnings
    )


# -----------------------------------------------------------------------------
# Endpoints
# -----------------------------------------------------------------------------

def _reports(request: Request):
    from inventory_hub.services.supplier_readiness import Reports
    if not hasattr(request.app.state, "supplier_reports"):
        request.app.state.supplier_reports = Reports()
    return request.app.state.supplier_reports


@router.get("/suppliers/readiness", dependencies=[Depends(operator_access)])
async def supplier_readiness_report(request: Request, year: int = Query(ge=2000, le=2100),
                                    cached: bool = False, db: AsyncSession = Depends(get_session)):
    reports = _reports(request)
    if cached:
        return reports.previous(year)
    return await reports.refresh(db, _list_supplier_codes, year)


@router.get("/suppliers/readiness/gaps", dependencies=[Depends(operator_access)])
async def supplier_readiness_gaps(request: Request, snapshot: str = Query(pattern=r"^[a-f0-9]{32}$"),
                                  supplier: str = Query(max_length=100),
                                  source: str = Query(pattern="^(feed|b2b|xtrek|xtrek_upgates|biketrek)$"),
                                  brand: str | None = Query(None, max_length=255),
                                  offset: int = Query(0, ge=0), db: AsyncSession = Depends(get_session)):
    from inventory_hub.services.supplier_readiness_detail import gap_page
    entry = _reports(request).snapshots.get(snapshot)
    if entry is None:
        raise HTTPException(409, detail={"code": "readiness_snapshot_expired"})
    return await gap_page(db, entry[1], supplier, source, brand, offset)


@router.get("/suppliers/readiness/matching", dependencies=[Depends(admin_access)])
async def inventory_matching_status(db: AsyncSession = Depends(get_session)):
    return matching.public(await matching.current(db))


@router.post("/suppliers/readiness/matching", dependencies=[Depends(admin_access)])
async def inventory_matching_command(request: Request, payload: matching.Command,
                                     db: AsyncSession = Depends(get_session)):
    user = getattr(request.state, 'hub_user', None)
    actor = f"user:{user['id']}" if user and user.get('id') is not None else 'operator-token'
    return await matching.command(db, payload, actor)


@router.post("/suppliers/readiness/portals", dependencies=[Depends(admin_access)])
async def save_invoice_portals(request: Request, payload: invoice_portals.Review,
                                db: AsyncSession = Depends(get_session)):
    from inventory_hub.services.supplier_readiness import connections
    user = getattr(request.state, 'hub_user', None)
    actor = f"user:{user['id']}" if user and user.get('id') is not None else 'operator-token'
    entry = _reports(request).snapshots.get(payload.snapshot)
    configs = await asyncio.to_thread(lambda: connections(_list_supplier_codes()))
    return await invoice_portals.save(db, payload, entry, actor, configs)


@router.post("/suppliers/readiness/brands", dependencies=[Depends(admin_access)])
async def save_readiness_brands(request: Request, payload: supplier_brand_rules.Change,
                                db: AsyncSession = Depends(get_session)):
    from inventory_hub.services.supplier_readiness import connections
    user = getattr(request.state, 'hub_user', None)
    actor = f"user:{user['id']}" if user and user.get('id') is not None else 'operator-token'
    entry = _reports(request).snapshots.get(payload.snapshot)
    configs = await asyncio.to_thread(lambda: connections(_list_supplier_codes()))
    return await supplier_brand_rules.save(db, payload, entry, configs, actor)


@router.post("/suppliers/readiness/cards/{mode}", dependencies=[Depends(admin_access)])
async def review_readiness_cards(request: Request, mode: str, payload: readiness_cards.Review,
                                 db: AsyncSession = Depends(get_session)):
    from sqlalchemy.exc import IntegrityError
    from inventory_hub.services.atomer_review_targets import ReviewError
    from inventory_hub.services.supplier_availability_source import AvailabilityError
    if (mode not in ('apply', 'preview') or (mode == 'apply') != payload.confirmed
            or payload.confirmed != bool(payload.preview_hash) or payload.confirmed != bool(payload.codes)):
        raise HTTPException(422, detail={"code": "readiness_invalid_request"})
    user = getattr(request.state, 'hub_user', None)
    actor = f"user:{user['id']}" if user and user.get('id') is not None else 'operator-token'
    try:
        entry = _reports(request).snapshots.get(payload.snapshot)
        result = await readiness_cards.prepare(db, entry, payload, _list_supplier_codes, actor)
        if payload.confirmed:
            await db.commit()
        return result
    except (readiness_cards.Changed, ReviewError, ValueError, IntegrityError, AvailabilityError) as error:
        await db.rollback()
        raise HTTPException(409, detail={"code": "readiness_snapshot_expired", "known_unapplied": True}) from error


@router.get("/suppliers", response_model=List[SupplierSummary])
def list_suppliers() -> List[SupplierSummary]:
    """List all configured suppliers with summary info"""
    from inventory_hub.services.catalog import CatalogError, source_config, _source_configured

    codes = _list_supplier_codes()
    summaries = []

    for code in codes:
        try:
            cfg = io_load_supplier(code, write_back_on_load=False)
            identity = supplier_prefix_status(code)

            listing_feed_keys = []
            for key in (cfg.get('feeds', {}).get('sources') or {}):
                try:
                    source, _ = source_config(code, cfg, key, require_parser=False)
                except CatalogError:
                    continue
                if _source_configured(source):
                    listing_feed_keys.append(key)

            summaries.append(SupplierSummary(
                code=code,
                name=_get_supplier_name(cfg, code),
                is_active=cfg.get('is_active', True),
                product_prefix=_get_product_prefix(cfg),
                product_prefix_locked=identity['product_prefix_locked'],
                product_prefix_lock_reason=identity['product_prefix_lock_reason'],
                invoice_count=_count_invoices(code),
                feed_mode=_get_feed_mode(cfg),
                listing_feed_keys=listing_feed_keys,
                download_strategy=_get_download_strategy(cfg),
                last_invoice_date=_get_last_invoice_date(code),
                last_feed_sync=cfg.get('last_feed_sync'),
            ))
        except Exception as error:
            summaries.append(SupplierSummary(
                code=code,
                name=code,
                is_active=False,
                product_prefix="",
                product_prefix_locked=True,
                config_error=(error.detail.get('message') if isinstance(error, HTTPException) and isinstance(error.detail, dict)
                              else str(error) if isinstance(error, SupplierPrefixError) else "Supplier configuration could not be read"),
                invoice_count=0,
                feed_mode="none",
                download_strategy="disabled",
            ))

    return summaries


@router.post("/suppliers", response_model=Dict[str, Any], dependencies=[Depends(admin_access)])
async def create_supplier_card(req: SupplierCreateRequest, db: AsyncSession = Depends(get_session)):
    from inventory_hub.services.invoice_progress import prepare_supplier
    from inventory_hub.services.supplier_readiness import connections
    # Serialize the name check and file creation across all Hub workers.
    await db.execute(text("SELECT pg_advisory_xact_lock(691432279)"))
    configs = await asyncio.to_thread(lambda: connections(_list_supplier_codes()))
    await prepare_supplier(db, configs.values(), _sanitize_code(req.code), req.name)
    result = await asyncio.to_thread(create_supplier, req)
    await db.commit()
    return result


def create_supplier(req: SupplierCreateRequest) -> Dict[str, Any]:
    """Create new supplier with basic config"""
    code = _sanitize_code(req.code)
    try:
        if not get_supplier_prefix({"product_code_prefix": req.product_prefix}):
            raise SupplierPrefixError("supplier_prefix_required", "New suppliers require a unique product prefix")
    except SupplierPrefixError as error:
        raise _prefix_http_error(error) from None

    if not code:
        raise HTTPException(status_code=400, detail="Invalid supplier code")

    supplier_dir = _supplier_dir(code)
    config_path = supplier_path(code)

    if config_path.exists():
        raise HTTPException(status_code=409, detail=f"Supplier '{code}' already exists")

    supplier_dir.mkdir(parents=True, exist_ok=True)
    (supplier_dir / "invoices" / "csv").mkdir(parents=True, exist_ok=True)
    (supplier_dir / "invoices" / "pdf").mkdir(parents=True, exist_ok=True)
    (supplier_dir / "feeds" / "xml").mkdir(parents=True, exist_ok=True)
    (supplier_dir / "feeds" / "converted").mkdir(parents=True, exist_ok=True)
    (supplier_dir / "imports" / "upgates").mkdir(parents=True, exist_ok=True)
    (supplier_dir / "config_history").mkdir(parents=True, exist_ok=True)

    initial_config = {
        "name": req.name,
        "is_active": True,
        "feeds": {
            "current_key": "products",
            "sources": {
                "products": {
                    "mode": "remote",
                    "local_path": None,
                    "remote": {
                        "url": "",
                        "method": "GET",
                        "headers": {},
                        "params": {},
                        "auth": {
                            "mode": "none",
                            "login_url": "",
                            "user_field": "login",
                            "pass_field": "password",
                            "username": "",
                            "password": "",
                            "cookie": "",
                            "basic_user": "",
                            "basic_pass": "",
                            "token": "",
                            "header_name": "",
                            "insecure_all": False
                        }
                    }
                }
            }
        },
        "invoices": {
            "layout": "flat",
            "months_back_default": 3,
            "download": {
                "strategy": req.download_strategy,
                "web": {
                    "login": {
                        "mode": "form",
                        "login_url": "",
                        "user_field": "login",
                        "pass_field": "password",
                        "username": "",
                        "password": "",
                        "cookie": "",
                        "basic_user": "",
                        "basic_pass": "",
                        "token": "",
                        "header_name": "",
                        "insecure_all": False
                    },
                    "base_url": "",
                    "notes": ""
                }
            }
        },
        "adapter_settings": {
            "currency": "EUR",
            "vat_rate": 20,
            "mapping": {
                "invoice_to_canon": {
                    "SCM": "",
                    "EAN": "",
                    "TITLE": "",
                    "QTY": "",
                    "UNIT_PRICE_EX": "",
                    "UNIT_PRICE_INC": None
                },
                "postprocess": {
                    "unit_price_source": "ex",
                    "product_code_prefix": req.product_prefix
                },
                "canon_to_upgates": {}
            }
        }
    }

    return _config_response(code, io_save_supplier(code, initial_config))


@router.get("/suppliers/{supplier}/config")
def get_supplier_config(supplier: str) -> Dict[str, Any]:
    """Get supplier configuration"""
    cfg = io_load_supplier(supplier, write_back_on_load=True)
    if not cfg:
        raise HTTPException(status_code=404, detail=f"Supplier '{supplier}' not found")
    return _config_response(supplier, cfg)


@router.put("/suppliers/{supplier}/config", dependencies=[Depends(admin_access)])
@router.post("/suppliers/{supplier}/config", dependencies=[Depends(admin_access)])
def put_supplier_config(supplier: str, payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    """Update supplier configuration with automatic history backup"""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON")
    current_cfg = io_load_supplier(supplier, write_back_on_load=False)
    try:
        payload = config_patch(current_cfg, payload)
    except ConfigSecretError as error:
        raise HTTPException(422, detail=str(error)) from None
    _validate_price_coefficients(payload)
    adapter = payload.get("adapter_settings", {})
    if isinstance(adapter, dict) and "manufacturer_references" in adapter:
        from inventory_hub.services.manufacturer_references import validate_references
        try:
            validate_references(adapter["manufacturer_references"])
        except ValueError:
            raise HTTPException(422, detail={"code": "manufacturer_references_invalid",
                                             "message": "Each offer needs its exact brand, GTIN, manufacturer code and evidence URL"}) from None
    if supplier == "husky" and isinstance(adapter, dict) and "husky" in adapter:
        from inventory_hub.adapters.husky_b2b import validate_options, HuskyError
        try:
            validate_options(adapter["husky"])
        except HuskyError as error:
            raise HTTPException(422, detail={"code": error.code, "message": error.code}) from None
    try:
        if not isinstance(adapter, dict):
            raise ValueError("adapter_settings must be an object")
        normalize_supplier_availability(adapter.get("availability"))
        from inventory_hub.config_normalize import normalize_availability_publication
        for key in ("availability_publication", "existing_card_matching", "catalog_image_fallback"):
            if key in adapter:
                policy = normalize_availability_publication(adapter[key], stock_option=key == "availability_publication")
                if key == "availability_publication":
                    previous = ((current_cfg or {}).get("adapter_settings") or {}).get(key) or {}
                    if (policy.get("allow_unmanaged_stock", False) != previous.get("allow_unmanaged_stock", False)
                            or policy.get("allow_unmanaged_stock") and supplier != "northfinder"):
                        raise ValueError("Use the reviewed supplier publication profile to change unmanaged stock handling")
    except ValueError as error:
        raise HTTPException(status_code=422, detail={"code": "supplier_availability_invalid", "message": str(error)}) from None
    try:
        if current_cfg:
            _save_to_history(supplier, current_cfg)
    except Exception:
        pass

    return _config_response(supplier, io_save_supplier(supplier, payload or {}))


@router.get("/suppliers/{supplier}/history", response_model=List[SupplierHistoryEntry])
def get_supplier_history(supplier: str) -> List[SupplierHistoryEntry]:
    """Get config version history for supplier"""
    if not supplier_path(supplier).exists():
        raise HTTPException(status_code=404, detail=f"Supplier '{supplier}' not found")

    return _list_history(supplier)


@router.get("/suppliers/{supplier}/history/{version}")
def get_supplier_history_version(supplier: str, version: str) -> Dict[str, Any]:
    """Get specific history version of supplier config"""
    return public_config(_load_history_version(supplier, version))


@router.post("/suppliers/{supplier}/restore/{version}", dependencies=[Depends(admin_access)])
def restore_supplier_version(supplier: str, version: str) -> Dict[str, Any]:
    """Restore supplier config from history version"""
    old_cfg = _load_history_version(supplier, version)

    try:
        current_cfg = io_load_supplier(supplier, write_back_on_load=False)
        if current_cfg:
            _save_to_history(supplier, current_cfg)
    except Exception:
        pass

    return _config_response(supplier, io_save_supplier(supplier, old_cfg))


@router.post("/suppliers/{supplier}/validate", response_model=ValidationResult, dependencies=[Depends(admin_access)])
async def validate_supplier_config(
    supplier: str,
    check_urls: bool = Query(default=False, description="Also check URL reachability")
) -> ValidationResult:
    """Validate supplier configuration syntax and optionally check URLs"""
    cfg = io_load_supplier(supplier, write_back_on_load=False)
    if not cfg:
        raise HTTPException(status_code=404, detail=f"Supplier '{supplier}' not found")

    result = _validate_config_syntax(cfg)

    if check_urls:
        feeds = cfg.get('feeds', {})
        current_key = feeds.get('current_key', 'products')
        sources = feeds.get('sources', {})
        source = sources.get(current_key, {})
        if source.get('mode') == 'remote':
            remote = source.get('remote', {})
            feed_url = remote.get('url', '')
            if feed_url:
                result.feed_url_reachable = await _validate_url(feed_url)
                if not result.feed_url_reachable:
                    result.warnings.append("Configured feed URL is not reachable")

        invoices = cfg.get('invoices', {})
        download = invoices.get('download', {})
        if download.get('strategy') in ('web', 'paul-lange-web', 'northfinder-web'):
            web = download.get('web', {})
            login = web.get('login', {})
            login_url = login.get('login_url', '')
            if login_url:
                result.login_url_reachable = await _validate_url(login_url)
                if not result.login_url_reachable:
                    result.warnings.append("Configured login URL is not reachable")

    return result


async def upload_invoice(
    supplier: str,
    file: UploadFile = File(...),
    invoice_number: Optional[str] = Query(default=None),
    db: AsyncSession = Depends(get_session),
    historical_import: Annotated[bool, Form()] = False,
):
    """Compatibility URL, identical ingestion and privacy to canonical upload."""
    from inventory_hub.routers.invoices_unified import upload_invoice as canonical_upload
    return await canonical_upload(supplier_code=supplier, file=file, invoice_number=invoice_number,
        invoice_date=None, due_date=None, vat_included=True, service_issuer=None, service_total=None,
        service_currency=None, historical_import=historical_import, db=db)


from inventory_hub.routers.invoices_unified import InvoiceRoute
router.add_api_route("/suppliers/{supplier}/upload-invoice", upload_invoice, methods=["POST"],
    dependencies=[Depends(operator_access)], route_class_override=InvoiceRoute)


@router.delete("/suppliers/{supplier}", dependencies=[Depends(admin_access)])
def delete_supplier(supplier: str, confirm: bool = Query(default=False)):
    """Delete supplier (soft delete - moves to .deleted folder)"""
    supplier_dir = _supplier_dir(supplier)

    if not supplier_dir.exists():
        raise HTTPException(status_code=404, detail=f"Supplier '{supplier}' not found")

    if not confirm:
        raise HTTPException(
            status_code=400,
            detail="Add ?confirm=true to confirm deletion"
        )

    deleted_root = _suppliers_root() / ".deleted"
    deleted_root.mkdir(parents=True, exist_ok=True)

    ts = datetime.now().strftime('%Y%m%d%H%M%S')
    deleted_path = deleted_root / f"{supplier}_{ts}"

    shutil.move(str(supplier_dir), str(deleted_path))

    return {
        "success": True,
        "message": f"Supplier '{supplier}' moved to deleted folder",
        "restore_path": str(deleted_path.relative_to(DATA_ROOT))
    }

def _feed_url_and_auth(cfg: Dict[str, Any]) -> tuple:
    """Vráti (url, auth_cfg) pre products feed z config.json"""
    feeds = cfg.get("feeds", {})
    key = feeds.get("current_key", "products")
    source = feeds.get("sources", {}).get(key, {})
    mode = source.get("mode", "remote")
    if mode == "local":
        return source.get("local_path", ""), None
    remote = source.get("remote", {})
    url = remote.get("url", "")
    auth = remote.get("auth", {})
    return url, auth


def _apply_auth(session: "requests.Session", auth: Optional[Dict]) -> None:
    """Nastav autentifikáciu na requests.Session podľa auth config."""
    if not auth:
        return
    mode = auth.get("mode", "none")
    if mode == "basic":
        u = auth.get("basic_user") or auth.get("username", "")
        p = auth.get("basic_pass") or auth.get("password", "")
        session.auth = (u, p)
    elif mode == "token" and auth.get("token"):
        hdr = auth.get("header_name", "Authorization")
        session.headers[hdr] = auth["token"]
    elif mode == "cookie" and auth.get("cookie"):
        for part in auth["cookie"].split(";"):
            part = part.strip()
            if "=" in part:
                k, v = part.split("=", 1)
                session.cookies.set(k.strip(), v.strip())


# ---- endpoint ----

def _feed_override_access(request: Request, source_url: Optional[str] = Query(None)) -> None:
    if source_url:
        admin_access(request.headers.get("authorization"), request)


@router.post("/suppliers/{supplier}/feeds/refresh", dependencies=[Depends(_feed_override_access)])
def refresh_supplier_feed(
    supplier: str,
    source_url: Optional[str] = Query(None, description="Prepíše URL z configu"),
) -> Dict[str, Any]:
    """
    Stiahni XML feed dodávateľa, ulož do feeds/xml/ a konvertuj do feeds/converted/.
    URL a auth sa berú z config.json dodávateľa (feeds.sources.products).
    """
    import requests as _req
    from inventory_hub.adapters.pl_feed_convert import convert_xml_to_upgates

    cfg = io_load_supplier(supplier, write_back_on_load=False)
    if not cfg:
        raise HTTPException(status_code=404, detail=f"Supplier '{supplier}' not found")

    url, auth = _feed_url_and_auth(cfg)
    if source_url:
        url = source_url
        auth = None

    if not url:
        raise HTTPException(status_code=400, detail="Feed URL nie je nakonfigurovaná v config.json")

    sup_dir = _supplier_dir(supplier)
    xml_dir = sup_dir / "feeds" / "xml"
    conv_dir = sup_dir / "feeds" / "converted"
    xml_dir.mkdir(parents=True, exist_ok=True)
    conv_dir.mkdir(parents=True, exist_ok=True)

    # Stiahni XML
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    try:
        sess = _req.Session()
        sess.headers["User-Agent"] = "InventoryHub/1.0"
        _apply_auth(sess, auth)
        resp = sess.get(url, timeout=120)
        resp.raise_for_status()
    except Exception:
        raise HTTPException(status_code=502, detail="Feed sa nepodarilo stiahnuť. Overte prístup a konfiguráciu zdroja.") from None

    # Ulož XML
    stem = "feed"
    xml_path = xml_dir / f"{stem}_{ts}.xml"
    xml_path.write_bytes(resp.content)

    if settings.USE_POSTGRES:
        # Downloading source data is separate from allocating product identity.
        # The old converter invents supplier-prefixed CODE values; new cards
        # must pass through the durable product preparation and SKU policy.
        cfg["last_feed_sync"] = datetime.now(timezone.utc).isoformat()
        io_save_supplier(supplier, cfg)
        return {
            "ok": True, "supplier": supplier, "url_configured": True,
            "xml_saved": xml_path.relative_to(sup_dir).as_posix(),
            "csv_saved": None, "rows_converted": 0,
            "code": "sku_preparation_required",
            "message": "Feed je stiahnutý. Karty priprav v dodávateľskom katalógu s overeným spoločným SKU.",
        }

    # Konvertuj → CSV
    adapter = cfg.get("adapter_settings", {})
    price_coeffs = adapter.get("price_coefficients", {})
    vat = int(adapter.get("vat", 23))
    category = adapter.get("default_category", "K00090")
    prefix = (
        adapter.get("mapping", {}).get("postprocess", {}).get("product_code_prefix", "")
        or adapter.get("product_code_prefix", "")
    )

    csv_path = conv_dir / f"{stem}_{ts}.csv"
    try:
        rows = convert_xml_to_upgates(
            xml_path, csv_path,
            price_coeffs=price_coeffs,
            vat=vat,
            default_category=category,
            prefix=prefix,
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Konverzia XML feedu zlyhala; overte formát zdroja.") from None

    # Ulož timestamp poslednej synchronizácie do configu
    cfg["last_feed_sync"] = datetime.now(timezone.utc).isoformat()
    io_save_supplier(supplier, cfg)

    return {
        "ok": True,
        "supplier": supplier,
        "url_configured": True,
        "xml_saved": xml_path.relative_to(sup_dir).as_posix(),
        "csv_saved": csv_path.relative_to(sup_dir).as_posix(),
        "rows_converted": rows,
    }
