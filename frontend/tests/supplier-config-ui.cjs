/* Supplier configuration round trips with synthetic API responses only. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const ts = require('typescript');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'https://hub.example.test/suppliers?edit=fixture' });
global.window = dom.window;
global.document = dom.window.document;
Object.defineProperty(global, 'navigator', { value: dom.window.navigator, configurable: true });
global.HTMLElement = dom.window.HTMLElement;
global.localStorage = dom.window.localStorage;
global.IS_REACT_ACT_ENVIRONMENT = true;
for (const ext of ['.ts', '.tsx']) require.extensions[ext] = (module, filename) => {
  module._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8').replace(/import\.meta\.env/g, '{}'), {
    compilerOptions: { jsx: ts.JsxEmit.React, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, esModuleInterop: true },
  }).outputText, filename);
};
require.extensions['.css'] = () => {};
require('../src/i18n/index.ts');
const React = require('react');
const { act } = React;
const { createRoot } = require('react-dom/client');
const { MemoryRouter } = require('react-router-dom');
const { SuppliersPage } = require('../src/pages/SuppliersPage.tsx');

const { SupplierReadinessPage } = require('../src/pages/SupplierReadinessPage.tsx');
const fixture = {
  name: 'Fixture supplier', is_active: true,
  product_prefix: 'TEST-', product_prefix_locked: true, product_prefix_lock_reason: 'used_for_product_identity',
  feeds: { current_key: 'products', sources: { products: { mode: 'remote', remote: { url: 'https://supplier.example.test/feed.xml', auth: { mode: 'none' } } } } },
  invoices: { layout: 'yearly', months_back_default: 3, download: { strategy: 'manual', web: { notes: 'Keep invoice settings' } } },
  adapter_settings: {
    currency: 'EUR', vat_rate: 23, custom: { retained: true },
    mapping: { invoice_to_canon: { name: 'ITEM_NAME' }, postprocess: { product_code_prefix: 'TEST-', unit_price_source: 'net' }, canon_to_upgates: { retained: true } },
  },
  extra_root_setting: { retained: true },
};
const original = structuredClone(fixture);
let stored = structuredClone(fixture);
let failSave = false;
let lockOnSave = false;
const writes = [];
const matchingCommands = [], assignmentCommands = [], portalCommands = [];
let matching = {id:0,state:'off',enabled:false,minutes:5,hours:24};
const offerReview = [];
const packRequests = [];
let finishReadiness, finishNextPage, failReport = false;
global.fetch = async (path, init = {}) => {
  const url = new URL(path, 'https://hub.example.test');
  let data;
  let status = 200;
  if (url.pathname === '/api/suppliers') data = [];
  else if (url.pathname === '/api/suppliers/fixture/purchase-packs') {
    if (!init.body) data = [];
    else {
      const arg = JSON.parse(init.body);
      packRequests.push(arg);
      data = { ...arg, id: arg.confirmed_product_id === 91 ? 7 : null, product_id: 91, sku: 'FI-1', name: 'Test' };
    }
  }
  else if (url.pathname === '/api/supplier-card-links/stock-review') {
    const arg = JSON.parse(init.body);
    offerReview.push(arg);
    data = arg.confirmed ? {saved:[{sku:'BLUE',code:'01',supplier:'fixture',brand:'Test'}]} : {rows:[
      {sku:'BLUE', reason:'ean', hash:'a'.repeat(64), new_brand:arg.fill_brand?'Test':undefined},
      {sku:'RED', reason:'conflict'}]};
  }
  else if (url.pathname === '/api/suppliers/readiness/matching') {
    if (init.method === 'POST') {
      const arg = JSON.parse(init.body);
      matchingCommands.push(arg);
      assert.equal(arg.expected, matching.id);
      if (arg.action === 'preview') {
        matching = {...matching, id:1, state:'ready', total:6, preview:'f'.repeat(64), stats:{fixture:{link:2,biketrek:1,proof:4,stock:3,unavailable:7}}};
      } else if (arg.action === 'enable') {
        matching = {...matching, id:2, state:'watching', enabled:true, linked:2, created:1, cumulative:{fixture:{saved_links:2,saved_cards:1}}};
      } else if (arg.action === 'stop') {
        matching = {...matching, state:'stopped', enabled:false};
      }
    }
    data = matching;
  }
  else if (url.pathname === '/api/suppliers/readiness/portals') {
    portalCommands.push(JSON.parse(init.body));
    data = {revision: 9};
  }
  else if (url.pathname === '/api/suppliers/readiness/brands') {
    assignmentCommands.push(JSON.parse(init.body));
    data = {revision: 8};
  }
  else if (url.pathname === '/api/suppliers/readiness') {
    assert.equal(init.method || 'GET', 'GET');
    const year = Number(url.searchParams.get('year'));
    const unknown = { total: null, linked: null, missing: null, as_of: null, source: 'unavailable' };
    if (!url.searchParams.has('cached') && year === 2024) {
      if (failReport) throw Error('offline');
      await new Promise(resolve => { finishReadiness = resolve; });
    }
    data = { year, snapshot: 'abc', as_of: '2026-02-01T11:00:00Z', unassigned: { xtrek: null, biketrek: 5 }, items: [
      { subject: 'goods:fixture', name: 'Acme', code: 'fixture', aliases: ['Example'], card: 'active',
        feed_configured: true, b2b_configured: false, formats: ['PDF'],
        invoices: { total: 3, parsed: year === 2024 ? 1 : 2, headers: 1, credits: 1 },
        availability: {source:'products'}, coverage: { cards: 9, linked_cards: 7, feed: { total: 12, linked: 9, missing: 3, excluded: {missing: 2}, preview: {candidate: 1, unresolved: 2}, source: 'catalog', as_of: '2024-01-02' },
          b2b: unknown, xtrek: unknown, xtrek_upgates: { ...unknown, linked: 2, source: 'hub_links' },
          biketrek: { total: 9, linked: 9, missing: 0, as_of: '2024-01-02', source: 'upgates_cache' } } },
      { subject: 'pending:1', name: 'Pending', code: null, aliases: [], card: 'pending',
        feed_configured: null, b2b_configured: null, formats: null, invoices: null, coverage: null },
    ] };
    data.portal_revision = 3;
    data.items[0].invoice_download = {status:'order', configured:false, checked:null};
    data.brand_assignments = {revision: 7, rules: {}};
    if (year === 2024) data.items[0].invoice_check = {source:'b2b', through:'2024-12-30', checked:'2024-12-31',
      complete:true, invoice_count:3, expected:4, found:4, review:0, extra:0, missing:0, undated:0};
    const coverage = data.items[0].coverage;
    coverage.feed.families = 3; coverage.biketrek.mapped = 7;
    coverage.card_split = {total:{parents:4,variants:5},linked:{parents:2,variants:5}};
    coverage.feed.split = {total:{parents:3,variants:9},linked:{parents:2,variants:7},missing:{parents:1,variants:2}};
    data.items[0].brands = [{name: 'North Peak', invoices: 1, coverage: data.items[0].coverage}];
    data.unassigned_brands = [
      {name: 'Brand; One', xtrek: null, biketrek: {total: 3, linked: 2}},
      {name: '=Example', xtrek: null, biketrek: {total: 1, linked: 0}},
      {name: '', xtrek: null, biketrek: {total: 1, linked: 1}},
    ];
    data.unassigned_brands[0].biketrek.split = {total:{parents:1,variants:2},linked:{parents:0,variants:2}};
    if (year === 2023) {
      data.items[0].code='gramino';
      coverage.feed = {...coverage.feed, missing:null, source:'catalog_partial'};
    }
    if (year === 2022) {
      data.items[0].code = 'tilak';
      data.items[0].brands[0].name = 'Tilak';
      data.items[0].coverage.xtrek = {...unknown, total:1, missing:1, source:'atomer_combined'};
      data.items[0].coverage.biketrek = {...unknown, total:9, missing:1, source:'upgates_cache'};
    }
  } else if (url.pathname.startsWith('/api/suppliers/readiness/cards/')) {
    const b = JSON.parse(init.body);
    assert(['gramino', 'tilak'].includes(b.supplier));
    assert.equal(b.snapshot,'abc');
    if (url.pathname.endsWith('/preview')) {
      assert(!b.confirmed);
      data={items:[{code:'00052',name:'A',hub_sku:'B',hub_name:'Item',brand:'Acme',ean:'4000000000006'}],preview_hash:'abc',total:1,checked:1};
      if (b.supplier === 'gramino') data.items[0].attributes = [{name:'Veľkosť',value:'XL'}];
      if (b.supplier === 'tilak') {
        assert.equal(b.brand,'Tilak');
        data.total = data.checked = 3;
        data.excluded = [{code:'123456',reason:'tilakCode'}];
        data.items = [{code:'TI-TEST-BLACK-L',name:'Tilak | Test L Black',brand:'Tilak',ean:'',bike_parent:'TI-TEST'},
          {code:'123',name:'Tilak | Test S Black',brand:'Tilak',ean:'',hub_sku:'T-Test-111-S'}];
      }
    } else {
      assert.deepEqual(b.codes,['00052']); assert.equal(b.preview_hash,'abc'); assert(b.confirmed);
      data={saved:1,skipped:0,replayed:false};
    }
  } else if (url.pathname === '/api/suppliers/readiness/gaps') {
    const tilak = url.searchParams.get('supplier') === 'tilak';
    if (url.searchParams.get('supplier') !== 'gramino') assert.equal(url.searchParams.get('brand'), tilak ? 'Tilak' : 'North Peak');
    assert((tilak ? ['xtrek','biketrek'] : ['feed']).includes(url.searchParams.get('source')));
    if (tilak) {
      data = { total:1, items:[{code:'TI-TEST-BLACK-L', name:'Tilak | Test L Black', ean:'', reason:'unresolved'}] };
    } else if (url.searchParams.get('offset') === '50') {
      await new Promise(resolve => { finishNextPage = resolve; });
      data = { total: 51, items: [{code: '00053', name: 'Peak L', ean: '', reason: 'unresolved'}] };
    } else {
      data = { total: 51, items: Array.from({length: 50}, (_, i) => ({
        code: String(i+3).padStart(5, '0'), name: 'Peak M', ean: '', reason: 'candidate', hub_sku: 'OLD-007'
      })) };
    }
  }
  else if (['/api/suppliers/fixture/config', '/api/suppliers/sloger/config', '/api/suppliers/husky/config', '/api/suppliers/ariga/config', '/api/suppliers/paul-lange/config'].includes(url.pathname)) {
    if (init.method === 'PUT') {
      const body = JSON.parse(init.body);
      writes.push(body);
      if (failSave) { status = 422; data = { detail: 'Synthetic save failure' }; }
      else {
        // Mimic the server's documented normalization and return authoritative state.
        const availability = body.adapter_settings?.availability || {};
        stored = { ...body, adapter_settings: { ...body.adapter_settings, availability: {
          ...availability,
          orderable: availability.orderable?.trim() || 'do 5 dní',
          unknown: availability.unknown?.trim() || 'overíme',
        } } };
        if (lockOnSave) stored = { ...stored, product_prefix: stored.adapter_settings.mapping.postprocess.product_code_prefix, product_prefix_locked: true, product_prefix_lock_reason: 'used_for_product_identity' };
        data = structuredClone(stored);
      }
    } else data = structuredClone(stored);
  } else if (url.pathname === '/api/suppliers/fixture/history') data = [{ version: 'older', timestamp: '2026-09-01T12:00:00Z', size_bytes: 100 }];
  else if (url.pathname === '/api/suppliers/fixture/restore/older') { status = 409; data = { detail: { code: 'supplier_prefix_locked', message: 'Prefix remains locked on restore' } }; }
  else throw new Error(`Unexpected endpoint: ${url.pathname}`);
  return { ok: status === 200, status, statusText: status === 200 ? 'OK' : 'Unprocessable Entity', headers: { get: () => 'application/json' }, json: async () => data, text: async () => JSON.stringify(data) };
};
const root = createRoot(document.getElementById('root'));
const button = text => [...document.querySelectorAll('button')].find(element => element.textContent.trim() === text);
const field = key => document.getElementById(`supplier-availability-${key}`);
const tick = () => new Promise(resolve => setTimeout(resolve, 5));
async function mount(key, supplier = 'fixture') {
  await act(async () => { root.render(React.createElement(MemoryRouter, { key, initialEntries: [`/suppliers?edit=${supplier}`] }, React.createElement(SuppliersPage))); await tick(); });
}
async function click(element) {
  assert(element, 'Expected UI control');
  await act(async () => { element.click(); await tick(); });
}
async function input(element, value) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(element.tagName === 'SELECT' ? dom.window.HTMLSelectElement.prototype : element.tagName === 'TEXTAREA' ? dom.window.HTMLTextAreaElement.prototype : dom.window.HTMLInputElement.prototype, 'value').set.call(element, value);
    element.dispatchEvent(new dom.window.Event(element.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }));
    await tick();
  });
}

(async () => {
  await mount('packs');
  await click(button('Balenia'));
  const packFields = () => document.querySelectorAll('section[aria-label="Balenia"] input');
  await input(packFields()[0], '5901234123457');
  await input(packFields()[2], '4006381333931');
  await input(packFields()[3], '10');
  await click(button('Overiť kartu'));
  assert.equal(packRequests[0].confirmed_product_id, undefined);
  assert(document.body.textContent.includes('FI-1'));
  await input(packFields()[3], '12');
  assert(!button('Potvrdiť a uložiť väzbu'), 'Editing the count invalidates the first preview');
  await click(button('Overiť kartu'));
  await click(button('Potvrdiť a uložiť väzbu'));
  assert.equal(packRequests[2].confirmed_product_id, 91);
  assert.equal(packRequests[2].pieces, 12);
  await input(packFields()[5], '3');
  assert(document.body.textContent.includes('3 × 12 ks = 36 ks'));
  assert.equal(writes.length, 0, 'Pack changes are separate from supplier configuration');

  await mount('legacy');
  assert.equal(field('orderable').value, 'do 5 dní', 'A legacy supplier without availability uses the default lead time');
  assert.equal(field('unknown').value, 'overíme');
  assert.equal(field('orderable').maxLength, 100);
  assert.equal(button('Uložiť').disabled, true, 'Opening the editor does not manufacture unsaved changes');
  assert.equal(writes.length, 0);
  assert(document.getElementById('supplier-product-prefix').disabled, 'Server-owned prefix lock disables the form');

  await input(field('orderable'), 'do 7 dní');
  await input(field('unknown'), 'overíme u dodávateľa');
  await click(button('JSON'));
  const jsonDraft = JSON.parse(document.querySelector('textarea').value);
  assert.deepEqual(jsonDraft.adapter_settings.availability, { orderable: 'do 7 dní', unknown: 'overíme u dodávateľa' }, 'JSON and form use the same config draft');
  await click(button('Obecné'));
  await click(button('Uložiť'));
  const expected = structuredClone(fixture);
  expected.adapter_settings.availability = { orderable: 'do 7 dní', unknown: 'overíme u dodávateľa' };
  assert.deepEqual(writes[0], expected, 'Saving availability preserves unrelated root, feed, invoice and adapter settings');
  assert.deepEqual(fixture, original, 'Editing does not mutate the original response fixture');
  assert.equal(button('Uložiť').disabled, true);

  await mount('saved');
  assert.equal(field('orderable').value, 'do 7 dní', 'The saved supplier override survives reopening');
  assert.equal(field('unknown').value, 'overíme u dodávateľa');
  await input(field('orderable'), '   ');
  await input(field('unknown'), '');
  await click(button('Uložiť'));
  assert.equal(field('orderable').value, 'do 5 dní', 'The editor displays the normalized API response after saving blank values');
  assert.equal(field('unknown').value, 'overíme');
  assert.equal(button('Uložiť').disabled, true);

  stored.adapter_settings.availability.retained_extension = { mode: 'fixture' };
  await mount('nested-extension');
  await input(field('orderable'), 'do 8 dní');
  failSave = true;
  await click(button('Uložiť'));
  assert.equal(field('orderable').value, 'do 8 dní', 'Failed saves keep the draft');
  assert.equal(button('Uložiť').disabled, false, 'Failed saves remain retryable');
  assert(document.body.textContent.includes('Synthetic save failure'));
  assert.equal(stored.adapter_settings.availability.orderable, 'do 5 dní');
  failSave = false;
  await click(button('Uložiť'));
  assert.deepEqual(writes.at(-1).adapter_settings.availability.retained_extension, { mode: 'fixture' }, 'Unknown nested availability settings survive edits');
  assert.equal(stored.adapter_settings.availability.orderable, 'do 8 dní');
  assert.equal(stored.adapter_settings.availability.unknown, 'overíme');

  await click(button('JSON'));
  let draft = JSON.parse(document.querySelector('textarea').value);
  draft.product_prefix_locked = false;
  draft.adapter_settings.mapping.postprocess.product_code_prefix = 'FORGED-';
  const beforeTamper = writes.length;
  await input(document.querySelector('textarea'), JSON.stringify(draft));
  assert(button('Uložiť').disabled, 'JSON prefix changes cannot bypass the server lock metadata');
  assert(document.body.textContent.includes('Prefix je uzamknutý'));
  await click(button('Formátovať'));
  assert(button('Uložiť').disabled, 'Formatting invalid identity changes does not re-enable saving');
  await click(button('Obecné'));
  assert(document.getElementById('supplier-product-prefix').disabled);
  assert.equal(document.getElementById('supplier-product-prefix').value, 'TEST-');
  assert.equal(writes.length, beforeTamper);

  await click(button('JSON'));
  draft = JSON.parse(document.querySelector('textarea').value);
  draft.product_prefix_locked = false;
  draft.name = 'Edited supplier';
  await input(document.querySelector('textarea'), JSON.stringify(draft));
  assert.equal(JSON.parse(document.querySelector('textarea').value).product_prefix_locked, true, 'JSON cannot forge editable server metadata');
  await click(button('Uložiť'));
  assert.equal(writes.at(-1).product_prefix_locked, true);
  assert.equal(stored.name, 'Edited supplier');

  global.confirm = () => true;
  await click(button('História')); await click([...document.querySelectorAll('button')].filter(element => element.textContent.trim() === 'Obnoviť').at(-1));
  assert(document.body.textContent.includes('Prefix remains locked on restore'), 'A restore lock rejection remains visible');
  await click(button('Obecné')); assert(document.getElementById('supplier-product-prefix').disabled);

  stored.product_prefix_locked = false; stored.product_prefix_lock_reason = null;
  await mount('unused-prefix');
  assert(!document.getElementById('supplier-product-prefix').disabled, 'Only a confirmed unused prefix is editable');
  await input(document.getElementById('supplier-product-prefix'), 'NEW-');
  lockOnSave = true;
  await click(button('Uložiť'));
  assert.equal(writes.at(-1).adapter_settings.mapping.postprocess.product_code_prefix, 'NEW-');
  assert(document.getElementById('supplier-product-prefix').disabled, 'Authoritative lock returned by save takes effect immediately');

  stored.adapter_settings.price_coefficients = Object.fromEntries(Array.from({ length: 37 }, (_, i) => [`Brand ${i + 1}`, 1]));
  stored.adapter_settings.price_coefficients['Brand & Wheel'] = 1;
  stored.feeds.sources.products.remote = { ...stored.feeds.sources.products.remote, url: '', urls: Array.from({ length: 38 }, (_, i) => `https://supplier.example.test/brand-${i + 1}.xml`) };
  const beforePrices = structuredClone(stored);
  await mount('sloger-prices', 'sloger');
  await click(button('Ceny'));
  assert.equal(document.querySelectorAll('[data-price-brand]').length, 38, 'Every configured brand is editable');
  assert.equal(button('Uložiť').disabled, true, 'Opening price settings does not modify the config');
  const coefficient = () => document.getElementById('supplier-price-coefficient-Brand%20%26%20Wheel');
  await input(coefficient(), '0.95');
  await click(button('JSON'));
  assert.equal(JSON.parse(document.querySelector('textarea').value).adapter_settings.price_coefficients['Brand & Wheel'], '0.95', 'The price form and JSON share one decimal-preserving draft');
  await click(button('Ceny'));
  await input(coefficient(), '0');
  assert(button('Uložiť').disabled, 'A zero coefficient cannot be saved');
  assert.equal(coefficient().getAttribute('aria-invalid'), 'true');
  await click(button('Obecné'));
  assert(button('Uložiť').disabled, 'Switching tabs cannot bypass invalid price coefficients');
  await click(button('Ceny'));
  await input(coefficient(), '');
  assert(button('Uložiť').disabled, 'An unfinished numeric edit cannot become a zero/default coefficient');
  await input(coefficient(), '0.95');
  await input(document.getElementById('supplier-price-new-brand'), ' brand & wheel ');
  assert(button('Pridať s koeficientom 1').disabled, 'Brand matching is case-insensitive and trims whitespace');
  await input(document.getElementById('supplier-price-new-brand'), 'new brand');
  await click(button('Pridať s koeficientom 1'));
  assert.equal(document.getElementById('supplier-price-coefficient-NEW%20BRAND').value, '1');
  await click(button('Uložiť'));
  const expectedPrices = structuredClone(beforePrices);
  expectedPrices.adapter_settings.price_coefficients['Brand & Wheel'] = '0.95';
  expectedPrices.adapter_settings.price_coefficients['NEW BRAND'] = 1;
  assert.deepEqual(writes.at(-1), expectedPrices, 'Editing brand coefficients preserves feeds, purchase settings and unrelated config');
  await mount('sloger-prices-saved', 'sloger');
  await click(button('Ceny'));
  assert.equal(coefficient().value, '0.95', 'Saved brand coefficients survive reopening');
  await click(button('JSON'));
  draft = JSON.parse(document.querySelector('textarea').value);
  draft.adapter_settings.price_coefficients['Brand & Wheel'] = 'Infinity';
  await input(document.querySelector('textarea'), JSON.stringify(draft));
  assert(button('Uložiť').disabled, 'JSON edits cannot bypass finite positive coefficient validation');
  draft.adapter_settings.price_coefficients['Brand & Wheel'] = '0.95';
  await input(document.querySelector('textarea'), JSON.stringify(draft));

  await click(button('Feedy'));
  const urlsField = document.getElementById('supplier-sloger-feed-urls');
  assert.equal(urlsField.value.split('\n').length, 38, 'All brand listing URLs are visible in Sloger settings');
  urlsField.focus();
  await input(urlsField, `${urlsField.value}\n`);
  assert.equal(document.activeElement, urlsField, 'Typing a newline preserves focus and the trailing line');
  assert(urlsField.value.endsWith('\n'));
  await input(urlsField, `${urlsField.value}https://supplier.example.test/new-brand.xml\n`);
  await click(button('Obecné'));
  await click(button('Uložiť'));
  assert.deepEqual(writes.at(-1).feeds.sources.products.remote.urls, [...beforePrices.feeds.sources.products.remote.urls, 'https://supplier.example.test/new-brand.xml'], 'Multiline URLs are saved without blank lines and survive switching tabs');
  assert.equal(writes.at(-1).feeds.sources.products.remote.url, '');
  assert.deepEqual(writes.at(-1).adapter_settings, expectedPrices.adapter_settings);
  await mount('other-supplier-feeds');
  await click(button('Feedy'));
  assert.equal(document.getElementById('supplier-sloger-feed-urls'), null, 'Other suppliers keep the existing single-URL editor');
  await click(button('Obecné'));
  const beforeDefault = structuredClone(stored);
  await input(document.getElementById('supplier-default-shop'), 'xtrek');
  await click(button('Uložiť'));
  assert.deepEqual(writes.at(-1), {...beforeDefault, default_shop:'xtrek'}, 'The supplier default shop is saved independently of pricing and feed settings');
  await mount('default-shop-saved');
  assert.equal(document.getElementById('supplier-default-shop').value, 'xtrek', 'The saved supplier default survives reopening');
  stored = structuredClone(original);
  stored.feeds.sources.products.remote = { url: '', url_configured: true, method: 'GET',
    auth: { mode: 'basic', basic_user: 'fixture-user', basic_pass: '', basic_pass_configured: true } };
  await mount('redacted-credentials');
  assert(document.body.textContent.includes('Uložené heslá, kľúče a odkazy na feedy sú skryté.'));
  await click(button('Feedy'));
  assert.equal(document.querySelectorAll('input[placeholder="Uložené - ponechať bez zmeny"]').length, 2, 'Configured URL and password show saved placeholders without exposing values');
  assert.equal(document.querySelector('input[type="password"]').value, '');
  assert(button('Uložiť').disabled, 'Redacted secrets do not manufacture unsaved changes');
  await click(button('Obecné'));
  await input(field('orderable'), 'do 8 dní');
  await click(button('Uložiť'));
  assert.equal(writes.at(-1).feeds.sources.products.remote.auth.basic_pass, '', 'Unchanged redacted secret stays empty for server-side preservation');
  assert.equal(writes.at(-1).feeds.sources.products.remote.url_configured, true);
  stored = structuredClone(original);
  stored.feeds = {current_key:'',sources:{}};
  stored.adapter_settings.husky = { b2b_enabled:false, password:'', password_configured:true };
  await mount('husky-connector', 'husky');
  const husky = key => document.querySelector(`[data-testid="husky-${key}"]`);
  assert(husky('connector'));
  assert.equal(husky('password').type,'password');
  assert.equal(husky('password').value,'');
  assert.equal(husky('price-basis').labels.length, 1, 'The price basis retains its accessible label beside the help button');
  assert(!husky('price-basis').labels[0].querySelector('button'));
  await click(husky('setup'));
  await input(husky('username'),'synthetic-login');
  await input(husky('password'),'synthetic-password');
  await input(husky('price-basis'),'net');
  await click(husky('enabled'));
  await click(button('Uložiť'));
  assert.equal(writes.at(-1).feeds.sources.products.remote.url,'https://www.huskysk.sk/feed/partners.xml');
  assert.equal(writes.at(-1).feeds.sources.stock.remote.url,'https://www.huskysk.sk/data/partners/Katalog_export.xml');
  assert.equal(writes.at(-1).adapter_settings.husky.b2b_enabled,true);
  assert.equal(writes.at(-1).adapter_settings.husky.purchase_price_basis,'net');
  assert.deepEqual(writes.at(-1).invoices,original.invoices);
  stored.feeds.sources.products.remote = {...stored.feeds.sources.products.remote,url:'',url_configured:true};
  await mount('husky-keep-existing','husky');
  await click(husky('setup'));
  await click(button('JSON'));
  assert.equal(JSON.parse(document.querySelector('textarea').value).feeds.sources.products.remote.url,'', 'Setup never overwrites a protected existing source');
  assert(![...document.querySelectorAll('option')].some(option => option.value === 'ariga-b2b'), 'Other suppliers cannot select the ARIGA connector');
  stored = structuredClone(original);
  stored.feeds = { current_key: '', sources: {} };
  await mount('ariga-b2b', 'ariga');
  await click(button('Feedy'));
  const sourceMode = document.querySelector('select[aria-label="Zdroj produktov ARIGA"]');
  await input(sourceMode, 'ariga-b2b');
  const email = document.getElementById('ariga-b2b-username');
  const password = document.getElementById('ariga-b2b-password');
  email.focus();
  await input(email, 'fixture@example.test');
  assert.equal(document.activeElement, email, 'Typing does not remount the credentials form');
  await input(password, 'synthetic-password');
  assert.equal(password.type, 'password');
  await click(button('Uložiť'));
  assert.equal(writes.at(-1).feeds.current_key, 'products');
  assert.equal(writes.at(-1).feeds.sources.products.mode, 'ariga-b2b');
  assert.equal(writes.at(-1).feeds.sources.products.remote.auth.password, 'synthetic-password');
  assert.deepEqual(writes.at(-1).invoices, original.invoices);
  assert.deepEqual(writes.at(-1).adapter_settings.mapping, original.adapter_settings.mapping);
  stored.feeds.sources.products.remote.auth.password = '';
  stored.feeds.sources.products.remote.auth.password_configured = true;
  await mount('ariga-b2b-saved', 'ariga');
  await click(button('Feedy'));
  assert.equal(document.getElementById('ariga-b2b-password').value, '');
  assert.equal(document.getElementById('ariga-b2b-password').placeholder, 'Uložené - ponechať bez zmeny');
  assert(button('Uložiť').disabled, 'Reopening redacted ARIGA credentials creates no changes');

  stored = structuredClone(original);
  stored.feeds.sources.products.remote.url = '';
  stored.feeds.sources.products.remote.url_configured = true;
  await mount('paul-lange-schedule', 'paul-lange');
  await click(button('Feedy'));
  const schedule = () => [...document.querySelectorAll('label')]
    .find(label => label.textContent.includes('Obnovovať produktový feed každých 24 hodín'))?.querySelector('input');
  assert(schedule().checked);
  await click(schedule());
  await click(button('Uložiť'));
  assert.equal(writes.at(-1).feeds.sources.products.scheduled_refresh, false);
  assert.equal(writes.at(-1).feeds.sources.products.remote.url_configured, true);
  await mount('paul-lange-schedule-saved', 'paul-lange');
  await click(button('Feedy'));
  assert.equal(schedule().checked, false);
  assert(document.querySelector('a[href="/suppliers/readiness"]'));
  await act(async () => {
    root.render(React.createElement(MemoryRouter, { key: 'readiness', initialEntries: ['/suppliers/readiness?year=2024'] },
      React.createElement(SupplierReadinessPage)));
    await tick();
  });
  const supplierRows = () => document.querySelectorAll('.sr-row:not(.sr-brand)');
  assert.equal(supplierRows().length, 2);
  assert.match(supplierRows()[0].querySelector('.sr-ready[title*="B2B"]').textContent, /Zhoda do.*2024/);
  assert.match(supplierRows()[1].textContent, /Bez zoznamu/);
  assert.deepEqual([...supplierRows()[0].querySelectorAll('td')].map(cell => cell.textContent.split('Zhoda do')[0]),
    ['Načítaný', 'Z produktov', 'Nie', 'Áno', '2 / 1', 'Áno, z objednávky', '3k ' + new Date('2024-12-30').toLocaleDateString('sk', {timeZone:'Europe/Bratislava'}), '9', '7', '12 / 3', '—', '—', 'Väzby 2', '9 / 0']);
  assert(document.querySelector('.sr-spin'), 'Cached result renders before refresh finishes');
  await act(async () => { finishReadiness(); await tick(); });
  assert.equal(document.querySelector('.sr-spin'), null);
  assert.equal(supplierRows()[1].querySelectorAll('td')[6].textContent, 'Neznáme');
  await click(button('Upraviť sťahovanie z B2B'));
  await input(document.querySelector('select[aria-label="Faktúry z B2B · Acme"]'), 'list');
  await click(button('Uložiť zmeny (1)'));
  assert.deepEqual(portalCommands, [{snapshot:'abc', expected:3, confirmed:true, changes:[{subject:'goods:fixture', status:'list'}]}]);
  await act(async () => { finishReadiness(); await tick(); });
  const csv = require('../src/utils/categoryMappingCsv.ts');
  const originalDownload = csv.downloadCategoryCsv;
  let download;
  csv.downloadCategoryCsv = (name, body) => { download = {name, body}; };
  await click(document.querySelector('a[href*="view=unassigned"]'));
  const brandRows = () => [...document.querySelectorAll('.sr-unassigned tbody tr')];
  assert.equal(brandRows().length, 3);
  assert.deepEqual([...brandRows()[0].cells].map(c => c.textContent), ['Brand; One', '—', '3', '3', '2']);
  assert(brandRows()[2].textContent.includes('Bez značky'));
  await click(brandRows()[0].querySelector('button'));
  assert.equal(document.querySelector('.sr-unassigned .item-part [role=cell]:last-child').textContent, '1');
  await click(brandRows()[0].querySelector('button'));
  await input(document.querySelector('input[type=search]'), ' ONE ');
  assert.equal(brandRows().length, 1);
  await click(button('Stiahnuť celý rozpis (CSV)'));
  csv.downloadCategoryCsv = originalDownload;
  assert.equal(download.name, 'znacky-bez-dodavatela.csv');
  assert.deepEqual(download.body.split('\r\n').slice(1), [
    '"Brand; One";;3;3;2;;2;', "'=Example;;1;1;0;;0;", ';;1;1;1;;1;', '',
  ], 'Export includes all brands, an empty supplier column and safe spreadsheet cells');
  await click(button('Priradiť dodávateľov'));
  assert(button('Uložiť zmeny (0)').disabled);
  await input(document.querySelector('select[aria-label="Hlavný dodávateľ · Brand; One"]'), 'fixture');
  await click(document.querySelector('input[aria-label="Iba existujúce karty · Brand; One"]'));
  await click(button('Uložiť zmeny (1)'));
  assert.deepEqual(assignmentCommands, [{snapshot:'abc', expected:7, confirmed:true,
    changes:[{name:'Brand; One', supplier:'fixture', links_only:true}]}]);
  await act(async () => { finishReadiness(); await tick(); });
  await click(document.querySelector('.supplier-readiness a[href$="?year=2024"]'));
  assert.equal(supplierRows().length, 2);
  await click(button('Overiť zoznam SKU'));
  await input(document.querySelector('.sr-stock-offers textarea'), 'BLUE\tfixture\t01\nRED\tfixture\t02');
  await click(button('Preveriť ponuky'));
  assert.equal(offerReview[0].fill_brand, false);
  assert(document.querySelector('input[aria-label="RED"]').disabled);
  await click(document.querySelector('input[aria-label="BLUE"]'));
  await click(document.querySelector('.sr-stock-offers label input'));
  assert(!document.querySelector('input[aria-label="BLUE"]'));
  await click(button('Preveriť ponuky'));
  assert(document.querySelector('.sr-stock-offers').textContent.includes('Doplniť značku Test'));
  await click(document.querySelector('input[aria-label="BLUE"]'));
  await click(button('Uložiť vybrané väzby (1)'));
  assert.deepEqual(offerReview.at(-1).selected, {BLUE:'a'.repeat(64)});
  assert.equal(offerReview.at(-1).fill_brand, true);
  assert(document.querySelector('.sr-stock-offers').textContent.includes('Uložené väzby 1'));
  const brandMode = document.querySelector('.sr-stock-offers select');
  await act(async () => { brandMode.value = 'atomer'; brandMode.dispatchEvent(new window.Event('change', {bubbles:true})); });
  assert.equal(document.querySelector('.sr-stock-offers textarea').value, '');
  await input(document.querySelector('.sr-stock-offers textarea'), 'BLUE');
  await click(button('Preveriť značky'));
  assert.equal(offerReview.at(-1).brands_only, true);
  assert.equal(offerReview.at(-1).fill_brand, false);
  assert.equal(offerReview.at(-1).rows[0].supplier, 'atomer');
  await click(document.querySelector('input[aria-label="BLUE"]'));
  await click(button('Uložiť vybrané značky (1)'));
  assert.equal(offerReview.at(-1).brands_only, true);
  assert(!document.querySelector('.sr-stock-offers').textContent.includes('Uložené väzby'));
  await click(document.querySelector('[aria-label="Close modal"]'));
  await click(button('Párovanie kariet'));
  assert.equal(matchingCommands.length, 0);
  await click(button('Skontrolovať bez zápisu'));
  assert(document.querySelector('.sr-match').textContent.includes('Prepojiť 2'));
  assert(document.querySelector('.sr-match').textContent.includes('Založiť 4'));
  assert(document.querySelector('.sr-match').textContent.includes('Z dostupnosti'));
  assert(document.querySelector('.sr-match').textContent.includes('bez potvrdeného kusu u dodávateľa 7'));
  await click(button('Spracovať a zapnúť automatiku'));
  assert.equal(matchingCommands.at(-1).preview, 'f'.repeat(64));
  assert(document.querySelector('.sr-match').textContent.includes('Nové väzby 2'));
  await click(button('Zastaviť'));
  assert.deepEqual(matchingCommands.map(x=>x.action), ['preview','enable','stop']);
  assert(document.querySelector('.sr-match').textContent.includes('Zastavené'));
  await click(document.querySelector('[aria-label="Close modal"]'));
  const info = document.querySelector('.sr-scroll .help-hint button');
  await click(info);
  assert.equal(info.getAttribute('aria-expanded'), 'true');
  await click(info);
  await input(document.querySelector('input[type=search]'), 'north peak');
  assert.equal(supplierRows().length, 1);
  await input(document.querySelector('input[type=search]'), 'example');
  assert.equal(supplierRows().length, 1);
  await click(supplierRows()[0].querySelector('button'));
  assert(document.querySelector('.sr-detail').textContent.includes('PDF'));
  assert(document.querySelector('.sr-detail a[href*="date_from=2024-01-01"]'));
  assert(document.querySelector('.sr-detail').textContent.includes('Zabezpečuje produktový feed'));
  assert(document.querySelector('.sr-brand').textContent.includes('North Peak'));
  assert(supplierRows()[0].nextElementSibling.classList.contains('sr-brand'));
  const detail = document.querySelector('#supplier-item-counts');
  assert(detail.querySelector('.item-families').textContent.includes('3'));
  assert(detail.querySelector('.item-mapped').textContent.includes('7'));
  assert(detail.textContent.includes('xTrek · Atomer') && detail.textContent.includes('xTrek · Upgates'));
  const firstParts = () => [...detail.querySelectorAll('.item-part')].map(r => [...r.children].map(c => c.textContent));
  assert.deepEqual(firstParts()[0].slice(0,5), ['bez doloženého rodiča','4','2','3','—']);
  assert.deepEqual(firstParts()[1].slice(0,5), ['z toho varianty','5','5','9','—']);
  await click(detail.querySelector('.item-missing button'));
  assert.deepEqual(firstParts().slice(2).map(row=>row[3]), ['1','2']);
  await click(detail.querySelector('.item-linked button'));
  assert.deepEqual(firstParts().slice(2,4).map(row=>row[3]), ['2','7']);
  await click(document.querySelector('.sr-brand th button'));
  assert.equal(document.querySelectorAll('.sr-detail .item-counts').length,2);
  await click(document.querySelector('.sr-brand th button'));
  assert.equal(document.querySelectorAll('.sr-detail .item-counts').length,1);
  await click(document.querySelector('.sr-brand .sr-gap-button'));
  assert.equal(document.querySelector('.sr-gaps .item-total [role=cell]').textContent,'51');
  assert.equal(document.querySelector('.sr-gaps .item-part [role=cell]').textContent,'—');
  assert(document.querySelector('.sr-gaps').textContent.includes('00052'));
  assert(document.querySelector('.sr-gaps').textContent.includes('OLD-007'));
  assert(document.querySelector('.sr-gaps').textContent.includes('Možné zhody 1'));
  assert(document.querySelector('.sr-detail').textContent.includes('bez kódu alebo EAN (2)'));
  await click(document.querySelector('.sr-gaps .sr-actions button:last-child'));
  assert(!document.querySelector('.sr-gaps').textContent.includes('00052'));
  await act(async () => { finishNextPage(); await tick(); });
  assert(document.querySelector('.sr-gaps').textContent.includes('00053'));
  assert(document.querySelector('.sr-gaps').textContent.includes('51–51 / 51'));
  await click(document.querySelector('.sr-gaps .sr-actions button:first-child'));
  assert(document.querySelector('.sr-gaps').textContent.includes('1–50 / 51'));
  await click(document.querySelector('[aria-label="Close modal"]'));
  failReport = true;
  await click(document.querySelector('header button'));
  assert(document.querySelector('[role=alert]') && document.querySelector('.sr-brand'), 'Failed refresh retains expanded rows');
  await input(document.querySelector('.sr-controls label select'), '2023');
  assert.equal(supplierRows()[0].querySelectorAll('td')[4].textContent, '1 / 2Bez zoznamu');
  await input(document.querySelector('input[type=search]'), '');
  await input(document.querySelector('.sr-controls select'), 'gaps');
  assert.equal(supplierRows().length, 1);
  assert.equal(supplierRows()[0].querySelector('button').textContent, 'Acme');
  const partial = supplierRows()[0].querySelector('.sr-partial');
  assert.equal(partial.textContent, 'Návrhy (1)');
  assert.equal(partial.title, 'Možné zhody v spracovanej časti (1)');
  assert.equal(partial.getAttribute('aria-label'), partial.title);
  await click(supplierRows()[0].querySelector('.sr-gap-button'));
  const action = text => [...document.querySelectorAll('.sr-gaps button')].find(el => el.textContent.includes(text));
  await click(action('Skontrolovať väzby'));
  assert(document.querySelector('.sr-gaps').textContent.includes('Veľkosť XL'));
  assert(document.querySelector('.sr-gaps').textContent.includes('Parametre variantu neuvedené'));
  assert(action('Prepojiť vybrané').disabled);
  await click(document.querySelector('.sr-gaps input[aria-label="00052"]'));
  await click(action('Prepojiť vybrané'));
  assert(document.querySelector('.sr-gaps [role=status]').textContent.includes('Uložené 1'));
  assert(!action('Prepojiť vybrané'));
  await click(document.querySelector('[aria-label="Close modal"]'));
  await input(document.querySelector('.sr-controls label select'), '2022');
  if (!document.querySelector('.sr-brand')) await click(supplierRows()[0].querySelector('button'));
  await click(document.querySelector('.sr-brand').querySelectorAll('.sr-gap-button')[1]);
  await click(action('Skontrolovať karty podľa xTreku'));
  assert(document.querySelector('.sr-gaps').textContent.includes('BIKETREK · TI-TEST'));
  assert(document.querySelector('.sr-gaps').textContent.includes('EAN —'));
  assert(document.querySelector('.sr-gaps details').textContent.includes('123456 · Chýba opisné SKU'));
  assert(!document.querySelector('.sr-gaps details input'));
  assert(document.querySelector('.sr-gaps').textContent.includes('→ T-Test-111-S'));
  assert(action('Uložiť vybrané karty a kódy').disabled);
  await click(document.querySelector('.sr-gaps input[aria-label="TI-TEST-BLACK-L"]'));
  assert(action('Uložiť vybrané karty a kódy (1)'));
  await click(document.querySelector('.sr-gaps input[aria-label="123"]'));
  assert(action('Uložiť vybrané karty a kódy (2)'));
  await click(document.querySelector('[aria-label="Close modal"]'));
  await click(document.querySelector('.sr-brand').querySelectorAll('.sr-gap-button')[2]);
  assert(action('Skontrolovať karty podľa BIKETREKu').disabled);
  const proofInput = document.querySelector('.sr-gaps input[type=file]');
  assert(document.querySelector('.sr-gaps').textContent.includes('kód rodiča, SKU variantu a ID variantu'));
  async function evidence(value) {
    Object.defineProperty(proofInput, 'files', {configurable:true, value:[{size:value.length,text:async()=>value}]});
    await act(async () => { proofInput.dispatchEvent(new window.Event('change',{bubbles:true})); await tick(); });
  }
  const proof = 'TI-TEST-BLACK-L\t12\tTest\tBlack\tL\tFAMILY\tTI-TEST-BLACK-L';
  await evidence(proof);
  assert(action('Skontrolovať karty podľa BIKETREKu').disabled);
  await evidence(proof+'\t12');
  assert(!action('Skontrolovať karty podľa BIKETREKu').disabled);
  await act(async () => root.unmount());
  console.log('Supplier configuration UI checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
