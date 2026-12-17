import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { CountLine, CountSection } from './stocktakeReport';
import { itemTitle } from './StocktakeItemLink';

export type SectionChange = {action:'create_section'; name:string} | {action:'close_section'; section_id:string};
export type SectionMove = {action:'move_section'; key:string; version:number; from_section_id:string|null; to_section_id:string; quantity:string};

export function allocations(row:CountLine, sections:CountSection[], unassigned:string) {
  const sources = sections.filter(section=>Number(row.section_counts?.[section.id])>0)
    .map(section=>({id:section.id, name:section.name, count:row.section_counts![section.id]}));
  if (Number(row.unassigned)>0) sources.push({id:'', name:unassigned, count:row.unassigned!});
  return sources;
}

export function StocktakeSections({sections, selected, disabled, locked, choose, send, onTyping}: {
  sections: CountSection[]; selected?:CountSection; disabled:boolean; locked:boolean;
  choose:(id:string)=>void; send:(job:SectionChange)=>void; onTyping:(active:boolean)=>void;
}) {
  const {t,i18n}=useTranslation(), s=(key:string)=>t('stocktake.'+key);
  const [name,setName]=useState('');
  function totals(section:CountSection) {
    return Object.entries(section.totals).map(([unit,qty])=>
      Number(qty).toLocaleString(i18n.language)+' '+t('stocktake.units.'+unit,{defaultValue:unit})).join(' + ') || '0';
  }
  if(locked && !sections.length) return null;
  return <section className="st-sections" aria-label={s('sections')}>
    {!locked && <div className="st-toolbar">
      {!!sections.length && <>
        <label>{s('currentSection')}
          <select aria-label={s('currentSection')} value={selected?.id||''} disabled={disabled} onChange={e=>choose(e.target.value)}>
            <option value="" disabled>{s('chooseSection')}</option>
            {sections.filter(section=>!section.closed_at).map(section=><option key={section.id} value={section.id}>{section.name}</option>)}
          </select>
        </label>
        <button type="button" disabled={disabled||!selected} onClick={()=>{
          if(selected && window.confirm(t('stocktake.confirmCloseSection',{name:selected.name}))) send({action:'close_section',section_id:selected.id});
        }}>{s('closeSection')}</button>
      </>}
      <form className="st-add-section" onSubmit={e=>{
        e.preventDefault();
        if (!disabled && name.trim()) send({action:'create_section',name:name.trim()});
      }}>
        <label>{s('newSection')}<input value={name} required maxLength={100} disabled={disabled}
          onChange={e=>setName(e.target.value)} onFocus={()=>onTyping(true)} onBlur={()=>onTyping(false)}
          placeholder={s('sectionExample')}/></label>
        <button disabled={disabled||!name.trim()}>{s('createSection')}</button>
      </form>
    </div>}
    {!locked && !sections.length && <small>{s('sectionIntro')}</small>}
    {!!sections.length && <ul>{sections.map(section=><li key={section.id} aria-current={section.id===selected?.id && !locked}>
      {section.name} · <b>{totals(section)}</b>{section.closed_at && ' · '+s('sectionClosed')}
    </li>)}</ul>}
    {!locked && !!sections.length && !selected && <p className="st-stock-warning">{s('errors.stocktake_section_required')}</p>}
  </section>;
}

export function MoveCount({row,sections,selected,disabled,onSave,onCancel,retry,error}:{
  row:CountLine; sections:CountSection[]; selected?:CountSection; disabled:boolean;
  onSave:(job:SectionMove)=>void; onCancel:()=>void; retry:boolean; error:string;
}) {
  const {t,i18n}=useTranslation(), s=(key:string)=>t('stocktake.'+key);
  const dialog=useRef<HTMLDialogElement>(null);
  const sources=allocations(row,sections,s('noSection')).filter(entry=>sections.some(section=>section.id!==entry.id));
  const [from,setFrom]=useState(sources.find(entry=>entry.id===selected?.id)?.id ?? sources[0]?.id);
  const [to,setTo]=useState('');
  const [quantity,setQuantity]=useState('1');
  const source=sources.find(entry=>entry.id===from);
  const unit=t('stocktake.units.'+row.unit,{defaultValue:row.unit});
  const step=row.unit==='m'?'0.001':'1';
  useEffect(()=>{
    const el=dialog.current!;
    if(typeof el.showModal==='function') el.showModal(); else el.setAttribute('open','');
    return ()=>el.close?.();
  },[]);
  return <dialog ref={dialog} className="st-dialog st-find st-transfer" aria-labelledby="st-transfer-title"
    onCancel={e=>{e.preventDefault(); if(!disabled&&!retry)onCancel();}}>
    <h2 id="st-transfer-title">{s('moveSection')} · {itemTitle(row,s('unknown'))}</h2>
    <p>{s('moveHelp')}</p>
    <form onSubmit={e=>{
      e.preventDefault();
      if(!disabled && source && to && to!==source.id) onSave({action:'move_section',key:row.key,
        version:row.version,from_section_id:source.id||null,to_section_id:to,quantity});
    }}>
      <label>{s('moveFrom')}<select value={from} disabled={disabled||retry} onChange={e=>{setFrom(e.target.value); setTo('');}}>
        {sources.map(entry=><option key={entry.id} value={entry.id}>{entry.name} · {Number(entry.count).toLocaleString(i18n.language)} {unit}</option>)}
      </select></label>
      <label>{s('moveTo')}<select value={to} required disabled={disabled||retry} onChange={e=>setTo(e.target.value)}>
        <option value="">{s('chooseSection')}</option>
        {sections.filter(section=>section.id!==from).map(section=><option key={section.id} value={section.id}>{section.name}{section.closed_at && ' · '+s('sectionClosed')}</option>)}
      </select></label>
      <label>{s('moveAmount')} ({unit})<input type="number" step={step} min={step} max={source?.count} required disabled={disabled||retry}
        value={quantity} onChange={e=>setQuantity(e.target.value)}/></label>
      <p>{s('totalUnchanged')} <b>{Number(row.counted).toLocaleString(i18n.language)} {unit}</b></p>
      {error && <p role="alert">{error}</p>}
      <div className="st-toolbar">
        <button className="st-primary" disabled={disabled||!to||!source}>{s(retry?'retry':'moveSection')}</button>
        <button type="button" disabled={disabled||retry} onClick={onCancel}>{s('cancel')}</button>
      </div>
    </form>
  </dialog>;
}
