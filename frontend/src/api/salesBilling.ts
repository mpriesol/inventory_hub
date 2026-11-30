import { hubRequest } from './access';

const root = '/api/atomer-billing';

export interface BillingIssuer {
  name: string; street: string; city: string; postal_code: string; company_id: string;
  tax_id: string; vat_id: string; registry_entry: string; iban: string | null;
}
export interface BillingProfileInput {
  revision: number; issuer: BillingIssuer; series: string; first_serial: number; starts_on: string;
}
export interface BillingSettings extends Partial<BillingProfileInput> {
  revision: number; enabled: boolean; source_configured: boolean;
}
export type BillingBuyer = {name:string; street:string; postal_city:string; company_id:string|null; tax_id:string|null; vat_id:string|null};
export type BillingLineEdit = {position:number; description:string; quantity:string; unit_net:string; rate:5|19|23};
export type BillingDraftEdit = { reason:string; buyer?:BillingBuyer; lines?:BillingLineEdit[] };
export interface BillingPreviewInput { replacement?: {invoice_id:number; reason:string}; order_number: string; delivered_on: string; due_on: string; edits?:BillingDraftEdit }
export interface BillingPreview extends BillingPreviewInput {
  preview_hash: string; issued_on: string; currency: string; net: string; gross: string;
  customer_type: 'consumer' | 'business'; buyer: { lines: string[]; ids?:Record<string,string> }; has_proforma: boolean;
  lines: { position: number; description: string; kind:string; unit_net:string; quantity: string; net: string; gross: string; rate: string }[];
}
export interface BillingIssue extends BillingPreviewInput {
  link_to_order?:boolean;
  request_id: string; preview_hash: string; customer_type: 'consumer' | 'business'; delivered_and_advance_checked: true;
}
export interface BillingCredit { link_to_order?:boolean; request_id: string; reason: string; confirmed: true; lines?:{position:number;quantity:string}[] }
export interface BillingResult { invoice_id: number; number: string }

export const currentOrderInvoice = (order:string, signal?:AbortSignal) =>
  hubRequest<BillingResult | null>(root+'/orders/'+encodeURIComponent(order)+'/invoice',undefined,signal);
export const billingSettings = () => hubRequest<BillingSettings>(root + '/settings');
export const configureBilling = (body: BillingProfileInput) =>
  hubRequest<BillingSettings>(root + '/settings', body, undefined, 'PUT');
export const switchBilling = (revision: number, enabled: boolean, old_issuer_stopped: boolean) =>
  hubRequest<BillingSettings>(root + '/mode', { revision, enabled, old_issuer_stopped }, undefined, 'PUT');
export const billingPreview = (body: BillingPreviewInput) => hubRequest<BillingPreview>(root + '/preview', body);
export const issueBilling = (body: BillingIssue) => hubRequest<BillingResult>(root + '/issue', body);
export const creditBilling = (invoice: number, body: BillingCredit) =>
  hubRequest<BillingResult>(root + '/invoices/' + invoice + '/credit', body);
export const recoverBilling = (request: string) =>
  hubRequest<BillingResult>(root + '/operations/' + encodeURIComponent(request));

export interface CreditBalance {position:number; description:string; quantity:string; remaining:string; amount_remaining:string}
export const creditOptions = (invoice:number) => hubRequest<CreditBalance[]>(root+'/invoices/'+invoice+'/credit');
