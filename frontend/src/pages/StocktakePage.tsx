import React, { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { accessRevision, hubRequest, hubUnlocked, hubUser, subscribeAccess } from '../api/access';
import { getProductEditorOptions, type ProductEditorOptions } from '../api/productEditor';
import { BarcodeCamera } from '../components/BarcodeCamera';
import { HubSection } from '../components/HubSection';
import { metricKeys, status, summarize, type Bucket, type CountHeader, type CountLine, type CountSession } from './stocktakeReport';
import './StocktakePage.css';

type Input = { action: 'scan'; code: string } | { action: 'close'; revision: number } |
  { action: 'edit'; key: string; version: number; quantity: string; name?: string; brand?: string; size_label?: string; colour?: string; note?: string };
type Pending = Input & { request_id: string };
const base = '/api/stocktakes';
const fields = ['name', 'brand', 'size_label', 'colour', 'note'] as const;
const phases = ['missingAll', 'unseen', 'match', 'short', 'extra', 'unknown', 'unconfirmed'] as const;

export default function StocktakePage() {
  const credential = useSyncExternalStore(subscribeAccess, accessRevision);
  const { t } = useTranslation();
  return hubUnlocked() ? <StocktakeWorkspace key={credential}/> :
    <main className="stocktake"><h1>{t('stocktake.title')}</h1><Link to="/login">{t('stocktake.login')}</Link></main>;
}

function StocktakeWorkspace() {
  const { t, i18n } = useTranslation();
  const s = (key: string) => t('stocktake.' + key);
  const [history, setHistory] = useState<CountHeader[]>([]);
  const [warehouses, setWarehouses] = useState<ProductEditorOptions['warehouses']>([]);
  const [warehouse, setWarehouse] = useState('');
  const [session, setSession] = useState<CountSession | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [retry, setRetry] = useState(false);
  const [code, setCode] = useState(''), [brand, setBrand] = useState(''), [category, setCategory] = useState(''), [phase, setPhase] = useState('');
  const [page, setPage] = useState(0), [group, setGroup] = useState<'brand'|'category'>('brand');
  const [editing, setEditing] = useState<CountLine | null>(null), [last, setLast] = useState<CountLine | null>(null);
  const [quantity, setQuantity] = useState(''), [notes, setNotes] = useState<Record<string,string>>({});
  const report = useRef<HTMLDialogElement>(null), scanning = useRef<HTMLInputElement>(null);
  const switching = useRef(false);
  const active = useRef(true), sequence = useRef(0), current = useRef<CountSession|null>(null);
  const jobs = useRef<Pending[]>([]), sending = useRef(false), creation = useRef<{ request_id:string; warehouse_id:number }|null>(null);
  const operator = hubUser()?.username;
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
      if (Array.isArray(saved) && saved.length && saved.every(job => job && typeof job.request_id === 'string' && ['scan','edit','close'].includes(job.action))) {
        jobs.current = saved; setRetry(true); setError(s('pending'));
      }
    } catch { /* No recoverable local queue. */ }
  }
  function accept(value: CountSession) {
    if (current.current?.id !== value.id) {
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
        const first = options.warehouses.find(w => w.is_default) || options.warehouses[0];
        setWarehouse(first ? String(first.id) : '');
        const selected = new URL(window.location.href).searchParams.get('session');
        const latest = items.find(row => row.id === selected) || items.find(row => !row.closed_at) || items[0];
        if (latest) void openSession(latest.id);
      }).catch(e => { if (!abort.signal.aborted) setError(message(e)); });
    return () => { abort.abort(); active.current = false; sequence.current++; };
  }, []);
  function resetView() { setBrand(''); setCategory(''); setPhase(''); setEditing(null); setLast(null); setPage(0); }
  async function openSession(id: string) {
    if (jobs.current.length || sending.current) return;
    const ticket = ++sequence.current;
    switching.current = true; setBusy(true); setError('');
    try {
      const result = await hubRequest<CountSession>(base + '/' + id);
      if (active.current && sequence.current === ticket) { if (current.current?.id !== id) resetView(); accept(result); restore(id); }
    } catch (e) { if (active.current && sequence.current === ticket) setError(message(e)); }
    finally { if (active.current && sequence.current === ticket) { switching.current = false; setBusy(false); } }
  }
  async function start() {
    if (!warehouse || sending.current || busy) return;
    const body = creation.current || { request_id: crypto.randomUUID(), warehouse_id: Number(warehouse) };
    creation.current = body; sending.current = true; setBusy(true); setError('');
    try {
      const result = await hubRequest<CountSession>(base,body);
      if (!active.current) return;
      creation.current = null; resetView(); accept(result); setHistory(prev => [result,...prev.filter(x => x.id !== result.id)]);
    } catch (err) { if (active.current) { setError(message(err)); if ((err as any)?.status < 500) creation.current = null; } }
    finally { sending.current = false; if (active.current) setBusy(false); }
  }
  function beginEdit(row: CountLine) {
    setEditing(row); setQuantity(String(Number(row.counted ?? 0)));
    setNotes(Object.fromEntries(fields.map(key => [key, row[key] || ''])));
  }
  async function flush() {
    const id = current.current?.id;
    if (!id || sending.current) return;
    sending.current = true; setBusy(true); setRetry(false); setError('');
    try {
      while (active.current && jobs.current.length) {
        const job = jobs.current[0];
        const result = await hubRequest<{revision:number;line:CountLine|null;replayed:boolean}>(base + '/' + id + '/events', job);
        if (!active.current) return;
        const before = current.current!;
        if (!result.line || result.replayed || before.revision + 1 !== result.revision) {
          const fresh = await hubRequest<CountSession>(base + '/' + id);
          if (!active.current) return;
          accept(fresh);
          setHistory(prev => prev.map(x => x.id === id ? fresh : x));
        } else {
          const line = result.line, exists = before.lines.some(x => x.key === line.key);
          accept({...before, revision:result.revision, lines:exists ? before.lines.map(x => x.key === line.key ? line : x) : [line,...before.lines]});
        }
        jobs.current.shift(); remember(id); setLast(result.line);
        if (job.action === 'edit') setEditing(null);
      }
    } catch (err) {
      if (!active.current) return;
      setError(message(err));
      if ((err as any)?.status >= 400 && (err as any)?.status < 500) {
        jobs.current.shift(); remember(id); setEditing(null);
        try { const fresh = await hubRequest<CountSession>(base + '/' + id); if (active.current) accept(fresh); } catch { /* Refresh is also available on the page. */ }
      }
      if (active.current) setRetry(!!jobs.current.length);
    } finally { sending.current = false; if (active.current) setBusy(false); }
  }
  function enqueue(input: Input) {
    if (switching.current || creation.current || !current.current || current.current.closed_at || retry) return;
    jobs.current.push({...input,request_id:crypto.randomUUID()}); remember(current.current.id); void flush();
  }
  function scan(value: string) {
    if (!/^\d{1,100}$/.test(value.trim())) { setError(s('invalidCode')); return; }
    enqueue({action:'scan',code:value.trim()}); setCode(''); scanning.current?.focus();
  }
  useEffect(() => {
    const warn = (event:BeforeUnloadEvent) => { if (jobs.current.length || creation.current) {event.preventDefault(); event.returnValue = '';} };
    window.addEventListener('beforeunload', warn); return () => window.removeEventListener('beforeunload', warn);
  }, []);
  const lines = session?.lines;
  const filtered = useMemo(() => (lines || []).filter(r => (!brand || (r.brand || '—') === brand) &&
    (!category || (r.category || '—') === category) && (!phase || (phase==='missingAll' ? Number(r.expected)>Number(r.counted) : status(r)===phase))), [lines,brand,category,phase]);
  const options = (key:'brand'|'category') => [...new Set((lines || []).map(r => r[key] || '—'))].sort((a,b) => a.localeCompare(b,i18n.language));
  const hasFilter = !!(brand || category || phase);
  const total = useMemo(() => summarize(lines || []),[lines]);
  const visible = useMemo(() => summarize(filtered),[filtered]);
  const [reportOpen,setReportOpen] = useState(false);
  const groups = useMemo(() => {
    const map = new Map<string,CountLine[]>();
    if (reportOpen) for (const row of filtered) { const key = row[group] || '—'; if (!map.has(key)) map.set(key,[]); map.get(key)!.push(row); }
    return [...map.entries()].sort(([a],[b]) => a.localeCompare(b,i18n.language));
  },[filtered,group,reportOpen,i18n.language]);
  const fmt = (n:number) => n.toLocaleString(i18n.language,{maximumFractionDigits:3});
  const amount = (b:Bucket) => b.items + ' / ' + (Object.entries(b.units).map(([u,n]) => fmt(n)+' '+t('stocktake.units.'+u,{defaultValue:u})).join(' + ') || '0');
  const pageSize = 100, pageIndex = Math.min(page, Math.max(0,Math.ceil(filtered.length/pageSize)-1));
  const disabled = busy || retry || !!creation.current, locked = !session || !!session.closed_at;
  return <main className="stocktake">
    <h1>{s('title')}</h1>
    <div className="st-toolbar"><label>{s('history')}<select value={session?.id || ''} disabled={disabled} onChange={e => void openSession(e.target.value)}>
      {!session && <option value="">—</option>}{history.map(h => <option key={h.id} value={h.id}>{h.warehouse} · {new Date(h.started_at).toLocaleString(i18n.language)} · {s(h.closed_at ? 'closed' : 'active')}</option>)}</select></label>
      <label>{s('warehouse')}<select value={warehouse} disabled={disabled} onChange={e => setWarehouse(e.target.value)}>{warehouses.map(w => <option key={w.id} value={w.id}>{w.name}</option>)}</select></label>
      <button disabled={!warehouse || busy || retry} onClick={start}>{s('start')}</button>
      {session && <button disabled={disabled} onClick={() => openSession(session.id)}>{s('refresh')}</button>}</div>
    {error && <p role="alert" className="st-error">{error} {retry && <button disabled={busy} onClick={flush}>{s('retry')}</button>}</p>}
    {!session && !busy && !error && <p>{s('empty')}</p>}
    {session && <>
      <div className="st-heading"><h2>{session.warehouse} · {s(session.closed_at ? 'closed' : 'active')}</h2>
        {!locked && <button disabled={disabled} onClick={() => { if (window.confirm(s('closeConfirm'))) enqueue({action:'close', revision:session.revision}); }}>{s('close')}</button>}</div>
      <div className="st-metrics" aria-label={s('report')}>{metricKeys.filter(key => key !== 'unconfirmed' || total[key].items).map(key => <div key={key}>
        <small>{s(key)}</small><strong>{amount(total[key])}</strong>{hasFilter && <small>{s('filtered')} {amount(visible[key])}</small>}</div>)}</div>
      <div className="st-legend">{s('legend')} <button onClick={() => {setReportOpen(true); report.current?.showModal();}}>{s('more')}</button></div>
      {!locked && <><form className="st-scan" onSubmit={e => {e.preventDefault(); if(code) scan(code);}}>
        <label>{s('ean')}<input ref={scanning} value={code} disabled={retry || switching.current || !!creation.current} inputMode="numeric" autoComplete="off" onChange={e=>setCode(e.target.value)} /></label>
        <button disabled={!code.trim() || retry}>{s('scan')}</button>
        {last && <span role="status">{last.name || last.ean} · <strong>{fmt(Number(last.counted))}</strong> <button type="button" disabled={disabled} onClick={()=>beginEdit(last)}>{s(last.product_id ? 'edit' : 'annotate')}</button></span>}</form>
        <BarcodeCamera disabled={retry || switching.current || !!creation.current} onScan={scan}/></>}
      {editing && !locked && <form className="st-editor" onSubmit={e=>{ e.preventDefault(); enqueue({action:'edit',key:editing.key,version:editing.version,quantity,...(!editing.product_id ? notes : {})}); }}>
        <strong>{editing.name || editing.ean || editing.sku}</strong><label>{s('actual')}<input autoFocus type="number" step={editing.unit === 'm' ? '0.001' : '1'} min="0" required value={quantity} onChange={e=>setQuantity(e.target.value)}/></label>
        {!editing.product_id && fields.map(k=><label key={k}>{s(k)}<input maxLength={k==='note'?500:160} value={notes[k]} onChange={e=>setNotes({...notes,[k]:e.target.value})}/></label>)}
        <button disabled={disabled}>{s('save')}</button><button type="button" onClick={()=>setEditing(null)}>{s('cancel')}</button></form>}
      <HubSection title={s('items')}><div className="st-toolbar">
        {(['brand','category'] as const).map(key=><label key={key}>{s(key)}<select value={key==='brand'?brand:category} onChange={e=>{ (key==='brand'?setBrand:setCategory)(e.target.value); setPage(0); }}>
          <option value="">{s('all')}</option>{options(key).map(v=><option key={v} value={v}>{v === '—' ? s('unassigned') : v}</option>)}</select></label>)}
        <label>{s('state')}<select value={phase} onChange={e=>{setPhase(e.target.value);setPage(0);}}><option value="">{s('all')}</option>{phases.map(v=><option key={v} value={v}>{s(v)}</option>)}</select></label>
        <span>{s('items')} <b>{filtered.length}</b> · {s('pair')}</span></div>
        <ul className="st-list">{filtered.slice(pageIndex*pageSize,(pageIndex+1)*pageSize).map(row=><li key={row.key} className={'st-row st-'+status(row)}>
          <div><strong>{row.name || row.ean || row.sku}</strong><small>{[row.sku, row.ean, row.size_label, row.colour, row.note].filter(Boolean).join(' · ')}</small></div>
          <div><b>{row.counted===null ? '—' : fmt(Number(row.counted))} / {row.expected===null ? (row.product_id ? '?' : '—') : fmt(Number(row.expected))}</b>
            <small>{s(status(row))}{row.movement_changed ? ' · '+s('moved') : ''}</small></div>
          {!locked && <button aria-label={s('edit')+' '+(row.name || row.ean || row.sku)} disabled={disabled} onClick={()=>beginEdit(row)}>{s('edit')}</button>}</li>)}</ul>
        {!filtered.length && <p>{s('noItems')}</p>}
        {filtered.length>pageSize && <nav className="st-toolbar"><button disabled={!pageIndex} onClick={()=>setPage(pageIndex-1)}>←</button><span>{pageIndex+1} / {Math.ceil(filtered.length/pageSize)}</span><button disabled={(pageIndex+1)*pageSize>=filtered.length} onClick={()=>setPage(pageIndex+1)}>→</button></nav>}
      </HubSection>
      <dialog ref={report} className="st-dialog" aria-label={s('report')} onClose={()=>setReportOpen(false)}>
        <div className="st-heading"><h2>{s('report')}</h2><button onClick={()=>report.current?.close()}>{s('dismiss')}</button></div>
        <label>{s('groupBy')} <select value={group} onChange={e=>setGroup(e.target.value as typeof group)}><option value="brand">{s('brand')}</option><option value="category">{s('category')}</option></select></label>
        <p>{s('legend')}{hasFilter && ' · '+s('filtered')}</p><div className="st-scroll"><table><thead><tr><th>{s(group)}</th>{metricKeys.map(k=><th key={k}>{s(k)}</th>)}</tr></thead><tbody>
          {groups.map(([name,rows])=>{ const stats=summarize(rows); return <tr key={name}><th>{name === '—' ? s('unassigned') : name}</th>{metricKeys.map(k=><td key={k}>{amount(stats[k])}</td>)}</tr>; })}</tbody></table></div></dialog>
    </>}
  </main>;
}
