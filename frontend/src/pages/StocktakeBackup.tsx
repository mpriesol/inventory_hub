import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { hubRequest,hubUser } from '../api/access';
import { downloadCategoryCsv,spreadsheetCsv } from '../utils/categoryMappingCsv';
import type { CountSession } from './stocktakeReport';

interface Saved {key:string;sku:string|null;ean:string|null;name:string|null;unit:string;opening:string|null;before:string|null;counted:string|null}
interface Change {sku:string;name:string;unit:string;from_qty:string;to_qty:string|null;blocked?:string}
interface Restore {id:string;preview_hash:string;prepared_by:string;expires_at:string;plan:Change[];approved_at:string|null;approved_by:string|null}
interface Backup {captured_at:string;baseline:Saved[];changes:Change[];restore:Restore|null}

export function StocktakeBackup({session,onRestored}:{session:CountSession;onRestored:()=>void}) {
  const {t,i18n}=useTranslation(), s=(key:string)=>t('stocktake.'+key);
  const base='/api/stocktakes/'+session.id, user=hubUser(), actor=user?.id==null?null:'user:'+user.id;
  const [backup,setBackup]=useState<Backup|null>(null),[loaded,setLoaded]=useState(false),[page,setPage]=useState(0);
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[checked,setChecked]=useState(false),[reload,setReload]=useState(0);
  const [stale,setStale]=useState(false);
  const requestId=useRef<string|null>(null), sending=useRef(false), active=useRef(true);
  const describe=(reason:any)=>t('stocktake.errors.'+(reason?.code||''),{defaultValue:s('reviewError')});
  useEffect(()=>{
    active.current=true;
    const abort=new AbortController();
    hubRequest<Backup|null>(base+'/backup',undefined,abort.signal).then(result=>{
      if(!abort.signal.aborted){setBackup(result);setLoaded(true);setError('');setChecked(false);}
    }).catch(e=>{if(!abort.signal.aborted)setError(describe(e));});
    return ()=>{active.current=false;abort.abort();};
  },[base,session.revision,reload]);
  function csv() {
    if(!backup)return;
    const keys=['name','sku','ean','unit','openingCount','beforeAcceptance','scanned'];
    downloadCategoryCsv('inventura-zaloha-'+session.id+'.csv',spreadsheetCsv([keys.map(s),
      ...backup.baseline.map(r=>[r.name,r.sku,r.ean,s('units.'+r.unit),r.opening??'?',r.before??'?',r.counted??'—'])]));
  }
  async function submit(confirm:boolean) {
    if(!backup||!actor||!checked||sending.current)return;
    if(confirm && !window.confirm(s('restoreConfirm')))return;
    sending.current=true;setBusy(true);setError('');
    try {
      if(!confirm)requestId.current??=crypto.randomUUID();
      const last=backup.restore;
      const result=await hubRequest<Restore>(base+(confirm?'/restore/confirm':'/restore/preview'),
        confirm?{preview_id:last!.id,preview_hash:last!.preview_hash,confirmed:true}:{request_id:requestId.current});
      if(active.current){setBackup({...backup,restore:result});setChecked(false);setStale(false);requestId.current=null;if(result.approved_at)onRestored();}
    }catch(e){if(active.current){setError(describe(e));if((e as any)?.status<500){requestId.current=null;setChecked(false);if(confirm&&(e as any)?.status===409)setStale(true);}}}
    finally{sending.current=false;if(active.current)setBusy(false);}
  }
  const last=backup?.restore,expired=!!last && Date.parse(last.expires_at)<=Date.now();
  const blocked=!!last?.plan.some(r=>r.blocked), final=!!last&&!blocked&&!expired&&!stale;
  const number=(v:string|null)=>v==null?'?':Number(v).toLocaleString(i18n.language);
  return <section className="st-evidence"><h3>{s('backupTitle')}</h3>
    {error && <p role="alert">{error}</p>}
    {!backup && <p>{s(loaded?'legacyBackup':'loadingBackup')}</p>}
    <button disabled={busy} onClick={()=>setReload(n=>n+1)}>{s('refreshBackup')}</button>
    {backup && <><p>{new Date(backup.captured_at).toLocaleString(i18n.language)} · {backup.baseline.length} {s('backupRows')}</p>
      <details><summary>{s('showBackup')}</summary><button onClick={csv}>{s('backupCsv')}</button>
        <div className="st-scroll"><table><thead><tr>{['name','sku','openingCount','beforeAcceptance','unit'].map(k=><th key={k}>{s(k)}</th>)}</tr></thead>
          <tbody>{backup.baseline.slice(page*75,(page+1)*75).map(r=><tr key={r.key}><td>{r.name||r.ean}</td><td>{r.sku}</td><td>{number(r.opening)}</td>
            <td>{number(r.before)}</td><td>{s('units.'+r.unit)}</td></tr>)}</tbody></table></div>
        {backup.baseline.length>75 && <nav className="st-toolbar"><button disabled={page===0} onClick={()=>setPage(n=>n-1)}>{s('previous')}</button>
          <span>{page+1} / {Math.ceil(backup.baseline.length/75)}</span><button disabled={(page+1)*75>=backup.baseline.length} onClick={()=>setPage(n=>n+1)}>{s('next')}</button></nav>}</details>
      {last?.approved_at ? <p><strong>{s('restored')}</strong> · {last.approved_by} · {new Date(last.approved_at).toLocaleString(i18n.language)}</p> :
        backup.changes.length>0 && <details><summary>{s('restoreTitle')}</summary><p className="st-stock-warning">{s('restoreWarning')}</p>
          <div className="st-scroll"><table><thead><tr>{['sku','name','afterAcceptance','restoreTarget','unit'].map(k=><th key={k}>{s(k)}</th>)}</tr></thead>
            <tbody>{(last?.plan||backup.changes).map(r=><tr key={r.sku}><td>{r.sku}</td><td>{r.name}</td><td>{number(r.from_qty)}</td>
              <td>{r.to_qty===null?s('unconfirmed'):number(r.to_qty)}{r.blocked && ' · '+s('restoreBlocked')}</td><td>{s('units.'+r.unit)}</td></tr>)}</tbody></table></div>
          {blocked && <p role="alert">{s('errors.stocktake_restore_changed')}</p>}
          {(expired||stale) && <p>{s('newPreviewNeeded')}</p>}
          {final && <p>{s('firstApprovedBy')} {last!.prepared_by} · {s('secondRequired')}</p>}
          <label className="st-check"><input type="checkbox" checked={checked} disabled={busy||!actor||(final && last?.prepared_by===actor)}
            onChange={e=>setChecked(e.target.checked)}/>{s('restoreChecked')}</label>
          <button disabled={!checked||busy||!actor||(final && last?.prepared_by===actor)}
            onClick={()=>void submit(final)}>{s(final?'restoreFinal':'restoreFirst')}</button></details>}
    </>}
  </section>;
}
