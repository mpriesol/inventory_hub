export interface CountLine {
  key: string; product_id: number | null; sku: string | null; ean: string | null;
  name: string | null; brand: string | null; category: string | null; unit: string;
  size_label: string | null; colour: string | null; note: string | null;
  expected: string | null; counted: string | null; version: number; movement_changed: boolean;
}
export interface CountHeader { id: string; warehouse_id: number; warehouse: string; started_at: string; closed_at: string | null; revision: number }
export interface CountSession extends CountHeader { lines: CountLine[] }
export const metricKeys = ['scanned', 'expected', 'missing', 'extraKnown', 'extraUnknown', 'unconfirmed'] as const;
export type Metric = typeof metricKeys[number];
export type Bucket = { items: number; units: Record<string, number> };
export function status(row: CountLine) {
  if (row.counted === null) return 'unseen';
  if (!row.product_id) return 'unknown';
  if (row.expected === null) return 'unconfirmed';
  if (Number(row.counted) < Number(row.expected)) return 'short';
  if (Number(row.counted) > Number(row.expected)) return 'extra';
  return 'match';
}
export function summarize(rows: CountLine[]) {
  const sums = Object.fromEntries(metricKeys.map(key => [key, { items: 0, units: {} }])) as Record<Metric, Bucket>;
  function add(key: Metric, unit: string, value: number) {
    sums[key].items++;
    sums[key].units[unit] = Math.round(((sums[key].units[unit] || 0) + value) * 1000) / 1000;
  }
  for (const row of rows) {
    const actual = Number(row.counted), expected = Number(row.expected);
    if (row.counted !== null) add('scanned', row.unit, actual);
    if (expected > 0) add('expected', row.unit, expected);
    if (expected > actual) add('missing', row.unit, expected - actual);
    if (row.product_id && row.expected === null) {
      if (actual > 0) add('unconfirmed', row.unit, actual);
    } else if (actual > expected) add(row.product_id ? 'extraKnown' : 'extraUnknown', row.unit, actual - expected);
  }
  return sums;
}
