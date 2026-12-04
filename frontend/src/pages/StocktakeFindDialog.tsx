import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { CountLine, PendingFind } from './stocktakeReport';

const fields = ['name','brand','size_label','colour'] as const;
type Values = Record<typeof fields[number] | 'note',string>;
export type FindDescription = Values & {action:'describe_find';scan_id:string};

export function StocktakeFindDialog({find,row,busy,error,retry,onSave}:{find:PendingFind;row?:CountLine;
  busy:boolean;error:string;retry:boolean;onSave:(input:FindDescription)=>void}) {
  const {t}=useTranslation(), s=(key:string)=>t('stocktake.'+key);
  const dialog=useRef<HTMLDialogElement>(null);
  const draftKey='hub-stocktake-find:'+find.scan_id;
  const [values,setValues]=useState<Values>(()=>{
    const initial={name:row?.name||'',brand:row?.brand||'',size_label:row?.size_label||'',colour:row?.colour||'',note:row?.note||''};
    try {
      const draft=JSON.parse(sessionStorage.getItem(draftKey)||'null');
      if(draft && [...fields,'note'].every(k=>typeof draft[k]==='string')) return draft;
    } catch { /* The server retains the outstanding scan. */ }
    return initial;
  });
  useEffect(()=>{
    const el=dialog.current!;
    if(typeof el.showModal==='function') el.showModal(); else el.setAttribute('open','');
    return ()=>{if(typeof el.close==='function') el.close();};
  },[]);
  function update(key:keyof Values,value:string) {
    const next={...values,[key]:value};setValues(next);
    try {sessionStorage.setItem(draftKey,JSON.stringify(next));} catch { /* Keep the editable draft in memory. */ }
  }
  return <dialog ref={dialog} className="st-dialog st-find" aria-labelledby="stocktake-find-title" onCancel={e=>e.preventDefault()}>
    <h2 id="stocktake-find-title">{s('unknownFindTitle')}</h2><p><strong>{s('ean')} {find.ean}</strong></p><p>{s('unknownFindHelp')}</p>
    <form onSubmit={e=>{e.preventDefault();if(!busy && (retry || values.note.trim())) onSave({...values,note:values.note.trim(),action:'describe_find',scan_id:find.scan_id});}}>
      <label>{s('requiredFindNote')}<textarea required autoFocus rows={3} maxLength={500} disabled={busy||retry}
        value={values.note} onChange={e=>update('note',e.target.value)}/></label>
      <div className="st-find-fields">{fields.map(k=><label key={k}>{s(k)}<input maxLength={160} value={values[k]}
        disabled={busy||retry} onKeyDown={e=>{if(e.key==='Enter')e.preventDefault();}} onChange={e=>update(k,e.target.value)}/></label>)}</div>
      {error && <p role="alert">{error}</p>}
      <button disabled={busy||(!retry&&!values.note.trim())}>{s(retry?'retry':'saveFind')}</button>
    </form>
  </dialog>;
}
