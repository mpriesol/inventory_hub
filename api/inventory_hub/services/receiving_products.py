"""Invoice product preparation reuses catalog drafts without receiving any stock.

Status reads never change invoice facts. Preparation serializes only the receipt
selection; imported aliases are reconciled into active lines in a separate
session -> identity locked operation, preserving the scanner's lock order.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import replace
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import or_, select, text

from inventory_hub.catalog_types import CatalogPrices, CatalogProduct, ShopImportOptions
from inventory_hub.db_models import FeedRunStatus, IdentifierType, ProductIdentifier, ReceivingStatus, Shop, SupplierFeed, SupplierProduct
from inventory_hub.db_models_ext import ProductSupplySource, ReceivingLine, ReceivingSession, ShopProduct, StockBalance
from inventory_hub.product_editor_models import ProductEditorOverride
from inventory_hub.product_import_models import ProductImportDraft
from inventory_hub.product_import_types import DraftCreate
from inventory_hub.services.catalog import CatalogError, _source_configured, public_product, supplier_config
from inventory_hub.services import supplier_packs as packs
from inventory_hub.services.identifiers import ProductIdentifierService
from inventory_hub.services.product_identity import IDENTITY_WRITE_LOCK, RemoteIdentity, load_identity_index, verified_barcodes
from inventory_hub.stock_tracking_models import StockTracking
from inventory_hub.supplier_prefix import canonical_supplier_sku, get_supplier_prefix

STATUSES = ('matched', 'basic_card', 'feed_only', 'not_found', 'ambiguous', 'feed_unverified')
ACTIVE = (ReceivingStatus.new, ReceivingStatus.in_progress, ReceivingStatus.paused)


def is_basic_card(product, *, has_shop=False, import_fields=None):
    return bool(product and (product.created_from_source or '').startswith('invoice:')
                and product.validation_required and not has_shop and not import_fields)


def _barcode_owner(index, eans):
    """All barcodes must already independently identify one existing card."""
    owners = [set().union(*(index.by_barcode.get(value, set())
                           for value in ProductIdentifierService.gtin_equivalents(ean))) for ean in eans]
    if not owners or any(len(ids) != 1 for ids in owners):
        return None
    combined = set().union(*owners)
    return next(iter(combined)) if len(combined) == 1 else None


def _barcode_keys(eans):
    return {ProductIdentifierService.gtin_key(ean) for ean in eans}


def raw_identity(supplier_id, line, prefix):
    """The un-enriched identity used again by physical receiving finalization."""
    sku = (line.supplier_sku or '').strip()
    return RemoteIdentity(0, prefix + sku if sku else '',
        barcodes=(line.ean or '',), supplier_id=supplier_id, supplier_sku=sku,
        expected_product_id=line.product_id)


def _identity(session, line, prefix, source=None, *, expected=None):
    identity = raw_identity(session.supplier_id, line, prefix)
    # A printed supplier code alone is not a Hub SKU. A receipt's historical
    # prefixed SKU rule remains part of its existing finalization contract.
    if getattr(session, 'archive_origin', None):
        identity = replace(identity, code='')
    return replace(identity,
        barcodes=(line.ean or '', *(source.eans if source else [])),
        expected_product_id=line.product_id if expected is None else expected)


async def _catalog_candidates(db, session):
    """Only indexed, active listing snapshots count as feed products.

    Minimal SupplierProduct rows created by receiving are not catalog matches.
    Exact supplier SKU and verified invoice barcodes are the only search keys.
    """
    skus = sorted({(line.supplier_sku or '').strip() for line in session.lines} - {''})
    eans = sorted({value for line in session.lines for raw in verified_barcodes((line.ean,))
                   for value in ProductIdentifierService.gtin_equivalents(raw)})
    source_ids = sorted({line.matched_supplier_product_id for line in session.lines if line.matched_supplier_product_id})
    rows = {}
    for start in range(0, max(len(skus), len(eans), len(source_ids)), 200):
        conditions = []
        if skus[start:start + 200]:
            conditions.append(SupplierProduct.supplier_sku.in_(skus[start:start + 200]))
        if source_ids[start:start + 200]:
            conditions.append(SupplierProduct.id.in_(source_ids[start:start + 200]))
        if eans[start:start + 200]:
            conditions.append(SupplierProduct.ean.in_(eans[start:start + 200]))
            conditions.extend(SupplierProduct.attributes['catalog']['eans'].contains([ean]) for ean in eans[start:start + 200])
        if not conditions:
            continue
        found = (await db.scalars(select(SupplierProduct).join(SupplierFeed, SupplierFeed.id == SupplierProduct.source_feed_id).where(
            SupplierProduct.supplier_id == session.supplier_id,
            SupplierProduct.is_active.is_(True), SupplierProduct.source_feed_id.is_not(None),
            SupplierFeed.is_active.is_(True), SupplierFeed.feed_type != 'stock', SupplierFeed.code != 'stock',
            SupplierProduct.attributes.has_key('catalog'), or_(*conditions)))).all()
        rows.update((row.id, row) for row in found)
    by_id, by_sku, by_ean = {}, defaultdict(list), defaultdict(list)
    malformed = False
    for row in rows.values():
        try:
            source = public_product(row, detail=True, display=True)
        except (ValueError, TypeError):
            malformed = True
            continue
        by_id[row.id] = source
        by_sku[row.supplier_sku].append(source)
        for ean in verified_barcodes((row.ean, *source.eans)):
            by_ean[ProductIdentifierService.gtin_key(ean)].append(source)
    from inventory_hub.services.catalog import normalize_stored_groups
    from inventory_hub.services.catalog_hub_identity import attach
    products = list(by_id.values())
    await normalize_stored_groups(db, products)
    await attach(db, products, rows)
    return by_id, by_sku, by_ean, malformed


async def _feed_verified(db, session, cfg):
    feeds = (await db.scalars(select(SupplierFeed).where(
        SupplierFeed.supplier_id == session.supplier_id, SupplierFeed.is_active.is_(True),
        SupplierFeed.code != 'stock', SupplierFeed.feed_type != 'stock'))).all()
    configured = {key for key, source in (cfg.get('feeds', {}).get('sources') or {}).items()
                  if isinstance(source, dict) and key != 'stock' and source.get('type') != 'stock'
                  and _source_configured(source)}
    by_code = {feed.code: feed for feed in feeds}
    expected = configured | set(by_code)
    return bool(expected) and all(key in by_code and by_code[key].last_run_status == FeedRunStatus.completed
               and by_code[key].last_run_id is not None for key in expected)


async def _source_owners(db, session):
    """Include explicit bindings even for supplier records without a listing snapshot."""
    skus = {line.supplier_sku.strip() for line in session.lines if line.supplier_sku}
    ids = {line.matched_supplier_product_id for line in session.lines if line.matched_supplier_product_id}
    if not skus and not ids:
        return {}, {}
    owners = (await db.execute(select(SupplierProduct.id, SupplierProduct.supplier_sku, ProductSupplySource.product_id)
        .join(ProductSupplySource, ProductSupplySource.supplier_product_id == SupplierProduct.id)
        .where(SupplierProduct.supplier_id == session.supplier_id, SupplierProduct.is_active.is_(True),
               ProductSupplySource.is_active.is_(True),
               or_(SupplierProduct.supplier_sku.in_(skus), SupplierProduct.id.in_(ids))))).all()
    return ({sku: owner for _, sku, owner in owners}, {id: owner for id, _, owner in owners})


def document_origin(session):
    return getattr(session, 'archive_origin', None) or {
        'kind': 'receiving', 'supplier': session.supplier.code,
        'session_id': session.id, 'invoice_no': session.invoice_number}


def _same_origin(session, origin):
    expected = document_origin(session)
    # Older receipt drafts can predate the explicit "kind" discriminator.
    return {**{'kind': 'receiving'}, **(origin or {})} == expected


async def _prepared_product_ids(db, session):
    """Verified saved draft lineage also identifies invoice lines lacking codes."""
    links = (session.session_data or {}).get('product_drafts') or {}
    if not links:
        return {}
    drafts = list(await db.scalars(select(ProductImportDraft).where(ProductImportDraft.id.in_(set(links.values())))))
    candidates = defaultdict(set)
    for draft in drafts:
        origin = (draft.document or {}).get('receiving_origin') or {}
        if draft.supplier != session.supplier.code or not _same_origin(session, origin):
            continue
        lineage = draft.document.get('receiving_rows') or {}
        for row in draft.document.get('rows', []):
            product_id = row.get('hub_product_id')
            if not product_id:
                continue
            context = lineage.get(str(row['id']), lineage.get(row['id'], {}))
            for line_id in context.get('line_ids', []):
                if links.get(str(line_id)) == draft.id:
                    candidates[line_id].add(product_id)
    return candidates


async def inspect_products(db, session, prefix, *, supplier_cfg=None):
    """Return a read-only projection plus trusted source/product objects."""
    cfg = supplier_config(session.supplier.code) if supplier_cfg is None else supplier_cfg
    verified = await _feed_verified(db, session, cfg)
    by_id, by_sku, by_ean, malformed = await _catalog_candidates(db, session)
    verified = verified and not malformed
    prepared_ids = await _prepared_product_ids(db, session)
    pack_rows = await packs.active(db, session.supplier_id)
    line_packs = {line.id: packs.for_line(pack_rows, line) for line in session.lines}

    def line_identity(line, source=None):
        saved = prepared_ids.get(line.id, set())
        expected = line.product_id or (next(iter(saved)) if len(saved) == 1 else None)
        raw = _identity(session, line, prefix, source, expected=expected)
        matched = line_packs[line.id]
        return packs.adapt(raw, matched[0]) if len(matched) == 1 else raw
    owner_by_code, owner_by_source = await _source_owners(db, session)
    candidates = {}
    identities = [RemoteIdentity(0, expected_product_id=pid) for pid in set(owner_by_source.values())]

    def source_identity(source, expected=None):
        # A catalog's proposed SKU is not an established card identity on an archived invoice.
        code = '' if getattr(session, 'archive_origin', None) else source.shop_code
        return RemoteIdentity(0, code, barcodes=tuple(source.eans), supplier_id=session.supplier_id,
                              supplier_sku=source.code, expected_product_id=expected)

    for line in session.lines:
        found = {p.id: p for p in by_sku[(line.supplier_sku or '').strip()]}
        if line.matched_supplier_product_id in by_id:
            found[line.matched_supplier_product_id] = by_id[line.matched_supplier_product_id]
        for ean in verified_barcodes((line.ean,)):
            found.update((p.id, p) for p in by_ean[ProductIdentifierService.gtin_key(ean)])
        candidates[line.id] = list(found.values())
        if pack_rows and len(found) == 1:
            source = next(iter(found.values()))
            # The invoice may name the piece while the catalog names the carton.
            source_keys = set().union(*(packs.keys(value) for value in source.eans))
            line_packs[line.id] = [p for p in pack_rows if p in line_packs[line.id]
                                   or p.box_key in source_keys or (p.box_code and p.box_code == source.code)]
        identities.append(line_identity(line))
        for pack in line_packs[line.id]:
            if pack.box_gtin:
                identities.append(packs.carton_identity(session.supplier_id, pack.box_gtin))
        if len(found) == 1:
            source = next(iter(found.values()))
            identities.append(line_identity(line, source))
            identities.append(source_identity(source, source.hub_product_id))
    index = await load_identity_index(db, 0, identities, local=True)
    product_ids = list(index.products)
    shops = set((await db.scalars(select(ShopProduct.product_id).where(ShopProduct.product_id.in_(product_ids)))).all()) if product_ids else set()
    overrides = {row.product_id: row.data or {} for row in (await db.scalars(select(ProductEditorOverride).where(
        ProductEditorOverride.product_id.in_(product_ids)))).all()} if product_ids else {}
    stock = dict((await db.execute(select(StockTracking.product_id, StockBalance.qty_on_hand)
        .outerjoin(StockBalance, (StockBalance.product_id == StockTracking.product_id)
                   & (StockBalance.warehouse_id == StockTracking.warehouse_id))
        .where(StockTracking.product_id.in_(product_ids), StockTracking.warehouse_id == session.warehouse_id))).all()) if product_ids and session.warehouse_id else {}
    links = (session.session_data or {}).get('product_drafts') or {}
    items, resolved = [], {}
    invoice_sku_eans = defaultdict(list)
    for line in session.lines:
        eans = set(verified_barcodes((line.ean,)))
        if line.supplier_sku and eans:
            invoice_sku_eans[line.supplier_sku.strip()].append(eans)
    inconsistent_skus = {sku for sku, groups in invoice_sku_eans.items()
                         if len(groups) > 1 and not set.intersection(*[_barcode_keys(group) for group in groups])
                         and _barcode_owner(index, set().union(*groups)) is None}
    for line in sorted(session.lines, key=lambda item: item.line_number):
        sources = candidates[line.id]
        source = sources[0] if len(sources) == 1 else None
        warnings = []
        resolution = index.resolve(line_identity(line, source))
        reasons = list(resolution.reasons)
        candidate_product_ids = set(resolution.candidate_product_ids)
        invoice_eans = set(verified_barcodes((line.ean,)))
        feed_eans = set(verified_barcodes(source.eans)) if source else set()
        conflict = len(sources) > 1 or resolution.status == 'conflict'
        matched = line_packs[line.id]
        if matched:
            raw = _identity(session, line, prefix, source)
            if (len(matched) > 1 or not packs.consistent(index, matched[0], raw)
                    or resolution.product_id != matched[0].product_id):
                conflict = True
                reasons.append('pack_conflict')
            else:
                warnings.append(f"Balenie dodávateľa obsahuje {matched[0].pieces} ks. Overte fakturovanú jednotku.")
        saved_ids = prepared_ids.get(line.id, set())
        if len(saved_ids) > 1 or line.product_id and saved_ids and saved_ids != {line.product_id}:
            conflict = True
            reasons.append('assigned_product_changed')
            candidate_product_ids.update(saved_ids)
        if (line.supplier_sku or '').strip() in inconsistent_skus:
            conflict = True
            reasons.append('invoice_sku_ean_conflict')
            warnings.append('Rovnaký dodávateľský kód má na faktúre odlišné EAN. Skontrolujte zhodu.')
        if len(sources) > 1:
            reasons.append('catalog_candidates_ambiguous')
            warnings.append('Viac produktov vo feede zodpovedá kódu alebo EAN. Skontrolujte zhodu.')
        if (not matched and invoice_eans and feed_eans and not _barcode_keys(invoice_eans).intersection(_barcode_keys(feed_eans))
                and _barcode_owner(index, invoice_eans | feed_eans) is None):
            conflict = True
            reasons.append('invoice_catalog_ean_conflict')
            warnings.append(f"EAN na faktúre ({', '.join(sorted(invoice_eans))}) sa nezhoduje s EAN vo feede ({', '.join(sorted(feed_eans))}).")
        if source:
            if source.hub_identity_status == 'conflict' or 'duplicate_supplier_code' in source.import_blockers:
                conflict = True
                reasons.extend(source.hub_identity_reasons or ['catalog_candidates_ambiguous'])
            feed_identity = source_identity(source, resolution.product_id)
            feed_resolution = index.resolve(packs.adapt(feed_identity, matched[0]) if len(matched) == 1 else feed_identity)
            if feed_resolution.status == 'conflict':
                conflict = True
                reasons.extend(feed_resolution.reasons)
                candidate_product_ids.update(feed_resolution.candidate_product_ids)
            elif resolution.product_id is None and feed_resolution.product_id is not None:
                resolution = feed_resolution
        owners = {pid for pid in (owner_by_code.get((line.supplier_sku or '').strip()),
                                   owner_by_source.get(line.matched_supplier_product_id),
                                   source.hub_product_id if source else None) if pid is not None}
        if owners:
            owned = index.resolve(replace(line_identity(line, source), expected_product_id=next(iter(owners))))
            if (len(owners) != 1 or owned.status == 'conflict'
                    or (resolution.product_id is not None and resolution.product_id != owned.product_id)):
                conflict = True
                reasons.append('supplier_identifier_conflict')
                candidate_product_ids.update(owners)
            elif not conflict:
                resolution = owned
        if conflict and not warnings:
            warnings.append('Kód, EAN alebo uložené priradenie označujú odlišné produkty.')
        if matched and not conflict and packs.for_line(pack_rows, line):
            resolution.matched_by = 'supplier_pack'
        product = index.products.get(resolution.product_id) if not conflict else None
        if conflict:
            status = 'ambiguous'
        elif product:
            status = 'basic_card' if is_basic_card(product, has_shop=product.id in shops,
                import_fields=overrides.get(product.id, {}).get('import_fields')) else 'matched'
        elif source:
            status = 'feed_only'
        else:
            status = 'not_found' if verified else 'feed_unverified'
        can_prepare = not matched and status in ('basic_card', 'feed_only', 'not_found', 'feed_unverified')
        if not (line.supplier_sku or '').strip() and not source and status != 'matched':
            warnings.append('Chýba dodávateľský kód. V príprave overte značku a kód konkrétneho výrobku; kód sa nebude odhadovať.')
        if not verified:
            warnings.append('Feed sa nepodarilo overiť. Na prípravu možno použiť dostupné údaje z faktúry alebo posledného feedu.')
        eans = verified_barcodes((line.ean,)) or (tuple(sorted(index.product_barcodes.get(product.id, set()))) if product else ()) or tuple(source.eans if source else [])
        items.append({'line_id': line.id, 'status': status, 'product_id': product.id if product else None,
            'product_code': product.sku if product else (source.shop_code if source else None),
            'product_name': product.name if product else (source.name if source else None),
            'item_type': product.item_type if product else None, 'stock_unit': product.stock_unit if product else None,
            'catalog_product_id': source.id if source else None, 'display_ean': '/'.join(eans),
            'stock_confirmed': bool(product and product.item_type == 'stock' and product.id in stock),
            'own_stock_qty': float(stock[product.id] or 0) if product and product.item_type == 'stock' and product.id in stock else None,
            'can_prepare': can_prepare, 'draft_id': links.get(str(line.id)), 'warnings': warnings,
            'conflict_reasons': sorted(set(reasons)) if conflict else [],
            'candidate_products': [{'id': id, 'code': index.products[id].sku, 'name': index.products[id].name}
                                   for id in sorted(candidate_product_ids) if id in index.products] if conflict else [],
            'candidate_sources': [{'id': p.id, 'code': p.code, 'name': p.name, 'eans': p.eans} for p in sources] if conflict else []})
        resolved[line.id] = (product, source, resolution)
    counts = Counter(item['status'] for item in items)
    return {'session_id': session.id, 'invoice_no': session.invoice_number, 'warehouse_id': session.warehouse_id,
            'feed_verified': verified, 'feed_warning': None if verified else 'Feed sa nepodarilo overiť.',
            'items': items, 'counts': {status: counts[status] for status in STATUSES}}, resolved


def _preparation_key(line, product, source):
    if product:
        return ('product', product.id)
    if source:
        return ('catalog', source.id)
    sku = (line.supplier_sku or '').strip()
    return ('supplier_sku', sku) if sku else ('invoice_line', line.id)


def _invoice_source(session, line, prefix, product, source):
    if source:
        # Drop live display fields; identity evidence is checked again on save.
        result = CatalogProduct.model_validate(source.model_dump())
        result.id = line.id
        return result
    sku = (line.supplier_sku or '').strip()
    code = product.sku if product else canonical_supplier_sku(prefix, sku) if sku else ''
    purchase = line.unit_price
    if purchase is not None and (not purchase.is_finite() or purchase < 0):
        purchase = None
    # Draft merchandising prices have two decimals; receipt/FIFO retains the
    # untouched four-decimal invoice unit price on each individual line.
    purchase = purchase.quantize(Decimal('.01'), rounding=ROUND_HALF_UP) if purchase is not None else None
    return CatalogProduct(id=line.id, supplier=session.supplier.code, feed_key='invoice', code=sku,
        shop_code=code, name=(line.description or (product.name if product else sku))[:500],
        eans=list(verified_barcodes((line.ean,))),
        prices=CatalogPrices(currency=session.invoice_currency, purchase_net=purchase,
            vat_percent=line.vat_rate),
        raw_fields={'source': 'invoice', 'invoice_no': session.invoice_number, 'supplier_code': sku},
        source_hash=sha256(f'invoice:{session.id}:{line.id}:{sku}'.encode()).hexdigest(),
        warnings=['invoice_only_source'])


async def prepare_products(db, session, prefix, line_ids):
    """Caller holds the session lock; repeating a selection resumes its draft."""
    from inventory_hub.services import product_import
    archive_origin = getattr(session, 'archive_origin', None)
    if not archive_origin and session.status not in (*ACTIVE, ReceivingStatus.completed):
        raise CatalogError('receiving_not_available', 'Táto príjemka už nie je dostupná na prípravu produktov.', 409)
    selected = set(line_ids)
    lines = {line.id: line for line in session.lines}
    if not selected or not selected.issubset(lines):
        raise CatalogError('receiving_lines_missing', 'Vyberte položky z tejto príjemky.', 422)
    report, resolved = await inspect_products(db, session, prefix, supplier_cfg=getattr(session, 'supplier_cfg', None))
    items = {item['line_id']: item for item in report['items']}
    links = dict((session.session_data or {}).get('product_drafts') or {})
    draft_ids = {links[str(id)] for id in selected if str(id) in links}
    if draft_ids:
        if len(draft_ids) != 1 or any(str(id) not in links for id in selected):
            raise CatalogError('receiving_drafts_mixed', 'Časť výberu už má rozpracovanú prípravu. Otvorte ju samostatne a potom založte ostatné karty.', 409)
        draft_id = next(iter(draft_ids))
        draft = await db.get(ProductImportDraft, draft_id)
        if draft and draft.supplier == session.supplier.code and _same_origin(session, draft.document.get('receiving_origin')):
            return {'draft_id': draft.id, 'created': False, 'source_lookup': draft.document.get('source_lookup')}
        raise CatalogError('receiving_draft_missing', 'Uloženú prípravu sa nepodarilo načítať.', 409)
    invalid = [id for id in selected if not items[id]['can_prepare']]
    if invalid:
        raise CatalogError('receiving_product_not_ready', 'Vybrané položky sú už založené alebo majú nejasnú identifikáciu. Vyberte iba karty na založenie alebo doplnenie.', 409)
    groups = defaultdict(list)
    for line in session.lines:
        product, source, _ = resolved[line.id]
        if items[line.id]['status'] != 'ambiguous':
            groups[_preparation_key(line, product, source)].append(line)
    selected_keys = {_preparation_key(lines[id], *resolved[id][:2]) for id in selected}
    sources, receiving_rows = [], {}
    for key in sorted(selected_keys, key=str):
        family = sorted(groups[key], key=lambda line: line.id)
        representative = family[0]
        product, source, _ = resolved[representative.id]
        frozen = _invoice_source(session, representative, prefix, product, source)
        if not frozen.eans:
            frozen.eans = list(verified_barcodes([line.ean for line in family]))
        sources.append(frozen)
        receiving_rows[frozen.id] = {'line_ids': [line.id for line in family],
            'catalog_product_id': source.id if source else None, 'existing_product_id': product.id if product else None}
    cfg = supplier_config(session.supplier.code)
    active_shops = list((await db.scalars(select(Shop.code).where(Shop.is_active.is_(True),
        Shop.code.in_(['biketrek', 'xtrek'])).order_by(Shop.code))).all())
    preferred = cfg.get('default_shop') or 'biketrek'
    shop = preferred if preferred in active_shops else (active_shops[0] if active_shops else None)
    if not shop:
        raise CatalogError('shop_not_found', 'Pre prípravu produktov musí byť v Hube nastavený aspoň jeden e-shop.', 422)
    result = await product_import.create(db, DraftCreate(request_id=uuid4(), supplier=session.supplier.code,
        feed_key='receiving', product_ids=[source.id for source in sources], shop=shop,
        options=ShopImportOptions(currency=session.invoice_currency)), sources=sources,
        receiving_origin=document_origin(session), receiving_rows=receiving_rows)
    if not archive_origin:
        for row in receiving_rows.values():
            for id in row['line_ids']:
                links[str(id)] = result['id']
        session.session_data = {**(session.session_data or {}), 'product_drafts': links}
    await db.flush()
    return {'draft_id': result['id'], 'created': True, 'source_lookup': result.get('source_lookup')}


async def reconcile_products(db, session, prefix):
    """Caller holds session lock. Safe rows continue even if other rows conflict."""
    await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': IDENTITY_WRITE_LOCK})
    report, resolved = await inspect_products(db, session, prefix)
    if session.status in ACTIVE:
        for line in session.lines:
            product, source, resolution = resolved[line.id]
            if product is None:
                continue
            line.product_id, line.product = product.id, product
            line.match_method = resolution.matched_by or 'supplier_catalog'
            if source:
                line.matched_supplier_product_id = source.id
        await db.flush()
    return report


async def bind_imported_products(db, draft, document):
    """Register original invoice aliases, never take receipt/line write locks.

    The save transaction already owns IDENTITY_WRITE_LOCK. Receipt reconciliation
    is deliberately separate so finalization's session -> identity order remains
    unchanged. Prices, quantities, source EAN and fingerprints are never changed.
    """
    origin = document.get('receiving_origin') or {}
    if not origin:
        return
    if origin.get('kind') == 'invoice':
        from inventory_hub.services.invoice_products import load_for_draft
        session = await load_for_draft(db, origin['invoice_id'])
        invoice_lines = {line.id: line for line in session.lines} if session else {}
    else:
        session = await db.get(ReceivingSession, origin['session_id'])
        invoice_lines = {line.id: line for line in (await db.scalars(select(ReceivingLine).where(
            ReceivingLine.session_id == origin['session_id']))).all()}
    if (session is None or session.invoice_number != origin.get('invoice_no')
            or (origin.get('kind') == 'invoice' and not session.can_prepare)):
        raise CatalogError('receiving_origin_changed', 'Pôvodnú príjemku sa nepodarilo overiť.', 409)
    from inventory_hub.db_models import Supplier
    supplier = await db.get(Supplier, session.supplier_id)
    if supplier is None or supplier.code != draft.supplier or origin.get('supplier') != draft.supplier:
        raise CatalogError('receiving_origin_changed', 'Dodávateľ príjemky sa nezhoduje s prípravou.', 409)
    prefix = get_supplier_prefix(supplier_config(draft.supplier))
    receiving_rows = document.get('receiving_rows') or {}
    service = ProductIdentifierService(db)
    for row in document.get('rows', []):
        product_id = row.get('hub_product_id')
        context = receiving_rows.get(str(row['id']), receiving_rows.get(row['id'], {}))
        if not product_id:
            continue
        for line_id in context.get('line_ids', []):
            line = invoice_lines.get(line_id)
            if line is None:
                raise CatalogError('receiving_origin_changed', 'Položka pôvodnej príjemky už neexistuje.', 409)
            identity = _identity(session, line, prefix, expected=product_id)
            index = await load_identity_index(db, 0, [identity], local=True)
            resolution = index.resolve(identity)
            if resolution.status == 'conflict' or (line.product_id is not None and line.product_id != product_id):
                raise CatalogError('receiving_identity_conflict', 'Uložená karta sa nezhoduje s identifikáciou položky faktúry.', 409)
            sku = (line.supplier_sku or '').strip()
            if sku and not await db.scalar(select(ProductIdentifier.id).where(
                    ProductIdentifier.product_id == product_id, ProductIdentifier.identifier_type == IdentifierType.supplier_sku,
                    ProductIdentifier.supplier_id == supplier.id, ProductIdentifier.value == sku)):
                await service.add_identifier(product_id, sku, IdentifierType.supplier_sku, supplier_id=supplier.id)
