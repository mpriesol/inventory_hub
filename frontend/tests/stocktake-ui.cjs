/* Stocktake scanner and report with a local synthetic warehouse. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const ts = require('typescript');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<!doctype html><button id="launcher">Open card</button><div id="root"></div>', { url: 'https://hub.example.test/stocktakes' });
global.window = dom.window; global.document = dom.window.document;
Object.defineProperty(global, 'navigator', { value: dom.window.navigator, configurable: true });
window.matchMedia=()=>({matches:false,addEventListener(){},removeEventListener(){}});
global.HTMLElement = dom.window.HTMLElement; global.sessionStorage = dom.window.sessionStorage;
global.IS_REACT_ACT_ENVIRONMENT = true;
for (const ext of ['.ts', '.tsx']) require.extensions[ext] = (module, filename) => module._compile(ts.transpileModule(
  fs.readFileSync(filename, 'utf8').replace(/import\.meta\.env/g, '{}'),
  { compilerOptions: { jsx: ts.JsxEmit.React, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, esModuleInterop: true } }).outputText, filename);
require.extensions['.css'] = () => {};
const React = require('react'); const { act } = React; const { createRoot } = require('react-dom/client');
const i18n = require('../src/i18n/index.ts').default;
const { summarize, familiesOf, outcome } = require('../src/pages/stocktakeReport.ts');
const { default: StocktakePage } = require('../src/pages/StocktakePage.tsx');
const { setHubUser } = require('../src/api/access.ts');
const { MemoryRouter } = require('react-router-dom');
const header = {id:'11111111-1111-4111-8111-111111111111',warehouse:'Sklad',warehouse_id:1,
  started_at:'2026-12-01T10:00:00Z',closed_at:null,revision:0,scope:{kind:'full'}};
function line(key, expected, counted, product_id, family_key) {
  return {key, expected, counted, name:key, sku:'SKU-'+key, ean:null, search_codes:[], brand:'A',
    category:'Equipment', product_id, family_key, unit:'pcs', version:0};
}
const rows = [line('A','5','3',1,'g:10'),line('B','0','2',2,'g:10'),line('C','1',null,3,'p:3'),line('X',null,'2',null,null)];
rows[0].name='Ľahká bunda'; rows[0].search_codes=['5901234123457','96385074'];
rows[1].brand='B'; rows[3].brand=null;
rows[0].family_name=rows[1].family_name='Bunda Solisko III';
const balanced=[line('Blue XL','2','1',1,'g:10'),line('Red M','2','3',2,'g:10')];
const parent=familiesOf(balanced,false,'sk')[0];assert.equal(parent.state,'familyDifference');
assert.equal(parent.rows.length,2);assert.equal(outcome(balanced[0]),'missing');assert.equal(outcome(balanced[1]),'extraKnown');
assert.equal(familiesOf([line('Unseen','2',null,1,'g:10')],false,'sk')[0].state,'familyPending');
assert.equal(familiesOf([line('Unseen','2',null,1,'g:10')],true,'sk')[0].state,'familyDifference');
const totals = summarize(rows);
assert.deepEqual(Object.values(totals).map(b=>[b.products,b.variants,b.units.pcs||0]),
  [[1,2,7],[2,2,6],[2,2,3],[1,1,2],[0,0,2],[0,0,0]]);
const meters = {...line('M','2.3','1.75',4,'p:4'),unit:'m'};
assert.deepEqual(summarize([...rows,meters]).scanned.units,{pcs:7,m:1.75});
const api = {...header,warehouse_code:'wh',pending_finds:[],lines:structuredClone(rows),last_scan_key:null}, events=[], starts=[];
let loseReply=true, detailReads=0;
global.fetch = async (path, init={}) => {
  const reply=(value)=>({ok:true,status:200,json:async()=>structuredClone(value)});
  if(path==='/api/product-editor/options') return reply({warehouses:[{id:1,name:'Sklad',code:'wh',is_default:true}]});
  if(path.startsWith('/api/product-editor/products/') || path.startsWith('/api/stock-card/')){
    return {ok:false,status:404,json:async()=>({detail:{code:'test_missing'}})};
  }
  if(path==='/api/stocktakes') {
    if(!init.body) return reply([header]);
    const body=JSON.parse(init.body); starts.push(body);
    return reply({...header,id:body.request_id,scope:body.scope,lines:[rows[0]],last_scan_key:null});
  }
  if(path.startsWith('/api/stocktakes/preview?')) return reply({items:[rows[0]],has_more:false});
  if(path.startsWith('/api/stocktakes/categories?')) return reply(['Equipment']);
  if(path.endsWith('/acceptance'))return reply(null);
  if(path.includes('/journal?'))return reply({items:[{event_no:1,created_at:header.started_at,actor:'Test',action:'scan',scanned_code:'96385074',line_key:'A',sku:'SKU-A',name:'Ľahká bunda',unit:'pcs',before_count:null,after_count:'1'}],has_more:false});
  if(path.endsWith('/events')) {
    const job=JSON.parse(init.body);
    if(!events.includes(job.request_id)) {
      events.push(job.request_id);api.revision++;
      if(job.action==='scan') {
        const l=job.code==='00012'?api.lines[3]:api.lines[0];l.counted=String(Number(l.counted)+1);api.last_scan_key=l.key;
        if(l.product_id===null){l.ean=job.code;api.pending_finds=[{scan_id:job.request_id,key:l.key,actor:'user:1',ean:job.code}];}
      }
      if(job.action==='describe_find'){assert.equal(api.pending_finds[0].scan_id,job.scan_id);assert(job.note.trim());api.lines[3].note=job.note;api.pending_finds=[];}
      if(job.action==='resume')api.closed_at=null;
      if(job.action==='save_report')api.report_saved_at=new Date().toISOString();
      if (job.action==='edit') api.lines.find(row=>row.key===job.key).counted=job.quantity;
      if (job.action==='close') api.closed_at='2026-12-01T12:00:00Z';
    }
    if(loseReply){loseReply=false; throw new Error('test connection loss');}
    return reply({revision:api.revision,replayed:true,pending_finds:api.pending_finds,line:['close','save_report','resume'].includes(job.action)?null:api.lines.find(row=>row.key===(job.key||api.last_scan_key))});
  }
  assert.equal(path,'/api/stocktakes/'+api.id); detailReads++; return reply(api);
};
const tick=()=>new Promise(resolve=>setTimeout(resolve,12));
async function change(el,value) {
  await act(async()=>{ const select=el.tagName==='SELECT';
    const proto=select?dom.window.HTMLSelectElement.prototype:el.tagName==='TEXTAREA'?dom.window.HTMLTextAreaElement.prototype:dom.window.HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto,'value').set.call(el,value);
    el.dispatchEvent(new dom.window.Event(select?'change':'input',{bubbles:true})); await tick(); });
}
(async()=>{
  setHubUser({id:1,username:'test',display_name:'Test',role:'operator',active:true});
  await i18n.changeLanguage('sk');
  const root=createRoot(document.getElementById('root'));
  await act(async()=>{root.render(React.createElement(MemoryRouter,null,React.createElement(StocktakePage)));await tick();});
  const visible=()=>[...document.querySelectorAll('.st-list .st-row')];
  const button=(label)=>[...document.querySelectorAll('button')].find(el=>el.textContent===label);
  const click=async(el)=>{assert(el);await act(async()=>{el.click();await tick();});};
  assert(document.querySelector('.st-setup'));
  assert(document.querySelector('.st-intent button[aria-pressed=true]').textContent.includes('Iba preveriť'));
  await click(document.querySelector('.st-resume button'));
  assert.equal(visible().length,4);
  const viewSelector=document.querySelector('.hub-section .st-toolbar label:last-of-type select');
  await change(viewSelector,'parents');
  assert.equal(document.querySelectorAll('.st-family').length,3);
  assert([...document.querySelectorAll('.st-family')].find(row=>row.textContent.includes('Bunda Solisko III')).textContent.includes('Rozdiel vo variante'));
  await change(document.querySelectorAll('.hub-section .st-toolbar select')[2],'familyDifference');
  assert.equal(document.querySelectorAll('.st-family').length,1);
  await change(viewSelector,'variants');
  const search=document.querySelector('.hub-section input[type=search]');
  const scan=document.querySelector('.st-scan');
  for(const term of ['lahka bunda','SKU-A','96385074','5901234123457']) {
    await change(search,term);
    await act(async()=>{search.focus();search.dispatchEvent(new dom.window.KeyboardEvent('keydown',{key:'Enter',bubbles:true}));});
    assert.equal(visible().length,1);assert(visible()[0].textContent.includes('Ľahká bunda'));
    assert.equal(events.length,0);assert.equal(api.revision,0);
  }
  assert.equal(document.querySelector('[data-testid=receiving-camera-toggle]').disabled,true);
  await click(visible()[0].querySelector('.st-item-link'));
  assert(document.querySelector('[data-testid=stock-card]'));
  assert.equal(document.querySelector('[data-testid=receiving-camera-toggle]').disabled,true);
  await click(document.querySelector('.stock-card__close'));
  assert.equal(search.value,'5901234123457');assert.equal(visible().length,1);assert.equal(events.length,0);
  await change(search,'');
  const filters=document.querySelectorAll('.hub-section .st-toolbar select');
  await change(filters[0],'A');assert.equal(visible().length,2);
  assert(document.querySelector('.st-metrics').textContent.includes('Vo filtri'));
  await change(filters[2],'missingAll');assert.equal(visible().length,2);
  await change(filters[2],'unseen');assert.equal(visible().length,1);
  await change(scan.querySelector('input'),'5901234123457');
  await act(async()=>{scan.dispatchEvent(new dom.window.Event('submit',{bubbles:true,cancelable:true}));await tick();});
  const retry=document.querySelector('[role=alert] button');await click(retry);
  assert.equal(events.length,1);assert.equal(api.lines[0].counted,'4');
  assert.equal(visible().length,1);
  assert(document.querySelector('.st-featured').textContent.includes('4 / 5 ks'));
  assert(document.querySelector('.st-featured').classList.contains('st-short'));
  assert.equal(sessionStorage.getItem('hub-stocktake-pending:test:'+api.id),null);
  const reads=detailReads;await click(button('Obnoviť'));
  assert.equal(detailReads,reads+1);assert.equal(events.length,1);
  assert(document.querySelector('.st-featured').textContent.includes('Ľahká bunda'));
  await click(visible()[0].querySelector('button'));
  await change(document.querySelector('.st-editor input'),'2');
  await click(document.querySelector('.st-editor button'));
  assert.equal(events.length,2);
  assert(document.querySelector('.st-featured').textContent.includes('Ľahká bunda'));
  dom.window.confirm=()=>true;
  await change(scan.querySelector('input'),'00012');
  await act(async()=>{scan.dispatchEvent(new dom.window.Event('submit',{bubbles:true,cancelable:true}));await tick();});
  const find=document.querySelector('.st-find');
  assert(find.open && find.textContent.includes('00012'));assert(scan.querySelector('input').disabled);
  assert(find.querySelector('button').disabled);
  const cancel=new dom.window.Event('cancel',{cancelable:true});find.dispatchEvent(cancel);assert(cancel.defaultPrevented);
  await change(find.querySelector('textarea'),'Vedľa regála');
  await click(find.querySelector('button'));assert.equal(api.lines[3].note,'Vedľa regála');
  assert(!scan.querySelector('input').disabled);assert(!document.querySelector('.st-find'));
  await click(button('Ukončiť počítanie'));
  assert(button('Uložiť výsledky bez zmeny skladu'));assert(button('Ukončiť a prijať rozdiely'));
  await click(button('Pokračovať v počítaní'));assert(!api.closed_at);assert.equal(api.lines[0].counted,'4');
  await click(button('Ukončiť počítanie'));
  assert(api.closed_at);assert.equal(document.querySelector('.st-scan'),null);
  assert(document.querySelector('.st-outcomes'));
  await change(document.querySelector('.st-outcomes select'),'extraUnknown');
  assert.equal(document.querySelectorAll('.st-outcomes tbody tr').length,1);
  assert(document.querySelector('.st-outcomes tbody').textContent.includes('Navyše bez karty'));
  await click(document.querySelector('.st-evidence summary'));
  assert(document.querySelector('.st-journal').textContent.includes('96385074'));
  await click(button('Uložiť výsledky bez zmeny skladu'));
  assert(api.report_saved_at);assert(!document.querySelector('.st-decisions'));assert(!document.querySelector('.st-accept'));
  assert(document.querySelector('.st-outcomes'));
  await click(button('Nová inventúra'));
  await act(async()=>{await tick();});
  const setup=document.querySelector('.st-setup');
  assert(setup.querySelector('input[type=checkbox]'));assert.equal(starts.length,0);
  assert(button('Začať kontrolnú inventúru').disabled);
  await click(setup.querySelector('input[type=checkbox]'));assert.equal(events.length,8);
  assert(!button('Začať kontrolnú inventúru').disabled);
  await change(setup.querySelectorAll('select')[1],'category');
  await change(setup.querySelectorAll('select')[2],'Equipment');
  await click(button('Začať kontrolnú inventúru'));
  assert.equal(starts.length,1);assert.deepEqual(starts[0].scope,{kind:'category',category:'Equipment',report_only:true});
  assert(document.querySelector('.st-heading').textContent.includes('Equipment'));
  await act(async()=>root.unmount());
  console.log('Stocktake families, units, read-only search, scan recovery, last card, refresh, close and scoped setup passed.');
})().catch(err=>{console.error(err);process.exitCode=1;});
