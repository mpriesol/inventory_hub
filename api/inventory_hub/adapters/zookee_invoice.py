"""Zookee PDF invoices: validate embedded ISDOC, retain EUR net costs and EANs."""
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re

from lxml import etree

from inventory_hub.adapters.invoice_isdoc import NS, extract_pdf, field as text, read_invoice
from inventory_hub.adapters.sk_profi_bike_invoice import Invoice, InvoiceLine, InvoiceParseError


def parse_isdoc(content):
    try:
        root = read_invoice(content)

        def number(node, path):
            value = Decimal(text(node, path))
            if not value.is_finite() or value < 0 or value >= Decimal("1000000000"):
                raise ValueError("Invalid amount")
            return value

        if (text(root, "DocumentType") != "1"
                or text(root, "AccountingSupplierParty/Party/PartyIdentification/ID") != "26001217"):
            raise ValueError("Not a Zookee sales invoice")
        foreign = text(root, "ForeignCurrencyCode", optional=True)
        local = text(root, "LocalCurrencyCode")
        if (foreign or local) != "EUR":
            raise ValueError("Receiving supports EUR invoice costs only")
        suffix = "Curr" if foreign else ""
        invoice_no = text(root, "ID")
        if not re.fullmatch(r"[0-9]{1,40}", invoice_no):
            raise ValueError("Unsupported invoice number")
        issued = date.fromisoformat(text(root, "IssueDate"))
        due = date.fromisoformat(text(root, "PaymentMeans/Payment/Details/PaymentDueDate"))
        lines = []
        for index, node in enumerate(root.findall("i:InvoiceLines/i:InvoiceLine", NS), 1):
            if text(node, "ID") != str(index):
                raise ValueError("Missing or duplicate invoice line")
            sku = text(node, "Item/SellersItemIdentification/ID")
            title = text(node, "Item/Description")
            ean = text(node, "Item/CatalogueItemIdentification/ID", optional=True)
            # Older ISDOCs repeat the freight SKU in the optional barcode field.
            if sku == ean == "DP1" and title.casefold() == "doprava":
                ean = ""
            if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/\-]{0,99}", sku)
                    or len(title) > 2000 or (ean and not re.fullmatch(r"\d{8,14}", ean))):
                raise ValueError("Invalid product identity")
            qty = number(node, "InvoicedQuantity")
            if not qty or qty != qty.quantize(Decimal("0.001")):
                raise ValueError("Unsupported quantity")
            net = number(node, "LineExtensionAmount" + suffix)
            gross = number(node, "LineExtensionAmountTaxInclusive" + suffix)
            vat = number(node, "ClassifiedTaxCategory/Percent")
            price = (net / qty).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            money = lambda value: value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if (vat > 100 or money(qty * price) != net or money(net * (1 + vat / 100)) != gross):
                raise ValueError("Line amounts or precision disagree")
            lines.append(InvoiceLine(index, sku, title, qty, price, vat, net, gross, ean))
        if not 0 < len(lines) <= 10000:
            raise ValueError("Missing or oversized invoice lines")
        net = number(root, "LegalMonetaryTotal/TaxExclusiveAmount" + suffix)
        gross = number(root, "LegalMonetaryTotal/TaxInclusiveAmount" + suffix)
        # Receiving values use exact 4dp unit costs. Their aggregate must still
        # round to the original billed net amount, including discounted lines.
        if (sum(line.net for line in lines) != net or sum(line.gross for line in lines) != gross
                or money(sum(line.qty * line.price for line in lines)) != net):
            raise ValueError("Invoice totals disagree")
        return Invoice(invoice_no, issued, due, net, gross - net, gross, tuple(lines))
    except (ValueError, InvalidOperation, etree.LxmlError, OverflowError):
        raise InvoiceParseError("ISDOC faktúry Zookee má nepodporované alebo nesúhlasné údaje. Očakáva sa úplná EUR faktúra s položkami a nákupnými cenami bez DPH.") from None


def parse_invoice_pdf(content):
    return parse_isdoc(extract_pdf(content, "Zookee"))
