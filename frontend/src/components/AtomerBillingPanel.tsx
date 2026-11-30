import React, { useEffect, useRef, useState, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useSearchParams } from 'react-router-dom';
import { accessRevision, hubUser } from '../api/access';
import { billingPreview, billingSettings, configureBilling, creditBilling, issueBilling, recoverBilling, switchBilling,
  type BillingCredit, type BillingIssue, type BillingIssuer, type BillingPreview, type BillingPreviewInput,
  type BillingResult, type BillingSettings } from '../api/salesBilling';
import { invoiceMoney } from '../pages/invoiceArchiveUi';

const issuerFields = ['name', 'street', 'city', 'postal_code', 'company_id', 'tax_id', 'vat_id', 'registry_entry', 'iban'] as const;
const previewFields = ['order_number', 'delivered_on', 'due_on'] as const;
const emptyIssuer: BillingIssuer = {
  name: '', street: '', city: '', postal_code: '', company_id: '', tax_id: '', vat_id: '', registry_entry: '', iban: null,
};
const emptyPreview: BillingPreviewInput = { order_number: '', delivered_on: '', due_on: '' };

function reason(error: unknown) {
  return (error as { code?: string } | null)?.code || 'failed';
}

function useIssuance<T extends { request_id: string }>(key: string, send: (body: T) => Promise<BillingResult>,
    onIssued?: () => void) {
  const storage = 'hub-billing:' + (hubUser()?.id ?? 'session') + ':' + key;
  const [pending, setPending] = useState<T | null>(() => {
    try {
      const value = JSON.parse(sessionStorage.getItem(storage) || 'null');
      return /^[0-9a-f-]{36}$/.test(value?.request_id || '') ? value as T : null;
    } catch { return null; }
  });
  const active = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<BillingResult | null>(null);
  async function submit(body: T, check: boolean) {
    if (active.current) return;
    const access = accessRevision();
    active.current = true; setBusy(true); setError(''); setResult(null);
    try {
      const data = JSON.stringify(body);
      sessionStorage.setItem(storage, data);
      if (sessionStorage.getItem(storage) !== data) throw { code: 'recovery_storage_unavailable' };
      setPending(body);
      let saved: BillingResult | undefined;
      if (check) {
        try { saved = await recoverBilling(body.request_id); }
        catch (error) { if ((error as { status?: number }).status !== 404) throw error; }
      }
      if (access !== accessRevision()) return;
      saved ??= await send(body);
      if (access !== accessRevision()) return;
      sessionStorage.removeItem(storage);
      setPending(null); setResult(saved); onIssued?.();
    } catch (error) {
      if (access !== accessRevision()) return;
      if ((error as { knownUnapplied?: boolean })?.knownUnapplied) {
        sessionStorage.removeItem(storage); setPending(null);
      }
      setError(error instanceof DOMException ? 'recovery_storage_unavailable' : reason(error));
    } finally {
      active.current = false;
      if (access === accessRevision()) setBusy(false);
    }
  }
  return { submit, pending, busy, error, result };
}

function OperationResult<T extends { request_id: string }>({ action }: { action: ReturnType<typeof useIssuance<T>> }) {
  const { t } = useTranslation();
  return <>
    {action.error && <p role="alert" className="notice error">{t('salesBilling.errors.' + action.error)}</p>}
    {action.pending && <p className="notice warning">
      {t('salesBilling.pending')}{' '}
      <button type="button" data-testid="billing-recover" disabled={action.busy} onClick={() => action.pending && action.submit(action.pending, true)}>
        {t('salesBilling.recover')}</button>
    </p>}
    {action.result && <p role="status">
      {t('salesBilling.issued')}{' '}
      <Link to={'/invoices/' + action.result.invoice_id}>{action.result.number}</Link>
    </p>}
  </>;
}

export function AtomerBillingPanel({ onIssued = () => {}, configure = false }: { onIssued?: () => void; configure?: boolean }) {
  const { t, i18n } = useTranslation();
  const label = (key: string) => t('salesBilling.' + key);
  const [settings, setSettings] = useState<BillingSettings | null>(null);
  const [issuer, setIssuer] = useState<BillingIssuer>(emptyIssuer);
  const [series, setSeries] = useState(''), [start, setStart] = useState(''), [first, setFirst] = useState('1');
  const [stopped, confirmStopped] = useState(false);
  const [query] = useSearchParams();
  const order = query.get('order') || '';
  const [params, setParams] = useState(() => ({...emptyPreview, order_number: /^[1-9][0-9]{0,19}$/.test(order) ? order : ''}));
  const [preview, setPreview] = useState<BillingPreview | null>(null);
  const [confirmed, setConfirmed] = useState(false), [error, setError] = useState('');
  const working = useRef(false);
  const [busy, setBusy] = useState(false);
  const issuance = useIssuance('invoice', issueBilling, () => { setPreview(null); setConfirmed(false); onIssued(); });
  const locked = busy || issuance.busy || !!issuance.pending;
  const money = (value: string) => invoiceMoney(value, preview?.currency, i18n.language);

  async function perform<T>(operation: () => Promise<T>, success: (value: T) => void) {
    if (working.current) return;
    const access = accessRevision();
    working.current = true; setBusy(true); setError('');
    try {
      const value = await operation();
      if (access === accessRevision()) success(value);
    } catch (error) {
      if (access === accessRevision()) setError(reason(error));
    } finally {
      working.current = false;
      if (access === accessRevision()) setBusy(false);
    }
  }
  function adopt(value: BillingSettings) {
    setSettings(value); setIssuer(value.issuer || emptyIssuer); setSeries(value.series || '');
    setStart(value.starts_on || ''); setFirst(String(value.first_serial ?? 1)); confirmStopped(false);
    setPreview(null); setConfirmed(false);
  }
  function save(event: FormEvent) {
    event.preventDefault();
    if (!settings) return;
    void perform(() => configureBilling({ revision: settings.revision, issuer, series, starts_on: start,
      first_serial: Number(first) }), adopt);
  }
  useEffect(() => { void perform(billingSettings, adopt); }, []);
  return <section id="billing" className="panel atomer-panel"><h2 data-testid="atomer-billing-open">{label(configure ? 'settings' : 'title')}</h2>
    <p className="muted small">{label('scope')}</p>
    {error && <p role="alert" className="notice error">{label('errors.' + error)}</p>}
    {busy && <p role="status">{t('common.loading')}</p>}
    <OperationResult action={issuance} />
    {settings && <>
      <p><strong>{label(settings.enabled ? 'active' : 'inactive')}</strong></p>
      {!settings.source_configured && <p className="notice warning">{label('sourceMissing')}{' '}
        <Link to="/settings/connections/atomer#orders">{label('sourceLink')}</Link></p>}
      {!configure && (!settings.issuer || !settings.series || !settings.starts_on) && <p className="atomer-notice">
        <Link to="/settings/connections/atomer#billing">{t('xtrek.completeBilling')}</Link></p>}
      {configure && (settings.enabled ? <button type="button" disabled={locked}
        onClick={() => perform(() => switchBilling(settings.revision, false, false), adopt)}>{label('disable')}</button>
        : <section>
          <form onSubmit={save}><fieldset disabled={locked}><div className="fields">
            {issuerFields.map(key => <label key={key}>{label('field.' + key)}<input required={key !== 'iban'}
              value={issuer[key] ?? ''} onChange={event => setIssuer({ ...issuer, [key]: key === 'iban' ? event.target.value || null : event.target.value })} />
            </label>)}
            <label>{label('field.series')}<input required pattern="[A-Z][A-Z0-9]{1,11}" value={series}
              onChange={event => setSeries(event.target.value.toUpperCase())} /></label>
            <label>{label('field.first_serial')}<input required type="number" min="1" max="999999" step="1" value={first}
              onChange={event => setFirst(event.target.value)} /></label>
            <label>{label('field.starts_on')}<input required type="date" value={start}
              onChange={event => setStart(event.target.value)} /></label>
          </div><footer><button className="primary" type="submit">{t('common.save')}</button></footer></fieldset></form>
          {!!settings.revision && settings.source_configured && <fieldset disabled={locked}>
            <label className="check"><input type="checkbox" checked={stopped}
              onChange={event => confirmStopped(event.target.checked)} />{label('confirmSwitch')}</label>
            <button type="button" disabled={!stopped}
              onClick={() => perform(() => switchBilling(settings.revision, true, stopped), adopt)}>{label('enable')}</button>
          </fieldset>}
        </section>)}
      {!configure && !!settings.revision && settings.source_configured && <form onSubmit={event => {
        event.preventDefault(); setPreview(null); setConfirmed(false);
        void perform(() => billingPreview(params), setPreview);
      }}><fieldset disabled={locked}><div className="fields">
        {previewFields.map(key => <label key={key}>{label('field.' + key)}
          <input required data-testid={'billing-' + key} type={key === 'order_number' ? 'text' : 'date'} inputMode={key === 'order_number' ? 'numeric' : undefined}
            pattern={key === 'order_number' ? '[1-9][0-9]{0,19}' : undefined} value={params[key]}
            onChange={event => { setParams({ ...params, [key]: event.target.value }); setPreview(null); setConfirmed(false); }} />
        </label>)}
      </div><footer><button type="submit" data-testid="billing-preview">{label('preview')}</button></footer></fieldset></form>}
    </>}
    {preview && <section aria-label={label('preview')}>
      <h3>{label('preview')}</h3>
      <p>{preview.buyer.lines.join(' · ')}</p>
      {preview.has_proforma && <p className="notice warning">{label('proforma')}</p>}
      <div className="table-scroll"><table><thead><tr>
        {['description', 'quantity', 'net', 'tax', 'gross'].map(key => <th key={key} scope="col">{label('field.' + key)}</th>)}
      </tr></thead><tbody>{preview.lines.map(row => <tr key={row.position}><td>{row.description}</td>
        <td>{row.quantity}</td><td>{money(row.net)}</td><td>{row.rate} %</td><td>{money(row.gross)}</td>
      </tr>)}</tbody></table></div>
      <p><strong>{label('field.total')} {money(preview.gross)}</strong></p>
      {settings?.enabled && <fieldset disabled={locked}>
        <label className="check"><input type="checkbox" data-testid="billing-confirm" checked={confirmed}
          onChange={event => setConfirmed(event.target.checked)} />{label('confirmIssue')}</label>
        <button type="button" className="primary" data-testid="billing-issue" disabled={!confirmed} onClick={() => {
          void issuance.submit({ ...params, request_id: crypto.randomUUID(), preview_hash: preview.preview_hash,
            customer_type: 'consumer', delivered_and_advance_checked: true }, false);
        }}>{label('issue')}</button>
      </fieldset>}
    </section>}
  </section>;
}

export function AtomerBillingCredit({ invoice }: { invoice: number }) {
  const { t } = useTranslation();
  const [note, setNote] = useState(''), [confirmed, setConfirmed] = useState(false);
  const action = useIssuance('credit:' + invoice, (body: BillingCredit) => creditBilling(invoice, body));
  return <details className="panel">
    <summary>{t('salesBilling.credit')}</summary>
    <OperationResult action={action} />
    {!action.result && <form onSubmit={event => {
      event.preventDefault();
      if (confirmed) void action.submit({ request_id: crypto.randomUUID(), reason: note.trim(), confirmed: true }, false);
    }}><fieldset disabled={action.busy || !!action.pending}>
      <label>{t('salesBilling.creditReason')}<input required minLength={3} maxLength={250} value={note}
        onChange={event => setNote(event.target.value)} /></label>
      <label className="check"><input type="checkbox" checked={confirmed}
        onChange={event => setConfirmed(event.target.checked)} />{t('salesBilling.confirmCredit')}</label>
      <button type="submit" className="primary" disabled={!confirmed}>{t('salesBilling.issueCredit')}</button>
    </fieldset></form>}
  </details>;
}
