import { hubAccessToken, hubRequest, hubUpload } from './access';
import { hubFetchInit } from './transport';
import { CatalogApiError } from './catalog';
import type { ReceivingProductStatus } from './receiving';

export type InvoiceAmount = string | number;
export type InvoiceDirection = 'purchase' | 'sale';
export const invoicePaymentMethods = ['transfer_tb', 'card_tb', 'transfer_slsp', 'card_slsp', 'cod_cash', 'cash'] as const;
export type InvoicePaymentMethod = typeof invoicePaymentMethods[number];
export type InvoicePaymentStatus = 'unknown' | 'unpaid' | 'partial' | 'paid';
export interface InvoicePayment {
  offset_invoice_id?: number | null;
  method?: InvoicePaymentMethod | null;
  id: number; kind: 'opening' | 'payment' | 'refund' | 'reversal'; amount: string; currency: string;
  paid_at: string | null; note: string | null; actor: string | null;
  reverses_payment_id: number | null; reversed_by_id: number | null;
}
export interface InvoiceFinance {
  needs_review?: boolean;
  planned_outstanding_amount?: string | null; estimated?: boolean;
  payment_revision: number; currency: string | null; gross_amount: string | null;
  paid_amount: string | null; outstanding_amount: string | null; status: InvoicePaymentStatus;
  is_overdue: boolean; opening_required: boolean; payments: InvoicePayment[];
}
export type InvoiceEvidence = 'withLines' | 'linesOnly' | 'originalOnly' | 'headerOnly';
export interface ArchivedInvoice {
  evidence_state?: InvoiceEvidence;
  invoice_pdf?: {kind: 'primary' | 'print' | 'related'; id: number; filename: string} | null;
  pdf_missing?: boolean;
  is_service_invoice?: boolean;
  id: number; direction: InvoiceDirection; document_type?: string; source_kind?: 'upload' | 'supplier' | 'shop';
  supplier_id: number | null; supplier_code: string | null; supplier_name: string | null;
  shop_code?: string | null; shop_name?: string | null; customer_name?: string | null;
  original_filename: string; file_type: string; invoice_number: string | null;
  invoice_date: string | null; due_date: string | null; currency: string | null;
  total_amount: InvoiceAmount | null; total_with_vat: InvoiceAmount | null;
  total_without_vat?: InvoiceAmount | null; vat_amount: InvoiceAmount | null;
  vat_rate: InvoiceAmount | null; vat_included: boolean; items_count: number;
  payment_status: InvoicePaymentStatus; receiving_status: string; is_overdue: boolean;
  days_until_due: number | null; is_parsed: boolean; created_at: string;
  finance?: InvoiceFinance;
  processing_status?: 'unprocessed' | 'processed_without_stock';
  processing_revision?: number;
  archived_at?: string | null;
}
export interface ArchivedInvoiceLine {
  id: number; line_number: number; display_ean?: string | null; short_product_name?: string | null; ean: string | null; supplier_sku: string | null;
  product_name: string | null; quantity: InvoiceAmount | null; unit: string | null;
  unit_price: InvoiceAmount | null; total_price: InvoiceAmount | null; vat_rate: InvoiceAmount | null;
  unit_price_with_vat: InvoiceAmount | null; total_price_with_vat: InvoiceAmount | null;
  matched_product_id: number | null; product_sku: string | null; matched_product_name: string | null;
  is_new_product: boolean;
  card_status?: ReceivingProductStatus | null; can_prepare?: boolean; draft_id?: string | null;
  unit_price_before_discount?: InvoiceAmount | null; discount_percent?: InvoiceAmount | null;
  b2b_ean?: string | null; line_type?: string | null; source_facts?: Record<string, unknown>;
}
export interface InvoiceDocumentFacts {
  activent_totals?: {recap: string; rounding: string; final: string; conflict: boolean};
  issued_by_hub?: boolean;
  replaces?: { invoice_id: number; number: string; issued_on: string; reason: string };
  correction?: { invoice_id: number; number: string; issued_on: string; reason: string };
  order_number?: string; delivery_date?: string; delivery_method?: string;
  referenced_invoice_numbers?: string[];
  document_discount_percent?: InvoiceAmount;
  payment?: { method?: string; variable_symbol?: string; amount_prepaid?: InvoiceAmount; amount_due?: InvoiceAmount };
  parties?: Record<string, unknown>; accounting?: Record<string, unknown>; vat_breakdown?: Record<string, unknown>[];
}
export interface InvoiceOriginalFile {
  id: number; filename: string; file_type: string; sha256: string; size_bytes: number; is_primary: boolean;
  comparison?: { status: 'alternate_print' | 'due_date_conflict'; original_due_date?: string | null; incoming_due_date?: string | null } | null;
  parsed_document?: Record<string, unknown> | null;
}
export interface ArchivedInvoiceDetail extends ArchivedInvoice {
  document_facts?: InvoiceDocumentFacts;
  original_files?: InvoiceOriginalFile[];
  related_invoices?: { invoice_number: string; invoice_id: number | null; status: 'matched' | 'missing' | 'ambiguous' }[];
  files?: { id: number; filename: string; file_type: string }[];
  payment_revision: number;
  paid_at: string | null; paid_amount: InvoiceAmount | null; parse_error: string | null;
  receiving_source_key?: string | null; receiving_session_id: number | null; receiving_invoice_number: string | null;
  notes: string | null; updated_at: string | null; lines: ArchivedInvoiceLine[];
  processing?: InvoiceProcessingState;
}
export interface InvoiceArchiveFilters {
  direction: InvoiceDirection; f_invoice_number: string; f_supplier: string; supplier_code: string;
  date_from: string; date_to: string; due_from: string; due_to: string;
  f_amount_min: string; f_amount_max: string; f_currency: string;
  payment_status: string; receiving_status: string; is_overdue: string;
  sort_by: string; sort_order: 'asc' | 'desc';
  include_archived: string;
}
export interface InvoiceArchivePage {
  items: ArchivedInvoice[]; total: number; page: number; page_size: number; total_pages: number;
}
export interface InvoiceCurrencyTotals {
  plan?: {
    outstanding_amount: string | null; overdue_amount: string | null; estimated_amount: string | null;
    unpaid_count: number; overdue_count: number; estimated_count: number; excluded_count: number;
  };
  currency: string | null; invoice_count: number; total_amount: string | null;
  outstanding_amount: string | null; unpaid_amount: string | null; overdue_amount: string | null;
  unpaid_count: number; overdue_count: number; unknown_amount_count: number; unknown_outstanding_count?: number;
}
export interface InvoiceArchiveStats {
  planned_aging?: InvoiceArchiveStats['aging'];
  direction: InvoiceDirection; total_invoices: number; unpaid_count: number; overdue_count: number;
  totals_by_currency: InvoiceCurrencyTotals[];
  monthly: { month: string; currency: string | null; total_amount: string | null; invoice_count: number; unknown_amount_count: number }[];
  aging: { bucket: 'not_due' | '1_30' | '31_60' | '61_90' | 'over_90' | 'unknown_due'; currency: string | null; outstanding_amount: string; invoice_count: number }[];
  include_archived?: boolean;
}
export const invoiceArchiveDefaults: InvoiceArchiveFilters = {
  direction: 'purchase', f_invoice_number: '', f_supplier: '', supplier_code: '', date_from: '', date_to: '',
  due_from: '', due_to: '', f_amount_min: '', f_amount_max: '', f_currency: '',
  payment_status: '', receiving_status: '', is_overdue: '', sort_by: 'invoice_date', sort_order: 'desc',
  include_archived: '',
};
const base = '/api/invoices';
export function invoiceArchiveQuery(values: Partial<InvoiceArchiveFilters> & { page?: number; page_size?: number }) {
  const query = new URLSearchParams();
  Object.entries(values).forEach(([key, value]) => { if (value !== '' && value !== undefined) query.set(key, String(value)); });
  return query.toString();
}
export const getInvoiceArchive = (filters: InvoiceArchiveFilters, page: number, signal?: AbortSignal) =>
  hubRequest<InvoiceArchivePage>(`${base}?${invoiceArchiveQuery({ ...filters, page, page_size: 25 })}`, undefined, signal);
export const getArchivedInvoice = (id: number, signal?: AbortSignal) => hubRequest<ArchivedInvoiceDetail>(`${base}/${id}`, undefined, signal);
export const prepareInvoiceProducts = (id: number, lineIds: number[]) =>
  hubRequest<{ draft_id: string; created: boolean }>(`${base}/${id}/products/prepare`, { line_ids: lineIds });
export const getInvoiceArchiveStats = (direction: InvoiceDirection, signal?: AbortSignal, includeArchived = false) =>
  hubRequest<InvoiceArchiveStats>(`${base}/stats?direction=${direction}${includeArchived ? '&include_archived=true' : ''}`, undefined, signal);
export const getArchiveShops = (signal?: AbortSignal) => hubRequest<{ shops: { code: string; name: string }[] }>('/api/product-editor/options', undefined, signal);
export interface InvoiceUploadResult {
  id: number; invoice_number: string | null; supplier_code: string; document_type?: string;
  archive?: { status: string; id: number; replayed?: boolean };
  processing?: { status: 'complete' | 'partial'; identity_review?: boolean; parsed_lines: number; stored_lines: number;
    receiving_ready: boolean; issues: string[]; missing_fields: string[];
    alternate_print?: boolean; comparison?: InvoiceOriginalFile['comparison'] };
}
export const uploadArchivedInvoice = (body: FormData) => hubUpload<InvoiceUploadResult>(`${base}/upload`, body);
export const useInvoiceFileDueDate = (id: number, fileId: number, expectedDueDate: string | null) =>
  hubRequest<{ due_date: string }>(`${base}/${id}/files/${fileId}/use-due-date`, { expected_due_date: expectedDueDate });
export const reparseNorthfinderPdf = (id: number) => hubRequest<InvoiceUploadResult>(`${base}/${id}/reparse-northfinder-pdf`, { method: 'POST' });
export const reparseSupplierPdf = (id: number) => hubRequest<InvoiceUploadResult>(`${base}/${id}/reparse-supplier-pdf`, { method: 'POST' });

export interface WarmpeacePreview {
  preview_hash: string; imported_at: string;
  items: Array<{ line_id: number; native_id: string; parent: string; name: string; sku: string }>;
}
export const previewWarmpeaceCards = (id: number, line_ids: number[]) =>
  hubRequest<WarmpeacePreview>(base + '/' + id + '/warmpeace-cards/preview', { line_ids });
export const saveWarmpeaceCards = (id: number, line_ids: number[], preview_hash: string) =>
  hubRequest<{ created: number; replayed: boolean }>(base + '/' + id + '/warmpeace-cards/apply',
    { line_ids, preview_hash, confirmed: true });

export type InvoiceSupplierOption = { code: string; name: string; download_strategy?: string; is_active?: boolean };
export async function getArchiveSuppliers(signal?: AbortSignal): Promise<InvoiceSupplierOption[]> {
  const value = await hubRequest<InvoiceSupplierOption[] | { suppliers?: InvoiceSupplierOption[]; items?: InvoiceSupplierOption[] }>('/api/suppliers', undefined, signal);
  return Array.isArray(value) ? value : value.suppliers || value.items || [];
}
export interface SupplierInvoiceDownloadResult {
  ok: boolean; downloaded: number; skipped: number; failed: number; errors?: string[];
  archive?: { status: 'completed' | 'attention' | 'pending' | 'disabled'; conflicts?: { source_key: string; code: string }[] };
}
export const downloadSupplierInvoices = (supplier: string) => hubRequest<SupplierInvoiceDownloadResult>(
  `/api/suppliers/${encodeURIComponent(supplier)}/invoices/refresh`, { method: 'POST' },
);
export const getInvoiceSupplierOptions = (signal?: AbortSignal) => hubRequest<{ code: string; name: string }[]>(`${base}/supplier-options`, undefined, signal);
export interface InvoiceMetadataChange {
  payment_needs_review?: boolean;
  expected_revision: number; invoice_number?: string | null; invoice_date?: string | null; due_date?: string | null;
  total_amount?: string | null; vat_rate?: string | null; vat_included?: boolean; notes?: string | null; currency?: string | null;
}
async function archiveMutation(path: string, method: string, body?: unknown) {
  const response = await fetch(path, hubFetchInit(path, {
    method, headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  }, hubAccessToken()));
  const result = await response.json();
  if (!response.ok) throw Object.assign(new CatalogApiError(result?.detail?.code || 'request_failed', typeof result?.detail === 'string' ? result.detail : result?.detail?.message || String(response.status)), { status: response.status, detail: result?.detail, knownUnapplied: result?.detail?.known_unapplied === true });
  return result;
}
export const updateArchivedInvoice = (id: number, body: InvoiceMetadataChange) => archiveMutation(`${base}/${id}`, 'PATCH', body);
export const deleteArchivedInvoice = (id: number) => archiveMutation(`${base}/${id}?delete_file=true`, 'DELETE');
export interface InvoicePaymentRequest {
  credit_id?: number; credit_revision?: number; credit_opening_paid_amount?: string;
  request_id: string; expected_revision: number; kind: 'payment' | 'refund'; amount: string;
  paid_at: string | null; note: string; method?: InvoicePaymentMethod; opening_paid_amount?: string;
}
export interface InvoiceReversalRequest { request_id: string; expected_revision: number; note: string }
export interface InvoicePaymentResult { invoice_id: number; request_id: string; payment_revision: number; finance: InvoiceFinance }
const record = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);
const revision = (value: unknown): value is number => Number.isSafeInteger(value) && Number(value) >= 0;
const decimal = (value: unknown): value is string => typeof value === 'string' && /^-?\d+\.\d{2}$/.test(value);
function paymentResult(value: unknown, id: number, requestId: string, expectedRevision: number): InvoicePaymentResult {
  const finance = record(value) ? value.finance : null;
  if (!record(value) || value.invoice_id !== id || value.request_id !== requestId
      || value.payment_revision !== expectedRevision + 1 || !record(finance)
      || finance.payment_revision !== value.payment_revision || !['unpaid', 'partial', 'paid'].includes(String(finance.status))
      || ![finance.gross_amount, finance.paid_amount, finance.outstanding_amount].every(decimal)
      || typeof finance.currency !== 'string' || !/^[A-Z]{3}$/.test(finance.currency)
      || typeof finance.is_overdue !== 'boolean' || finance.opening_required !== false
      || !Array.isArray(finance.payments) || !finance.payments.length || !finance.payments.every(payment =>
        record(payment) && revision(payment.id) && payment.id > 0 && decimal(payment.amount)
        && ['opening', 'payment', 'refund', 'reversal'].includes(String(payment.kind)) && payment.currency === finance.currency)) {
    throw new CatalogApiError('invoice_payment_response_invalid', 'Payment acknowledgment does not match the pending operation');
  }
  return value as unknown as InvoicePaymentResult;
}
export const addInvoicePayment = async (id: number, body: InvoicePaymentRequest) =>
  paymentResult(await hubRequest<unknown>(`${base}/${id}/payments`, body), id, body.request_id, body.expected_revision);
export const reverseInvoicePayment = async (id: number, paymentId: number, body: InvoiceReversalRequest) =>
  paymentResult(await hubRequest<unknown>(`${base}/${id}/payments/${paymentId}/reverse`, body), id, body.request_id, body.expected_revision);
export const getInvoicePaymentOperation = async (id: number, requestId: string, expectedRevision: number) =>
  paymentResult(await hubRequest<unknown>(`${base}/${id}/payment-operations/${encodeURIComponent(requestId)}`), id, requestId, expectedRevision);

export interface InvoiceBatchPaymentRequest { request_id: string; invoice_ids: number[]; paid_date: string | null; method?: InvoicePaymentMethod }
export interface InvoiceBatchPaymentResult {
  request_id: string; paid: { invoice_id: number; amount: string; currency: string }[];
  skipped: { invoice_id: number; reason: 'paid' | 'unavailable' | 'needs_review' | 'credit' }[];
}
function batchPaymentResult(value: InvoiceBatchPaymentResult, expected: InvoiceBatchPaymentRequest) {
  if (value?.request_id !== expected.request_id || !Array.isArray(value.paid) || !Array.isArray(value.skipped)) {
    throw new Error('Payment acknowledgment does not match the pending batch');
  }
  const ids = [...value.paid, ...value.skipped].map(row => row.invoice_id);
  if (ids.length !== expected.invoice_ids.length || new Set(ids).size !== ids.length || ids.some(id => !expected.invoice_ids.includes(id))) {
    throw new Error('Payment acknowledgment does not match the selected invoices');
  }
  return value;
}
export const addInvoiceBatchPayment = async (request: InvoiceBatchPaymentRequest) =>
  batchPaymentResult(await archiveMutation(`${base}/payments/batch`, 'POST', request), request);
export const getInvoiceBatchPayment = async (request: InvoiceBatchPaymentRequest) =>
  batchPaymentResult(await hubRequest<InvoiceBatchPaymentResult>(`${base}/payments/batch/${encodeURIComponent(request.request_id)}`), request);

export interface CreditCandidate { id: number; number: string; revision: number; available: string | null; opening_required?: boolean }
export const getCreditCandidates = (id: number, signal?: AbortSignal) =>
  hubRequest<CreditCandidate[]>(`${base}/${id}/offset-candidates?include_unverified=true`, undefined, signal);

export interface InvoiceChecklistRow {
  due_date?: string | null; document_type?: 'invoice' | 'credit_note'; paid?: string | null; outstanding?: string | null; settlement?: 'paid' | 'unpaid' | 'partial' | null;
  row: number; issuer: string; number: string; invoice_date: string | null; amount: string | null; currency: string | null;
  issue: string | null; raw?: string; invoice_id?: number | null;
}
export type InvoiceChecklistResult = Record<'found' | 'missing' | 'review', InvoiceChecklistRow[]>;
export const previewInvoiceChecklist = async (file: File, supplier = '') => {
  const path = `${base}/completeness/preview`;
  const body = new FormData();
  body.set('file', file);
  body.set('supplier_code', supplier);
  const response = await fetch(path, hubFetchInit(path, { method: 'POST', body }, hubAccessToken()));
  const value = await response.json();
  if (!response.ok) throw new CatalogApiError(value?.detail?.code || 'request_failed', String(response.status));
  return value as { rows: InvoiceChecklistRow[]; text?: string };
};
export const compareInvoiceChecklist = (date_from: string, date_to: string, rows: InvoiceChecklistRow[], supplier_code?: string) =>
  hubRequest<InvoiceChecklistResult>(`${base}/completeness/compare`, { date_from, date_to, rows, supplier_code });

export const registerChecklist = (date_from: string, date_to: string, rows: InvoiceChecklistRow[], supplier_code: string) =>
  hubRequest<InvoiceChecklistResult & {created: InvoiceChecklistRow[]}>(`${base}/completeness/register`,
    {date_from, date_to, rows, supplier_code});

export type InvoiceProcessingAction = 'process_without_stock' | 'reopen' | 'archive' | 'restore';
export interface InvoiceProcessingSnapshot {
  revision: number; status: 'unprocessed' | 'processed_without_stock' | 'receiving' | 'received';
  manual_status: 'unprocessed' | 'processed_without_stock'; archived: boolean; archived_at: string | null;
  receipts: { id: number; invoice_number: string; status: string; archived: boolean; received: boolean; reversed: boolean; posting_revision: number }[];
  stock_effect: false; payment_effect: false;
}
export interface InvoiceProcessingState extends InvoiceProcessingSnapshot {
  allowed_actions: InvoiceProcessingAction[];
  action_blockers: Partial<Record<InvoiceProcessingAction, string[]>>;
  history: { request_id: string; revision: number; action: InvoiceProcessingAction; note: string; actor: string;
    before_data: InvoiceProcessingSnapshot; after_data: InvoiceProcessingSnapshot; created_at: string }[];
}
export interface InvoiceProcessingPreviewRequest { action: InvoiceProcessingAction; expected_revision: number; note: string }
export interface InvoiceProcessingPreview {
  invoice_id: number; invoice_number: string | null; action: InvoiceProcessingAction; note: string; preview_hash: string;
  before: InvoiceProcessingSnapshot; after: InvoiceProcessingSnapshot; stock_effect: false; payment_effect: false;
}
export interface InvoiceProcessingApplyRequest extends InvoiceProcessingPreviewRequest { request_id: string; preview_hash: string; confirmed: true }
export interface InvoiceProcessingResult {
  invoice_id: number; request_id: string; action: InvoiceProcessingAction; processing_revision: number;
  processing: InvoiceProcessingSnapshot; stock_effect: false; payment_effect: false;
}
function processingSnapshot(value: unknown): value is InvoiceProcessingSnapshot {
  return record(value) && revision(value.revision)
    && ['unprocessed', 'processed_without_stock', 'receiving', 'received'].includes(String(value.status))
    && ['unprocessed', 'processed_without_stock'].includes(String(value.manual_status))
    && typeof value.archived === 'boolean' && (value.archived_at === null || typeof value.archived_at === 'string')
    && value.stock_effect === false && value.payment_effect === false && Array.isArray(value.receipts)
    && value.receipts.every(receipt => record(receipt) && revision(receipt.id) && receipt.id > 0
      && typeof receipt.invoice_number === 'string' && typeof receipt.status === 'string'
      && typeof receipt.archived === 'boolean' && typeof receipt.received === 'boolean' && typeof receipt.reversed === 'boolean'
      && revision(receipt.posting_revision));
}
function processingResult(value: unknown, id: number, requestId: string, expected: InvoiceProcessingPreviewRequest): InvoiceProcessingResult {
  if (!record(value) || value.invoice_id !== id || value.request_id !== requestId || value.action !== expected.action
      || value.processing_revision !== expected.expected_revision + 1 || !processingSnapshot(value.processing)
      || value.processing.revision !== value.processing_revision || value.stock_effect !== false || value.payment_effect !== false) {
    throw new CatalogApiError('invoice_processing_response_invalid', 'Processing acknowledgment does not match the pending operation');
  }
  return value as unknown as InvoiceProcessingResult;
}
export async function previewInvoiceProcessing(id: number, body: InvoiceProcessingPreviewRequest) {
  const value = await hubRequest<unknown>(`${base}/${id}/processing/preview`, body);
  if (!record(value) || value.invoice_id !== id || value.action !== body.action || value.note !== body.note
      || typeof value.preview_hash !== 'string' || !/^[0-9a-f]{64}$/.test(value.preview_hash)
      || !processingSnapshot(value.before) || !processingSnapshot(value.after)
      || value.before.revision !== body.expected_revision || value.after.revision !== body.expected_revision + 1
      || value.stock_effect !== false || value.payment_effect !== false) {
    throw new CatalogApiError('invoice_processing_response_invalid', 'Processing preview does not match this document and request');
  }
  return value as unknown as InvoiceProcessingPreview;
}
export const applyInvoiceProcessing = async (id: number, body: InvoiceProcessingApplyRequest) =>
  processingResult(await hubRequest<unknown>(`${base}/${id}/processing/apply`, body), id, body.request_id, body);
export const getInvoiceProcessingOperation = async (id: number, requestId: string, expected: InvoiceProcessingPreviewRequest) =>
  processingResult(await hubRequest<unknown>(`${base}/${id}/processing-operations/${encodeURIComponent(requestId)}`), id, requestId, expected);

/** Download through the same credential/session boundary as JSON calls. */
export function invoiceEvidence(invoice: ArchivedInvoice): InvoiceEvidence {
  if (invoice.evidence_state) return invoice.evidence_state;
  const parsed = invoice.is_parsed && invoice.items_count > 0;
  const pdf = invoice.invoice_pdf || (invoice.invoice_pdf === undefined && invoice.original_filename?.toLowerCase().endsWith('.pdf'));
  return pdf ? (parsed ? 'withLines' : 'originalOnly') : (parsed ? 'linesOnly' : 'headerOnly');
}
export function downloadSource(invoice: ArchivedInvoice) {
  const pdf = invoice.invoice_pdf;
  if (pdf?.kind === 'related') return downloadFileAt(`${base}/documents/related/${pdf.id}`, pdf.filename);
  if (pdf?.kind === 'print') return downloadInvoiceFile(invoice.id, pdf);
  return downloadInvoiceArchive(invoice.id);
}
export async function downloadInvoiceFile(invoice: number, file: { id: number; filename: string }) {
  return downloadFileAt(`${base}/${invoice}/files/${file.id}`, file.filename);
}
async function downloadFileAt(path: string, filename: string) {
  const response = await fetch(path, hubFetchInit(path, { method: 'GET' }, hubAccessToken()));
  if (!response.ok) throw new Error('Invoice attachment unavailable');
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function downloadInvoiceArchive(ids: number[] | number): Promise<void> {
  const batch = Array.isArray(ids), path = batch ? `${base}/export` : `${base}/${ids}/download`;
  const response = await fetch(path, hubFetchInit(path, batch ? {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ invoice_ids: ids }),
  } : undefined, hubAccessToken()));
  if (!response.ok) {
    const value = await response.json().catch(() => null);
    throw Object.assign(new CatalogApiError(value?.detail?.code || 'invoice_download_failed', value?.detail?.message || String(response.status)), { status: response.status });
  }
  const url = URL.createObjectURL(await response.blob());
  const disposition = response.headers.get('Content-Disposition') || '';
  const name = /filename="([^"\r\n]+)"/.exec(disposition)?.[1];
  const link = document.createElement('a'); link.href = url;
  link.download = name?.replace(/[\\/]/g, '_') || (batch ? 'invoice-archive.zip' : `invoice-${ids}`);
  document.body.append(link); link.click(); link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export interface ShopInvoiceSyncRequest { invoice_number?: string; date_from: string; date_to: string; page: number; offset: number; page_token?: string | null }
export type ShopInvoiceListParameter = 'creation_time_from' | 'creation_time_to' | 'page';
export interface ShopInvoiceSourceDiagnostic {
  upstream_status?: number | null; operation?: 'list' | 'pdf' | null;
  rejected_parameters?: ShopInvoiceListParameter[];
}
export interface ShopInvoiceSyncResult extends ShopInvoiceSourceDiagnostic {
  imported: number; unchanged: number; failed: number;
  items: { invoice_number: string; status: string; id?: number; error?: string }[];
  next: { page: number; offset: number; page_token?: string | null } | null; total_in_source: number; source_pages: number;
  stopped_error?: string | null; retry_after?: number | null;
}
export const syncShopInvoiceArchive = (shop: string, body: ShopInvoiceSyncRequest) =>
  hubRequest<ShopInvoiceSyncResult>(`${base}/sync/shop/${encodeURIComponent(shop)}`, body);
export interface SupplierInvoiceReconcileResult {
  supplier_code: string; scanned: number; created: number; existing: number;
  conflicts: { source_key: string; code: string }[]; next_after_key: string | null;
}
export const reconcileSupplierInvoiceArchive = (supplier: string, after: string | null = null) =>
  hubRequest<SupplierInvoiceReconcileResult>(`${base}/reconcile`, { supplier_code: supplier, after_key: after, limit: 100 });

export interface InvoiceArchiveStatus { items: { supplier_code: string; status: string; scanned: number;
  conflicts: { source_key: string | null; code: string }[]; uploads: { source_key: string | null; code?: string | null; status: string }[] }[] }
export const getInvoiceArchiveStatus = (signal?: AbortSignal) => hubRequest<InvoiceArchiveStatus>(`${base}/archive-status`, undefined, signal);

export type ProgressSource = 'owner' | 'b2b' | 'email' | 'combined';
export interface ProgressDocument {
  evidence_state?: InvoiceEvidence;
  id: number; number: string | null; date: string | null; credit: boolean; archived: boolean;
  possible_copy: boolean; state: 'header' | 'unavailable' | 'available';
}
export interface SupplierProgress {
  subject: string; code: string | null; name: string; aliases: string[]; service: boolean;
  card: 'pending' | 'database' | 'service' | 'active' | 'inactive' | 'error';
  documents: ProgressDocument[];
  evidence: null | {error: true} | {error?: false; csv: number; unlinked: number; numbers: string[]};
  check: null | {
    revision: number; through: string; checked: string; source: ProgressSource; expected: number; found: number;
    missing: string[]; review: {number: string; reason: string}[]; extra: number[];
  };
}
export interface StatementFill {
  preview_hash: string; skipped: string[]; applied: boolean;
  items: {id: number; number: string; restore: boolean; changes: {
    invoice_date?: string; due_date?: string; total_with_vat?: string; currency?: string;
  }}[];
}
export const fillFromStatement = (supplier_code: string, year: number, revision: number, preview_hash?: string) =>
  hubRequest<StatementFill>(`${base}/progress/fill/${preview_hash ? 'apply' : 'preview'}`,
    {supplier_code, year, revision, confirmed: !!preview_hash, preview_hash});
export interface ProgressStatement {
  subject: string; revision: number; source: ProgressSource;
  checklist: {supplier_code: string | null; date_from: string; date_to: string; rows: InvoiceChecklistRow[]};
}
export const invoiceProgress = (year: number, signal: AbortSignal) =>
  hubRequest<{year: number; items: SupplierProgress[]}>(`${base}/progress?year=${year}`, undefined, signal);
export const addProgressNames = (kind: 'goods' | 'service', names: {name: string; code: string | null; aliases: string[]}[]) =>
  hubRequest<{count: number}>(`${base}/progress/names`, {kind, names});
export const compareProgress = (body: ProgressStatement) =>
  hubRequest<InvoiceChecklistResult>(`${base}/progress/compare`, body);
export const saveProgress = (body: ProgressStatement) =>
  hubRequest<{revision: number}>(`${base}/progress/lists`, body);

export interface TotalOutdoorPreview {
  preview_hash: string; total: number; matched: number;
  items: Array<{ code: string; name: string; ean: string; brand: string; hub_sku: string; hub_name: string; count: number }>;
}
export interface TotalOutdoorReceipt { matched: number; linked: number; codes: number; skipped: number; replayed: boolean }
export const compareOutdoorDetails = (year: number, detail: string) =>
  hubRequest<TotalOutdoorPreview>(`${base}/progress/total-outdoor/preview`, {year, detail});
export const saveOutdoorDetails = (year: number, detail: string, preview_hash: string, codes: string[]) =>
  hubRequest<TotalOutdoorReceipt>(`${base}/progress/total-outdoor/apply`, {year, detail, preview_hash, codes, confirmed: true});

export type DuplicateFacts = {
  id: number | null; number: string | null; issued: string; due: string; total: string | null;
  currency: string | null; original: boolean;
};
export type DuplicateReview = {
  incoming: DuplicateFacts; existing: DuplicateFacts[]; proposal: string | null; exact: boolean; token?: string;
};
export interface RelatedDocument {
  id: number; kind: string; supplier_code: string | null; supplier_name: string | null;
  filename: string; reference_number: string | null; invoice_id: number | null;
}
export interface SupplierBalance {
  status: InvoicePaymentStatus; currency: string; outstanding: string | null; checked: string; source: 'b2b';
  comparison: 'match' | 'mismatch' | 'unknown';
}
export type DocumentOverview = { files: RelatedDocument[]; payments: Record<number, SupplierBalance> };
export function getDocumentOverview(ids: string, supplier: string, invoiceId?: number, signal?: AbortSignal) {
  const params = new URLSearchParams();
  if (invoiceId) params.set('invoice_id', String(invoiceId));
  if (supplier) params.set('supplier_code', supplier);
  if (ids) ids.split(',').forEach(id => params.append('ids', id));
  return hubRequest<DocumentOverview>(`${base}/documents/overview?${params}`, undefined, signal);
}
export const addRelatedDocument = (body: FormData) => hubUpload<{ id: number; replayed?: boolean }>(`${base}/documents/related`, body);
export const linkRelatedDocument = (file: number, invoice: number) =>
  hubRequest<{ id: number }>(`${base}/documents/related/${file}/link/${invoice}`, {});
export const downloadRelatedDocument = (file: RelatedDocument) => downloadFileAt(`${base}/documents/related/${file.id}`, file.filename);
