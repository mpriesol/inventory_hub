import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { accessRevision, hubRequest, hubUser } from '../api/access';

type Report = {counts: Record<string,number>; issues:{target:string;error:string;can_close?:boolean}[]};
type Settings = {daily:boolean;revision:number;last_error?:string};
const root='/api/atomer-availability';
function useRemote<T>(path:string) {
  const [value,setValue]=useState<T|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  const [refresh,setRefresh]=useState(0);
  useEffect(()=>{setValue(null);},[path]);
  useEffect(()=>{
    const abort=new AbortController(); setError('');
    hubRequest<T>(path,undefined,abort.signal).then(v=>{if(!abort.signal.aborted)setValue(v);})
      .catch(e=>{if(!abort.signal.aborted)setError(e.code || 'failed');});
    return ()=>abort.abort();
  },[path,refresh]);
  async function act(url:string,payload:object,method:'POST'|'PUT'='POST') {
    if(busy)return;
    const rev=accessRevision();setBusy(true);setError('');
    try {const result=await hubRequest<T>(url,payload,undefined,method);if(rev===accessRevision()){setValue(result);return true;}}
    catch(e){if(rev===accessRevision())setError((e as {code?:string}).code||'failed');}
    finally {if(rev===accessRevision())setBusy(false);}
  }
  return {value,error,busy,act,refresh:()=>setRefresh(i=>i+1)};
}
function Message({code}:{code:string}) {
  const {t}=useTranslation();
  return <p role="alert">{t('xtrek.delivery_'+code,{defaultValue:t('xtrek.delivery_failed')})} {code==='xtrek_credentials_missing' &&
    <Link to="/settings/connections/atomer#orders">{t('xtrek.connect')}</Link>}</p>;
}
export function XtrekDeliverySettings() {
  const {t}=useTranslation(),path=root+'/delivery/settings',api=useRemote<Settings>(path);
  return <section className="atomer-panel"><h2>{t('xtrek.directTitle')}</h2>
    {api.value && <><p>{t(api.value.daily?'xtrek.dailyPushOn':'xtrek.dailyPushOff')}</p>
      <button disabled={api.busy} onClick={()=>api.act(path,{revision:api.value!.revision,daily:!api.value!.daily},'PUT')}>{t(api.value.daily?'xtrek.pausePush':'xtrek.startPush')}</button></>}
    {(api.error || api.value?.last_error) && <Message code={api.error || api.value!.last_error!}/>}
  </section>;
}
export function XtrekDeliveryRun({run,revision,sent}:{run:string;revision:number;sent?:()=>void}) {
  const {t}=useTranslation(),path=root+'/runs/'+encodeURIComponent(run)+'/delivery',api=useRemote<Report>(path);
  const counts=api.value?.counts || {};
  const working=!!(counts.queued||counts.sending||counts.verify);
  useEffect(()=>{if(working){const timer=window.setTimeout(api.refresh,5000);return ()=>window.clearTimeout(timer);}},[working,api.value]);
  const admin=!hubUser()||hubUser()?.role==='admin';
  return <section className="atomer-panel"><h3>{t('xtrek.directTitle')}</h3>
    {Object.keys(counts).length>0 && <p>{Object.entries(counts).map(([k,v])=>t('xtrek.deliveryState_'+k)+' '+v).join(' · ')}</p>}
    {api.value && !Object.keys(counts).length && admin && <><small className="xtrek-effect">{t('xtrek.atomerEffect')}</small>
      <button data-testid="xtrek-send-changes" disabled={api.busy} onClick={async()=>{if(await api.act(path,{expected_revision:revision}))sent?.();}}>{t('xtrek.sendReviewed')}</button></>}
    {!!counts.review && <><ul>{api.value?.issues.map(i=><li key={i.target}>{i.target} · {t('xtrek.delivery_'+i.error,{defaultValue:t('xtrek.delivery_failed')})} {admin && i.can_close &&
        <button disabled={api.busy} onClick={()=>api.act(path+'/close',{target:i.target})}>{t('xtrek.closeAttempt')}</button>}</li>)}</ul>
      {admin && <button disabled={api.busy} onClick={()=>api.act(path+'/check',{})}>{t('xtrek.readAgain')}</button>}</>}
    {api.error && <><Message code={api.error}/><button onClick={api.refresh}>{t('atomerAvailability.refresh')}</button></>}
  </section>;
}
export function InvoiceAtomerLink({invoice}:{invoice:number}) {
  const {t}=useTranslation(),path='/api/atomer-billing/invoices/'+invoice+'/atomer',api=useRemote<{status:string;error:string|null;can_retry?:boolean}>(path);
  useEffect(()=>{if(api.value && ['queued','sending','verify'].includes(api.value.status)){
    const timer=window.setTimeout(api.refresh,5000);return ()=>window.clearTimeout(timer);}},[api.value]);
  if (!api.value) return api.error ? <Message code={api.error}/> : null;
  if (api.value.status === 'not_requested') return <div><button disabled={api.busy} onClick={()=>api.act(path,{})}>
    {t('xtrek.attachInvoice')}</button>{api.error && <Message code={api.error}/>}</div>;
  return <section><strong>{t('xtrek.orderLink')}</strong><p>{t('xtrek.deliveryState_'+api.value.status)}</p>
    {api.value.error && <Message code={api.value.error}/>}
    {api.value.status==='review' && api.value.can_retry && <button disabled={api.busy} onClick={()=>api.act(path+'/retry',{})}>{t('xtrek.retryLink')}</button>}
    {api.value.status==='review' && <button disabled={api.busy} onClick={()=>api.act(path+'/check',{})}>{t('xtrek.readAgain')}</button>}</section>;
}
