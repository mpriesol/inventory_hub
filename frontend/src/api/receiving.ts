import { API_BASE, fetchJSON } from "./client";
import { hubRequest } from './access';

export interface ReceivingSession {
  session_id: string;
  invoice_no: string;
  lines: ReceivingLine[];
}

export interface ReceivingLine {
  pack_pieces?: number;
  item_type?: 'stock' | 'service'; stock_managed?: boolean;
  purchase_unit?: 'pcs' | 'pair' | 'pack' | 'm' | null;
  purchase_to_stock_factor?: string;
  stock_unit?: 'pcs' | 'pair' | 'pack' | 'm' | null;
  stock_quantity?: string | null;
  stock_unit_cost?: string | null;
  unit_conversion_error?: string | null;
  line_number?: number;
  unit_price?: number | null;
  received_value?: string | null;
  id?: number;
  ean: string;
  display_ean?: string;
  ean_source?: 'invoice' | 'product' | 'supplier_catalog' | null;
  scm: string;
  product_code: string | null;
  title: string;
  ordered_qty: number;
  received_qty: number;
  status: 'pending' | 'partial' | 'matched' | 'overage';
}

export interface PackInput {
  box_gtin: string | null;
  box_code: string | null;
  piece_gtin: string;
  pieces: number;
}
export interface SupplierPack extends PackInput {
  id: number | null;
  product_id: number;
  name: string;
  sku: string;
}
const packsPath = (supplier: string) => `${API_BASE}/suppliers/${encodeURIComponent(supplier)}/purchase-packs`;
export const getPacks = (supplier: string) => hubRequest<SupplierPack[]>(packsPath(supplier));
export const checkPack = (supplier: string, input: PackInput, confirmed_product_id?: number) =>
  hubRequest<SupplierPack>(packsPath(supplier), { ...input, confirmed_product_id });
export const disablePack = (supplier: string, id: number) =>
  hubRequest<SupplierPack[]>(`${packsPath(supplier)}/${id}/disable`, {});

export interface ScanResult {
  pack?: { id: number; boxes: number; pieces: number; stock_qty: number; piece_gtin: string };
  request_id?: string | null;
  replayed?: boolean;
  status: 'matched' | 'partial' | 'pending' | 'overage' | 'unexpected' | 'unknown';
  line: ReceivingLine | null;
  summary: ReceivingSummary;
}

export interface ReceivingSummary {
  matched: number;
  partial: number;
  pending: number;
  overage: number;
  unexpected: number;
}

export type ReceivingStatus = 'new' | 'in_progress' | 'paused' | 'completed' | 'cancelled';

export interface ReceivingInvoiceCandidate {
  supplier: string;
  supplier_name: string;
  invoice_no: string;
  session_id: string | null;
  status: ReceivingStatus;
  invoice_date: string | null;
  lines: { id: number | null; title: string; sku: string; line_number: number | null; ordered_qty: string; received_qty: string }[];
}
export const lookupReceivingInvoice = (code: string) => hubRequest<{
  code: string; candidates: ReceivingInvoiceCandidate[]; unreadable_invoices: number;
}>(`${API_BASE}/receiving/lookup?code=${encodeURIComponent(code)}`);


export interface ReceivingSessionSummary {
  direct_to_orders?: Record<string, string>;
  mixed_continuation?: boolean;
  posting_revision?: number;
  archived?: boolean;
  reversed?: boolean;
  last_operation?: { id: string; action: string; reason: string; actor: string; at: string };
  warehouse?: { id: number; code: string; name: string };
  currency?: string;
  invoice_no: string;
  status: ReceivingStatus;
  lines: ReceivingLine[];
  summary: ReceivingSummary;
}

export type ReceivingProductStatus = 'matched' | 'basic_card' | 'feed_only' | 'not_found' | 'ambiguous' | 'feed_unverified';
export interface ReceivingProductMatch {
  item_type?: 'stock' | 'service'; stock_unit?: 'pcs' | 'pair' | 'pack' | 'm';
  line_id: number;
  status: ReceivingProductStatus;
  product_id: number | null;
  product_code: string | null;
  product_name: string | null;
  catalog_product_id: number | null;
  display_ean: string;
  own_stock_qty: number | null;
  stock_confirmed: boolean;
  can_prepare: boolean;
  draft_id: string | null;
  warnings: string[];
  conflict_reasons?: string[];
  candidate_products?: { id: number; code: string; name: string }[];
  candidate_sources?: { id: number; code: string; name: string; eans: string[] }[];
}
export interface ReceivingProducts {
  session_id: string | number;
  invoice_no: string;
  warehouse_id: number;
  feed_verified: boolean;
  feed_warning?: string | null;
  items: ReceivingProductMatch[];
  counts: Record<ReceivingProductStatus, number>;
}
export const getReceivingProducts = (supplier: string, sessionId: string) =>
  hubRequest<ReceivingProducts>(`${API_BASE}/suppliers/${encodeURIComponent(supplier)}/receiving/sessions/${encodeURIComponent(sessionId)}/products`);
export const reconcileReceivingProducts = (supplier: string, sessionId: string) =>
  hubRequest<ReceivingProducts>(`${API_BASE}/suppliers/${encodeURIComponent(supplier)}/receiving/sessions/${encodeURIComponent(sessionId)}/products/reconcile`, {});
export const prepareReceivingProducts = (supplier: string, sessionId: string, lineIds: number[]) =>
  hubRequest<{ draft_id: string; created: boolean }>(`${API_BASE}/suppliers/${encodeURIComponent(supplier)}/receiving/sessions/${encodeURIComponent(sessionId)}/products/prepare`, { line_ids: lineIds });

export interface FinalizeResult {
  open_remainder?: Record<string, string>;
  success: boolean;
  invoice_no: string;
  session_id: string;
  completed_at: string;
  stats: {
    total_lines: number;
    received_complete: number;
    received_partial: number;
    received_overage: number;
    not_received: number;
    total_scans: number;
    unexpected_scans: number;
  };
  total_ordered: number;
  total_received: number;
  received_items_count: number;
  message: string;
}

const object = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);
const nonnegative = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0;
const validSummary = (value: unknown): value is ReceivingSummary => object(value)
  && ['matched', 'partial', 'pending', 'overage', 'unexpected'].every(key => nonnegative(value[key]) && Number.isInteger(value[key]));
const validLine = (value: unknown): value is ReceivingLine => object(value)
  && (value.id === undefined || (Number.isSafeInteger(value.id) && Number(value.id) > 0))
  && ['ean', 'scm', 'title'].every(key => typeof value[key] === 'string')
  && (value.product_code === null || typeof value.product_code === 'string')
  && nonnegative(value.ordered_qty) && nonnegative(value.received_qty)
  && ['pending', 'partial', 'matched', 'overage'].includes(String(value.status));

export async function createReceivingSession(supplier: string, invoice_id: string, archive_invoice_id?: number): Promise<ReceivingSession> {
  return fetchJSON<ReceivingSession>(`${API_BASE}/suppliers/${supplier}/receiving/sessions`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ invoice_id, archive_invoice_id })
  });
}

export async function scanCode(
  supplier: string, 
  session_id: string, 
  code: string, 
  qty: number = 1,
  request_id: string = crypto.randomUUID(),
  line_id?: number
): Promise<ScanResult> {
  const result = await fetchJSON<unknown>(`${API_BASE}/suppliers/${supplier}/receiving/sessions/${session_id}/scan`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code, qty, request_id, ...(line_id === undefined ? {} : { line_id }) })
  });
  if (!object(result) || result.request_id !== request_id || typeof result.replayed !== 'boolean'
    || !['matched', 'partial', 'pending', 'overage', 'unexpected', 'unknown'].includes(String(result.status))
    || !validSummary(result.summary)
    || (['unexpected', 'unknown'].includes(String(result.status)) ? result.line !== null
      : !validLine(result.line) || result.line.status !== result.status)) {
    // HTTP 200 alone does not acknowledge a scan. Keep the operation retryable.
    throw new Error('receiving_scan_response_invalid');
  }
  return result as unknown as ScanResult;
}

export async function getReceivingSummary(
  supplier: string, 
  session_id: string
): Promise<ReceivingSessionSummary> {
  const result = await fetchJSON<unknown>(`${API_BASE}/suppliers/${supplier}/receiving/sessions/${session_id}/summary`);
  if (!object(result) || !['new', 'in_progress', 'paused', 'completed', 'cancelled'].includes(String(result.status))
    || !Array.isArray(result.lines) || !result.lines.every(validLine) || !validSummary(result.summary)) {
    throw new Error('receiving_summary_response_invalid');
  }
  return result as unknown as ReceivingSessionSummary;
}

export async function finalizeReceiving(
  supplier: string, 
  session_id: string,
  force: boolean = false,
  expectedPostingRevision: number = 0,
  directToOrders?: Record<string, string>,
  openRemainder?: Record<string, string>
): Promise<FinalizeResult> {
  return fetchJSON<FinalizeResult>(`${API_BASE}/suppliers/${supplier}/receiving/sessions/${session_id}/finalize`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ force, expected_posting_revision: expectedPostingRevision, direct_to_orders: directToOrders, open_remainder: openRemainder })
  });
}

export interface PauseResult {
  success: boolean;
  invoice_no: string;
  session_id: string;
  paused_at: string;
  stats: {
    total_lines: number;
    received_complete: number;
    received_partial: number;
    not_received: number;
    total_scans: number;
  };
  message: string;
}

export async function pauseReceiving(
  supplier: string,
  session_id: string
): Promise<PauseResult> {
  return fetchJSON<PauseResult>(`${API_BASE}/suppliers/${supplier}/receiving/sessions/${session_id}/pause`, {
    method: "POST"
  });
}

export interface ResumeResult {
  session_id: string;
  invoice_no: string;
  lines: ReceivingLine[];
  scans: Array<{ ts: string; code: string; qty: number; status: string }>;
  created_at: string;
  resumed_at: string;
}

export async function resumeReceiving(
  supplier: string,
  session_id: string
): Promise<ResumeResult> {
  return fetchJSON<ResumeResult>(`${API_BASE}/suppliers/${supplier}/receiving/sessions/${session_id}/resume`, {
    method: "POST"
  });
}

export interface ActiveSessionInfo {
  has_session: boolean;
  session: {
    session_id: string;
    status?: ReceivingStatus;
    archived?: boolean;
    created_at: string;
    is_paused: boolean;
    paused_at: string | null;
    lines_count: number;
    scans_count: number;
    stats: {
      matched: number;
      partial: number;
      pending: number;
    };
  } | null;
}

export async function getActiveSession(
  supplier: string,
  invoice_no: string,
  includeClosed: boolean = false
): Promise<ActiveSessionInfo> {
  return fetchJSON<ActiveSessionInfo>(`${API_BASE}/suppliers/${encodeURIComponent(supplier)}/invoices/${encodeURIComponent(invoice_no)}/active-session${includeClosed ? '?include_closed=true' : ''}`);
}

export async function reopenInvoice(
  supplier: string,
  invoice_no: string
): Promise<{ success: boolean; message: string }> {
  return fetchJSON(`${API_BASE}/suppliers/${supplier}/invoices/${invoice_no}/reopen`, {
    method: "POST"
  });
}

// Manual quantity edit
export interface SetQtyResult {
  success: boolean;
  line: ReceivingLine;
  summary: ReceivingSummary;
}

export async function setLineQuantity(
  supplier: string,
  session_id: string,
  line_index: number,
  received_qty: number,
  note?: string
): Promise<SetQtyResult> {
  const result = await fetchJSON<unknown>(`${API_BASE}/suppliers/${supplier}/receiving/sessions/${session_id}/set-qty`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ line_index, received_qty, note })
  });
  if (!object(result) || result.success !== true || !validLine(result.line) || result.line.received_qty !== received_qty || !validSummary(result.summary)) {
    throw new Error('receiving_quantity_response_invalid');
  }
  return result as unknown as SetQtyResult;
}


export async function setLineUnit(supplier: string, sessionId: string, lineIndex: number,
  purchase_unit: 'pcs' | 'pair' | 'pack' | 'm', purchase_to_stock_factor: string): Promise<SetQtyResult> {
  const result = await hubRequest<unknown>(`${API_BASE}/suppliers/${encodeURIComponent(supplier)}/receiving/sessions/${encodeURIComponent(sessionId)}/lines/${lineIndex}/unit`, { purchase_unit, purchase_to_stock_factor });
  if (!object(result) || result.success !== true || !validLine(result.line) || !validSummary(result.summary)) throw new Error('receiving_unit_response_invalid');
  return result as unknown as SetQtyResult;
}

// Bulk accept all
export interface BulkActionResult {
  success: boolean;
  updated_count: number;
  lines: ReceivingLine[];
  summary: ReceivingSummary;
  message: string;
}

export async function acceptAllItems(
  supplier: string,
  session_id: string,
  only_pending: boolean = true
): Promise<BulkActionResult> {
  return fetchJSON<BulkActionResult>(`${API_BASE}/suppliers/${supplier}/receiving/sessions/${session_id}/accept-all`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ only_pending })
  });
}

// Reset all quantities
export async function resetAllItems(
  supplier: string,
  session_id: string
): Promise<BulkActionResult> {
  return fetchJSON<BulkActionResult>(`${API_BASE}/suppliers/${supplier}/receiving/sessions/${session_id}/reset-all`, {
    method: "POST"
  });
}
