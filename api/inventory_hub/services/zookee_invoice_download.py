"""Authenticated Zookee invoice downloads into the existing purchase archive."""
import asyncio
from calendar import monthrange
from datetime import date
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup
import httpx
from sqlalchemy import text

from inventory_hub.adapters import invoice_isdoc, zookee_invoice
from inventory_hub.database import get_session_context
from inventory_hub.services import invoice_archive, invoice_upload

ORIGIN = "https://www.zookee.cz"
LIST = "/ucet/faktury/"
LOGIN = "/prihlaseni/"
MAX_PDF = 20 * 1024 * 1024


class DownloadError(ValueError):
    pass


async def read(client, path, *, data=None, limit=2 * 1024 * 1024):
    async with client.stream("POST" if data else "GET", path, data=data) as response:
        if data and response.status_code in (302, 303):
            return b""  # Always open our fixed invoice page after login.
        if response.status_code != 200:
            raise DownloadError("zookee_portal_unavailable")
        content = bytearray()
        async for part in response.aiter_bytes():
            if len(content) + len(part) > limit:
                raise DownloadError("zookee_file_too_large")
            content.extend(part)
        return bytes(content)


def listing(html):
    page = BeautifulSoup(html, "html.parser")
    if not any(h.get_text(" ", strip=True).casefold() == "moje faktury" for h in page.select("h1")):
        raise DownloadError("zookee_login_failed")
    numbers = {}
    for link in page.select("table tr a[href]"):
        url = urljoin(ORIGIN, link["href"])
        match = re.fullmatch(re.escape(ORIGIN) + r"/ucet/faktura/([0-9]{1,40})/", url)
        row = link.find_parent("tr").find("td")
        if not match or row is None or re.sub(r"^č\.\s*", "", row.get_text(strip=True)) != match[1]:
            raise DownloadError("zookee_invoice_list_changed")
        numbers[match[1]] = None
    if not numbers or len(numbers) > 500:
        raise DownloadError("zookee_invoice_list_unverified")
    return numbers


def eligible(pdf, number, buyer, start, end):
    original = invoice_isdoc.extract_pdf(pdf, "Zookee")
    root = invoice_isdoc.read_invoice(original)
    field = invoice_isdoc.field
    if field(root, "ID") != number or field(root, "AccountingSupplierParty/Party/PartyIdentification/ID") != "26001217":
        raise DownloadError("zookee_invoice_identity_conflict")
    if field(root, "AccountingCustomerParty/Party/PartyIdentification/ID") != buyer:
        return False
    if not start <= date.fromisoformat(field(root, "IssueDate")) <= end:
        return False
    zookee_invoice.parse_isdoc(original)
    return True


async def refresh(download, months, today=None):
    login = (download.get("web") or {}).get("login") or {}
    buyer = str(download.get("buyer_company_id") or "").strip()
    if not login.get("username") or not login.get("password") or not re.fullmatch(r"[0-9]{8}", buyer):
        raise DownloadError("zookee_invoice_credentials_or_buyer_missing")
    if not 1 <= months <= 120:
        raise DownloadError("zookee_invoice_period_invalid")
    end = today or date.today()
    year, month = divmod(end.year * 12 + end.month - 1 - months, 12)
    start = date(year, month + 1, min(end.day, monthrange(year, month + 1)[1]))
    report = {"downloaded": 0, "skipped": 0, "failed": 0, "pages": 1, "errors": [], "log_files": []}
    async with get_session_context() as db:
        complete = set((await db.execute(text("""
            SELECT i.invoice_number FROM uploaded_invoices i JOIN suppliers s ON s.id=i.supplier_id
            WHERE s.code='zookee' AND i.direction='purchase' AND
              (i.archived_at IS NOT NULL OR (i.is_parsed AND EXISTS (
                SELECT 1 FROM invoice_files f WHERE f.invoice_id=i.id AND f.role='original' AND f.file_type='pdf')))
        """))).scalars())
    async with httpx.AsyncClient(base_url=ORIGIN, follow_redirects=False, timeout=30) as client:
        await read(client, LOGIN, data={"login": login["username"], "password": login["password"], "url": LIST})
        numbers = listing(await read(client, LIST))
        for number in numbers:
            if number in complete:
                report["skipped"] += 1
                continue
            try:
                pdf = await read(client, f"/ucet/faktura/{number}/", limit=MAX_PDF)
                if not await asyncio.to_thread(eligible, pdf, number, buyer, start, end):
                    report["skipped"] += 1
                    continue
                async with get_session_context() as db:
                    result = await invoice_upload.upload(db, supplier_code="zookee", filename=number + ".pdf",
                        content=pdf, invoice_number=number, actor="zookee-b2b", historical_import=True)
                if result["processing"]["status"] != "complete":
                    raise DownloadError("zookee_invoice_requires_review")
                report["skipped" if result["replayed"] else "downloaded"] += 1
            except (ValueError, httpx.HTTPError, invoice_archive.InvoiceArchiveError):
                report["failed"] += 1
                report["errors"].append(f"{number}: zookee_invoice_requires_review")
    return {**report, "ok": not report["failed"],
            "archive": {"status": "attention" if report["failed"] else "completed"}}
