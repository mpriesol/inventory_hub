export interface CountLine {
  key: string; product_id: number | null; sku: string | null; ean: string | null;
  name: string | null; brand: string | null; category: string | null; unit: string;
  size_label: string | null; colour: string | null; note: string | null;
  expected: string | null; counted: string | null; version: number; movement_changed: boolean;
  family_key: string | null; search_codes: string[];
}
export type Scope = {kind: 'full'} | {kind: 'items'; product_ids: number[]} | {kind: 'category'; category: string};
export interface CountHeader {
  id: string; warehouse_id: number; warehouse: string; started_at: string; closed_at: string | null;
  revision: number; scope: Scope;
}
export interface CountSession extends CountHeader { lines: CountLine[]; last_scan_key: string | null }
export const metricKeys = ['scanned', 'expected', 'missing', 'extraKnown', 'extraUnknown', 'unconfirmed'] as const;
export type Metric = typeof metricKeys[number];
export type Bucket = { products: number; variants: number; units: Record<string, number> };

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
  const haystack = fold([row.name, row.sku, row.ean, ...row.search_codes, row.size_label, row.colour].filter(Boolean).join(' '));
  return tokens.every(word => haystack.includes(word));
}

export function summarize(rows: CountLine[]) {
  const sums = {} as Record<Metric, Bucket>;
  const families = {} as Record<Metric, Set<string>>;
  for (const key of metricKeys) {
    sums[key] = {products: 0, variants: 0, units: {}};
    families[key] = new Set();
  }
  function add(key: Metric, row: CountLine, value: number) {
    const bucket = sums[key];
    // One inventory line per physical card. Unidentified finds contribute quantity only.
    if (row.product_id !== null) {
      families[key].add(row.family_key ?? 'p:' + row.product_id);
      bucket.products = families[key].size;
      bucket.variants++;
    }
    bucket.units[row.unit] = Math.round(((bucket.units[row.unit] || 0) + value) * 1000) / 1000;
  }
  for (const row of rows) {
    const actual = Number(row.counted), expected = Number(row.expected);
    if (row.counted !== null) add('scanned', row, actual);
    if (expected > 0) add('expected', row, expected);
    if (expected > actual) add('missing', row, expected - actual);
    if (row.product_id && row.expected === null) {
      if (actual > 0) add('unconfirmed', row, actual);
    } else if (actual > expected) add(row.product_id ? 'extraKnown' : 'extraUnknown', row, actual - expected);
  }
  return sums;
}
