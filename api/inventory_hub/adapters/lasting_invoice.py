"""Lasting Sport originals share one EUR invoice contract across PDF and ISDOC."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import re

from lxml import etree

from inventory_hub.adapters.invoice_isdoc import extract_pdf, field, fields, read_invoice
from inventory_hub.adapters.sk_profi_bike_invoice import Invoice, InvoiceLine, InvoiceParseError


CENT = Decimal("0.01")
UNIT_COST = Decimal("0.0001")
MAX_VALUE = Decimal("1000000000")
KNOWN_UNITS = {"ks", "pár/pair"}


@dataclass(frozen=True)
class LastingLine(InvoiceLine):
    unit: str | None = None
    line_type: str = "goods"


@dataclass(frozen=True)
class LastingInvoice(Invoice):
    paid_deposits: Decimal = Decimal("0.00")

    @property
    def receiving_lines(self):
        return tuple(line for line in self.lines if line.line_type == "goods")

    def fingerprint(self):
        facts = [super().fingerprint(), str(self.paid_deposits),
                 [(line.unit, line.line_type) for line in self.lines]]
        return hashlib.sha256(json.dumps(facts, ensure_ascii=False).encode()).hexdigest()

    @property
    def source_facts(self):
        return {"paid_deposits": str(self.paid_deposits)} if self.paid_deposits else {}


def _decimal(value):
    result = Decimal(value)
    if not result.is_finite() or abs(result) >= MAX_VALUE:
        raise ValueError("Invalid number")
    return result


def _amount(node, path, *, optional=False, signed=False):
    value = field(node, path, optional=optional)
    result = _decimal(value) if value else Decimal(0)
    if (result < 0 and not signed) or result != result.quantize(CENT):
        raise ValueError("Invalid monetary amount")
    return result.quantize(CENT)


def _line(node, index, suffix):
    sku = field(node, "Item/SellersItemIdentification/ID")
    title = field(node, "Item/Description", optional=True, allow_empty=True)
    ean = field(node, "Item/CatalogueItemIdentification/ID", optional=True, allow_empty=True)
    qty = _decimal(field(node, "InvoicedQuantity"))
    unit = fields(node, "InvoicedQuantity")[0].get("unitCode")
    shipping = sku.casefold() == "shipping"
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/\-]{0,99}", sku)
            or len(title) > 2000 or (ean and not re.fullmatch(r"[0-9]{8,14}", ean))
            or qty <= 0 or qty != qty.quantize(Decimal("0.001"))
            or (shipping and (ean or qty != 1 or unit))
            or (not shipping and (not title or unit not in KNOWN_UNITS))):
        raise ValueError("Invalid line identity or unit")
    net = _amount(node, "LineExtensionAmount" + suffix)
    gross = _amount(node, "LineExtensionAmountTaxInclusive" + suffix)
    vat = _decimal(field(node, "ClassifiedTaxCategory/Percent")).normalize()
    price = (net / qty).quantize(UNIT_COST, rounding=ROUND_HALF_UP)
    if (not 0 <= vat <= 100 or price >= Decimal("100000000") or (qty * price).quantize(CENT, rounding=ROUND_HALF_UP) != net
            or (net * (1 + vat / 100)).quantize(CENT, rounding=ROUND_HALF_UP) != gross):
        raise ValueError("Invoice line does not reconcile")
    quantity = Decimal(format(qty.normalize(), "f"))
    return LastingLine(index, sku, title or "Doprava", quantity, price, vat, net, gross, ean,
                       unit=unit, line_type="shipping" if shipping else "goods")


def parse_isdoc(content):
    try:
        root = read_invoice(content)
        if (field(root, "DocumentType") != "1"
                or field(root, "AccountingSupplierParty/Party/PartyIdentification/ID") != "25205196"
                or field(root, "AccountingSupplierParty/Party/PartyTaxScheme/CompanyID") != "CZ25205196"):
            raise ValueError("Not a Lasting Sport invoice")
        local = field(root, "LocalCurrencyCode")
        foreign = field(root, "ForeignCurrencyCode", optional=True)
        if (foreign or local) != "EUR":
            raise ValueError("Invoice must be denominated in EUR")
        suffix = "Curr" if foreign else ""
        invoice_number = field(root, "ID")
        if not re.fullmatch(r"[0-9]{1,40}", invoice_number):
            raise ValueError("Invalid invoice number")
        issued = date.fromisoformat(field(root, "IssueDate"))
        due = date.fromisoformat(field(root, "PaymentMeans/Payment/Details/PaymentDueDate"))
        nodes = fields(root, "InvoiceLines/InvoiceLine")
        if not 0 < len(nodes) <= 10000 or len({field(node, "ID") for node in nodes}) != len(nodes):
            raise ValueError("Invalid or duplicate lines")
        lines = tuple(_line(node, index, suffix) for index, node in enumerate(nodes, 1))
        totals = "LegalMonetaryTotal/"
        net = _amount(root, totals + "TaxExclusiveAmount" + suffix)
        gross = _amount(root, totals + "TaxInclusiveAmount" + suffix)
        deposits = -_amount(root, totals + "PaidDepositsAmount" + suffix, optional=True, signed=True)
        deposit_amounts = fields(root, "NonTaxedDeposits/NonTaxedDeposit")
        deposit_total = sum(_amount(node, "DepositAmount" + suffix) for node in deposit_amounts)
        if (not any(line.line_type == "goods" for line in lines)
                or sum(line.net for line in lines) != net or sum(line.gross for line in lines) != gross
                or sum(line.qty * line.price for line in lines).quantize(CENT, rounding=ROUND_HALF_UP) != net
                or not 0 <= deposits <= gross or deposits != deposit_total):
            raise ValueError("Invoice totals or deposits do not reconcile")
        return LastingInvoice(invoice_number, issued, due, net, gross - net, gross, lines, deposits.copy_abs())
    except (ValueError, InvalidOperation, etree.LxmlError, OverflowError):
        raise InvoiceParseError("Lasting: ISDOC musí obsahovať overiteľnú faktúru v EUR s položkami a súčtami.") from None


def parse_invoice_pdf(content):
    return parse_isdoc(extract_pdf(content, "Lasting"))
