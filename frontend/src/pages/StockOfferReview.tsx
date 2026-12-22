import React, { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { checkStockOffers, confirmStockOffers, StockOfferReceipt, StockOfferResult } from '../api/supplierCardLinks';
import { Modal } from '../components/ui/Modal';
import { Button } from '../components/ui/Button.new';

function attributes(values?: {name: string; value: string}[]) {
  return values?.map(v => v.name+' '+v.value).join(' · ') || '—';
}

export function StockOfferReview({suppliers}: {suppliers: {name: string; code: string}[]}) {
  const { t } = useTranslation();
  const tr = (key: string) => t('stockOffers.' + key);
  const [open, setOpen] = useState(false);
  const [input, setInput] = useState('');
  const [brands, setBrands] = useState(false);
  const limit = brands ? 100 : 50;
  const [fill, setFill] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<StockOfferResult[]>();
  const [receipt, setReceipt] = useState<StockOfferReceipt[]>();
  const [selected, setSelected] = useState<string[]>([]);
  function reset() {
    setError(''); setSelected([]); setResult(undefined); setReceipt(undefined);
  }
  async function run(save: boolean) {
    if (busy) return;
    const table = input.split(/\r?\n/).filter(x=>x.trim()).map(x=>x.split('\t').map(s=>s.trim()));
    const rows = table.map(([sku,supplier,code='',model=''])=>({sku,supplier:brands?'atomer':supplier,code,model}));
    if (!rows.length || rows.length>100 || table.some(x=>x.length>(brands?1:4)) || rows.some(r=>!r.sku || !r.supplier)
        || new Set(rows.map(r=>r.sku)).size!==rows.length) {setError('invalid'); return;}
    setBusy(true);
    if (!save) reset();
    try {
      if (save && result) {
        const picked = result.filter(r=>r.hash && selected.includes(r.sku));
        if (!picked.length || picked.length>limit || picked.length!==selected.length) return;
        const response = await confirmStockOffers(rows, fill, Object.fromEntries(picked.map(r=>[r.sku,r.hash!])), brands);
        setReceipt(response.saved);
      } else if (!save) setResult((await checkStockOffers(rows, fill, brands)).rows);
    } catch { setError(save ? 'uncertain' : 'failed'); }
    finally { setBusy(false); }
  }
  const eligible = result?.filter(r=>r.hash) || [];
  return <>
    <Button onClick={()=>setOpen(true)}>{tr('title')}</Button>
    {open && <Modal open onClose={()=>{ if (!busy) {setOpen(false); reset();} }} align="center" title={tr('title')}>
      <div className="sr-gaps sr-stock-offers">
        <select aria-label={tr('mode')} value={brands?'atomer':'offers'} disabled={busy}
          onChange={e=>{setBrands(e.target.value==='atomer'); setFill(false); setInput(''); reset();}}>
          <option value="offers">{tr('offers')}</option><option value="atomer">{tr('only')}</option>
        </select>
        <p>{tr(brands?'brandHelp':'help')}</p>
        {!brands && <details><summary>{tr('suppliers')}</summary>{suppliers.map(s=>
          <div key={s.code}><code>{s.code}</code> · {s.name}</div>)}</details>}
        <textarea disabled={busy} rows={3} value={input} aria-label={tr(brands?'skus':'list')} placeholder={tr(brands?'skus':'list')}
          onChange={e=>{setInput(e.target.value); reset();}}/>
        <div className="sr-actions">{!brands && <label><input type="checkbox" checked={fill} disabled={busy}
          onChange={e=>{setFill(e.target.checked); reset();}}/> {tr('fill')}</label>}
          <Button disabled={busy || !input.trim()} onClick={()=>void run(false)}>{tr(brands?'checkBrands':'checkList')}</Button>
        </div>
        {busy && <p role="status">{t('common.loading')}</p>}
        {error && <p role="alert">{tr(error)}</p>}
        {receipt ? <div role="status"><strong>{!brands && <>{tr('saved')} {receipt.length} · </>}{tr('brands')} {receipt.filter(r=>r.brand).length}</strong>
          {receipt.map(r=><div key={r.sku}>{r.sku} → {r.supplier} · {r.code} {r.brand}</div>)}</div> :
          result && <>
            <p>{tr(brands?'brandWarning':'warning')}</p>
            <label><input type="checkbox" checked={!!eligible.length && selected.length===eligible.length}
              disabled={busy || !!error || !eligible.length || eligible.length>limit}
              onChange={e=>setSelected(e.target.checked?eligible.map(r=>r.sku):[])}/> {tr('reviewed')} ({eligible.length})</label>
            <div className="sr-gap-list">{result.map(r=><div key={r.sku}>
              <input aria-label={r.sku} type="checkbox" disabled={busy || !!error || !r.hash || (selected.length>=limit && !selected.includes(r.sku))}
                checked={selected.includes(r.sku)} onChange={e=>setSelected(e.target.checked?[...selected,r.sku]:selected.filter(s=>s!==r.sku))}/>
              <div><strong>{r.sku}</strong> · {r.supplier} · <b>{tr(r.reason)}</b>
                {r.product && <div>{r.product.name}<small>{r.brand || '—'} · EAN {r.product.eans.join(', ') || '—'} · {attributes(r.product.attributes)}</small></div>}
                {r.atomer && <div>{r.atomer.name}<small>{r.atomer.brand} · EAN {r.atomer.ean} · Atomer #{r.atomer.id}</small></div>}
                {r.source && <div>{r.source.supplier_sku} · {r.source.name}
                  <small>{r.source.brand} · EAN {r.source.eans.join(', ') || '—'} · {attributes(r.source.attributes)}</small></div>}
                {r.hash && r.new_brand && <strong>{tr('newBrand')} {r.new_brand}</strong>}
                {r.errors?.map(code=><small key={code}>{code}</small>)}
                {r.choices?.length ? <details><summary>{tr('alternatives')} ({r.choices.length===31?'30+':r.choices.length})</summary>
                  {r.choices.slice(0,30).map(o=><div key={o.code}>{o.code} · {o.name} · {o.brand} · EAN {o.ean || '—'}</div>)}</details> : null}
              </div></div>)}</div>
            <div className="sr-actions"><Button disabled={busy || !!error || !selected.length} onClick={()=>void run(true)}>
              {tr(brands?'saveBrands':'save')} ({selected.length})</Button></div>
          </>}
      </div>
    </Modal>}
  </>;
}
