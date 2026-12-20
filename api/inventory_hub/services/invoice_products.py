"""Current supplier invoice/card identity and durable, receipt-free product preparation."""
import re
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select, text

from inventory_hub import config_io
from inventory_hub.adapters.sk_profi_bike_invoice import skp_service_kind
from inventory_hub.db_models import Supplier
from inventory_hub.product_import_models import ProductImportDraft
from inventory_hub.services.catalog import CatalogError
from inventory_hub.services.identifiers import ProductIdentifierService
from inventory_hub.services.product_identity import verified_barcodes
from inventory_hub.services.receiving_products import inspect_products, prepare_products
from inventory_hub.supplier_prefix import SupplierPrefixError, get_supplier_prefix


@dataclass
class InvoiceProductLine:
    id: int
    line_number: int
    product_id: int | None
    matched_supplier_product_id: int | None
    supplier_sku: str | None
    ean: str
    description: str | None
    unit_price: Decimal | None
    vat_rate: Decimal | None


@dataclass
class InvoiceProducts:
    id: int
    supplier: Supplier
    invoice_number: str
    invoice_currency: str | None
    lines: list[InvoiceProductLine]
    session_data: dict
    supplier_cfg: dict
    can_prepare: bool
    warehouse_id = None

    @property
    def supplier_id(self):
        return self.supplier.id

    @property
    def archive_origin(self):
        return {'kind': 'invoice', 'supplier': self.supplier.code, 'invoice_id': self.id,
                'invoice_no': self.invoice_number}


async def _document(db, header, rows, *, for_draft=False):
    if header.direction != 'purchase' or not header.supplier_id or header.is_service_invoice:
        return None
    supplier = await db.get(Supplier, header.supplier_id)
    lines = []
    for line in rows:
        if skp_service_kind(supplier.code, line.supplier_sku, line.product_name):
            continue
        if (line.raw_data or {}).get('vertone_review'):
            continue
        facts = line.raw_data.get('source_facts') if isinstance(line.raw_data, dict) else None
        if isinstance(facts, dict) and facts.get('line_type') not in (None, 'goods'):
            continue
        # The archive stores raw and indexed (GTIN-equivalent) barcode values.
        # Preserve the original printed EAN for display and use all verified codes for identity.
        codes = '/'.join(filter(None, [line.ean, *(line.barcode_values or [])]))
        price = line.unit_price if not header.vat_included or line.unit_price_with_vat is not None else None
        lines.append(InvoiceProductLine(line.id, line.line_number, line.matched_product_id,
            line.matched_supplier_product_id, line.supplier_sku, codes, line.product_name, price, line.vat_rate))
    if not lines:
        return None
    try:
        cfg = config_io.load_supplier(supplier.code, write_back_on_load=False)
    except SupplierPrefixError:
        if for_draft:
            raise
        # Viewing archived source facts must still work during a configuration edit.
        # Without configuration only explicit stored identity evidence is consulted.
        cfg = {}

    document = InvoiceProducts(header.id, supplier, header.invoice_number, header.currency,
        lines, {}, cfg, bool(header.invoice_number and header.document_type == 'invoice' and not header.archived_at and header.currency))
    # The draft owns its original line IDs. Reopening a historical document
    # does not require keeping a second mutable copy of that lineage on the invoice.
    drafts = (await db.execute(select(ProductImportDraft.id, ProductImportDraft.document['receiving_rows'])
        .where(ProductImportDraft.supplier == supplier.code,
               ProductImportDraft.document['receiving_origin'].contains({'kind': 'invoice', 'invoice_id': header.id})))).all()
    document.session_data['product_drafts'] = {
        str(line_id): draft_id for draft_id, lineage in drafts
        for item in (lineage or {}).values() for line_id in item['line_ids']}
    return document


async def load_for_draft(db, invoice_id, *, lock=False):
    header = (await db.execute(text('SELECT * FROM uploaded_invoices WHERE id=:id' + (' FOR UPDATE' if lock else '')),
                               {'id': invoice_id})).first()
    if header is None:
        return None
    lines = (await db.execute(text('SELECT * FROM uploaded_invoice_lines WHERE invoice_id=:id ORDER BY line_number'),
                              {'id': invoice_id})).all()
    return await _document(db, header, lines, for_draft=True)


def display_gtin(code):
    # A transport feed may spell an EAN-13 in its zero-padded GTIN-14 container.
    # This normalizes comparison only and never modifies a product identifier.
    value = code[1:] if len(code) == 14 and code.startswith('0') else code
    return ProductIdentifierService.gtin_key(value)


def presentation(original, product, source, item):
    if item['status'] == 'ambiguous':
        return {'display_ean': original.ean, 'short_product_name': original.product_name}
    # Different spellings of a single GTIN are equivalent; keep source padding.
    codes = [code.strip() for code in source.eans if code.strip()] if source and source.eans else verified_barcodes((item['display_ean'],))
    keys = {display_gtin(code) for code in codes}
    display_ean = original.ean or (codes[0] if len(keys) == 1 and None not in keys else None)
    titles = [' '.join(name.split()) for name in (source.name if source else None, product.name if product else None) if name and name.strip()]
    title = min(titles, key=len) if titles else original.product_name
    if title and source:
        for axis in source.variant_attributes:
            value = axis.value.strip()
            if value and not re.search(r'(?<!\w)' + re.escape(value) + r'(?!\w)', title, re.IGNORECASE):
                title += ' ' + value
    return {'display_ean': display_ean, 'short_product_name': title}


async def project(db, header, rows):
    document = await _document(db, header, rows)
    review = {row.id: {'card_status': 'ambiguous', 'matched_product_id': None, 'can_prepare': False}
              for row in rows if (row.raw_data or {}).get('vertone_review')}
    if header.direction == 'purchase':
        for row in rows:
            kind = skp_service_kind(getattr(header, 'supplier_code', None), row.supplier_sku, row.product_name)
            if kind:
                review[row.id] = {'line_type': kind, 'can_prepare': False}
    if document is None:
        return review
    originals = {row.id: row for row in rows}
    report, resolved = await inspect_products(db, document, get_supplier_prefix(document.supplier_cfg),
                                       supplier_cfg=document.supplier_cfg)
    return review | {row['line_id']: {
        **presentation(originals[row['line_id']], *resolved[row['line_id']][:2], row),
        'card_status': row['status'], 'matched_product_id': row['product_id'],
        'product_sku': row['product_code'] if row['product_id'] else None,
        'matched_product_name': row['product_name'] if row['product_id'] else None,
        'can_prepare': document.can_prepare and row['can_prepare'], 'draft_id': row['draft_id'],
    } for row in report['items']}


async def prepare(db, invoice_id, line_ids):
    # Competing selections serialize on the document; a lost reply can resume
    # the same draft via its persisted origin/lineage.
    document = await load_for_draft(db, invoice_id, lock=True)
    if document is None or not document.can_prepare:
        raise CatalogError('invoice_preparation_unavailable', 'Tento doklad nie je dostupný na prípravu kariet.', 409)
    return await prepare_products(db, document, get_supplier_prefix(document.supplier_cfg), line_ids)
