import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { CountLine, PendingFind } from './stocktakeReport';

export const findFields = ['name','brand','size_label','colour','category','mpn'] as const;
const units = ['pcs','pair','pack','m'] as const;
type Values = Record<typeof findFields[number] | 'note',string>;
export type FindDescription = Values & {action:'describe_find';scan_id:string;quantity?:string;unit?:string};

export function StocktakeFindDialog({find,row,section,busy,error,retry,onSave}:{find:PendingFind;row?:CountLine;
  section?:string;busy:boolean;error:string;retry:boolean;onSave:(input:FindDescription)=>void}) {
  const {t}=useTranslation(), s=(key:string)=>t('stocktake.'+key);
  const dialog=useRef<HTMLDialogElement>(null);
  const draftKey='hub-stocktake-find:'+find.scan_id;
  // Legacy scans were aggregated by EAN. Never replace such a line's count with a single scan.
  const separate=find.find_no!=null;
  const canChangeUnit=find.can_change_unit ?? !row?.expected_reference;
  const [values,setValues]=useState<Values & {quantity:string;unit:string}>(()=>{
    const initial={name:row?.name||'',brand:row?.brand||'',size_label:row?.size_label||'',colour:row?.colour||'',
      category:row?.category||'',mpn:row?.mpn||'',note:row?.note||'',quantity:'1',unit:find.unit||'pcs'};
    try {
      const draft=JSON.parse(sessionStorage.getItem(draftKey)||'null');
      if(draft) for(const k of Object.keys(initial) as Array<keyof typeof initial>) {
        if(typeof draft[k]==='string') initial[k]=draft[k];
      }
    } catch { /* The server retains the outstanding scan. */ }
    if(!canChangeUnit) initial.unit=find.unit||'pcs';
    return initial;
  });
  useEffect(()=>{
    const el=dialog.current!;
    if(typeof el.showModal==='function') el.showModal(); else el.setAttribute('open','');
    return ()=>{if(typeof el.close==='function') el.close();};
  },[]);
  function update(key:keyof typeof values,value:string) {
    const next={...values,[key]:value};setValues(next);
    try {sessionStorage.setItem(draftKey,JSON.stringify(next));} catch { /* Keep the editable draft in memory. */ }
  }
  const step=values.unit==='m'?'0.001':'1';
  return <dialog ref={dialog} className="st-dialog st-find" aria-labelledby="stocktake-find-title" onCancel={e=>e.preventDefault()}>
    <h2 id="stocktake-find-title">{s('unknownFindTitle')}{separate && ' #'+find.find_no}</h2>
    <p><strong>{find.ean ? s('ean')+' '+find.ean : s('noCode')}{section && ' · '+section}</strong></p>
    {find.find_kind==='ambiguous' && <p className="st-stock-warning">{s('ambiguousHelp')}</p>}
    <p>{s('unknownFindHelp')}</p>
    <form onSubmit={e=>{
      e.preventDefault();
      const {quantity,unit,...description}=values;
      if(!busy && (retry || values.note.trim())) onSave({...description,note:values.note.trim(),action:'describe_find',
        scan_id:find.scan_id,...(separate?{quantity,unit}:{})});
    }}>
      <label>{s('requiredFindNote')}<textarea required autoFocus rows={2} maxLength={500} disabled={busy||retry}
        value={values.note} onChange={e=>update('note',e.target.value)}/></label>
      <div className="st-find-fields">
        {separate && <>
          <label>{s('findQuantity')}<input type="number" step={step} min={step} max="999999999" required value={values.quantity}
            disabled={busy||retry} onKeyDown={e=>{if(e.key==='Enter')e.preventDefault();}} onChange={e=>update('quantity',e.target.value)}/></label>
          <label>{s('unit')}<select value={values.unit} disabled={busy||retry||!canChangeUnit} onChange={e=>update('unit',e.target.value)}>
            {units.map(unit=><option key={unit} value={unit}>{s('units.'+unit)}</option>)}
          </select></label>
        </>}
        {findFields.map(k=><label key={k}>{s(k)}<input maxLength={160} value={values[k]}
          disabled={busy||retry} onKeyDown={e=>{if(e.key==='Enter')e.preventDefault();}} onChange={e=>update(k,e.target.value)}/></label>)}
      </div>
      {error && <p role="alert">{error}</p>}
      <button className="st-primary" disabled={busy||(!retry&&!values.note.trim())}>{s(retry?'retry':'saveFind')}</button>
    </form>
  </dialog>;
}
