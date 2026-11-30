import React, { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Download, RefreshCw } from 'lucide-react';
import { accessRevision, hubUnlocked, hubUser, subscribeAccess, unlockHub } from '../api/access';
import { adoptAtomerCatalogOpening, createAtomerAvailabilityRun, downloadAtomerAvailabilityRun, downloadAtomerReceiptQuantities, exportAtomerAvailabilityRun,
  getAtomerAvailabilityOptions, getAtomerAvailabilityRun, editAtomerAvailabilityRun, getAtomerAvailabilityEdit, listAtomerAvailabilityRuns,
   type AtomerAvailabilityCreate, type AtomerAvailabilityDetail, type AtomerAvailabilityExport, type AtomerAvailabilityOptions,
  type AtomerAvailabilityOverride, type AtomerAvailabilityRun, type AtomerAvailabilityQuery, type AtomerAvailabilityEdit, type AtomerAvailabilitySelection, type AtomerAvailabilityChanges } from '../api/atomerAvailability';
import { Button } from '../components/ui/Button.new';
import { AtomerOrderExportsPanel } from '../components/AtomerOrderExportsPanel';
import { XtrekDeliveryRun } from '../components/XtrekDelivery';
import { AtomerAvailabilityEditor } from './AtomerAvailabilityEditor';
import { StockCardLink } from '../components/product/StockCardLink';
import { AtomerCatalogDialog, AtomerDialog } from '../components/AtomerCatalogSource';
import { AtomerReviewNotices } from './AtomerReviewNotices';
import './AtomerAvailabilityPage.css';

const active = (run: AtomerAvailabilityRun | null) => !!run && (['queued', 'fetching'].includes(run.status)
  || (run.status === 'ready' && run.trigger === 'daily'));
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const errorCode = (error: unknown) => (error as { code?: string })?.code || 'request_failed';
const rejected = (error: unknown) => (error as { knownUnapplied?: boolean }).knownUnapplied === true || (error as { status?: number }).status === 422;
const draftKey = (id: string) => `hub.atomer-availability.draft.${id}`;
const editKey = (id: string) => `hub.atomer-availability.edit.${id}`;
function stored<T>(key: string): T | null { try { return JSON.parse(sessionStorage.getItem(key) || 'null'); } catch { return null; } }
function remember(key: string, value: unknown) { try { value === null ? sessionStorage.removeItem(key) : sessionStorage.setItem(key, JSON.stringify(value)); } catch { /* A browser storage limit must not prevent a safe server operation. */ } }
interface SavedDraft { revision: number; overrides: Record<string, AtomerAvailabilityOverride>; pending?: AtomerAvailabilityExport }

function ReceiptQuantities({ run, busy, showRows, download }: {
  run: AtomerAvailabilityDetail; busy: boolean; showRows: () => void;
  download: (ordersReconciled: boolean, salesPaused: boolean) => void;
}) {
  const { t } = useTranslation();
  const [paused, setPaused] = useState(false), [reconciled, setReconciled] = useState(false);
  const count = run.summary.quantity_exportable ?? 0;
  return <fieldset className="atomer-bulk" disabled={busy}>
    <legend>{t('atomerAvailability.receiptStockTitle')}</legend>
    <p>{t('atomerAvailability.receiptStockHelp')}</p>
    <p>{t('atomerAvailability.receiptStockCounts', { eligible: count, blocked: run.summary.quantity_blocked ?? 0, excluded: run.summary.quantity_excluded ?? 0 })}</p>
    <Button variant="secondary" size="sm" onClick={showRows}>{t('atomerAvailability.receiptShowRows')}</Button>
    <section className="atomer-receipt-guide">
      <p><a href="https://www.atomer.com/admin/index.php?modul=eshop-objednavky" target="_blank" rel="noopener noreferrer">{t('atomerAvailability.receiptOrderLink')}</a>{' '}{t('atomerAvailability.receiptOrderExport')}</p>
      <p>{t('atomerAvailability.receiptOrderCheck')}</p>
    </section>
    <label className="atomer-check-label"><input type="checkbox" checked={paused} onChange={e => setPaused(e.target.checked)} data-testid="receipt-sales-paused" />{t('atomerAvailability.receiptSalesPaused')}</label>
    <label className="atomer-check-label"><input type="checkbox" checked={reconciled} onChange={e => setReconciled(e.target.checked)} data-testid="receipt-orders-reconciled" />{t('atomerAvailability.receiptOrdersReconciled')}</label>
    <Button variant="secondary" icon={<Download size={16} />} disabled={!count || !paused || !reconciled || busy}
      onClick={() => { download(reconciled, paused); setPaused(false); setReconciled(false); }} data-testid="atomer-receipt-quantities">
      {t('atomerAvailability.receiptStockDownload')}
    </Button>
  </fieldset>;
}

export function AtomerAvailabilityPage() {
  const { t, i18n } = useTranslation(), [params, setParams] = useSearchParams();
  const [catalogOpen, setCatalogOpen] = useState(false), [importHelp, setImportHelp] = useState(false);
  const access = useSyncExternalStore(subscribeAccess, accessRevision, accessRevision);
  const batch = params.get('receiving_batch') || '', selectedId = params.get('run') || '';
  const invalidBatch = !!batch && !uuid.test(batch);
  const pendingKey = `hub.atomer-availability.pending.${batch || 'all'}`;
  const [options, setOptions] = useState<AtomerAvailabilityOptions | null>(null), [runs, setRuns] = useState<AtomerAvailabilityRun[]>([]);
  const [run, setRun] = useState<AtomerAvailabilityDetail | null>(null), [overrides, setOverrides] = useState<Record<string, AtomerAvailabilityOverride>>({});
  const [query, setQuery] = useState<AtomerAvailabilityQuery>({ view: 'changes', sort: 'code', direction: 'asc' });
  const queryRef = useRef(query), readingRows = useRef(false);
  const [section, setSection] = useState<'preview' | 'history'>('preview');
  const [pendingEdit, setPendingEdit] = useState<AtomerAvailabilityEdit | null>(null), [editMissing, setEditMissing] = useState(false);
  const [pendingExport, setPendingExport] = useState<AtomerAvailabilityExport | null>(null), [pendingRun, setPendingRun] = useState('');
  const [exportRecovered, setExportRecovered] = useState(false), [creationMissing, setCreationMissing] = useState(false);
  const warehouse = options?.warehouse_code || '';
  const [token, setToken] = useState(''), [busy, setBusy] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('');
  const request = useRef<AbortController | null>(null), inFlight = useRef(false), generation = useRef(0);
  const currentRun = useRef(run); currentRun.current = run;
  const visibleRuns = batch ? runs.filter(item => item.receiving_batch_id === batch) : runs;
  const canConfigure = !hubUser() || hubUser()?.role === 'admin';
  const isOpening = run?.trigger === 'opening';
  const sameOpening = options?.opening?.warehouse_id === run?.warehouse_id ? options?.opening : null;
  const historical = !!sameOpening && !!run && !batch && Date.parse(run.created_at) < Date.parse(sameOpening.saved_at);
  const aligned = !!sameOpening && !!run && ['ready', 'exported'].includes(run.status) && Date.parse(run.created_at) >= Date.parse(sameOpening.saved_at) && !run.summary.changed && !run.summary.unconfirmed && !batch;
  const receiptOrders = run?.receiving_batch_id && ['ready', 'exported'].includes(run.status) &&
    <AtomerOrderExportsPanel key={access + ':' + run.id} admin={canConfigure} receiptRunId={run.id} />;
  const dirty = Object.keys(overrides).length > 0;
  const canCreate = !!options?.source_configured && (!!batch || !!warehouse) && !active(run) && !busy && !dirty && !pendingExport && !pendingRun && !pendingEdit && !invalidBatch;
  const canFetchCatalog = !!options?.admin_source_configured && !(run?.coverage?.kind === 'admin_partial' && !options.admin_complete) && run?.coverage?.kind !== 'admin_complete';
  const date = (value?: string | null) => value ? new Date(value).toLocaleString(i18n.language) : t('atomerAvailability.notYet');
  const message = (code: string) => t(`atomerAvailability.errors.${code}`, { defaultValue: t('atomerAvailability.requestFailed') });

  async function operation<T>(action: (signal: AbortSignal) => Promise<T>, accept: (value: T) => void, failed?: (value: unknown) => void) {
    if (inFlight.current || !hubUnlocked()) return;
    inFlight.current = true; setBusy(true); setError('');
    const controller = new AbortController(), credential = accessRevision(), number = ++generation.current;
    request.current = controller;
    const isCurrent = () => number === generation.current && credential === accessRevision() && !controller.signal.aborted;
    try { const value = await action(controller.signal); if (isCurrent()) accept(value); }
    catch (value) { if (isCurrent()) { setError(errorCode(value)); failed?.(value); } }
    finally { if (request.current === controller) { inFlight.current = false; if (isCurrent()) setBusy(false); } }
  }
  const resetOptions = setOptions;
  function acceptRun(value: AtomerAvailabilityDetail) {
    if (value.view !== queryRef.current.view) return;
    if (batch && value.receiving_batch_id !== batch) throw Object.assign(new Error('Receipt export scope changed'), { code: 'atomer_availability_receipt_scope_invalid' });
    setRun(value);
    setPendingEdit(stored<AtomerAvailabilityEdit>(editKey(value.id)));
    if (value.id === pendingRun || value.id === stored<AtomerAvailabilityCreate>(pendingKey)?.request_id) {
      setPendingRun(''); remember(pendingKey, null);
    }
    const saved = stored<SavedDraft>(draftKey(value.id));
    if (value.status === 'exported') { setOverrides({}); setPendingExport(null); remember(draftKey(value.id), null); }
    else if (saved?.revision === value.revision) { setOverrides(saved.overrides || {}); setPendingExport(saved.pending || null); }
    else { setOverrides({}); setPendingExport(null); }
    setRuns(old => [value, ...old.filter(item => item.id !== value.id)]);
  }
  function selectRun(id: string) {
    setSection('preview');
    const next = new URLSearchParams(params); next.set('run', id); setParams(next, { replace: true });
  }
  function loadRows(nextQuery: AtomerAvailabilityQuery, offset = 0) {
    if (!run || (inFlight.current && !readingRows.current)) return;
    // A later filter/page request supersedes only an earlier read, never a write.
    generation.current++; request.current?.abort(); inFlight.current = false;
    queryRef.current = nextQuery; setQuery(nextQuery); readingRows.current = true;
    void operation(signal => getAtomerAvailabilityRun(run.id, offset, signal, nextQuery), acceptRun)
      .finally(() => { if (queryRef.current === nextQuery && !inFlight.current) readingRows.current = false; });
  }
  function refresh() {
    operation(async signal => {
      const [nextOptions, history] = await Promise.all([getAtomerAvailabilityOptions(signal), listAtomerAvailabilityRuns(signal)]);
      const id = stored<AtomerAvailabilityCreate>(pendingKey)?.request_id || selectedId || history.items.find(item => (item.receiving_batch_id || '') === batch)?.id;
      const detail = id && uuid.test(id) ? await getAtomerAvailabilityRun(id, currentRun.current?.id === id && currentRun.current.view === queryRef.current.view ? currentRun.current.offset : 0, signal, queryRef.current) : null;
      return { nextOptions, history, detail };
    }, ({ nextOptions, history, detail }) => {
      resetOptions(nextOptions); setRuns(history.items);
      if (detail) { acceptRun(detail); if (selectedId && detail.id !== selectedId) selectRun(detail.id); }
    });
  }
  useEffect(() => {
    generation.current++; request.current?.abort(); inFlight.current = false; readingRows.current = false;
    setCatalogOpen(false); setOptions(null); setRun(null); setRuns([]); setOverrides({}); setPendingExport(null); setBusy(false); setError(''); setNotice(''); setPendingEdit(null); setEditMissing(false);
    const saved = stored<AtomerAvailabilityCreate>(pendingKey); setPendingRun(saved && uuid.test(saved.request_id) ? saved.request_id : '');
    setExportRecovered(false); setCreationMissing(false);
    if (hubUnlocked() && !invalidBatch) refresh();
    return () => { generation.current++; request.current?.abort(); inFlight.current = false; };
  }, [access, batch, selectedId]);
  useEffect(() => {
    if (!active(run) || busy || !hubUnlocked()) return;
    const id = run!.id;
    const timer = window.setTimeout(() => operation(signal => getAtomerAvailabilityRun(id, 0, signal, queryRef.current), acceptRun), 3000);
    return () => window.clearTimeout(timer);
  }, [run, busy, access]);
  useEffect(() => {
    if (!dirty && !pendingExport && !pendingRun && !pendingEdit) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ''; };
    window.addEventListener('beforeunload', warn); return () => window.removeEventListener('beforeunload', warn);
  }, [dirty, pendingExport, pendingRun, pendingEdit]);

  function createPreview() {
    if (inFlight.current || !canCreate) return;
    const id = crypto.randomUUID(), body = { request_id: id, ...(batch ? { receiving_batch_id: batch } : { warehouse_code: warehouse }) };
    setPendingRun(id); remember(pendingKey, body); setNotice(''); setCreationMissing(false);
    operation(() => createAtomerAvailabilityRun(body),
      value => { setPendingRun(''); remember(pendingKey, null); selectRun(value.id); },
      value => { if (rejected(value)) { setPendingRun(''); remember(pendingKey, null); } });
  }
  function recoverRun() {
    const id = pendingRun || run?.id; if (!id) return;
    operation(signal => getAtomerAvailabilityRun(id, run?.view === queryRef.current.view ? run.offset : 0, signal, queryRef.current), value => { acceptRun(value); setExportRecovered(true); if (selectedId !== id) selectRun(id); },
      value => { if (pendingRun && (value as { status?: number }).status === 404) setCreationMissing(true); });
  }
  function retryCreation() {
    const body = stored<AtomerAvailabilityCreate>(pendingKey);
    if (!creationMissing || !body || body.request_id !== pendingRun || inFlight.current) return;
    setCreationMissing(false);
    operation(() => createAtomerAvailabilityRun(body), value => { setPendingRun(''); remember(pendingKey, null); selectRun(value.id); });
  }
  function editPreview(selection: AtomerAvailabilitySelection, changes: AtomerAvailabilityChanges) {
    if (!run || run.status !== 'ready' || active(run) || pendingExport || pendingEdit || dirty || inFlight.current) return;
    const payload: AtomerAvailabilityEdit = { request_id: crypto.randomUUID(), expected_revision: run.revision, selection, changes };
    setPendingEdit(payload); setEditMissing(false); remember(editKey(run.id), payload);
    submitEdit(run.id, payload);
  }
  async function refreshedRows(id: string, signal: AbortSignal) {
    const offset = currentRun.current?.id === id ? currentRun.current.offset : 0;
    const value = await getAtomerAvailabilityRun(id, offset, signal, queryRef.current);
    return offset > 0 && offset >= value.total
      ? getAtomerAvailabilityRun(id, Math.max(0, Math.ceil(value.total / 100) - 1) * 100, signal, queryRef.current) : value;
  }
  function submitEdit(id: string, payload: AtomerAvailabilityEdit) {
    operation(async signal => { await editAtomerAvailabilityRun(id, payload); remember(editKey(id), null); return refreshedRows(id, signal); },
      value => { setPendingEdit(null); setEditMissing(false); acceptRun(value); setNotice('editSaved'); },
      value => { if (rejected(value)) { setPendingEdit(null); remember(editKey(id), null); } });
  }
  function recoverEdit() {
    if (!run || !pendingEdit) return;
    operation(async signal => { await getAtomerAvailabilityEdit(run.id, pendingEdit.request_id, signal); remember(editKey(run.id), null); return refreshedRows(run.id, signal); },
      value => { setPendingEdit(null); setEditMissing(false); acceptRun(value); setNotice('editSaved'); },
      value => { if (errorCode(value) === 'atomer_availability_edit_missing') setEditMissing(true); });
  }
  function discard() { if (!run || pendingExport) return; setOverrides({}); remember(draftKey(run.id), null); }
  function adoptOpening() {
    if (!run || !canCreate || !canConfigure || options?.opening) return;
    operation(signal => adoptAtomerCatalogOpening(run.id, run.revision, signal), value => {
      if (value.opening) setOptions(old => old && ({ ...old, opening: value.opening }));
      selectRun(value.id);
    });
  }
  function exportPreview() {
    if (!run || run.status !== 'ready' || active(run) || busy || inFlight.current || pendingEdit || (pendingExport && !exportRecovered)) return;
    const payload = pendingExport || { expected_revision: run.revision, overrides: Object.values(overrides).sort((a, b) => a.code.localeCompare(b.code)) };
    setPendingExport(payload); setExportRecovered(false); remember(draftKey(run.id), { revision: run.revision, overrides, pending: payload });
    operation(async signal => { await exportAtomerAvailabilityRun(run.id, payload); return getAtomerAvailabilityRun(run.id, 0, signal, queryRef.current); },
      value => { acceptRun(value); setNotice('exportReady'); },
      value => { if (rejected(value)) { setPendingExport(null); remember(draftKey(run.id), { revision: run.revision, overrides }); } });
  }
  return <div className="atomer-availability">
    <header>{batch && <p><Link to={`/receiving?batch=${encodeURIComponent(batch)}`}>{t('atomerAvailability.backToReceiving')}</Link></p>}</header>
    <nav className="atomer-tabs" aria-label={t('atomerAvailability.sections')}><Button variant={section === 'preview' ? 'primary' : 'secondary'} onClick={() => setSection('preview')} data-testid="atomer-tab-preview">{t('xtrek.currentRun')}</Button><Button variant={section === 'history' ? 'primary' : 'secondary'} onClick={() => setSection('history')} data-testid="atomer-tab-history">{t('atomerAvailability.history')}</Button></nav>
    {invalidBatch && <p role="alert" className="atomer-error">{t('atomerAvailability.invalidBatch')}</p>}
    {!hubUnlocked() ? <form className="atomer-fields" onSubmit={event => { event.preventDefault(); unlockHub(token); setToken(''); }}>
      <label>{t('atomerAvailability.access')}<input type="password" value={token} data-testid="atomer-token" autoComplete="off" onChange={event => setToken(event.target.value)} /></label>
      <Button type="submit" disabled={!token.trim()} data-testid="atomer-unlock">{t('atomerAvailability.unlock')}</Button>
    </form> : !invalidBatch && <>
      {error && <p role="alert" className="atomer-error">{message(error)}</p>}
      {notice && <p role="status">{t(`atomerAvailability.${notice}`)}</p>}
      <section className="atomer-panel" hidden={section !== 'preview'}>
        <div className="atomer-heading"><h2>{t('atomerAvailability.previewTitle')}</h2><Button variant="secondary" icon={<RefreshCw size={16} />} disabled={busy} onClick={refresh} data-testid="atomer-refresh">{t('atomerAvailability.refreshView')}</Button></div>
        <p className="atomer-muted">{t(batch ? 'atomerAvailability.receivingScope' : 'atomerAvailability.allScope')}</p>
        {options && <>
          <p>{t(options.enabled ? 'atomerAvailability.scheduleOn' : 'atomerAvailability.scheduleOff')} {options.enabled && options.next_run_at && t('atomerAvailability.nextRun', { date: date(options.next_run_at) })}</p>
          {!options.source_configured && <p className="atomer-notice">{t('atomerAvailability.sourceMissing')} <Link to="/settings/connections/atomer#source">{t('xtrek.openSource')}</Link></p>}
          {options.last_error && <p role="alert" className="atomer-error">{message(options.last_error)}</p>}

          <div className="atomer-actions"><Button disabled={!canCreate} onClick={createPreview} data-testid="atomer-create">{t(batch ? 'atomerAvailability.createReceivingPreview' : 'atomerAvailability.createPreview')}</Button>
            {dirty && !pendingExport && <Button variant="secondary" disabled={busy} onClick={discard} data-testid="atomer-discard">{t('atomerAvailability.discard')}</Button>}
          </div>
        </>}
        {pendingRun && <div className="atomer-notice" role="alert"><p>{t('atomerAvailability.creationUncertain')}</p><Button variant="secondary" disabled={busy} onClick={recoverRun} data-testid="atomer-recover-run">{t('atomerAvailability.recover')}</Button>
          {creationMissing && <Button variant="secondary" disabled={busy} onClick={retryCreation} data-testid="atomer-retry-create">{t('atomerAvailability.retryCreation')}</Button>}</div>}
        {!options && !busy && <Button variant="secondary" onClick={refresh}>{t('atomerAvailability.refresh')}</Button>}
        {busy && <p role="status">{t('atomerAvailability.loading')}</p>}
      </section>
      {run && <section className="atomer-panel" hidden={section !== 'preview'} data-testid="atomer-preview">
        <div className="atomer-heading"><h2>{t(isOpening ? 'xtrek.openingTitle' : run.status === 'exported' ? 'atomerAvailability.csvDetail' : 'atomerAvailability.editablePreview')}</h2><span className="atomer-status" data-testid="atomer-run-status">{isOpening ? t('xtrek.openingSaved') : t(`atomerAvailability.runStatus.${run.status === 'ready' && active(run) ? 'exporting' : run.status}`)}</span></div>
        <p className="atomer-muted">{t('atomerAvailability.sourceDate', { date: date(run.source_fetched_at) })}</p>
        {run.opening && <p role="status">{t('xtrek.openingCounts', { codes: run.opening.codes, labels: run.opening.labels, cards: run.opening.cards })}</p>}
        {run.opening?.fiscal && <p>{t('xtrek.openingFiscal', { rows: run.opening.fiscal.rows, warehouse: run.opening.fiscal.warehouse, date: date(run.opening.fiscal.at) })}</p>}
        {canConfigure && canCreate && !options?.opening && run.trigger === 'manual' && run.status === 'ready'
          && run.coverage && run.coverage.kind !== 'buyers_only' &&
          <Button variant="secondary" onClick={adoptOpening} data-testid="atomer-adopt-opening">{t('xtrek.adoptOpening')}</Button>}
        {historical && <p>{t('xtrek.beforeOpening')} <Button variant="secondary" size="sm" disabled={busy} onClick={() => selectRun(sameOpening!.id)}>{t('xtrek.openingTitle')}</Button></p>}
        {aligned && <p role="status">{t('xtrek.noNewChanges')} <Button size="sm" variant="secondary" disabled={busy} onClick={() => loadRows({view:'all'})}>{t('xtrek.showSourceValues')}</Button></p>}
        {!isOpening && !aligned && !historical && <AtomerReviewNotices run={run} showRows={view => loadRows({view})}
          automatic={canFetchCatalog} canRefresh={canCreate}
          openSource={() => canFetchCatalog ? createPreview() : setCatalogOpen(true)} />}
        {importHelp && <AtomerDialog title={t('xtrek.checkImport')} close={() => setImportHelp(false)}>
          <div className="xtrek-catalog-source">
            <p>{t('xtrek.importPurpose')}</p>
            <ol>
              <li>{t('xtrek.importHistoryStep')} <button className="xtrek-row-edit" onClick={() => { setImportHelp(false); setSection('history'); }}>{t('atomerAvailability.history')}</button></li>
              <li>{t('xtrek.importCheckStep')} <a href="https://help.atomer.com/e-shop/e-shop-import-synchro/univerzalny-importno-sychronizacny-modul/" target="_blank" rel="noopener noreferrer">{t('xtrek.importManual')}</a></li>
              <li>{t('xtrek.importVerifyStep')} <Button size="sm" variant="secondary" disabled={!canCreate} onClick={() => {
                setImportHelp(false);
                if (options?.admin_source_configured || !options?.admin_upload) createPreview();
                else setCatalogOpen(true);
              }}>{t('xtrek.verifyAgain')}</Button></li>
            </ol>
          </div>
        </AtomerDialog>}
        {catalogOpen && <AtomerCatalogDialog canUpload={canConfigure} disabled={!canCreate} configured={options?.admin_source_configured} withPreview
          close={() => setCatalogOpen(false)} onSaved={() => { setCatalogOpen(false); createPreview(); }} />}
        {!!run.missing_products?.length && <div className="atomer-notice" data-testid="atomer-missing-products"><strong>{t('atomerAvailability.missingProducts')}</strong><ul>{run.missing_products.map(product => <li key={product.id}><StockCardLink productId={product.id} sku={product.sku}>{product.sku} - {product.name}</StockCardLink></li>)}</ul></div>}
        {run.error && <p role="alert" className="atomer-error">{message(run.error)}</p>}
        {!isOpening && !aligned && run.summary && <dl className="atomer-counts">{(['total', 'changed', 'exportable', 'blocked', 'unmatched'] as const).map(key => <div key={key}><dt>{t(`atomerAvailability.counts.${key}`)}</dt><dd>{run.summary[key] ?? (key === 'exportable' ? run.summary.changed : 0)}</dd></div>)}</dl>}
        {['ready', 'exported'].includes(run.status) && <>
          {run.status === 'ready' && !isOpening && !aligned && <p className="atomer-muted">{t(active(run) ? 'atomerAvailability.dailyExportHelp' : 'atomerAvailability.editHelp')}</p>}
          {pendingExport && <div className="atomer-notice" role="alert"><p>{t('atomerAvailability.exportUncertain')}</p><Button variant="secondary" disabled={busy} onClick={recoverRun} data-testid="atomer-recover-export">{t('atomerAvailability.recover')}</Button></div>}
          {pendingEdit && <div className="atomer-notice" role="alert"><p>{t('atomerAvailability.editUncertain')}</p><Button variant="secondary" disabled={busy} onClick={recoverEdit} data-testid="atomer-recover-edit">{t('atomerAvailability.recover')}</Button>{editMissing && <Button variant="secondary" disabled={busy} onClick={() => submitEdit(run.id, pendingEdit)} data-testid="atomer-retry-edit">{t('atomerAvailability.retryEdit')}</Button>}</div>}
          {dirty && <p className="atomer-notice">{t('atomerAvailability.previousDraft')}</p>}
          {!isOpening && !historical && !aligned && (run.status === 'exported' || run.status === 'ready' && !active(run) && !pendingEdit && !pendingExport && !dirty && !busy) && <XtrekDeliveryRun key={run.id} run={run.id} revision={run.revision} sent={refresh}/>}
          {receiptOrders}
          {run.receiving_batch_id && run.summary.quantity_exportable !== undefined && <ReceiptQuantities key={`${run.id}-${run.revision}`} run={run}
            busy={busy || dirty || !!pendingEdit || !!pendingExport}
            showRows={() => loadRows({ view: 'all', sort: 'code', direction: 'asc' })}
            download={(reconciled, paused) => operation(signal => downloadAtomerReceiptQuantities(run.id, run.revision, reconciled, paused, signal), () => {})} />}
          {(!aligned || query.view !== 'changes') && <AtomerAvailabilityEditor run={{ ...run, rows: (run.view === query.view ? run.rows : []).map(row => ({ ...row,
            ...(overrides[row.code]?.visibility !== undefined ? { proposed_visibility: overrides[row.code].visibility! } : {}),
            ...(overrides[row.code]?.availability !== undefined ? { proposed_availability: overrides[row.code].availability! } : {}),
          })) }} query={query} canEdit={!isOpening && !historical && run.status === 'ready' && !active(run) && !busy && !pendingExport && !pendingEdit && !dirty}
            busy={busy} canRead={!busy || readingRows.current} load={loadRows} edit={editPreview}
            checkImport={() => setImportHelp(true)} checkSource={() => setCatalogOpen(true)} />}
          {!isOpening && (!aligned && !historical || run.download_available) && <div className="atomer-actions"><span className="xtrek-effect">{t('xtrek.fileEffect')}</span>
            {run.status === 'ready' && !historical && !active(run) && <Button disabled={busy || run.view !== query.view || !!pendingEdit || (!!pendingExport && !exportRecovered) || !run.summary?.total || Object.values(overrides).some(value => value.availability !== undefined && !value.availability.trim())} onClick={exportPreview} data-testid="atomer-export">{t(pendingExport ? 'atomerAvailability.retryExport' : 'atomerAvailability.exportCsv')}</Button>}
            {run.download_available && <Button icon={<Download size={16} />} disabled={busy} onClick={() => operation(() => downloadAtomerAvailabilityRun(run.id), () => {})} data-testid="atomer-download">{t('atomerAvailability.download')}</Button>}
          </div>}
          {run.status === 'exported' && <p>{t('atomerAvailability.manualImport')}</p>}
        </>}
      </section>}
      <section className="atomer-panel" hidden={section !== 'history'}><h2>{t('atomerAvailability.history')}</h2><p className="atomer-muted">{t('atomerAvailability.retention')}</p>
        <div className="atomer-downloads">{visibleRuns.map(item => <div className="atomer-download" key={item.id}><div><strong>{date(item.created_at)}</strong><small>{item.opening ? t('xtrek.openingTitle') : t(`atomerAvailability.runStatus.${item.status === 'ready' && active(item) ? 'exporting' : item.status}`)} · {t('atomerAvailability.changedCount', { count: item.summary?.exportable ?? item.summary?.changed ?? 0 })}</small></div>
          <div className="atomer-actions"><Button variant="secondary" size="sm" disabled={busy || dirty || !!pendingExport || !!pendingRun || !!pendingEdit || item.id === run?.id} onClick={() => selectRun(item.id)} data-testid={`atomer-open-${item.id}`}>{t('atomerAvailability.open')}</Button>
            {item.download_available && <Button variant="secondary" size="sm" icon={<Download size={14} />} disabled={busy} onClick={() => operation(() => downloadAtomerAvailabilityRun(item.id), () => {})} data-testid={`atomer-download-${item.id}`}>CSV</Button>}</div></div>)}</div>
        {!visibleRuns.length && <p>{t('atomerAvailability.noHistory')}</p>}
      </section>
    </>}
  </div>;
}
