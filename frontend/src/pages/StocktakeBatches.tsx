import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { hubRequest, hubUser } from '../api/access';
import { StockCardLink } from '../components/product/StockCardLink';
import type { CountSession, FindKind } from './stocktakeReport';

interface Item {
  find_no:number; version:number; updated_at:string; find_kind:FindKind;
  ean:string|null; name:string|null; brand:string|null; category:string|null; mpn:string|null;
  size_label:string|null; colour:string|null; note:string|null; quantity:string; unit:string;
  sections:{name:string|null; quantity:string}[];
}
interface BatchFile {
  format:'hub-stocktake-v1'; stocktake_id:string; batch_id:string; number:number; items:Item[];
  results:{find_no:number;version:number;sku:string|null;question:string|null}[];
}
interface Batch {batch_id:string; number:number; created_at:string; count:number; returned:boolean}
interface Finding extends Item {
  status:'ready'|'sent'|'resolved'|'question'|'changed'; sku:string|null; question:string|null;
  product_id?:number|null; batch_id?:string|null;
  card?:{product_id:number;sku:string;name:string;unit:string;ean:string|null;brand:string|null}|null;
}
interface Overview {ready:number; batches:Batch[]; cases:Finding[]}
interface Review {preview_hash:string; applied:boolean; replayed:boolean; number:number; items:Finding[]}

function download(file:BatchFile,sample:boolean) {
  const blob=new Blob([JSON.stringify(file,null,2)],{type:'application/json;charset=utf-8'});
  const url=URL.createObjectURL(blob), anchor=document.createElement('a');
  anchor.href=url;
  anchor.download=(sample?'vysledok-':'nalezy-')+file.stocktake_id+'-'+file.number+'.json';
  document.body.appendChild(anchor);
  try {anchor.click();} finally {anchor.remove(); window.setTimeout(()=>URL.revokeObjectURL(url),1000);}
}
async function readFile(file:File):Promise<BatchFile> {
  const text=typeof file.text==='function' ? await file.text() : await new Promise<string>((resolve,reject)=>{
    const reader=new window.FileReader();
    reader.onload=()=>resolve(String(reader.result)); reader.onerror=reject; reader.readAsText(file);
  });
  return JSON.parse(text.replace(/^\uFEFF/,''));
}

export function StocktakeBatches({session,disabled,onApplied,onCard,refreshCount}:{
  session:CountSession; disabled:boolean; onApplied:(id:string)=>Promise<void>; onCard:(open:boolean)=>void; refreshCount:number;
}) {
  const {t,i18n}=useTranslation(), s=(key:string)=>t('stocktake.batches.'+key);
  const base='/api/stocktakes/'+session.id+'/findings';
  const [open,setOpen]=useState(!!session.practice && !session.closed_at);
  const [data,setData]=useState<Overview|null>(null), [reload,setReload]=useState(0);
  const [loadingError,setLoadingError]=useState(false), [error,setError]=useState(''), [notice,setNotice]=useState('');
  const [review,setReview]=useState<{file:BatchFile;preview:Review}|null>(null);
  const [busy,setBusy]=useState(false), active=useRef(true), running=useRef(false);
  const locked=disabled || busy;
  const exportKey='hub-stocktake-export:'+(hubUser()?.id??'operator')+':'+session.id;
  const [pending,setPending]=useState(()=>{
    try {return sessionStorage.getItem(exportKey)||'';} catch {return '';}
  });
  const refresh=()=>setReload(n=>n+1);
  // Ordinary scans of a known card don't need another request for the entire findings history.
  const versions=useMemo(()=>session.lines.filter(row=>row.find_no!=null)
    .map(row=>row.find_no+':'+row.version).join(','),[session.lines]);
  useEffect(()=>{active.current=true; return ()=>{active.current=false;};},[]);
  useEffect(()=>{
    const abort=new AbortController();
    hubRequest<Overview>(base,undefined,abort.signal)
      .then(summary=>{if(!abort.signal.aborted){setData(summary);setLoadingError(false);}})
      .catch(()=>{if(!abort.signal.aborted)setLoadingError(true);});
    return ()=>abort.abort();
  },[base,versions,session.closed_at,reload,refreshCount]);
  function remember(id:string) {
    setPending(id);
    try {if(id)sessionStorage.setItem(exportKey,id); else sessionStorage.removeItem(exportKey);}
    catch { /* The same UUID survives in memory until the tab is closed. */ }
  }
  async function run(work:()=>Promise<void>) {
    if(locked || running.current)return;
    running.current=true;setBusy(true);setError('');setNotice('');
    try {await work();}
    catch(e) {
      if(active.current) {
        const code=(e as any)?.code;
        setError(t('stocktake.errors.'+code,{defaultValue:t('stocktake.failure')}));
        refresh();
      }
    } finally {running.current=false;if(active.current)setBusy(false);}
  }
  function exportFile(batch?:Batch,sample=false) {
    void run(async()=>{
      let result:BatchFile;
      if(batch) {
        result=await hubRequest<BatchFile>(base+'/'+batch.batch_id+(sample?'/sample':''));
        if(!sample && pending===batch.batch_id)remember('');
      } else {
        const id=pending||crypto.randomUUID();
        remember(id);
        try {result=await hubRequest<BatchFile>(base+'/export',{request_id:id});}
        catch(e) {
          if((e as any)?.status>=400 && (e as any)?.status<500)remember('');
          throw e;
        }
        remember('');
      }
      if(!active.current)return;
      refresh();
      download(result,sample);
      setNotice(t('stocktake.batches.downloaded',{number:result.number,total:result.items.length}));
    });
  }
  async function completed(result:Review) {
    setReview(null);
    setNotice(t('stocktake.batches.'+(result.replayed?'replayed':'applied'),{number:result.number}));
    refresh();
    try {await onApplied(session.id);}
    catch {if(active.current)setError(s('reloadCount'));}
  }
  function previewFile(upload:File) {
    void run(async()=>{
      setReview(null);
      let file:BatchFile;
      try {
        file=await readFile(upload);
        if(file?.format!=='hub-stocktake-v1'||file.stocktake_id!==session.id||!Array.isArray(file.results))throw Error();
      } catch {setError(t('stocktake.errors.stocktake_batch_file'));return;}
      if(!active.current)return;
      const preview=await hubRequest<Review>(base+'/preview',{file});
      if(!active.current)return;
      if(preview.applied)await completed(preview);
      else setReview({file,preview});
    });
  }
  function confirm() {
    if(!review || session.closed_at)return;
    void run(async()=>{
      try {
        const result=await hubRequest<Review>(base+'/confirm',{
          file:review.file,preview_hash:review.preview.preview_hash,confirmed:true,
        });
        if(active.current && result.applied)await completed(result);
      } catch(e) {
        if((e as any)?.status>=400 && (e as any)?.status<500)setReview(null);
        throw e;
      }
    });
  }
  function quantity(value:string,unit:string) {
    return Number(value).toLocaleString(i18n.language)+' '+t('stocktake.units.'+unit,{defaultValue:unit});
  }
  function finding(row:Finding,preview=false) {
    const title=[row.brand,row.name,row.size_label,row.colour].filter(Boolean).join(' · ');
    const sku=row.card?.sku||row.sku;
    return <details key={row.find_no} data-status={row.status} className="st-batch-row">
      <summary><b>#{row.find_no}</b> {title||row.note||row.ean} · {quantity(row.quantity,row.unit)}
        <strong>{s(preview && row.status==='resolved'?'link':row.status)}</strong>
        {row.status==='resolved' && sku && <span>{sku}{row.card && ' · '+row.card.name}</span>}
        {row.question && <span>{row.question}</span>}
      </summary>
      <div>
        <p>{[t('stocktake.find_'+row.find_kind),row.ean,row.mpn,row.category].filter(Boolean).join(' · ')}</p>
        <p>{row.note}</p>
        <p>{row.sections.map(place=>(place.name??t('stocktake.noSection'))+' · '+quantity(place.quantity,row.unit)).join(' / ')}</p>
        {row.status==='resolved' && sku && <p><StockCardLink className="st-item-link" productId={row.card?.product_id??row.product_id}
          sku={sku} warehouseCode={session.warehouse_code} onOpenChange={onCard}>{sku}</StockCardLink>
          {row.card && ' · '+[row.card.name,row.card.brand,row.card.ean].filter(Boolean).join(' · ')}</p>}
        {row.status==='question' && !session.closed_at && <p>{s('questionHint')}</p>}
        {row.status==='changed' && !session.closed_at && <p>{s('changedHint')}</p>}
        <small>{new Date(row.updated_at).toLocaleString(i18n.language)} · {s('version')} {row.version}</small>
      </div>
    </details>;
  }
  const ready=data?.ready??0;
  return <details className="st-batches" open={open} onToggle={e=>{
    const expanded=e.currentTarget.open;
    if(expanded && !open)refresh();
    setOpen(expanded);
  }}>
    <summary>{s('title')} <b className={ready>=10?'st-batch-ready':''}>
      {loadingError?'?':data?t('stocktake.batches.readySummary',{total:ready}):'…'}</b>
      {!!data?.cases.some(row=>row.status==='question') && <span> · {s('question')} {data.cases.filter(row=>row.status==='question').length}</span>}
    </summary>
    {open && <>
      {session.practice && !session.closed_at ? <p className="st-batch-practice">{s('practiceHint')}</p>
        : <p>{s(session.closed_at?'closedHint':'intro')}</p>}
      <div className="st-toolbar">
        {!session.closed_at && <button className="st-primary st-batch-export" disabled={locked||(!pending && (!ready||loadingError))}
          onClick={()=>exportFile()}>{pending?s('exportRetry'):ready>=10?s('exportTen'):ready?t('stocktake.batches.exportRest',{total:ready}):s('export')}</button>}
        <button type="button" disabled={locked} onClick={refresh}>{t('stocktake.refresh')}</button>
      </div>
      {loadingError && <p role="alert" className="st-error">{s('loadError')}</p>}
      {!!data?.batches.length && <ul className="st-batch-history">{data.batches.map(batch=>
        <li key={batch.batch_id}><span><b>{s('batch')} {batch.number}</b> · {batch.count} · {s(batch.returned?'returned':'sent')}</span>
          <small>{new Date(batch.created_at).toLocaleString(i18n.language)}</small>
          <button className="st-batch-download" disabled={locked} onClick={()=>exportFile(batch)}>{s('download')}</button>
          {session.practice && batch.number===1 && !session.closed_at &&
            <button className="st-batch-sample" disabled={locked} onClick={()=>exportFile(batch,true)}>{s('sample')}</button>}
        </li>)}</ul>}
      {!session.closed_at && <label>{s('upload')}<input type="file" accept=".json,application/json" disabled={locked}
        onChange={e=>{const file=e.target.files?.[0];e.target.value='';if(file)previewFile(file);}}/></label>}
      {busy && <p role="status">{t('common.loading')}</p>}
      {error && <p role="alert" className="st-error">{error}</p>}
      {notice && <p role="status" className="st-batch-message">{notice}</p>}
      {review && !session.closed_at && <section className="st-batch-preview">
        <h2>{s('preview')} · {s('batch')} {review.preview.number}</h2>
        <p>{s('previewHint')}</p>
        {review.preview.items.map(row=>finding(row,true))}
        <div className="st-toolbar">
          <button className="st-primary st-batch-confirm" disabled={locked} onClick={confirm}>{s('confirm')}</button>
          <button type="button" disabled={locked} onClick={()=>setReview(null)}>{t('stocktake.cancel')}</button>
        </div>
      </section>}
      {!!data?.cases.length && <div className="st-batch-cases"><h2>{s('cases')} · {data.cases.length}</h2>
        {data.cases.map(row=>finding(row))}
      </div>}
    </>}
  </details>;
}
