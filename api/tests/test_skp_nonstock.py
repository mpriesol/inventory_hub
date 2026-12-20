"""Nonphysical SK Profi Bike rows in old and new sources, synthetic fixtures."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sqlalchemy import text

from invoice_db_fixture import DATABASE_REQUIRED, TEST_URL, InvoiceDatabaseCase
from inventory_hub.adapters import sk_profi_bike_invoice as skp
from inventory_hub.routers.receiving_db import _parse_invoice_csv
from inventory_hub.services import invoice_products, invoice_upload, receiving_source
from inventory_hub.services.inventory_matching import evidence
from test_sk_profi_bike_invoice import invoice_text


def example():
    return (invoice_text().replace('DEMO-A Test product alpha', '02 Doprava')
            .replace('DEMO-B Test product beta', '06 Bonus za rýchlu platbu')
            .replace('DEMO-C', '06'))


class NonStockTests(unittest.TestCase):
    def test_exact_pair_only_and_original_amounts_preserved(self):
        invoice = skp.parse_invoice_text(example())
        self.assertEqual(invoice.net, skp.parse_invoice_text(invoice_text()).net)
        self.assertEqual([x.sku for x in invoice.receiving_lines], ['06'])
        self.assertIn(b'Test product gamma', invoice.csv_bytes())
        self.assertNotIn(b'Doprava', invoice.csv_bytes())
        self.assertNotIn(b'Bonus', invoice.csv_bytes())
        self.assertIsNone(skp.skp_service_kind('other', '02', 'Doprava'))
        self.assertIsNone(skp.skp_service_kind('sk-profi-bike', '06', 'Doprava'))
        self.assertEqual(len(skp.parse_invoice_text(example().replace('Doprava', 'Doprava Plus')).receiving_lines), 2)
        with self.assertRaises(skp.InvoiceParseError):
            skp.parse_invoice_text(example().replace('06 Test product gamma', '02 Doprava'))

    def test_verified_legacy_csv_is_read_as_goods_only_without_overwriting_it(self):
        raw = b'%PDF-synthetic'
        invoice = skp.parse_invoice_text(example())
        with TemporaryDirectory() as directory, patch.object(skp, 'parse_invoice_pdf', return_value=invoice):
            root = Path(directory)
            def save():
                return skp.save_receiving_invoice(raw, root, 'sk-profi-bike')
            path = root / save()['csv_path']

            def read():
                return receiving_source.load_source(root, 'sk-profi-bike', invoice.key, path, _parse_invoice_csv)

            new = read()
            self.assertEqual(len(new.rows), 1)
            old = invoice._csv(invoice.lines)
            path.write_bytes(old)
            with self.assertRaises(receiving_source.ReceivingSourceError):
                read()  # The current index still declares goods only.
            index = path.parents[1] / 'index.latest.json'
            entries = json.loads(index.read_text())
            entries['sk-profi-bike:' + invoice.key]['items_count'] = len(invoice.lines)
            index.write_text(json.dumps(entries))
            self.assertTrue(save()['replayed'])
            self.assertEqual(read().rows, new.rows)
            self.assertEqual(read().source_hash, new.source_hash)
            self.assertEqual(path.read_bytes(), old)
            path.write_bytes(old.replace(b'Doprava', b'Changed'))
            with self.assertRaises(receiving_source.ReceivingSourceError):
                read()
            with self.assertRaises(skp.InvoiceConflictError):
                save()


@unittest.skipUnless(TEST_URL, DATABASE_REQUIRED)
class NonStockArchiveTests(InvoiceDatabaseCase):
    async def test_history_new_source_and_matching_exclude_charges(self):
        invoice = skp.parse_invoice_text(example())
        async with self.sessions() as db:
            await db.execute(text("INSERT INTO suppliers(code,name) VALUES ('sk-profi-bike','Fixture')"))
            with patch.object(skp, 'parse_invoice_pdf', return_value=invoice):
                for _ in range(2):
                    result = await invoice_upload.upload(db, supplier_code='sk-profi-bike', filename='example.pdf',
                        content=b'%PDF-fixture', historical_import=True)
                    self.assertTrue(result['processing']['receiving_ready'])
            header = (await db.execute(text("SELECT *, 'sk-profi-bike' AS supplier_code FROM uploaded_invoices"))).one()
            rows = (await db.execute(text('SELECT * FROM uploaded_invoice_lines ORDER BY line_number'))).all()
            self.assertEqual(len(rows), 3)
            self.assertEqual([x.raw_data['source_facts']['line_type'] for x in rows[:2]], ['freight', 'fee'])
            # A previously parsed archive has the same source hash but no classification.
            await db.execute(text("UPDATE uploaded_invoice_lines SET raw_data=raw_data-'source_facts'"))
            with patch.object(invoice_products.config_io, 'load_supplier', return_value={'product_code_prefix': 'TE-'}):
                document = await invoice_products.load_for_draft(db, header.id)
                self.assertEqual([x.line_number for x in document.lines], [3])
                legacy = (await db.execute(text('SELECT * FROM uploaded_invoice_lines ORDER BY line_number'))).all()
                view = await invoice_products.project(db, header, legacy)
                self.assertEqual([view[x.id]['line_type'] for x in legacy[:2]], ['freight', 'fee'])
                self.assertFalse(any(view[x.id]['can_prepare'] for x in legacy[:2]))
            _, codes = await evidence.invoice_evidence(db)
            self.assertEqual([entry[2] for entry in codes['sk-profi-bike', '06']], ['Test product gamma'])
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM uploaded_invoices')), 1)
            await self.assert_no_inventory_effects()
