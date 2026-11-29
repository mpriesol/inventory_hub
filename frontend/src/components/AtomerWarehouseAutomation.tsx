import React, { useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { accessRevision } from '../api/access';
import { warehouseAutomation, warehouseCredentials, warehousePreview, warehouseToggle,
  type WarehouseAutomation } from '../api/atomerInventory';
import { Button } from './ui/Button.new';

export function AtomerWarehouseAutomation({ supplier, baseline, admin }: { supplier: string; baseline?: string; admin: boolean }) {
  const { t, i18n } = useTranslation();
  const label = (key: string, values = {}) => t('atomerWarehouse.' + key, values);
  const [state, setState] = useState<WarehouseAutomation | null>(null);
  const [remote, setRemote] = useState(''), [codes, setCodes] = useState('');
  const [username, setUsername] = useState(''), [password, setPassword] = useState('');
  const [confirmed, setConfirmed] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const running = useRef(false);

  async function perform(action: () => Promise<WarehouseAutomation>) {
    if (running.current) return;
    const revision = accessRevision();
    running.current = true;
    setBusy(true); setError('');
    try {
      const fresh = await action();
      if (revision !== accessRevision()) return;
      setState(fresh); setConfirmed(false);
      if (fresh.remote_warehouse_id) setRemote(String(fresh.remote_warehouse_id));
    } catch (err) {
      if (revision === accessRevision()) setError((err as { code?: string })?.code || 'failed');
    } finally {
      running.current = false;
      if (revision === accessRevision()) setBusy(false);
    }
  }

  const reason = (code: string) => t('atomerWarehouse.reason.' + code, { defaultValue: code });
  const unresolved = (state?.counts?.outbound_sending ?? 0) + (state?.counts?.outbound_uncertain ?? 0);
  return <details onToggle={event => { if (event.currentTarget.open && !state) void perform(() => warehouseAutomation(supplier)); }}>
    <summary data-testid="atomer-warehouse-open">{label('title')}</summary>
    <p>{label('help')}</p>
    <Button variant="secondary" disabled={busy} onClick={() => perform(() => warehouseAutomation(supplier))}>
      {t('atomerAvailability.refresh')}
    </Button>
    {busy && <p role="status">{label('working')}</p>}
    {error && <p role="alert" className="atomer-error">{reason(error)}</p>}
    {state && <>
      <p data-testid="atomer-warehouse-mode"><strong>{label(state.enabled ? 'active' : 'hubOnly')}</strong></p>
      {state.last_checked_at && <p>{label('lastCheck', { date: new Date(state.last_checked_at).toLocaleString(i18n.language) })}</p>}
      {state.last_error && <p className="atomer-error">{reason(state.last_error)}</p>}
      {unresolved > 0 && <p className="atomer-notice">{label('pending', { count: unresolved })}</p>}
      {Boolean(state.prepared_at) && <p>{label('scope', { included: state.included ?? 0,
        identity: state.omitted?.identity ?? 0, quantity: state.omitted?.quantity ?? 0 })}</p>}
      {admin && state.enabled && <Button disabled={busy} variant="secondary" data-testid="atomer-warehouse-disable"
        onClick={() => perform(() => warehouseToggle(supplier, state.revision, false))}>{label('disable')}</Button>}
      {admin && !state.enabled && <>
        <details>
          <summary>{label(state.configured ? 'changeCredentials' : 'credentials')}</summary>
          <form className="atomer-fields" onSubmit={event => { event.preventDefault(); void perform(async () => {
            try { await warehouseCredentials(username.trim(), password); return await warehouseAutomation(supplier); }
            finally { setPassword(''); }
          }); }}>
            <label>{label('username')}<input value={username} onChange={e => setUsername(e.target.value)}
              required autoComplete="username" maxLength={200} /></label>
            <label>{label('password')}<input value={password} onChange={e => setPassword(e.target.value)}
              required type="password" autoComplete="current-password" maxLength={500} /></label>
            <Button type="submit" disabled={busy || !username.trim() || !password}>{label('saveCredentials')}</Button>
          </form>
        </details>
        {state.configured && baseline && <form className="atomer-fields" onSubmit={event => {
          event.preventDefault(); void perform(() => warehousePreview(supplier, baseline, Number(remote),
            state.revision, codes.split('\n').map(x => x.trim()).filter(Boolean)));
        }}>
          <label>{label('remoteWarehouse')}<input value={remote} onChange={e => setRemote(e.target.value)} type="number"
            required min={1} max={Number.MAX_SAFE_INTEGER} step={1} /></label>
          <label>{label('codes')}<textarea value={codes} onChange={e => setCodes(e.target.value)} rows={2} /></label>
          <Button type="submit" disabled={busy || !Number.isSafeInteger(Number(remote)) || Number(remote) <= 0}>{label('preview')}</Button>
        </form>}
        {state.configured && !baseline && <p>{label('needsExport')}</p>}
        {state.activatable && <fieldset className="atomer-bulk" disabled={busy}>
          <legend>{label('start')}</legend>
          <label className="atomer-check-label"><input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />
            {label('confirm')}</label>
          <Button disabled={!confirmed} onClick={() => perform(() => warehouseToggle(supplier, state.revision, true, confirmed))}>
            {label('enable')}
          </Button>
        </fieldset>}
      </>}
      {Boolean(state.events?.length) && <div className="atomer-table-scroll"><table className="atomer-table"><thead><tr>
        {['code', 'direction', 'document', 'status'].map(key => <th key={key} scope="col">{label(key)}</th>)}
      </tr></thead><tbody>{state.events?.map(row => <tr key={row.direction + row.source_id}>
        <td>{row.code}</td><td>{label(row.direction)}</td><td>{row.document_id || '–'}</td>
        <td>{label('state.' + row.status)}{row.reason && <small>{reason(row.reason)}</small>}</td>
      </tr>)}</tbody></table></div>}
    </>}
  </details>;
}
