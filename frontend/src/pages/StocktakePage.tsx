import React, { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronDown } from 'lucide-react';
import { Link } from 'react-router-dom';
import { accessRevision, hubRequest, hubUnlocked, hubUser, subscribeAccess } from '../api/access';
import { getProductEditorOptions, type ProductEditorOptions } from '../api/productEditor';
import { BarcodeCamera } from '../components/BarcodeCamera';
import { HubSection } from '../components/HubSection';
import { StocktakeStart } from './StocktakeStart';
import { StocktakeBatches } from './StocktakeBatches';
import { StocktakeJournal, StocktakeOutcome } from './StocktakeEvidence';
import { StocktakeAcceptance } from './StocktakeAcceptance';
import { allocations, MoveCount, StocktakeSections, type SectionChange, type SectionMove } from './StocktakeSections';
import { StocktakeFindDialog, findFields, type FindDescription } from './StocktakeFindDialog';
import { itemTitle, StocktakeItemLink } from './StocktakeItemLink';
import { ItemCounts } from '../components/ui/ItemCounts';
import { identifiedCards, stockColumn, familiesOf, familyQuantity, lookupTokens, matchesLookup, metricKeys, status, summarize, type Scope, type Bucket, type CountHeader, type CountLine, type CountSection, type CountSession, type PendingFind } from './stocktakeReport';
import './StocktakePage.css';

type Input = SectionChange | SectionMove | FindDescription | { action: 'scan'; code: string|null; separate_find:true; ambiguous?:boolean; section_id?:string } | { action:'expected'; name:string; reference:string; quantity:number; code?:string } | { action: 'close'|'save_report'|'resume'; revision: number } |
  { action: 'edit'; key: string; version: number; quantity: string; section_id?:string; category?:string; mpn?:string; name?: string; brand?: string; size_label?: string; colour?: string; note?: string };
type Pending = Input & { request_id: string };
const base = '/api/stocktakes';
const fields = [...findFields, 'note'] as const;
const phases = ['missingAll', 'unseen', 'match', 'short', 'extra', 'unknown', 'unconfirmed'] as const;

export default function StocktakePage() {
  const credential = useSyncExternalStore(subscribeAccess, accessRevision);
  const { t } = useTranslation();
  return hubUnlocked() ? <StocktakeWorkspace key={credential}/> :
    <main className="stocktake"><h1>{t('stocktake.title')}</h1><Link to="/login">{t('stocktake.login')}</Link></main>;
}

function CountRow({row, warehouse,onCard, disabled, sections, onMove, onEdit}: {
  row:CountLine; warehouse:string; onCard:(open:boolean)=>void; disabled:boolean; sections:CountSection[];
  onMove?:(row:CountLine)=>void; onEdit?:(row:CountLine)=>void;
}) {
  const { t, i18n } = useTranslation();
  const s = (key: string) => t('stocktake.' + key);
  const title = itemTitle(row,s('unknown'));
  const locations = sections.length ? allocations(row,sections,s('noSection')) : [];
  const canMove = onMove && locations.some(entry=>sections.some(section=>section.id!==entry.id));
  const unit=t('stocktake.units.'+row.unit,{defaultValue:row.unit});
  const amount = (quantity: string) => Number(quantity).toLocaleString(i18n.language);
  return <>
    <div><strong><StocktakeItemLink row={row} warehouse={warehouse} onOpenChange={onCard}/></strong>
      <small>{[row.sku,row.ean,row.mpn,row.size_label,row.colour,(row.name||row.ean||row.sku)&&row.note,row.expected_reference].filter(Boolean).join(' · ')}</small>
      {!!locations.length && <small className="st-locations">{locations.map(entry=>entry.name+' · '+amount(entry.count)+' '+unit).join(' / ')}</small>}
    </div>
    <div><b title={s('pair')}>{row.counted === null ? '—' : amount(row.counted)} / {row.expected === null ? (row.product_id ? '?' : '—') : amount(row.expected)} {unit}</b>
      <small>{s(status(row))}{row.movement_changed && ' · ' + s('moved')}</small></div>
    {(onEdit||canMove) && <div className="st-row-actions">
      {onEdit && <button type="button" aria-label={s('edit') + ' ' + title} disabled={disabled} onClick={() => onEdit(row)}>{s('edit')}</button>}
      {canMove && <button type="button" aria-label={s('moveSection') + ' ' + title} disabled={disabled} onClick={()=>onMove(row)}>{s('moveSection')}</button>}
    </div>}
  </>;
}

function StocktakeWorkspace() {
  const { t, i18n } = useTranslation();
  const s = (key: string) => t('stocktake.' + key);
  const [history, setHistory] = useState<CountHeader[]>([]);
  const [warehouses, setWarehouses] = useState<ProductEditorOptions['warehouses']>([]);
  const [preparing, setPreparing] = useState(false);
  const [mode, setMode] = useState<'variants'|'parents'>('variants'), [familyFilter,setFamilyFilter] = useState('');
  const [query, setQuery] = useState(''), [lookupFocus, setLookupFocus] = useState(false);
  const [session, setSession] = useState<CountSession | null>(null);
  const [refreshCount,setRefreshCount]=useState(0);
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [retry, setRetry] = useState(false);
  const [code, setCode] = useState(''), [brand, setBrand] = useState(''), [category, setCategory] = useState(''), [phase, setPhase] = useState('');
  const [page, setPage] = useState(0), [group, setGroup] = useState<'brand'|'category'>('brand');
  const [editing, setEditing] = useState<CountLine | null>(null);
  const [sectionId,setSectionId]=useState('');
  const [moving,setMoving]=useState<CountLine|null>(null);
  const [ambiguous,setAmbiguous]=useState(false);
  const sections=session?.sections || [];
  const section=sections.find(entry=>entry.id===sectionId && !entry.closed_at);
  const needsSection=!!sections.length && !section;
  const [noteOpen,setNoteOpen]=useState(false);
  const [selectedFind,setSelectedFind]=useState<string|null>(null);
  const [cardOpen,setCardOpen]=useState(false),[showAcceptance,setShowAcceptance]=useState(false);
  const acceptancePanel=useRef<HTMLDivElement>(null);
  const [quantity, setQuantity] = useState(''), [notes, setNotes] = useState<Record<string,string>>({});
  const report = useRef<HTMLDialogElement>(null), scanning = useRef<HTMLInputElement>(null);
  const switching = useRef(false);
  const active = useRef(true), sequence = useRef(0), current = useRef<CountSession|null>(null);
  const jobs = useRef<Pending[]>([]), sending = useRef(false);
  const creation = useRef<({request_id:string;warehouse_id:number} & ({scope:Scope}|{product_id:number}))|null>(null);
  const operator = hubUser()?.username;
  const userId = hubUser()?.id;
  const actor = userId == null ? 'operator-token' : 'user:'+userId;
  const ownFind = (value:CountSession|null) => value?.pending_finds?.find(f=>f.actor===actor);
  const find = ownFind(session) || session?.pending_finds?.find(f=>f.scan_id===selectedFind);
  function sectionKey(id:string) { return 'hub-stocktake-section:'+actor+':'+id; }
  function chooseSection(id:string) {
    setSectionId(id); setEditing(null); setCode(''); setLookupFocus(false); setAmbiguous(false);
    try {sessionStorage.setItem(sectionKey(current.current!.id), id);} catch { /* Local to this scanner tab. */ }
  }
  function storageKey(id: string) { return 'hub-stocktake-pending:' + operator + ':' + id; }
  function remember(id: string) {
    if (!operator) return;
    try {
      if (jobs.current.length) sessionStorage.setItem(storageKey(id), JSON.stringify(jobs.current));
      else sessionStorage.removeItem(storageKey(id));
    } catch { /* The in-memory queue is sufficient while the page remains open. */ }
  }
  function restore(id: string) {
    if (!operator || jobs.current.length) return;
    try {
      const saved = JSON.parse(sessionStorage.getItem(storageKey(id)) || '[]');
      if (Array.isArray(saved) && saved.length && saved.every(job => job && typeof job.request_id === 'string' && ['scan','edit','expected','close','describe_find','save_report','resume','create_section','close_section','move_section'].includes(job.action))) {
        jobs.current = saved; setRetry(true); setError(s('pending'));
      }
    } catch { /* No recoverable local queue. */ }
  }
  function accept(value: CountSession) {
    if(current.current?.id!==value.id||!value.closed_at||value.report_saved_at)setShowAcceptance(false);
    if (current.current?.id !== value.id) {
      try {setSectionId(sessionStorage.getItem(sectionKey(value.id)) || '');} catch {setSectionId('');}
      const url = new URL(window.location.href);
      url.searchParams.set('session', value.id);
      window.history.replaceState(window.history.state, '', url);
    }
    current.current = value; setSession(value);
  }
  function message(reason: any) { return t('stocktake.errors.' + reason?.code, {defaultValue: s('failure')}); }
  useEffect(() => {
    active.current = true;
    const abort = new AbortController();
    Promise.all([hubRequest<CountHeader[]>(base, undefined, abort.signal), getProductEditorOptions(abort.signal)])
      .then(([items, options]) => {
        if (abort.signal.aborted) return;
        setHistory(items); setWarehouses(options.warehouses);
        const selected = new URL(window.location.href).searchParams.get('session');
        const latest = items.find(row => row.id === selected);
        if (latest) void openSession(latest.id);
      }).catch(e => { if (!abort.signal.aborted) setError(message(e)); });
    return () => { abort.abort(); active.current = false; sequence.current++; };
  }, []);
  useEffect(() => {
    if (session && !session.closed_at && !preparing && !find && !editing && !moving && !needsSection)
      scanning.current?.focus({preventScroll:true});
  }, [session?.id, session?.closed_at, preparing, find?.scan_id, sectionId, ambiguous, editing, moving]);
  function resetView() { setMoving(null); setAmbiguous(false); setSelectedFind(null); setBrand(''); setCategory(''); setPhase(''); setEditing(null); setNoteOpen(false); setFamilyFilter(''); setMode('variants'); setQuery(''); setLookupFocus(false); setCode(''); setPage(0); }
  async function openSession(id: string) {
    if (jobs.current.length || sending.current || creation.current) return;
    const ticket = ++sequence.current;
    switching.current = true; setBusy(true); setError('');
    try {
      const result = await hubRequest<CountSession>(base + '/' + id);
      if (active.current && sequence.current === ticket) { if (current.current?.id !== id) resetView(); setPreparing(false); accept(result); setHistory(prev=>prev.map(h=>h.id===id?result:h)); restore(id); }
    } catch (e) { if (active.current && sequence.current === ticket) setError(message(e)); }
    finally { if (active.current && sequence.current === ticket) { switching.current = false; setBusy(false); } }
  }
  async function refreshAfterResults(id:string) {
    // Keep the scanner available while fetching the new card and original section totals.
    const result=await hubRequest<CountSession>(base+'/'+id);
    if(active.current && current.current?.id===id && result.revision>=current.current.revision && !switching.current) {
      accept(result);
      setHistory(prev=>prev.map(h=>h.id===id?result:h));
    }
  }
  async function start(warehouse: number, scope: Scope, practiceProduct?:number) {
    if (sending.current || switching.current || jobs.current.length) return;
    const body = creation.current || { request_id: crypto.randomUUID(), warehouse_id: warehouse,
      ...(practiceProduct ? {product_id:practiceProduct} : {scope}) };
    creation.current = body; sending.current = true; setBusy(true); setError('');
    try {
      const result = await hubRequest<CountSession>('product_id' in body ? base+'/findings/practice' : base,body);
      if (!active.current) return;
      creation.current = null; setPreparing(false); resetView(); accept(result); setHistory(prev => [result,...prev.filter(x => x.id !== result.id)]);
    } catch (err) { if (active.current) { setError(message(err)); if ((err as any)?.status < 500) creation.current = null; } }
    finally { sending.current = false; if (active.current) setBusy(false); }
  }
  function beginEdit(row: CountLine) {
    setEditing(row);
    const previous = section ? row.section_counts?.[section.id] : row.counted;
    setQuantity(previous==null?'':String(Number(previous)));
    setNotes(Object.fromEntries(fields.map(key => [key, row[key] || ''])));
  }
  async function flush() {
    const id = current.current?.id;
    if (!id || sending.current) return;
    sending.current = true; setBusy(true); setRetry(false); setError('');
    try {
      while (active.current && jobs.current.length) {
        const job = jobs.current[0];
        if (job.action==='scan' && ownFind(current.current)) break;
        const result = await hubRequest<{revision:number;line:CountLine|null;replayed:boolean;pending_finds:PendingFind[];sections?:CountSection[]}>(base + '/' + id + '/events', job);
        if (!active.current) return;
        const before = current.current!;
        if (!result.line || result.replayed || before.revision + 1 !== result.revision) {
          const fresh = await hubRequest<CountSession>(base + '/' + id);
          if (!active.current) return;
          accept(fresh);
          setHistory(prev => prev.map(x => x.id === id ? fresh : x));
        } else {
          const line = result.line, exists = before.lines.some(x => x.key === line.key);
          accept({...before, revision:result.revision, sections:result.sections ?? before.sections, pending_finds:result.pending_finds, last_scan_key:job.action === 'scan' ? line.key : before.last_scan_key, lines:exists ? before.lines.map(x => x.key === line.key ? line : x) : [line,...before.lines]});
        }
        jobs.current.shift(); remember(id);
        if (job.action === 'create_section') chooseSection(job.request_id);
        if (job.action === 'close_section' && job.section_id===sectionId) chooseSection('');
        if (job.action === 'move_section') setMoving(null);
        if (job.action === 'edit') setEditing(null);
        if (job.action === 'expected') setNoteOpen(false);
        if (job.action === 'describe_find') {
          setSelectedFind(null);
          try {sessionStorage.removeItem('hub-stocktake-find:'+job.scan_id);} catch { /* Storage is optional. */ }
        }
      }
    } catch (err) {
      if (!active.current) return;
      setError(message(err));
      if ((err as any)?.status >= 400 && (err as any)?.status < 500) {
        if ((err as any)?.code!=='stocktake_pending_find' || jobs.current[0]?.action!=='scan') jobs.current.shift();
        remember(id); setEditing(null); setMoving(null);
        try { const fresh = await hubRequest<CountSession>(base + '/' + id); if (active.current) accept(fresh); } catch { /* Refresh is also available on the page. */ }
      }
      if (active.current) setRetry(!!jobs.current.length && !(ownFind(current.current) && jobs.current[0]?.action==='scan'));
    } finally { sending.current = false; if (active.current) setBusy(false); }
  }
  function enqueue(input: Input) {
    if (switching.current || creation.current || !current.current || retry || find || cardOpen) return;
    const decision=input.action==='save_report'||input.action==='resume';
    if (!!current.current.closed_at!==decision) return;
    jobs.current.push({...input,request_id:crypto.randomUUID()}); remember(current.current.id); void flush();
  }
  const scanBlocked=!!find || cardOpen || retry || switching.current || !!creation.current || needsSection ||
    !!moving || !!editing || (busy && jobs.current[0]?.action!=='scan');
  function scan(value: string|null) {
    if (ownFind(current.current) || scanBlocked) return;
    if (value!==null && !/^\d{1,100}$/.test(value.trim())) { setError(s('invalidCode')); return; }
    enqueue({action:'scan',code:value===null?null:value.trim(),separate_find:true,section_id:section?.id,
      ...(value!==null && ambiguous ? {ambiguous:true}:{})});
    setAmbiguous(false); setCode(''); scanning.current?.focus();
  }
  function saveFind(input:FindDescription) {
    if (!current.current || sending.current) return;
    if (jobs.current[0]?.action!=='describe_find') {
      jobs.current.unshift({...input,request_id:crypto.randomUUID()});
      remember(current.current.id);
    }
    void flush();
  }
  useEffect(() => {
    const warn = (event:BeforeUnloadEvent) => { if (jobs.current.length || creation.current) {event.preventDefault(); event.returnValue = '';} };
    window.addEventListener('beforeunload', warn); return () => window.removeEventListener('beforeunload', warn);
  }, []);
  const lines = session?.lines;
  const last = useMemo(() => lines?.find(row => row.key === session?.last_scan_key), [lines, session?.last_scan_key]);
  const families = useMemo(() => familiesOf(lines || [], !!session?.closed_at, i18n.language), [lines,session?.closed_at,i18n.language]);
  const selections = useMemo(() => {
    const tokens = lookupTokens(query);
    return families.map(family => {
      const shown = family.rows.filter(r => (session?.scope.kind !== 'full' || tokens.length || Number(r.expected) > 0 || r.counted !== null) &&
        (!brand || (r.brand || '—') === brand) && (!category || (r.category || '—') === category) &&
        (mode === 'parents' || !phase || (phase==='missingAll' ? Number(r.expected)>Number(r.counted) : status(r)===phase)) && matchesLookup(r,tokens));
      return {family,shown};
    }).filter(({family,shown}) => shown.length && (mode==='variants' || !familyFilter || familyFilter===family.state));
  }, [families,session?.scope.kind,query,brand,category,phase,mode,familyFilter]);
  const filtered = useMemo(() => selections.flatMap(entry => entry.shown), [selections]);
  const options = (key:'brand'|'category') => [...new Set((lines || []).map(r => r[key] || '—'))].sort((a,b) => a.localeCompare(b,i18n.language));
  const hasFilter = !!(query.trim() || brand || category || (mode === 'parents' ? familyFilter : phase));
  const total = useMemo(() => summarize(lines || []),[lines]);
  const visible = useMemo(() => summarize(filtered),[filtered]);
  const [reportOpen,setReportOpen] = useState(false);
  const [expandedGroup, setExpandedGroup] = useState<string>();
  const breakdown = (label: string, rows: CountLine[], stats: typeof visible) =>
    <ItemCounts label={label} columns={[
      identifiedCards(rows, t('itemCounts.stock')),
      ...metricKeys.map(key => stockColumn(s(key), stats[key].variants, stats[key].children)),
    ]}/>;
  const groups = useMemo(() => {
    const map = new Map<string,CountLine[]>();
    if (reportOpen) for (const row of filtered) { const key = row[group] || '—'; if (!map.has(key)) map.set(key,[]); map.get(key)!.push(row); }
    return [...map.entries()].sort(([a],[b]) => a.localeCompare(b,i18n.language));
  },[filtered,group,reportOpen,i18n.language]);
  const fmt = (n:number) => n.toLocaleString(i18n.language,{maximumFractionDigits:3});
  const amount = (b: Bucket) => {
    const quantity = Object.entries(b.units).map(([u,n]) => fmt(n) + ' ' + t('stocktake.units.' + u, {defaultValue:u})).join(' + ');
    return fmt(b.products) + ' ' + s('productsShort') + ' / ' + fmt(b.variants) + ' ' + s('variantsShort') + ' / ' + (quantity || '0 ' + s('units.pcs'));
  };
  const scopeLabel = (scope: Scope) => (scope.report_only ? s('checkOnly') : s('adjustCount')) + ' · ' + (scope.kind === 'category' ? s('scope_category') + ' · ' + scope.category :
    scope.kind === 'items' ? s('scope_items') + ' (' + fmt(scope.product_ids.length) + ')' : s('scope_full'));
  const length = mode === 'parents' ? selections.length : filtered.length;
  const pageSize = 100, pageIndex = Math.min(page, Math.max(0,Math.ceil(length/pageSize)-1));
  const disabled = busy || retry || !!creation.current, locked = !session || !!session.closed_at;
  const noteRequired=!!editing?.find_no && (Number(quantity)>0 ||
    (section!=null && Number(editing.counted)>Number(editing.section_counts?.[section.id]||0)));
  const disableEdit=disabled || needsSection || (noteRequired && !notes.note?.trim());
  const itemProps={warehouse:session?.warehouse_code, onCard:setCardOpen, disabled:disabled || !!editing || !!moving || !!find,
    sections, onEdit:!locked&&!needsSection ? beginEdit:undefined, onMove:!locked ? setMoving:undefined};
  const unfinished = history.filter(h => !h.accepted_at && !h.report_saved_at);
  const stage=(h:CountHeader)=>(h.practice?s('batches.practice')+' · ':'')+s(h.report_saved_at?'reportSaved':h.accepted_at?'acceptedResult':h.closed_at?'awaitingDecision':'active');
  const resumeButton = (h: CountHeader) => <button key={h.id} type="button" disabled={disabled} onClick={() => void openSession(h.id)}>
        {h.practice && s('batches.practice')+' · '}{s(h.closed_at ? 'awaitingDecision' : 'resumeCount')} · {h.warehouse} · {scopeLabel(h.scope)} · {new Date(h.started_at).toLocaleString(i18n.language)}
      </button>;
  return <main className="stocktake">
    <h1>{s('title')}</h1>
    {!session && unfinished.length > 0 && <section className="st-resume" aria-label={s('unfinished')}>
      <h2>{s('unfinished')}</h2>{unfinished.slice(0, 2).map(resumeButton)}{unfinished.length > 2 && <details><summary>{s('moreCounts')} ({unfinished.length - 2})</summary>{unfinished.slice(2).map(resumeButton)}</details>}</section>}
    <div className="st-toolbar">
      {!!history.length && <label>{s('history')}<select value={session?.id || ''} disabled={disabled || !!find} onChange={e => void openSession(e.target.value)}>
        {!session && <option value="">—</option>}{history.map(h => <option key={h.id} value={h.id}>{h.warehouse} · {scopeLabel(h.scope)} · {new Date(h.started_at).toLocaleString(i18n.language)} · {stage(h)}</option>)}</select></label>}
      {session && !preparing && <><button className="st-primary" disabled={disabled || !!find} onClick={() => setPreparing(true)}>{s('newCount')}</button>
        <button disabled={disabled} title={s('refreshHelp')} onClick={() => {
          setRefreshCount(n=>n+1);void openSession(session.id);
        }}>{s('refresh')}</button></>}
    </div>
    {error && <p role="alert" className="st-error">{error} {retry && <button disabled={busy} onClick={flush}>{s('retry')}</button>}</p>}
    {(!session || preparing) && !!warehouses.length && <StocktakeStart warehouses={warehouses} busy={busy || retry}
      pending={!!creation.current} practicePending={!!creation.current && 'product_id' in creation.current}
      onStart={start} onCancel={session ? () => setPreparing(false) : undefined}/>}
    {session && !preparing && <>
      <div className="st-heading"><h2>{session.warehouse} · {scopeLabel(session.scope)} · {stage(session)}</h2>
        {!locked && <button disabled={disabled||!!editing||!!find} onClick={() => enqueue({action:'close', revision:session.revision})}>{s('close')}</button>}</div>
      {session.closed_at && !session.report_saved_at && !session.accepted_at && <section className="st-evidence st-decisions">
        <h2>{s('countFinished')}</h2><p>{s(session.scope.report_only ? 'checkOnlyHelp' : 'decisionHelp')}</p><div className="st-toolbar">
          <button disabled={disabled} onClick={()=>{if(window.confirm(s('saveReportConfirm')))enqueue({action:'save_report',revision:session.revision});}}>{s('saveReport')}</button>
          {!session.scope.report_only && <button disabled={disabled} onClick={()=>{setShowAcceptance(true);window.requestAnimationFrame?.(()=>acceptancePanel.current?.scrollIntoView?.({block:'start'}));}}>{s('commitStock')}</button>}
          <button disabled={disabled} onClick={()=>enqueue({action:'resume',revision:session.revision})}>{s('resumeCount')}</button>
        </div></section>}
      <div className="st-metrics" role="region" tabIndex={0} aria-label={s('report')}>{metricKeys.filter(key => key !== 'unconfirmed' || total[key].variants).map(key => <div key={key}>
        <small>{s(key)}</small><strong>{amount(total[key])}</strong>{hasFilter && <small>{s('filtered')} {amount(visible[key])}</small>}</div>)}</div>
      <div className="st-legend">{s('legend')} <button onClick={() => {setReportOpen(true); report.current?.showModal();}}>{s('more')}</button></div>
      <StocktakeSections key={session.id+':'+sections.length} sections={sections} selected={section} locked={locked}
        disabled={disabled || !!editing || !!moving || !!find} choose={chooseSection} send={enqueue} onTyping={setLookupFocus}/>
      {!locked && <section className={'st-station st-' + (last ? status(last) : 'ready')}>
        <form className="st-scan" onSubmit={e => { e.preventDefault(); if(code) scan(code); }}>
          <label>{s('scanEan')}<input ref={scanning} value={code} disabled={scanBlocked}
            inputMode="numeric" autoComplete="off" onChange={e => setCode(e.target.value)}/></label>
          <button disabled={!code.trim() || scanBlocked}>{s('scan')}</button>
          <button type="button" disabled={disabled || scanBlocked || !!code} onClick={()=>{
            if(window.confirm(s('confirmNoCode'))) scan(null);
          }}>{s('noCodeButton')}</button>
        </form>
        <label className="st-check"><input type="checkbox" checked={ambiguous} disabled={disabled || scanBlocked}
          onChange={e=>setAmbiguous(e.target.checked)}/>{s('ambiguousNext')}</label>
        <BarcodeCamera disabled={scanBlocked || lookupFocus} onScan={scan}/>
        {last && <div role="status" className="st-last"><span>{s('lastScanned')}</span><div className={'st-row st-featured st-' + status(last)}>
          <CountRow row={last} {...itemProps}/></div></div>}
      </section>}
      {!locked && !!session.pending_finds?.length && <div className="st-toolbar">{session.pending_finds.map(f=>
        <button key={f.scan_id} disabled={disabled} onClick={()=>setSelectedFind(f.scan_id)}>{s('completeFind')} {f.find_no && '#'+f.find_no} · {f.ean || s('noCode')}</button>)}</div>}
      {moving && !locked && <MoveCount row={moving} sections={sections} selected={section} disabled={busy} error={error}
        retry={retry} onSave={job=>retry ? void flush() : enqueue(job)} onCancel={()=>setMoving(null)}/>}
      {find && !locked && <StocktakeFindDialog key={find.scan_id} find={find} row={session.lines.find(r=>r.key===find.key)}
        section={sections.find(entry=>entry.id===find.section_id)?.name}
        busy={busy} error={error} retry={retry && jobs.current[0]?.action==='describe_find'} onSave={saveFind}/>}
      {editing && !locked && <form className="st-editor" onSubmit={e=>{ e.preventDefault(); if(!disableEdit)enqueue({action:'edit',key:editing.key,version:editing.version,section_id:section?.id,quantity,...(!editing.product_id ? notes : {})}); }}>
        <strong>{itemTitle(editing,s('unknown'))}</strong><label>{section ? t('stocktake.sectionQuantity',{name:section.name}) : s('actual')}<input autoFocus type="number" step={editing.unit === 'm' ? '0.001' : '1'} min="0" required value={quantity} onChange={e=>setQuantity(e.target.value)}/></label>
        {section && !!editing.product_id && quantity!=='' && Number(quantity)===0 && <small>{s('sectionZero')}</small>}
        {!editing.product_id && fields.map(k=><label key={k}>{s(k==='note'&&noteRequired?'requiredFindNote':k)}
          <input required={k==='note'&&noteRequired} maxLength={k==='note'?500:160} value={notes[k]} onChange={e=>setNotes({...notes,[k]:e.target.value})}/></label>)}
        <button disabled={disableEdit}>{s('save')}</button><button type="button" onClick={()=>setEditing(null)}>{s('cancel')}</button></form>}
      <StocktakeBatches key={'batches'+session.id} session={session} refreshCount={refreshCount} disabled={itemProps.disabled || cardOpen}
        onCard={setCardOpen} onApplied={refreshAfterResults}/>
      <HubSection title={s('items')}><div className="st-toolbar">
        <label className="st-lookup">{s('lookup')}<input type="search" value={query} maxLength={200} placeholder={s('countLookupPlaceholder')}
          onFocus={() => setLookupFocus(true)} onBlur={() => setLookupFocus(false)}
          onChange={e => { setQuery(e.target.value); setPage(0); }}/><small>{s('lookupHelp')}</small></label>
        {(['brand','category'] as const).map(key=><label key={key}>{s(key)}<select value={key==='brand'?brand:category} onChange={e=>{ (key==='brand'?setBrand:setCategory)(e.target.value); setPage(0); }}>
          <option value="">{s('all')}</option>{options(key).map(v=><option key={v} value={v}>{v === '—' ? s('unassigned') : v}</option>)}</select></label>)}
        {mode==='variants' ? <label>{s('state')}<select value={phase} onChange={e=>{setPhase(e.target.value);setPage(0);}}><option value="">{s('all')}</option>{phases.map(v=><option key={v} value={v}>{s(v)}</option>)}</select></label> :
          <label>{s('parentState')}<select value={familyFilter} onChange={e=>{setFamilyFilter(e.target.value);setPage(0);}}><option value="">{s('all')}</option>
            {['familyMatch','familyDifference','familyPending','familyUnverified'].map(v=><option key={v} value={v}>{s(v)}</option>)}</select></label>}
        <label>{s('view')}<select aria-label={s('view')} value={mode} onChange={e => {setMode(e.target.value as typeof mode);setPage(0);}}>
          <option value="variants">{s('variantsView')}</option><option value="parents">{s('parentsView')}</option></select></label>
        <span>{s('pair')}</span></div>
        {mode==='variants' ? <ul className="st-list">{filtered.slice(pageIndex*pageSize,(pageIndex+1)*pageSize).map(row=><li key={row.key} className={'st-row st-'+status(row)}>
          <CountRow row={row} {...itemProps}/></li>)}</ul> :
          <div className="st-families">{selections.slice(pageIndex*pageSize,(pageIndex+1)*pageSize).map(({family,shown})=>{
            const quantity=(field:'counted'|'expected') => familyQuantity(family.rows,field,i18n.language,
              unit=>t('stocktake.units.'+unit,{defaultValue:unit}));
            return <details key={family.key}><summary className={'st-family st-'+family.state}><strong>{family.name}</strong>
              <span>{family.rows.filter(r=>r.product_id!==null).length} {s('variantsShort')} · {s('scanned')} {quantity('counted')} · {s('expected')} {quantity('expected')}</span>
              <b>{s(family.state)}</b>{shown.length!==family.rows.length && <small>{s('filtered')} {shown.length} / {family.rows.length}</small>}</summary>
              <ul className="st-list">{family.rows.map(row=><li key={row.key} className={'st-row st-'+status(row)}><CountRow row={row} {...itemProps}/></li>)}</ul>
            </details>;
          })}</div>}
        {!length && <p>{s('noItems')}</p>}
        {length>pageSize && <nav className="st-toolbar"><button disabled={!pageIndex} onClick={()=>setPage(pageIndex-1)}>←</button><span>{pageIndex+1} / {Math.ceil(length/pageSize)}</span><button disabled={(pageIndex+1)*pageSize>=length} onClick={()=>setPage(pageIndex+1)}>→</button></nav>}
      </HubSection>
      {!locked && <details className="st-evidence" open={noteOpen} onToggle={e=>setNoteOpen(e.currentTarget.open)}>
        <summary>{s('recordMissing')}</summary>{noteOpen && <form className="st-toolbar" onSubmit={e=>{e.preventDefault();
          const data=new FormData(e.currentTarget),ean=String(data.get('ean')||'').trim();
          enqueue({action:'expected',name:String(data.get('name')),reference:String(data.get('source')),quantity:Number(data.get('qty')),...(ean?{code:ean}:{})});}}>
          <label>{s('name')}<input name="name" required maxLength={160}/></label>
          <label>{s('refSource')}<input name="source" required maxLength={250}/></label><label>{s('optionalEan')}<input name="ean" inputMode="numeric" pattern="[0-9]+" maxLength={100}/></label>
          <label>{s('documentQty')}<input name="qty" type="number" step={1} min={1} max={999999999} required/></label>
          <button disabled={disabled}>{s('recordMissing')}</button></form>}</details>}
      <StocktakeJournal key={'journal'+session.id} session={session}/>
      {session.closed_at && <><StocktakeOutcome key={'outcome'+session.id} session={session} scope={(session.practice?s('batches.practice')+' · ':'')+scopeLabel(session.scope)}/>
        {!session.report_saved_at && (showAcceptance || session.accepted_at) && <div ref={acceptancePanel}><StocktakeAcceptance key={'accept'+session.id}
          session={session} onAccepted={()=>void openSession(session.id)}/></div>}</>}
      <dialog ref={report} className="st-dialog" aria-label={s('report')} onClose={()=>{setReportOpen(false); setExpandedGroup(undefined);}}>
        <div className="st-heading"><h2>{s('report')}</h2><button onClick={()=>report.current?.close()}>{s('dismiss')}</button></div>
        <label className="st-group-by">{s('groupBy')}<span><select value={group} onChange={e=>{setExpandedGroup(undefined); setGroup(e.target.value as typeof group);}}><option value="brand">{s('brand')}</option><option value="category">{s('category')}</option></select><ChevronDown size={16} aria-hidden="true"/></span></label>
        <p>{s('legend')}{hasFilter && ' · '+s('filtered')}</p>
        <p>{t('itemCounts.stockHelp')}</p>
        {reportOpen && breakdown(t('itemCounts.title'), filtered, visible)}
        <div className="st-scroll"><table><thead><tr><th>{s(group)}</th>{metricKeys.map(k=><th key={k}>{s(k)}</th>)}</tr></thead><tbody>
          {groups.map(([name,rows]) => {
            const stats = summarize(rows), label = name === '—' ? s('unassigned') : name;
            const open = expandedGroup === name;
            return <React.Fragment key={name}>
              <tr><th scope="row"><button type="button" aria-expanded={open}
                onClick={() => setExpandedGroup(open ? undefined : name)}>{label}</button></th>
                {metricKeys.map(k => <td key={k}>{amount(stats[k])}</td>)}</tr>
              {open && <tr><td colSpan={metricKeys.length + 1}>{breakdown(label, rows, stats)}</td></tr>}
            </React.Fragment>;
          })}</tbody></table></div></dialog>
    </>}
  </main>;
}
