/* Stocktake scanner and report with a local synthetic warehouse. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const ts = require('typescript');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<!doctype html><button id="launcher">Open card</button><div id="root"></div>', { url: 'https://hub.example.test/products' });
global.window = dom.window; global.document = dom.window.document;
Object.defineProperty(global, 'navigator', { value: dom.window.navigator, configurable: true });
global.HTMLElement = dom.window.HTMLElement; global.sessionStorage = dom.window.sessionStorage;
global.IS_REACT_ACT_ENVIRONMENT = true;
for (const ext of ['.ts', '.tsx']) require.extensions[ext] = (module, filename) => module._compile(ts.transpileModule(
  fs.readFileSync(filename, 'utf8').replace(/import\.meta\.env/g, '{}'),
  { compilerOptions: { jsx: ts.JsxEmit.React, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, esModuleInterop: true } }).outputText, filename);
require.extensions['.css'] = () => {};
const React = require('react'); const { act } = React; const { createRoot } = require('react-dom/client');
const i18n = require('../src/i18n/index.ts').default;
const { summarize } = require('../src/pages/stocktakeReport.ts');
const { default: StocktakePage } = require('../src/pages/StocktakePage.tsx');
const { setHubUser } = require('../src/api/access.ts');
const { MemoryRouter } = require('react-router-dom');
const header = {id:'11111111-1111-4111-8111-111111111111',warehouse:'Sklad',warehouse_id:1,started_at:'2026-12-01T10:00:00Z',closed_at:null,revision:0};
function line(key,expected,counted,brand='A',product_id=1) {
  return {key,expected,counted,name:key,brand,category:'Equipment',product_id,unit:'pcs',version:0};
}
const rows = [line('A','5','3'),line('B','0','2','B',2),line('C','1',null,'A',3),line('X',null,'2',null,null)];
const totals = summarize(rows);
assert.deepEqual(Object.values(totals).map(b=>[b.items,b.units.pcs||0]),[[3,7],[2,6],[2,3],[1,2],[1,2],[0,0]]);
const api = {...header,lines:structuredClone(rows)}, events=[];
let loseReply=true;
global.fetch = async (path, init={}) => {
  const reply=(value)=>({ok:true,status:200,json:async()=>structuredClone(value)});
  if(path==='/api/product-editor/options') return reply({warehouses:[{id:1,name:'Sklad',code:'wh',is_default:true}]});
  if(path==='/api/stocktakes') return reply([header]);
  if(path.endsWith('/events')) {
    const job=JSON.parse(init.body);
    if(!events.includes(job.request_id)) {events.push(job.request_id);api.revision++; api.lines[0].counted=String(Number(api.lines[0].counted)+1);}
    if(loseReply){loseReply=false; throw new Error('test connection loss');}
    return reply({revision:api.revision,replayed:true,line:api.lines[0]});
  }
  assert.equal(path,'/api/stocktakes/'+api.id); return reply(api);
};
const tick=()=>new Promise(resolve=>setTimeout(resolve,12));
async function change(el,value) {
  await act(async()=>{ const select=el.tagName==='SELECT';
    const proto=select?dom.window.HTMLSelectElement.prototype:dom.window.HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto,'value').set.call(el,value);
    el.dispatchEvent(new dom.window.Event(select?'change':'input',{bubbles:true})); await tick(); });
}
(async()=>{
  setHubUser({id:1,username:'test',display_name:'Test',role:'operator',active:true});
  await i18n.changeLanguage('sk');
  const root=createRoot(document.getElementById('root'));
  await act(async()=>{root.render(React.createElement(MemoryRouter,null,React.createElement(StocktakePage)));await tick();});
  assert.equal(document.querySelectorAll('.st-row').length,4);
  const filters=document.querySelectorAll('.hub-section .st-toolbar select');
  await change(filters[0],'A');assert.equal(document.querySelectorAll('.st-row').length,2);
  assert(document.querySelector('.st-metrics').textContent.includes('Vo filtri'));
  await change(filters[2],'missingAll');assert.equal(document.querySelectorAll('.st-row').length,2);
  await change(filters[2],'unseen');assert.equal(document.querySelectorAll('.st-row').length,1);
  const scan=document.querySelector('.st-scan');
  await change(scan.querySelector('input'),'5901234123457');
  await act(async()=>{scan.dispatchEvent(new dom.window.Event('submit',{bubbles:true,cancelable:true}));await tick();});
  const retry=document.querySelector('[role=alert] button');assert(retry);
  await act(async()=>{retry.click();await tick();});
  assert.equal(events.length,1);assert.equal(api.lines[0].counted,'4');
  assert.equal(document.querySelectorAll('.st-row').length,1);
  assert.equal(sessionStorage.getItem('hub-stocktake-pending:test:'+api.id),null);
  await act(async()=>root.unmount());
  console.log('Stocktake summary, brand/status filtering and idempotent scan recovery passed.');
})().catch(err=>{console.error(err);process.exitCode=1;});
