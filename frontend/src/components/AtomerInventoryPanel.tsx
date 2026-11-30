import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { accessRevision } from '../api/access';
import { inventoryAdopt, inventoryAllLinked, inventoryLatest, inventoryOptions, inventoryPage, inventoryPrepare, inventoryProfile,
  type InventoryOptions, type InventoryPage, type InventoryProfileInput, type InventoryRun, type InventoryView } from '../api/atomerInventory';
import { StockCardLink } from './product/StockCardLink';
import { Button } from './ui/Button.new';
import { AtomerWarehouseAutomation } from './AtomerWarehouseAutomation';

const views: InventoryView[] = ['scope', 'ready', 'unchanged', 'blocked', 'all'];
const isoSourceTime = (name: string) => {
  const m = /^export_skladove_karty_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})\.xlsx$/i.exec(name);
  return m ? `${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:${m[6]}` : '';
};

export function AtomerInventoryPanel({ admin, settings = false }: { admin: boolean; settings?: boolean }) {
  const { t, i18n } = useTranslation();
  const label = (key: string, values = {}) => t('atomerInventory.' + key, values);
  const [options, setOptions] = useState<InventoryOptions | null>(null);
  const [supplier, setSupplier] = useState('');
  const [draft, setDraft] = useState<InventoryProfileInput | null>(null);
  const [file, setFile] = useState<File | null>(null), [sourceAt, setSourceAt] = useState('');
  const request = useRef(''), performing = useRef(false);
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const [result, setResult] = useState<InventoryPage | null>(null);
  const [view, setView] = useState<InventoryView>('scope');
  const [confirmed, setConfirmed] = useState(false);
  const [step, setStep] = useState(1);
  const profile = options?.profiles.find(p => p.supplier_code === supplier);

  async function perform(action: (current: () => boolean) => Promise<void>) {
    if (performing.current) return;
    performing.current = true; setBusy(true); setError('');
    const access = accessRevision(), current = () => access === accessRevision();
    try { await action(current); }
    catch (err) { if (current()) setError((err as { code?: string })?.code || 'request_failed'); }
    finally { performing.current = false; if (current()) setBusy(false); }
  }

  async function loadProfile(current: () => boolean, data: InventoryOptions, code: string) {
    const chosen = data.profiles.find(row => row.supplier_code === code);
    if (!chosen) return;
    if (current()) {
      setSupplier(code); setResult(null); setConfirmed(false); setView('scope'); request.current = '';
      setDraft({ warehouse_code: chosen.warehouse_code || data.warehouses.find(w => w.is_default)?.code || '',
        source_warehouse: chosen.source_warehouse || '', brand: chosen.brand, enabled: chosen.enabled });
    }
    if (settings) return;
    const latest = await inventoryLatest(code);
    const page = latest ? await inventoryPage(latest.id, 'scope', 0) : null;
    if (current()) { setResult(page); setStep(page ? 3 : 1); }
  }

  function load() {
    void perform(async current => {
      const data = await inventoryOptions();
      if (!current()) return;
      setOptions(data);
      const next = (data.profiles.find(p => p.enabled) || data.profiles[0])?.supplier_code;
      if (next) await loadProfile(current, data, next);
    });
  }

  function show(run: InventoryRun, newView: InventoryView, offset: number) {
    void perform(async current => {
      const page = await inventoryPage(run.id, newView, offset);
      if (current()) { setView(newView); setResult(page); }
    });
  }

  function adopt(run: InventoryRun) {
    void perform(async current => {
      try {
        for (let part = 0; part < run.parts && current(); part++) {
          if (!run.completed_parts.includes(part)) await inventoryAdopt(run, part);
        }
      } finally {
        if (current()) setResult(await inventoryPage(run.id, view, 0));
        if (current()) setConfirmed(false);
      }
    });
  }

  useEffect(load, []);
  return <section id="warehouse" className="atomer-panel" aria-label={label('title')}>
    <h2 data-testid="atomer-inventory-open">{t(settings ? 'atomerInventory.profile' : 'xtrek.adoptTitle')}</h2>
      {error && <p role="alert" className="atomer-error">{t(`atomerInventory.reason.${error}`, { defaultValue: label('failed') })}</p>}
      {busy && <p role="status">{label('loading')}</p>}
      {!options && !busy && <Button variant="secondary" onClick={load}>{t('atomerAvailability.refresh')}</Button>}
      {!settings && options && <nav className="xtrek-tabs" aria-label={t('xtrek.adoptTitle')}>{['chooseProfile','selectFile','checkChanges'].map((key,i) =>
        <button key={key} aria-current={step === i+1 ? 'step' : undefined} disabled={busy || i === 1 && (!admin || !profile?.enabled) || i === 2 && !result}
          onClick={() => setStep(i+1)}>{i+1}. {t('xtrek.'+key)}</button>)}</nav>}
      {options && <fieldset disabled={busy}>
        {(settings || step === 1) && <div className="atomer-fields"><label>{label('supplier')}<select value={supplier} data-testid="atomer-inventory-supplier"
          onChange={event => { const code = event.target.value; void perform(current => loadProfile(current, options, code)); }}>
          <option value="" disabled>{label('chooseSupplier')}</option>
          {options.profiles.map(p => <option key={p.supplier_code} value={p.supplier_code}>{p.supplier_name}</option>)}
        </select></label></div>}
        {(settings || step === 1) && profile && <p>{label(profile.enabled ? 'profileEnabled' : 'profileDisabled')}</p>}
        {settings && admin && profile && draft && <section>
          <form className="atomer-fields" onSubmit={event => { event.preventDefault(); void perform(async current => {
            const saved = await inventoryProfile(profile, draft);
            if (current()) setOptions({ ...options, profiles: options.profiles.map(p => p.supplier_code === supplier ? saved : p) });
          }); }}>
            <label>{label('hubWarehouse')}<select required value={draft.warehouse_code} onChange={e => setDraft({ ...draft, warehouse_code: e.target.value })}>
              <option value="">{t('atomerAvailability.chooseWarehouse')}</option>
              {options.warehouses.map(w => <option key={w.code} value={w.code}>{w.name}</option>)}
            </select></label>
            <label>{label('sourceWarehouse')}<input required maxLength={255} value={draft.source_warehouse}
              onChange={e => setDraft({ ...draft, source_warehouse: e.target.value })} /></label>
            <label>{label('brand')}<input maxLength={100} value={draft.brand || ''}
              onChange={e => setDraft({ ...draft, brand: e.target.value || null })} /></label>
            <label className="atomer-check-label"><input type="checkbox" checked={draft.enabled}
              onChange={e => setDraft({ ...draft, enabled: e.target.checked })} />{label('enable')}</label>
            <Button type="submit" variant="secondary" data-testid="atomer-inventory-profile-save">{label('save')}</Button>
          </form>
        </section>}
        {!settings && step === 1 && profile && <p><Link to="/settings/connections/atomer#warehouse">{label('profile')}</Link></p>}
        {!settings && step === 1 && admin && profile?.enabled && <Button onClick={() => setStep(2)}>{t('xtrek.selectFile')}</Button>}
        {!settings && step === 2 && admin && profile?.enabled && <form className="atomer-fields" onSubmit={event => { event.preventDefault();
          if (!file || !sourceAt) return;
          void perform(async current => {
            if (!request.current) request.current = crypto.randomUUID();
            const run = await inventoryPrepare(file, supplier, sourceAt, request.current);
            const page = await inventoryPage(run.id, 'scope', 0);
            if (current()) { setResult(page); setView('scope'); setConfirmed(false); setStep(3); }
          });
        }}>
          <label>{label('file')}<input type="file" required accept=".xlsx,.csv" data-testid="atomer-inventory-file" onChange={event => {
            const value = event.target.files?.[0] ?? null;
            setFile(value); request.current = ''; setSourceAt(value ? isoSourceTime(value.name) : '');
          }} /></label>
          <label>{label('sourceDate')}<input type="datetime-local" step={1} required value={sourceAt} onChange={e => { setSourceAt(e.target.value); request.current = ''; }} /></label>
          <Button type="submit" variant="secondary" disabled={!file || !sourceAt}>{label('prepare')}</Button>
        </form>}
      </fieldset>}
      {settings && <AtomerWarehouseAutomation settings supplier={supplier} admin={admin} />}
      {!settings && step === 3 && result && <>
        <p>{result.source_warehouse} · {new Date(result.source_at).toLocaleString(i18n.language, { timeZone: 'Europe/Bratislava' })}</p>
        <p><strong>{result.scope === 'all_linked' ? label('allLinkedScope') : profile?.supplier_name}</strong></p>
        {admin && profile?.enabled && !result.expired && result.scope !== 'all_linked' && <Button variant="secondary"
          data-testid="atomer-inventory-all-linked" disabled={busy} onClick={() => void perform(async current => {
            const next = await inventoryAllLinked(result.id);
            const page = await inventoryPage(next.id, 'scope', 0);
            if (current()) { setResult(page); setView('scope'); setConfirmed(false); }
          })}>{label('compareAllLinked')}</Button>}
        {result.scope === 'all_linked' && <p>{label('allLinkedHelp')}</p>}
        <dl className="atomer-counts">{['ready', 'unchanged', 'blocked', 'outside_scope', 'other_warehouses', 'negative_to_zero', 'adopted', 'rejected'].map(key =>
          <div key={key}><dt>{label(key)}</dt><dd>{key === 'adopted' || key === 'rejected' ? result[key] : result.counts[key] || 0}</dd></div>)}</dl>
        {result.expired && <p className="atomer-notice">{label('expired')}</p>}
        {admin && profile?.enabled && !result.expired && result.parts > result.completed_parts.length && <fieldset className="atomer-bulk" disabled={busy}>
          <legend>{label('adoptTitle')}</legend>
          <label className="atomer-check-label"><input type="checkbox" data-testid="atomer-inventory-confirm" checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />{label('confirm')}</label>
          <small className="xtrek-effect">{t('xtrek.hubEffect')}</small><Button disabled={!confirmed} data-testid="atomer-inventory-adopt" onClick={() => adopt(result)}>{label('adopt')}</Button>
        </fieldset>}
        <div className="atomer-fields"><label>{label('view')}<select value={view} onChange={event => show(result, event.target.value as InventoryView, 0)} disabled={busy}>
          {views.map(v => <option key={v} value={v}>{label(v)}</option>)}</select></label></div>
        <div className="atomer-table-scroll"><table className="atomer-table"><thead><tr>
          {['code', 'hubCard', 'sourceQuantity', 'hubQuantity', 'targetQuantity', 'result'].map(key => <th key={key} scope="col">{label(key)}</th>)}
        </tr></thead><tbody>{result.items.map(row => <tr key={row.line}>
          <td>{row.code || '–'}<small className="atomer-before">{row.name}</small></td>
          <td>{row.product_id && row.sku ? <StockCardLink productId={row.product_id} sku={row.sku}>{row.sku}</StockCardLink> : '–'}</td>
          <td>{row.source_quantity ?? '–'}</td><td>{row.hub_quantity ?? '–'}</td><td>{row.quantity ?? '–'}</td>
          <td>{label(row.outcome?.status || row.status)}{(row.outcome?.error || row.reason) && <small>{t(`atomerInventory.reason.${row.outcome?.error || row.reason}`, { defaultValue: label('check') })}</small>}</td>
        </tr>)}</tbody></table></div>
        <div className="atomer-pagination">
          <Button variant="secondary" size="sm" disabled={busy || result.offset === 0} onClick={() => show(result, view, Math.max(result.offset - result.limit, 0))}>{t('atomerAvailability.previous')}</Button>
          <span>{Math.min(result.offset + 1, result.total)} – {result.offset + result.items.length} / {result.total}</span>
          <Button variant="secondary" size="sm" disabled={busy || result.offset + result.limit >= result.total} onClick={() => show(result, view, result.offset + result.limit)}>{t('atomerAvailability.next')}</Button>
        </div>
      </>}
    {profile && !settings && <AtomerWarehouseAutomation key={supplier} supplier={supplier} admin={admin} baseline={result?.source_run_id || result?.id} />}
  </section>;
}
