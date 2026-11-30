import React, { useEffect, useRef, useState, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useSearchParams } from 'react-router-dom';
import { accessRevision, hubUser } from '../api/access';
import { billingPreview, billingSettings, currentOrderInvoice, configureBilling, creditBilling, issueBilling, recoverBilling, switchBilling,
  type BillingCredit, type BillingIssue, type BillingIssuer, type BillingPreview, type BillingPreviewInput,
  type BillingResult, type BillingSettings } from '../api/salesBilling';
import { InvoiceAtomerLink } from './XtrekDelivery';
import { BillingDraftEditor } from './BillingDraftEditor';
import { creditOptions, type CreditBalance } from '../api/salesBilling';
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
      // An interrupted request can be located by UUID without persisting the buyer's address.
      const data = JSON.stringify(('edits' in body && body.edits || 'replacement' in body && body.replacement) ? { request_id:body.request_id } : body);
      sessionStorage.setItem(storage, data);
      if (sessionStorage.getItem(storage) !== data) throw { code: 'recovery_storage_unavailable' };
      setPending(body);
      let saved: BillingResult | undefined;
      if (check) {
        try { saved = await recoverBilling(body.request_id); }
        catch (error) {
          if ((error as { status?: number }).status !== 404) throw error;
          if (Object.keys(body).length === 1) throw {code:'draft_preview_required', knownUnapplied:true};
        }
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
    {action.result && <InvoiceAtomerLink invoice={action.result.invoice_id}/>}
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
  const replaces = query.get('replace') || '';
  const [params, setParams] = useState<BillingPreviewInput>(() => ({...emptyPreview,
    order_number: /^[1-9][0-9]{0,19}$/.test(order) ? order : '',
    ...(/^[1-9][0-9]{0,9}$/.test(replaces) ? {replacement:{invoice_id:Number(replaces),reason:''}} : {})}));
  const [existing, setExisting] = useState<BillingResult | null>(null);
  useEffect(() => {
    setExisting(null);
    if (configure || !/^[1-9][0-9]{0,19}$/.test(params.order_number)) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      currentOrderInvoice(params.order_number, controller.signal).then(result => {
        if (!controller.signal.aborted && result?.invoice_id && result.number) setExisting(result);
      }).catch(() => { /* Issuance separately enforces order identity and uniqueness. */ });
    }, 250);
    return () => {window.clearTimeout(timer); controller.abort();};
  }, [configure, params.order_number]);
  const [preview, setPreview] = useState<BillingPreview | null>(null);
  const [editing, setEditing] = useState(false);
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

    {error && <p role="alert" className="notice error">{label('errors.' + error)}{' '}
      {error === 'sales_billing_credit_original_first' && params.replacement &&
        <Link to={'/invoices/'+params.replacement.invoice_id+'?credit=1'}>{t('xtrek.createCredit')}</Link>}</p>}
    {busy && <p role="status">{t('common.loading')}</p>}
    <OperationResult action={issuance} />
    {existing && <p>{t('xtrek.orderDocument')} <Link to={'/invoices/'+existing.invoice_id}>{existing.number}</Link></p>}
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
            pattern={key === 'order_number' ? '[1-9][0-9]{0,19}' : undefined} value={params[key]} readOnly={key==='order_number' && !!params.replacement}
            onChange={event => { setParams({ ...params, [key]: event.target.value, ...(key==='order_number' ? {edits:undefined} : {}) }); setEditing(false); setPreview(null); setConfirmed(false); }} />
        </label>)}
        {params.replacement && <label>{t('xtrek.replaceReason')}<input required minLength={3} maxLength={250}
          data-testid="billing-replace-reason" value={params.replacement.reason} onChange={event=>{
            setParams({...params,replacement:{invoice_id:params.replacement!.invoice_id,reason:event.target.value}});
            setPreview(null);setEditing(false);setConfirmed(false);
          }}/></label>}
      </div><footer><button type="submit" disabled={!!existing && !params.replacement} data-testid="billing-preview">{label('preview')}</button></footer></fieldset></form>}
    </>}
    {!configure && (preview || error === 'sales_billing_business_case_review') && !editing && <button type="button" disabled={locked} onClick={() => {setEditing(true);setConfirmed(false);}}>{t('xtrek.editDraft')}</button>}
    {editing && <BillingDraftEditor preview={preview} previous={params.edits} busy={locked} cancel={()=>setEditing(false)} apply={edits=>{
      const next={...params,edits}; setParams(next);setConfirmed(false);setPreview(null);
      void perform(()=>billingPreview(next), value=>{setPreview(value);setEditing(false);});
    }}/>}
    {preview && !editing && <section aria-label={label('preview')}>
      <h3>{label('preview')}</h3>
      <p>{preview.buyer.lines.join(' · ')}</p>
      {preview.buyer.ids && <p>{Object.entries(preview.buyer.ids).map(([key,v])=>key+' '+v).join(' · ')}</p>}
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
            link_to_order:true, customer_type: preview.customer_type || 'consumer', delivered_and_advance_checked: true }, false);
        }}>{t('xtrek.issueAndLink')}</button>
      </fieldset>}
    </section>}
  </section>;
}

export function AtomerBillingCredit({ invoice, order }: { invoice: number; order?: string }) {
  const { t } = useTranslation();
  const [note, setNote] = useState(''), [confirmed, setConfirmed] = useState(false);
  const action = useIssuance('credit:' + invoice, (body: BillingCredit) => creditBilling(invoice, body));
  const [query] = useSearchParams();
  const replacementUrl = order && /^[1-9][0-9]{0,19}$/.test(order) ? '/xtrek/billing?'+new URLSearchParams({order,replace:String(invoice)}) : null;
  const [open, setOpen] = useState(query.get('credit')==='1'), [all, setAll] = useState(true);
  const [balance, setBalance] = useState<CreditBalance[] | null>(null), [failed, setFailed] = useState(false);
  const [selected, setSelected] = useState<Record<number,string>>({});
  const [attempt,setAttempt] = useState(0);
  useEffect(()=>{
    if (!open) return;
    let current=true; setFailed(false);
    creditOptions(invoice).then(v=>{if(current)setBalance(v);}).catch(()=>{if(current)setFailed(true);});
    return ()=>{current=false;};
  },[invoice,open,attempt,action.result]);
  const lines = Object.entries(selected).filter(([,qty])=>Number(qty)>0).map(([k,quantity])=>({position:Number(k),quantity}));
  if (!open && !action.pending) return <div className="atomer-actions">
    <button type="button" onClick={()=>setOpen(true)}>{t('xtrek.createCredit')}</button>
    {replacementUrl && <Link to={replacementUrl}>{t('xtrek.replaceInvoice')}</Link>}</div>;
  return <section className="panel"><h3>{t('xtrek.createCredit')}</h3>
    <OperationResult action={action} />
    {failed && <p role="alert">{t('xtrek.creditLoadFailed')} <button onClick={()=>setAttempt(v=>v+1)}>{t('atomerAvailability.refresh')}</button></p>}
    {replacementUrl && balance && !balance.some(row=>Number(row.remaining)>0) &&
      <Link to={replacementUrl}>{t('xtrek.prepareReplacement')}</Link>}
    {!action.result && balance?.some(row=>Number(row.remaining)>0) && <form onSubmit={event => {
      event.preventDefault();
      if (confirmed) void action.submit({ request_id:crypto.randomUUID(), reason:note.trim(), confirmed:true, link_to_order:true,...(all?{}:{lines}) },false);
    }}><fieldset disabled={action.busy || !!action.pending}>
      <label>{t('xtrek.creditScope')}<select value={all?'all':'some'} onChange={e=>{setAll(e.target.value==='all');setConfirmed(false);}}>
        <option value="all">{t('xtrek.creditAll')}</option><option value="some">{t('xtrek.creditSome')}</option>
      </select></label>
      {!all && balance.filter(r=>Number(r.remaining)>0).map(r=><label key={r.position}>{r.description} · {t('xtrek.creditBalance',{qty:r.remaining})}
        <input type="number" min="0" max={r.remaining} step="0.001" value={selected[r.position]??''}
          onChange={e=>{setSelected({...selected,[r.position]:e.target.value});setConfirmed(false);}}/></label>)}
      <label>{t('salesBilling.creditReason')}<input required minLength={3} maxLength={250} value={note} onChange={e=>{setNote(e.target.value);setConfirmed(false);}}/></label>
      <label className="check"><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>{t('xtrek.confirmCredit')}</label>
      <button type="submit" className="primary" disabled={!confirmed || !balance.some(r=>Number(r.remaining)>0) || !all && !lines.length}>{t('xtrek.creditAndLink')}</button>
    </fieldset></form>}
  </section>;
}
