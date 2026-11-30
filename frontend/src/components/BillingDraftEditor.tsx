import React, { useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { BillingBuyer, BillingDraftEdit, BillingLineEdit, BillingPreview } from '../api/salesBilling';

const fields = ['name','street','postal_city','company_id','tax_id','vat_id'] as const;
export function BillingDraftEditor({ preview, previous, busy, apply, cancel }: {
  preview: BillingPreview | null; previous?: BillingDraftEdit; busy:boolean;
  apply:(edit:BillingDraftEdit)=>void; cancel:()=>void;
}) {
  const { t } = useTranslation();
  const address = preview?.buyer.lines || [], ids = preview?.buyer.ids || {};
  const [buyer, setBuyer] = useState<BillingBuyer>(() => previous?.buyer || { name:address.slice(0,-3).join(' ') || address[0] || '',
    street:address[address.length-3] || '',postal_city:address[address.length-2] || '',company_id:ids['IČO'] || null,
    tax_id:ids['DIČ'] || null,vat_id:ids['IČ DPH'] || null });
  const [editBuyer, setEditBuyer] = useState(!preview || !!previous?.buyer);
  const [reason, setReason] = useState(previous?.reason || '');
  const [rows, setRows] = useState<BillingLineEdit[]>(previous?.lines || []);
  const [active, setActive] = useState<number | null>(null);
  function line(position:number) {
    const existing=rows.find(r=>r.position===position);
    if (existing) return existing;
    const src=preview!.lines.find(r=>r.position===position)!;
    return {position,description:src.description,quantity:src.quantity,unit_net:String(Math.abs(Number(src.unit_net))),rate:Number(src.rate) as BillingLineEdit['rate']};
  }
  function change(row:BillingLineEdit) { setRows([...rows.filter(r=>r.position!==row.position),row]); }
  return <form className="atomer-panel" onSubmit={e=>{ e.preventDefault();
    apply({reason, ...(editBuyer ? {buyer} : {}), lines:rows}); }}>
    <fieldset disabled={busy}><legend>{t('xtrek.editDraft')}</legend>
      <label><input type="checkbox" checked={editBuyer} onChange={e=>setEditBuyer(e.target.checked)} /> {t('xtrek.editBuyer')}</label>
      {editBuyer && <div className="atomer-fields">{fields.map(k=><label key={k}>{t('xtrek.buyer_'+k)}
        <input required={['name','street','postal_city'].includes(k)} maxLength={160} value={buyer[k] || ''}
          pattern={k==='company_id'?'[0-9]{8}':k==='tax_id'?'[0-9]{10}':k==='vat_id'?'SK[0-9]{10}':undefined}
          onChange={e=>setBuyer({...buyer,[k]:e.target.value || null})} /></label>)}</div>}
      {!!preview?.lines.length && <label>{t('xtrek.editLine')}<select value={active ?? ''} onChange={e=>setActive(e.target.value ? Number(e.target.value):null)}>
        <option value="">{t('xtrek.chooseLine')}</option>{preview.lines.map(r=><option key={r.position} value={r.position}>{r.description}</option>)}</select></label>}
      {active !== null && <div className="atomer-fields">{(['description','quantity','unit_net','rate'] as const).map(k=>{
        const r=line(active);
        return <label key={k}>{t('xtrek.line_'+k)}{k==='rate' ? <select value={r.rate} onChange={e=>change({...r,rate:Number(e.target.value) as BillingLineEdit['rate']})}>
          {[5,19,23].map(v=><option key={v} value={v}>{v} %</option>)}</select> :
          <input required value={r[k]} type={k==='description'?'text':'number'} step={k==='quantity'?'0.001':'0.0001'} min={k==='quantity'?'0.001':'0'} onChange={e=>change({...r,[k]:e.target.value})}/>}</label>;
      })}</div>}
      <label>{t('xtrek.editReason')}<input required minLength={3} maxLength={250} value={reason} onChange={e=>setReason(e.target.value)}/></label>
      <div className="atomer-actions"><button type="submit" disabled={!editBuyer && !rows.length}>{t('xtrek.recalculate')}</button>
        <button type="button" onClick={cancel}>{t('common.cancel')}</button></div>
    </fieldset>
  </form>;
}
