/* Real page and transport with synthetic data; no Atomer or production writes. */
const assert = require('node:assert/strict');
const fs = require('node:fs'), ts = require('typescript');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'https://hub.example.test/sync/atomer' });
global.window = dom.window; global.document = dom.window.document; global.sessionStorage = dom.window.sessionStorage;
Object.defineProperty(global, 'navigator', { value: dom.window.navigator, configurable: true });
global.FormData = dom.window.FormData; global.HTMLElement = dom.window.HTMLElement; global.IS_REACT_ACT_ENVIRONMENT = true;
for (const ext of ['.ts', '.tsx']) require.extensions[ext] = (module, filename) => module._compile(ts.transpileModule(
  fs.readFileSync(filename, 'utf8').replace(/import\.meta\.env/g, '{}'),
  { compilerOptions: { jsx: ts.JsxEmit.React, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, esModuleInterop: true } }).outputText, filename);
require.extensions['.css'] = () => {};
const React = require('react'), { act } = React, { createRoot } = require('react-dom/client');
const { Routes, Route, useLocation, MemoryRouter } = require('react-router-dom');
const i18n = require('../src/i18n/index.ts').default;
const { AtomerAvailabilityPage } = require('../src/pages/AtomerAvailabilityPage.tsx');
const { AtomerOrderExportsPanel } = require('../src/components/AtomerOrderExportsPanel');
const { AtomerInventoryPanel } = require('../src/components/AtomerInventoryPanel');
const { AtomerSourceSettings } = require('../src/components/AtomerSourceSettings');
const { unlockHub, setHubUser } = require('../src/api/access.ts');
const root = createRoot(document.getElementById('root'));
const tick = () => new Promise(resolve => setTimeout(resolve, 5));
const find = id => document.querySelector(`[data-testid="${id}"]`);
const required = id => { const element = find(id); assert(element, `${id} exists`); return element; };
const clone = value => JSON.parse(JSON.stringify(value));
const response = (value, status = 200) => ({ ok: status < 400, status, json: async () => clone(value) });
const batch = '33333333-3333-4333-8333-333333333333';
const cachedBatch = '33333333-3333-4333-8333-333333333334';
let options = { revision: 1, enabled: true, warehouse_code: 'main', source_configured: true, source_format: 'buyers', interval_seconds: 86400,
  last_started_at: null, last_completed_at: null, last_error: null, next_run_at: null,
  northfinder_feed_access: { revision: 0, enabled: false, path: '/api/atomer-feeds/northfinder/availability.csv' },
  admin_source_configured: false, admin_complete: false, admin_upload: null, warehouses: [{ code: 'main', name: 'Main warehouse' }] };
let loseCredentialResponse = false, copiedField;
let runs = [], createMode = 'ok', exportMode = 'ok', settingsMode = 'ok', editMode = 'ok', delayedRead, delayedDetail;
const calls = [], exportBodies = [], editBodies = [], configs = [], editResults = new Map();
const labels = ['SKLADOM', 'do 2 dní', 'do 3 dní', 'do 4 dní', 'do 5 dní', 'do 7 dní', 'overíme'];
const rows = [
  { code: 'PARENT', name: 'Family jacket', image: 'https://images.example.test/parent.jpg', kind: 'parent', parent_code: '', product_id: null, sku: null,
    current_visibility: false, current_availability: 'overíme', proposed_visibility: true, proposed_availability: 'overíme', qty_available: null, status: 'changed', reasons: [], manual_override: true },
  { code: 'VARIANT-M', name: 'Jacket M', image: 'https://images.example.test/variant.jpg', kind: 'variant', parent_code: 'PARENT', parent_name: 'Family jacket', parent_image: 'https://images.example.test/parent.jpg', product_id: 10, sku: 'BR-JACKET-M',
    current_visibility: false, current_availability: 'do 5 dní', proposed_visibility: true, proposed_availability: 'SKLADOM', qty_available: '2', status: 'changed', reasons: [] },
  { code: 'UNKNOWN', name: 'Unmatched product', image: null, kind: 'standalone', parent_code: '', product_id: null, sku: null,
    current_visibility: true, current_availability: 'overíme', proposed_visibility: true, proposed_availability: 'overíme', qty_available: null, status: 'unmatched', reasons: ['hub_product_missing'] },
];
function editable(row) { return row.manualAllowed || !['unmatched', 'blocked'].includes(row.status); }
function matches(row, filter) {
  const byView = { receipt: row.kind !== 'parent' || row.status !== 'context', changes: row.status === 'changed', issues: ['blocked', 'unmatched'].includes(row.status) || !!row.warnings?.length,
    unconfirmed: !!row.unconfirmed_export_at, source_issues: row.reasons.some(r => r.startsWith('source_')),
    supplier_issues: !!row.warnings?.includes('supplier_evidence_unknown') };
  return (filter.view === 'all' || !filter.view || byView[filter.view])
    && (!filter.search || [row.name, row.code, row.sku].join(' ').toLowerCase().includes(filter.search.toLowerCase()))
    && (!filter.kind || filter.kind === 'all' || row.kind === filter.kind)
    && (!filter.status || filter.status === 'all' || row.status === filter.status)
    && (filter.include_in_export === undefined || String(row.include_in_export !== false) === String(filter.include_in_export))
    && (filter.manual_override === undefined || String(!!row.manual_override) === String(filter.manual_override));
}
function detail(run, params) {
  const offset = Number(params.get('offset') || 0), filter = Object.fromEntries(params), view = params.get('view') || 'all';
  const all = clone(run.rows || rows), selected = all.filter(row => matches(row, filter));
  const parents = new Set(selected.map(row => row.parent_code).filter(Boolean));
  const filtered = all.filter(row => selected.includes(row) || view !== 'receipt' && row.kind === 'parent' && parents.has(row.code));
  if (params.get('direction') === 'desc') filtered.reverse();
  return { ...clone(run), rows: filtered.slice(offset, offset + 100).map(row => ({ ...row, matches_filter: selected.includes(row),
    editable: run.status === 'ready' && run.trigger !== 'daily' && editable(row), include_in_export: row.include_in_export !== false })),
    total: filtered.length, matched_total: selected.length, selectable_total: selected.filter(editable).length, offset, view,
    filter_options: { availability: labels }, availability_options: labels };
}
function ready(id, receiving = null) { return { id, status: 'ready', revision: 2, trigger: receiving ? 'receiving' : 'manual', receiving_batch_id: receiving,
  created_at: '2026-11-16T15:00:00Z', source_fetched_at: receiving ? new Date().toISOString() : '2026-11-16T15:00:01Z', source_sha256: 'a'.repeat(64), completed_at: null, error: null,
  summary: { total: 3, changed: 2, exportable: 2, blocked: 0, unmatched: 1, ...(receiving ? { quantity_exportable: 1, quantity_blocked: 1 } : {}) }, download_available: false, coverage: { kind: 'buyers_only', hidden_rows: 2, missing_parents: 0 }, warnings: [] }; }
let downloads = 0, orderDownloads = 0, loseOrderResponse = false;
const orderCalls = [], orderRuns = [], catalogUploads = [];
const orderSettings = { enabled:false, revision:0, next_run_at:null, checkpoint_at:null, paused_reason:null, credentials_configured:false, latest_run:null };
function orderEndpoint(path, body, method) {
  orderCalls.push({path, body, method});
  if (path.endsWith('/credentials')) {
    assert.equal(method, 'PUT'); assert.deepEqual(body, {username:'fixture',password:'private-test-input'});
    orderSettings.credentials_configured = true; return response({configured:true});
  }
  if (path.endsWith('/settings')) {
    if (method === 'PUT') {
      assert.equal(body.expected_revision, orderSettings.revision);
      orderSettings.enabled = body.enabled; orderSettings.revision++; orderSettings.paused_reason = null;
    }
    return response(orderSettings);
  }
  if (path.endsWith('/original')) {
    assert.equal(method,'GET');
    return {ok:true,blob:async()=>new Blob(['<orders/>'], {type:'application/xml'})};
  }
  const resource = new URL(path, dom.window.location.href);
  if (resource.pathname.endsWith('/comparison')) {
    const after = orderRuns.find(row => row.id === resource.pathname.split('/').at(-2));
    assert.equal(after.trigger,'after_import'); assert(after.receipt_run_id);
    return response({after_run_id:after.id,before_run_id:orderRuns.find(row=>row.trigger==='before_import').id,
      receipt_run_id:after.receipt_run_id,offset:0,limit:50,total:2,counts:{status_changed:1,not_observed_after:1},items:[
        {kind:'status_changed',order_number:'TEST-1',code:null,ean:null,before_quantity:null,after_quantity:null,before_state:'Nová',after_state:'Storno',reason:null},
        {kind:'not_observed_after',order_number:'TEST-3',code:null,ean:null,before_quantity:null,after_quantity:null,before_state:null,after_state:null,reason:null}]});
  }
  if (resource.pathname.endsWith('/items')) {
    const run = orderRuns.find(row => row.id === resource.pathname.split('/').at(-2));
    const filtered = resource.searchParams.get('code'), number = resource.searchParams.get('order_number');
    const all = [{order_number:'TEST-1',state:'Vyexpedovaná',line_ref:1,code:'AA-M',ean:'1234567890128',quantity:'2',issues:[]},
      {order_number:'TEST-2',state:'Storno',line_ref:1,code:'AA-L',ean:null,quantity:null,issues:['quantity_invalid']}];
    const items = all.filter(row => (!filtered || row.code === filtered) && (!number || row.order_number === number));
    return response({run_id:run.id,source_sha256:'a'.repeat(64),offset:0,limit:50,source_total:all.length,matched_total:items.length,
      issue_count:1,complete:false,items});
  }
  assert(resource.pathname.endsWith('/runs'));
  if (method === 'GET') {
    const scope = resource.searchParams.get('receipt_run_id');
    return response({items:scope ? orderRuns.filter(row=>row.receipt_run_id === scope) : orderRuns});
  }
  if (loseOrderResponse === 'before') { loseOrderResponse = false; throw new TypeError('Synthetic request did not arrive'); }
  let run = orderRuns.find(row => row.id === body.request_id);
  if (!run) {
    run = {id:body.request_id, status:'completed', trigger:body.trigger, window:body.window, receipt_run_id:body.receipt_run_id || null,
      date_from:'2026-11-15',date_to:'2026-11-16',timezone:'Europe/Bratislava',created_at:'2026-11-16T14:00:00Z',
      order_count:2,download_available:true,error:null};
    orderRuns.unshift(run);
  }
  if (loseOrderResponse) { loseOrderResponse = false; throw new TypeError('Synthetic lost response'); }
  return response(run);
}
global.URL.createObjectURL = () => 'blob:synthetic-download'; global.URL.revokeObjectURL = () => {};
dom.window.HTMLAnchorElement.prototype.click = function () { if (this.download.endsWith('.xml')) orderDownloads++; else if (this.download) downloads++; };
const invoiceStock = {
  id: '12121212-1212-4212-8212-121212121212', supplier_code: 'fixture', warehouse_code: 'main', source_warehouse: 'Fixture inventory',
  source_at: '2026-11-29T12:00:00Z', preview_hash: 'b'.repeat(64), parts: 2, completed_parts: [],
  counts: { ready: 51, negative_to_zero: 1 }, adopted: 0, rejected: 0, expired: false, offset: 0, limit: 50, total: 1,
  items: [{ line: 2, code: 'NF-M', name: 'Fixture', product_id: 5, sku: 'HUB-M', source_quantity: '-2', quantity: '0',
    hub_quantity: '4', status: 'ready', reason: null, outcome: null }],
};
const latestPageRead = () => calls.filter(call => call.method === 'GET' && call.path.includes('offset=')).at(-1)?.path || '';
const postedParts = [];
const allStock = { ...invoiceStock, id: 'ccc11212-1212-4212-8212-121212121212', scope: 'all_linked', source_run_id: invoiceStock.id };
const deliveryReports = new Map();
const warehouseStatus = { configured: true, revision: 2, enabled: true, counts: { outbound_uncertain: 1 }, events: [] };
let switchedToHub = false;
global.fetch = async (path, init = {}) => {
  if (path.startsWith('/api/receiving/batches/')) {
    const id = path.split('/').at(-1);
    return new Response(JSON.stringify({id, status:'completed', total_qty:'1', scans:[], invoices:[], blockers:[], items:[
      {title:'Jacket M', sku:'BR-JACKET-M', product_id:10, qty:'1', stock_quantity:'1', stock_unit:'pcs', warnings:[], shops:[]},
    ]}), {headers:{'Content-Type':'application/json'}});
  }
  const body = init.body && typeof init.body === 'string' ? JSON.parse(init.body) : undefined;
  const headers = new Headers(init.headers);
  assert.equal(init.credentials, 'same-origin'); assert.equal(init.cache, 'no-store'); assert.equal(init.redirect, 'error');
  assert.equal(headers.get('X-Hub-Request'), '1');
  if (path.startsWith('/api/atomer-order-exports/')) return orderEndpoint(path, body, init.method || 'GET');
  if (path.startsWith('/api/atomer-inventory/')) {
    if (path.endsWith('/automation/fixture')) {
      if (init.method === 'PUT') {
        assert.deepEqual(body, { expected_revision: 2, enabled: false, confirmed: false });
        warehouseStatus.enabled = false; warehouseStatus.revision++; switchedToHub = true;
      }
      return response(warehouseStatus);
    }
    if (path.endsWith('/options')) return response({ warehouses: options.warehouses, profiles: [{ supplier_code: 'fixture',
      supplier_name: 'Fixture supplier', warehouse_code: 'main', source_warehouse: 'Fixture inventory', brand: null, enabled: true, revision: 1 }] });
    if (path.includes('/latest?')) return response(invoiceStock);
    if (path.endsWith('/all-linked')) { assert.equal(init.method, 'POST'); return response(allStock); }
    if (path.includes(allStock.id)) return response(allStock);
    if (path.endsWith('/adopt')) {
      assert.deepEqual(body, { preview_hash: invoiceStock.preview_hash, part: postedParts.length, confirmed: true });
      postedParts.push(body.part); invoiceStock.completed_parts.push(body.part); invoiceStock.adopted += body.part ? 1 : 50;
      if (postedParts.length === 1) throw new TypeError('Synthetic lost response after commit');
      return response({ part: body.part });
    }
    return response(invoiceStock);
  }
  assert(path.startsWith('/api/atomer-availability/'), 'Only the local Atomer export API may be called');
  calls.push({ path, body, method: init.method || 'GET' });
  const url = new URL(path, dom.window.location.href);
  if (url.pathname.endsWith('/source/admin')) {
    assert.equal(init.method, 'POST');
    const file = init.body.get('file'), complete = init.body.get('complete');
    catalogUploads.push({name: file.name, complete});
    if (file.name === 'wrong.csv') return response({detail: {code:'atomer_availability_admin_availability_missing'}}, 422);
    return response({source_sha256:'a'.repeat(64), imported_at:'2026-11-30T10:00:00Z', complete:complete === 'true'});
  }
  if (url.pathname.endsWith('/delivery/settings')) return response({revision: 0, daily: false});
  if (url.pathname.endsWith('/delivery')) {
    if (init.method === 'POST') {
      assert(body.expected_revision >= 1);
      deliveryReports.set(url.pathname,{counts:{queued:1},issues:[]});
    }
    return response(deliveryReports.get(url.pathname) || {counts:{},issues:[]});
  }
  if (url.pathname.endsWith('/options')) {
    if (delayedRead) { const wait = delayedRead; delayedRead = null; return new Promise(resolve => { wait.resolve = () => resolve(response(options)); }); }
    return response(options);
  }
  if (url.pathname.endsWith('/northfinder-feed/access')) {
    assert.equal(init.method, 'POST');
    const current = options.northfinder_feed_access;
    assert.deepEqual(body, { expected_revision: current.revision, enabled: body.enabled });
    const revision = current.revision + 1;
    options.northfinder_feed_access = { revision, path: current.path, enabled: body.enabled };
    if (loseCredentialResponse) { loseCredentialResponse = false; throw new TypeError('Synthetic lost response'); }
    return response({ ...options.northfinder_feed_access, ...(body.enabled ? { username: 'only-feed', password: 'synthetic-feed-' + revision } : {}) });
  }
  if (url.pathname.endsWith('/configure')) {
    configs.push(body);
    if (settingsMode === 'lost') { settingsMode = 'ok'; throw new TypeError('Synthetic lost configuration response'); }
    options = { ...options, enabled: body.enabled, warehouse_code: body.warehouse_code, revision: options.revision + 1, source_configured: true };
    return response(options);
  }
  if (url.pathname.endsWith('/runs') && init.method === 'POST') {
    assert(body.request_id); const old = runs.find(run => run.id === body.request_id);
    const value = old || ready(body.request_id, body.receiving_batch_id || null);
    if (!old && body.use_saved_source) {
      value.uses_saved_source = true; value.source_fetched_at = options.saved_source_at;
      value.rows = [{...rows[0], status:'context'}, {...rows[1], status:'unchanged', qty_available:'1', receipt_quantity_status:'eligible'}];
      value.summary = {total:2, changed:0, exportable:0, blocked:0, unmatched:0, quantity_exportable:1};
    }
    if (!old) runs.unshift(value);
    if (createMode === 'lost') { createMode = 'ok'; throw new TypeError('Synthetic lost create response'); }
    return response(value);
  }
  if (url.pathname.endsWith('/runs')) {
    const scope = url.searchParams.get('receiving_batch_id');
    return response({ items: scope ? runs.filter(run => run.receiving_batch_id === scope) : runs });
  }
  const match = /^\/api\/atomer-availability\/runs\/([^/]+)(?:\/(opening|export|download|receipt-quantities|edit|edits\/[^/]+))?$/.exec(url.pathname);
  assert(match, path); const run = runs.find(item => item.id === match[1]);
  if (!run) return response({ detail: { code: 'atomer_availability_run_missing' } }, 404);
  if (match[2] === 'opening') {
    assert.equal(init.method, 'POST');
    assert.deepEqual(body, {expected_revision: run.revision});
    const openingId = crypto.randomUUID();
    options.opening = {id: openingId, warehouse_id: 1, source_run: run.id, codes: 3, labels: 3, cards: 2, saved_at: run.created_at, fiscal: null};
    const opening = {...ready(openingId), warehouse_id: 1, opening: options.opening, trigger: 'opening',
      summary: {total: 3, changed: 0, exportable: 0, blocked: 0, unmatched: 1, unconfirmed: 0}};
    runs.unshift(opening);
    return response(opening);
  }
  if (match[2]?.startsWith('edits/')) {
    const result = editResults.get(match[2].slice(6));
    return result ? response(result) : response({ detail: { code: 'atomer_availability_edit_missing', known_unapplied: true } }, 404);
  }
  if (match[2] === 'edit') {
    editBodies.push(clone(body));
    if (editMode === 'before') { editMode = 'ok'; throw new TypeError('Synthetic transport failed before commit'); }
    if (editMode === 'rejected') { editMode = 'ok'; return response({ detail: { code: 'availability_value_missing', known_unapplied: true } }, 422); }
    if (!editResults.has(body.request_id)) {
      assert.equal(body.expected_revision, run.revision); run.rows = clone(run.rows || rows);
      const selected = run.rows.filter(row => (body.selection.all_filtered ? matches(row, body.selection.filter) : body.selection.codes.includes(row.code)) && !body.selection.excluded_codes?.includes(row.code) && editable(row));
      for (const row of selected) {
        if ('visibility' in body.changes) row.proposed_visibility = body.changes.visibility;
        if ('availability' in body.changes) { assert(labels.includes(body.changes.availability)); row.proposed_availability = body.changes.availability; }
        if ('include_in_export' in body.changes) row.include_in_export = body.changes.include_in_export;
        if ('apply_to_every_export' in body.changes) row.apply_to_every_export = body.changes.apply_to_every_export;
        row.status = row.current_visibility !== row.proposed_visibility || row.current_availability !== row.proposed_availability ? 'changed' : 'unchanged';
      }
      run.revision++;
      run.summary.exportable = run.rows.filter(row => row.status === 'changed' && row.include_in_export !== false).length;
      editResults.set(body.request_id, { request_id: body.request_id, id: run.id, revision: run.revision, updated: selected.length, skipped: 0, skipped_persistent: 0 });
    }
    if (editMode === 'lost') { editMode = 'ok'; throw new TypeError('Synthetic lost edit response after commit'); }
    return response(editResults.get(body.request_id));
  }
  if (match[2] === 'receipt-quantities') {
    assert.equal(init.method, 'POST');
    assert.deepEqual(body, { expected_revision: run.revision, orders_reconciled: true, sales_paused: true });
    return { ok: true, blob: async () => new Blob(['synthetic quantities']) };
  }
  if (match[2] === 'download') { assert(run.download_available); return { ok: true, blob: async () => new Blob(['synthetic csv']) }; }
  if (match[2] === 'export') {
    exportBodies.push(clone(body));
    if (exportMode === 'rejected') { exportMode = 'ok'; return response({ detail: { code: 'atomer_availability_override_blocked', known_unapplied: true } }, 422); }
    if (run.status !== 'exported') {
      assert.equal(body.expected_revision, run.revision);
      run.status = 'exported'; run.revision++; run.download_available = true; run.completed_at = '2026-11-16T15:01:00Z';
    }
    if (exportMode === 'lost') { exportMode = 'ok'; throw new TypeError('Synthetic lost export response after commit'); }
    return response(run);
  }
  const preview = detail(run, url.searchParams);
  if (delayedDetail?.view === preview.view) { const wait = delayedDetail; delayedDetail = null; return new Promise(resolve => { wait.resolve = () => resolve(response(preview)); }); }
  return response(preview);
};
async function render(key, path = '/sync/atomer', screen = 'availability') {
  const panels = {availability: [AtomerAvailabilityPage, {}], orders: [AtomerOrderExportsPanel,{admin:true}],
    operator: [AtomerOrderExportsPanel,{admin:false}], orderConfig: [AtomerOrderExportsPanel,{admin:true,configure:true}],
    stock:[AtomerInventoryPanel,{admin:true}], source:[AtomerSourceSettings,{canConfigure:true}]};
  const [component, props] = panels[screen]; await act(async () => { root.render(React.createElement(MemoryRouter, { key, initialEntries: [path], future: { v7_startTransition: true, v7_relativeSplatPath: true } }, React.createElement(component, props))); await tick(); await tick(); }); }
async function click(id) { await act(async () => { const element = required(id); assert(!element.disabled, `${id} is enabled`); element.click(); await tick(); await tick(); }); }
async function editRow(code) { if (!find('atomer-visible-'+code)) await click('atomer-edit-'+code); }
async function input(id, value) { await act(async () => { const target = required(id), prototype = target.tagName === 'SELECT' ? dom.window.HTMLSelectElement.prototype : dom.window.HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(prototype, 'value').set.call(target, value); target.dispatchEvent(new dom.window.Event(target.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true })); await tick(); await tick(); }); }

(async () => {
  function Location() { const v=useLocation(); return React.createElement('output',null,v.pathname+v.search+v.hash); }
  await act(async()=>{ root.render(React.createElement(MemoryRouter,{initialEntries:['/sync/atomer?run=42#summary']},
    React.createElement(Routes,null,
      React.createElement(Route,{path:'/sync/atomer',element:React.createElement(require('../src/pages/XtrekWorkspace').LegacyAtomerRedirect)}),
      React.createElement(Route,{path:'/xtrek/availability',element:React.createElement(Location)})))); await tick(); });
  assert.equal(document.querySelector('output').textContent,'/xtrek/availability?run=42#summary');
  await render('locked'); assert.equal(calls.length, 0, 'Locked page does not read private data');
  assert.equal(orderCalls.length, 0);
  await act(async () => { unlockHub('synthetic-atomer-token'); await tick(); });
  await render('orders', '/xtrek/orders','orders');
  assert(required('atomer-order-today').disabled);
  await render('order-config','/settings/connections/atomer','orderConfig');
  assert.equal(required('atomer-order-secret').type,'password');
  await input('atomer-order-user','fixture'); await input('atomer-order-secret','private-test-input'); await click('atomer-order-save');
  assert.equal(required('atomer-order-secret').value,''); assert.equal(required('atomer-order-user').value,'');
  assert(!JSON.stringify([dom.window.localStorage,dom.window.sessionStorage]).includes('private-test-input'));
  assert.equal(orderCalls.filter(row=>row.method === 'POST').length,0,'Saving access does not start orders or change stock');
  await click('atomer-order-schedule'); assert(orderSettings.enabled);
  await render('configured-orders','/xtrek/orders','orders');
  await click('atomer-order-today'); assert.equal(orderRuns[0].window,'today');
  loseOrderResponse='before'; await click('atomer-order-changes');
  assert(required('atomer-order-retry')); const uncertainOrder=orderCalls.at(-1).body; assert.equal(uncertainOrder.window,'since_checkpoint');
  await render('recover-order-request','/xtrek/orders','orders'); assert(required('atomer-order-retry'), 'Reload keeps the rejected or unconfirmed request UUID');
  await click('atomer-order-retry'); assert.deepEqual(orderCalls.at(-1).body,uncertainOrder);
  assert.equal(orderRuns.length,2);
  loseOrderResponse='after'; await click('atomer-order-today');
  const queueCount = orderCalls.filter(call=>call.method==='POST').length;
  await click('atomer-order-refresh'); assert(!find('atomer-order-retry'));
  assert.equal(orderCalls.filter(call=>call.method==='POST').length,queueCount,'Recovery finds the completed run without issuing another export');
  await click('atomer-order-download-' + orderRuns[0].id); assert.equal(orderDownloads,1);
  orderSettings.paused_reason='atomer_orders_authentication_failed'; await click('atomer-order-refresh');
  assert(required('atomer-order-today').disabled);
  assert(required('atomer-orders').textContent.includes(i18n.t('atomerOrders.errors.atomer_orders_authentication_failed')));
  assert(!find('atomer-order-resume'),'Authentication failures lead to connection settings');
  await render('resume-settings','/settings/connections/atomer','orderConfig'); await click('atomer-order-resume');
  await render('resumed','/xtrek/orders','orders'); assert(!required('atomer-order-today').disabled);
  orderSettings.enabled = false;
  orderSettings.paused_reason = 'atomer_orders_unexpected_page';
  await click('atomer-order-refresh');
  assert(required('atomer-orders').textContent.includes(i18n.t('atomerOrders.errors.atomer_orders_unexpected_page')));
  assert.equal(required('atomer-order-resume').textContent, i18n.t('atomerOrders.resumeManual'));
  await click('atomer-order-resume');
  assert(!orderSettings.paused_reason && !orderSettings.enabled);
  assert(!required('atomer-order-today').disabled);
  await render('source','/settings/connections/atomer','source');
  assert.equal(required('atomer-feed-url').value, '');
  assert(!find('atomer-access-enable'),'Atomer cannot pull from Hub; no access-issuance form');
  await render('availability-actions');
  assert.equal(required('atomer-refresh').textContent, i18n.t('atomerAvailability.refreshView'));
  assert.equal(required('atomer-create').textContent, i18n.t('atomerAvailability.createPreview'));
  let changes = calls.filter(call => call.method === 'POST').length;
  await click('atomer-refresh');
  assert.equal(calls.filter(call => call.method === 'POST').length, changes, 'Refresh only reads Hub data');
  await render('receiving', `/sync/atomer?receiving_batch=${batch}`);
  assert(required('atomer-receipt-local').textContent.includes('Jacket M'));
  assert(required('atomer-receipt-summary').textContent.includes(i18n.t('atomerAvailability.receiptReceived', {quantity:'1'})));
  assert.equal(calls.filter(call => call.method === 'POST').length, changes, 'Received items render before preparing a catalogue preview');
  createMode = 'lost'; await click('atomer-create');
  const original = calls.findLast(call => call.method === 'POST' && call.path.endsWith('/runs'));
  assert.deepEqual(Object.keys(original.body).sort(), ['receiving_batch_id', 'request_id']);
  assert.equal(original.body.receiving_batch_id, batch, 'Receipt scope is passed without replacing its warehouse');
  assert(required('atomer-create').disabled, 'Unknown creation outcome prevents a new run');
  await click('atomer-recover-run');
  assert.equal(calls.filter(call => call.method === 'POST' && call.path.endsWith('/runs')).length, 1, 'Recovery reads the stored run without resubmitting');
  assert(required('atomer-coverage').textContent.includes('skrytých'));
  assert.equal(orderRuns.filter(row=>row.receipt_run_id).length,0,'Rendering a receipt does not POST an order export');
  await click('atomer-order-before');
  assert.equal(orderRuns[0].receipt_run_id,original.body.request_id);
  assert.equal(orderRuns[0].trigger,'before_import'); assert.equal(orderRuns[0].window,'since_checkpoint');
  assert.equal(required('receipt-orders-reconciled').checked,false,'A fetched order report is not evidence of stock reconciliation');
  const guide = required('receipt-orders-reconciled').closest('fieldset').querySelector('.atomer-receipt-guide');
  assert.equal(guide.querySelector('a').href, 'https://www.atomer.com/admin/index.php?modul=eshop-objednavky');
  assert(guide.textContent.includes('exportovať do XML') && guide.textContent.includes('vynechajte variant'));
  assert(required('atomer-receipt-quantities').disabled);
  await click('receipt-sales-paused');
  assert(required('atomer-receipt-quantities').disabled);
  await click('receipt-orders-reconciled'); await click('atomer-receipt-quantities');
  assert.equal(downloads, 1);
  assert(!orderRuns.some(row=>row.trigger === 'after_import'),'Downloading a quantity CSV does not claim it was imported');
  await click('atomer-order-after'); assert.equal(orderRuns[0].trigger,'after_import'); assert.equal(orderRuns[0].receipt_run_id,original.body.request_id);
  await click('atomer-order-compare-' + orderRuns[0].id);
  assert(required('atomer-order-comparison').textContent.includes('TEST-3')); assert(required('atomer-order-comparison').textContent.includes('Storno'));
  assert.equal(required('receipt-orders-reconciled').checked,false);
  assert(required('atomer-receipt-quantities').disabled, 'A second download requires renewed reconciliation');
  const tableRows = [...document.querySelectorAll('.atomer-table tbody tr')];
  assert(tableRows.findIndex(row => row.dataset.testid === 'atomer-row-PARENT') < tableRows.findIndex(row => row.dataset.testid === 'atomer-row-VARIANT-M'));
  assert.equal(required('atomer-row-VARIANT-M').querySelector('img').src, rows[1].image);
  assert(!find('atomer-persist-PARENT'), 'Parent context cannot persist a stock-card override');
  assert(required('atomer-row-PARENT').textContent.includes(i18n.t('atomerAvailability.edited')));
  assert(!required('atomer-row-PARENT').textContent.includes(i18n.t('atomerAvailability.manualOverride')), 'Draft-only parent edit is not described as a saved stock-card override');
  assert(!find('atomer-visible-VARIANT-M')); await editRow('VARIANT-M');
  assert.equal(required('atomer-availability-VARIANT-M').tagName, 'SELECT', 'Availability is chosen from the dictionary, not arbitrary text');
  assert.equal(required('atomer-view').value, 'receipt');
  await input('atomer-view', 'changes'); assert(!find('atomer-row-UNKNOWN'));
  await input('atomer-view', 'issues'); assert(!find('atomer-edit-UNKNOWN'));
  await input('atomer-view', 'changes');
  await click('atomer-include-VARIANT-M');
  assert.equal(required('atomer-visible-VARIANT-M').checked, true, 'Excluding an export row does not hide the product');
  assert.deepEqual(editBodies.at(-1).changes, { include_in_export: false });
  await click('atomer-include-VARIANT-M');
  await click('atomer-visible-VARIANT-M'); await input('atomer-availability-VARIANT-M', 'overíme'); await click('atomer-persist-VARIANT-M');
  await render('reload-edits', `/sync/atomer?receiving_batch=${batch}&run=${original.body.request_id}`);
  await editRow('VARIANT-M');
  assert.equal(required('atomer-visible-VARIANT-M').checked, false); assert.equal(required('atomer-availability-VARIANT-M').value, 'overíme');
  assert.equal(required('atomer-persist-VARIANT-M').checked, true, 'Persistent intent survives reload in server draft');
  const savedRevision = runs.find(run => run.id === original.body.request_id).revision;
  exportMode = 'lost'; await click('atomer-export');
  assert.deepEqual(exportBodies[0], { expected_revision: savedRevision, overrides: [] }, 'Export reuses durable edits across pages');
  assert(required('atomer-export').disabled); assert(!find('atomer-edit-VARIANT-M'));
  await click('atomer-recover-export'); assert.equal(exportBodies.length, 1); assert(required('atomer-download')); assert(!find('atomer-export'));
  assert(!find('atomer-edit-VARIANT-M'), 'Generated CSV is immutable');
  assert(document.body.textContent.includes('ručne do Atomeru')); await click('atomer-download'); assert.equal(downloads, 2);
  await click('atomer-tab-history'); assert(required('atomer-preview').hidden, 'CSV history is separate from the preview editor');
  await click('atomer-tab-preview'); assert(!required('atomer-preview').hidden);

  runs.unshift({ ...ready('f27d27ab-da35-4840-bd1c-000000000023'), status: 'exported', trigger: 'daily', download_available: true });
  await render('settings'); assert(find('atomer-preview') && !find('atomer-export'), 'The latest CSV opens read-only');
  await render('change-settings','/settings/connections/atomer','source');
  await input('atomer-feed-url', 'https://source.example.test/private-feed.xml'); settingsMode = 'lost'; await click('atomer-save-settings');
  assert(required('atomer-feed-url').disabled); await click('atomer-save-settings');
  assert.deepEqual(configs[0], configs[1]); assert.equal(required('atomer-feed-url').value, '');
  assert(!Object.values(sessionStorage).some(value => value.includes('private-feed.xml')));

  const uncertain = ready('44444444-4444-4444-8444-444444444444'); runs.unshift(uncertain);
  await render('uncertain-edit', `/sync/atomer?run=${uncertain.id}`);
  await editRow('VARIANT-M');
  editMode = 'lost'; await input('atomer-availability-VARIANT-M', 'do 3 dní');
  const editCount = editBodies.length;
  assert(required('atomer-export').disabled); assert(!find('atomer-edit-VARIANT-M'));
  await render('reload-uncertain-edit', `/sync/atomer?run=${uncertain.id}`);
  assert(required('atomer-export').disabled, 'Uncertain edit recovery survives browser reload');
  await click('atomer-recover-edit'); assert.equal(editBodies.length, editCount, 'Committed edit recovered by GET, not another POST');
  await editRow('VARIANT-M');
  assert.equal(required('atomer-availability-VARIANT-M').value, 'do 3 dní');
  editMode = 'before'; await input('atomer-availability-VARIANT-M', 'do 2 dní');
  const unsavedEdit = clone(editBodies.at(-1)); await click('atomer-recover-edit'); await click('atomer-retry-edit');
  assert.deepEqual(editBodies.at(-1), unsavedEdit, 'Only a confirmed absent edit retries with its exact UUID/payload');
  editMode = 'rejected'; await input('atomer-availability-VARIANT-M', 'do 7 dní');
  assert(!required('atomer-availability-VARIANT-M').disabled, 'Definite rejection permits correction');

  const changingFilter = ready('99999999-9999-4999-8999-999999999999');
  changingFilter.rows = ['A', 'B', 'C'].map(code => ({ ...clone(rows[1]), code, name: code, kind: 'standalone', parent_code: '',
    current_visibility: true, proposed_visibility: true }));
  changingFilter.summary = { total: 3, changed: 3, exportable: 3, blocked: 0, unmatched: 0 }; runs.unshift(changingFilter);
  await render('selection-filter-membership', `/sync/atomer?run=${changingFilter.id}`);
  await click('atomer-select-all'); await click('atomer-select-A');
  assert.equal(document.querySelector('.atomer-bulk strong').textContent, i18n.t('atomerAvailability.selectedCount', { count: 2 }));
  await editRow('A'); await input('atomer-availability-A', 'do 5 dní');
  assert(!find('atomer-row-A'), 'The excluded row leaves the changes filter after its edit');
  assert.equal(document.querySelector('.atomer-bulk strong').textContent, i18n.t('atomerAvailability.selectedCount', { count: 0 }), 'Confirmed edits clear the completed selection instead of subtracting stale exclusions');
  assert.equal(required('atomer-select-B').checked, false); assert(required('atomer-clear-selection').disabled);
  await click('atomer-select-all');
  assert.equal(document.querySelector('.atomer-bulk strong').textContent, i18n.t('atomerAvailability.selectedCount', { count: 2 }), 'Fresh selection uses the new full filtered total');
  assert(required('atomer-select-B').checked); assert(required('atomer-select-C').checked);

  const paged = ready('55555555-5555-4555-8555-555555555555');
  paged.rows = [{ ...clone(rows[0]), code: 'BIG', name: 'Large family', status: 'context' },
    ...Array.from({ length: 6002 }, (_, index) => ({ ...clone(rows[1]), code: `LEAF-${index}`, name: `Bulk variant ${index}`, parent_code: 'BIG', parent_name: 'Large family', product_id: index + 30 })),
    { ...clone(rows[1]), code: 'STABLE', name: 'Stable product', kind: 'standalone', parent_code: '', status: 'unchanged', current_availability: 'SKLADOM', current_visibility: true },
    { ...clone(rows[1]), code: 'BAD', name: 'Blocked item', parent_code: 'BIG', status: 'blocked', reasons: ['source_identity_invalid'] }];
  paged.summary = { total: 6005, changed: 6002, exportable: 6002, blocked: 1, unmatched: 0 }; runs.unshift(paged);
  await render('paged', `/sync/atomer?run=${paged.id}`);
  assert(!find('atomer-select-BIG'), 'Family context has no selection controls');
  await click('atomer-select-LEAF-0'); await click('atomer-next');
  assert(document.querySelector('.atomer-family-row').textContent.includes('Large family'));
  await click('atomer-select-LEAF-100'); await input('atomer-bulk-availability', 'do 7 dní'); await click('atomer-bulk-apply');
  assert.deepEqual(editBodies.at(-1).selection.codes, ['LEAF-0', 'LEAF-100'], 'Explicit selection survives pagination');
  assert(latestPageRead().includes('offset=100'), 'Saving row edits retains the current page');
  await input('atomer-search', 'Bulk'); await click('atomer-search-submit'); await input('atomer-sort', 'qty_available');
  assert(latestPageRead().includes('search=Bulk') && latestPageRead().includes('sort=qty_available'), 'Search and sorting are server-side');
  await click('atomer-select-all'); await click('atomer-select-LEAF-0');
  await input('atomer-bulk-availability', 'do 4 dní'); await input('atomer-bulk-visibility', 'false'); await click('atomer-bulk-persist'); await click('atomer-bulk-apply');
  const bulk = editBodies.at(-1);
  assert.equal(bulk.selection.all_filtered, true); assert.equal(bulk.selection.filter.search, 'Bulk');
  assert.deepEqual(bulk.selection.excluded_codes, ['LEAF-0']); assert(!bulk.selection.codes, 'Whole-result edit has no page or 5000-code cutoff');
  assert.equal(bulk.changes.apply_to_every_export, true);
  assert.equal(paged.rows.find(row => row.code === 'LEAF-6001').proposed_availability, 'do 4 dní', 'Bulk edit reaches later pages beyond 5000 rows');
  assert.equal(paged.rows.find(row => row.code === 'LEAF-0').proposed_availability, 'do 7 dní', 'Excluded row preserved');
  assert.equal(paged.rows.find(row => row.code === 'STABLE').proposed_visibility, true, 'Unmatched filter rows unchanged');
  await input('atomer-view', 'issues'); assert(latestPageRead().includes('offset=0'));
  await click('atomer-filters-toggle'); await click('atomer-reset-filters'); await input('atomer-view', 'issues');
  assert(required('atomer-row-BIG')); assert(required('atomer-row-BAD')); assert(!find('atomer-row-LEAF-0'));
  const staleFilter = { view: 'all' }; delayedDetail = staleFilter;
  await input('atomer-view', 'all'); await input('atomer-view', 'issues');
  await act(async () => { staleFilter.resolve(); await tick(); });
  assert.equal(required('atomer-view').value, 'issues'); assert(required('atomer-row-BAD')); assert(!find('atomer-row-STABLE'));
  await click('atomer-export'); assert.deepEqual(exportBodies.at(-1).overrides, []);

  const nativeTimeout = window.setTimeout, nativeClearTimeout = window.clearTimeout, polls = new Map(); let timerId = 100000;
  window.setTimeout = (callback, delay, ...args) => { if (delay !== 3000) return nativeTimeout.call(window, callback, delay, ...args); const id = ++timerId; polls.set(id, callback); return id; };
  window.clearTimeout = id => { if (!polls.delete(id)) nativeClearTimeout.call(window, id); };
  const poll = async () => { assert.equal(polls.size, 1); const [id, callback] = polls.entries().next().value; polls.delete(id); await act(async () => { callback(); await tick(); await tick(); }); };
  const daily = { ...ready('77777777-7777-4777-8777-777777777777'), trigger: 'daily', status: 'fetching' }; runs.unshift(daily);
  const writesBeforeDaily = calls.filter(call => call.method === 'POST').length;
  await render('daily-fetching', `/sync/atomer?run=${daily.id}`); daily.status = 'ready'; await poll();
  assert.equal(required('atomer-run-status').textContent, i18n.t('atomerAvailability.runStatus.exporting'));
  assert(!find('atomer-edit-VARIANT-M')); assert(!find('atomer-availability-VARIANT-M'));
  assert(!find('atomer-export')); assert(required('atomer-create').disabled); await poll();
  daily.status = 'exported'; daily.revision++; daily.download_available = true; await poll();
  assert(required('atomer-download')); assert.equal(polls.size, 0); assert.equal(calls.filter(call => call.method === 'POST').length, writesBeforeDaily);
  options.enabled = false; daily.status = 'ready'; daily.download_available = false;
  await render('daily-resume-disabled', `/sync/atomer?run=${daily.id}`); assert.equal(polls.size, 1);
  daily.status = 'failed'; daily.error = 'atomer_availability_source_changed'; await poll();
  assert.equal(polls.size, 0); assert(!find('atomer-export')); assert(!required('atomer-create').disabled);
  const manual = ready('88888888-8888-4888-8888-888888888888'); runs.unshift(manual);
  await render('manual-ready', `/sync/atomer?run=${manual.id}`); assert.equal(polls.size, 0);
  await editRow('VARIANT-M');
  assert(!required('atomer-visible-VARIANT-M').disabled); assert(!required('atomer-availability-VARIANT-M').disabled); assert(!required('atomer-export').disabled);
  window.setTimeout = nativeTimeout; window.clearTimeout = nativeClearTimeout;
  manual.rows = [{ ...clone(rows[1]), code: 'MANUAL-UNKNOWN', kind: 'standalone', parent_code: '', manualAllowed: true,
    status: 'blocked', reasons: ['stock_unconfirmed'], proposed_availability: 'do 5 dní', qty_available: null }];
  await render('manual-unknown-stock', `/sync/atomer?run=${manual.id}`); await input('atomer-view', 'issues');
  await editRow('MANUAL-UNKNOWN'); assert(!required('atomer-availability-MANUAL-UNKNOWN').disabled, 'Server-confirmed manual availability exception permits editing with unconfirmed stock');
  await input('atomer-availability-MANUAL-UNKNOWN', 'overíme');
  assert.equal(editBodies.at(-1).changes.availability, 'overíme');
  assert.equal(manual.rows[0].qty_available, null, 'Availability editing does not invent a confirmed zero quantity');
  await click('xtrek-send-changes');
  assert.equal(deliveryReports.get('/api/atomer-availability/runs/'+manual.id+'/delivery').counts.queued,1);
  const oldReceipt = runs.find(r => r.receiving_batch_id === batch);
  const beforeCatalog = () => calls.filter(c => c.method === 'POST' && c.path.endsWith('/runs')).length;
  const beforeFile = beforeCatalog();
  async function openCatalog() {
    await act(async () => { required('atomer-coverage').querySelector('button').click(); await tick(); });
  }
  async function chooseFile(name) {
    await act(async () => {
      const control = required('atomer-admin-file');
      Object.defineProperty(control, 'files', { configurable:true, value:[new dom.window.File(['test'],name,{type:'text/csv'})] });
      control.dispatchEvent(new dom.window.Event('change',{bubbles:true})); await tick();
    });
  }
  await render('manual-catalog', '/xtrek/availability?receiving_batch='+batch+'&run='+oldReceipt.id);
  await openCatalog();
  const sourceGuide = required('atomer-catalog-guide');
  assert.equal(sourceGuide.querySelector('a').href,'https://www.atomer.com/admin/index.php?modul=eshop-tovar-kategorie');
  assert(sourceGuide.textContent.includes('Exportovať všetko') && sourceGuide.textContent.includes('Stiahnuť súbor'));
  await chooseFile('wrong.csv'); await click('atomer-upload-admin');
  assert(sourceGuide.querySelector('[role=alert]').textContent.includes('Dodacia doba'));
  assert.equal(beforeCatalog(),beforeFile,'Rejected file does not replace the current receipt preview');
  await chooseFile('products.csv'); await click('atomer-file-complete'); await click('atomer-upload-admin');
  assert.deepEqual(catalogUploads.at(-1),{name:'products.csv',complete:'true'});
  assert.equal(beforeCatalog(),beforeFile+1);
  assert.equal(calls.filter(c => c.method === 'POST' && c.path.endsWith('/runs')).at(-1).body.receiving_batch_id,batch);
  assert(!find('atomer-catalog-guide'));
  options.admin_source_configured = true; options.admin_complete = true;
  await render('automatic-catalog','/xtrek/availability?run='+manual.id);
  assert(required('atomer-coverage').textContent.includes('Načítať zoznam z Atomeru'));
  await openCatalog();
  assert.equal(beforeCatalog(),beforeFile+2,'A configured source starts exactly one fresh preview');
  assert(!find('atomer-catalog-guide'));
  options.admin_source_configured = false; options.admin_complete = false;
  await render('stock','/xtrek/stock','stock');
  assert(required('atomer-inventory-adopt').disabled);
  await click('atomer-inventory-confirm'); await click('atomer-inventory-adopt');
  assert.deepEqual(postedParts, [0]); assert(required('atomer-inventory-adopt').disabled);
  await click('atomer-inventory-confirm'); await click('atomer-inventory-adopt');
  assert.deepEqual(postedParts, [0, 1]); assert(!find('atomer-inventory-adopt'));

  assert.equal(required('atomer-warehouse-mode').textContent, i18n.t('atomerWarehouse.active'));
  await click('atomer-warehouse-disable');
  assert(switchedToHub);
  assert.equal(required('atomer-warehouse-mode').textContent, i18n.t('atomerWarehouse.hubOnly'));
  assert(!find('atomer-warehouse-disable'));
  await click('atomer-inventory-all-linked');
  assert(document.querySelector('#warehouse').textContent.includes(i18n.t('atomerInventory.allLinkedScope')));
  assert.deepEqual(postedParts, [0, 1], 'A warehouse-wide comparison never posts stock on its own');
  const review = ready('fff11111-1111-4111-8111-111111111111');
  review.summary = {...review.summary, unconfirmed:1, pending_products:1, pending_linked:1, pending_availability:1, pending_visibility:0};
  review.rows = [rows[0], {...rows[1], current_availability:'overíme', proposed_availability:'do 5 dní',
    unconfirmed_export_at:'2026-11-15T12:00:00Z', unconfirmed_fields:{availability:'SKLADOM'}},
    {...rows[2], code:'BAD-CODE', reasons:['source_duplicate_code']},
    {...rows[2], code:'FEED', reasons:[], warnings:['supplier_evidence_unknown']}];
  review.coverage.source_blocked_rows = 1; review.warnings = ['supplier_evidence_unknown']; runs.unshift(review);
  await render('transfer-evidence','/xtrek/availability?run='+review.id);
  const noticeClick = async level => act(async () => { document.querySelector('.atomer-review-message.'+level+' button').click(); await tick(); });
  await noticeClick('pending');
  assert.equal(required('atomer-view').value,'unconfirmed');
  assert(required('atomer-row-VARIANT-M').textContent.includes('overíme → SKLADOM'), 'Shows the previous CSV target even after a draft edit');
  assert(required('atomer-row-VARIANT-M').textContent.includes(i18n.t('xtrek.linkedCard',{id:rows[1].product_id})));
  assert(required('atomer-row-PARENT').textContent.includes(i18n.t('xtrek.groupVariants')));
  await click('atomer-check-import-VARIANT-M'); assert(document.querySelector('dialog')?.textContent.includes('Import'));
  await act(async () => { document.querySelector('dialog button').click(); await tick(); });
  await noticeClick('block'); assert.equal(required('atomer-view').value,'source_issues'); assert(find('atomer-row-BAD-CODE')); assert(!find('atomer-row-FEED'));
  await noticeClick('info'); assert.equal(required('atomer-view').value,'supplier_issues'); assert(find('atomer-row-FEED')); assert(!find('atomer-row-BAD-CODE'));
  await act(async () => { setHubUser({ id: 20, username: 'operator', display_name: 'Operator', role: 'operator', active: true }); await tick(); });
  await render('staff-catalog', '/xtrek/availability?run='+manual.id);
  await openCatalog();
  assert(required('atomer-catalog-guide').textContent.includes('správcovi'));
  assert(!find('atomer-upload-admin'),'Operators can read the guide without changing the shared source');
  await click('atomer-close-catalog');
  await render('operator','/xtrek/orders','operator');
  assert(!find('atomer-order-settings')); assert(!document.querySelector('[data-testid^="atomer-order-download-"]'));
  assert(!required('atomer-order-changes').disabled,'An operator can obtain order counts and trigger checks');
  assert(!orderCalls.some(call => call.path.includes('/items?')), 'No order lines are read before an operator explicitly opens the review');
  await click('atomer-order-items-' + orderRuns[0].id);
  assert(required('atomer-order-items').textContent.includes('TEST-1'));
  assert(required('atomer-order-items').textContent.includes('Storno'));
  await input('atomer-order-filter', 'AA-M'); await click('atomer-order-search');
  assert(orderCalls.at(-1).path.includes('code=AA-M'));
  assert(required('atomer-order-items').textContent.includes('TEST-1')); assert(!required('atomer-order-items').textContent.includes('TEST-2'));
  await input('atomer-order-filter', ''); await input('atomer-order-number-filter', 'TEST-2'); await click('atomer-order-search');
  assert(orderCalls.at(-1).path.includes('order_number=TEST-2'));
  assert(required('atomer-order-items').textContent.includes('TEST-2')); assert(!required('atomer-order-items').textContent.includes('TEST-1'));
  await input('atomer-order-number-filter', 'TEST-MISSING'); await click('atomer-order-search');
  assert(required('atomer-order-items').textContent.includes(i18n.t('atomerOrders.orderMissingFromExport', {number:'TEST-MISSING'})));
  await act(async () => { setHubUser({id: 1, username: 'admin', display_name: 'Admin', role: 'admin', active: true}); await tick(); });
  const initial = ready(crypto.randomUUID());
  initial.coverage.kind = 'admin_complete'; runs.unshift(initial);
  await render('opening', '/sync/atomer?run=' + initial.id);
  await click('atomer-adopt-opening');
  assert.equal(required('atomer-run-status').textContent, i18n.t('xtrek.openingSaved'));
  assert(!find('atomer-export') && !find('atomer-adopt-opening'));
  assert(find('atomer-preview').textContent.includes(i18n.t('xtrek.noNewChanges')));
  options.saved_source_at = new Date(Date.now() - 45 * 60 * 1000).toISOString();
  const beforeCachedPreview = beforeCatalog(), beforeCachedOrders = orderCalls.filter(call => call.method === 'POST').length;
  await render('from-saved-source', '/xtrek/availability?receiving_batch=' + cachedBatch);
  assert.equal(beforeCatalog(), beforeCachedPreview + 1, 'Opening a receipt starts one local preview');
  const cachedRequest = calls.findLast(call => call.method === 'POST' && call.path.endsWith('/runs')).body;
  assert(cachedRequest.use_saved_source && cachedRequest.receiving_batch_id === cachedBatch);
  assert.equal(orderCalls.filter(call => call.method === 'POST').length, beforeCachedOrders);
  assert(required('atomer-last-source').textContent.includes(i18n.t('atomerAvailability.receiptLastSource', {date:''}).trim()));
  assert(required('atomer-row-VARIANT-M').textContent.includes('1'));
  assert(!find('atomer-row-PARENT'), 'An unchanged catalogue parent is context only');
  assert.equal(required('atomer-receipt-orders').open, false);
  assert(required('atomer-receipt-source-expired') && required('atomer-receipt-quantities').disabled);
  await click('atomer-create');
  const freshRequest = calls.findLast(call => call.method === 'POST' && call.path.endsWith('/runs')).body;
  assert(freshRequest.receiving_batch_id === cachedBatch && !freshRequest.use_saved_source, 'Fetching is an explicit separate action');
  const late = {}; delayedRead = late; await render('late-response');
  await act(async () => { setHubUser(null); await tick(); late.resolve(); await tick(); });
  assert(required('atomer-unlock')); assert(!find('atomer-preview')); assert(!find('atomer-feed-url'));
  await act(async () => { root.unmount(); await tick(); });
  const sk = JSON.parse(fs.readFileSync(require.resolve('../src/i18n/sk.json'), 'utf8')).atomerAvailability;
  const en = JSON.parse(fs.readFileSync(require.resolve('../src/i18n/en.json'), 'utf8')).atomerAvailability;
  const keys = (value, prefix = '') => Object.entries(value).flatMap(([key, item]) => typeof item === 'string' ? [`${prefix}${key}`] : keys(item, `${prefix}${key}.`));
  assert.deepEqual(keys(sk).sort(), keys(en).sort()); console.log('Atomer availability UI interactions passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
