import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { hubRequest } from '../api/access';
import type { ProductEditorOptions } from '../api/productEditor';
import type { Scope } from './stocktakeReport';

interface PreviewCard {
  product_id: number; sku: string; name: string; ean: string | null; unit: string; expected: string | null;
}
const views = ['all', 'confirmed', 'positive', 'zero', 'unconfirmed'] as const;
type Tracking = typeof views[number];
interface Preview {
  items: PreviewCard[];
  has_more: boolean;
  coverage?: Record<'total' | Exclude<Tracking, 'all'>, number>;
}
interface Props {
  warehouses: ProductEditorOptions['warehouses']; busy: boolean; pending: boolean;
  practicePending:boolean; onStart: (warehouse: number, scope: Scope, practiceProduct?:number) => void; onCancel?: () => void;
}
const pageSize = 20;
export function StocktakeStart({warehouses, busy, pending, practicePending, onStart, onCancel}: Props) {
  const { t, i18n } = useTranslation();
  const s = (key: string) => t('stocktake.' + key);
  const primary = warehouses.find(w => w.is_default) ?? warehouses[0];
  const [chosenWarehouse, setWarehouse] = useState<number | null>(null);
  const warehouse = chosenWarehouse ?? primary?.id;
  const [reportOnly, setReportOnly] = useState(true);
  const [kind, setKind] = useState<Scope['kind']>('items');
  const [query, setQuery] = useState(''), [category, setCategory] = useState('');
  const [categories, setCategories] = useState<string[]>([]), [selected, setSelected] = useState<PreviewCard[]>([]);
  const [page, setPage] = useState(0), [reload, setReload] = useState(0);
  const [tracking, setTracking] = useState<Tracking>('all');
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState(false), [categoryError, setCategoryError] = useState(false);
  const locked = busy || pending;
  useEffect(() => {
    if (!warehouse || kind !== 'category') return;
    const abort = new AbortController();
    setCategories([]); setCategoryError(false);
    hubRequest<string[]>('/api/stocktakes/categories?warehouse_id=' + warehouse, undefined, abort.signal)
      .then(items => { if (!abort.signal.aborted) setCategories(items); })
      .catch(() => { if (!abort.signal.aborted) setCategoryError(true); });
    return () => abort.abort();
  }, [warehouse, kind, reload]);
  useEffect(() => {
    setPreview(null); setError(false);
    if (!warehouse || kind === 'full' || (kind === 'category' && !category)) return;
    const abort = new AbortController();
    const params = new URLSearchParams({warehouse_id:String(warehouse), q:query, offset:String(page * pageSize), limit:String(pageSize)});
    if (kind === 'category') params.set('category', category);
    if (kind === 'items') params.set('tracking', tracking);
    const timer = window.setTimeout(() => {
      hubRequest<Preview>('/api/stocktakes/preview?' + params, undefined, abort.signal)
        .then(data => { if (!abort.signal.aborted) setPreview(data); })
        .catch(() => { if (!abort.signal.aborted) setError(true); });
    }, query ? 180 : 0);
    return () => { abort.abort(); window.clearTimeout(timer); };
  }, [warehouse, kind, category, query, page, reload, tracking]);

  function clearSelection() { setTracking('all'); setSelected([]); setQuery(''); setCategory(''); setPage(0); }
  function toggle(card: PreviewCard) {
    setSelected(current => current.some(c => c.product_id === card.product_id)
      ? current.filter(c => c.product_id !== card.product_id) : [...current, card]);
  }
  const scope: Scope = kind === 'full' ? {kind} : kind === 'category' ? {kind, category} :
    {kind, product_ids:selected.map(row => row.product_id)};
  const ready = kind === 'full' || (kind === 'category' ? !!category : selected.length > 0);
  return <section className="st-setup" aria-label={s('newCount')}>
    <h2>{s('newCount')}</h2>
    <div className="st-intent" role="group" aria-label={s('purpose')}>
      <button type="button" disabled={locked} aria-pressed={reportOnly} onClick={() => setReportOnly(true)}>{s('checkOnly')}</button>
      <button type="button" disabled={locked} aria-pressed={!reportOnly} onClick={() => setReportOnly(false)}>{s('adjustCount')}</button>
    </div>
    <p>{s(reportOnly ? 'checkOnlyHelp' : 'adjustCountHelp')}</p>
    <div className="st-toolbar">
      <label>{s('warehouse')}<select value={warehouse ?? ''} disabled={locked} onChange={e => { setWarehouse(Number(e.target.value)); clearSelection(); }}>
        {warehouses.map(w => <option key={w.id} value={w.id}>{w.name}</option>)}</select></label>
      <label>{s('scope')}<select value={kind} disabled={locked} onChange={e => { setKind(e.target.value as Scope['kind']); clearSelection(); }}>
        {(['items','category','full'] as const).map(value => <option key={value} value={value}>{s('scope_' + value)}</option>)}</select></label>
      {kind === 'items' && <label>{s('trackingChecks.label')}<select value={tracking} disabled={locked}
        onChange={e => { setTracking(e.target.value as Tracking); setPage(0); }}>
        {views.map(key => <option key={key} value={key}>{s('trackingChecks.' + key)}</option>)}
      </select></label>}
      {kind === 'category' && <label>{s('category')}<select value={category} disabled={locked} onChange={e => { setCategory(e.target.value); setPage(0); }}>
        <option value="">{s('chooseCategory')}</option>{categories.map(c => <option key={c}>{c}</option>)}</select></label>}
    </div>
    {kind === 'items' && preview?.coverage && <p className="st-coverage">
      {t('stocktake.trackingChecks.summary', preview.coverage)}
    </p>}
    {kind === 'items' && tracking === 'unconfirmed' && <p>{s('trackingChecks.warning')}</p>}
    {kind === 'items' && <label className="st-lookup">{s('lookup')}<input type="search" value={query} maxLength={200} disabled={locked}
      placeholder={s('lookupPlaceholder')} onChange={e => { setQuery(e.target.value); setPage(0); }}/></label>}
    {selected.length > 0 && <div className="st-selected">{selected.map(card =>
      <button key={card.product_id} type="button" disabled={locked} aria-label={s('remove') + ' ' + card.sku}
        onClick={() => toggle(card)}>{card.sku} ×</button>)}</div>}
    {(error || (kind === 'category' && categoryError)) && <p role="alert">{s('previewError')} <button type="button" onClick={() => setReload(value => value + 1)}>{s('refresh')}</button></p>}
    {kind !== 'full' && (kind === 'items' || category) && !error && <>
      {!preview ? <p role="status">{t('common.loading')}</p> : <div className="st-preview">
        {preview.items.map(card => <div key={card.product_id} className="st-choice">
          <label>{kind === 'items' && <input type="checkbox" checked={selected.some(item => item.product_id === card.product_id)}
            disabled={locked} onChange={() => toggle(card)}/>}<span>{card.name}<small>{[card.sku, card.ean].filter(Boolean).join(' · ')}</small></span></label>
          <span>{card.expected === null ? '?' : Number(card.expected).toLocaleString(i18n.language)} {t('stocktake.units.' + card.unit, {defaultValue:card.unit})}</span>
        </div>)}
        {!preview.items.length && <p>{s('noItems')}</p>}
        {(page > 0 || preview.has_more) && <nav className="st-toolbar" aria-label={s('previewPages')}>
          <button type="button" disabled={!page || locked} onClick={() => setPage(page - 1)}>{s('previous')}</button>
          <button type="button" disabled={!preview.has_more || locked} onClick={() => setPage(page + 1)}>{s('next')}</button></nav>}
      </div>}
    </>}
    <div className="st-toolbar"><button type="button" disabled={busy || !warehouse || !ready || practicePending}
      onClick={() => { if (warehouse) onStart(warehouse, reportOnly ? {...scope, report_only: true} : scope); }}>{s(pending && !practicePending ? 'retry' : reportOnly ? 'startCheck' : kind === 'full' ? 'startFull' : 'startPartial')}</button>
      {reportOnly && kind==='items' && selected.length===1 && selected[0].unit==='pcs' &&
        <button type="button" className="st-practice" disabled={busy || !warehouse || (pending && !practicePending)}
          onClick={()=>{
            if(warehouse && (practicePending || window.confirm(t('stocktake.batches.practiceConfirm',{sku:selected[0].sku}))))
              onStart(warehouse,{...scope,report_only:true},selected[0].product_id);
          }}>{s(practicePending?'retry':'batches.practiceStart')}</button>}
      {onCancel && <button type="button" disabled={locked} onClick={onCancel}>{s('cancel')}</button>}</div>
  </section>;
}
