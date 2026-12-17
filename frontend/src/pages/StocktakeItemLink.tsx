import React, { useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { StockCardLink } from '../components/product/StockCardLink';
import type { CountLine } from './stocktakeReport';

export function itemTitle(row:CountLine, fallback:string) {
  return (row.find_no ? '#'+row.find_no+' · ' : '') + (row.name||row.ean||row.sku||row.note||fallback);
}

export function StocktakeItemLink({row,warehouse,onOpenChange}:{row:CountLine;warehouse:string;onOpenChange?:(open:boolean)=>void}) {
  const {t}=useTranslation(), s=(key:string)=>t('stocktake.'+key);
  const dialog=useRef<HTMLDialogElement>(null);
  const title=itemTitle(row,s('unknown'));
  if(row.product_id) return <StockCardLink className="st-item-link" productId={row.product_id} sku={row.sku}
    warehouseCode={warehouse} onOpenChange={onOpenChange}>{title}</StockCardLink>;
  return <><button type="button" className="st-item-link" onClick={()=>{dialog.current?.showModal();onOpenChange?.(true);}}>{title}</button>
    <dialog ref={dialog} className="st-dialog" aria-label={s('unknown')} onClose={()=>onOpenChange?.(false)}>
      <h2>{s('unknown')}{row.find_no && ' #'+row.find_no}</h2><dl>
        {row.find_kind && <><dt>{s('findKind')}</dt><dd>{s('find_'+row.find_kind)}</dd></>}
        {(['name','ean','brand','category','mpn','size_label','colour','note','expected_reference'] as const).map(key=>
        row[key] && <React.Fragment key={key}><dt>{s(key==='expected_reference'?'refSource':key)}</dt><dd>{row[key]}</dd></React.Fragment>)}</dl>
      <button onClick={()=>dialog.current?.close()}>{s('dismiss')}</button></dialog></>;
}
