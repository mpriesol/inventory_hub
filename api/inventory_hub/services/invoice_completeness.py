"""Compare an external checklist against the local invoice archive and record reviewed missing headers."""
from collections import Counter, defaultdict
import csv
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO, StringIO
from pathlib import Path
import re
from zipfile import ZipFile
from typing import Literal
from zoneinfo import ZoneInfo
import subprocess
import tempfile

from openpyxl import load_workbook
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pypdf import PdfReader
from sqlalchemy import text

from inventory_hub.services.invoice_archive import InvoiceArchiveError, ingest_invoice, lock_archive_owner, resolve_supplier
from inventory_hub.services.invoice_finance import amount_value, gross_amount, money
from inventory_hub.services.invoice_issuers import issuer_key


MAX_CHECKLIST_BYTES = 8 * 1024 * 1024
MAX_ROWS = 500
HEADERS = {
    "issuer": {"vystavitel", "vystavovatel", "dodavatel", "dodavatelka", "supplier", "issuer"},
    "number": {"cislo", "cislofaktury", "cislofa", "cislodokladu", "invoice", "invoicenumber", "number"},
    "invoice_date": {"datumvystavenia", "datumvystaveni", "datum", "invoicedate", "issuedate", "date", "datumvytvorenia"},
    "amount": {"celkom", "suma", "celkovasuma", "sumaeur", "sumasdph", "nauhradu", "amount", "total", "gross", "spolusdph"},
    "due_date": {"datumsplatnosti", "splatnost", "duedate"},
    "document_type": {"typ", "typdokladu", "type"},
    "paid": {"zaplatene", "paid", "uhradene"},
    "outstanding": {"zostavauhradit", "zostatok", "zbyvauhradit", "outstanding", "balance"},
    "settlement": {"stavuhrady", "stavplatby", "paymentstatus"},
    "currency": {"mena", "currency"},
}


class ChecklistRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    row: int = Field(ge=1, le=100_000)
    issuer: str = Field(default="", max_length=255)
    number: str = Field(default="", max_length=100)
    invoice_date: date | None = None
    due_date: date | None = None
    document_type: Literal["invoice", "credit_note"] = "invoice"
    paid: str | None = Field(default=None, max_length=32)
    outstanding: str | None = Field(default=None, max_length=32)
    settlement: Literal["paid", "unpaid", "partial"] | None = None
    amount: str | None = Field(default=None, max_length=32)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    issue: str | None = Field(default=None, max_length=80)
    raw: str | None = Field(default=None, max_length=1000)


class ChecklistRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    supplier_code: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,50}$")
    date_from: date
    date_to: date
    rows: list[ChecklistRow] = Field(min_length=1, max_length=MAX_ROWS)

    @model_validator(mode="after")
    def date_and_amount(self):
        if not 0 <= (self.date_to - self.date_from).days <= 366:
            raise ValueError("Choose an issue-date period of at most 367 days")
        if len({row.row for row in self.rows}) != len(self.rows):
            raise ValueError("Checklist row indexes must be unique")
        for row in self.rows:
            for value in (row.amount, row.paid, row.outstanding):
                if value is not None:
                    amount_value(value)
        return self


def worksheet_rows(filename, content):
    extension = Path(filename).suffix.casefold()
    if extension in (".csv", ".txt", ".tsv"):
        try:
            body = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            body = content.decode("cp1250")
        sample = next((line for line in body.splitlines() if any(c in line for c in ";\t,")), "")
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=";,\t")
        except csv.Error:
            yield from (re.split(r"\s{2,}", line.strip()) for line in body.splitlines() if line.strip())
        else:
            yield from csv.reader(StringIO(body, newline=""), dialect)
    elif extension == ".xlsx":
        with ZipFile(BytesIO(content)) as zipfile:
            if sum(entry.file_size for entry in zipfile.infolist()) > 30 * 1024 * 1024:
                raise ValueError
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True, keep_links=False)
        try:
            yield from workbook.active.iter_rows(min_col=1, max_col=40, values_only=True)
        finally:
            workbook.close()
    elif extension == ".xls":
        import xlrd
        book = xlrd.open_workbook(file_contents=content, on_demand=True)
        try:
            sheet = book.sheet_by_index(0)
            for i in range(sheet.nrows):
                yield [xlrd.xldate_as_datetime(c.value, book.datemode) if c.ctype == xlrd.XL_CELL_DATE
                       else str(int(c.value)) if c.ctype == xlrd.XL_CELL_NUMBER and c.value.is_integer()
                       else c.value for c in sheet.row(i)[:40]]
        finally:
            book.release_resources()
    elif extension == ".pdf":
        reader = PdfReader(BytesIO(content))
        if reader.is_encrypted or not 1 <= len(reader.pages) <= 25:
            raise ValueError
        for page in reader.pages:
            for line in (page.extract_text(extraction_mode="layout") or "").splitlines():
                if line.strip():
                    yield re.split(r"\s{2,}", line.strip())
    else:
        raise InvoiceArchiveError("invoice_checklist_format", 422)


def columns_for(row):
    keys = [issuer_key(str(cell or "")) for cell in row]
    return {key: keys.index(candidate) for key, aliases in HEADERS.items()
            if (candidate := next((key for key in keys if key in aliases), None)) is not None}


def checklist_amount(value):
    value = str(value).strip().replace(" ", "").replace("\xa0", "")
    if re.fullmatch(r"-?\d{1,3}(?:,\d{3})+\.\d{2}", value):
        value = value.replace(",", "")
    return money(amount_value(value.replace(",", ".")))


def clean_date(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if re.fullmatch(r"\d{1,2}\.\d{1,2}\.\d{4}", str(value)):
        return datetime.strptime(str(value), "%d.%m.%Y").date()
    return date.fromisoformat(str(value))


def align_ocr_columns(tsv, fallback):
    """Use word positions when OCR collapses the gaps between table cells."""
    lines = defaultdict(list)
    for word in csv.DictReader(StringIO(tsv), delimiter="\t"):
        if word.get("level") == "5" and (word.get("text") or "").strip():
            lines[tuple(word[k] for k in ("page_num", "block_num", "par_num", "line_num"))].append(word)
    aliases = {alias: key for key, values in HEADERS.items() for alias in values}
    columns, output = [], []
    for words in lines.values():
        words.sort(key=lambda word: int(word["left"]))
        if not columns:
            headings, index = [], 0
            while index < len(words):
                for end in range(min(len(words), index + 4), index, -1):
                    title = " ".join(w["text"] for w in words[index:end])
                    key = aliases.get(issuer_key(title))
                    if key:
                        headings.append((int(words[index]["left"]), title, key))
                        index = end
                        break
                else:
                    break
            if index != len(words) or not {"number", "amount"} <= {h[2] for h in headings}:
                continue
            columns = headings
            output.append("\t".join(h[1] for h in columns))
            continue
        cells = [[] for _ in columns]
        for word in words:
            centre = int(word["left"]) + int(word["width"]) / 2
            column = max((i for i, head in enumerate(columns) if centre >= head[0] - 3), default=0)
            cells[column].append(word["text"])
        output.append("\t".join(" ".join(cell) for cell in cells))
    return "\n".join(output) if len(output) > 1 else fallback


def image_text(content):
    from PIL import Image
    with Image.open(BytesIO(content)) as image:
        if image.format not in ("PNG", "JPEG", "WEBP") or image.width * image.height > 16_000_000:
            raise ValueError
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checklist.png"
            image.convert("RGB").save(path)
            output = Path(directory) / "recognised"
            subprocess.run(["tesseract", str(path), str(output), "-l", "slk+eng", "--psm", "6",
                            "-c", "preserve_interword_spaces=1", "txt", "tsv"],
                           capture_output=True, timeout=30, check=True)
            return align_ocr_columns(output.with_suffix(".tsv").read_text(),
                                     output.with_suffix(".txt").read_text().strip())


def parse(filename, content, supplier=""):
    if not content or len(content) > MAX_CHECKLIST_BYTES:
        raise InvoiceArchiveError("invoice_checklist_file_size", 422)
    result, columns = [], None
    try:
        if Path(filename).suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
            extracted = image_text(content)
            if not extracted:
                raise InvoiceArchiveError("invoice_checklist_no_rows", 422)
            try:
                preview = parse("recognised.txt", extracted.encode(), supplier)
            except InvoiceArchiveError as error:
                if error.code != "invoice_checklist_no_rows":
                    raise
                preview = {"rows": []}
            return {**preview, "text": extracted}
        for index, raw in enumerate(worksheet_rows(filename, content), 1):
            if index > 100_000:
                raise InvoiceArchiveError("invoice_checklist_too_many_rows", 422)
            if not any(cell not in (None, "") for cell in raw):
                continue
            if len(raw) >= 1 and str(raw[0]).strip().casefold() == "northfinder b2b":
                if supplier and issuer_key(supplier) != "northfinder":
                    raise InvoiceArchiveError("invoice_checklist_supplier_conflict", 422)
                supplier = "northfinder"
                continue
            candidate = columns_for(raw)
            # In Total Outdoor's invoice export the first column is labelled
            # "order number". Never reinterpret that label for a generic list.
            if issuer_key(supplier or "") == "totaloutdoor" and Path(filename).suffix.lower() == ".xlsx":
                keys = [issuer_key(str(c or "")) for c in raw]
                if keys[:2] == ["cisloobjednavky", "doklad"]:
                    required = {"number": "cisloobjednavky", "document_type": "doklad", "invoice_date": "datumvytvorenia",
                                "due_date": "datumsplatnosti", "amount": "cenasdph", "paid": "uhradene",
                                "outstanding": "zostatok", "currency": "mena", "status": "stav"}
                    if not all(keys.count(k) == 1 for k in required.values()):
                        raise InvoiceArchiveError("invoice_checklist_unreadable", 422)
                    candidate = {k: keys.index(label) for k, label in required.items()}
            if len(result) >= MAX_ROWS:
                raise InvoiceArchiveError("invoice_checklist_too_many_rows", 422)
            if "number" in candidate and ("issuer" in candidate or supplier and ("amount" in candidate or "invoice_date" in candidate or "due_date" in candidate or len(raw) == 1)):
                columns = candidate
                continue
            # Northfinder PDF and OCR exports wrap the buyer name and column headings.
            if supplier and issuer_key(supplier) == "northfinder" and columns is None:
                line = " ".join(str(value) for value in raw if value is not None).strip()
                if re.match(r"^(FA|ODD)\s+", line, re.I):
                    match = re.fullmatch(r"(FA|ODD)\s+(\S+)\s+.*?\s+(-?[\d.,]+)\s+(-?[\d.,]+)\s+([A-Z]{3})\s+"
                                         r"(\d{4}-\d{2}-\d{2})\s+(\d{4}-\d{2}-\d{2})\s+(-?[\d.,]+)\s+(-?[\d.,]+)", line)
                    if match:
                        cols = dict(zip(("document_type","number","net","amount","currency","invoice_date","due_date","paid","outstanding"),match.groups()))
                        raw, candidate = list(cols.values()), {name:i for i,name in enumerate(cols)}
                    else:
                        result.append(ChecklistRow(row=index, issuer=supplier, raw=line[:1000], issue="unreadable").model_dump(mode="json"))
                        continue
                else:
                    continue
            elif columns is None:
                continue
            else:
                candidate = columns
            def cell(key):
                column = candidate.get(key, len(raw))
                return raw[column] if column < len(raw) else None
            row = ChecklistRow(row=index, issuer=str(cell("issuer") or supplier).strip()[:255],
                               number=str(cell("number") or "").strip()[:100],
                               raw=" | ".join(str(value or "") for value in raw)[:1000])
            if row.issuer and row.number:
                try:
                    currency = str(cell("currency") or "").strip().upper()
                    amount = cell("amount")
                    row.invoice_date = clean_date(cell("invoice_date"))
                    row.due_date = clean_date(cell("due_date"))
                    kind = issuer_key(str(cell("document_type") or "FA"))
                    if kind not in ("fa", "invoice", "faktura", "odd", "creditnote", "dobropis"):
                        raise ValueError
                    row.document_type = "credit_note" if kind in ("odd", "creditnote", "dobropis") else "invoice"
                    for name in ("paid", "outstanding"):
                        if cell(name) not in (None, ""):
                            setattr(row, name, checklist_amount(cell(name)))
                    row.currency = currency or None
                    if currency and not re.fullmatch(r"[A-Z]{3}", currency):
                        raise ValueError
                    if amount not in (None, ""):
                        row.amount = checklist_amount(amount)
                    if cell("settlement") not in (None, ""):
                        status = issuer_key(str(cell("settlement")))
                        row.settlement = next((key for key, labels in {
                            "paid": ("uhradene", "uhradena", "zaplaceno", "zaplatene", "paid"),
                            "unpaid": ("neuhradene", "neuhradena", "nezaplaceno", "nezaplatene", "unpaid"),
                            "partial": ("ciastocneuhradene", "ciastocneuhradena", "partial", "partiallypaid"),
                        }.items() if status in labels), None)
                        if not row.settlement or header_issue(row):
                            raise ValueError
                    if "status" in candidate:
                        status = issuer_key(str(cell("status") or ""))
                        if (row.document_type != "invoice" or not re.fullmatch(r"[0-9]{9}", row.number)
                                or not row.due_date or not row.invoice_date or row.due_date < row.invoice_date
                                or None in (row.amount, row.paid, row.outstanding) or header_issue(row)
                                or status not in ("uhradene", "neuhradene")
                                or (status == "uhradene") != (Decimal(row.outstanding) == 0)):
                            raise ValueError
                except (ValueError, ArithmeticError):
                    row.issue = "unreadable"
                    row.amount = row.currency = None
            else:
                row.issue = "incomplete"
            result.append(row.model_dump(mode="json"))
    except InvoiceArchiveError:
        raise
    except Exception:
        raise InvoiceArchiveError("invoice_checklist_unreadable", 422) from None
    if len(result) > MAX_ROWS:
        raise InvoiceArchiveError("invoice_checklist_too_many_rows", 422)
    if not result:
        raise InvoiceArchiveError("invoice_checklist_no_rows", 422)
    return {"rows": result}


def invoice_number_key(value):
    return value.strip().casefold()


async def compare(db, request: ChecklistRequest):
    numbers = {invoice_number_key(row.number) for row in request.rows if row.number}
    rows = (await db.execute(text("""SELECT ui.id,ui.invoice_number,ui.issuer_name,ui.issuer_key,ui.invoice_date,
        ui.archived_at,ui.due_date,ui.total_amount,ui.total_with_vat,ui.currency,ui.vat_rate,ui.vat_included,ui.document_type,
        s.name AS supplier_name,s.code AS supplier_code
        FROM uploaded_invoices ui LEFT JOIN suppliers s ON s.id=ui.supplier_id
        WHERE ui.direction='purchase' AND
          lower(btrim(ui.invoice_number))=ANY(CAST(:numbers AS text[])) AND
          (CAST(:supplier AS text) IS NULL OR s.code=:supplier)"""),
        {"numbers": sorted(numbers), "supplier": request.supplier_code})).mappings().all()
    return compare_rows(request, rows)


def compare_rows(request: ChecklistRequest, rows):
    """Apply the same identity and conflict rules to a pre-scoped set of archive rows."""
    index = defaultdict(list)
    for row in rows:
        names = {row["issuer_key"]} if row["issuer_key"] else {
            issuer_key(name) for name in (row["issuer_name"], row["supplier_name"], row["supplier_code"]) if name}
        if request.supplier_code:
            names.update(issuer_key(n) for n in (row["supplier_code"],row["supplier_name"]) if n)
        for name in names:
            index[(name, invoice_number_key(row["invoice_number"]))].append(row)

    key = lambda row: (issuer_key(row.issuer), invoice_number_key(row.number))
    duplicates = Counter(key(row) for row in request.rows if not row.issue)
    result = {"found": [], "missing": [], "review": []}
    for row in request.rows:
        matched = index[key(row)]
        issue, target = row.issue, None
        if issue is None and not all(key(row)):
            issue = "incomplete"
        elif issue is None and duplicates[key(row)] > 1:
            issue = "duplicate"
        elif issue is None and row.invoice_date and not request.date_from <= row.invoice_date <= request.date_to:
            issue = "outside_period"
        elif issue is None and len(matched) > 1:
            issue = "ambiguous"
        elif issue is None and matched:
            target = matched[0]
            if target["archived_at"]:
                issue = "archived"
            elif target["document_type"] != row.document_type or (row.due_date and target["due_date"] and row.due_date != target["due_date"]):
                issue = "document"
            elif target["invoice_date"] is None or (row.invoice_date and row.invoice_date != target["invoice_date"]):
                issue = "date"
            elif row.currency and target["currency"] != row.currency:
                issue = "currency"
            elif row.amount is not None and (not row.currency or gross_amount(target) != (-abs(Decimal(row.amount)) if row.document_type == "credit_note" else Decimal(row.amount))):
                issue = "amount"
        group = "review" if issue else "found" if target else "missing"
        result[group].append({**row.model_dump(mode="json"), "issue": issue,
                              "invoice_id": target["id"] if target else None})
    return result


def header_issue(row):
    if not row.number.strip():
        return "incomplete"
    if row.amount is None:
        return "incomplete" if row.paid is not None or row.outstanding is not None or row.settlement else None
    if not row.currency:
        return "incomplete"
    total = amount_value(row.amount)
    if row.document_type == "invoice" and total < 0:
        return "amount"
    paid = amount_value(row.paid) if row.paid is not None else None
    remaining = amount_value(row.outstanding) if row.outstanding is not None else None
    if row.document_type == "credit_note":
        total = -abs(total)
    if paid is not None and not min(0,total) <= paid <= max(0,total):
        return "amount"
    if remaining is not None and (not min(0,total) <= remaining <= max(0,total)
                                  or paid is not None and total - paid != remaining):
        return "amount"
    if row.settlement and (paid is not None or remaining is not None):
        balance = remaining if remaining is not None else total - paid
        if row.settlement != ("paid" if balance == 0 else "unpaid" if balance == total else "partial"):
            return "amount"
    return None


async def register_missing(db, request, actor):
    if not request.supplier_code:
        raise InvoiceArchiveError("invoice_owner_missing", 422)
    supplier = await resolve_supplier(db, request.supplier_code)
    await lock_archive_owner(db, "purchase", supplier.id)
    report = await compare(db, request)
    report["created"] = []
    pending = report["missing"]
    today = datetime.now(ZoneInfo("Europe/Bratislava")).date()
    report["missing"] = []
    for raw in pending:
        row = ChecklistRow.model_validate({k:v for k,v in raw.items() if k != "invoice_id"})
        issue = header_issue(row)
        if issuer_key(row.issuer) not in {issuer_key(supplier.name), issuer_key(supplier.code)}:
            issue = "issuer"
        if issue:
            report["review"].append({**raw, "issue":issue})
            continue
        total = amount_value(row.amount) if row.amount is not None else None
        if total is not None and row.document_type == "credit_note":
            total = -abs(total)
        paid = row.paid
        if paid is None and row.outstanding is not None:
            paid = money(total - amount_value(row.outstanding))
        header = dict(invoice_number=row.number.strip(), invoice_date=row.invoice_date, due_date=row.due_date,
                      document_type=row.document_type, currency=row.currency, total_with_vat=total, source_paid_amount=paid)
        saved = await ingest_invoice(db, direction="purchase", supplier_id=supplier.id, source_kind="upload",
            source_key="register:" + invoice_number_key(row.number), metadata=header, actor=actor,
            source_data={"register_only":True, "entered_by":actor},
            assume_unpaid=bool(row.document_type == "invoice" and paid is None and row.due_date
                               and row.invoice_date and row.invoice_date <= today <= row.due_date))
        report["created"].append({**raw, "invoice_id": saved["id"]})
    return report
