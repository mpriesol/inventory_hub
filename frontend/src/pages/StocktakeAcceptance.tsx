import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { hubRequest, hubUser } from '../api/access';
import { StocktakeBackup } from './StocktakeBackup';
import { itemTitle } from './StocktakeItemLink';
import type { CountSession } from './stocktakeReport';

interface Entry {
  key:string; name:string|null; sku:string|null; ean:string|null; unit:string;
  expected:string|null; counted:string|null; target:string|null; delta?:string; reason?:string; starts_tracking?:boolean;
}
interface Review {
  id:string; preview_hash:string; include_unseen:boolean; require_second:boolean; prepared_by:string; prepared_at:string; expires_at:string;
  first_approved_at:string|null; first_approved_by:string|null; accepted_at:string|null; accepted_by:string|null; result:{applied:number;exceptions:number}|null;
  plan:{changes:Entry[];exceptions:Entry[];unchanged:number};
}
export function StocktakeAcceptance({session,onAccepted}:{session:CountSession;onAccepted:()=>void}) {
  const {t,i18n}=useTranslation(), s=(key:string)=>t('stocktake.'+key);
  const base='/api/stocktakes/'+session.id+'/acceptance';
  const [review,setReview]=useState<Review|null>(null),[include,setInclude]=useState(false),[checked,setChecked]=useState(false);
  const user=hubUser(), actor=user?.id==null ? null : 'user:'+user.id;
  const [busy,setBusy]=useState(true),[error,setError]=useState(''),[stale,setStale]=useState(false);
  const inFlight=useRef(false), pending=useRef<string|null>(null), active=useRef(true);
  const describe=(e:any)=>t('stocktake.errors.'+(e?.code || ''),{defaultValue:s('reviewError')});
  useEffect(()=>{
    active.current=true;
    const abort=new AbortController();
    hubRequest<Review|null>(base,undefined,abort.signal).then(data=>{
      if(!abort.signal.aborted){setReview(data);setInclude(data?.include_unseen ?? false);setChecked(false);}
    }).catch(e=>{if(!abort.signal.aborted)setError(describe(e));}).finally(()=>{if(!abort.signal.aborted)setBusy(false);});
    return ()=>{active.current=false;abort.abort();};
  },[base,session.revision]);
  async function submit(action:'preview'|'approve'|'confirm') {
    const confirm=action==='confirm', signing=action!=='preview';
    if(inFlight.current || (signing && (!actor||!checked||!review||stale)))return;
    if(confirm && !window.confirm(s('finalConfirm')))return;
    inFlight.current=true;setBusy(true);setError('');
    try {
      if(!signing) pending.current ??= crypto.randomUUID();
      const value=signing ? await hubRequest<Review>(base+'/'+action,{preview_id:review!.id,preview_hash:review!.preview_hash,confirmed:true})
        : await hubRequest<Review>(base+'/preview',{request_id:pending.current,include_unseen:include,require_second:true});
      if(active.current){setReview(value);setChecked(false);setStale(false);pending.current=null;if(signing)onAccepted();}
    } catch(e) {
      if(active.current){
        setError(describe(e));
        if((e as any)?.status>=400 && (e as any)?.status<500){pending.current=null;if(signing && (e as any)?.status===409){setStale(true);setChecked(false);}}
      }
    } finally {inFlight.current=false;if(active.current)setBusy(false);}
  }
  function changeOptions(value:boolean) {setInclude(value);setReview(null);setChecked(false);setStale(false);pending.current=null;}
  const number=(n:string|null|undefined)=>n==null?'?':Number(n).toLocaleString(i18n.language);
  const expired=!!review && Date.parse(review.expires_at)<=Date.now();
  const reason=(key:string)=>t('stocktake.reasons.'+key,{defaultValue:s('needsCheck')+' ('+key+')'});
  const finds=useMemo(()=>new Map(session.lines.filter(line=>line.find_no).map(line=>[line.key,line])),[session.lines]);
  return <section className="st-evidence st-accept"><h2>{s('acceptTitle')}</h2>
    {!review?.accepted_at && <><label className="st-check"><input type="checkbox" checked={include} disabled={busy || !!pending.current}
      onChange={e=>changeOptions(e.target.checked)}/>{s('includeUnseen')}</label>
      <p className="st-stock-warning">{s('overwriteWarning')}</p>
      <button disabled={busy||!actor} onClick={()=>void submit('preview')}>{s('makePreview')}</button>
      {!actor && <p>{s('errors.stocktake_named_approver')}</p>}</>}
    {error && <p role="alert" className="st-error">{error}</p>}
    {review && <><p><strong>{s(review.accepted_at?(review.plan.exceptions.length?'acceptedWithExceptions':'acceptedResult'):'reviewTitle')}</strong> · {review.plan.changes.length} {s('changes')}
      {' · '}{review.plan.unchanged} {s('unchanged')} · {review.plan.exceptions.length} {s('exceptions')}</p>
      <div className="st-scroll"><table><thead><tr>{['name','sku','expected','target','difference','unit'].map(k=><th key={k}>{s(k)}</th>)}</tr></thead><tbody>
        {review.plan.changes.map(row=><tr key={row.key}><td>{row.name}</td><td>{row.sku}</td><td>{number(row.expected)}</td>
          <td>{number(row.target)}{row.starts_tracking && ' · '+s('startsTracking')}</td><td>{number(row.delta)}</td><td>{s('units.'+row.unit)}</td></tr>)}</tbody></table></div>
      {!!review.plan.exceptions.length && <details><summary>{s('exceptions')} ({review.plan.exceptions.length})</summary>
        <ul>{review.plan.exceptions.map(row=>{
          const find=finds.get(row.key);
          return <li key={row.key}>{find ? itemTitle(find,s('unknown')) : [row.name,row.sku || row.ean].filter(Boolean).join(' · ')} · {reason(row.reason!)}</li>;
        })}</ul></details>}
      {review.first_approved_by && <p>{s('firstApprovedBy')} {review.first_approved_by} · {new Date(review.first_approved_at!).toLocaleString(i18n.language)}</p>}
      {review.accepted_at ? <><p>{s('acceptedBy')} {review.accepted_by} · {new Date(review.accepted_at).toLocaleString(i18n.language)}</p>
        <StocktakeBackup session={session} onRestored={onAccepted}/></> :
        <><p>{s('costHelp')}</p>{review.first_approved_at && <p>{s('secondRequired')}</p>}
          <label className="st-check"><input type="checkbox" checked={checked} disabled={busy||stale||expired||!actor||actor===review.first_approved_by}
          onChange={e=>setChecked(e.target.checked)}/>{s('reviewChecked')}</label>
          {(stale||expired) && <p>{s('newPreviewNeeded')}</p>}
          <button disabled={!checked||busy||stale||expired||!actor||actor===review.first_approved_by}
            onClick={()=>void submit(review.first_approved_at?'confirm':'approve')}>{s(review.first_approved_at?'commitStock':'firstApprove')}</button></>}

    </>}
  </section>;
}
