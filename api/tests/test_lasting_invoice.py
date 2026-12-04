from decimal import Decimal
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pypdf import PdfWriter

from invoice_db_fixture import DATABASE_REQUIRED, TEST_URL, InvoiceDatabaseCase

from inventory_hub import config_io
from inventory_hub.adapters import invoice_pdf, lasting_invoice
from inventory_hub.adapters.sk_profi_bike_invoice import InvoiceParseError, save_receiving_invoice
from inventory_hub.routers.receiving_db import _parse_invoice_csv
from inventory_hub.invoice_archive_types import InvoiceReconcileInput
from inventory_hub.services import invoice_archive, invoice_finance, invoice_upload, receiving_source


ISDOC = b"""<Invoice xmlns="http://isdoc.cz/namespace/2013">
<DocumentType>1</DocumentType><ID>1234567890</ID><IssueDate>2026-03-10</IssueDate>
<LocalCurrencyCode>CZK</LocalCurrencyCode><ForeignCurrencyCode>EUR</ForeignCurrencyCode>
<AccountingSupplierParty><Party><PartyIdentification><ID>25205196</ID></PartyIdentification>
<PartyTaxScheme><CompanyID>CZ25205196</CompanyID></PartyTaxScheme></Party></AccountingSupplierParty>
<InvoiceLines>
  <InvoiceLine><ID>some-uuid</ID><InvoicedQuantity unitCode="p&#225;r/pair">10</InvoicedQuantity>
    <LineExtensionAmountCurr>42.50</LineExtensionAmountCurr><LineExtensionAmount>1062.50</LineExtensionAmount>
    <LineExtensionAmountTaxInclusiveCurr>42.50</LineExtensionAmountTaxInclusiveCurr>
    <UnitPrice>106.25</UnitPrice><ClassifiedTaxCategory><Percent>0</Percent></ClassifiedTaxCategory>
    <Item><Description>Test socks</Description><CatalogueItemIdentification><ID>1234567890128</ID></CatalogueItemIdentification>
    <SellersItemIdentification><ID>TEST-999L</ID></SellersItemIdentification></Item></InvoiceLine>
  <InvoiceLine><ID>other-uuid</ID><InvoicedQuantity>1</InvoicedQuantity>
    <LineExtensionAmountCurr>9</LineExtensionAmountCurr><LineExtensionAmountTaxInclusiveCurr>9</LineExtensionAmountTaxInclusiveCurr>
    <ClassifiedTaxCategory><Percent>0</Percent></ClassifiedTaxCategory>
    <Item><SellersItemIdentification><ID>shipping</ID></SellersItemIdentification></Item></InvoiceLine>
</InvoiceLines>
<NonTaxedDeposits><NonTaxedDeposit><DepositAmountCurr>20</DepositAmountCurr></NonTaxedDeposit></NonTaxedDeposits>
<LegalMonetaryTotal><TaxExclusiveAmountCurr>51.50</TaxExclusiveAmountCurr><TaxInclusiveAmountCurr>51.50</TaxInclusiveAmountCurr>
<PaidDepositsAmountCurr>-20</PaidDepositsAmountCurr><PayableAmountCurr>31.50</PayableAmountCurr></LegalMonetaryTotal>
<PaymentMeans><Payment><PaidAmount>31.50</PaidAmount><Details><PaymentDueDate>2026-03-12</PaymentDueDate></Details></Payment></PaymentMeans>
</Invoice>"""


def pdf(content=ISDOC):
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    if content is not None:
        writer.add_attachment("invoice.isdoc", content)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


class LastingInvoiceTests(unittest.TestCase):
    def test_equal_facts_preserve_eur_cost_deposit_and_nonstock_shipping(self):
        pdf_variant = pdf(ISDOC.replace(b"<PayableAmountCurr>31.50", b"<PayableAmountCurr>0")
                          .replace(b"<PaidAmount>31.50", b"<PaidAmount>0"))
        document = lasting_invoice.parse_isdoc(ISDOC)
        self.assertEqual(document, lasting_invoice.parse_invoice_pdf(pdf_variant))
        self.assertEqual(document.gross, Decimal("51.50"))
        self.assertEqual(document.paid_deposits, Decimal("20"))
        self.assertEqual(document.receiving_lines[0].price, Decimal("4.25"))
        self.assertEqual(document.receiving_lines[0].qty, Decimal("10"))
        self.assertEqual(len(document.receiving_lines), 1)
        metadata, lines = invoice_archive.parse_uploaded_document("lasting", "original.pdf", pdf_variant)
        self.assertEqual((metadata, lines), invoice_archive.parse_uploaded_document("lasting", "original.isdoc", ISDOC))
        self.assertEqual(metadata["source_paid_amount"], Decimal("20"))
        self.assertEqual(lines[0].ean, "1234567890128")
        self.assertEqual(lines[1].source_facts["line_type"], "shipping")

    def test_receiving_rechecks_same_original_when_other_format_is_uploaded(self):
        def parse(extension, content):
            return invoice_pdf.parse_document("lasting", extension, content)

        for first_suffix, first, second_suffix, second in (
            (".isdoc", ISDOC, ".pdf", pdf()), (".pdf", pdf(), ".isdoc", ISDOC),
        ):
            with self.subTest(first=first_suffix), TemporaryDirectory() as directory:
                root = Path(directory)
                initial = save_receiving_invoice(first, root, "lasting", parser=lambda data: parse(first_suffix, data),
                    source_suffix=first_suffix, parse_original=parse)
                replay = save_receiving_invoice(second, root, "lasting", parser=lambda data: parse(second_suffix, data),
                    source_suffix=second_suffix, parse_original=parse)
                self.assertTrue(replay["replayed"])
                self.assertEqual(initial["path"], replay["path"])
                source = receiving_source.load_source(root, "lasting", "1234567890", root / initial["csv_path"],
                                                       _parse_invoice_csv)
                self.assertEqual(len(source.rows), 1)
                self.assertEqual(source.rows[0]["ordered_qty"], Decimal("10"))
                self.assertEqual(source.rows[0]["unit_price"], Decimal("4.25"))

    def test_rejects_mismatched_vendor_totals_deposits_and_non_invoice_pdf(self):
        for changed in (
            ISDOC.replace(b"<ID>25205196", b"<ID>26001217"),
            ISDOC.replace(b"<TaxExclusiveAmountCurr>51.50", b"<TaxExclusiveAmountCurr>50"),
            ISDOC.replace(b"<DepositAmountCurr>20", b"<DepositAmountCurr>21"),
            ISDOC.replace(b"<ForeignCurrencyCode>EUR", b"<ForeignCurrencyCode>USD"),
            b"<!DOCTYPE Invoice>" + ISDOC,
        ):
            with self.subTest(changed=changed[:75]), self.assertRaises(InvoiceParseError):
                lasting_invoice.parse_isdoc(changed)
        with self.assertRaises(InvoiceParseError):
            lasting_invoice.parse_invoice_pdf(pdf(None))


@unittest.skipUnless(TEST_URL, DATABASE_REQUIRED)
class LastingInvoiceArchiveTests(InvoiceDatabaseCase):
    async def test_isdoc_reconcile_and_pdf_attach_to_one_archived_invoice_without_receiving(self):
        config_io.save_supplier("lasting", {"name": "Lasting Sport", "product_code_prefix": "LA-"})
        async with self.sessions() as db:
            first = await invoice_upload.upload(db, supplier_code=None, filename="lasting.isdoc", content=ISDOC)
            self.assertTrue(first["processing"]["receiving_ready"])
        async with self.sessions() as db:
            reconcile = await invoice_archive.reconcile_supplier(db, InvoiceReconcileInput(supplier_code="lasting"))
            self.assertEqual((reconcile["created"], reconcile["existing"], reconcile["conflicts"]), (0, 1, []))
            await db.commit()
        async with self.sessions() as db:
            second = await invoice_upload.upload(db, supplier_code=None, filename="lasting.pdf", content=pdf())
            self.assertTrue(second["replayed"])
            self.assertTrue(second["processing"]["receiving_ready"])
            self.assertEqual(first["id"], second["id"])
            self.assertEqual(first["csv_path"], second["csv_path"])
        with self.assertRaises(invoice_archive.InvoiceArchiveError):
            async with self.sessions() as db:
                changed = ISDOC.replace(b"TEST-999L", b"OTHER-999L")
                await invoice_upload.upload(db, supplier_code="lasting", filename="changed.isdoc", content=changed)
        rows = await self.rows("SELECT * FROM uploaded_invoices")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["total_with_vat"], Decimal("51.50"))
        self.assertEqual(invoice_finance.snapshot(rows[0])["outstanding_amount"], "31.50")
        self.assertEqual(await self.scalar("SELECT count(*) FROM invoice_files WHERE role='original'"), 2)
        self.assertEqual(await self.scalar("SELECT count(*) FROM uploaded_invoice_lines"), 2)
        await self.assert_no_inventory_effects()
