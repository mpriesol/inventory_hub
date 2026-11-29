import { hubRequest } from './access';

export const RECHECK_ERRORS = ['stock_publication_invalid_quantity', 'stock_publication_stock_unknown',
  'supplier_availability_remote_visibility_unknown'] as const;
export type RecheckError = typeof RECHECK_ERRORS[number];
export const RECHECK_LIMIT = 100;

export interface PublicationOutcome {
  product_id: number;
  sku: string;
  publication_id: string;
  state: string;
  error: RecheckError;
  failure_stage: string | null;
  is_variant: boolean | null;
  known_prewrite_failure: boolean;
  recheck_eligible: boolean;
  retry_at: string | null;
}

export interface RecheckPage {
  supplier: string;
  shop_code: string;
  enabled: boolean;
  allow_unmanaged_stock: boolean;
  settings_revision: number | null;
  outcome_scope: string;
  total: number;
  offset: number;
  limit: number;
  items: PublicationOutcome[];
}

export function canRecheck(page: RecheckPage, row: PublicationOutcome) {
  return page.enabled && page.allow_unmanaged_stock === true && page.settings_revision !== null && row.is_variant === true && row.state === 'rejected'
    && RECHECK_ERRORS.includes(row.error) && row.known_prewrite_failure === true && row.recheck_eligible === true
    && (row.failure_stage === null || ['local_validation', 'preview_read', 'before_write'].includes(row.failure_stage))
    && row.retry_at === null;
}

const base = (supplier: string) => `/api/supplier-availability/${encodeURIComponent(supplier)}/publication`;
const whole = (value: number) => Number.isSafeInteger(value) && value >= 0;
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export async function readRecheckPage(supplier: string, shop: string, error: RecheckError, offset: number, signal: AbortSignal) {
  const params = new URLSearchParams({ state: 'rejected', error, offset: String(offset), limit: String(RECHECK_LIMIT) });
  const page = await hubRequest<RecheckPage>(`${base(supplier)}/status?${params}`, undefined, signal);
  if (page?.supplier !== supplier || page.shop_code !== shop || page.outcome_scope !== 'latest_recorded_supplier_shop'
      || typeof page.enabled !== 'boolean' || typeof page.allow_unmanaged_stock !== 'boolean' || (page.settings_revision !== null && !whole(page.settings_revision))
      || page.offset !== offset || page.limit !== RECHECK_LIMIT || !whole(page.total) || !Array.isArray(page.items)
      || page.items.length > Math.min(RECHECK_LIMIT, Math.max(0, page.total - offset))
      || page.items.some(row => !row || !whole(row.product_id) || row.product_id === 0 || !uuid.test(row.publication_id)
        || typeof row.sku !== 'string' || (row.retry_at !== null && (typeof row.retry_at !== 'string' || !Number.isFinite(Date.parse(row.retry_at))))
        || row.state !== 'rejected' || row.error !== error)
      || new Set(page.items.map(row => row.product_id)).size !== page.items.length
      || new Set(page.items.map(row => row.publication_id)).size !== page.items.length) {
    throw new Error('Invalid publication status');
  }
  return page;
}

export async function recheckSelected(page: RecheckPage, selected: Set<string>, signal: AbortSignal) {
  const rows = page.items.filter(row => selected.has(row.publication_id) && canRecheck(page, row));
  if (!rows.length || rows.length > RECHECK_LIMIT || rows.length !== selected.size) {
    throw new Error('Invalid publication selection');
  }
  const result = await hubRequest<{ supplier: string; shop_code: string; queued: number }>(`${base(page.supplier)}/recheck`, {
    expected_revision: page.settings_revision,
    product_ids: rows.map(row => row.product_id),
    expected_publication_ids: rows.map(row => row.publication_id),
  }, signal);
  if (result?.supplier !== page.supplier || result.shop_code !== page.shop_code
      || !whole(result.queued) || result.queued > rows.length) throw new Error('Invalid recheck response');
  return result.queued;
}
