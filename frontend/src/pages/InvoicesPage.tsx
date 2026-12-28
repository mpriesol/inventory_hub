import { useDocuments, InvoiceDocuments, B2BBalance } from '../components/InvoiceDocuments';
import { InvoiceDetailPage, type InvoiceQuickAction } from './InvoiceDetailPage';
import React, { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { Link, Navigate, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Download, RefreshCw, Upload, ChevronLeft, ChevronRight, FileText, BarChart3, ChevronDown, ChevronUp } from 'lucide-react';
import { accessRevision, hubUser, subscribeAccess } from '../api/access';
import {
  ArchivedInvoice, InvoiceArchiveFilters, InvoiceArchivePage, InvoiceArchiveStats, ShopInvoiceSyncResult, InvoiceArchiveStatus,
  InvoiceSupplierOption, SupplierInvoiceDownloadResult,
  downloadSource, invoiceEvidence, downloadInvoiceArchive, downloadSupplierInvoices, getArchiveShops, getArchiveSuppliers, getInvoiceArchive, getInvoiceArchiveStats, getInvoiceSupplierOptions,
  invoiceArchiveDefaults, invoiceArchiveQuery, getInvoiceArchiveStatus, syncShopInvoiceArchive,
} from '../api/invoiceArchive';
import { invoiceDate, invoiceError, invoiceMoney, invoiceSourceDiagnostic, InvoicePaymentBadge } from './invoiceArchiveUi';
import { InvoiceProgress } from '../components/InvoiceProgress';
import { todayDate } from '../utils/format';
import { InvoiceBatchPayments } from '../components/InvoiceBatchPayments';
import { InvoiceDueCalendar } from '../components/InvoiceDueCalendar';
import { InvoiceUploadModal } from '../components/InvoiceUploadModal';
import './invoiceArchive.css';

const sortColumns = ['invoice_number', 'supplier_name', 'invoice_date', 'due_date', 'total_amount', 'outstanding_amount', 'payment_status', 'receiving_status', 'original_filename', 'created_at'];
const batchId = (value: string | null) => value && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value) ? value : '';

export function LegacyInvoiceListRedirect() {
  const [source] = useSearchParams();
  const target = new URLSearchParams();
  const supplier = source.get('supplier_code') || source.get('supplier');
  const batch = batchId(source.get('batch'));
  if (supplier && /^[a-z0-9_-]{1,50}$/i.test(supplier)) target.set('supplier_code', supplier);
  if (batch) target.set('receiving_batch', batch);
  if (source.get('include_archived') === 'true') target.set('include_archived', 'true');
  return <Navigate replace to={{ pathname: '/invoices', search: target.toString() }} />;
}

function filtersFromUrl(params: URLSearchParams): InvoiceArchiveFilters {
  const result = { ...invoiceArchiveDefaults };
  (Object.keys(result) as (keyof InvoiceArchiveFilters)[]).forEach(key => {
    if (params.has(key)) (result as Record<string, string>)[key] = params.get(key) || '';
  });
  if (!['purchase', 'sale'].includes(result.direction)) result.direction = 'purchase';
  if (!['asc', 'desc'].includes(result.sort_order)) result.sort_order = 'desc';
  if (!sortColumns.includes(result.sort_by)) result.sort_by = 'invoice_date';
  return result;
}

function ArchiveDashboard({ stats }: { stats: InvoiceArchiveStats }) {
  const { t, i18n } = useTranslation();
  const [chosen, setChosen] = useState('EUR');
  const group = stats.totals_by_currency.find(row => (row.currency || '') === chosen) || stats.totals_by_currency[0];
  const currency = group?.currency ?? null;
  const monthly = stats.monthly.filter(row => row.currency === currency).slice(-6);
  const plan = group?.plan;
  const balances = plan || group;
  const aging = (plan && stats.planned_aging ? stats.planned_aging : stats.aging).filter(row => row.currency === currency);
  const bars = (rows: { label: string; value: string | null }[], overdue = false) => {
    const maximum = Math.max(0, ...rows.map(row => Math.abs(Number(row.value || 0))));
    return rows.length ? rows.map((row, index) => <div className="chart-row" key={index}>
      <span>{row.label}</span><span className="chart-track" aria-hidden="true"><span className={`chart-fill${overdue ? ' overdue' : ''}`} style={{ display: 'block', width: `${maximum ? Math.abs(Number(row.value || 0)) / maximum * 100 : 0}%` }} /></span>
      <span className="amount">{invoiceMoney(row.value, currency, i18n.language)}</span>
    </div>) : <p className="muted small">{t('invoiceArchive.noChartData')}</p>;
  };
  return <section className="panel" data-testid="invoice-dashboard">
    <header><div><h2>{t(stats.direction === 'sale' ? 'invoiceArchive.salesOverview' : 'invoiceArchive.purchaseOverview')}</h2><p className="muted small">{t(stats.include_archived ? 'invoiceArchive.dashboardScopeWithArchived' : 'invoiceArchive.dashboardScope', { count: stats.total_invoices })}</p></div>
      {stats.totals_by_currency.length > 1 && <label>{t('invoiceArchive.currency')}<select data-testid="dashboard-currency" value={currency || ''} onChange={event => setChosen(event.target.value)}>
        {stats.totals_by_currency.map(row => <option key={row.currency || 'unknown'} value={row.currency || ''}>{row.currency || t('invoiceArchive.unknownCurrency')}</option>)}
      </select></label>}
    </header>
    {group ? <><div className="metric-grid" style={{ marginTop: '.9rem' }}>
      <div className="metric"><span className="muted">{t('invoiceArchive.invoiceValue')}</span><strong>{invoiceMoney(group.total_amount, currency, i18n.language)}</strong><small>{t('invoiceArchive.documentsCount', { count: group.invoice_count })}</small></div>
      <div className="metric"><span className="muted">{t(plan ? 'invoiceArchive.paymentPlan' : 'invoiceArchive.outstanding')}</span><strong>{invoiceMoney(balances.outstanding_amount, currency, i18n.language)}</strong><small>{t('invoiceArchive.documentsCount', { count: balances.unpaid_count })}</small></div>
      <div className="metric"><span className="muted">{t(plan ? 'invoiceArchive.planOverdue' : 'invoiceArchive.status.overdue')}</span><strong style={{ color: 'var(--color-error)' }}>{invoiceMoney(balances.overdue_amount, currency, i18n.language)}</strong><small>{t('invoiceArchive.documentsCount', { count: balances.overdue_count })}</small></div>
    </div>
    {group.unknown_amount_count > 0 && <p className="notice warning small">{t('invoiceArchive.unknownAmounts', { count: group.unknown_amount_count })}</p>}
    {!!plan?.estimated_count && <p className="notice warning small" data-testid="invoice-plan-estimates">{t('invoiceArchive.planEstimates', { amount: invoiceMoney(plan.estimated_amount, currency, i18n.language), count: plan.estimated_count })}</p>}
    {!!(plan ? plan.excluded_count : group.unknown_outstanding_count) && <p className="notice warning small" data-testid="invoice-unknown-payments">{t(plan ? 'invoiceArchive.excludedPayments' : 'invoiceArchive.unknownPayments', { count: plan ? plan.excluded_count : group.unknown_outstanding_count })}</p>}
    <div className="charts"><div><h2>{t('invoiceArchive.monthly')}</h2>{bars(monthly.map(row => ({ label: row.month, value: row.total_amount })))}</div>
      <div><h2>{t(plan ? 'invoiceArchive.planAging' : 'invoiceArchive.agingTitle')}</h2>{bars(aging.map(row => ({ label: t(`invoiceArchive.aging.${row.bucket}`), value: row.outstanding_amount })), true)}</div></div>
    </> : <p className="muted">{t('invoiceArchive.empty')}</p>}
  </section>;
}

export function InvoicesPage() {
  const { t, i18n } = useTranslation();
  const access = useSyncExternalStore(subscribeAccess, accessRevision);
  const [params, setParams] = useSearchParams();
  const query = params.toString();
  const receivingBatch = batchId(params.get('receiving_batch'));
  const applied = useMemo(() => filtersFromUrl(new URLSearchParams(query)), [query]);
  const page = Math.max(1, Number.parseInt(params.get('page') || '1', 10) || 1);
  const [filters, setFilters] = useState(applied);
  const [mobileFilters, setMobileFilters] = useState(false);
  const [mobileTools, setMobileTools] = useState(false);
  const activeFilters = Object.entries(applied).filter(([key, value]) => value && key !== 'direction' &&
    key !== 'sort_by' && key !== 'sort_order' && key !== 'payment_status' && key !== 'is_overdue').length;
  const loadedList = useRef<{ query: string; access: number } | null>(null);
  const [data, setData] = useState<InvoiceArchivePage | null>(null);
  const [stats, setStats] = useState<InvoiceArchiveStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [statsError, setStatsError] = useState(false);
  const [showDashboard, setShowDashboard] = useState(false);
  const showCompleteness = params.has('progress') && applied.direction === 'purchase';
  const currentYear = Number(todayDate().slice(0, 4));
  const progressYear = Number(params.get('progress'));
  function changeProgress(year?: number) {
    const next = new URLSearchParams(params);
    if (year) next.set('progress', String(year)); else next.delete('progress');
    setParams(next, { replace: showCompleteness && !!year });
  }
  const [showCalendar, setShowCalendar] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [working, setWorking] = useState(false);
  const [quick, setQuick] = useState<Pick<InvoiceQuickAction, 'id' | 'mode'> | null>(null);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [archiveStatus, setArchiveStatus] = useState<InvoiceArchiveStatus | null>(null);
  const [archiveStatusError, setArchiveStatusError] = useState(false);
  const [suppliers, setSuppliers] = useState<InvoiceSupplierOption[]>([]);
  const [supplierDownload, setSupplierDownload] = useState<string | null>(null);
  const [supplierResult, setSupplierResult] = useState<SupplierInvoiceDownloadResult | null>(null);
  const [syncOpen, setSyncOpen] = useState(false);
  const [shops, setShops] = useState<{ code: string; name: string }[]>([]);
  const [sync, setSync] = useState({ shop: '', date_from: '', date_to: '', invoice_number: '' });
  const [syncResult, setSyncResult] = useState<ShopInvoiceSyncResult | null>(null);
  const [syncUncertain, setSyncUncertain] = useState(false);
  const [retryAt, setRetryAt] = useState(0);
  const [now, setNow] = useState(Date.now());
  useEffect(() => { if (retryAt > Date.now()) { const timer = window.setInterval(() => setNow(Date.now()), 1000); return () => window.clearInterval(timer); } }, [retryAt]);

  useEffect(() => { setFilters(applied); setSelected(new Set()); }, [applied]);
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError('');
    if (loadedList.current?.query !== query || loadedList.current.access !== access) { setData(null); setSelected(new Set()); }
    getInvoiceArchive(applied, page, controller.signal).then(value => { if (!controller.signal.aborted) { loadedList.current = {query, access}; setData(value); } })
      .catch(reason => { if (!controller.signal.aborted) setError(invoiceError(reason, t('invoiceArchive.loadFailed'))); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [query, refresh, access, t]);
  useEffect(() => {
    if (!showDashboard) return;
    const controller = new AbortController(); setStats(null); setStatsError(false);
    getInvoiceArchiveStats(applied.direction, controller.signal, applied.include_archived === 'true').then(value => { if (!controller.signal.aborted) setStats(value); })
      .catch(() => { if (!controller.signal.aborted) setStatsError(true); });
    return () => controller.abort();
  }, [applied.direction, applied.include_archived, refresh, access, showDashboard]);
  useEffect(() => {
    const controller = new AbortController();
    Promise.allSettled([getArchiveSuppliers(controller.signal), getInvoiceSupplierOptions(controller.signal)]).then(results => {
      if (controller.signal.aborted) return;
      const options = new Map<string, InvoiceSupplierOption>();
      results.forEach(result => { if (result.status === 'fulfilled') result.value.forEach(row => options.set(row.code, { ...options.get(row.code), ...row })); });
      setSuppliers([...options.values()].sort((a, b) => a.name.localeCompare(b.name, i18n.language) || a.code.localeCompare(b.code)));
      if (results.some(result => result.status === 'rejected')) setError(t('invoiceArchive.suppliersFailed'));
    });
    return () => controller.abort();
  }, [access, i18n.language, t]);
  useEffect(() => {
    const controller = new AbortController();
    if (syncOpen) getArchiveShops(controller.signal).then(value => setShops(value.shops)).catch(() => { if (!controller.signal.aborted) setError(t('invoiceArchive.shopsFailed')); });
    return () => controller.abort();
  }, [syncOpen, access, t]);

  useEffect(() => {
    if (applied.direction !== 'purchase') { setArchiveStatus(null); return; }
    const controller = new AbortController();
    let timer: number, previous: string | undefined;
    setArchiveStatus(null); setArchiveStatusError(false);
    const poll = async () => {
      try {
        const value = await getInvoiceArchiveStatus(controller.signal);
        if (controller.signal.aborted) return;
        const signature = JSON.stringify(value);
        if (previous !== undefined && signature !== previous) setRefresh(old => old + 1);
        previous = signature; setArchiveStatus(value); setArchiveStatusError(false);
      } catch { if (!controller.signal.aborted) setArchiveStatusError(true); }
      finally { if (!controller.signal.aborted) timer = window.setTimeout(poll, 15000); }
    };
    poll();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [applied.direction, access]);

  const update = (key: keyof InvoiceArchiveFilters, value: string) => { setFilters(old => ({ ...old, [key]: value })); setSelected(new Set()); };
  const apply = (values: InvoiceArchiveFilters = filters, nextPage = 1) => {
    const next = new URLSearchParams(invoiceArchiveQuery({ ...values, page: nextPage }));
    if (receivingBatch) next.set('receiving_batch', receivingBatch);
    setParams(next);
  };
  const status = applied.is_overdue === 'true' ? 'overdue' : applied.payment_status || 'all';
  const statusFilter = (value: string) => apply({ ...applied, payment_status: ['all', 'overdue'].includes(value) ? '' : value, is_overdue: value === 'overdue' ? 'true' : '' });
  const download = async (ids: ArchivedInvoice | number[]) => {
    if (working) return; setWorking(true); setError('');
    try { await (Array.isArray(ids) ? downloadInvoiceArchive(ids) : downloadSource(ids)); } catch (reason) { setError(invoiceError(reason, t('invoiceArchive.downloadFailed'))); }
    finally { setWorking(false); }
  };
  const syncBatch = async (continuation = false) => {
    if (working || !sync.shop || !sync.date_from || !sync.date_to) return;
    setWorking(true); setError(''); setSyncUncertain(false);
    try {
      const value = await syncShopInvoiceArchive(sync.shop, { date_from: sync.date_from, date_to: sync.date_to, ...(sync.invoice_number.trim() ? { invoice_number: sync.invoice_number.trim() } : {}), ...(continuation && syncResult?.next ? syncResult.next : { page: 1, offset: 0 }) });
      setSyncResult(value); setRetryAt(value.retry_after ? Date.now() + value.retry_after * 1000 : 0); setNow(Date.now()); setRefresh(value => value + 1);
    } catch (reason) {
      setSyncUncertain(true);
      setError([invoiceError(reason, t('invoiceArchive.syncFailed')),
        invoiceSourceDiagnostic((reason as { detail?: unknown })?.detail, t)].filter(Boolean).join(' '));
    }
    finally { setWorking(false); }
  };
  const downloadableSuppliers = suppliers.filter(option => option.is_active !== false
    && ['paul-lange-web', 'northfinder-web', 'zookee-web'].includes(option.download_strategy || ''));
  const downloadFromSupplier = async () => {
    if (working || !supplierDownload || !downloadableSuppliers.some(option => option.code === supplierDownload)) return;
    setWorking(true); setError(''); setMessage(''); setSupplierResult(null);
    try {
      const result = await downloadSupplierInvoices(supplierDownload);
      setSupplierResult(result);
      apply({ ...invoiceArchiveDefaults, supplier_code: supplierDownload });
      setRefresh(value => value + 1);
    } catch {
      setError(t('invoiceArchive.supplierDownloadFailed'));
    } finally { setWorking(false); }
  };
  const invoiceTitle = (invoice: ArchivedInvoice) => invoice.invoice_number || invoice.original_filename;
  const rows = data?.items || [];
  const documents = useDocuments(applied.direction === 'purchase' && !!data, rows.map(row => row.id).join(','), refresh, access, applied.supplier_code);
  const sortHeader = (label: string, key: string, amount = false) => <th key={key} className={amount ? 'amount' : undefined}
    aria-sort={applied.sort_by === key ? applied.sort_order === 'asc' ? 'ascending' : 'descending' : 'none'}>
    <button type="button" className="sort-header" data-testid={`invoice-sort-${key}`} disabled={working || loading}
      onClick={() => apply({ ...applied, sort_by: key, sort_order: applied.sort_by === key && applied.sort_order === 'asc' ? 'desc' : 'asc' })}
      aria-label={t('invoiceArchive.sortColumn', { column: t(`invoiceArchive.${label}`), order: t(applied.sort_by === key && applied.sort_order === 'asc' ? 'invoiceArchive.desc' : 'invoiceArchive.asc') })}>
      {t(`invoiceArchive.${label}`)}<span aria-hidden="true">{applied.sort_by === key ? applied.sort_order === 'asc' ? '↑' : '↓' : '↕'}</span>
    </button>
  </th>;

  return <div className="invoice-archive invoice-list">
    {quick && <InvoiceDetailPage key={access + ':' + quick.id} quick={{ ...quick, onClose: () => setQuick(null), onSaved: () => setRefresh(v => v + 1) }}/>}
    <header><div>{receivingBatch && <Link data-testid="invoice-return-batch" to={`/receiving?${new URLSearchParams({ batch: receivingBatch })}`}>{t('invoiceArchive.returnToReceipt')}</Link>}
      <h1>{t('invoiceArchive.title')}</h1></div>
      <div className="actions"><button data-testid="invoice-refresh" disabled={working || loading} onClick={() => setRefresh(value => value + 1)}><RefreshCw size={16} />{t('common.refresh')}</button>
        {applied.direction === 'purchase' ? <>
          {downloadableSuppliers.length > 0 && <button type="button" data-testid="invoice-supplier-download-open" disabled={working} aria-expanded={supplierDownload !== null}
            onClick={() => { setSupplierResult(null); setSupplierDownload(supplierDownload === null ? downloadableSuppliers.find(option => option.code === applied.supplier_code)?.code || '' : null); }}>
            <Download size={16} />{t('invoiceArchive.supplierDownload')}</button>}
          <button className="primary" data-testid="invoice-upload-open" disabled={working} onClick={() => setUploadOpen(value => !value)}><Upload size={16} />{t('invoiceArchive.addInvoice')}</button></>
          : <button className="primary" data-testid="invoice-sync-open" disabled={working} onClick={() => setSyncOpen(value => !value)}><Download size={16} />{t('invoiceArchive.syncShop')}</button>}</div>
    </header>
    <div className="invoice-nav"><div className="status-tabs" aria-label={t('invoiceArchive.direction')}>
      {(['purchase', 'sale'] as const).map(direction => <button key={direction} data-testid={`invoice-direction-${direction}`} disabled={working} aria-pressed={applied.direction === direction} onClick={() => { apply({ ...invoiceArchiveDefaults, direction }); setUploadOpen(false); setShowCalendar(false); setSyncOpen(false); setSupplierDownload(null); setSupplierResult(null); }}>
        {t(`invoiceArchive.directionLabels.${direction}`)}</button>)}
    </div>
    <button type="button" className="mobile-toggle" aria-expanded={mobileTools} aria-controls="invoice-view-tools"
      onClick={() => setMobileTools(!mobileTools)}>{t('workflow.tools')} <ChevronDown size={15}/></button>
    <div id="invoice-view-tools" className="invoice-view-tools" data-expanded={mobileTools}><button type="button" className="quiet" data-testid="invoice-summary-toggle" aria-expanded={showDashboard} aria-controls="invoice-financial-overview" onClick={() => setShowDashboard(value => !value)}>
      <BarChart3 size={16} />{t(showDashboard ? 'invoiceArchive.hideSummary' : 'invoiceArchive.showSummary')}{showDashboard ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
    </button>{applied.direction === 'purchase' && <button type="button" className="quiet" data-testid="invoice-calendar-toggle" aria-expanded={showCalendar} aria-controls="invoice-due-planning" onClick={() => setShowCalendar(value => !value)}>
      {t(showCalendar ? 'invoiceCalendar.hide' : 'invoiceCalendar.show')}{showCalendar ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
    </button>}{applied.direction === 'purchase' && <button type="button" data-testid="invoice-progress-toggle" aria-expanded={showCompleteness}
        onClick={() => changeProgress(showCompleteness ? undefined : currentYear)}>{t('invoiceArchive.completeness.title')}</button>}</div></div>
    {showCompleteness && <InvoiceProgress key={access} year={Number.isInteger(progressYear) && progressYear >= 2000 && progressYear <= currentYear ? progressYear : currentYear}
      changeYear={changeProgress} refresh={refresh} suppliers={suppliers} initialSupplier={applied.supplier_code}
      onSaved={() => setRefresh(v => v + 1)} from={applied.date_from} to={applied.date_to} />}
    {applied.direction === 'sale' && (!hubUser() || hubUser()?.role === 'admin') &&
      <Link className="primary" data-testid="atomer-billing-open" to="/xtrek/billing">{t('salesBilling.title')}</Link>}
    {error && <div role="alert" className="notice error" data-testid="invoice-error">{error}</div>}
    {message && <div role="status" className="notice success">{message}</div>}

    {applied.direction === 'purchase' && supplierDownload !== null && <form className="panel" onSubmit={event => { event.preventDefault(); void downloadFromSupplier(); }}>
      <fieldset disabled={working}><div className="fields"><label>{t('invoiceArchive.supplier')}
        <select data-testid="invoice-supplier-download-select" value={supplierDownload} onChange={event => { setSupplierDownload(event.target.value); setSupplierResult(null); }}>
          <option value="">{t('invoiceArchive.chooseSupplier')}</option>
          {downloadableSuppliers.map(option => <option key={option.code} value={option.code}>{option.name}</option>)}
        </select></label></div><footer><button type="submit" className="primary" data-testid="invoice-supplier-download-start" disabled={!supplierDownload}>{t('invoiceArchive.supplierDownload')}</button></footer>
      </fieldset>
      {supplierResult && <div role="status" className={`notice ${supplierResult.ok && supplierResult.archive?.status === 'completed' ? 'success' : 'warning'}`}>
        <p>{t('invoiceArchive.supplierDownloadResult', { downloaded: supplierResult.downloaded, skipped: supplierResult.skipped, failed: supplierResult.failed })}</p>
        {!supplierResult.ok && <p>{t(supplierResult.errors?.some(error => /cloudflare|turnstile/i.test(error)) ? 'invoiceArchive.supplierDownloadBlocked' : 'invoiceArchive.supplierDownloadFailed')}</p>}
        {supplierResult.archive?.status !== 'completed' && <p>{t('invoiceArchive.supplierArchivePending')}</p>}
      </div>}
    </form>}
    {applied.direction === 'purchase' && archiveStatusError && <p role="status" className="notice warning">{t('invoiceArchive.archiveStatusFailed')}</p>}
    {!!archiveStatus?.items.length && <section className="notice warning" data-testid="invoice-archive-status"><h2>{t('invoiceArchive.archiveProcessing')}</h2>
      {archiveStatus.items.map(item => <div key={item.supplier_code}><strong>{suppliers.find(row => row.code === item.supplier_code)?.name || item.supplier_code}</strong>
        <p>{t('invoiceArchive.archiveProgress', { count: item.scanned })}</p>
        {[...item.conflicts, ...item.uploads].map((row, index) => <p key={index}>{row.source_key || t('invoiceArchive.archiveProcessing')}: {row.code ? t('invoiceArchive.archiveIssue', { code: row.code }) : t('invoiceArchive.archiveWaiting')}</p>)}
      </div>)}
    </section>}
    <InvoiceUploadModal allowService open={uploadOpen} initialSupplier={applied.supplier_code} onClose={() => setUploadOpen(false)} onUploaded={() => { setRefresh(value => value + 1); }} />
    {syncOpen && <section className="panel"><h2>{t('invoiceArchive.syncShop')}</h2><p className="muted small">{t('invoiceArchive.syncHelp')}</p>
      <fieldset disabled={working}><div className="fields" style={{ marginTop: '.9rem' }}>
        <label>{t('invoiceArchive.shop')}<select data-testid="sync-shop" value={sync.shop} onChange={event => { setSync({ ...sync, shop: event.target.value }); setSyncResult(null); }}><option value="">{t('invoiceArchive.chooseShop')}</option>{shops.map(shop => <option key={shop.code} value={shop.code}>{shop.name}</option>)}</select></label>
        <label>{t('invoiceArchive.optionalSyncNumber')}<input maxLength={100} value={sync.invoice_number} onChange={event => { setSync({ ...sync, invoice_number: event.target.value }); setSyncResult(null); }} /></label>
        {(['date_from', 'date_to'] as const).map(key => <label key={key}>{t(`invoiceArchive.${key}`)}<input data-testid={`sync-${key}`} type="date" value={sync[key]} onChange={event => { setSync({ ...sync, [key]: event.target.value }); setSyncResult(null); }} /></label>)}
      </div><footer><button onClick={() => setSyncOpen(false)}>{t('common.close')}</button><button className="primary" data-testid="invoice-sync-start" disabled={!sync.shop || !sync.date_from || !sync.date_to || sync.date_to < sync.date_from} onClick={() => syncBatch()}>{t('invoiceArchive.syncStart')}</button></footer></fieldset>
      {syncUncertain && <p className="notice warning">{t('invoiceArchive.syncUncertain')}</p>}
      {syncResult && <div style={{ marginTop: '.9rem' }}><p role="status">{t('invoiceArchive.syncResult', { imported: syncResult.imported, unchanged: syncResult.unchanged, failed: syncResult.failed })}</p>
        {syncResult.stopped_error && <p className="notice warning" data-testid="invoice-sync-stopped">{t('invoiceArchive.syncStopped')} ({syncResult.stopped_error}) {invoiceSourceDiagnostic(syncResult, t)}</p>}
        {syncResult.items.some(row => row.error) && <ul>{syncResult.items.filter(row => row.error).map((row, index) => <li key={index}>{row.invoice_number}: {row.error}</li>)}</ul>}
        {syncResult.next ? <button data-testid="invoice-sync-next" disabled={working || retryAt > now} onClick={() => syncBatch(true)}>{t('invoiceArchive.syncNext')}{retryAt > now ? ` (${Math.ceil((retryAt - now) / 1000)} s)` : ''}</button> : <p className="muted small">{t('invoiceArchive.syncDone')}</p>}
      </div>}
    </section>}
    {showDashboard && <div id="invoice-financial-overview">{stats && <ArchiveDashboard stats={stats} />}
      {statsError && <p className="notice warning">{t('invoiceArchive.statsFailed')}</p>}
      {!stats && !statsError && <p role="status" className="muted">{t('common.loading')}</p>}
    </div>}
    <section className="panel">
      <div className="status-tabs" aria-label={t('invoiceArchive.paymentStatus')}>
        {['all', 'unpaid', 'partial', 'paid', 'overdue', 'unknown'].map(value => <button key={value} data-testid={`invoice-status-${value}`} disabled={working} aria-pressed={status === value} onClick={() => statusFilter(value)}>{t(`invoiceArchive.status.${value}`)}</button>)}
      </div>
      <button type="button" className="mobile-toggle" data-testid="invoice-filter-toggle" aria-expanded={mobileFilters} aria-controls="invoice-list-filters"
        onClick={() => setMobileFilters(!mobileFilters)}>{t('workflow.filters')}{activeFilters > 0 && ' (' + activeFilters + ')'} <ChevronDown size={15}/></button>
      <form id="invoice-list-filters" data-expanded={mobileFilters} onSubmit={event => { event.preventDefault(); apply(); }} style={{ marginTop: '1rem' }}><fieldset disabled={working}>
        <div className="fields">
          <label>{t('invoiceArchive.invoice_number')}<input data-testid="invoice-search" value={filters.f_invoice_number} onChange={event => update('f_invoice_number', event.target.value)} /></label>
          {applied.direction === 'purchase' ? <label>{t('invoiceArchive.supplier')}<select data-testid="invoice-supplier-filter" value={filters.supplier_code}
            onChange={event => apply({ ...filters, supplier_code: event.target.value, f_supplier: '' })}>
            <option value="">{t('invoiceArchive.allSuppliers')}</option>
            {filters.supplier_code && !suppliers.some(row => row.code === filters.supplier_code) && <option value={filters.supplier_code}>{filters.supplier_code}</option>}
            {suppliers.map(row => <option key={row.code} value={row.code}>{row.name}</option>)}
          </select></label> : <label>{t('invoiceArchive.source')}<input data-testid="invoice-source-filter" value={filters.f_supplier} onChange={event => update('f_supplier', event.target.value)} /></label>}
          <label>{t('invoiceArchive.date_from')}<input type="date" data-testid="invoice-date-from" value={filters.date_from} onChange={event => update('date_from', event.target.value)} /></label>
          <label>{t('invoiceArchive.date_to')}<input type="date" value={filters.date_to} onChange={event => update('date_to', event.target.value)} /></label>
        </div>
        <details style={{ marginTop: '.8rem' }}><summary>{t('invoiceArchive.moreFilters')}</summary><div className="fields">
          {(['due_from', 'due_to', 'f_amount_min', 'f_amount_max', 'f_currency'] as const).map(key => <label key={key}>{t(`invoiceArchive.${key}`)}<input type={key.startsWith('due') ? 'date' : 'text'} inputMode={key.startsWith('f_amount') ? 'decimal' : undefined} value={filters[key]} onChange={event => update(key, event.target.value)} /></label>)}
          {applied.direction === 'purchase' && <label>{t('invoiceArchive.supplierSearch')}<input value={filters.f_supplier} onChange={event => update('f_supplier', event.target.value)} /></label>}
          {applied.direction === 'purchase' && <label>{t('invoiceArchive.receiving')}<select value={filters.receiving_status} onChange={event => update('receiving_status', event.target.value)}>{['', 'not_started', 'in_progress', 'completed', 'processed_without_stock'].map(value => <option key={value} value={value}>{t(value ? `invoiceArchive.receivingStatus.${value}` : 'invoiceArchive.status.all')}</option>)}</select></label>}
          <label className="check"><input type="checkbox" data-testid="invoice-include-archived" checked={filters.include_archived === 'true'} onChange={event => update('include_archived', event.target.checked ? 'true' : '')} />{t('invoiceArchive.processing.includeArchived')}</label>

        </div></details>
        <div className="actions filter-actions"><button type="submit" data-testid="invoice-apply-filters">{t('invoiceArchive.applyFilters')}</button><button type="button" className="quiet" onClick={() => apply({ ...invoiceArchiveDefaults, direction: applied.direction })}>{t('invoiceArchive.clearFilters')}</button></div>
      </fieldset></form>
    </section>
    {showCalendar && applied.direction === 'purchase' && <div id="invoice-due-planning"><InvoiceDueCalendar filters={applied} refresh={refresh} /></div>}
    <section className="panel">
      <header><div><h2>{t('invoiceArchive.archive')}</h2><p className="muted small">{t('invoiceArchive.documentsCount', { count: data?.total || 0 })}</p></div><div className="actions">
        <span className="muted small">{t('invoiceArchive.selectedCount', { count: selected.size })}</span><button title={t('invoiceArchive.exportHelp')} data-testid="invoice-batch-download" disabled={working || loading || !selected.size} onClick={() => download([...selected])}><Download size={15} />{t('invoiceArchive.accountantExport')}</button>
      </div></header>
      {applied.direction === 'purchase' && <InvoiceBatchPayments key={access} selected={[...selected]} disabled={working || loading}
        onApplied={() => setRefresh(value => value + 1)} />}

      {applied.direction === 'purchase' && <InvoiceDocuments key={access + ':' + applied.supplier_code}
        state={documents} suppliers={suppliers} supplier={applied.supplier_code} />}
      <div className="table-scroll"><table data-testid="invoice-table"><thead><tr>
        <th><input aria-label={t('invoiceArchive.selectPage')} data-testid="invoice-select-page" type="checkbox" disabled={working || loading || !rows.length} checked={rows.length > 0 && rows.every(row => selected.has(row.id))} onChange={event => setSelected(event.target.checked ? new Set(rows.map(row => row.id)) : new Set())} /></th>
        {sortHeader('invoice_number', 'invoice_number')}{sortHeader(applied.direction === 'purchase' ? 'supplier' : 'source', 'supplier_name')}
        {sortHeader('invoice_date', 'invoice_date')}{sortHeader('due_date', 'due_date')}
        {sortHeader('total_amount', 'total_amount', true)}{sortHeader('outstanding', 'outstanding_amount', true)}{sortHeader('paymentStatus', 'payment_status')}
        {applied.direction === 'purchase' && sortHeader('receiving', 'receiving_status')}{sortHeader('file', 'original_filename')}
      </tr></thead><tbody>
        {loading && !data ? <tr><td colSpan={10} className="empty" role="status">{t('common.loading')}</td></tr> : !rows.length ? <tr><td colSpan={10} className="empty"><FileText size={22} style={{ display: 'inline', marginRight: '.5rem' }} />{t('invoiceArchive.empty')}</td></tr> : rows.map(invoice => <tr key={invoice.id} data-testid={`invoice-row-${invoice.id}`}>
          <td><input type="checkbox" disabled={working} aria-label={t('invoiceArchive.selectInvoice', { number: invoiceTitle(invoice) })} checked={selected.has(invoice.id)} onChange={event => setSelected(old => { const next = new Set(old); event.target.checked ? next.add(invoice.id) : next.delete(invoice.id); return next; })} /></td>
          <td className="invoice-reference"><Link title={invoice.original_filename || undefined} to={`/invoices/${invoice.id}`}>{invoiceTitle(invoice)}</Link>{invoice.document_type && invoice.document_type !== 'invoice' && <span className={invoice.document_type === 'credit_note' ? 'badge credit-note' : 'badge'}>{t(`invoiceArchive.documentType.${invoice.document_type}`, { defaultValue: invoice.document_type })}</span>}{invoice.archived_at && <span className="badge">{t('invoiceArchive.processing.archived')}</span>}</td>
          <td className="invoice-party">{invoice.supplier_name || invoice.shop_name || invoice.shop_code || '—'}{invoice.customer_name && <span className="secondary">{invoice.customer_name}</span>}</td>
          <td className="invoice-date">{invoiceDate(invoice.invoice_date, i18n.language)}</td><td className="invoice-date">{invoiceDate(invoice.due_date, i18n.language)}</td>
          <td className="amount">{invoiceMoney(invoice.finance ? invoice.finance.gross_amount : invoice.total_with_vat ?? invoice.total_amount, invoice.currency, i18n.language)}</td>
          <td className="amount">{invoice.finance?.estimated
            ? <>{invoiceMoney(invoice.finance.planned_outstanding_amount, invoice.currency, i18n.language)}<span className="secondary">{t('invoiceArchive.estimatedBalance')}</span></>
            : invoiceMoney(invoice.finance?.outstanding_amount, invoice.currency, i18n.language)}</td>
          <td><button className="row-action" aria-haspopup="dialog" data-testid={`invoice-payment-action-${invoice.id}`} onClick={() => setQuick({id: invoice.id, mode: 'payment'})}><InvoicePaymentBadge invoice={invoice} /></button><B2BBalance compact value={documents.overview?.payments?.[invoice.id]} /></td>{applied.direction === 'purchase' && <td><button className="row-action receiving-action" aria-haspopup="dialog" data-testid={`invoice-receiving-action-${invoice.id}`} onClick={() => setQuick({id: invoice.id, mode: 'receiving'})}><span className="badge">{t(`invoiceArchive.receivingStatus.${invoice.processing_status === 'processed_without_stock' ? 'processed_without_stock' : invoice.receiving_status}`, { defaultValue: invoice.receiving_status })}</span></button></td>}
          <td>{invoice.direction === 'purchase' && <span className={`badge ${invoiceEvidence(invoice) === 'headerOnly' ? 'header-only' : ''}`}>{t(`invoiceArchive.completeness.${invoiceEvidence(invoice)}`)}</span>}
          <button className="quiet file-download" disabled={working || (!invoice.original_filename && !invoice.invoice_pdf)} data-testid={`invoice-download-${invoice.id}`} aria-label={t('invoiceArchive.downloadInvoice', { number: invoiceTitle(invoice) })} onClick={() => download(invoice)}><Download size={15} /></button></td>
        </tr>)}
      </tbody></table></div>
      <footer><span className="muted small">{t('invoiceArchive.pagination', { page, pages: Math.max(1, data?.total_pages || 1) })}</span><div className="actions"><button data-testid="invoice-prev" aria-label={t('invoiceArchive.previousPage')} disabled={loading || working || page <= 1} onClick={() => apply(applied, page - 1)}><ChevronLeft size={17} /></button><button data-testid="invoice-next" aria-label={t('invoiceArchive.nextPage')} disabled={loading || working || page >= (data?.total_pages || 1)} onClick={() => apply(applied, page + 1)}><ChevronRight size={17} /></button></div></footer>
    </section>
  </div>;
}
export default InvoicesPage;
