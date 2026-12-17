/* Exercise the shared preparation schedule using the real catalog and an isolated event journal. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const ts = require('typescript');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<div id="root"></div>', { url: 'https://hub.example.test/priprava', pretendToBeVisual: true });
global.window = dom.window;
global.document = dom.window.document;
Object.defineProperty(global, 'navigator', { value: window.navigator, configurable: true });
global.HTMLElement = window.HTMLElement;
global.sessionStorage = window.sessionStorage;
global.IS_REACT_ACT_ENVIRONMENT = true;
for (const ext of ['.ts', '.tsx']) require.extensions[ext] = (module, filename) => module._compile(ts.transpileModule(
  fs.readFileSync(filename, 'utf8').replace(/import\.meta\.env/g, '{}'),
  { compilerOptions: { jsx: ts.JsxEmit.React, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, esModuleInterop: true } }).outputText, filename);
require.extensions['.css'] = () => {};
const React = require('react');
const { act } = React;
const { createRoot } = require('react-dom/client');
const { MemoryRouter } = require('react-router-dom');
const { setHubUser } = require('../src/api/access.ts');
const i18n = require('../src/i18n/index.ts').default;
const PreparationPage = require('../src/pages/PreparationPage.tsx').default;
const catalog = require('../../api/inventory_hub/preparation_catalog.json');
const writes = [], events = [];
let copied, loseReply = false, conflict = false, reads = 0;
navigator.clipboard = { writeText: async text => { copied = text; } };
global.fetch = async (path, init) => {
  const snapshot = () => ({ ok: true, status: 200, json: async () => ({
    catalog, version: writes.length, events: structuredClone(events), server_time: new Date().toISOString(),
  }) });
  if (path === '/api/priprava' && init.method === 'GET') { reads++; return snapshot(); }
  assert.equal(path, '/api/priprava/events');
  assert.equal(init.method, 'POST');
  const body = JSON.parse(init.body);
  writes.push(body);
  if (conflict) {
    events.push({ id: 'H3', role: 'Z', action: 'start', state: 'running', seconds: 0,
      actor: 'other', at: new Date().toISOString(), request_id: crypto.randomUUID(), note: '' });
    return { ok: false, status: 409, json: async () => ({ detail: { code: 'stale_version' } }) };
  }
  for (const change of body.changes) {
    const { id, role, action } = change;
    const base = { id, at: new Date().toISOString(), request_id: body.request_id, actor: 'tester', note: '' };
    const state = { start: 'running', pause: 'paused', complete: 'done' }[action];
    events.push({ ...base, ...change, state, seconds: 'seconds' in change ? change.seconds : action === 'start' ? 0 : 75 });
    if (role === 'Z' && action === 'complete') {
      events.push({ ...base, role: 'C', action: 'assign', state: 'assigned', seconds: null });
    }
  }
  if (loseReply) { loseReply = false; throw new Error('Connection lost after commit'); }
  return snapshot();
};

const get = selector => document.querySelector(selector);
const button = (selector, label) => [...document.querySelectorAll(selector + ' button')]
  .find(el => el.textContent.trim() === i18n.t('preparation.' + label));
async function click(target) {
  const el = typeof target === 'string' ? get(target) : target;
  assert(el && !el.disabled, 'Expected an enabled control: ' + target);
  await act(async () => { el.click(); });
}
const step = (id, role) => '#prep-' + id + ' [data-role="' + role + '"]';
const root = createRoot(get('#root'));
async function check() {
  setHubUser({ id: 1, username: 'tester', display_name: 'Tester', role: 'operator', active: true });
  await i18n.changeLanguage('sk');
  await act(async () => root.render(React.createElement(MemoryRouter, { initialEntries: ['/priprava'],
    future: { v7_startTransition: true, v7_relativeSplatPath: true } },
    React.createElement(PreparationPage))));
  const initial = ['H1', 'H2', 'H4', 'H6'];
  await click('button[data-brief="H1,H2,H4,H6"]');
  await click(button('.prep-brief', 'copy'));
  for (const id of initial) assert(copied.includes(catalog.find(item => item.id === id).ask));
  assert.equal(writes.length, 0, 'Copying instructions does not submit a task');
  await click(button('.prep-brief', 'timeBrief'));
  assert.deepEqual(writes[0].changes, [{ id: 'H1', role: 'Z', action: 'start' }]);
  loseReply = true;
  await click(button('.prep-brief', 'submit'));
  assert.equal(writes[1].changes[0].brief, copied, 'The submitted brief belongs in the shared journal');
  assert.equal(reads, 2, 'The journal confirms a lost reply');
  assert.equal(writes.length, 2, 'The batch was not retried');
  assert(!get('.prep-brief') && !get('[role="alert"]'));
  assert.deepEqual(writes[1].changes.map(c => [c.id, c.role, c.action, c.seconds]),
    initial.map((id, i) => [id, 'Z', 'complete', i ? 0 : undefined]), 'Only the first task carries the shared brief time');

  await click('[data-tab="jobs"]');
  assert.equal(document.querySelectorAll('.prep-task').length, catalog.length);
  await click('[data-filter="dev"]');
  assert(!get('#prep-P1') && !get('#prep-H4'), 'Development filter excludes shop setup and stock dispatch checks');
  await click('#prep-H1 summary');
  const code = step('H1', 'C'), review = step('H1', 'K'), followup = step('H3', 'Z');
  assert(get(code + ' .assigned'));
  assert(!button(review, 'start'));
  for (const action of ['start', 'pause', 'complete']) {
    await click(button(code, action));
    assert.deepEqual(writes.at(-1).changes, [{ id: 'H1', role: 'C', action }]);
  }
  assert.equal(get(code + ' .done time').textContent, '1 min 15 s');
  assert(button(review, 'start'), 'Implementation still needs an independent team review');
  await click('#prep-H3 summary');
  assert(!button(followup, 'start'), 'H3 waits for H2.C');
  await click('#prep-H2 summary');
  await click(button(step('H2', 'C'), 'start'));
  await click(button(step('H2', 'C'), 'complete'));
  assert(button(followup, 'start'), 'Both technical prerequisites now hold even before review');
  await click(button(review, 'complete'));
  await click(button(review, 'save'));
  assert.equal(writes.at(-1).changes[0].seconds, null, 'A blank duration stays unknown');
  assert.equal(get(review + ' .done time').textContent, '—');
  conflict = true;
  await click(button(followup, 'start'));
  assert(get('[role="alert"]').textContent.includes(i18n.t('preparation.conflict')));
  assert(get(followup + ' .running'), 'The competing operator’s update is visible after the conflict');
  assert.equal(reads, 3);
  assert.deepEqual(writes.map(item => item.version), writes.map((_, i) => i));
  assert.equal(new Set(writes.map(item => item.request_id)).size, writes.length);
  for (const tab of ['schedule', 'time', 'how']) {
    await click('[data-tab="' + tab + '"]');
    assert.equal(get('.prep-plan h2').textContent, i18n.t('preparation.reports.' + tab + '.title'));
    if (tab === 'time') assert(get('.prep-plan').textContent.includes('1 min 15 s'));
  }
}
check().finally(async () => {
  await act(async () => root.unmount());
  dom.window.close();
}).then(() => console.log('Preparation UI checks passed')).catch(error => { console.error(error); process.exitCode = 1; });
