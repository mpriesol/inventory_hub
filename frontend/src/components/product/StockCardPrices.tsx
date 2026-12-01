import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { hubRequest } from '../../api/access';

type Value = string | number | null;
interface Offer { code: string|null; gross: Value; original: Value; list_gross?:Value; currency: string|null; visible: boolean|null; factor: Value; margin: Value; markup: Value }
interface Channel { source:string; observed_at:string|null; present:boolean|null; offers:Offer[] }
interface Prices { next_cost:Value; average_cost:Value; shops:Record<string,Channel> }

export function useStockCardPrices(id:number|undefined, warehouse:string, refresh:number, credential:number) {
  const key = [id,warehouse,refresh,credential].join('/');
  const [state,setState] = useState<{key:string; data?:Prices; failed?:boolean}>();
  useEffect(()=>{
    if (!id) return;
    const abort = new AbortController();
    hubRequest<Prices>('/api/product-editor/products/'+id+'/price-overview'+(warehouse?'?warehouse_code='+encodeURIComponent(warehouse):''),undefined,abort.signal)
      .then(data=>{if(!abort.signal.aborted) setState({key,data});})
      .catch(()=>{if(!abort.signal.aborted) setState({key,failed:true});});
    return ()=>abort.abort();
  },[key]);
  return state?.key===key ? state : undefined;
}
type Summary = ReturnType<typeof useStockCardPrices>;
export function CostSummary({summary}:{summary:Summary}) {
  const {t,i18n} = useTranslation();
  const price = (value:Value|undefined) => value==null ? '—' : new Intl.NumberFormat(i18n.language,{style:'currency',currency:'EUR',maximumFractionDigits:4}).format(Number(value));
  return <div className="card-costs">
    {(['next_cost','average_cost'] as const).map(key=><div key={key}><small>{t('cardFinance.'+key)}</small><strong>{price(summary?.data?.[key])}</strong><small>{t('cardFinance.net')}</small></div>)}
  </div>;
}
export function ShopPrices({summary,margins=false}:{summary:Summary;margins?:boolean}) {
  const {t,i18n}=useTranslation();
  const f=(key:string)=>t('cardFinance.'+key);
  function money(value:Value, currency:string|null) {
    if(value===null || value===undefined) return '—';
    return currency ? new Intl.NumberFormat(i18n.language,{style:'currency',currency}).format(Number(value)) :
      new Intl.NumberFormat(i18n.language).format(Number(value))+' ('+f('currencyUnknown')+')';
  }
  const percent=(n:Value)=>n==null?'—':new Intl.NumberFormat(i18n.language,{maximumFractionDigits:2}).format(Number(n))+' %';
  return <div className="card-offers" aria-label={f('channels')}>
    {['biketrek','xtrek'].map(shop=>{
      const channel=summary?.data?.shops?.[shop], present=channel?.present;
      return <div className="card-offer" key={shop}><div className="card-offer-shop"><strong>{shop==='biketrek'?'BIKETREK.sk':'xTrek.sk'}</strong>
        <span className={present===true?'card-offer-live':''}>{f(present===true?'listed':present===false?'unlisted':'unknown')}</span>
        {channel && <small>{channel.source}{channel.observed_at && ' · '+new Date(channel.observed_at).toLocaleDateString(i18n.language)}</small>}</div>
        <div>{channel?.offers?.length ? channel.offers.map((o,i)=><div className="card-offer-pair" key={o.code||i}>
          {channel.offers.length>1 && <small>{o.code} · {f(o.visible===true?'listed':o.visible===false?'unlisted':'unknown')}</small>}
          <span>{f('current')} <b>{money(o.gross,o.currency)}</b></span><span>{f('original')} <b>{money(o.original,o.currency)}</b></span>
          {o.gross==null && o.list_gross!=null && <small>{t('stockCard.sellingPriceGross')} ({t('catalog.pricelist')}) {money(o.list_gross,o.currency)}</small>}
          {margins && <small>{f('margin')} {percent(o.margin)} · {f('markup')} {percent(o.markup)}</small>}</div>) :
          <small>{summary?.failed?f('loadFailed'):!summary?f('loading'):f('pricesUnknown')}</small>}</div>
      </div>;})}
  </div>;
}
