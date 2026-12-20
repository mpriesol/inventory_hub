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
const { summarize, familiesOf, outcome, identifiedCards } = require('../src/pages/stocktakeReport.ts');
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
assert.deepEqual(identifiedCards(rows, 'all'), {label:'all',total:3,split:{total:{parents:1,variants:2}}});
assert.equal(totals.scanned.children,2);
assert.equal(totals.expected.children,1);
const meters = {...line('M','2.3','1.75',4,'p:4'),unit:'m'};
assert.deepEqual(summarize([...rows,meters]).scanned.units,{pcs:7,m:1.75});
const api = {...header,warehouse_code:'wh',pending_finds:[],lines:structuredClone(rows),last_scan_key:null}, events=[], starts=[];
let loseReply=true, detailReads=0, previewParams;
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
  if(path.startsWith('/api/stocktakes/preview?')) {
    previewParams=new URL(path,window.location.href).searchParams;
    const card=previewParams.get('tracking')==='unconfirmed' ? line('Unverified',null,null,8,'p:8') : rows[0];
    return reply({items:[card],has_more:false,coverage:{total:9,confirmed:7,positive:4,zero:3,unconfirmed:2}});
  }
  if(path.startsWith('/api/stocktakes/categories?')) return reply(['Equipment']);
  if(path.endsWith('/findings'))return reply({ready:0,cases:[],batches:[]});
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
  const report = document.querySelector('dialog.st-dialog[aria-label="Rozpis inventúry"]');
  report.showModal = () => report.setAttribute('open','');
  report.close = () => { report.removeAttribute('open'); report.dispatchEvent(new window.Event('close')); };
  await click(button('Rozpis podľa značky alebo kategórie'));
  assert.equal(report.querySelector('.item-total [role=cell]').textContent,'3');
  assert.deepEqual([...report.querySelectorAll('.item-part')].map(r=>r.children[1].textContent),['1','2']);
  await click(report.querySelector('tbody th button'));
  assert.equal(report.querySelectorAll('.item-counts').length,2);
  await click(report.querySelector('.st-heading button'));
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
  assert.equal(document.querySelector('.st-outcomes .item-total [role=cell]').textContent,'0');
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
  assert.equal(previewParams.get('tracking'),'all');
  await change(setup.querySelectorAll('select')[2],'unconfirmed');
  await act(tick);
  assert.equal(previewParams.get('tracking'),'unconfirmed');
  assert.equal(previewParams.get('warehouse_id'),'1');
  assert(setup.querySelector('.st-coverage').textContent.includes('Bez evidencie ostáva 2'));
  assert(setup.textContent.includes('Otáznik znamená neoverený stav'));
  assert(setup.querySelector('.st-choice').textContent.includes('? ks'));
  assert(!setup.querySelector('input[type=checkbox]').checked && button('Začať kontrolnú inventúru').disabled);
  await click(setup.querySelector('input[type=checkbox]'));assert.equal(events.length,8);
  assert(!button('Začať kontrolnú inventúru').disabled);
  await change(setup.querySelectorAll('select')[2],'all');
  await act(tick);
  assert(setup.querySelector('.st-selected').textContent.includes('SKU-Unverified'));
  await change(setup.querySelectorAll('select')[1],'category');
  await change(setup.querySelectorAll('select')[2],'Equipment');
  await act(tick);
  assert(!previewParams.has('tracking'));
  await click(button('Začať kontrolnú inventúru'));
  assert.equal(starts.length,1);assert.deepEqual(starts[0].scope,{kind:'category',category:'Equipment',report_only:true});
  assert(document.querySelector('.st-heading').textContent.includes('Equipment'));
  await act(async()=>root.unmount());
  // Section-aware server fixture. Each action can either return a line delta or require a full refresh.
  const counted={...header,warehouse_code:'wh',scope:{kind:'items',product_ids:[7,8]},pending_finds:[],
    lines:[line('Jacket','5',null,7,'p:7'),line('Unverified',null,null,8,'p:8')],last_scan_key:null,sections:[]};
  const jacket=counted.lines[0], requests=[], seen=new Set();
  jacket.section_counts={};
  let drop='';
  global.fetch=async (path,init={})=>{
    const reply=body=>({ok:true,status:200,json:async()=>structuredClone(body)});
    if(path==='/api/product-editor/options') return reply({warehouses:[{id:1,name:'Sklad',code:'wh',is_default:true}]});
    if(path==='/api/stocktakes')return reply([header]);
    if(path.endsWith('/findings'))return reply({ready:0,cases:[],batches:[]});
    if(path.endsWith('/'+header.id))return reply(counted);
    if(path.includes('/journal?'))return reply({items:[{event_no:9,created_at:header.started_at,actor:'Tester',action:'move_section',
      from_section_name:'Predajňa',to_section_name:'Sklad',moved_quantity:'1',unit:'pcs',name:'Jacket'}],has_more:false});
    assert.equal(path,'/api/stocktakes/'+header.id+'/events');
    const job=JSON.parse(init.body); requests.push(job);
    if(seen.has(job.request_id))return reply({revision:counted.revision,replayed:true});
    seen.add(job.request_id);counted.revision++;
    let row=null;
    if(job.action==='create_section') counted.sections.push({id:job.request_id,name:job.name,closed_at:null,totals:{}});
    if(job.action==='close_section') counted.sections.find(x=>x.id===job.section_id).closed_at=header.started_at;
    if(job.action==='edit'){
      row=counted.lines.find(x=>x.key===job.key);
      row.counted=job.quantity;
    }
    if(job.action==='scan' && job.code && !job.ambiguous) {
      row=jacket; row.counted=String(Number(row.counted)+1);
      row.section_counts[job.section_id]=String(Number(row.section_counts[job.section_id]||0)+1);
    } else if(job.action==='scan'){
      const find={key:job.request_id,scan_id:job.request_id,actor:'user:1',ean:job.code,section_id:job.section_id,
        find_no:counted.revision, find_kind:job.ambiguous?'ambiguous':'no_code',unit:'pcs',can_change_unit:true};
      counted.pending_finds=[find];
      row={...line(find.key,null,'1',null,null),...find,name:null,sku:null,section_counts:{[job.section_id]:'1'}};
      counted.lines.push(row);
    }
    if(job.action==='describe_find'){
      const [pending]=counted.pending_finds;
      row=counted.lines.find(x=>x.scan_id===job.scan_id);
      Object.assign(row,{counted:job.quantity,unit:job.unit,mpn:job.mpn,category:job.category,
        note:job.note,section_counts:{[pending.section_id]:job.quantity}});
      counted.pending_finds=[];
    }
    if(job.action==='move_section'){
      row=jacket;
      row.section_counts[job.from_section_id]=String(Number(row.section_counts[job.from_section_id])-Number(job.quantity));
      row.section_counts[job.to_section_id]=String(Number(row.section_counts[job.to_section_id])+Number(job.quantity));
    }
    if(row)row.version++;
    if(job.action==='scan')counted.last_scan_key=row.key;
    for(const section of counted.sections)section.totals={pcs:jacket.section_counts[section.id]||'0'};
    if(drop===job.action){drop='';throw new Error('test dropped response');}
    return reply({line:row,revision:counted.revision,replayed:false,pending_finds:counted.pending_finds,sections:counted.sections});
  };
  const page=async()=>{
    const view=createRoot(document.getElementById('root'));
    await act(async()=>{view.render(React.createElement(MemoryRouter,null,React.createElement(StocktakePage)));await tick();});
    await act(tick);return view;
  };
  window.history.replaceState(null,'','?session='+header.id);
  let current=await page();
  const el=sel=>document.querySelector(sel);
  const add=async name=>{await change(el('.st-add-section input'),name);await click(el('.st-add-section button'));return requests.at(-1).request_id;};
  const beep=async()=>{await change(el('.st-scan input'),'96385074');await click(el('.st-scan button'));};
  const first=await add('Predajňa');
  assert.equal(el('.st-sections select').value,first);
  await click(el('[aria-label="Upraviť Unverified"]'));
  assert.equal(el('.st-editor input').value,'','Unconfirmed SKU has no suggested zero');
  await click(el('.st-editor button'));
  assert.equal(requests.length,1,'Empty input cannot confirm the quantity');
  await change(el('.st-editor input'),'0');await click(el('.st-editor button'));
  assert.equal(requests.at(-1).quantity,'0');
  assert.equal(requests.at(-1).section_id,first);
  await beep(); await beep(); await beep();
  assert.equal(requests.at(-1).section_id,first);
  const second=await add('Sklad');
  await beep(); await beep();
  assert.equal(requests.at(-1).section_id,second);
  await click(button('Uzavrieť sekciu'));
  assert(el('.st-scan input').disabled);
  await change(el('.st-sections select'),first);
  await click(el('.st-featured [aria-label^="Upraviť"]'));
  assert.equal(el('.st-editor input').value,'3','Editor shows local quantity, not global 5');
  await click(button('Zrušiť'));
  await click(el('.st-featured [aria-label^="Presunúť"]'));
  const [from,to]=document.querySelectorAll('.st-transfer select');
  assert.equal(from.value,first);
  assert(to.textContent.includes('uzavretá'));
  await change(to,second);
  drop='move_section';
  await click(el('.st-transfer .st-primary'));
  await click(el('.st-transfer .st-primary'));
  assert.deepEqual(requests.at(-1),requests.at(-2),'Lost transfer response reuses UUID and payload');
  assert.equal(requests.at(-1).version,5);
  assert.deepEqual(jacket.section_counts,{[first]:'2',[second]:'3'});
  assert(el('.st-featured').textContent.includes('5 / 5 ks'));
  assert(el('.st-featured').textContent.includes('Predajňa · 2 ks / Sklad · 3 ks'));
  const journal=[...document.querySelectorAll('.st-evidence summary')].find(node=>node.textContent==='Denník počítania');
  await click(journal);
  assert(el('.st-journal').textContent.includes('Predajňa → Sklad · 1 ks'));
  await click(journal);
  await click(button('Nález bez čitateľného kódu'));
  assert.equal(requests.at(-1).code,null);assert.equal(requests.at(-1).separate_find,true);
  assert(el('.st-find').textContent.includes('Predajňa'));
  const findNo=counted.pending_finds[0].find_no;
  await change(el('.st-find textarea'),'Tovar bez štítka');
  await change(el('.st-find input[type=number]'),'2');
  await change(el('.st-find select'),'pair');
  const inputs=document.querySelectorAll('.st-find input:not([type=number])');
  await change(inputs[4],'Rukavice');await change(inputs[5],'KOD');
  await act(async()=>current.unmount());
  current=await page();
  assert.equal(el('.st-sections select').value,first);
  assert(el('.st-find h2').textContent.includes('#'+findNo));
  assert.equal(el('.st-find textarea').value,'Tovar bez štítka');
  drop='describe_find';
  await click(el('.st-find button'));await click(el('.st-find button'));
  assert.deepEqual(requests.at(-1),requests.at(-2),'Retry preserves the find description and count');
  const {quantity,unit,category,mpn}=requests.at(-1);
  assert.deepEqual({quantity,unit,category,mpn},{quantity:'2',unit:'pair',category:'Rukavice',mpn:'KOD'});
  assert.equal(counted.lines.length,3);
  assert(el('.st-featured').textContent.includes('#'+findNo));
  await click(el('.st-featured [aria-label^="Upraviť"]'));
  await change(el('.st-editor input[maxlength="500"]'),' ');
  assert(el('.st-editor button').disabled,'A positive find must keep its note');
  await click(button('Zrušiť'));
  await click(el('.st-station .st-check input'));
  await beep();
  assert.equal(requests.at(-1).ambiguous,true);
  assert(el('.st-find').textContent.includes('viacerým variantom'));
  await change(el('.st-find textarea'),'Veľkosť M');await click(el('.st-find button'));
  assert.equal(el('.st-station .st-check input').checked,false);
  assert.equal(jacket.counted,'5','Ambiguous find did not silently count the mapped card');
  await act(async()=>current.unmount());
  await testFindingBatches({page,click,el});
  console.log('Stocktake families, units, read-only search, scan recovery, last card, refresh, close, scoped setup, explicit zero, section transfers, find recovery and 10+2 batch returns passed.');
})().catch(err=>{console.error(err);process.exitCode=1;});

// A report-only practice count. The first file comes back with a card, questions and an outdated find.
async function testFindingBatches({page,click,el}) {
  window.history.replaceState(null,'','/stocktakes');
  let path,base;
  const items=Array.from({length:12},(_,i)=>({find_no:2*i+2,version:1,updated_at:header.started_at,find_kind:'no_code',
    ean:null,name:'Nález '+(i+1),brand:null,category:null,mpn:null,size_label:null,colour:null,note:'Test '+i,
    quantity:'1',unit:'pcs',sections:[{name:null,quantity:'1'}]}));
  const card={...rows[0],counted:null};
  const practice={...header,practice:true,scope:{kind:'items',product_ids:[card.product_id],report_only:true},
    warehouse_code:'wh',pending_finds:[],last_scan_key:null,sections:[],lines:[card,...items.map(x=>({
      ...line('find-'+x.find_no,null,x.quantity,null,null),...x,sku:null}))]};
  const batches=[], practiceStarts=[], previews=[], confirms=[], downloads=[], filesById=new Map();
  const cases=items.map(x=>({...x,status:'ready',batch_id:null,sku:null,question:null,product_id:null}));
  const queued=()=>cases.filter(c=>c.status==='ready'||c.status==='changed');
  const reply=body=>({ok:true,status:200,json:async()=>structuredClone(body)});
  const firstResults=items.slice(0,10).map((x,i)=>({find_no:x.find_no,version:x.version,
    sku:i ? null : card.sku,question:i ? 'Overte štítok '+x.find_no : null}));
  let applied=false;
  global.fetch=async (url,init={})=>{
    if(url==='/api/product-editor/options')return reply({warehouses:[{id:1,name:'Sklad',code:'wh',is_default:true}]});
    if(url==='/api/stocktakes')return reply([]);
    if(url.startsWith('/api/stocktakes/preview?'))return reply({items:[card],has_more:false});
    const body=init.body && JSON.parse(init.body);
    if(url==='/api/stocktakes/findings/practice'){
      practiceStarts.push(body);
      practice.id=body.request_id;
      path='/api/stocktakes/'+practice.id;
      base=path+'/findings';
      if(practiceStarts.length===1)throw new Error('Dropped practice response');
      return reply(practice);
    }
    if(url===path)return reply(practice);
    if(url===base)return reply({ready:queued().length,cases,batches});
    if(url===base+'/export'){
      if(filesById.has(body.request_id))return reply(filesById.get(body.request_id));
      const group=queued().slice(0,10);
      const batch={batch_id:body.request_id,number:batches.length+1,created_at:header.started_at,count:group.length,returned:false};
      batches.push(batch);
      for(const row of group)Object.assign(row,{status:'sent',batch_id:batch.batch_id});
      filesById.set(body.request_id,{format:'hub-stocktake-v1',stocktake_id:practice.id,batch_id:batch.batch_id,number:batch.number,
        items:group.map(x=>items.find(item=>item.find_no===x.find_no)),results:group.map(({find_no,version})=>({find_no,version,sku:null,question:null}))});
      if(batch.number===1)throw new Error('Dropped export response');
      return reply(filesById.get(body.request_id));
    }
    if(url===base+'/'+batches[0]?.batch_id+'/sample'){
      return reply({...filesById.get(batches[0].batch_id),results:firstResults});
    }
    if(url===base+'/preview'||url===base+'/confirm'){
      const preview=url.endsWith('/preview');
      (preview?previews:confirms).push(body);
      const replayed=applied;
      if(!preview && confirms.length===1){
        Object.assign(cases[1],{version:2,status:'changed'});
        return {ok:false,status:409,json:async()=>({detail:{code:'stocktake_batch_changed'}})};
      }
      const results=firstResults.map((r,i)=>({...items[i],...r,card:i?null:card,
        ...(cases[i].version!==r.version?{status:'changed',question:null}:{status:i?'question':'resolved'})}));
      if(!preview && !applied){
        applied=true;batches[0].returned=true;
        results.forEach((result,i)=>{if(result.status!=='changed')Object.assign(cases[i],result);});
        cases[0].product_id=card.product_id;
        practice.lines.splice(1,1);card.counted='1';practice.revision++;
      }
      return reply({number:1,items:results,preview_hash:(cases[1].version===1?'a':'b').repeat(64),applied,replayed});
    }
    throw new Error('Unexpected request: '+url);
  };
  const {createObjectURL,revokeObjectURL}=URL, anchorClick=window.HTMLAnchorElement.prototype.click;
  URL.createObjectURL=blob=>{downloads.push(blob);return 'blob:practice';};
  URL.revokeObjectURL=()=>{};
  window.HTMLAnchorElement.prototype.click=()=>{};
  const root=await page();
  try {
    assert(!el('.st-practice')||el('.st-practice').disabled);
    await click(el('.st-choice input'));
    await click(el('.st-intent button:last-child'));
    assert(!el('.st-practice'),'A stock-adjusting count cannot host practice items');
    await click(el('.st-intent button:first-child'));
    window.confirm=()=>false;
    await click(el('.st-practice'));
    assert.equal(practiceStarts.length,0,'Cancelled practice creates no report');
    window.confirm=()=>true;
    await click(el('.st-practice'));
    assert.equal(practiceStarts.length,1);
    assert.equal(practiceStarts[0].product_id,card.product_id);
    assert.equal(practiceStarts[0].warehouse_id,1);
    assert(practiceStarts[0].request_id);
    await click(el('.st-practice'));
    assert.deepEqual(practiceStarts[1],practiceStarts[0],'Retry reuses the same practice count');
    assert(el('.st-batches').open && el('.st-batch-ready'));
    await click(el('.st-batch-export'));
    assert.equal(downloads.length,0);
    assert.equal(sessionStorage.getItem('hub-stocktake-export:1:'+practice.id),batches[0].batch_id);
    await click(el('.st-batch-export'));
    assert.equal(sessionStorage.getItem('hub-stocktake-export:1:'+practice.id),null);
    assert(!el('.st-batch-ready'));
    await click(el('.st-batch-export'));
    assert(el('.st-batch-export').disabled);
    const files=await Promise.all(downloads.map(async blob=>JSON.parse(await blob.text())));
    assert.deepEqual(files.map(f=>f.items.length),[10,2]);
    assert.deepEqual(files.flatMap(f=>f.items.map(x=>x.find_no)),items.map(x=>x.find_no));
    assert(files[0].batch_id && files[1].batch_id && files[0].batch_id!==files[1].batch_id);
    await click(el('.st-batch-sample'));
    const file=JSON.parse(await downloads[2].text());
    assert.deepEqual(file,{...files[0],results:firstResults});
    const upload=async(value=file)=>{
      const input=el('.st-batches input[type=file]');
      const source=new File([JSON.stringify(value)],'odpoved.json',{type:'application/json'});
      Object.defineProperty(input,'files',{value:[source],configurable:true});
      await act(async()=>{input.dispatchEvent(new window.Event('change',{bubbles:true}));await tick();});
    };
    await upload({...file,stocktake_id:header.id});
    assert.equal(previews.length,0,'A file from another count cannot enter review');
    assert(el('.st-batches [role=alert]'));
    await upload();
    assert.deepEqual(previews[0].file,file);
    assert.equal(confirms.length,0,'Uploading a result only requests a preview');
    assert(el('.st-batch-preview [data-status=resolved]').textContent.includes(card.sku));
    assert(el('.st-batch-preview [data-status=question]').textContent.includes('Overte štítok'));
    await click(el('.st-batch-confirm'));
    assert.equal(confirms[0].preview_hash,'a'.repeat(64));
    assert(!el('.st-batch-confirm'),'A stale preview cannot be confirmed again');
    assert(!applied);
    await upload();
    assert(el('.st-batch-preview [data-status=changed]'));
    await click(el('.st-batch-confirm'));
    assert.deepEqual(confirms[1],{file,preview_hash:'b'.repeat(64),confirmed:true});
    assert.equal(el('.st-batch-cases [data-status=resolved] .st-item-link').textContent,card.sku);
    assert(el('.st-batch-cases [data-status=question]'));
    assert(el('.st-batch-cases [data-status=changed]'));
    await upload();
    assert.equal(previews.length,3);
    assert.equal(el('.st-batch-message').textContent,i18n.t('stocktake.batches.replayed',{number:1}));
    assert(!el('.st-batch-confirm'),'Re-importing the same file must not offer a second application');
    assert.equal(confirms.length,2);
  } finally {
    await act(async()=>root.unmount());
    Object.assign(URL,{createObjectURL,revokeObjectURL});
    window.HTMLAnchorElement.prototype.click=anchorClick;
  }
}
