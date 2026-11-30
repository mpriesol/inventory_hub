import { hubRequest } from './access';
import { downloadAtomerFile } from './atomerAvailability';

const base = '/api/atomer-order-exports';
export type OrderExportWindow = 'today' | 'since_checkpoint';
export type OrderExportTrigger = 'manual' | 'before_import' | 'after_import';
export interface OrderExportRun {
  id: string; trigger: OrderExportTrigger | 'daily'; window: OrderExportWindow;
  status: 'queued' | 'fetching' | 'completed' | 'failed'; receipt_run_id: string | null;
  date_from: string | null; date_to: string | null; timezone: string; created_at: string;
  started_at: string | null; completed_at: string | null; order_count: number | null;
  source_sha256: string | null; download_available: boolean; expires_at: string | null; error: string | null;
}
export interface OrderExportSettings {
  enabled: boolean; revision: number; next_run_at: string | null; checkpoint_at: string | null;
  paused_reason: string | null; credentials_configured: boolean; latest_run: OrderExportRun | null;
}
export interface OrderExportRequest {
  request_id: string; trigger: OrderExportTrigger; window: OrderExportWindow; receipt_run_id?: string;
}
export const readOrderExportSettings = (signal?: AbortSignal) => hubRequest<OrderExportSettings>(base + '/settings', undefined, signal);
export const updateOrderExportSchedule = (expected_revision: number, enabled: boolean, signal: AbortSignal) =>
  hubRequest<OrderExportSettings>(base + '/settings', { expected_revision, enabled }, signal, 'PUT');
export const updateOrderExportCredentials = (username: string, password: string, signal: AbortSignal) =>
  hubRequest<{ configured: boolean }>(base + '/credentials', { username, password }, signal, 'PUT');
export const listOrderExports = (receiptRunId: string | undefined, signal?: AbortSignal) =>
  hubRequest<{ items: OrderExportRun[] }>(base + '/runs' + (receiptRunId ? '?receipt_run_id=' + encodeURIComponent(receiptRunId) : ''), undefined, signal);
export async function queueOrderExport(body: OrderExportRequest, signal: AbortSignal) {
  const run = await hubRequest<OrderExportRun>(base + '/runs', body, signal);
  if (run?.id !== body.request_id || run.trigger !== body.trigger || run.window !== body.window || run.receipt_run_id !== (body.receipt_run_id ?? null)) {
    throw new Error('Order export response did not match the request');
  }
  return run;
}
export const downloadOrderExport = (id: string, signal: AbortSignal) =>
  downloadAtomerFile(base + '/runs/' + encodeURIComponent(id) + '/original', 'xtrek-atomer-orders-' + id + '.xml', { signal });

export interface OrderReviewItem {
  order_number: string; state: string | null; line_ref: number | null;
  code: string | null; ean: string | null; quantity: string | null; issues: string[];
}
export interface OrderReviewPage {
  run_id: string; source_sha256: string | null; source_total: number; matched_total: number;
  issue_count: number; complete: boolean; offset: number; limit: number; items: OrderReviewItem[];
}
export async function readOrderItems(id: string, offset: number, code: string, signal: AbortSignal, orderNumber = '') {
  const params = new URLSearchParams({ offset: String(offset), limit: '50' });
  if (code) params.append('code', code);
  if (orderNumber) params.set('order_number', orderNumber);
  const page = await hubRequest<OrderReviewPage>(base + '/runs/' + encodeURIComponent(id) + '/items?' + params, undefined, signal);
  if (page.run_id !== id || page.offset !== offset || !Array.isArray(page.items)) throw new Error('Invalid order review page');
  return page;
}

export type OrderChange = 'first_seen' | 'not_observed_after' | 'status_changed' | 'item_added' | 'item_removed' | 'quantity_changed' | 'unresolved';
export interface OrderComparisonRow {
  kind: OrderChange; order_number: string; code: string | null; ean: string | null;
  before_quantity: string | null; after_quantity: string | null; before_state: string | null;
  after_state: string | null; reason: 'state_invalid' | 'items_invalid' | 'identity_conflict' | null;
}
export interface OrderComparison {
  after_run_id: string; before_run_id: string; receipt_run_id: string; offset: number; limit: number;
  total: number; counts: Record<OrderChange, number>; items: OrderComparisonRow[];
}
export async function readOrderComparison(id: string, offset: number, signal: AbortSignal) {
  const params = new URLSearchParams({ offset: String(offset), limit: '50' });
  const page = await hubRequest<OrderComparison>(base + '/runs/' + encodeURIComponent(id) + '/comparison?' + params, undefined, signal);
  if (page.after_run_id !== id || page.offset !== offset || !Array.isArray(page.items)) throw new Error('Invalid order comparison page');
  return page;
}
