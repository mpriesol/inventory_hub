import { hubRequest } from './access';

/** Older Husky failures reused a partial-feed code, although the whole snapshot rolled back. */
export function supplierAvailabilityErrorCode(supplier: string | undefined, code: string) {
  return supplier === 'husky' && code === 'supplier_availability_incomplete_feed' ? 'husky_catalog_incomplete' : code;
}

export type MissingVisibility = 'keep' | 'archive';
export type SupplierObservationStatus = 'unconfigured' | 'not_loaded' | 'missing_observation' | 'missing_feed_item' | 'feed_mismatch' | 'configuration_error' | 'stale' | 'fresh' | 'unavailable_source' | 'missing_link' | 'conflict';
export interface SupplierObservation {
  available: boolean | null; fresh: boolean; quantity: string | null; quantity_kind: 'exact' | 'minimum' | 'boolean' | 'unknown';
  availability_state: 'available' | 'unavailable' | 'unknown'; label: string; source: string | null;
  supplier: string; supplier_name: string; supplier_sku: string; status: SupplierObservationStatus; reason: string | null;
  feed_key: string | null; observation_feed_key: string | null; observed_at: string | null; expires_at: string | null;
  last_success_at: string | null; last_error: string | null; refresh_state: 'idle' | 'queued' | 'running';
  action: 'configure' | 'refresh' | 'check_source' | 'wait' | 'link';
}
export interface SupplierFeedIssue { row: number; sku: string | null; stock: string | null; external_stock: string | null; code: string; kind: 'rejected' | 'unknown' }
export interface SupplierFeedRun {
  id: number; feed_key: string; status: 'running' | 'completed' | 'partial' | 'failed';
  started_at: string; finished_at: string | null; error: string | null;
  report: { total: number; accepted: number; rejected: number; unknown: number; reasons: Record<string, number>; warnings: string[] } | null;
}
export interface SupplierFeedFailures { run_id: number; total: number; offset: number; limit: number; items: SupplierFeedIssue[] }
export interface SupplierAvailabilitySettings {
  latest_run?: SupplierFeedRun | null;
  publication?: { enabled: boolean; shop_code: string; brands: string[]; counts?: Record<string, number> } | null;
  supplier: string; name: string; feed_keys: string[]; feed_key: string;
  revision: number; enabled: boolean; interval_seconds: number; freshness_seconds: number;
  min_coverage_percent: number; last_started_at: string | null; last_success_at: string | null;
  missing_visibility?: MissingVisibility; missing_availability?: string;
  next_run_at: string | null; last_error: string | null; manual_requested_at: string | null;
  last_item_count: number | null; running: boolean; availability: { orderable: string; unknown: string };
  status?: SupplierObservationStatus; configuration_error?: string | null;
  manual_only?: boolean; source_kind?: 'feed' | 'b2b'; refresh_scope?: 'supplier_catalog' | 'hub_products';
  refresh_progress?: { total: number; processed: number; succeeded: number; failed: number; failures: { sku: string; code: string }[]; status: 'running' | 'completed' | 'failed' } | null;
}
export interface SupplierAvailabilityUpdate {
  expected_revision: number; enabled: boolean; feed_key: string; interval_seconds: number;
  freshness_seconds: number; min_coverage_percent: number;
  missing_visibility?: MissingVisibility; missing_availability?: string;
}
export interface SupplierLinkIssue { product_id: number; sku: string; supplier_sku: string | null; reason: string }
export interface SupplierLinkReconciliation {
  supplier: string; scanned: number; linked: number; existing: number; skipped: number;
  conflicts: SupplierLinkIssue[]; skipped_details?: SupplierLinkIssue[]; next_after_product_id: number | null;
}
const base = '/api/supplier-availability';
export const getSupplierAvailability = (signal?: AbortSignal) => hubRequest<{ suppliers: SupplierAvailabilitySettings[] }>(base, undefined, signal);
export const saveSupplierAvailability = (supplier: string, body: SupplierAvailabilityUpdate) => hubRequest<SupplierAvailabilitySettings>(`${base}/${encodeURIComponent(supplier)}`, body, undefined, 'PUT');
export const runSupplierAvailability = (supplier: string, expected_revision: number) => hubRequest<{ supplier: string; queued: boolean }>(`${base}/${encodeURIComponent(supplier)}/run`, { expected_revision });
export const reconcileSupplierLinks = (supplier: string, after_product_id: number, signal?: AbortSignal) =>
  hubRequest<SupplierLinkReconciliation>(`${base}/${encodeURIComponent(supplier)}/links/reconcile`, { after_product_id, limit: 500 }, signal);

export interface VerifiedSupplierCode { product_id: number; hub_sku: string; supplier_sku: string; ean: string }
export interface SupplierCodePreview {
  total: number; linked: number; unresolved: number; inactive_unlinked: number; conflicts: number; items: VerifiedSupplierCode[];
}
export interface SupplierCodeResult { product_id: number; hub_sku: string; supplier_sku: string; created_identifier?: boolean; error?: string }
const northfinderLinks = `${base}/northfinder/links`;
export const previewNorthfinderCodes = (signal?: AbortSignal) =>
  hubRequest<SupplierCodePreview>(`${northfinderLinks}/identifier-preview`, undefined, signal);
export const saveNorthfinderCodes = (items: VerifiedSupplierCode[], signal?: AbortSignal) =>
  hubRequest<{ items: SupplierCodeResult[] }>(`${northfinderLinks}/confirmed-codes`, { confirmed: true, identifiers_only: true, items }, signal);

export const getSupplierObservation = (supplier: string, sku: string, signal?: AbortSignal) =>
  hubRequest<SupplierObservation>(`${base}/${encodeURIComponent(supplier)}/observation?${new URLSearchParams({ sku })}`, undefined, signal);

export const getSupplierFeedFailures = (supplier: string, runId: number, offset = 0, signal?: AbortSignal) =>
  hubRequest<SupplierFeedFailures>(`${base}/${encodeURIComponent(supplier)}/runs/${runId}/failures?offset=${offset}&limit=50`, undefined, signal);

export interface SupplierPublicationPreview {
  supplier: string; shop_code: string; brands: string[]; enabled: boolean;
  allow_unmanaged_stock: boolean; card_count: number; simple_count: number; variant_count: number; blockers: string[]; preview_token: string;
}
async function readPublicationResponse(result: Promise<SupplierPublicationPreview>, supplier: string, shop: string, brands: string[]) {
  const value = await result;
  const counts = [value?.card_count, value?.simple_count, value?.variant_count];
  if (!value || value.supplier !== supplier || value.shop_code !== shop
      || !Array.isArray(value.brands) || value.brands.length !== brands.length || !brands.every(brand => value.brands.includes(brand))
      || typeof value.enabled !== 'boolean' || typeof value.allow_unmanaged_stock !== 'boolean' || !Array.isArray(value.blockers) || value.blockers.some(code => typeof code !== 'string')
      || !counts.every(count => Number.isSafeInteger(count) && count >= 0) || typeof value.preview_token !== 'string' || !value.preview_token) {
    throw new Error('Invalid supplier publication preview');
  }
  return value;
}
export function previewSupplierPublication(supplier: string, shop: string, brands: string[], signal?: AbortSignal) {
  const params = new URLSearchParams({ shop_code: shop });
  brands.forEach(brand => params.append('brand', brand));
  return readPublicationResponse(hubRequest<SupplierPublicationPreview>(
    `${base}/${encodeURIComponent(supplier)}/publication/preview?${params}`, undefined, signal), supplier, shop, brands);
}
export function setSupplierPublication(preview: SupplierPublicationPreview, enabled: boolean, allowUnmanagedStock: boolean) {
  const body = { shop_code: preview.shop_code, brands: preview.brands, enabled, allow_unmanaged_stock: allowUnmanagedStock, expected_preview: preview.preview_token, confirmed: true };
  return readPublicationResponse(hubRequest<SupplierPublicationPreview>(
    `${base}/${encodeURIComponent(preview.supplier)}/publication`, body, undefined, 'PUT'), preview.supplier, preview.shop_code, preview.brands);
}
