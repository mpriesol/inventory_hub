"""Supplier capabilities and evidence from Hub data. No external calls on page load."""
import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from uuid import uuid4

from sqlalchemy import text

from inventory_hub import config_io
from inventory_hub.adapters import invoice_pdf
from inventory_hub.services import catalog, invoice_portals, invoice_progress, sloger_credentials
from inventory_hub.services.supplier_catalog_coverage import catalog_coverage
from inventory_hub.services.supplier_shop_coverage import shop_coverage
from inventory_hub.services.supplier_readiness_detail import Breakdown


@dataclass(frozen=True)
class Connection:
    code: str
    name: str
    is_active: bool
    feed_configured: bool | None
    b2b_configured: bool | None
    config_error: bool = False
    stock_keys: tuple[str, ...] = ()
    invoice_download_configured: bool = False


def _login_present(login):
    return all(isinstance(login.get(k), str) and login[k].strip() for k in ("username", "password"))


def _connection(code, cfg):
    web = cfg["invoices"]["download"]["web"]["login"]
    b2b = _login_present(web) or bool(web.get("mode") == "cookie" and web.get("cookie"))
    if code == "sloger" and not b2b:
        try:
            b2b = sloger_credentials.status()["configured"]
        except catalog.CatalogError:
            b2b = None
    if code == "husky":
        b2b = b2b or _login_present(cfg["adapter_settings"].get("husky") or {})
    feed = False
    stock_keys = []
    for key, raw in cfg["feeds"]["sources"].items():
        if isinstance(raw, dict) and (key == "stock" or raw.get("type") == "stock"):
            if catalog._source_configured(raw):
                stock_keys.append(key)
            continue
        try:
            source, _ = catalog.source_config(code, cfg, key, require_parser=False)
        except catalog.CatalogError:
            continue
        if source.get("mode") == "ariga-b2b":
            b2b = b2b or catalog._source_configured(source)
        else:
            feed = feed or catalog._source_configured(source)
    return Connection(code, cfg.get("name") or code, cfg.get("is_active", True), feed, b2b, stock_keys=tuple(stock_keys),
                      invoice_download_configured=invoice_portals.configured(code, cfg["invoices"]["download"]))


def connections(codes):
    result = {}
    for code in codes:
        try:
            cfg = config_io.load_supplier(code, write_back_on_load=False)
            result[code] = _connection(code, cfg)
        except (ValueError, KeyError, TypeError, AttributeError, OSError):
            # A broken configuration must not leak its contents or hide other suppliers.
            result[code] = Connection(code, code, False, None, None, config_error=True)
    return result


def _formats(code):
    formats = []
    if code in invoice_pdf.PARSERS:
        formats.append("PDF")
    if code in invoice_pdf.ISDOC_PARSERS:
        formats.append("ISDOC")
    if code == "northfinder":
        formats.extend(["XLS", "XLSX"])
    if code == "paul-lange":
        formats.append("CSV")
    return formats


async def _invoices(db, year):
    # Use the same parsed-with-items condition as the archive list. Credits are
    # separate documents and never inflate the invoice counters.
    rows = (await db.execute(text("""
        SELECT s.code, count(*) FILTER (WHERE u.document_type = 'invoice') AS invoices,
            count(*) FILTER (WHERE u.document_type = 'invoice' AND u.is_parsed AND u.items_count > 0) AS parsed,
            count(*) FILTER (WHERE u.document_type = 'invoice' AND nullif(btrim(u.original_filename), '') IS NULL
                             AND NOT (u.is_parsed AND coalesce(u.items_count, 0) > 0)) AS headers,
            count(*) FILTER (WHERE u.document_type = 'credit_note') AS credits
        FROM uploaded_invoices u JOIN suppliers s ON s.id = u.supplier_id
        WHERE u.direction = 'purchase' AND NOT u.is_service_invoice AND u.archived_at IS NULL
            AND u.invoice_date >= :start AND u.invoice_date < :end
        GROUP BY s.code
    """), {"start": date(year, 1, 1), "end": date(year + 1, 1, 1)})).mappings()
    return {row.code: dict(total=row.invoices, parsed=row.parsed, headers=row.headers, credits=row.credits)
            for row in rows}


def _availability(code, connection, settings, detail):
    separate = connection.stock_keys if connection else ()
    selected = settings.feed_key if settings else None
    if selected == "b2b" or (code in ("husky", "ariga", "sloger") and connection and connection.b2b_configured):
        kind = "b2b"
    elif selected in separate or (separate and not selected):
        kind = "stock"
    elif code in detail.availability or (selected and selected != "stock" and settings.last_success_at):
        kind = "products"
    elif separate:
        kind = "stock"
    else:
        kind = "unknown"
    return dict(source=kind, error=bool(settings and settings.last_error),
                as_of=settings.last_success_at.isoformat() if settings and settings.last_success_at else None)


async def report(db, configs, year, *, detail=None, archive=None):
    roster = await invoice_progress.supplier_roster(db, configs.values())
    goods = {key: owner for key, owner in roster.items() if not owner["service"]}
    codes = {owner["code"] for owner in goods.values() if owner["code"]}
    # A mapped local file can be the listing source even without a remote URL.
    local_feeds = set(await db.scalars(text("""
        SELECT s.code FROM suppliers s JOIN supplier_feeds f ON f.supplier_id = s.id
        LEFT JOIN product_feed_mappings m ON m.supplier_id = s.id AND m.feed_key = f.code AND m.shop_code = ''
        WHERE (m.supplier_id IS NOT NULL OR (s.code = 'ticket-to-the-moon' AND f.code = 'products'))
          AND f.feed_type = 'products' AND f.code <> 'stock'
          AND f.is_active AND coalesce(f.mapping_config->>'mapping_source_path', '') <> ''
    """)))
    invoices = await _invoices(db, year)
    checks = await invoice_progress.coverage(db, goods, year)
    revision, observations = await invoice_portals.current(db)
    detail = detail or Breakdown()
    await detail.register(db, codes, configs.values())
    await detail.invoices(db, year)
    availability = {r.code: r for r in await db.execute(text("""
        SELECT s.code, a.feed_key, a.last_success_at, a.last_error
        FROM supplier_availability_settings a JOIN suppliers s ON s.id=a.supplier_id
    """))}
    catalogs = await catalog_coverage(db, codes, detail=detail)
    for code in ("activent-365", "vertone"):
        if code in catalogs:
            await detail.preview_feed(db, code, catalogs[code])
    shops, unassigned = await shop_coverage(db, codes, detail=detail, archive=archive)
    items = []
    for subject, owner in goods.items():
        code = owner["code"]
        connection = configs.get(code)
        coverage = {**catalogs[code], **shops[code]} if code else None
        brands = detail.rows(code, coverage) if code else []
        portal = observations.get(subject) or observations.get(owner.get("previous")) or {}
        items.append({
            "invoice_download": dict(status=portal.get("status", "unknown"), checked=portal.get("checked"),
                                     configured=bool(connection and connection.invoice_download_configured)),
            "subject": subject, "code": code, "name": owner["name"], "aliases": owner["aliases"],
            "card": owner["card"], "invoice_check": checks.get(subject),
            "feed_configured": (code in local_feeds or connection.feed_configured) if connection else None,
            "b2b_configured": connection.b2b_configured if connection else None,
            "formats": _formats(code) if code else None,
            "invoices": invoices.get(code, dict(total=0, parsed=0, headers=0, credits=0)) if code else None,
            "coverage": coverage, "brands": brands,
            "availability": _availability(code, connection, availability.get(code), detail),
        })
    return {"year": year, "portal_revision": revision, "items": items, "unassigned": unassigned,
            "shop_audit": detail.shop_audit,
            "unassigned_brands": detail.unassigned_brands(), "brand_assignments": detail.assignments}


class Reports:
    """Bounded server-side snapshots for authenticated operators of this Hub."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.snapshots = OrderedDict()
        self.archive = {}

    def previous(self, year):
        return next((data for data, _ in reversed(self.snapshots.values()) if data["year"] == year), None)

    async def refresh(self, db, codes, year):
        previous = self.previous(year)
        async with self.lock:
            current = self.previous(year)
            if current is not None and current is not previous:
                return current
            configs = await asyncio.to_thread(lambda: connections(codes()))
            detail = Breakdown()
            data = await report(db, configs, year, detail=detail, archive=self.archive)
            data["as_of"] = datetime.now(timezone.utc).isoformat()
            data["snapshot"] = uuid4().hex
            self.snapshots[data["snapshot"]] = (data, detail.gaps)
            while len(self.snapshots) > 3:
                self.snapshots.popitem(last=False)
            return data
