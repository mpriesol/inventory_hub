import { hubRequest, hubUpload } from './access';

const base = '/api/atomer-inventory';

export interface InventoryProfile {
  supplier_code: string; supplier_name: string; warehouse_code: string | null;
  source_warehouse: string | null; brand: string | null; enabled: boolean; revision: number;
}
export interface InventoryProfileInput {
  warehouse_code: string; source_warehouse: string; brand: string | null; enabled: boolean;
}
export interface InventoryOptions {
  profiles: InventoryProfile[];
  warehouses: { code: string; name: string; is_default: boolean }[];
}
export interface InventoryRun {
  id: string; supplier_code: string; warehouse_code: string; source_warehouse: string; source_at: string;
  scope?: 'supplier' | 'all_linked'; source_run_id?: string | null; preview_hash: string; parts: number; completed_parts: number[]; counts: Record<string, number>;
  adopted: number; rejected: number; expired: boolean;
}
export type InventoryView = 'scope' | 'all' | 'ready' | 'unchanged' | 'blocked';
export interface InventoryRow {
  line: number; code: string; name: string; product_id: number | null; sku: string | null;
  source_quantity: string | null; quantity: string | null; hub_quantity: string | null;
  reserved: string | null; quarantined: string | null; status: string; reason: string | null;
  outcome: { status: 'adopted' | 'rejected'; error?: string; delta?: string } | null;
}
export interface InventoryPage extends InventoryRun { items: InventoryRow[]; total: number; offset: number; limit: number }

export const inventoryOptions = () => hubRequest<InventoryOptions>(base + '/options');
export const inventoryLatest = (supplier: string) => hubRequest<InventoryRun | null>(base + '/latest?supplier_code=' + encodeURIComponent(supplier));
export const inventoryProfile = (profile: InventoryProfile, value: InventoryProfileInput) =>
  hubRequest<InventoryProfile>(base + '/profiles/' + encodeURIComponent(profile.supplier_code),
    { ...value, expected_revision: profile.revision }, undefined, 'PUT');
export const inventoryPage = (id: string, view: InventoryView, offset: number) =>
  hubRequest<InventoryPage>(base + '/runs/' + encodeURIComponent(id) + `?view=${view}&offset=${offset}`);

export function inventoryPrepare(file: File, supplier: string, sourceAt: string, request: string) {
  const body = new FormData();
  body.append('file', file); body.append('supplier_code', supplier);
  body.append('source_at', sourceAt); body.append('request_id', request);
  return hubUpload<InventoryRun>(base + '/runs', body);
}

export const inventoryAllLinked = (id: string) =>
  hubRequest<InventoryRun>(base + '/runs/' + encodeURIComponent(id) + '/all-linked', {});

export async function inventoryAdopt(run: InventoryRun, part: number) {
  const result = await hubRequest<{ part: number }>(base + '/runs/' + encodeURIComponent(run.id) + '/adopt',
    { preview_hash: run.preview_hash, part, confirmed: true });
  if (result.part !== part) throw new Error('Unexpected inventory part');
}

export interface WarehouseAutomation {
  configured: boolean; revision: number; enabled: boolean; remote_warehouse_id?: number;
  prepared_at?: string | null; activatable?: boolean; last_checked_at?: string | null; last_error?: string | null;
  included?: number; omitted?: Record<string, number>; counts?: Record<string, number>;
  events?: { direction: 'inbound' | 'outbound'; source_id: string; document_id: string | null;
    code: string; status: string; reason: string | null }[];
}

const automationPath = (supplier: string) => base + '/automation/' + encodeURIComponent(supplier);
export const warehouseAutomation = (supplier: string) => hubRequest<WarehouseAutomation>(automationPath(supplier));
export const warehouseCredentials = (username: string, password: string) =>
  hubRequest<{ configured: boolean }>(base + '/automation/credentials', { username, password }, undefined, 'PUT');
export const warehousePreview = (supplier: string, run: string, id: number, revision: number, codes: string[]) =>
  hubRequest<WarehouseAutomation>(automationPath(supplier) + '/preview',
    { run_id: run, remote_warehouse_id: id, expected_revision: revision, codes });
export const warehouseToggle = (supplier: string, revision: number, enabled: boolean, confirmed = false) =>
  hubRequest<WarehouseAutomation>(automationPath(supplier), { expected_revision: revision, enabled, confirmed }, undefined, 'PUT');
