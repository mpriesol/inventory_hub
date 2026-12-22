"""One-off local dry run. CSV on stdout, JSON summary on stderr. No write mode."""
import asyncio
import csv
from contextlib import redirect_stdout
import json
import sys
from collections import Counter, defaultdict

from sqlalchemy import select, text

from inventory_hub.database import get_session_context
from inventory_hub.db_models import IdentifierType, Product, ProductIdentifier, Shop
from inventory_hub.db_models_ext import ShopProduct
from inventory_hub.product_consolidation_models import ProductCanonicalAlias
from inventory_hub.services import supplier_shop_coverage as shops
from inventory_hub.services.product_identity import IdentityIndex, VERIFIED_BARCODE_TYPES, barcode_keys
from inventory_hub.services.sku_policy import brand_key


class Audit:
    def __init__(self, cards, groups):
        self.cards = cards
        self.groups = groups
        self.sources = defaultdict(set)
        self.members = defaultdict(set)
        self.issues = defaultdict(set)
        self.brands = defaultdict(set)
        self.suppliers = defaultdict(set)
        self.observed = {}
        for pid, card in cards.items():
            if card.group_id is not None:
                group = groups[card.group_id]
                self.add(pid, 'hub', str(group.id), group.brand,
                         'inactive_group' if not group.is_active else None)

    def add(self, pid, source, parent, brand=None, issue=None):
        if pid not in self.cards:
            return
        if issue:
            self.issues[pid].add(issue)
        if not parent or not parent.strip():
            self.issues[pid].add('missing_parent')
            return
        key = source, parent
        self.sources[pid].add(key)
        self.members[key].add(pid)
        if brand:
            self.brands[pid].add(brand_key(brand))

    def plan(self):
        # Traverse overlaps only to quarantine conflicts. A proposal requires
        # one direct external parent covering every unassigned and anchor card.
        pending = set(self.sources) | set(self.issues)
        while pending:
            todo = [pending.pop()]
            ids, keys, reasons, brands = set(), set(), set(), set()
            while todo:
                pid = todo.pop()
                ids.add(pid)
                reasons.update(self.issues[pid])
                brands.update(self.brands[pid])
                if self.cards[pid].brand:
                    brands.add(brand_key(self.cards[pid].brand))
                for key in self.sources[pid] - keys:
                    keys.add(key)
                    more = self.members[key] & pending
                    pending.difference_update(more)
                    todo.extend(more)
            if len(brands) > 1:
                reasons.add('brand_conflict')
            for source, count in Counter(s for s, _ in keys).items():
                if count > 1:
                    reasons.add('multiple_groups' if source == 'hub' else 'split:' + source)
            anchors = {p for p in ids if self.cards[p].group_id}
            missing = ids - anchors
            direct = [k for k in keys if k[0] != 'hub' and missing <= self.members[k]
                      and (not anchors or len(self.members[k]) > len(missing))]
            if missing and not direct:
                reasons.add('no_direct_parent')
            target = ''
            if reasons:
                action = 'review' if reasons <= {'missing_parent', 'weak_identity', 'partial', 'no_direct_parent'} else 'conflict'
            elif anchors:
                action = 'attach'
                target = str(self.cards[next(iter(anchors))].group_id)
            else:
                action = 'create'
                target = json.dumps(min(direct), ensure_ascii=False)
            for pid in sorted(ids):
                yield pid, ('keep' if pid in anchors and not reasons else action), target, sorted(reasons)


async def collect(db):
    products = (await db.execute(select(Product.id, Product.sku, Product.item_type, Product.brand,
        Product.stock_unit, Product.is_active, Product.group_id).order_by(Product.id))).all()
    aliases = dict((await db.execute(select(ProductCanonicalAlias.retired_product_id,
        ProductCanonicalAlias.canonical_product_id))).all())
    groups = await db.execute(text('SELECT id,brand,is_active FROM product_groups'))
    audit = Audit({p.id: p for p in products if p.is_active and p.item_type == 'stock' and p.id not in aliases},
                  {g.id: g for g in groups})
    feeds = await db.execute(text("""
        SELECT s.code, f.id, f.mapping_config->>'catalog_parser' AS parser,
               f.last_run_at, r.status, r.items_fetched, r.items_error, count(sp.id) AS indexed
        FROM supplier_feeds f JOIN suppliers s ON s.id=f.supplier_id AND s.is_active
        LEFT JOIN supplier_feed_runs r ON r.id=f.last_run_id AND r.feed_id=f.id
        LEFT JOIN supplier_products sp ON sp.source_feed_id=f.id AND sp.last_seen_run_id=r.id
            AND sp.supplier_id=s.id
        WHERE f.is_active AND f.feed_type='products' AND f.code<>'stock'
        GROUP BY s.id,f.id,r.id
    """))
    partial = set()
    for feed in feeds:
        source = f'{feed.code}/{feed.id}'
        if feed.status != 'completed' or feed.items_error or feed.indexed != feed.items_fetched:
            partial.add(feed.id)
        audit.observed[source] = [feed.parser, str(feed.last_run_at), feed.status, feed.indexed, feed.items_fetched]
    offers = await db.execute(text("""
        SELECT l.product_id, s.code, f.id, sp.brand, sp.supplier_group_code AS parent, sp.supplier_sku,
               sp.attributes#>>'{catalog,variant_relationship}' AS relation,
               count(*) OVER (PARTITION BY sp.id) AS owners
        FROM product_supply_sources l JOIN supplier_products sp ON sp.id=l.supplier_product_id
        JOIN suppliers s ON s.id=sp.supplier_id AND s.is_active
        LEFT JOIN supplier_feeds f ON f.id=sp.source_feed_id AND f.supplier_id=s.id AND f.is_active
            AND f.feed_type='products' AND f.code<>'stock' AND f.last_run_at IS NOT NULL
            AND f.last_run_id=sp.last_seen_run_id AND EXISTS
            (SELECT FROM supplier_feed_runs r WHERE r.id=f.last_run_id AND r.feed_id=f.id AND r.status='completed')
        WHERE l.is_active AND sp.is_active AND NOT sp.is_discontinued
          AND NOT coalesce(sp.attributes#>'{catalog,warnings}' @> '["stock_feed_only"]',false)
    """))
    for row in offers:
        audit.suppliers[row.product_id].add(row.code)
        if row.id is None:
            continue
        source = f'{row.code}/{row.id}'
        if row.relation == 'explicit':
            audit.add(row.product_id, source, row.parent, row.brand,
                      'offer_conflict' if row.owners != 1 or row.parent == row.supplier_sku
                      else 'partial' if row.id in partial else None)

    ids = dict((await db.execute(select(Shop.code, Shop.id))).all())
    identifiers = (await db.execute(select(ProductIdentifier.product_id, ProductIdentifier.identifier_type,
        ProductIdentifier.value).where(ProductIdentifier.identifier_type.in_(
            (*VERIFIED_BARCODE_TYPES, IdentifierType.internal_sku))))).all()
    for source, reader in [('biketrek', shops._biketrek), ('xtrek_upgates', shops._xtrek_upgates), ('xtrek_atomer', None)]:
        sid = ids.get(source.split('_')[0], 0) if reader else 0
        try:
            snapshot = reader(sid, strict=True) if reader else await shops._xtrek(db)
        except (OSError, KeyError, TypeError, ValueError, AttributeError):
            snapshot = None
        audit.observed[source] = snapshot[:2] if snapshot else None
        mappings = (await db.execute(select(ShopProduct.id, ShopProduct.shop_id, ShopProduct.product_id,
            ShopProduct.external_code, ShopProduct.native_id.label('native_id'), ShopProduct.is_variant,
            ShopProduct.parent_code, ShopProduct.external_product_id, ShopProduct.shared_stock,
            ShopProduct.sale_to_stock_factor, ShopProduct.sale_barcodes).where(
                ShopProduct.shop_id == sid, ShopProduct.retired_at.is_(None)))).all() if sid else []
        index = IdentityIndex(sid, products, mappings, identifiers, canonical_aliases=aliases)
        verified = {m.id for m in mappings if m.native_id and m.external_product_id and not m.shared_stock}
        seen = set()
        for leaf, brand, _, conflict, _ in snapshot[2] if snapshot else ():
            if not (leaf.is_variant or leaf.parent_code):
                continue
            result = index.resolve(leaf)
            parent = leaf.external_product_id if reader else leaf.parent_code
            if result.mapping_id:
                seen.add(result.mapping_id)
            for pid in result.candidate_product_ids:
                issue = None
                if conflict or result.product_id != pid:
                    issue = 'identity_conflict'
                elif snapshot[0] == 'atomer_buyers':
                    issue = 'partial'
                elif result.mapping_id and result.mapping_id not in verified:
                    issue = 'weak_identity'
                elif not result.mapping_id and not (result.matched_by in ('shared_sku', 'internal_sku')
                        and barcode_keys(leaf.barcodes) & barcode_keys(index.product_barcodes.get(pid, ()))):
                    issue = 'weak_identity'
                audit.add(pid, source, parent, brand, issue)
        for mapping in mappings:
            if mapping.is_variant and mapping.id not in seen:
                audit.add(mapping.product_id, source, mapping.external_product_id, issue='partial')
        del index, snapshot
    return audit


def safe(value):
    return "'" + value if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')) else value


def report(audit):
    writer = csv.writer(sys.stdout)
    writer.writerow(['id', 'sku', 'brand', 'suppliers', 'group_id', 'action', 'target', 'reasons', 'parents'])
    counts = Counter(dict.fromkeys(('orphans', 'attach', 'create', 'keep', 'review', 'conflict'), 0))
    reasons, breakdown = Counter(), defaultdict(Counter)
    examples, new = [], set()
    for pid, action, target, issues in audit.plan():
        card = audit.cards[pid]
        suppliers = sorted(audit.suppliers[pid])
        counts[action] += 1
        reasons.update(issues)
        if card.group_id is None:
            counts['orphans'] += 1
        if action == 'create':
            new.add(target)
        if action in ('attach', 'create') and len(examples) < 10:
            examples.append([card.sku, action, target])
        for supplier in suppliers or ['?']:
            breakdown[supplier, card.brand or '?'][action] += 1
        writer.writerow(map(safe, [pid, card.sku, card.brand, json.dumps(suppliers), card.group_id,
            action, target, ','.join(issues), json.dumps(sorted(audit.sources[pid]), ensure_ascii=False)]))
    print(json.dumps(dict(cards=len(audit.cards), groups=len(audit.groups), new_groups=len(new),
        proposed=counts['attach'] + counts['create'], counts=counts, reasons=reasons,
        observations=audit.observed, examples=examples,
        breakdown=[[s, b, c] for (s, b), c in sorted(breakdown.items())]), ensure_ascii=False), file=sys.stderr)


async def main():
    with redirect_stdout(sys.stderr):
        audit = await read_snapshot()
    report(audit)


async def read_snapshot():
    async with get_session_context() as db:
        await db.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
        await db.execute(text("SET LOCAL statement_timeout = '90s'"))
        return await collect(db)


if __name__ == '__main__':
    asyncio.run(main())
