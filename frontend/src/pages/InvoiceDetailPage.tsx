import { DetailDocuments } from '../components/InvoiceDocuments';
import React, { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { Link, useBlocker, useNavigate, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { ArrowLeft, Download, Edit, RefreshCw } from 'lucide-react';
import { accessRevision, hubUser, subscribeAccess } from '../api/access';
import {
  ArchivedInvoiceDetail, InvoiceOriginalFile, InvoiceMetadataChange, InvoicePaymentMethod, invoicePaymentMethods, InvoicePaymentRequest, InvoicePaymentResult, InvoiceReversalRequest,
  CreditCandidate, getCreditCandidates, addInvoicePayment, downloadInvoiceArchive, downloadSource, invoiceEvidence, downloadInvoiceFile, getArchivedInvoice,
  getInvoicePaymentOperation, prepareInvoiceProducts, previewWarmpeaceCards, saveWarmpeaceCards, reparseNorthfinderPdf, reparseSupplierPdf, reverseInvoicePayment, updateArchivedInvoice, useInvoiceFileDueDate,
} from '../api/invoiceArchive';
import { invoiceDate, invoiceError, invoiceMoney, InvoicePaymentBadge } from './invoiceArchiveUi';
import { todayDate } from '../utils/format';
import { InvoiceProcessingPanel, readPendingProcessing } from '../components/InvoiceProcessingPanel';
import { InvoiceProductLines } from '../components/InvoiceProductLines';
import { InvoiceAtomerLink } from '../components/XtrekDelivery';
import { AtomerBillingCredit } from '../components/AtomerBillingPanel';
import { createReceivingSession } from '../api/receiving';
import { InvoiceDialog } from '../components/InvoiceDialog';
import { HelpHint } from '../components/ui/HelpHint';
import './invoiceArchive.css';
import './invoiceDetail.css';

type PendingPayment = { invoice_id: number; actor: string; payment_id?: number; body: InvoicePaymentRequest | InvoiceReversalRequest };
const storageKey = (id: number) => `hub.invoice-payment.${id}`;
const currentActor = () => String(hubUser()?.id ?? hubUser()?.username ?? 'operator-token');
function readPending(id: number): PendingPayment | null {
  try { const value = JSON.parse(sessionStorage.getItem(storageKey(id)) || 'null');
    return value?.invoice_id === id && value.actor === currentActor() && /^[0-9a-f-]{36}$/i.test(value.body?.request_id || '') ? value : null;
  } catch { return null; }
}
function writePending(id: number, value: PendingPayment | null) {
  if (value) {
    const serialized = JSON.stringify(value);
    sessionStorage.setItem(storageKey(id), serialized);
    if (sessionStorage.getItem(storageKey(id)) !== serialized) throw new Error('storage_unavailable');
  } else {
    try { sessionStorage.removeItem(storageKey(id)); } catch { /* A completed UUID can safely be recovered again. */ }
  }
}
const editValues = (invoice: ArchivedInvoiceDetail) => ({
  invoice_number: invoice.invoice_number || '', invoice_date: invoice.invoice_date || '', due_date: invoice.due_date || '',
  total_amount: invoice.total_amount === null ? '' : String(invoice.total_amount), vat_rate: invoice.vat_rate === null ? '' : String(invoice.vat_rate),
  vat_included: invoice.vat_included, payment_needs_review: !!invoice.finance?.needs_review, notes: invoice.notes || '', currency: invoice.currency || '',
});
const decimalInput = (value: string) => value.trim().replace(',', '.');
const positiveMoney = (value: string) => /^\d+(\.\d{1,2})?$/.test(decimalInput(value)) && /[1-9]/.test(value);
const signedMoney = (value: string) => /^-?\d+(\.\d{1,2})?$/.test(decimalInput(value));

export interface InvoiceQuickAction {
  id: number;
  mode: 'payment' | 'receiving';
  onClose: () => void;
  onSaved: () => void;
}

export function InvoiceDetailPage({ quick }: { quick?: InvoiceQuickAction } = {}) {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const { invoiceId } = useParams<{ invoiceId: string }>();
  const id = quick?.id ?? Number(invoiceId);
  const quickMode = quick?.mode;
  const access = useSyncExternalStore(subscribeAccess, accessRevision);
  const [invoice, setInvoice] = useState<ArchivedInvoiceDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [editing, setEditing] = useState(false);
  const [edit, setEdit] = useState<ReturnType<typeof editValues> | null>(null);
  const [pending, setPending] = useState<PendingPayment | null>(() => readPending(id));
  const request = useRef(pending);
  const [creditId, setCreditId] = useState('');
  const [creditOpening, setCreditOpening] = useState('');
  const [credits, setCredits] = useState<CreditCandidate[]>([]);
  const [paymentOpen, setPaymentOpen] = useState(false);
  const [payment, setPayment] = useState({ kind: 'payment' as 'payment' | 'refund', amount: '', paid_at: '', dateUnknown: false, note: '', method: '' as InvoicePaymentMethod | '', opening_paid_amount: '' });
  const [reverseId, setReverseId] = useState<number | null>(null);
  const [reverseNote, setReverseNote] = useState('');
  const [conflict, setConflict] = useState(false);
  const [dateChoice, setDateChoice] = useState<{ invoiceId: number; fileId: number; current: string | null; target: string } | null>(null);
  const [processingLocked, setProcessingLocked] = useState(false);
  const working = useRef(false);
  const currentId = useRef(id); currentId.current = id;
  const view = useRef(0);
  useEffect(() => () => { view.current++; }, [id, access]);
  const dirty = !!(editing && invoice && edit && JSON.stringify(editValues(invoice)) !== JSON.stringify(edit));
  const blocker = useBlocker(({ currentLocation, nextLocation }) => dirty && currentLocation.pathname !== nextLocation.pathname);
  useEffect(() => {
    if (!dirty) return;
    const beforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ''; };
    window.addEventListener('beforeunload', beforeUnload); return () => window.removeEventListener('beforeunload', beforeUnload);
  }, [dirty]);
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError(''); setInvoice(null); setEditing(false); setConflict(false); setDateChoice(null);
    setPaymentOpen(false); setReverseId(null); setPending(readPending(id)); request.current = readPending(id);
    if (!Number.isSafeInteger(id) || id < 1) { setError(t('invoiceArchive.notFound')); setLoading(false); return; }
    getArchivedInvoice(id, controller.signal).then(value => {
      if (!controller.signal.aborted) { setInvoice(value); setEdit(editValues(value));
        if (quickMode === 'payment' && !readPendingProcessing(id) && value.finance && value.finance.status !== 'paid' && !value.archived_at && !readPending(id)) {
          beginPayment(value);
        }
      }
    }).catch(reason => { if (!controller.signal.aborted) setError(invoiceError(reason, t('invoiceArchive.loadFailed'))); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [id, access, refresh, t, quickMode]);
  const retain = (value: PendingPayment | null) => { writePending(id, value); request.current = value; setPending(value); };
  const fresh = async () => {
    const startedAccess = accessRevision();
    const value = await getArchivedInvoice(id);
    if (currentId.current === id && startedAccess === accessRevision()) { setInvoice(value); setEdit(editValues(value)); }
    return value;
  };
  const finishPayment = (value: InvoicePaymentResult) => {
    retain(null); setPaymentOpen(false); setReverseId(null); setReverseNote('');
    setPayment({ kind: 'payment', amount: '', paid_at: '', dateUnknown: false, note: '', method: '' as InvoicePaymentMethod | '', opening_paid_amount: '' });
    setInvoice(old => old ? { ...old, finance: value.finance, payment_revision: value.payment_revision, payment_status: value.finance.status, is_overdue: value.finance.is_overdue } : old);
    setError(''); setMessage(t('invoiceArchive.paymentSaved')); quick?.onSaved();
  };
  const recover = async () => {
    const operation = request.current; if (!operation || working.current) return;
    if (operation.actor !== currentActor() || operation.invoice_id !== id) {
      setError(t('invoiceArchive.operationActorChanged')); return;
    }
    const startedAccess = accessRevision(); working.current = true; setBusy(true); setError('');
    try { const value = await getInvoicePaymentOperation(id, operation.body.request_id, operation.body.expected_revision); if (startedAccess === accessRevision() && currentId.current === id) finishPayment(value); }
    catch (reason) { if (startedAccess === accessRevision() && currentId.current === id) setError(invoiceError(reason, t('invoiceArchive.paymentRecoveryPending'))); }
    finally { working.current = false; setBusy(false); }
  };
  const submitPayment = async (operation: PendingPayment) => {
    if (working.current) return;
    if (operation.actor !== currentActor() || operation.invoice_id !== id) {
      setError(t('invoiceArchive.operationActorChanged')); return;
    }
    try { retain(operation); } catch { setError(t('invoiceArchive.operationStorageUnavailable')); return; }
    const startedAccess = accessRevision(); working.current = true; setBusy(true); setError(''); setMessage('');
    try {
      const value = operation.payment_id === undefined ? await addInvoicePayment(id, operation.body as InvoicePaymentRequest) : await reverseInvoicePayment(id, operation.payment_id, operation.body);
      if (startedAccess === accessRevision() && currentId.current === id) finishPayment(value);
    } catch (reason) {
      if (startedAccess !== accessRevision() || currentId.current !== id) return;
      const failure = reason as { knownUnapplied?: boolean; status?: number };
      if (failure.knownUnapplied || [400, 401, 403, 422].includes(failure.status || 0)) {
        retain(null); setConflict(failure.status === 409); setError(invoiceError(reason, t(failure.status === 409 ? 'invoiceArchive.conflict' : 'invoiceArchive.paymentFailed')));
      } else {
        try { const result = await getInvoicePaymentOperation(id, operation.body.request_id, operation.body.expected_revision); if (startedAccess === accessRevision() && currentId.current === id) finishPayment(result); }
        catch { if (startedAccess === accessRevision() && currentId.current === id) setError(t('invoiceArchive.paymentUncertain')); }
      }
    } finally { working.current = false; setBusy(false); }
  };
  const saveMetadata = async (event: React.FormEvent) => {
    event.preventDefault(); if (!invoice || !edit || working.current || pending) return;
    working.current = true; setBusy(true); setError(''); setMessage('');
    const body: InvoiceMetadataChange = { expected_revision: invoice.finance?.payment_revision ?? invoice.payment_revision, due_date: edit.due_date || null, notes: edit.notes || null };
    if (edit.payment_needs_review !== !!invoice.finance?.needs_review) body.payment_needs_review = edit.payment_needs_review;
    if (!['supplier', 'shop'].includes(invoice.source_kind || '')) {
      body.invoice_number = edit.invoice_number || null; body.invoice_date = edit.invoice_date || null;
      if (!invoice.finance?.payments.length) { body.total_amount = decimalInput(edit.total_amount) || null; body.vat_rate = decimalInput(edit.vat_rate) || null; body.vat_included = edit.vat_included; body.currency = edit.currency || null; }
    }
    try { await updateArchivedInvoice(id, body); setEditing(false); await fresh(); setMessage(t('invoiceArchive.metadataSaved')); }
    catch (reason) {
      setConflict((reason as { status?: number }).status === 409);
      setError(invoiceError(reason, t((reason as { status?: number }).status === 409 ? 'invoiceArchive.conflict' : 'invoiceArchive.metadataFailed')));
    } finally { working.current = false; setBusy(false); }
  };
  const atomerCards = async (ids: number[], hash?: string) => {
    if (working.current) return null;
    const context = view.current;
    const startedAccess = accessRevision();
    const active = () => context === view.current && startedAccess === accessRevision();
    working.current = true; setBusy(true); setError(''); setMessage('');
    try {
      if (!hash) {
        const preview = await previewWarmpeaceCards(id, ids);
        return active() ? preview : null;
      }
      const result = await saveWarmpeaceCards(id, ids, hash);
      if (active()) await fresh();
      if (active()) setMessage(t(result.replayed ? 'invoiceArchive.atomerExisting' : 'invoiceArchive.atomerSaved', { count: result.created }));
    } catch (reason) {
      if (active()) setError(t((reason as { status?: number }).status === 409 || !hash
        ? 'invoiceArchive.atomerMismatch' : 'invoiceArchive.atomerUncertain'));
    } finally { working.current = false; setBusy(false); }
    return null;
  };
  const prepareProducts = async (lineIds: number[]) => {
    if (working.current || !lineIds.length) return;
    const context = view.current;
    working.current = true; setBusy(true); setError(''); setMessage('');
    try {
      const remaining = new Set(lineIds);
      while (remaining.size && view.current === context) {
        // The shared editor accepts at most 500 products per draft.
        const batch = [...remaining].slice(0, 500);
        const result = await prepareInvoiceProducts(id, batch);
        if (!result.draft_id) throw new Error('invoice_preparation_missing');
        if (view.current !== context) return;
        if (lineIds.length <= 500) {
          navigate(`/product-import?draft=${encodeURIComponent(result.draft_id)}`);
          return;
        }
        // The server can group repeat SKU lines across batches in the first draft.
        const updated = await fresh();
        if (view.current !== context) return;
        for (const line of updated.lines) {
          if (line.draft_id || line.matched_product_id && !line.can_prepare) remaining.delete(line.id);
        }
        if (batch.some(lineId => remaining.has(lineId))) throw new Error('invoice_preparation_missing');
      }
      if (view.current === context) setMessage(t('invoiceArchive.preparedProducts'));
    } catch (reason) {
      if (view.current !== context) return;
      // A committed draft can be resumed from the refreshed invoice after a lost response.
      try { await fresh(); } catch { /* The invoice can also be refreshed explicitly. */ }
      if (view.current === context) setError(invoiceError(reason, t('invoiceArchive.prepareFailed')));
    } finally { working.current = false; setBusy(false); }
  };
  const download = async (sourceOnly = false) => {
    if (working.current) return; working.current = true; setBusy(true); setError('');
    try { await (sourceOnly || !invoice ? downloadInvoiceArchive(id) : downloadSource(invoice)); } catch (reason) { setError(invoiceError(reason, t('invoiceArchive.downloadFailed'))); }
    finally { working.current = false; setBusy(false); }
  };
  const reparse = async () => {
    if (working.current) return;
    const startedAccess = accessRevision();
    working.current = true; setBusy(true); setError(''); setMessage('');
    try {
      const result = await (invoice?.supplier_code === 'northfinder' ? reparseNorthfinderPdf : reparseSupplierPdf)(id);
      await fresh();
      if (currentId.current !== id || startedAccess !== accessRevision()) return;
      if (result.document_type === 'credit_note' && result.processing?.status === 'complete') setMessage(t('invoiceUpload.creditRecorded'));
      else if (result.processing?.receiving_ready) setMessage(t('invoiceArchive.reparseReady'));
      else if (result.processing?.identity_review) setMessage(t('invoiceArchive.reparseVerifyCodes'));
      else if (result.supplier_code === 'vertone' && result.processing?.status === 'complete') setMessage(t('invoiceArchive.reparseNoCodes'));
      else setError(t('invoiceArchive.reparsePartial'));
    } catch (reason) {
      if (currentId.current !== id || startedAccess !== accessRevision()) return;
      const code = (reason as { detail?: { code?: string }; code?: string });
      setError(t(code?.detail?.code === 'invoice_reparse_conflict' || code?.code === 'invoice_reparse_conflict'
        ? 'invoiceArchive.reparseConflict' : 'invoiceArchive.reparseFailed'));
    } finally { working.current = false; setBusy(false); }
  };
  const locked = !!(quickMode && readPendingProcessing(id)) || busy || !!pending || conflict || processingLocked || !!invoice?.archived_at;
  async function applyFileDate() {
    if (!dateChoice || dateChoice.invoiceId !== id || working.current || locked || editing) return;
    const { fileId, current, target } = dateChoice;
    const startedAccess = accessRevision();
    const active = () => currentId.current === id && startedAccess === accessRevision();
    working.current = true; setBusy(true); setError(''); setMessage(''); setDateChoice(null);
    try {
      // A lost response can follow a successful write. Read the recorded date
      // after either outcome before offering another action.
      try { await useInvoiceFileDueDate(id, fileId, current); } catch { /* verified below */ }
      if (!active()) return;
      const reloaded = await fresh();
      if (!active()) return;
      if (reloaded.due_date === target) setMessage(t('invoiceArchive.metadataSaved'));
      else setError(t('invoiceArchive.documentFacts.dateNotConfirmed'));
    } catch {
      if (active()) { setConflict(true); setError(t('invoiceArchive.documentFacts.dateNotConfirmed')); }
    } finally { working.current = false; setBusy(false); }
  }
  const money = (value: string | number | null | undefined) => invoiceMoney(value, invoice?.currency, i18n.language);
  const otherOriginals: Pick<InvoiceOriginalFile, 'id' | 'filename' | 'file_type' | 'comparison'>[] =
    invoice?.original_files?.filter(file => !file.is_primary) ?? invoice?.files ?? [];
  const facts = invoice?.document_facts;
  const sourceDetails = [
    ['orderNumber', facts?.order_number],
    ['deliveryDate', facts?.delivery_date && invoiceDate(facts.delivery_date, i18n.language)],
    ['paymentMethod', facts?.payment?.method],
    ['variableSymbol', facts?.payment?.variable_symbol],
    ['documentDiscount', facts?.document_discount_percent != null && `${String(facts.document_discount_percent).replace('.', i18n.language === 'sk' ? ',' : '.')} %`],
    ['amountPrepaid', facts?.payment?.amount_prepaid != null && money(facts.payment.amount_prepaid)],
    ['amountDue', facts?.payment?.amount_due != null && money(facts.payment.amount_due)],
  ] as const;
  const finance = invoice?.finance;
  const estimated = finance?.estimated && finance.planned_outstanding_amount != null;
  const balanceLabel = t(estimated ? 'invoiceArchive.estimatedBalance' : 'invoiceArchive.outstanding');
  const balance = money(estimated ? finance?.planned_outstanding_amount : finance?.outstanding_amount);
  const sourceReadOnly = ['supplier', 'shop'].includes(invoice?.source_kind || '');
  const amountLocked = sourceReadOnly || !!finance?.payments.length;
  useEffect(() => {
    setCredits([]); setCreditId(''); setCreditOpening('');
    if (!paymentOpen || invoice?.direction !== 'purchase' || invoice.document_type !== 'invoice') return;
    const controller = new AbortController();
    getCreditCandidates(id, controller.signal).then(result => { if (!controller.signal.aborted) setCredits(result); })
      .catch(reason => { if (!controller.signal.aborted) setError(invoiceError(reason, t('invoiceArchive.completeness.creditLoadError'))); });
    return () => controller.abort();
  }, [id, paymentOpen, invoice?.direction, invoice?.document_type, t]);
  const credit = credits.find(item => String(item.id) === creditId);
  const paymentValid = positiveMoney(payment.amount) && (payment.dateUnknown || !!payment.paid_at) && (!finance?.opening_required || signedMoney(payment.opening_paid_amount))
    && (!credit?.opening_required || (signedMoney(creditOpening) && Number(decimalInput(creditOpening)) <= 0));
  const receipts = invoice?.processing?.receipts.filter(receipt => !receipt.archived) ?? [];
  const activeReceipt = receipts.find(receipt => receipt.id === invoice?.receiving_session_id) || receipts[0];
  const canReparse = invoice?.direction === 'purchase' && ['northfinder', 'activent-365', 'vertone', 'warmpeace', 'total-outdoor', 'ticket-to-the-moon',
    'sloger', 'husky', 'cyklo-zitny', 'sk-profi-bike', 'gramino', 'spokey', 'adventure-menu'].includes(invoice.supplier_code ?? '')
    && invoice.file_type === 'pdf' && (!invoice.is_parsed || (invoice.supplier_code === 'vertone'
      && invoice.lines.length > 0 && !invoice.lines.some(line => line.ean || line.matched_product_id)))
    && (invoice.source_kind === 'upload' || invoice.source_kind === 'supplier')
    && !invoice.archived_at && invoice.processing_status !== 'processed_without_stock'
    && !invoice.receiving_session_id && !invoice.processing?.receipts.length;

  function beginPayment(document: ArchivedInvoiceDetail) {
    const amount = document.finance?.outstanding_amount ?? document.finance?.gross_amount ?? '';
    setPayment({ kind: 'payment', amount: String(amount).replace(/^-/, ''), paid_at: todayDate(), dateUnknown: false, note: '', method: '', opening_paid_amount: '' });
    setPaymentOpen(true);
  }

  const notices = <>
{error && <div className="notice error" role="alert" data-testid="invoice-detail-error">{error}</div>}
    {message && <div className="notice success" role="status">{message}</div>}
    {pending && <section className="notice warning" data-testid="invoice-payment-pending"><p>{t('invoiceArchive.paymentUncertain')}</p><p className="small">{t('invoiceArchive.requestReference')}: {pending.body.request_id}</p><div className="actions">
      <button disabled={busy} data-testid="invoice-payment-recover" onClick={recover}>{t('invoiceArchive.recoverPayment')}</button><button disabled={busy} data-testid="invoice-payment-retry" onClick={() => submitPayment(pending)}>{t('invoiceArchive.retrySamePayment')}</button>
    </div></section>}
    {conflict && <div className="notice warning"><p>{t('invoiceArchive.conflict')}</p><button data-testid="invoice-conflict-reload" disabled={busy || !!pending} onClick={() => { setEditing(false); setRefresh(value => value + 1); }}>{t('invoiceArchive.loadLatest')}</button></div>}
  </>;
  const historyPanel = invoice && <section className="panel">{finance?.payments.length ? <div className="table-scroll"><table><thead><tr>{['paymentDate', 'paymentKind', 'paymentMethod', 'amount', 'notes', 'actor', 'actions'].map(key => <th key={key}>{t(`invoiceArchive.${key}`)}</th>)}</tr></thead><tbody>{finance.payments.map(row => <tr key={row.id} data-testid={`invoice-payment-row-${row.id}`}>
        <td>{row.paid_at ? invoiceDate(row.paid_at, i18n.language) : t('invoiceArchive.paymentDateUnknown')}</td><td>{t(`invoiceArchive.paymentKinds.${row.reverses_payment_id ? 'reversal' : row.kind}`)}{row.reversed_by_id && <span className="secondary">{t('invoiceArchive.reversed')}</span>}</td><td>{row.method ? t(`invoiceArchive.paymentMethods.${row.method}`) : '—'}</td><td className="amount">{invoiceMoney(row.amount, row.currency, i18n.language)}</td><td>{row.offset_invoice_id && <Link to={`/invoices/${row.offset_invoice_id}`}>{t('invoiceArchive.completeness.linkedOffset')}</Link>} {row.note || '—'}</td><td>{row.actor || '—'}</td>
        <td>{!['opening', 'reversal'].includes(row.kind) && !row.reverses_payment_id && !row.reversed_by_id && <button disabled={locked || editing} data-testid={`invoice-reverse-${row.id}`} onClick={() => { setReverseId(row.id); setReverseNote(''); }}>{t('invoiceArchive.reversePayment')}</button>}</td>
      </tr>)}</tbody></table></div> : <p className="muted">{t('invoiceArchive.noPaymentHistory')}</p>}
        {reverseId !== null && <form style={{ marginTop: '1rem' }} onSubmit={event => { event.preventDefault(); if (!finance || locked || !reverseNote.trim()) return;
          submitPayment({ invoice_id: id, actor: currentActor(), payment_id: reverseId, body: { request_id: crypto.randomUUID(), expected_revision: finance.payment_revision, note: reverseNote.trim() } });
        }}><fieldset disabled={locked}><p>{t('invoiceArchive.reverseHelp')}</p><label>{t('invoiceArchive.reason')}<input data-testid="invoice-reverse-note" required value={reverseNote} onChange={event => setReverseNote(event.target.value)} /></label><footer><button type="button" onClick={() => setReverseId(null)}>{t('common.cancel')}</button><button className="danger" data-testid="invoice-reverse-confirm" disabled={!reverseNote.trim()}>{t('invoiceArchive.confirmReversal')}</button></footer></fieldset></form>}
      </section>;
  const processingPanel = invoice && <InvoiceProcessingPanel receivingOnly={quickMode === 'receiving'} key={invoice.id} invoice={invoice} disabled={busy || !!pending || conflict || editing}
        onLockChange={setProcessingLocked} onChange={async result => {
          setInvoice(old => old ? { ...old, processing_revision: result.processing_revision,
            processing_status: result.processing.manual_status, archived_at: result.processing.archived_at,
            processing: old.processing ? { ...old.processing, ...result.processing } : undefined } : old);
          await fresh(); quick?.onSaved();
        }} />;
  async function startReceipt() {
    if (!invoice?.receiving_source_key || !invoice.supplier_code || locked || working.current) return;
    const context = view.current;
    working.current = true; setBusy(true); setError('');
    try {
      const session = await createReceivingSession(invoice.supplier_code, invoice.receiving_source_key, invoice.id);
      if (context === view.current) navigate('/receiving/' + encodeURIComponent(session.invoice_no) + '?' +
        new URLSearchParams({supplier: invoice.supplier_code, session: String(session.session_id)}));
    } catch (reason) {
      if (context === view.current) {
        setError(invoiceError(reason, t('workflow.receiptFailed')));
        await fresh().catch(() => undefined);
      }
    } finally { working.current = false; setBusy(false); }
  }
  const receiptLinks = invoice && (receipts.length > 0 && invoice.supplier_code ? <ul>{receipts.map(receipt => <li key={receipt.id}>
          <Link data-testid={receipt.id === activeReceipt?.id ? 'invoice-receiving-link' : undefined}
            to={`/receiving/${encodeURIComponent(receipt.invoice_number)}?${new URLSearchParams({ supplier: invoice.supplier_code!, session: String(receipt.id) })}`}>
            {t('invoiceArchive.openReceiving')} · {receipt.invoice_number} · {t(`invoiceArchive.receivingStatus.${receipt.status}`, { defaultValue: receipt.status })}
          </Link>
        </li>)}</ul> : !invoice.processing?.receipts.length && !!invoice.receiving_session_id && invoice.receiving_invoice_number && invoice.supplier_code && <Link data-testid="invoice-receiving-link" to={`/receiving/${encodeURIComponent(invoice.receiving_invoice_number)}?supplier=${encodeURIComponent(invoice.supplier_code)}&session=${encodeURIComponent(invoice.receiving_session_id)}`}>{t('invoiceArchive.openReceiving')}</Link>);
  const dialogTitle = (invoice?.invoice_number || invoice?.original_filename || String(id)) + ' · ' +
    t(quickMode === 'receiving' ? 'invoiceArchive.receiving' : 'invoiceArchive.paymentStatus');
  const dialog = <InvoiceDialog title={dialogTitle} busy={busy || processingLocked && quickMode === 'receiving'} onClose={() => quick ? quick.onClose() : setPaymentOpen(false)}>
    {notices}
    {quickMode === 'payment' && readPendingProcessing(id) && <Link to={'/invoices/' + id}>{t('workflow.pendingDetail')}</Link>}
    {loading && <p role="status">{t('common.loading')}</p>}
    {quickMode === 'receiving' ? <>{receiptLinks}
      {invoice?.receiving_source_key && !receipts.length && !invoice.receiving_session_id &&
        invoice.processing?.allowed_actions.includes('process_without_stock') &&
        <button className="primary" disabled={locked} onClick={startReceipt}>{t('workflow.startReceipt')}</button>}
      {processingPanel}</> : invoice && <>
      <p><InvoicePaymentBadge invoice={invoice}/> {t('invoiceArchive.paidAmount')} <strong>{money(finance?.paid_amount)}</strong> · {balanceLabel} <strong>{balance}</strong>
        {invoice.paid_at && <> · {invoiceDate(invoice.paid_at, i18n.language)}</>}</p>
      {paymentOpen && finance && <form className="panel" data-testid="invoice-payment-form" onSubmit={event => { event.preventDefault(); if (!paymentValid || locked) return;
        const body: InvoicePaymentRequest = { request_id: crypto.randomUUID(), expected_revision: finance.payment_revision, kind: payment.kind, amount: decimalInput(payment.amount), paid_at: payment.dateUnknown ? null : `${payment.paid_at}T00:00:00Z`, note: payment.note };
        if (credit) {
          body.credit_id = credit.id; body.credit_revision = credit.revision;
          if (credit.opening_required) body.credit_opening_paid_amount = decimalInput(creditOpening);
        } else if (payment.method) body.method = payment.method;
        if (finance.opening_required) body.opening_paid_amount = decimalInput(payment.opening_paid_amount);
        submitPayment({ invoice_id: id, actor: currentActor(), body });
      }}><h2>{t('invoiceArchive.managePayment')}</h2><p className="muted small">{t('invoiceArchive.paymentDirectionHelp')}</p><fieldset disabled={locked}><div className="fields">
        {!!credits.length && payment.kind === 'payment' && <label>{t('invoiceArchive.completeness.offset')}
          <select value={creditId} onChange={e => { setCreditId(e.target.value); setCreditOpening(''); const next = credits.find(c => String(c.id) === e.target.value);
            if (next?.available && finance.outstanding_amount && Number(next.available) < Number(finance.outstanding_amount)) setPayment({...payment, amount:next.available});
          }}><option value="">{t('invoiceArchive.completeness.noCredit')}</option>{credits.map(c =>
            <option key={c.id} value={c.id}>{c.number} · {c.available === null ? t('invoiceArchive.completeness.unknownCreditBalance') : money(c.available)}</option>)}</select></label>}
        {credit?.opening_required && <label>{t('invoiceArchive.completeness.creditOpening')} ({invoice.currency})
          <input required inputMode="decimal" value={creditOpening} onChange={event => setCreditOpening(event.target.value)} />
        </label>}
        <label>{t('invoiceArchive.paymentKind')}<select data-testid="invoice-payment-kind" value={payment.kind} onChange={event => {setCreditId(''); setPayment({ ...payment, kind: event.target.value as 'payment' | 'refund' });}}><option value="payment">{t('invoiceArchive.paymentKinds.payment')}</option><option value="refund">{t('invoiceArchive.paymentKinds.refund')}</option></select></label>
        <label>{t('invoiceArchive.amount')} ({invoice.currency})<input required data-testid="invoice-payment-amount" inputMode="decimal" pattern="[0-9]+([.,][0-9]{1,2})?" value={payment.amount} onChange={event => setPayment({ ...payment, amount: event.target.value })} /></label>
        <label>{t('invoiceArchive.paymentDate')}<input required={!payment.dateUnknown} disabled={payment.dateUnknown} data-testid="invoice-payment-date" type="date" value={payment.dateUnknown ? '' : payment.paid_at} onChange={event => setPayment({ ...payment, paid_at: event.target.value })} /></label>
        <label className="check"><input type="checkbox" data-testid="invoice-payment-date-unknown" checked={payment.dateUnknown} onChange={event => setPayment({ ...payment, dateUnknown: event.target.checked })} />{t('invoiceArchive.unknownPaymentDate')}</label>
        <label>{t('invoiceArchive.paymentMethod')}<select disabled={!!credit} data-testid="invoice-payment-method" value={payment.method}
          onChange={event => setPayment({ ...payment, method: event.target.value as InvoicePaymentMethod | '' })}><option value="">—</option>
          {invoicePaymentMethods.map(method => <option key={method} value={method}>{t(`invoiceArchive.paymentMethods.${method}`)}</option>)}</select></label>
        <label className="wide">{t('invoiceArchive.notes')}<input data-testid="invoice-payment-note" value={payment.note} onChange={event => setPayment({ ...payment, note: event.target.value })} /></label>
        {finance.opening_required && <label className="wide">{t('invoiceArchive.openingPaidAmount')} ({invoice.currency})<input required data-testid="invoice-opening-paid" inputMode="decimal" value={payment.opening_paid_amount} onChange={event => setPayment({ ...payment, opening_paid_amount: event.target.value })} /><span>{t('invoiceArchive.openingPaidHelp')}</span></label>}
      </div><p className="muted small">{t('invoiceArchive.paymentSignsHelp')}</p><footer><button type="button" onClick={() => quick ? quick.onClose() : setPaymentOpen(false)}>{t('common.cancel')}</button><button className="primary" data-testid="invoice-payment-save" disabled={!paymentValid}>{t('invoiceArchive.confirmPayment')}</button></footer></fieldset></form>}
      <h2>{t('invoiceArchive.paymentHistory')}</h2>{historyPanel}
    </>}
  </InvoiceDialog>;
  if (quick) return dialog;
  return <div className="invoice-archive invoice-detail">
    <header>
      <div>
        <Link className="invoice-back" to="/invoices"><ArrowLeft size={15}/>{t('invoiceArchive.back')}</Link>
        <div className="invoice-title">
          <h1>{invoice?.invoice_number || invoice?.original_filename || t('invoiceArchive.detailTitle')}</h1>
          {invoice && <>
            <span>{invoice.supplier_name || invoice.shop_name || invoice.shop_code || '—'}</span>
            <span className="muted small">{t(`invoiceArchive.directionLabels.${invoice.direction || 'purchase'}`)}</span>
            {invoice.document_type && invoice.document_type !== 'invoice' && <span className="badge credit-note">
              {t(`invoiceArchive.documentType.${invoice.document_type}`, { defaultValue: invoice.document_type })}</span>}
            {invoice.direction === 'purchase' && <span className="badge">{t('invoiceArchive.completeness.' + invoiceEvidence(invoice))}</span>}
            {invoice.pdf_missing && <span className="badge overdue">{t('invoiceProgress.unavailable')}</span>}
          </>}
        </div>
      </div>
      <div className="actions">
        {invoice && edit && !editing && <button disabled={locked} data-testid="invoice-edit-open" onClick={() => { setEdit(editValues(invoice)); setEditing(true); }}><Edit size={15} />{t('common.edit')}</button>}
        <button data-testid="invoice-detail-refresh" disabled={busy || dirty || processingLocked} onClick={() => setRefresh(value => value + 1)}><RefreshCw size={16} />{t('common.refresh')}</button>
      {invoice && (invoice.direction === 'sale' || ['withLines','originalOnly'].includes(invoiceEvidence(invoice))) &&
        <button disabled={busy} data-testid="invoice-original-download" onClick={() => download()}><Download size={16} />{t('invoiceArchive.downloadOriginal')}</button>}
      {invoice?.direction === 'purchase' && invoice.original_filename && !invoice.original_filename.toLowerCase().endsWith('.pdf') &&
        <button disabled={busy} onClick={() => download(true)}><Download size={16} />{t('invoiceArchive.downloadSource')}</button>}</div></header>
    {invoice?.direction === 'purchase' && invoice.document_type === 'invoice' && !invoice.archived_at &&
      <DetailDocuments key={access + ':' + invoice.id} id={invoice.id} refresh={refresh} access={access} onSaved={() => setRefresh(v => v + 1)} />}
    {facts?.activent_totals?.conflict && <p className="notice warning" role="alert">
      {t('invoiceArchive.conflictingTotals', facts.activent_totals)}
    </p>}
    {!!otherOriginals.length && <div className="stack">{otherOriginals.map(file =>
      <div key={file.id} className={file.comparison?.status === 'due_date_conflict' ? 'notice warning' : 'actions'}>
        <button type="button" disabled={busy} onClick={() => {
          void downloadInvoiceFile(id, file).catch(reason => setError(invoiceError(reason, t('invoiceArchive.downloadFailed'))));
        }}><Download size={15} />{file.filename}</button>
        {file.comparison?.status === 'alternate_print' && <span className="muted small">{t('invoiceArchive.documentFacts.alternatePrint')}</span>}
        {file.comparison?.status === 'due_date_conflict' && <p data-testid={`invoice-date-conflict-${file.id}`}>{t('invoiceArchive.documentFacts.conflictingDueDates', {
          original: invoiceDate(file.comparison.original_due_date, i18n.language),
          incoming: invoiceDate(file.comparison.incoming_due_date, i18n.language),
          recorded: invoiceDate(invoice?.due_date, i18n.language),
        })}</p>}
        {invoice && file.comparison?.status === 'due_date_conflict' && !!file.comparison.incoming_due_date && file.comparison.incoming_due_date !== invoice.due_date && !invoice.archived_at &&
          (dateChoice?.fileId === file.id && dateChoice.invoiceId === invoice.id
            ? <div className="actions"><span>{t('invoiceArchive.documentFacts.confirmDueDate', {
                current: invoiceDate(dateChoice.current, i18n.language), target: invoiceDate(dateChoice.target, i18n.language),
              })}</span>
              <button type="button" disabled={busy} onClick={() => setDateChoice(null)}>{t('common.cancel')}</button>
              <button type="button" className="primary" disabled={locked || editing} data-testid={`invoice-date-confirm-${file.id}`} onClick={applyFileDate}>{t('common.confirm')}</button>
            </div>
            : <button type="button" disabled={locked || editing} data-testid={`invoice-date-use-${file.id}`}
                onClick={() => setDateChoice({ invoiceId: invoice.id, fileId: file.id, current: invoice.due_date, target: file.comparison!.incoming_due_date! })}>
                {t('invoiceArchive.documentFacts.useDueDate')}</button>)}
      </div>)}</div>}
    {blocker.state === 'blocked'  && <div className="notice warning" role="alert"><p>{t('invoiceArchive.unsaved')}</p><div className="actions"><button onClick={() => blocker.reset()}>{t('invoiceArchive.keepEditing')}</button><button onClick={() => blocker.proceed()}>{t('invoiceArchive.discard')}</button></div></div>}
    {!paymentOpen && notices}
    {loading ? <div className="empty" role="status">{t('common.loading')}</div> : invoice && edit && <>
      <section className="panel invoice-overview" aria-label={t('invoiceArchive.invoiceInfo')}>
        {editing ? <form onSubmit={saveMetadata}><fieldset disabled={locked}><div className="fields">
          {(['invoice_number', 'invoice_date', 'due_date'] as const).map(key => <label key={key}>{t(`invoiceArchive.${key}`)}<input data-testid={`invoice-edit-${key}`} disabled={!!facts?.issued_by_hub || sourceReadOnly && key !== 'due_date'} type={key.endsWith('date') ? 'date' : 'text'} value={edit[key]} onChange={event => setEdit({ ...edit, [key]: event.target.value })} /></label>)}
          <label>{t('invoiceArchive.currency')}<input data-testid="invoice-edit-currency" disabled={amountLocked} pattern="[A-Z]{3}" maxLength={3} value={edit.currency} onChange={event => setEdit({ ...edit, currency: event.target.value.toUpperCase() })} /></label>
          <label>{t('invoiceArchive.sourceAmount')}<input data-testid="invoice-edit-total" inputMode="decimal" pattern="-?[0-9]+([.,][0-9]{1,2})?" disabled={amountLocked} value={edit.total_amount} onChange={event => setEdit({ ...edit, total_amount: event.target.value })} /></label>
          <label>{t('invoiceArchive.vatRate')}<input inputMode="decimal" disabled={amountLocked} value={edit.vat_rate} onChange={event => setEdit({ ...edit, vat_rate: event.target.value })} /></label>
          <label className="check"><input type="checkbox" disabled={amountLocked} checked={edit.vat_included} onChange={event => setEdit({ ...edit, vat_included: event.target.checked })} />{t('invoiceArchive.vatIncluded')}</label>
          <label className="check"><input type="checkbox" data-testid="invoice-payment-review" checked={edit.payment_needs_review}
            onChange={event => setEdit({ ...edit, payment_needs_review: event.target.checked })} />{t('invoiceArchive.status.unknown')}</label>
          <label className="wide">{t('invoiceArchive.notes')}<textarea rows={3} data-testid="invoice-edit-notes" value={edit.notes} onChange={event => setEdit({ ...edit, notes: event.target.value })} /></label>
        </div>{amountLocked && <p className="muted small">{t('invoiceArchive.amountLocked')}</p>}<footer><button type="button" onClick={() => setEditing(false)}>{t('common.cancel')}</button><button className="primary" data-testid="invoice-edit-save" disabled={!dirty}>{t('common.save')}</button></footer></fieldset></form>
          : <>
            <dl className="invoice-numbers">
              <div className="invoice-total">
                <dt>{t('invoiceArchive.detailGross')}</dt>
                <dd>{money(finance ? finance.gross_amount : invoice.total_with_vat ?? invoice.total_amount)}</dd>
              </div>
              <div className="invoice-tax">
                <dt>{t('invoiceArchive.netAmount')}</dt><dd>{money(invoice.total_without_vat)}</dd>
                <dt>{t('invoiceArchive.vatAmount')}</dt><dd>{money(invoice.vat_amount)}</dd>
              </div>
              <div><dt>{t('invoiceArchive.invoice_date')}</dt><dd>{invoiceDate(invoice.invoice_date, i18n.language)}</dd></div>
              <div className={finance?.is_overdue ? 'invoice-late' : ''}>
                <dt>{t('invoiceArchive.due_date')}</dt><dd>{invoiceDate(invoice.due_date, i18n.language)}</dd>
              </div>
              <div className="invoice-balance">
                <dt>{balanceLabel}<HelpHint symbol="i" label={t('invoiceArchive.paymentStatus')}>{t(estimated ? 'invoiceArchive.estimatedBalanceHelp' : 'invoiceArchive.manualPaymentsHelp')}</HelpHint></dt>
                <dd>{balance}</dd>
              </div>
            </dl>
            <div className="invoice-settlement">
              <InvoicePaymentBadge invoice={invoice} />
              <span>{t('invoiceArchive.paidAmount')} <strong>{money(finance?.paid_amount)}</strong></span>
              {invoice.direction !== 'sale' && !!invoice.original_filename && invoice.document_type !== 'credit_note' &&
                <span>{t('invoiceArchive.receiving')} <strong>{t(`invoiceArchive.receivingStatus.${activeReceipt?.status || (invoice.is_service_invoice ? 'processed_without_stock' : invoice.receiving_status)}`, { defaultValue: invoice.receiving_status })}</strong></span>}
              <button className="primary" disabled={locked || !finance} data-testid="invoice-payment-open" onClick={() => beginPayment(invoice)}>{t('invoiceArchive.managePayment')}</button>
            </div>
            {invoice.notes && (invoice.notes.length > 100 || invoice.notes.includes('\n') ?
              <details className="invoice-note small">
                <summary>{t('invoiceArchive.notes')} · {invoice.notes.split('\n')[0].slice(0, 60)}…</summary>
                <p>{invoice.notes}</p>
              </details> :
              <p className="invoice-note small"><span className="muted">{t('invoiceArchive.notes')}</span> {invoice.notes}</p>)}
            {!!invoice.related_invoices?.length && <div className="invoice-references">
              {t('invoiceArchive.documentFacts.referencedInvoices')}
              {invoice.related_invoices.map(ref => <span key={ref.invoice_number}>{ref.status === 'matched' && ref.invoice_id != null
                ? <Link to={`/invoices/${ref.invoice_id}`}>{ref.invoice_number}</Link>
                : <>{ref.invoice_number}{' · '}{t(`invoiceArchive.documentFacts.referenceStatus.${ref.status}`)}</>}
              </span>)}
            </div>}
          </>}
        {invoice.direction !== 'sale' && !!invoice.original_filename && invoice.document_type !== 'credit_note' && receiptLinks}
      </section>
      {facts?.replaces && <p>{t('xtrek.replacesInvoice')} <Link to={'/invoices/'+facts.replaces.invoice_id}>{facts.replaces.number}</Link></p>}
      {facts?.correction && <p>{t('salesBilling.originalInvoice')}{' '}
        <Link to={`/invoices/${facts.correction.invoice_id}`}>{facts.correction.number}</Link></p>}
      {facts?.issued_by_hub && (!hubUser() || hubUser()?.role === 'admin') && <InvoiceAtomerLink invoice={invoice.id}/>}
      {facts?.issued_by_hub && invoice.document_type === 'invoice' && (!hubUser() || hubUser()?.role === 'admin') &&
        <AtomerBillingCredit key={`${access}:${invoice.id}`} invoice={invoice.id} order={facts.order_number} />}
      <div className="invoice-tools">
        {processingPanel}
        {!paymentOpen && <details>
          <summary>{t('invoiceArchive.paymentHistory')} ({finance?.payments.length ?? 0})</summary>
          {historyPanel}
        </details>}
        <details data-testid="invoice-source-facts">
          <summary>{t('invoiceArchive.invoiceInfo')}</summary>
          <dl>
            {invoice.original_filename && <><dt>{t('invoiceArchive.file')}</dt><dd>{invoice.original_filename} {invoice.file_type?.toUpperCase()}</dd></>}
            <dt>{t('invoiceArchive.created_at')}</dt><dd>{invoiceDate(invoice.created_at, i18n.language)}</dd>
            {invoice.currency !== 'EUR' && <><dt>{t('invoiceArchive.currency')}</dt><dd>{invoice.currency || t('invoiceArchive.unknownCurrency')}</dd></>}
            {sourceDetails.map(([key, value]) => value
              ? <React.Fragment key={key}><dt>{t(`invoiceArchive.documentFacts.${key}`)}</dt><dd>{value}</dd></React.Fragment> : null)}
          </dl>
        </details>
      </div>
      {paymentOpen && !quick && dialog}
      <section className="panel invoice-lines"><header>
        <h2>{t('invoiceArchive.lines', { count: invoice.lines.length })}
          {!!invoice.lines.length && <HelpHint symbol="i" label={t('invoiceArchive.unitPrice')}>{t(invoice.vat_included ? 'invoiceArchive.pricesGross' : 'invoiceArchive.pricesNet')}</HelpHint>}
        </h2>
        {canReparse && <button type="button" data-testid="invoice-reparse-pdf" disabled={locked || editing} onClick={reparse}>{t('invoiceArchive.reparsePdf')}</button>}
      </header>{invoice.parse_error && <p className="notice warning">{t('invoiceArchive.parseIncomplete')}</p>}
        <InvoiceProductLines key={id} invoice={invoice} disabled={locked || editing} onPrepare={prepareProducts} onAtomerCards={atomerCards} />
      </section>
    </>}
  </div>;
}
export default InvoiceDetailPage;
