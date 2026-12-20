"""Validated SK Profi Bike text-PDF invoices for the existing receiving workflow."""
from __future__ import annotations

import csv
import fcntl
import hashlib
import io
import json
import os
import re
import tempfile
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from pypdf import PdfReader


class InvoiceParseError(ValueError):
    """An unsupported or inconsistent invoice must never become a stock receipt."""


class InvoiceConflictError(ValueError):
    """An existing invoice number must not silently acquire different line items."""


_AMOUNT = r"\d+(?:[ .]\d{3})*,\d{2,4}"
_HEADER = re.compile(
    r"^[ \t]*Interná referencia[ \t]+Name[ \t]+Množstvo[ \t]+Jednotková cena[ \t]+"
    r"(?:Zľava[ \t]*%?[ \t]+)?DPH[ \t]+Celkom bez DPH[ \t]+Celkom s DPH[ \t]*$"
    r"|^[ \t]*Interná[ \t]+Name[ \t]+Množstvo[ \t]+Jednotková cena[ \t]+"
    r"(?:Zľava[ \t]+)?DPH[ \t]+Celkom bez[ \t]+Celkom s[ \t]*\n"
    r"[ \t]*referencia[ \t]+(?:%[ \t]+)?DPH[ \t]+DPH[ \t]*$", re.M,
)
_FOOTER = re.compile(r"\bStrana\s*(\d+)\s*/\s*(\d+)\s*$", re.M)


def _row_pattern(discounted: bool) -> re.Pattern:
    discount = rf"(?P<discount>{_AMOUNT})\s+" if discounted else ""
    return re.compile(
        rf"^\s*(?P<line>\d+)\s+(?P<sku>[A-Za-z0-9][A-Za-z0-9._/\-]*)\s+"
        rf"(?P<title>.+?)\s+(?P<qty>{_AMOUNT})\s+(?:Ks|Pár|Sada|Bal)\s+"
        rf"(?P<price>{_AMOUNT})\s+{discount}(?P<vat>\d+(?:,\d+)?)\s*%\s+"
        rf"(?P<net>{_AMOUNT})\s*€\s+(?P<gross>{_AMOUNT})\s*€\s*$"
    )


_ROWS = {discounted: _row_pattern(discounted) for discounted in (False, True)}
# Only this separately printed, negative allowance is supported. Never treat
# a generic negative product row as a discount or a supplier payment.
_PAYMENT_BONUS = re.compile(
    rf"\s*(\d+)\s+06\s+Bonus za rýchlu platbu\s+1,00\s+Ks\s+-\u200b?({_AMOUNT})\s+"
    rf"(\d+(?:,\d+)?)\s*%\s+-\u200b?({_AMOUNT})\s*€\s+-\u200b?({_AMOUNT})\s*€\s*"
)
_CENT = Decimal("0.01")
_UNIT_COST = Decimal("0.0001")


def _decimal(value: str) -> Decimal:
    return Decimal(value.replace(" ", "").replace(".", "").replace(",", "."))


def _money(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class InvoiceLine:
    number: int
    sku: str
    title: str
    qty: Decimal
    price: Decimal
    vat: Decimal
    net: Decimal
    gross: Decimal
    ean: str = ""


def skp_service_kind(supplier, code, name):
    """Match the exact printed pair. A short supplier code alone is not evidence."""
    if supplier == 'sk-profi-bike':
        return {('02', 'Doprava'): 'freight', ('06', 'Bonus za rýchlu platbu'): 'fee'}.get((code, name))


class _PositiveService(InvoiceLine):
    # Keep printed amounts, code and archive fingerprint, including a positive
    # adjustment called a "bonus". Never reverse the printed sign.
    pass


class _PaymentBonus(InvoiceLine):
    line_type = "discount"

    @property
    def source_facts(self):
        return {"service_code": "06"}


@dataclass(frozen=True)
class Invoice:
    number: str
    issue_date: date
    due_date: date
    net: Decimal
    vat: Decimal
    gross: Decimal
    lines: tuple[InvoiceLine, ...]

    @property
    def key(self) -> str:
        # The accepted number grammar contains digits and slashes only.
        return self.number.replace("/", "_")

    @property
    def receiving_lines(self) -> tuple[InvoiceLine, ...]:
        return tuple(line for line in self.lines if not isinstance(line, (_PaymentBonus, _PositiveService)))

    def csv_bytes(self) -> bytes:
        return self._csv(self.receiving_lines)

    def matches_legacy_skp_csv(self, content: bytes, entry: dict) -> bool:
        # The old intermediate contained these two positive charges. Accept
        # only an exact reproduction from the verified original, byte for byte.
        legacy = [row for row in self.lines if not isinstance(row, _PaymentBonus)]
        return (any(isinstance(row, _PositiveService) for row in legacy)
                and entry.get("items_count") == len(legacy) and content == self._csv(legacy))

    @staticmethod
    def _csv(lines) -> bytes:
        output = io.StringIO(newline="")
        writer = csv.writer(output, delimiter=";", lineterminator="\n")
        writer.writerow(["SCM", "TITLE", "QTY", "PRICE", "EAN"])
        for line in lines:
            writer.writerow([line.sku, line.title, str(line.qty), str(line.price), line.ean])
        return output.getvalue().encode("utf-8")

    def fingerprint(self) -> str:
        facts = [self.number, self.issue_date.isoformat(), self.due_date.isoformat(),
                 str(self.net), str(self.vat), str(self.gross),
                 [[line.number, line.sku, line.title, str(line.qty), str(line.price),
                   str(line.vat), str(line.net), str(line.gross)] for line in self.lines]]
        if any(line.ean for line in self.lines):
            facts.append([line.ean for line in self.lines])
        return hashlib.sha256(json.dumps(facts, ensure_ascii=False).encode("utf-8")).hexdigest()


def _parse_lines(text: str) -> tuple[InvoiceLine, ...]:
    """Read table sections, keeping page furniture out of wrapped descriptions."""
    raw_lines = text.splitlines()
    lines = []
    active = False
    discount_mode = None
    title_columns = None
    included_fees = Decimal(0)
    fees_verified = False
    index = 0
    while index < len(raw_lines):
        raw = raw_lines[index]
        header = _HEADER.match("\n".join(raw_lines[index:index + 2]))
        if header:
            discounted = "Zľava" in header.group()
            if discount_mode is not None and discounted != discount_mode:
                raise InvoiceParseError("Hlavičky položiek na stranách faktúry nesúhlasia.")
            discount_mode = discounted
            active = True
            title_columns = None
            index += header.group().count("\n") + 1
            continue
        index += 1
        if _FOOTER.search(raw):
            active = False
            title_columns = None
            continue
        note = " ".join(raw.split())
        if "recyklačný poplatok" in note:
            fee = re.fullmatch(rf"Cena zahŕňa recyklačný poplatok ({_AMOUNT}) € / Ks , celkom ({_AMOUNT}) € na Ks", note)
            summary = re.fullmatch(rf"Celkový recyklačný poplatok ({_AMOUNT}) €", note)
            if not active or fees_verified:
                raise InvoiceParseError("Neočakávaný údaj o recyklačnom poplatku.")
            if fee and title_columns is not None:
                unit, total = map(_decimal, fee.groups())
                if unit <= 0 or not 0 < total == _money(unit * lines[-1].qty):
                    raise InvoiceParseError("Nesúhlasí recyklačný poplatok pri položke.")
                # Already in the price. Never add a charge or receiving line.
                included_fees += total
                title_columns = None
                continue
            if summary and 0 < included_fees == _decimal(summary[1]):
                fees_verified = True
                title_columns = None
                continue
            raise InvoiceParseError("Nesúhlasí údaj alebo súčet recyklačných poplatkov.")
        if not active:
            if lines and re.match(r"^\s*\d+\s+", raw):
                raise InvoiceParseError("Položka faktúry nemá rozpoznanú hlavičku tabuľky.")
            continue
        if not raw.strip():
            continue
        if re.fullmatch(r"\s*SO[A-Za-z0-9/\-]+\s*", raw):
            title_columns = None
            continue
        if index == len(raw_lines) and re.fullmatch(r"\s*(?:Payment terms|Platobné podmienky):[^\n]*", raw):
            continue
        if fees_verified:
            if (note == "Platobné podmienky: okamžitá platba"
                    and _FOOTER.search(next((s for s in raw_lines[index:] if s.strip()), ""))):
                continue
            raise InvoiceParseError("Neočakávaný riadok za súčtom recyklačných poplatkov.")
        bonus = None if discount_mode else _PAYMENT_BONUS.fullmatch(raw)
        if bonus:
            price, rate, net, gross = map(_decimal, bonus.groups()[1:])
            if (int(bonus[1]) != len(lines) + 1 or not 0 < price == net < Decimal("100000000")
                    or not 0 <= rate <= 100 or _money(net * (1 + rate / 100)) != gross
                    or any(isinstance(line, _PaymentBonus) for line in lines)):
                raise InvoiceParseError("Nesúhlasí bonus za rýchlu platbu.")
            lines.append(_PaymentBonus(int(bonus[1]), "", "Bonus za rýchlu platbu",
                                       Decimal(1), -price, rate, -net, -gross))
            title_columns = None
            continue
        row = _ROWS[discount_mode].fullmatch(raw)
        if row is None:
            # Layout extraction aligns continuation text under the Name column.
            # Numeric/price columns and unknown table content must never be dropped.
            start = len(raw) - len(raw.lstrip())
            if (title_columns is not None and title_columns[0] <= start < title_columns[1]
                    and len(raw.rstrip()) <= title_columns[1]
                    and not any(symbol in raw for symbol in ("€", "%"))):
                lines[-1] = replace(lines[-1], title=f"{lines[-1].title} {' '.join(raw.split())}")
                continue
            raise InvoiceParseError("Niektorý riadok faktúry sa nepodarilo bezpečne prečítať.")
        values = row.groupdict()
        quantity, price, rate, net, gross = [_decimal(values[key]) for key in ("qty", "price", "vat", "net", "gross")]
        discount = _decimal(values["discount"]) if discount_mode else Decimal(0)
        if (int(values["line"]) != len(lines) + 1 or not 0 < quantity < Decimal("1000000000")
                or quantity != quantity.quantize(Decimal("0.001")) or len(values["sku"]) > 96
                or price >= Decimal("100000000") or not 0 <= rate <= 100 or not 0 <= discount <= 100
                or _money(quantity * price * (1 - discount / 100)) != net
                or _money(net * (1 + rate / 100)) != gross):
            raise InvoiceParseError("Nesúhlasí poradie, množstvo, cena, zľava alebo DPH položiek faktúry.")
        if discount:
            # The printed price is before discount. Attribute the billed net
            # amount to the invoice quantity, including rounded half-cent lines.
            price = (net / quantity).quantize(_UNIT_COST, rounding=ROUND_HALF_UP)
            if _money(price * quantity) != net:
                raise InvoiceParseError("Nákupnú cenu po zľave nemožno bezpečne vyjadriť na štyri desatinné miesta.")
        title = " ".join(values["title"].split())
        service = skp_service_kind("sk-profi-bike", values["sku"], title)
        cls = _PositiveService if service else InvoiceLine
        lines.append(cls(int(values["line"]), values["sku"], title, quantity, price, rate, net, gross))
        title_columns = None if service else (row.start("title"), row.start("qty"))
    if included_fees and not fees_verified:
        raise InvoiceParseError("Chýba súčet recyklačných poplatkov.")
    if not any(not isinstance(line, (_PaymentBonus, _PositiveService)) for line in lines):
        raise InvoiceParseError("PDF neobsahuje žiadne rozpoznané položky.")
    if discount_mode and _money(sum((line.qty * line.price for line in lines), Decimal(0))) != sum(
            (line.net for line in lines), Decimal(0)):
        raise InvoiceParseError("Súčet nákupných cien po zľave nezachováva fakturovanú sumu na centy.")
    return tuple(lines)


def parse_invoice_text(text: str) -> Invoice:
    text = text.replace("\xa0", " ").replace("\u202f", " ")
    if not re.search(r"SK\s*-\s*PROFI\s+BIKE,?\s+s\.?r\.?o\.?", text, re.I):
        raise InvoiceParseError("PDF nie je rozpoznaná faktúra SK Profi Bike.")
    numbers = re.findall(r"Faktúra\s+(\d{1,4}/\d{2,4}/\d{1,12})(?![\d/])", text)
    if len(set(numbers)) != 1:
        raise InvoiceParseError("Chýba jednoznačné číslo faktúry SK Profi Bike.")
    dates = re.search(
        r"Dátum vystavenia[^\n]*Dátum splatnosti[^\n]*\n\s*"
        r"(\d{2}\.\d{2}\.\d{4})\s+(\d{2}\.\d{2}\.\d{4})\s+(\d{2}\.\d{2}\.\d{4})", text
    )
    try:
        if dates is None:
            raise ValueError()
        issue_date, _, due_date = [datetime.strptime(value, "%d.%m.%Y").date() for value in dates.groups()]
    except ValueError:
        raise InvoiceParseError("Chýbajú platné dátumy faktúry.") from None
    headers = list(_HEADER.finditer(text))
    total_matches = list(re.finditer(rf"Suma bez DPH\s+({_AMOUNT})\s*€", text))
    totals = total_matches[0] if len(total_matches) == 1 else None
    if not headers or not totals or totals.start() <= headers[-1].end():
        raise InvoiceParseError("PDF nemá podporovanú tabuľku položiek a súhrn v EUR.")
    footers = _FOOTER.findall(text)
    if footers and [(int(number), int(count)) for number, count in footers] != [
            (number, len(footers)) for number in range(1, len(footers) + 1)]:
        raise InvoiceParseError("Strany faktúry chýbajú, sú duplicitné alebo majú nesprávne poradie.")
    lines = _parse_lines(text[:totals.start()])
    summary = text[totals.end():]
    vat_rows = re.findall(rf"\bDPH\s+(\d+(?:,\d+)?)\s*%\s+({_AMOUNT})\s*€", summary)
    gross_match = re.search(rf"\bCelkom\s+({_AMOUNT})\s*€", summary)
    if not vat_rows or not gross_match:
        raise InvoiceParseError("Chýba súhrn DPH alebo celková suma v EUR.")
    net = _decimal(totals.group(1))
    vat_by_rate = {_decimal(rate): _decimal(value) for rate, value in vat_rows}
    expected_vat = {
        rate: _money(sum((line.net for line in lines if line.vat == rate), Decimal(0)) * rate / 100)
        for rate in {line.vat for line in lines}
    }
    line_vat = {
        rate: sum((line.gross - line.net for line in lines if line.vat == rate), Decimal(0))
        for rate in {line.vat for line in lines}
    }
    vat = sum(vat_by_rate.values(), Decimal(0))
    gross = _decimal(gross_match.group(1))
    # Supplier documents use either per-rate or per-line tax rounding. Require
    # an exact match to one convention, never a tolerance for unexplained cents.
    if (net < 0 or len(vat_rows) != len(vat_by_rate) or vat_by_rate not in (expected_vat, line_vat)
            or sum((line.net for line in lines), Decimal(0)) != net or net + vat != gross):
        raise InvoiceParseError("Súčty položiek, DPH a celkovej sumy faktúry nesúhlasia.")
    return Invoice(numbers[0], issue_date, due_date, net, vat, gross, lines)


def parse_invoice_pdf(content: bytes) -> Invoice:
    if not content.startswith(b"%PDF-") or len(content) > 20 * 1024 * 1024:
        raise InvoiceParseError("Očakáva sa textové PDF faktúry do 20 MB.")
    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted or not 1 <= len(reader.pages) <= 50:
            raise InvoiceParseError("Šifrované PDF alebo faktúra s viac ako 50 stranami nie je podporovaná.")
        pages = [page.extract_text(extraction_mode="layout") for page in reader.pages]
        if any(not page or not page.strip() for page in pages):
            raise InvoiceParseError("Niektorá strana PDF neobsahuje čitateľný text. Nahrajte pôvodné textové PDF faktúry.")
        page_footers = [_FOOTER.findall(page) for page in pages]
        if any(page_footers) and any(footer != [(str(index), str(len(pages)))]
                                     for index, footer in enumerate(page_footers, 1)):
            raise InvoiceParseError("Strany faktúry chýbajú, sú duplicitné alebo majú nesprávne poradie.")
        text = "\n".join(pages)
    except InvoiceParseError:
        raise
    except Exception:
        raise InvoiceParseError("PDF sa nepodarilo prečítať. Nahrajte pôvodné textové PDF faktúry.") from None
    return parse_invoice_text(text)


def _write_atomic(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def save_receiving_invoice(content: bytes, data_root: Path, supplier: str, override: str | None = None, *, parser=None, source_suffix=".pdf", parse_original=None) -> dict:
    """Upload only: canonical CSV/index, never a receiving session or stock movement."""
    parse = parser or parse_invoice_pdf
    invoice = parse(content)
    if getattr(invoice, 'document_type', 'invoice') == 'credit_note':
        raise InvoiceParseError("Dobropis nemôže byť podkladom na príjem tovaru.")
    if override and override.strip() not in (invoice.number, invoice.key):
        raise InvoiceParseError("Zadané číslo faktúry nesúhlasí s číslom v PDF.")
    root = data_root / "suppliers" / supplier / "invoices"
    root.mkdir(parents=True, exist_ok=True)
    pdf_path = root / "pdf" / f"{invoice.key}.pdf"
    isdoc_path = root / "raw" / f"{invoice.key}.isdoc"
    raw = isdoc_path if source_suffix == ".isdoc" else pdf_path
    csv_path = root / "csv" / f"{invoice.key}.csv"
    index_path = root / "index.latest.json"
    invoice_id = f"{supplier}:{invoice.key}"
    csv_content = invoice.csv_bytes()
    fingerprint = invoice.fingerprint()
    with (root / ".upload.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
        except (ValueError, OSError):
            raise InvoiceConflictError("Existujúci index faktúr sa nepodarilo prečítať; nič nebolo prepísané.") from None
        if isinstance(index, dict) and isinstance(index.get("invoices"), list):
            index = index["invoices"]
        if isinstance(index, list):
            index = {entry.get("invoice_id") or f"{supplier}:{entry['number']}": entry for entry in index}
        if not isinstance(index, dict):
            raise InvoiceConflictError("Existujúci index faktúr má nepodporovaný formát.")
        existing_key = invoice_id if invoice_id in index else invoice.key if invoice.key in index else invoice_id
        existing = index.get(existing_key)
        if existing is not None and (not isinstance(existing, dict) or existing.get("source_fingerprint") != fingerprint):
            raise InvoiceConflictError("Faktúra s týmto číslom už existuje s inými alebo neoverenými údajmi.")
        if csv_path.exists():
            saved = csv_path.read_bytes()
            if saved != csv_content and not (supplier == "sk-profi-bike" and existing is not None
                    and raw.is_file() and invoice.matches_legacy_skp_csv(saved, existing)):
                raise InvoiceConflictError("Položky existujúcej faktúry sa líšia; opakovaný príjem nebol vytvorený.")
        if parse_original is not None:
            candidates = (pdf_path, isdoc_path)
            if existing is not None:
                saved_path = existing.get("raw_path")
                raw = next((path for path in candidates if path.relative_to(data_root).as_posix() == saved_path), None)
                if raw is None or not raw.is_file():
                    raise InvoiceConflictError("Originál existujúcej faktúry sa nepodarilo overiť.")
            else:
                raw = next((path for path in candidates if path.is_file()), raw)
        if raw.exists() and (raw.suffix != source_suffix or raw.read_bytes() != content):
            try:
                original = parse_original(raw.suffix, raw.read_bytes()) if parse_original else parse(raw.read_bytes())
                same_invoice = original.fingerprint() == fingerprint
            except InvoiceParseError:
                same_invoice = False
            if not same_invoice:
                raise InvoiceConflictError("Uložené PDF tejto faktúry obsahuje iné alebo neoverené údaje.")
        replayed = existing is not None or csv_path.exists()
        # Stable filenames also make recovery after an interrupted upload safe.
        if not raw.exists():
            _write_atomic(raw, content)
        if not csv_path.exists():
            _write_atomic(csv_path, csv_content)
        entry = {
            "supplier": supplier, "invoice_id": invoice_id, "number": invoice.key,
            "original_number": invoice.number, "issue_date": invoice.issue_date.isoformat(),
            "due_date": invoice.due_date.isoformat(), "currency": "EUR", "vat_included": False,
            "total_without_vat": str(invoice.net), "vat_amount": str(invoice.vat),
            "total_with_vat": str(invoice.gross), "items_count": len(invoice.receiving_lines),
            "csv_path": csv_path.relative_to(data_root).as_posix(),
            "raw_path": raw.relative_to(data_root).as_posix(), "source_fingerprint": fingerprint,
            "status": "new", "downloaded_at": datetime.now(timezone.utc).isoformat(),
        }
        # Never reset receiving status/notes on a duplicate upload.
        if existing is None:
            index[existing_key] = entry
            _write_atomic(index_path, json.dumps(index, ensure_ascii=False, indent=2).encode("utf-8"))
        return {
            "success": True, "filename": raw.name, "path": raw.relative_to(data_root).as_posix(),
            "csv_path": csv_path.relative_to(data_root).as_posix(), "size_bytes": raw.stat().st_size,
            "invoice_id": invoice_id, "invoice_number": invoice.number,
            "items_count": len(invoice.receiving_lines), "replayed": replayed,
        }
