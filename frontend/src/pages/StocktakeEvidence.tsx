import React, { useEffect, useMemo, useState } from 'react';
import { flushSync } from 'react-dom';
import { useTranslation } from 'react-i18next';
import { hubRequest } from '../api/access';
import { downloadCategoryCsv, spreadsheetCsv } from '../utils/categoryMappingCsv';
import { ItemCounts } from '../components/ui/ItemCounts';
import { identifiedCards, outcome, type CountSession } from './stocktakeReport';
import { allocations } from './StocktakeSections';
import { StocktakeItemLink } from './StocktakeItemLink';

interface Event {
  section_name?:string|null; from_section_name?:string|null; to_section_name?:string|null; moved_quantity?:string|null;
  find_no?:number|null; find_kind?:string|null; linked_sku?:string|null; question?:string|null;
  event_no:number; created_at:string; actor:string; action:string; scanned_code:string|null; name:string|null;
  sku:string|null; ean:string|null; unit:string|null; before_count:string|null; after_count:string|null; expected_reference:string|null; documented_quantity:string|null; note:string|null;
}
export function StocktakeJournal({session}:{session:CountSession}) {
  const {t,i18n}=useTranslation(), s=(key:string)=>t('stocktake.'+key);
  const [open,setOpen]=useState(false),[cursors,setCursors]=useState<number[]>([]);
  const [result,setResult]=useState<{items:Event[];has_more:boolean}|null>(null),[error,setError]=useState(false),[reload,setReload]=useState(0);
  const cursor=cursors[cursors.length-1], revision=cursor ? 0 : session.revision;
  useEffect(()=>{
    if(!open) return;
    const abort=new AbortController();
    setError(false);
    hubRequest<{items:Event[];has_more:boolean}>('/api/stocktakes/'+session.id+'/journal?limit=30'+(cursor?'&before='+cursor:''),undefined,abort.signal)
      .then(data=>{if(!abort.signal.aborted)setResult(data);}).catch(()=>{if(!abort.signal.aborted)setError(true);});
    return ()=>abort.abort();
  },[open,session.id,cursor,revision,reload]);
  useEffect(()=>{
    if(!open || cursor || session.closed_at) return;
    const timer=window.setInterval(()=>{if(!document.hidden)setReload(value=>value+1);},8000);
    return ()=>window.clearInterval(timer);
  },[open,cursor,session.closed_at]);
  function move(values:number[]) {setResult(null);setCursors(values);}
  return <details className="st-evidence" open={open} onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>{s('journal')}</summary>
    {open && <><div className="st-toolbar"><button onClick={()=>setReload(n=>n+1)}>{s('refresh')}</button>
      {cursor && <button onClick={()=>move(cursors.slice(0,-1))}>{s('newer')}</button>}
      {result?.has_more && <button onClick={()=>move([...cursors,result.items[result.items.length-1].event_no])}>{s('older')}</button>}</div>
      {error ? <p role="alert">{s('journalError')}</p> : !result ? <p>{t('common.loading')}</p> : !result.items.length ? <p>{s('journalEmpty')}</p> :
      <ol className="st-journal">{result.items.map(e=><li key={e.event_no}><strong>#{e.event_no} · {s('event_'+e.action)}</strong>
        {e.find_no && <span>#{e.find_no} · {s('find_'+e.find_kind)}</span>}
        <span>{[e.name,e.sku,e.scanned_code||e.ean].filter(Boolean).join(' · ')}</span>
        {e.section_name && <span>{e.section_name}</span>}
        {e.linked_sku && <b>{e.linked_sku}</b>}
        {e.question && <span>{e.question}</span>}
        {(e.linked_sku || e.question) && e.after_count!=null &&
          <span>{Number(e.after_count).toLocaleString(i18n.language)} {s('units.'+e.unit)}</span>}
        {e.moved_quantity && <b>{e.from_section_name||s('noSection')} → {e.to_section_name} · {Number(e.moved_quantity).toLocaleString(i18n.language)} {s('units.'+e.unit)}</b>}
        {e.action==='edit' && e.after_count==null && <b>{s('notChecked')}</b>}
        {e.after_count!=null && !e.moved_quantity && !e.linked_sku && !e.question && !(e.action==='scan' && e.find_no) && <b>
          {!(e.action==='describe_find' && e.find_no) && <>{e.before_count===null?'—':Number(e.before_count).toLocaleString(i18n.language)} → </>}
          {Number(e.after_count).toLocaleString(i18n.language)} {t('stocktake.units.'+e.unit,{defaultValue:e.unit || ''})}</b>}
        {e.expected_reference && <span>{e.expected_reference} · {e.documented_quantity} {s('units.pcs')}</span>}
        {e.note && <span>{e.note}</span>}
        <small>{new Date(e.created_at).toLocaleString(i18n.language)} · {e.actor}</small></li>)}</ol>}</>}
  </details>;
}

const outcomes=['match','missing','extraKnown','extraUnknown','missingNoCard','unconfirmed','notChecked'] as const;
export function StocktakeOutcome({session,scope}:{session:CountSession;scope:string}) {
  const {t,i18n}=useTranslation(), s=(key:string)=>t('stocktake.'+key);
  const [filter,setFilter]=useState(''),[page,setPage]=useState(0),[printing,setPrinting]=useState(false);
  const rows=useMemo(()=>session.lines.map(line=>({line,type:outcome(line)})),[session.lines]);
  const selected=useMemo(()=>rows.filter(r=>!filter||r.type===filter),[rows,filter]);
  const locations=!!session.sections?.length, finds=rows.some(row=>row.line.find_no!=null);
  const headings=['outcome','name','parent','sku','ean','expected','scanned','difference','unit','refSource',
    ...(locations?['sections']:[]),...(finds?['findNumber']:[])].map(s);
  const findExtras=['brand','category','mpn','size_label','colour','note'] as const;
  function cells({line,type}:typeof rows[number], forExport=false) {
    const actual=line.counted, expected=line.expected;
    const delta=expected===null ? null : Number(actual)-Number(expected);
    const number=(v:string|number|null)=>v===null?'—':forExport?String(Number(v)):Number(v).toLocaleString(i18n.language);
    return [s(type),line.name||(!forExport && line.note)||'—',line.family_name||'',line.sku||'',line.ean||'',
      number(expected),number(actual),type==='notChecked'?'—':number(delta),t('stocktake.units.'+line.unit,{defaultValue:line.unit}),line.expected_reference||'',
      ...(locations ? [allocations(line,session.sections!,s('noSection')).map(x=>x.name+' · '+number(x.count)).join(' / ')] : []),
      ...(finds ? [line.find_no ? '#'+line.find_no+' · '+s('find_'+line.find_kind) : ''] : []),
      ...(finds && forExport ? findExtras.map(key=>line[key]||'') : [])];
  }
  useEffect(()=>{
    const before=()=>flushSync(()=>setPrinting(true)), after=()=>setPrinting(false);
    window.addEventListener('beforeprint',before);window.addEventListener('afterprint',after);
    return ()=>{window.removeEventListener('beforeprint',before);window.removeEventListener('afterprint',after);};
  },[]);
  const title=session.warehouse+' · '+scope+' · '+new Date(session.closed_at!).toLocaleString(i18n.language);
  return <section className="st-outcomes st-evidence"><h2>{s('finalReport')}</h2><p>{title}</p>
    <div className="st-toolbar st-noprint"><label>{s('outcome')}<select value={filter} onChange={e=>{setFilter(e.target.value);setPage(0);}}>
      <option value="">{s('all')}</option>{outcomes.map(k=><option key={k} value={k}>{s(k)} ({rows.filter(row=>row.type===k).length})</option>)}</select></label>
      <button onClick={()=>downloadCategoryCsv('inventura-'+session.id+'-'+(filter||'all')+'.csv',spreadsheetCsv([[s('warehouseReport'),s('scope'),s('closedDate'),...headings,...(finds?findExtras.map(s):[])],
        ...selected.map(row=>[session.warehouse,scope,session.closed_at,...cells(row,true)])]))}>{s('csv')}</button>
      <button onClick={()=>{flushSync(()=>setPrinting(true));window.print();}}>{s('print')}</button></div>
    <details className="st-noprint">
      <summary>{s(filter||'all')} · {selected.length} · {t('itemCounts.title')}</summary>
      <ItemCounts label={t('itemCounts.stock')} columns={[identifiedCards(selected.map(row => row.line), s(filter||'all'))]}/>
      <p>{t('itemCounts.stockHelp')}</p>
    </details>
    <p className="st-print-count">{s(filter||'all')} · {selected.length}</p>
    <div className="st-scroll"><table><thead><tr>{headings.map(h=><th key={h}>{h}</th>)}</tr></thead><tbody>
      {(printing?selected:selected.slice(page*75,(page+1)*75)).map(row=><tr key={row.line.key}>{cells(row).map((cell,i)=><td key={i}>
        {i===1 && !printing ? <StocktakeItemLink row={row.line} warehouse={session.warehouse_code}/> : cell}</td>)}</tr>)}
    </tbody></table></div>
    {selected.length>75 && <nav className="st-toolbar st-noprint"><button disabled={!page} onClick={()=>setPage(page-1)}>{s('previous')}</button>
      <span>{page+1} / {Math.ceil(selected.length/75)}</span><button disabled={(page+1)*75>=selected.length} onClick={()=>setPage(page+1)}>{s('next')}</button></nav>}
  </section>;
}
