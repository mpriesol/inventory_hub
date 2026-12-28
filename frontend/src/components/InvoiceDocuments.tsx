import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { accessRevision } from '../api/access';
import {
  addRelatedDocument, getDocumentOverview, linkRelatedDocument, downloadRelatedDocument,
  type DocumentOverview, type InvoiceSupplierOption, type SupplierBalance, type RelatedDocument,
} from '../api/invoiceArchive';
import { invoiceDate, invoiceMoney } from '../pages/invoiceArchiveUi';

export function useDocuments(enabled: boolean, ids: string, refresh: number, access: number, supplier = '', invoiceId?: number) {
  const [overview, setOverview] = useState<DocumentOverview>();
  const [failed, setFailed] = useState(false);
  const [version, reload] = useState(0);
  useEffect(() => {
    setFailed(false);
    setOverview(undefined);
    if (!enabled) return;
    const controller = new AbortController();
    getDocumentOverview(ids, supplier, invoiceId, controller.signal)
      .then(data => { if (!controller.signal.aborted) setOverview(data); })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [enabled, ids, refresh, access, supplier, invoiceId, version]);
  return {overview, failed, reload: () => reload(v => v + 1)};
}

export function B2BBalance({value, compact}: {value?: SupplierBalance; compact?: boolean}) {
  const {t, i18n} = useTranslation();
  if (!value) return null;
  const summary = [t('invoiceDocs.b2b'), t('invoiceArchive.status.' + value.status),
    t('invoiceDocs.balance') + ' ' + invoiceMoney(value.outstanding, value.currency, i18n.language),
    invoiceDate(value.checked, i18n.language), t('invoiceDocs.' + value.comparison)].join(' · ');
  return <span className={value.comparison === 'mismatch' ? 'badge overdue' : 'secondary'} title={summary}>
    {compact ? 'B2B · ' + t('invoiceDocs.' + value.comparison) : summary}</span>;
}

export function InvoiceDocuments({supplier = '', suppliers = [], invoiceId, state, onSaved}: {
  onSaved?: () => void;
  supplier?: string; suppliers?: InvoiceSupplierOption[]; invoiceId?: number; state: ReturnType<typeof useDocuments>;
}) {
  const {t} = useTranslation();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [confirm, setConfirm] = useState<number>();
  const [adding, setAdding] = useState(false);
  const lock = useRef(false);
  const files = state.overview?.files || [];
  const visible = files.filter(row => !invoiceId || row.invoice_id === invoiceId);
  const pending = invoiceId ? files.filter(row => !row.invoice_id) : [];
  async function run(work: () => Promise<{replayed?: boolean} | void>, save = false) {
    if (lock.current) return;
    const started = accessRevision();
    lock.current = true;
    setBusy(true); setMessage('');
    try {
      const result = await work();
      if (started !== accessRevision() || !save) return;
      setMessage(t(result && result.replayed ? 'invoiceDocs.already' : 'invoiceDocs.saved'));
      setAdding(false); setConfirm(undefined); state.reload(); onSaved?.();
    } catch (reason) {
      if (started === accessRevision()) setMessage(t((reason as {code?: string})?.code === 'invoice_related_exists'
        ? 'invoiceDocs.already' : 'invoiceDocs.failed'));
    } finally { lock.current = false; setBusy(false); }
  }
  function fileRow(file: RelatedDocument) {
    return <div key={file.id} className="invoice-evidence-row">
      <strong className="badge">{t('invoiceDocs.kind.' + file.kind)}</strong>
      {!invoiceId && <span>{file.supplier_name}</span>}
      <button type="button" disabled={busy} onClick={() => run(() => downloadRelatedDocument(file))}>{file.filename}</button>
      {file.reference_number && <span>{t('invoiceDocs.finalRef')} {file.reference_number}</span>}
      {invoiceId && !file.invoice_id && (confirm === file.id
        ? <><button type="button" disabled={busy} onClick={() => run(async () => { await linkRelatedDocument(file.id, invoiceId); }, true)}>{t('invoiceDocs.confirmLink')}</button>
          <button type="button" disabled={busy} onClick={() => setConfirm(undefined)}>{t('common.cancel')}</button></>
        : <button type="button" disabled={busy} onClick={() => setConfirm(file.id)}>{t('invoiceDocs.link')}</button>)}
    </div>;
  }
  return <div className="invoice-evidence" data-testid="invoice-evidence">
    {invoiceId && <B2BBalance value={state.overview?.payments?.[invoiceId]} />}
    <div className="invoice-evidence-row">
      <strong>{t(invoiceId ? 'invoiceDocs.related' : 'invoiceDocs.waiting')} · {visible.length}</strong>
      <button type="button" aria-expanded={adding} disabled={busy} onClick={() => {setMessage(''); setAdding(!adding);}}>
        {t(adding ? 'common.cancel' : 'invoiceDocs.add')}</button>
      {!invoiceId && <small>{t('invoiceDocs.excluded')}</small>}
    </div>
    {state.failed && <p role="alert">{t('invoiceDocs.failed')}</p>}
    {message && <p role="status">{message}</p>}
    {adding && <form onSubmit={event => {
      event.preventDefault();
      const body = new FormData(event.currentTarget);
      if (invoiceId) body.set('invoice_id', String(invoiceId));
      void run(() => addRelatedDocument(body), true);
    }}><fieldset className="fields" disabled={busy}>
      {!invoiceId && <label>{t('invoiceArchive.supplier')}<select name="supplier_code" defaultValue={supplier} required>
        <option value="">{t('invoiceArchive.chooseSupplier')}</option>
        {suppliers.map(s => <option key={s.code} value={s.code}>{s.name}</option>)}</select></label>}
      <label>{t('invoiceDocs.document')}<select name="kind">
        {['proforma', 'delivery', 'packing', 'attachment', ...(invoiceId ? ['pdf','isdoc'] : [])].map(kind =>
          <option value={kind} key={kind}>{t('invoiceDocs.kind.' + kind)}</option>)}</select></label>
      {!invoiceId && <label>{t('invoiceDocs.finalRef')}<input name="reference" maxLength={100} /><small>{t('invoiceDocs.hint')}</small></label>}
      <label>{t('invoiceDocs.original')}<input type="file" name="file" required accept=".pdf,.isdoc,.xml,.doc,.docx,.xls,.xlsx,.csv,.tsv,.png,.jpg,.jpeg,.txt" /></label>
      <button type="submit" className="primary">{t('common.save')}</button>
    </fieldset></form>}
    {visible.map(fileRow)}
    {!!pending.length && <details><summary>{t('invoiceDocs.unlinked')} · {pending.length}</summary>{pending.map(fileRow)}</details>}
  </div>;
}

export function DetailDocuments({id, refresh, access, onSaved}: {onSaved?: () => void; id: number; refresh: number; access: number}) {
  const state = useDocuments(true, '', refresh, access, '', id);
  return <InvoiceDocuments state={state} invoiceId={id} onSaved={onSaved} />;
}
