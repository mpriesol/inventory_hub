import { accessRevision, hubRequest } from './access';
import { getEditorProduct } from './productEditor';
import type { ProductLinkRemote } from './productLinks';

const base = '/api/shared-stock-sales';
type Target = {
  code: string; parent_code: string; is_variant: true; native_product_id: number;
  native_variant_id: number; sale_to_stock_factor: 1;
};
export interface Pair {
  id: number; ean: string; sales: [Target, Target]; evidence: string;
}
interface Mapping {
  external_code: string; parent_code: string; external_product_id: string; external_variant_id: string;
  is_variant: boolean; sale_to_stock_factor: string; shared_stock: boolean; is_listed: boolean;
}
interface Review {
  id: string; status: string; shop_code: string; preview_hash: string; expires_at: string;
  product: { id: number; sku: string; name: string };
  existing_mappings: Mapping[];
  sales: { sale: Target; remote: ProductLinkRemote }[];
  identity_evidence: string;
  result: null | { product_id: number; stock_changed: boolean; remote_writes: number; mappings: Mapping[] };
}
interface Outcome {
  id: string; outcome: 'prepared' | 'completed' | 'replayed' | 'failed' | 'not_attempted' | 'outcome_unknown';
  data?: Review; error?: { code: string; known_unapplied?: boolean };
}
export interface PairBatch { status: 'completed' | 'stopped'; items: Outcome[] }

function positive(text: string) {
  if (!/^[1-9]\d*$/.test(text) || !Number.isSafeInteger(Number(text))) throw Error('id');
  return Number(text);
}

// Only two variants of one whole item, never a replacement or a package conversion.
export function parsePairs(text: string): Pair[] {
  const lines = text.trim().split(/\r?\n/);
  if (!text.trim() || lines.length > 50) throw Error('limit');
  const ids = new Set<number>(), codes = new Set<string>(), variants = new Set<number>();
  function target(row: string[], n: number): Target {
    const [code, parent, product, variant] = row.slice(n, n + 4);
    if (codes.has(code.toLowerCase()) || variants.has(positive(variant))) throw Error('duplicate');
    codes.add(code.toLowerCase()); variants.add(positive(variant));
    return { code, parent_code: parent, native_product_id: positive(product), native_variant_id: positive(variant),
      is_variant: true, sale_to_stock_factor: 1 };
  }
  return lines.map(line => {
    const cols = line.split('\t').map(s => s.trim());
    if (cols.length !== 11 || cols.some(s => !s) || cols[10].length < 10 || cols[10].length > 2000 ||
        !/^(?:\d{8}|\d{12,13})$/.test(cols[1])) throw Error('fields');
    const id = positive(cols[0]);
    if (ids.has(id)) throw Error('duplicate');
    ids.add(id);
    return { id, ean: cols[1], sales: [target(cols, 2), target(cols, 6)], evidence: cols[10] };
  });
}
function sameMapping(m: Mapping, target: Target) {
  return m.is_variant && m.is_listed && m.external_code === target.code && m.parent_code === target.parent_code &&
    String(m.external_product_id) === String(target.native_product_id) &&
    String(m.external_variant_id) === String(target.native_variant_id) && Number(m.sale_to_stock_factor) === 1;
}
export function ready(row: Pair, data: Review) {
  return data?.status === 'prepared' && data.shop_code === 'biketrek' && data.product.id === row.id &&
    data.product.sku === row.sales[0].code && data.identity_evidence === row.evidence &&
    data.existing_mappings.length === 1 && sameMapping(data.existing_mappings[0], row.sales[0]) &&
    data.sales.length === 2 && row.sales.every(want => data.sales.some(({ sale, remote }) =>
      sale.sale_to_stock_factor === 1 && remote.is_variant && remote.code === want.code &&
      remote.parent_code === want.parent_code && remote.parent_id === String(want.native_product_id) &&
      remote.external_id === String(want.native_variant_id) && remote.eans.length === 1 && remote.eans[0] === row.ean &&
      !remote.invalid_barcodes?.length && remote.attributes.length > 0));
}

export function settled(data?: Review) {
  const result = data?.result;
  return !!result && data.status === 'completed' && data.shop_code === 'biketrek' &&
    result.product_id === data.product.id && result.remote_writes === 0 && result.stock_changed === false &&
    result.mappings.length === 2 && data.sales.length === 2 && data.sales.every(({ sale }) =>
      result.mappings.some(m => m.shared_stock && sameMapping(m, sale)));
}

export async function previewPairs(rows: Pair[]) {
  const revision = accessRevision();
  for (const row of rows) {
    if (accessRevision() !== revision) throw Error('session');
    const card = await getEditorProduct(row.id, '');
    if (card.id !== row.id || !card.is_active || card.retired || card.item_type !== 'stock' ||
        card.stock_unit !== 'pcs' || card.sku !== row.sales[0].code || !card.eans.includes(row.ean) ||
        (card.variant?.eans && !card.variant.eans.includes(row.ean)))
      throw Object.assign(Error('card'), { code: 'card', productId: row.id });
  }
  if (accessRevision() !== revision) throw Error('session');
  const items = rows.map(row => ({ request_id: crypto.randomUUID(), shop_code: 'biketrek', product_id: row.id,
    sales: row.sales, identity_evidence: row.evidence, same_physical_item_confirmed: true, base_piece_unit_confirmed: true }));
  const batch = await hubRequest<PairBatch>(base + '/batch/preview', { items });
  if (batch.items.length !== items.length || batch.items.some((x, i) => x.id !== items[i].request_id ||
      (x.data && x.data.id !== x.id))) throw Error('scope');
  return batch;
}

export function applyPairs(batch: PairBatch, rows: Pair[]) {
  if (batch.status !== 'completed' || !rows.length || batch.items.length !== rows.length) throw Error('batch');
  const items = batch.items.map(({ id, data }, i) => {
    if (!data || id !== data.id || !ready(rows[i], data))
      throw Error('scope');
    return { id, preview_hash: data.preview_hash, confirmed: true };
  });
  return hubRequest<PairBatch>(base + '/batch/apply', { shop_code: 'biketrek', items });
}

export async function readPairResults(ids: string[]): Promise<PairBatch> {
  const items: Outcome[] = [], revision = accessRevision();
  for (const id of ids) {
    if (accessRevision() !== revision || !/^[a-f0-9-]{36}$/.test(id)) throw Error('scope');
    const data = await hubRequest<Review>(base + '/' + id);
    if (data.id !== id || data.shop_code !== 'biketrek') throw Error('scope');
    items.push({ id, outcome: 'replayed', data });
  }
  return { status: items.every(x => settled(x.data)) ? 'completed' : 'stopped', items };
}
