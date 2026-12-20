export interface CountSection {
  id:string; name:string; closed_at:string|null; closed_by:string|null; created_at:string; created_by:string;
  totals:Record<string,string>;
}
export type FindKind = 'unknown'|'ambiguous'|'no_code';
export interface CountLine {
  section_counts?:Record<string,string>; unassigned?:string;
  find_no?:number|null; find_kind?:FindKind|null; mpn?:string|null;
  key: string; product_id: number | null; sku: string | null; ean: string | null;
  name: string | null; brand: string | null; category: string | null; unit: string;
  size_label: string | null; colour: string | null; note: string | null;
  expected: string | null; counted: string | null; version: number; movement_changed: boolean;
  family_key: string | null; family_name: string | null; expected_reference: string | null; family_code: string | null; search_codes: string[];
}
export type Scope = {report_only?: true} & ({kind: 'full'} | {kind: 'items'; product_ids: number[]} | {kind: 'category'; category: string});
export interface CountHeader {
  id: string; warehouse_id: number; warehouse: string; warehouse_code:string; started_at: string; closed_at: string | null;
  report_saved_at:string|null; report_saved_by:string|null; accepted_at:string|null;
  revision: number; scope: Scope; practice?:boolean;
}
export interface PendingFind {
  scan_id:string; key:string; actor:string; ean:string|null;
  find_no?:number|null; find_kind?:FindKind|null; section_id?:string|null; unit?:string; can_change_unit?:boolean;
}
export interface CountSession extends CountHeader { sections?:CountSection[]; lines: CountLine[]; last_scan_key: string | null; pending_finds:PendingFind[] }
export const metricKeys = ['scanned', 'expected', 'missing', 'extraKnown', 'extraUnknown', 'unconfirmed'] as const;
export type Metric = typeof metricKeys[number];
export type Bucket = { products: number; variants: number; children: number; units: Record<string, number> };

export function status(row: CountLine) {
  if (row.counted === null) return 'unseen';
  if (!row.product_id) return 'unknown';
  if (row.expected === null) return 'unconfirmed';
  if (Number(row.counted) < Number(row.expected)) return 'short';
  if (Number(row.counted) > Number(row.expected)) return 'extra';
  return 'match';
}

function fold(value: string) {
  return value.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
}
export function lookupTokens(value: string) {
  return fold(value).trim().split(/\s+/).filter(Boolean);
}
export function matchesLookup(row: CountLine, tokens: string[]) {
  if (!tokens.length) return true;
  const haystack = fold([row.name, row.family_name, row.family_code, row.sku, row.ean, ...row.search_codes, row.size_label, row.colour, row.mpn, row.note,
    row.find_no && "#"+row.find_no].filter(Boolean).join(' '));
  return tokens.every(word => haystack.includes(word));
}

// Inventory metrics retain their family, stock card and physical unit totals.
// The expanded report partitions those cards, excluding unidentified finds.
export function stockColumn(label: string, total: number, children: number) {
  return { label, total, split: { total: { parents: total - children, variants: children } } };
}

function isChild(row: CountLine) {
  return row.family_key?.startsWith('g:') === true;
}

export function identifiedCards(rows: CountLine[], label: string) {
  let total = 0, children = 0;
  for (const row of rows) {
    if (row.product_id == null) continue;
    total++;
    if (isChild(row)) children++;
  }
  return stockColumn(label, total, children);
}

export function summarize(rows: CountLine[]) {
  const sums = {} as Record<Metric, Bucket>;
  const families = {} as Record<Metric, Set<string>>;
  for (const key of metricKeys) {
    sums[key] = {products: 0, variants: 0, children: 0, units: {}};
    families[key] = new Set();
  }
  function add(key: Metric, row: CountLine, value: number) {
    const bucket = sums[key];
    // One inventory line per physical card. Unidentified finds contribute quantity only.
    if (row.product_id !== null) {
      families[key].add(row.family_key ?? 'p:' + row.product_id);
      bucket.products = families[key].size;
      bucket.variants++;
      if (isChild(row)) bucket.children++;
    }
    bucket.units[row.unit] = Math.round(((bucket.units[row.unit] || 0) + value) * 1000) / 1000;
  }
  for (const row of rows) {
    const actual = Number(row.counted), expected = Number(row.expected);
    if (row.counted !== null) add('scanned', row, actual);
    if (row.product_id && expected > 0) add('expected', row, expected);
    if (expected > actual) add('missing', row, expected - actual);
    if (row.product_id && row.expected === null) {
      if (actual > 0) add('unconfirmed', row, actual);
    } else if (actual > expected) add(row.product_id ? 'extraKnown' : 'extraUnknown', row, actual - expected);
  }
  return sums;
}

export type FamilyStatus = 'familyMatch' | 'familyDifference' | 'familyPending' | 'familyUnverified';
export interface CountFamily {key: string; name: string; code: string | null; rows: CountLine[]; state: FamilyStatus}

export function familiesOf(rows: CountLine[], closed: boolean, locale: string) {
  const families = new Map<string, CountFamily>();
  for (const row of rows) {
    const key = row.family_key ?? row.key;
    let group = families.get(key);
    if (!group) {
      group = {key, name:row.family_name || row.name || row.ean || row.sku || '—', code:row.family_code, rows:[], state:'familyMatch'};
      families.set(key, group);
    }
    group.rows.push(row);
    const state = status(row);
    if (state === 'short' || state === 'extra' || (closed && state === 'unseen' && Number(row.expected)>0)) group.state='familyDifference';
    else if (group.state !== 'familyDifference') {
      if (row.expected === null || row.product_id === null) group.state='familyUnverified';
      else if (group.state === 'familyMatch' && row.counted === null) group.state=closed?'familyUnverified':'familyPending';
    }
  }
  const byName = new Intl.Collator(locale, {numeric:true,sensitivity:'base'}).compare;
  for (const family of families.values()) family.rows.sort((a,b) => byName(a.name || '', b.name || '') || byName(a.sku || a.key,b.sku || b.key));
  return [...families.values()].sort((a,b) => byName(a.name,b.name) || byName(a.key,b.key));
}
export function outcome(row: CountLine) {
  if (row.product_id === null) {
    if (row.expected === null) return Number(row.counted)>0 ? 'extraUnknown' : 'notChecked';
    return Number(row.expected)>Number(row.counted) ? 'missingNoCard' : Number(row.expected)<Number(row.counted) ? 'extraUnknown' : 'match';
  }
  if (row.expected === null) return 'unconfirmed';
  if (row.counted === null && Number(row.expected) === 0) return 'notChecked';
  const difference = Number(row.counted) - Number(row.expected);
  return difference < 0 ? 'missing' : difference > 0 ? 'extraKnown' : 'match';
}

export function familyQuantity(rows: CountLine[], field: 'counted'|'expected', locale: string, unitName: (unit:string)=>string) {
  const sums = new Map<string,number>();
  for (const row of rows) {
    if (row[field] === null) continue;
    sums.set(row.unit, (sums.get(row.unit) || 0) + Math.round(Number(row[field])*1000));
  }
  const values = [...sums].map(([unit,amount]) => (amount/1000).toLocaleString(locale)+' '+unitName(unit));
  if (field==='expected' && rows.some(r=>r.expected===null)) values.push('?');
  return values.join(' + ') || '—';
}
