"""Read-only by default. Explicit, plan-bound repair and reversal for Lasting and xTrek."""
import argparse
import hashlib
from types import SimpleNamespace
import asyncio
import csv
from contextlib import redirect_stdout
import json
import sys
from collections import Counter, defaultdict

from sqlalchemy import select, text

from inventory_hub.adapters.lasting_catalog import confirmed_article
from inventory_hub.services.catalog_identity import parent_shop_code
from inventory_hub.services.product_identity import IDENTITY_WRITE_LOCK
from inventory_hub.database import get_session_context
from inventory_hub.db_models import IdentifierType, Product, ProductIdentifier, Shop
from inventory_hub.db_models_ext import ShopProduct
from inventory_hub.product_consolidation_models import ProductCanonicalAlias
from inventory_hub.services import supplier_shop_coverage as shops
from inventory_hub.services.product_identity import IdentityIndex, VERIFIED_BARCODE_TYPES, barcode_keys
from inventory_hub.services.sku_policy import brand_key


class Audit:
    def __init__(self, cards, groups, pos=None):
        # Optional simulation only. Never change the stored group or shop mappings.
        self.pos = pos
        self.pos_links = defaultdict(set)
        if pos and (pos[0] not in groups or groups[pos[0]].code != 'xTrek' or min(pos) <= 0):
            raise ValueError('unexpected_pos_group')
        self.cards = cards
        self.groups = groups
        self.sources = defaultdict(set)
        self.members = defaultdict(set)
        self.issues = defaultdict(set)
        self.local = defaultdict(list)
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
        if self.pos and (source, parent) in {('hub', str(self.pos[0])), ('biketrek', str(self.pos[1]))}:
            self.pos_links[pid].add(source)
            if issue:
                self.local[pid].append((source, 'pos', issue))
                if issue in ('identity_conflict', 'inactive_group'):
                    self.issues[pid].add(issue)
            return
        if issue:
            self.issues[pid].add(issue)
            self.local[pid].append((source, issue))
        if not parent or not parent.strip():
            self.issues[pid].add('missing_parent')
            self.local[pid].append((source, 'missing_parent'))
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
        for pid in sorted(set(self.pos_links) - pending):
            yield pid, 'pos_only', '', []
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
            anchors = {p for p in ids if self.cards[p].group_id and 'hub' not in self.pos_links.get(p, ())}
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


async def collect(db, pos=None, evidence=None):
    products = (await db.execute(select(Product.id, Product.sku, Product.item_type, Product.brand,
        Product.stock_unit, Product.is_active, Product.group_id).order_by(Product.id))).all()
    aliases = dict((await db.execute(select(ProductCanonicalAlias.retired_product_id,
        ProductCanonicalAlias.canonical_product_id))).all())
    groups = await db.execute(text('SELECT id,brand,is_active,code,name FROM product_groups'))
    audit = Audit({p.id: p for p in products if p.is_active and p.item_type == 'stock' and p.id not in aliases},
                  {g.id: g for g in groups}, pos)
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
        if evidence is not None and snapshot and source in ('xtrek_upgates', 'xtrek_atomer'):
            evidence.count_gtins(source, snapshot[2])
        for leaf, brand, _, conflict, _ in snapshot[2] if snapshot else ():
            if not (leaf.is_variant or leaf.parent_code):
                continue
            result = index.resolve(leaf)
            parent = leaf.external_product_id if reader else leaf.parent_code
            if evidence is not None:
                evidence.record(audit, source, leaf, parent, result, conflict, index, verified)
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
                elif evidence is not None and source == 'xtrek_atomer' and result.matched_by == 'validated_barcode':
                    # The complete xTrek preview requires a second, mapped shop with the same GTIN.
                    # Never relax the general audit or the separate Lasting workflow.
                    issue = None
                elif not result.mapping_id and not (result.matched_by in ('shared_sku', 'internal_sku')
                        and barcode_keys(leaf.barcodes) & barcode_keys(index.product_barcodes.get(pid, ()))):
                    issue = 'weak_identity'
                audit.add(pid, source, parent, brand, issue)
                if issue:
                    audit.local[pid].append((source, result.matched_by or result.status, result.reasons))
        for mapping in mappings:
            if mapping.is_variant and mapping.id not in seen:
                audit.add(mapping.product_id, source, mapping.external_product_id, issue='partial')
        del index, snapshot
    if pos and not any(tags == {'hub', 'biketrek'} for tags in audit.pos_links.values()):
        raise ValueError('no_matching_pos_cards')
    return audit


def safe(value):
    return "'" + value if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')) else value


def report(audit):
    writer = csv.writer(sys.stdout)
    writer.writerow(['id', 'sku', 'brand', 'suppliers', 'group_id', 'action', 'target', 'reasons', 'parents', 'direct_issues', 'pos_links'])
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
            action, target, ','.join(issues), json.dumps(sorted(audit.sources[pid]), ensure_ascii=False),
            json.dumps(audit.local.get(pid, [])), json.dumps(sorted(audit.pos_links.get(pid, ())))]))
    mixed = []
    for (source, parent), members in audit.members.items():
        labels = {brand_key(audit.cards[i].brand) for i in members if audit.cards[i].brand}
        if len(labels) > 1:
            mixed.append([source, parent, len(members), len(labels)])
    pos_counts = Counter('+'.join(sorted(tags)) for tags in audit.pos_links.values())
    print(json.dumps(dict(pos=audit.pos, pos_links=pos_counts, mixed_brands=sorted(mixed, key=lambda a: -a[2]), cards=len(audit.cards), groups=len(audit.groups), new_groups=len(new),
        proposed=counts['attach'] + counts['create'], counts=counts, reasons=reasons,
        observations=audit.observed, examples=examples,
        breakdown=[[s, b, c] for (s, b), c in sorted(breakdown.items())]), ensure_ascii=False), file=sys.stderr)


def group_context(audit):
    mixed, unused = [], []
    for gid, group in audit.groups.items():
        members = audit.members.get(('hub', str(gid)), set())
        labels = {brand_key(audit.cards[i].brand) for i in members if audit.cards[i].brand}
        if not members:
            unused.append([gid, group.code, group.name])
        elif len(labels) > 1:
            parents = Counter(key for i in members for key in audit.sources[i] if key[0] != 'hub')
            mixed.append(dict(id=gid, code=group.code, name=group.name, cards=len(members),
                              brands=len(labels), most_common=parents.most_common(3)))
    return dict(mixed=mixed, without_active_cards=unused)


class ShopEvidence:
    """Retain every source leaf, including those with no candidate in the Hub."""

    def __init__(self):
        self.rows = defaultdict(list)
        self.pos_warnings = Counter()
        self.gtins = {}
        self.rejections = Counter()

    def count_gtins(self, source, leaves):
        # Include standalone and unmatched entries, not only selected variants.
        self.gtins[source] = Counter(key for leaf, *_ in leaves for key in barcode_keys(leaf.barcodes))

    def record(self, audit, source, leaf, parent, resolution, conflict, index, verified):
        if source == 'biketrek':
            if parent == str(audit.pos[1]):
                self.pos_warnings[resolution.status, bool(conflict)] += 1
            return
        pid = resolution.product_id
        codes = barcode_keys(leaf.barcodes)
        local = barcode_keys(index.product_barcodes.get(pid, ()))
        reason = None
        if conflict or pid not in audit.cards:
            reason = 'blocked_or_unlinked'
        elif len(codes) != 1 or not codes <= local:
            reason = 'gtin_conflict_or_missing'
        elif self.gtins[source][next(iter(codes))] != 1:
            reason = 'duplicate_gtin'
        elif source == 'xtrek_atomer':
            if resolution.matched_by not in ('shared_sku', 'internal_sku', 'validated_barcode'):
                reason = 'atomer_identity'
        elif not leaf.is_variant or not leaf.external_id or not leaf.parent_code:
            reason = 'missing_native_id'
        elif resolution.mapping_id not in verified:
            reason = 'missing_verified_mapping'
        if reason:
            self.rejections[source, reason] += 1
        self.rows[source, parent].append((pid, leaf.code, leaf.external_id, leaf.parent_code, sorted(codes), reason))

    def preview(self, audit, parents, occupied):
        proposed, skipped = [], {}
        batches = defaultdict(list)
        for pid, action, target, _ in audit.plan():
            if action == 'create':
                batches[target].append(pid)
        for target, members in sorted(batches.items()):
            keys = audit.sources[members[0]]
            lookup = dict(keys)
            if (len(members) < 2 or any(audit.cards[i].group_id or audit.pos_links.get(i)
                    or not (audit.cards[i].brand or '').strip() or audit.sources[i] != keys for i in members)
                    or not {'xtrek_atomer', 'xtrek_upgates'} <= lookup.keys()):
                continue
            ug, atomer = lookup['xtrek_upgates'], lookup['xtrek_atomer']
            family = json.dumps([ug, atomer], ensure_ascii=False)
            ug_rows = self.rows['xtrek_upgates', ug]
            at_rows = self.rows['xtrek_atomer', atomer]
            code, name = parents.get(ug, ('', ''))
            problems = {r[-1] for r in ug_rows + at_rows if r[-1]}
            if any(Counter(r[0] for r in rows) != Counter(members) for rows in (ug_rows, at_rows)):
                problems.add('incomplete_or_duplicate')
            elif {r[0]: r[4] for r in ug_rows} != {r[0]: r[4] for r in at_rows}:
                problems.add('different_shop_gtins')
            if not code or not name or len(code) > 100 or len(name) > 500 or any(r[3] != code for r in ug_rows):
                problems.add('missing_or_invalid_parent')
            if code.casefold() in occupied or atomer.casefold() in occupied:
                problems.add('existing_code')
            if problems:
                skipped[family] = sorted(problems)
                continue
            proposed.append(dict(family=family, code=code, name=name, brand=audit.cards[members[0]].brand,
                                 parents=sorted(keys), cards=[[i, audit.cards[i].sku] for i in sorted(members)],
                                 upgates=sorted(ug_rows), atomer=sorted(at_rows)))
        counts = Counter(g['code'].casefold() for g in proposed)
        for g in proposed:
            if counts[g['code'].casefold()] != 1:
                skipped[g['family']] = ['duplicate_code']
        return [g for g in proposed if g['family'] not in skipped], skipped


async def xtrek_preview(db, audit, evidence):
    from datetime import datetime, timezone
    from inventory_hub.routers import upgates_sync as pull

    if not all(audit.observed.get(s) for s in ('biketrek', 'xtrek_atomer', 'xtrek_upgates')):
        raise ValueError('missing_snapshot')
    if audit.observed['xtrek_atomer'][0] not in ('atomer_admin', 'atomer_combined'):
        raise ValueError('partial_atomer')
    # The identity reader returns variant titles. Only use the actual parent title from the same cache.
    cache = pull._cache_load('xtrek')
    observed = datetime.fromisoformat(cache['pulled_at'])
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    if observed.isoformat() != audit.observed['xtrek_upgates'][1]:
        raise ValueError('snapshot_changed')
    parents = {}
    for p in cache['products']:
        if p.get('variants'):
            titles = {str(d.get('title') or d.get('name') or '').strip()
                      for d in p.get('descriptions') or [] if d.get('language') == 'sk'}
            parents[pull._remote_id(p.get('product_id'))] = (
                str(p.get('code') or '').strip(), titles.pop() if len(titles) == 1 else '')
    del cache
    occupied = {r[0].casefold() for r in await db.execute(text("""
        SELECT code FROM product_groups UNION ALL SELECT sku FROM products
        UNION ALL SELECT external_code FROM shop_products WHERE external_code IS NOT NULL
    """))}
    return evidence.preview(audit, parents, occupied)


def xtrek_plan(groups):
    return dict(source='xtrek_gtin_v1', groups=groups)


def report_xtrek(audit, evidence, approved, skipped):
    writer = csv.writer(sys.stdout)
    writer.writerow(['parents_ug_atomer', 'code', 'name', 'brand', 'cards', 'skus', 'skip', 'gtin_matches'])
    different = 0
    for g in approved:
        ug = {row[0]: row for row in g['upgates']}
        at = {row[0]: row for row in g['atomer']}
        matches = [[pid, sku, at[pid][1], ug[pid][1], ug[pid][4][0]] for pid, sku in g['cards']]
        different += sum(len({sku, legacy, current}) > 1 for _, sku, legacy, current, _ in matches)
        writer.writerow(map(safe, [g['family'], g['code'], g['name'], g['brand'], len(g['cards']),
                                   json.dumps([sku for _, sku in g['cards']]), '', json.dumps(matches)]))
    for family, reasons in skipped.items():
        writer.writerow([family, '', '', '', '', '', ','.join(reasons), ''])
    print(json.dumps(dict(digest=digest(xtrek_plan(approved)), different_codes=different,
                          rejected_leaves=[[s, reason, n] for (s, reason), n in sorted(evidence.rejections.items())],
                          groups=len(approved), cards=sum(len(g['cards']) for g in approved),
                          skipped=len(skipped), reasons=Counter(r for items in skipped.values() for r in items),
                          pos_status=[[s, flag, n] for (s, flag), n in sorted(evidence.pos_warnings.items())],
                          observations=audit.observed)), file=sys.stderr)


async def pilot(db, audit):
    """Only complete, ungrouped Lasting families with independent XML and card proof."""
    sources = [s for s, obs in audit.observed.items() if s.startswith('lasting/') and obs[0] == 'lasting']
    source = sources[0] if len(sources) == 1 else None
    if not source or not all(audit.observed.get(s) for s in ('biketrek', 'xtrek_upgates', 'xtrek_atomer')):
        raise ValueError('missing_snapshot')
    if audit.observed['xtrek_atomer'][0] == 'atomer_buyers':
        raise ValueError('partial_atomer')
    _, _, status, indexed, fetched = audit.observed[source]
    if status != 'completed' or not indexed or indexed != fetched:
        raise ValueError('incomplete_feed')
    candidates = {pid for pid, action, _, _ in audit.plan() if action == 'create'}
    occupied = {r[0].casefold() for r in await db.execute(text("""
        SELECT code FROM product_groups UNION ALL SELECT sku FROM products
        UNION ALL SELECT parent_code FROM shop_products WHERE parent_code IS NOT NULL
        UNION ALL SELECT external_code FROM shop_products WHERE external_code IS NOT NULL
    """))}
    rows = await db.execute(text("""
        SELECT sp.id, sp.supplier_group_code AS family, sp.supplier_sku, sp.last_seen_run_id AS run,
            sp.attributes->'catalog' AS catalog, raw.raw_data, l.product_id AS pid,
            sp.is_active AND NOT sp.is_discontinued AND sp.last_seen_run_id=f.last_run_id AS current_offer,
            EXISTS (SELECT FROM shop_products m WHERE m.product_id=l.product_id AND m.retired_at IS NULL) AS mapped,
            EXISTS (SELECT FROM product_supply_sources other WHERE other.product_id=l.product_id
                AND other.is_active AND other.id<>l.id) AS other_link,
            ARRAY(SELECT value FROM product_identifiers i WHERE i.product_id=l.product_id
                AND identifier_type IN ('ean','upc')) AS gtins
        FROM supplier_products sp JOIN supplier_feeds f ON f.id=sp.source_feed_id AND f.supplier_id=sp.supplier_id
        LEFT JOIN product_supply_sources l ON l.supplier_product_id=sp.id AND l.is_active
        LEFT JOIN supplier_feed_items_raw raw ON raw.feed_id=f.id AND raw.run_id=f.last_run_id
            AND raw.supplier_product_id=sp.id AND raw.item_hash=sp.attributes#>>'{catalog,source_hash}'
            AND raw.processed AND raw.processing_error IS NULL
        WHERE f.id=:feed AND f.code='products' AND sp.supplier_group_code IS NOT NULL
        ORDER BY sp.supplier_group_code, sp.id
    """), {'feed': int(source.split('/')[1])})
    families = defaultdict(list)
    for row in rows:
        families[row.family].append(row)
    proposed, skipped = [], {}
    for family, offers in families.items():
        key = source, family
        members = audit.members.get(key, set())
        if not members & candidates:
            if any(audit.cards[i].group_id is None for i in members):
                skipped[family] = 'audit_review_or_conflict'
            continue
        if (len(offers) < 2 or len(offers) != len(members) or {r.pid for r in offers} != members
                or not members <= candidates or any(audit.sources[i] != {key} for i in members)):
            skipped[family] = 'incomplete_or_shared'
            continue
        names, codes, leaves = set(), set(), []
        for r in offers:
            card, data = audit.cards[r.pid], r.catalog or {}
            if (not r.current_offer or r.mapped or r.other_link or card.brand != 'Lasting'
                    or data.get('run_id') != r.run or data.get('group_code') != family
                    or data.get('code') != r.supplier_sku or not confirmed_article(data, r.raw_data)
                    or card.sku != 'LA-' + r.supplier_sku or not barcode_keys(r.gtins)
                    or barcode_keys(r.gtins) != barcode_keys(data['eans'])
                    or not data.get('shop_code', '').endswith(r.supplier_sku)
                    or data.get('canonical_parent_code')):
                skipped[family] = 'unverified_leaf'
                break
            names.add(data.get('group_name'))
            codes.add(parent_shop_code(SimpleNamespace(**data)))
            leaves.append([r.pid, card.sku, r.id, data['source_hash'], r.run])
        else:
            code, name = next(iter(codes)), next(iter(names))
            if (len(names) != 1 or len(codes) != 1 or not name or len(name) > 500 or len(code) > 100
                    or code.casefold() in occupied or family.casefold() in occupied):
                skipped[family] = 'parent_collision_or_invalid'
                continue
            proposed.append(dict(family=family, code=code, name=name, leaves=leaves))
    counts = Counter(g['code'].casefold() for g in proposed)
    for g in proposed:
        if counts[g['code'].casefold()] != 1:
            skipped[g['family']] = 'duplicate_code'
    return dict(source=source, groups=[g for g in proposed if g['family'] not in skipped]), skipped


def digest(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()


def repair_rows(plan):
    # Keep both original preview formats intact for digest checks and historical reversals.
    if plan['source'] == 'xtrek_gtin_v1':
        return [dict(code=g['code'], name=g['name'], brand=g['brand'], cards=g['cards']) for g in plan['groups']]
    return [dict(code=g['code'], name=g['name'], brand='Lasting',
                 cards=[[pid, sku] for pid, sku, *_ in g['leaves']]) for g in plan['groups']]


async def save(db, plan, confirmation):
    rows = repair_rows(plan)
    if not rows or digest(plan) != confirmation:
        raise ValueError('empty_or_changed_plan')
    groups = await db.execute(text("""
        INSERT INTO product_groups(code,name,brand)
        SELECT code,name,brand FROM jsonb_to_recordset(CAST(:groups AS jsonb)) AS g(code text,name text,brand text)
        RETURNING code,id
    """), {'groups': json.dumps(rows)})
    ids = dict(groups.all())
    changes = [[pid, ids[g['code']], sku] for g in rows for pid, sku in g['cards']]
    result = await db.execute(text("""
        UPDATE products p SET group_id=(c->>1)::bigint FROM jsonb_array_elements(CAST(:items AS jsonb)) c
        WHERE p.id=(c->>0)::bigint AND p.group_id IS NULL AND p.sku=c->>2 AND p.is_active AND p.item_type='stock'
        RETURNING p.id
    """), {'items': json.dumps(changes)})
    if len(result.all()) != len(changes):
        raise ValueError('cards_changed')
    return await db.scalar(text("""
        INSERT INTO sync_log(sync_type,direction,status,items_total,items_success,finished_at,metadata)
        VALUES ('variant_parent_repair','internal','completed',:n,:n,now(),CAST(:data AS jsonb)) RETURNING id
    """), {'n': len(changes), 'data': json.dumps(dict(plan=plan, ids=ids, digest=confirmation))})


async def undo(db, run, confirmation, *, xtrek=False):
    record = (await db.execute(text("""
        SELECT metadata,finished_at FROM sync_log WHERE id=:run AND sync_type='variant_parent_repair'
        AND status='completed' FOR UPDATE
    """), {'run': run})).one()
    data = record.metadata
    if (data['plan']['source'] == 'xtrek_gtin_v1') != xtrek:
        raise ValueError('wrong_repair_type')
    if data['digest'] != confirmation or digest(data['plan']) != confirmation:
        raise ValueError('confirmation_mismatch')
    gids = list(data['ids'].values())
    expected = {(pid, data['ids'][g['code']], sku) for g in repair_rows(data['plan']) for pid, sku in g['cards']}
    args = {'ids': gids, 'stamp': record.finished_at}
    groups = await db.execute(text("""
        SELECT code,id FROM product_groups WHERE id=ANY(CAST(:ids AS bigint[]))
        AND updated_at=:stamp FOR UPDATE
    """), args)
    if dict(groups.all()) != data['ids']:
        raise ValueError('groups_changed')
    rows = await db.execute(text("""
        SELECT id,group_id,sku,updated_at FROM products WHERE group_id=ANY(CAST(:ids AS bigint[])) FOR UPDATE
    """), args)
    if {(pid, gid, sku) if stamp == record.finished_at else None for pid, gid, sku, stamp in rows} != expected:
        raise ValueError('members_changed')
    await db.execute(text('UPDATE products SET group_id=NULL WHERE group_id=ANY(CAST(:ids AS bigint[]))'), args)
    await db.execute(text('DELETE FROM product_groups WHERE id=ANY(CAST(:ids AS bigint[]))'), args)
    await db.execute(text("""UPDATE sync_log SET status='reverted',
        metadata=metadata || jsonb_build_object('reverted_at',now()) WHERE id=:run"""), {'run': run})


async def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--pos-preview', type=int, nargs=2, metavar=('HUB_GROUP', 'BIKETREK_PARENT'))
    mode.add_argument('--xtrek-preview', type=int, nargs=2, metavar=('HUB_GROUP', 'BIKETREK_PARENT'))
    mode.add_argument('--apply-xtrek', nargs=3, metavar=('HUB_GROUP', 'BIKETREK_PARENT', 'SHA256'))
    mode.add_argument('--undo-xtrek', nargs=2, metavar=('LOG_ID', 'SHA256'))
    mode.add_argument('--lasting', action='store_true')
    mode.add_argument('--apply-lasting', metavar='SHA256')
    mode.add_argument('--undo-lasting', nargs=2, metavar=('LOG_ID', 'SHA256'))
    args = parser.parse_args()
    reverse = args.undo_lasting or args.undo_xtrek
    xtrek_pos = args.xtrek_preview
    if args.apply_xtrek:
        xtrek_pos = [int(value) for value in args.apply_xtrek[:2]]
    writing = args.apply_lasting or args.apply_xtrek or reverse
    with redirect_stdout(sys.stderr):
        async with get_session_context() as db:
            if writing:
                await db.execute(text('SET TRANSACTION ISOLATION LEVEL SERIALIZABLE'))
                if not await db.scalar(text('SELECT pg_try_advisory_xact_lock(:k)'), {'k': IDENTITY_WRITE_LOCK}):
                    raise ValueError('identity_busy')
            else:
                await db.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
            await db.execute(text("SET LOCAL statement_timeout = '90s'"))
            await db.execute(text("SET LOCAL lock_timeout = '3s'"))
            if reverse:
                await db.execute(text('LOCK TABLE products, product_groups IN SHARE ROW EXCLUSIVE MODE NOWAIT'))
                await undo(db, int(reverse[0]), reverse[1], xtrek=bool(args.undo_xtrek))
                result = dict(reverted=reverse[0])
            else:
                evidence = ShopEvidence() if xtrek_pos else None
                audit = await collect(db, args.pos_preview or xtrek_pos, evidence)
                if evidence is not None:
                    approved, skipped = await xtrek_preview(db, audit, evidence)
                    if args.apply_xtrek:
                        plan = xtrek_plan(approved)
                        log_id = await save(db, plan, args.apply_xtrek[2])
                        result = dict(log_id=log_id, digest=digest(plan), groups=len(approved),
                                      cards=sum(len(g['cards']) for g in approved), skipped=len(skipped))
                if args.lasting or args.apply_lasting:
                    plan, skipped = await pilot(db, audit)
                    result = dict(context=group_context(audit), digest=digest(plan), groups=len(plan['groups']), skipped=Counter(skipped.values()),
                                  cards=sum(len(g['leaves']) for g in plan['groups']), observations=audit.observed)
                    if args.apply_lasting:
                        result['log_id'] = await save(db, plan, args.apply_lasting)
    if writing:
        print(json.dumps(result))
    elif args.xtrek_preview:
        report_xtrek(audit, evidence, approved, skipped)
    elif args.lasting:
        writer = csv.writer(sys.stdout)
        writer.writerow(['family', 'code', 'name', 'cards', 'skus', 'skip'])
        for g in plan['groups']:
            writer.writerow(map(safe, [g['family'], g['code'], g['name'], len(g['leaves']),
                                       json.dumps([leaf[1] for leaf in g['leaves']]), '']))
        for family, reason in skipped.items():
            writer.writerow([safe(family), '', '', '', '', reason])
        print(json.dumps(result), file=sys.stderr)
    else:
        report(audit)


if __name__ == '__main__':
    asyncio.run(main())
