"""Supplier capabilities and evidence from Hub data. No external calls on page load."""
from dataclasses import dataclass
from datetime import date

from sqlalchemy import text

from inventory_hub import config_io
from inventory_hub.adapters import invoice_pdf
from inventory_hub.services import catalog, invoice_progress, sloger_credentials
from inventory_hub.services.supplier_catalog_coverage import catalog_coverage
from inventory_hub.services.supplier_shop_coverage import shop_coverage


@dataclass(frozen=True)
class Connection:
    code: str
    name: str
    is_active: bool
    feed_configured: bool | None
    b2b_configured: bool | None
    config_error: bool = False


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
    for key in cfg["feeds"]["sources"]:
        try:
            source, _ = catalog.source_config(code, cfg, key, require_parser=False)
        except catalog.CatalogError:
            continue
        if source.get("mode") == "ariga-b2b":
            b2b = b2b or catalog._source_configured(source)
        else:
            feed = feed or catalog._source_configured(source)
    return Connection(code, cfg.get("name") or code, cfg.get("is_active", True), feed, b2b)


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


async def report(db, configs, year):
    roster = await invoice_progress.supplier_roster(db, configs.values())
    goods = {key: owner for key, owner in roster.items() if not owner["service"]}
    codes = {owner["code"] for owner in goods.values() if owner["code"]}
    # A mapped local file can be the listing source even without a remote URL.
    local_feeds = set(await db.scalars(text("""
        SELECT s.code FROM suppliers s JOIN supplier_feeds f ON f.supplier_id = s.id
        JOIN product_feed_mappings m ON m.supplier_id = s.id AND m.feed_key = f.code
        WHERE m.shop_code = '' AND f.feed_type = 'products' AND f.code <> 'stock'
          AND f.is_active AND coalesce(f.mapping_config->>'mapping_source_path', '') <> ''
    """)))
    invoices = await _invoices(db, year)
    catalogs = await catalog_coverage(db, codes)
    shops, unassigned = await shop_coverage(db, codes)
    items = []
    for subject, owner in goods.items():
        code = owner["code"]
        connection = configs.get(code)
        items.append({
            "subject": subject, "code": code, "name": owner["name"], "aliases": owner["aliases"],
            "card": owner["card"],
            "feed_configured": (code in local_feeds or connection.feed_configured) if connection else None,
            "b2b_configured": connection.b2b_configured if connection else None,
            "formats": _formats(code) if code else None,
            "invoices": invoices.get(code, dict(total=0, parsed=0, headers=0, credits=0)) if code else None,
            "coverage": {**catalogs[code], **shops[code]} if code else None,
        })
    return {"year": year, "items": items, "unassigned": unassigned}
