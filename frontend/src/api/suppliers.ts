// src/api/suppliers.ts
// API client for suppliers management

import { API_BASE, fetchJSON } from './client';

// -----------------------------------------------------------------------------
// Types
// -----------------------------------------------------------------------------
export interface SupplierSummary {
  code: string;
  name: string;
  is_active: boolean;
  product_prefix: string;
  product_prefix_locked?: boolean;
  product_prefix_lock_reason?: string | null;
  config_error?: string | null;
  invoice_count: number;
  listing_feed_keys?: string[];
  feed_mode: 'remote' | 'local' | 'none' | 'ariga-b2b';
  download_strategy: 'web' | 'manual' | 'api' | 'disabled' | 'paul-lange-web' | 'northfinder-web' | 'zookee-web';
  last_invoice_date: string | null;
  last_feed_sync: string | null;
}

export interface SupplierHistoryEntry {
  version: string;
  timestamp: string;
  size_bytes: number;
  changes_summary: string | null;
}

export interface ValidationResult {
  valid: boolean;
  errors: string[];
  warnings: string[];
  feed_url_reachable: boolean | null;
  login_url_reachable: boolean | null;
}

export interface SupplierConfig {
  // Server-owned identity metadata; editable configuration cannot unlock a prefix.
  code?: string;
  product_prefix?: string;
  product_prefix_locked?: boolean;
  product_prefix_lock_reason?: string | null;
  default_shop?: 'biketrek' | 'xtrek' | '';
  name?: string;
  is_active?: boolean;
  feeds: {
    current_key: string;
    sources: Record<string, {
      mode: 'remote' | 'local' | 'ariga-b2b';
      scheduled_refresh?: boolean;
      local_path: string | null;
      remote: {
        url: string;
        url_configured?: boolean;
        urls?: string[];
        urls_configured?: boolean;
        method: string;
        headers: Record<string, string>;
        params: Record<string, string>;
        auth: {
          mode: 'none' | 'basic' | 'bearer' | 'form';
          login_url?: string;
          user_field?: string;
          pass_field?: string;
          username?: string;
          password?: string;
          password_configured?: boolean;
          cookie?: string;
          basic_user?: string;
          basic_pass?: string;
          basic_pass_configured?: boolean;
          token?: string;
          token_configured?: boolean;
          header_name?: string;
          insecure_all?: boolean;
        };
      };
    }>;
  };
  invoices: {
    layout: 'flat' | 'yearly';
    months_back_default: number;
    download: {
      strategy: string;
      buyer_company_id?: string;
      web: {
        login: {
          mode: string;
          login_url: string;
          user_field: string;
          pass_field: string;
          username: string;
          password: string;
          password_configured?: boolean;
          cookie: string;
          basic_user: string;
          basic_pass: string;
          token: string;
          header_name: string;
          insecure_all: boolean;
        };
        base_url: string;
        notes: string;
      };
    };
  };
  adapter_settings: {
    currency?: string;
    vat_rate?: number;
    husky?: {
      b2b_enabled?: boolean;
      username?: string;
      password?: string;
      password_configured?: boolean;
      purchase_price_basis?: 'unknown' | 'net' | 'gross';
    };
    price_coefficients?: Record<string, number | string>;
    availability?: {
      orderable?: string | null;
      unavailable?: string | null;
      unknown?: string | null;
    };
    mapping: {
      invoice_to_canon: Record<string, string | null>;
      postprocess: {
        unit_price_source?: string;
        product_code_prefix?: string;
      };
      canon_to_upgates: Record<string, unknown>;
    };
  };
}

export interface CreateSupplierRequest {
  code: string;
  name: string;
  product_prefix?: string;
  download_strategy?: string;
}

// -----------------------------------------------------------------------------
// API Functions
// -----------------------------------------------------------------------------

/**
 * List all suppliers with summary info
 */
export async function listSuppliers(): Promise<SupplierSummary[]> {
  return fetchJSON<SupplierSummary[]>(`${API_BASE}/suppliers`);
}

/**
 * Create a new supplier
 */
export async function createSupplier(data: CreateSupplierRequest): Promise<SupplierConfig> {
  return fetchJSON<SupplierConfig>(`${API_BASE}/suppliers`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  });
}

/**
 * Get supplier configuration
 */
export async function getSupplierConfig(code: string): Promise<SupplierConfig> {
  return fetchJSON<SupplierConfig>(`${API_BASE}/suppliers/${encodeURIComponent(code)}/config`);
}

/**
 * Update supplier configuration
 */
export async function updateSupplierConfig(code: string, config: SupplierConfig): Promise<SupplierConfig> {
  return fetchJSON<SupplierConfig>(`${API_BASE}/suppliers/${encodeURIComponent(code)}/config`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(config),
  });
}

/**
 * Get supplier config history
 */
export async function getSupplierHistory(code: string): Promise<SupplierHistoryEntry[]> {
  return fetchJSON<SupplierHistoryEntry[]>(`${API_BASE}/suppliers/${encodeURIComponent(code)}/history`);
}

/**
 * Get specific history version
 */
export async function getSupplierHistoryVersion(code: string, version: string): Promise<SupplierConfig> {
  return fetchJSON<SupplierConfig>(`${API_BASE}/suppliers/${encodeURIComponent(code)}/history/${encodeURIComponent(version)}`);
}

/**
 * Restore supplier config from history
 */
export async function restoreSupplierVersion(code: string, version: string): Promise<SupplierConfig> {
  return fetchJSON<SupplierConfig>(`${API_BASE}/suppliers/${encodeURIComponent(code)}/restore/${encodeURIComponent(version)}`, {
    method: 'POST',
  });
}

/**
 * Validate supplier config
 */
export async function validateSupplierConfig(code: string, checkUrls: boolean = false): Promise<ValidationResult> {
  const params = checkUrls ? '?check_urls=true' : '';
  return fetchJSON<ValidationResult>(`${API_BASE}/suppliers/${encodeURIComponent(code)}/validate${params}`, {
    method: 'POST',
  });
}

/**
 * Upload invoice file
 */
export async function uploadInvoice(
  code: string,
  file: File,
  invoiceNumber?: string
): Promise<{ success: boolean; filename: string; path: string; size_bytes: number }> {
  const formData = new FormData();
  formData.append('file', file);
  
  let url = `${API_BASE}/suppliers/${encodeURIComponent(code)}/upload-invoice`;
  if (invoiceNumber) {
    url += `?invoice_number=${encodeURIComponent(invoiceNumber)}`;
  }
  
  return fetchJSON(url, {
    method: 'POST',
    body: formData,
  });
}

/**
 * Delete supplier (soft delete)
 */
export async function deleteSupplier(code: string): Promise<{ success: boolean; message: string }> {
  return fetchJSON(`${API_BASE}/suppliers/${encodeURIComponent(code)}?confirm=true`, {
    method: 'DELETE',
  });
}

export type CoverageSource = 'feed' | 'b2b' | 'biketrek' | 'xtrek' | 'xtrek_upgates';

export type ItemSplit = Partial<Record<'total' | 'linked' | 'missing', { parents: number; variants: number } | null>>;

export interface CardCoverage {
  families?: number | null;
  mapped?: number;
  split?: ItemSplit;
  total: number | null;
  linked: number | null;
  missing: number | null;
  as_of: string | null;
  source: 'catalog' | 'catalog_partial' | 'b2b' | 'b2b_partial' | 'unavailable'
    | 'upgates_cache' | 'atomer_admin' | 'atomer_buyers' | 'atomer_combined' | 'hub_links';
  partial?: boolean;
  excluded?: { missing?: number; invalid?: number; duplicate?: number; incomplete?: number };
  preview?: { candidate?: number; conflict?: number; unresolved?: number; changed?: number };
}

export type Coverage = {cards: number; linked_cards: number; card_split?: ItemSplit} & Record<CoverageSource, CardCoverage>;
export interface ReadinessBrand { name: string; coverage: Coverage; invoices: number | null }
export interface GapPage {
  total: number;
  items: Array<{ code: string; name: string; ean: string | null; reason: string; hub_sku?: string | null }>;
}

export const portalStatuses = ['unknown', 'list', 'order', 'list_only', 'not_found', 'login'] as const;
export type PortalStatus = typeof portalStatuses[number];

export function savePortalReviews(snapshot: string, expected: number, changes: {subject: string; status: PortalStatus}[]) {
  return fetchJSON<{revision: number}>(`${API_BASE}/suppliers/readiness/portals`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({snapshot, expected, changes, confirmed: true}),
  });
}

export interface SupplierReadiness {
  subject: string;
  code: string | null;
  name: string;
  aliases: string[];
  card: 'active' | 'inactive' | 'error' | 'database' | 'pending';
  feed_configured: boolean | null;
  b2b_configured: boolean | null;
  formats: string[] | null;
  invoices: {total: number; parsed: number; headers: number; lines_only?: number; credits: number} | null;
  invoice_download?: {status: PortalStatus; checked: string | null; configured: boolean};
  invoice_check?: {invoice_count: number; source: 'owner' | 'b2b' | 'email' | 'combined'; through: string; checked: string;
    complete: boolean; expected: number; found: number; review: number; extra: number; missing: number; undated: number} | null;
  coverage: Coverage | null;
  brands: ReadinessBrand[];
  availability: {source: 'products' | 'stock' | 'b2b' | 'unknown'; as_of: string | null; error: boolean};
}

export type BrandRule = { name: string; supplier: string | null; links_only: boolean };

export function saveBrandRules(snapshot: string, expected: number, changes: BrandRule[]) {
  return fetchJSON<{revision: number}>(`${API_BASE}/suppliers/readiness/brands`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({snapshot, expected, changes, confirmed: true}),
  });
}

export interface SupplierReadinessReport {
  portal_revision?: number;
  brand_assignments?: {revision: number; rules: Record<string, BrandRule>};
  as_of: string;
  snapshot: string;
  year: number;
  items: SupplierReadiness[];
  unassigned: Record<'biketrek' | 'xtrek', number | null> & { xtrek_upgates?: number | null };
  shop_audit?: { atomer_vs_saved?: {saved: number; same_code: number; comparable: number; different_gtin: number;
    both_resolved: number; different_card: number} } & Partial<Record<'xtrek_upgates' | 'biketrek', {
    saved: number; verified: number; unverified: number; mapped: number; identified: number;
    conflicts: number; unresolved: number; as_of: string;
    identified_cards?: {product_id: number; sku: string; code: string; parent: string | null}[];
    atomer?: {same_code: number; comparable: number; different_gtin: number; both_resolved: number; different_card: number;
      differences?: {code: string; atomer_gtin: string[]; upgates_gtin: string[]; atomer_card: number | null; upgates_card: number | null}[]};
  }>>;
  unassigned_brands?: Array<{
    name: string;
    xtrek: { total: number; linked: number; split?: ItemSplit } | null;
    xtrek_upgates?: { total: number; linked: number; split?: ItemSplit } | null;
    biketrek: { total: number; linked: number; split?: ItemSplit } | null;
  }>;
}

export function supplierReadiness(year: number, signal: AbortSignal) {
  return fetchJSON<SupplierReadinessReport>(`${API_BASE}/suppliers/readiness?year=${year}`, { signal });
}

export function cachedReadiness(year: number, signal: AbortSignal) {
  return fetchJSON<SupplierReadinessReport | null>(`${API_BASE}/suppliers/readiness?year=${year}&cached=true`, { signal });
}

export function readinessGaps(snapshot: string, supplier: string, source: CoverageSource, brand: string | undefined,
                              offset: number, signal: AbortSignal) {
  const params = new URLSearchParams({ snapshot, supplier, source, offset: String(offset) });
  if (brand !== undefined) params.set('brand', brand);
  return fetchJSON<GapPage>(`${API_BASE}/suppliers/readiness/gaps?${params}`, { signal });
}

export type ReadinessScope = { snapshot: string; supplier: string; source: CoverageSource; brand?: string; offset: number; variant_evidence?: string };
export type ReadinessReview = {
  total: number; checked: number; preview_hash: string;
  excluded?: Array<{code: string; reason: string}>;
  items: Array<{ code: string; name: string; ean: string; brand: string; parent?: string; bike_parent?: string;
    attributes?: Array<{name: string; value: string}>; hub_attributes?: Array<{name: string; value: string}>;
    run_id?: number; offer_id?: number; source_hash?: string;
    product_id?: number; bike_code?: string; colour?: string; size?: string; require_hub_axes?: boolean;
    native_id?: string | null; bike_product_id?: string; bike_variant_id?: string; offer_name?: string; hub_sku?: string; hub_name?: string }>;
};
export type ReadinessReceipt = { saved: number; skipped: number; replayed: boolean };

export function previewReadiness(scope: ReadinessScope) {
  return fetchJSON<ReadinessReview>(`${API_BASE}/suppliers/readiness/cards/preview`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(scope),
  });
}

export function confirmReadiness(scope: ReadinessScope, preview_hash: string, codes: string[]) {
  return fetchJSON<ReadinessReceipt>(`${API_BASE}/suppliers/readiness/cards/apply`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...scope, preview_hash, codes, confirmed: true }),
  });
}

export type MatchingAction = 'preview' | 'enable' | 'once' | 'stop' | 'schedule';
export type MatchingState = {
  id: number; state: 'off' | 'checking' | 'ready' | 'queued' | 'applying' | 'watching' | 'failed' | 'completed' | 'interrupted' | 'stopped';
  enabled: boolean; minutes: number; hours: number; preview?: string; changed?: boolean;
  total?: number; done?: number; linked?: number; created?: number; skipped?: number; error?: string;
  stats?: Record<string, Record<string, number>>; finished?: string;
  cumulative?: Record<string, Record<string, number>>; rescan?: boolean;
};
export function inventoryMatching(signal: AbortSignal, command?: {
  action: MatchingAction; expected: number; minutes: number; hours: number; preview?: string;
}) {
  return fetchJSON<MatchingState>(`${API_BASE}/suppliers/readiness/matching`, command ? {
    signal, method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(command),
  } : {signal});
}
