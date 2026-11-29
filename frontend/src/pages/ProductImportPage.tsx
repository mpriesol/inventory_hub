import { isImportAvailabilityError } from '../api/catalog';
import { aiErrorText } from '../utils/aiErrors';
import React, { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { ArrowLeft, Columns, Save, ExternalLink, RefreshCw, Upload } from 'lucide-react';
import { accessRevision, hubUnlocked, subscribeAccess } from '../api/access';
import { applyProductImportAi, createProductImport, editProductImport, ImportField, ImportValue, listProductImports, prepareProductImportAi, previewProductImport, ProductImportDraft, ProductImportRow, ProductImportSelection, ProductImportSummary, publishProductImport, readProductImport, refreshProductImportCategories, retryProductImportSource, saveProductImport, skipProductImportSource, startProductImportAi } from '../api/productImport';
import { AiCategory, AiRules, aiRequest, aiContentStatusKey } from '../api/aiContent';
import { SkuIdentityInput } from '../api/skuPolicy';
import { catalogImageUrl } from '../api/catalog';
import { Button } from '../components/ui/Button.new';
import { ProductThumb } from '../components/product/ProductDisplay';
import { ImportCellEditor } from '../components/product/ImportCellEditor';
import { ImportProductPreview } from '../components/product/ImportProductPreview';
import { ImportIdentityReviewPanel } from '../components/product/ImportIdentityReviewPanel';
import { ImportSkuIdentityDialog } from '../components/product/ImportSkuIdentityDialog';
import { useUnsavedNavigationGuard } from '../hooks/useUnsavedNavigationGuard';
import { categoryPath, effectiveImportValues, FAMILY_IMPORT_FIELDS, IMPORT_COLUMNS, ImportChanges, ImportColumn, ImportView, importValueText, parseImportValue, pasteImportValues, pendingManufacturerSku, stageImportValue } from './productImportGrid';
import './ProductImportPage.css';

const PROCESSING_AI = new Set(['queued', 'generating', 'preparing_import', 'import_queued', 'importing']);
const APPLY_AI = new Set(['review', 'ready', 'approved']);
const AI_DELIVERY = new Set(['import_queued', 'importing', 'import_failed', 'import_blocked']);
const VIEWS: ImportView[] = ['basic', 'prices', 'content', 'categories', 'parameters', 'all'];
const DEFAULT_VISIBLE: ImportField[] = ['name', 'brand', 'eans', 'category_code', 'sale_gross', 'availability'];
const PREFERENCES = 'product-import-columns-v1';
const sourcePending = (draft: ProductImportDraft | null) => !!draft && (['source_pending', 'source_running', 'source_failed'].includes(draft.status) || !!draft.source_lookup && !['completed', 'skipped'].includes(draft.source_lookup.state));
const linkOnly = (row: ProductImportRow) => row.identity_decision?.action === 'link';
const aiApplied = ({ ai_job: job }: ProductImportRow) => !!job && (job.status === 'completed'
  ? job.staging?.ai_applied !== false : AI_DELIVERY.has(job.status) && job.staging?.ai_applied === true);
interface ColumnSettings { visible: ImportField[]; widths: Record<string, number> }
function loadSettings(): ColumnSettings {
  try { const saved = JSON.parse(localStorage.getItem(PREFERENCES) || 'null'); if (Array.isArray(saved?.visible)) return { visible: saved.visible.filter((key: ImportField) => IMPORT_COLUMNS.some(column => column.key === key)), widths: saved.widths || {} }; } catch { /* Browser preferences are optional. */ }
  return { visible: DEFAULT_VISIBLE, widths: {} };
}

export function ProductImportPage() {
  const { t, i18n } = useTranslation();
  const c = (key: string, values: Record<string, unknown> = {}) => t(`productImport.${key}`, values);
  const location = useLocation(), navigate = useNavigate();
  const [query, setQuery] = useSearchParams();
  const selection = (location.state as { selection?: ProductImportSelection } | null)?.selection;
  const draftId = query.get('draft');
  useSyncExternalStore(subscribeAccess, accessRevision);
  const unlocked = hubUnlocked();
  const [draft, setDraft] = useState<ProductImportDraft | null>(null);
  const draftRef = useRef(draft); draftRef.current = draft;
  const [recent, setRecent] = useState<ProductImportSummary[]>([]);
  const [recentQuery, setRecentQuery] = useState('');
  const [recentTab, setRecentTab] = useState('active');
  const [bulkScope, setBulkScope] = useState('visible');
  const [changes, setChanges] = useState<ImportChanges>({});
  const changesRef = useRef(changes); changesRef.current = changes;
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState('');
  const busyRef = useRef(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [sourceActionUncertain, setSourceActionUncertain] = useState(false);
  const [view, setView] = useState<ImportView>('basic');
  const [settings, setSettings] = useState(loadSettings);
  const [showColumns, setShowColumns] = useState(false);
  const [bulkField, setBulkField] = useState<ImportField>('category_code');
  const [bulkValue, setBulkValue] = useState('');
  const [profiles, setProfiles] = useState<AiCategory[]>([]);
  const [profilesError, setProfilesError] = useState('');
  const [editor, setEditor] = useState<{ row: ProductImportRow; column: ImportColumn } | null>(null);
  const [modalDirty, setModalDirty] = useState(false);
  const [previewRow, setPreviewRow] = useState<ProductImportRow | null>(null);
  const [skuRow, setSkuRow] = useState<ProductImportRow | null>(null);
  const [identityReviewOpen, setIdentityReviewOpen] = useState(false);
  const [editing, setEditing] = useState<{ id: number; key: ImportField; text: string } | null>(null);
  const editingRef = useRef(false); editingRef.current = !!editing || !!editor || !!skuRow;
  const [active, setActive] = useState<{ id: number; key: ImportField } | null>(null);
  const [page, setPage] = useState(1);
  const [filter, setFilter] = useState('');
  const cells = useRef(new Map<string, HTMLTableCellElement>());
  const input = useRef<HTMLInputElement>(null);
  const createId = useRef(crypto.randomUUID());
  const creating = useRef<Promise<ProductImportDraft> | null>(null);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [originDestination, setOriginDestination] = useState<string | null>(null);
  const generation = useRef(0);
  const dirty = Object.keys(changes).length;
  useUnsavedNavigationGuard(!!dirty || !!editing || modalDirty, c('discardChanges'));
  useEffect(() => { if (originDestination && !dirty && !editing && !modalDirty && !busy) navigate(originDestination); }, [originDestination, dirty, editing, modalDirty, busy, navigate]);
  const errorText = (value: string) => {
    const [shop, issue] = value.split(':');
    if (issue && isImportAvailabilityError(issue)) return `${shopName(shop)} · ${t(`catalog.codes.${issue}`)}`;
    return value.startsWith('sku_') ? t(`skuPolicy.errors.${value}`, { defaultValue: t('skuPolicy.errors.identity_conflict') }) : value.startsWith('ai_') ? aiErrorText(t, value) : t(`productImport.errors.${value}`, { defaultValue: t(`supplierLinks.errors.${value}`, { defaultValue: t(`catalog.codes.${value}`, { defaultValue: t(`ai.errors.${value}`, { defaultValue: value }) }) }) });
  };
  const rows = draft?.rows || [];
  const profileChanged = (row: ProductImportRow) => (effectiveImportValues(row, changes).ai_category_profile || 'auto') !== (row.values.ai_category_profile || 'auto');
  const needsPreparation = (row: ProductImportRow) => !linkOnly(row) && (profileChanged(row) || row.ai_job?.staging?.profile_matches === false || (row.ai_job?.status === 'completed' && row.ai_job.staging?.ai_applied === false));
  const filteredRows = rows.filter(row => { const values = effectiveImportValues(row, changes); return `${values.code} ${values.supplier_code} ${values.name} ${values.eans.join(' ')} ${row.source_category || ''}`.toLocaleLowerCase().includes(filter.toLocaleLowerCase()); });
  const shownRows = filteredRows.slice((page - 1) * 50, page * 50);
  const visibleSelected = shownRows.filter(row => selected.has(row.id));
  const bulkIds = new Set((bulkScope === 'visible' ? visibleSelected : rows.filter(row => selected.has(row.id))).map(row => row.id));
  const recentRows = recent.filter(item => recentTab === 'all' || (recentTab === 'completed' ? item.publication_state === 'completed' : recentTab === 'attention' ? item.needs_attention || ['failed', 'partial', 'unknown'].includes(item.publication_state || '') || item.status === 'source_failed' : item.publication_state !== 'completed'));
  const columns = IMPORT_COLUMNS.filter(column => view === 'all' || (view === 'basic' ? settings.visible.includes(column.key) : column.key === 'name' || column.view === view));
  const jobs = [...new Map(rows.filter(row => row.ai_job && !linkOnly(row)).map(row => [row.ai_job!.id, row.ai_job!])).values()];
  const actionableJobs = jobs.filter(job => rows.some(row => !linkOnly(row) && row.ai_job?.id === job.id && effectiveImportValues(row, changes).ai_enabled && !needsPreparation(row)));
  const aiBusy = jobs.some(job => PROCESSING_AI.has(job.status));
  const sourceLocked = sourcePending(draft);
  const sourceBusy = draft?.source_lookup ? ['queued', 'running'].includes(draft.source_lookup.state) : ['source_pending', 'source_running'].includes(draft?.status || '');
  const publicationBusy = ['queued', 'running'].includes(draft?.publication_result?.status || '') || jobs.some(job => ['import_queued', 'importing'].includes(job.status));
  const publicationDone = draft?.publication_result?.status === 'completed' && draft.publication_result.items.length > 0 && draft.publication_result.items.every(item => ['created', 'exists'].includes(item.status));
  const deliveryState = draft?.publication_state || (publicationDone ? 'completed' : draft?.publication_result?.status);
  const aiPending = rows.some(row => !linkOnly(row) && effectiveImportValues(row, changes).ai_enabled && (!aiApplied(row) || needsPreparation(row)));
  const previewExpired = !!draft?.publication && Date.now() >= Date.parse(draft.publication.expires_at);
  const renewPreview = draft?.publication_preview_retryable === true || !!draft?.publication && !draft.publication_result && (previewExpired || error === 'preview_expired' || isImportAvailabilityError(error));
  const locked = !!busy || sourceLocked || publicationBusy || !!draft?.publication_result;
  const targetsFor = (row: ProductImportRow) => linkOnly(row) ? [] : effectiveImportValues(row, changes).target_shops ?? [draft?.shop || 'biketrek'];
  const shopName = (code: string) => code === 'biketrek' ? 'BIKETREK' : code === 'xtrek' ? 'xTrek' : code;
  const targetShops = ['biketrek', 'xtrek'];
  const chosenShops = targetShops.filter(shop => rows.some(row => targetsFor(row).includes(shop)));
  const chosenShopNames = chosenShops.map(shopName).join(' + ');
  const needsAiPreparation = rows.some(row => !linkOnly(row) && effectiveImportValues(row, changes).ai_enabled && (!row.ai_job || needsPreparation(row) || ['failed', 'rejected', 'cancelled'].includes(row.ai_job.status)));
  const canApplyAi = actionableJobs.some(job => APPLY_AI.has(job.status) && !job.checks?.errors?.length);
  const estimates = actionableJobs.filter(job => job.status === 'estimate');
  const estimate = estimates.reduce((sum, job) => sum + Number(job.estimate_usd || 0), 0);
  const primaryDisabled = locked || aiBusy || !!editing || !!editor || (aiPending && !needsAiPreparation && !estimates.length && !canApplyAi) ||
    (!!draft?.identity_review_required && !needsAiPreparation && !estimates.length && !canApplyAi);
  const primaryLabel = estimates.length && !needsAiPreparation ? c('startAI', { amount: estimate.toFixed(3) }) : canApplyAi && !needsAiPreparation ? c('acceptAndContinue') : needsAiPreparation ? c('processByRules') : chosenShops.length ? c('prepareImport') : c('prepareHub');
  const actual = jobs.reduce((sum, job) => sum + Number(job.actual_usd || 0), 0);
  const width = (column: ImportColumn) => Math.max(100, Math.min(600, Number(settings.widths[column.key]) || column.width || 150));
  const cellEditable = (row: ProductImportRow, column: ImportColumn) => !locked && !((row.hub_product_id || row.expected_hub_product_id) && ['code', 'supplier_code', 'eans'].includes(column.key));
  function replaceChanges(value: ImportChanges) { changesRef.current = value; setChanges(value); }
  function accept(value: ProductImportDraft) { draftRef.current = value; setDraft(value); setSourceActionUncertain(false); }
  function stage(row: ProductImportRow, field: ImportField, value: ImportValue) {
    if (locked) return;
    generation.current++; replaceChanges(stageImportValue(rows, changesRef.current, row, field, value)); setNotice('');
  }
  useEffect(() => {
    if (!unlocked) return;
    let stopped = false;
    aiRequest<AiRules>('/rules').then(value => { if (!stopped) { setProfiles(value.book.categories); setProfilesError(''); } }).catch(error => { if (!stopped) setProfilesError(error.code || error.message); });
    return () => { stopped = true; };
  }, [unlocked, loadAttempt]);
  useEffect(() => { try { localStorage.setItem(PREFERENCES, JSON.stringify(settings)); } catch { /* No product data is stored in browser preferences. */ } }, [settings]);
  useEffect(() => {
    if (!unlocked) return;
    let stopped = false;
    if (draftId && draftRef.current?.id === draftId) return;
    if (!draftId && !selection) {
      setDraft(null); draftRef.current = null; replaceChanges({}); setSelected(new Set()); setBusy('');
      const timer = window.setTimeout(() => listProductImports(undefined, recentQuery).then(value => { if (!stopped) setRecent(value.items); }).catch(value => { if (!stopped) setError(value.code || value.message); }), recentQuery ? 250 : 0);
      return () => { stopped = true; window.clearTimeout(timer); };
    }
    busyRef.current = true; setBusy('loading'); setError('');
    if (!draftId && !creating.current) creating.current = createProductImport(selection!, createId.current);
    const request = draftId ? readProductImport(draftId) : creating.current!;
    request.then(value => {
      if (stopped) return;
      accept(value); replaceChanges({}); setSelected(new Set(value.rows.map(row => row.id)));
      if (!draftId) setQuery({ draft: value.id }, { replace: true });
    }).catch(value => { if (!stopped) { setError(value.code || value.message); creating.current = null; } }).finally(() => { if (!stopped) { busyRef.current = false; setBusy(''); } });
    return () => { stopped = true; };
  }, [unlocked, draftId, selection, loadAttempt, recentQuery]);
  useEffect(() => {
    if (!unlocked || !draft || (!aiBusy && !publicationBusy && !sourceBusy)) return;
    const controller = new AbortController();
    const poll = async () => {
      if (busyRef.current || editingRef.current || Object.keys(changesRef.current).length) return;
      const started = generation.current;
      try { const value = await readProductImport(draft.id, controller.signal); if (!controller.signal.aborted && started === generation.current && !busyRef.current && !editingRef.current && !Object.keys(changesRef.current).length && draftRef.current?.id === value.id) accept(value); }
      catch (error: any) { if (error.name !== 'AbortError') setError(error.code || error.message); }
    };
    const timer = window.setInterval(poll, 3500);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [unlocked, draft?.id, aiBusy, publicationBusy, sourceBusy]);
  useEffect(() => { if (editing) { input.current?.focus(); input.current?.select(); } }, [editing?.id, editing?.key]);
  useEffect(() => { setPage(1); }, [filter]);
  async function saveEdits(value: ProductImportDraft, edits = changesRef.current) {
    if (!Object.keys(edits).length) return value;
    const saved = await editProductImport(value, Object.entries(edits).map(([id, values]) => ({ id: Number(id), values })));
    replaceChanges({});
    return saved;
  }
  async function run(name: string, action: (value: ProductImportDraft) => Promise<ProductImportDraft>, persist = true): Promise<boolean> {
    if (busyRef.current || !draftRef.current || (sourcePending(draftRef.current) && !['refreshed', 'sourceRetried', 'sourceSkipped'].includes(name))) return false;
    if (name === 'sourceRetried' && (!draftRef.current.source_lookup?.retryable || sourceActionUncertain)) return false;
    if (name === 'sourceSkipped' && (!draftRef.current.source_lookup?.skippable || sourceActionUncertain)) return false;
    if (name === 'previewRenewed' && !renewPreview) return false;
    busyRef.current = true; generation.current++; setBusy(name); setError(''); setNotice('');
    try {
      let value = draftRef.current;
      if (persist && Object.keys(changesRef.current).length) { value = await saveEdits(value); accept(value); }
      value = await action(value); accept(value); setNotice(name); return true;
    } catch (error: any) { if (['sourceRetried', 'sourceSkipped'].includes(name)) setSourceActionUncertain(true); setError(error.code || error.message); return false; }
    finally { busyRef.current = false; setBusy(''); }
  }
  async function continueImport() {
    await run('continued', async value => {
      if (needsAiPreparation) return prepareProductImportAi(value);
      if (estimates.length) return startProductImportAi(value);
      if (canApplyAi) {
        value = await applyProductImportAi(value);
        accept(value);
        if (value.rows.some(row => !linkOnly(row) && row.values.ai_enabled && !aiApplied(row))) return value;
      }
      if (value.status !== 'saved') { value = await saveProductImport(value); accept(value); }
      if (value.rows.some(row => !linkOnly(row) && (row.values.target_shops ?? [value.shop]).length)) return previewProductImport(value);
      return value;
    });
  }
  async function saveSku(row: ProductImportRow, identity: SkuIdentityInput | null) {
    let edits = stageImportValue(rows, changesRef.current, row, 'sku_identity', identity);
    if (identity && identity.brand !== effectiveImportValues(row, changesRef.current).brand) {
      edits = stageImportValue(rows, edits, row, 'brand', identity.brand);
    }
    if (identity?.code_kind === 'manufacturer' && row.values.item_type !== 'service' && !row.hub_product_id && !row.expected_hub_product_id) {
      edits = stageImportValue(rows, edits, row, 'manufacturer_code', identity.source_code);
    }
    if (await run('skuSaved', value => saveEdits(value, edits), false)) setSkuRow(null);
  }
  async function reviewExisting() {
    if (!dirty || await run('draftSaved', async value => value)) setIdentityReviewOpen(true);
  }
  async function reload() {
    if (dirty && !window.confirm(c('discardChanges'))) return;
    await run('refreshed', async value => {
      const loaded = await readProductImport(value.id);
      replaceChanges({}); setEditing(null); return loaded;
    }, false);
  }
  function focus(id: number, key: ImportField) { setActive({ id, key }); window.setTimeout(() => cells.current.get(`${id}:${key}`)?.focus(), 0); }
  function move(row: ProductImportRow, column: ImportColumn, dr: number, dc: number) {
    let r = shownRows.findIndex(item => item.id === row.id) + dr, col = columns.findIndex(item => item.key === column.key) + dc;
    if (col >= columns.length) { col = 0; r++; } if (col < 0) { col = columns.length - 1; r--; }
    if (shownRows[r] && columns[col]) focus(shownRows[r].id, columns[col].key);
  }
  function startEdit(row: ProductImportRow, column: ImportColumn, initial?: string) {
    if (!cellEditable(row, column)) return;
    generation.current++;
    if (['long', 'list', 'pairs', 'metadata', 'category'].includes(column.type)) { setEditor({ row, column }); return; }
    setEditing({ id: row.id, key: column.key, text: initial ?? importValueText(effectiveImportValues(row, changesRef.current)[column.key]) });
  }
  function finish(row: ProductImportRow, column: ImportColumn): boolean {
    if (!editing) return true;
    try { stage(row, column.key, parseImportValue(column, editing.text)); setEditing(null); setError(''); return true; }
    catch (error) { setError((error as Error).message); return false; }
  }
  function key(event: React.KeyboardEvent, row: ProductImportRow, column: ImportColumn) {
    if (event.target !== event.currentTarget || editing || locked) return;
    if (event.key === 'Enter' || event.key === 'F2') { event.preventDefault(); startEdit(row, column); }
    else if (event.key === 'Tab') { event.preventDefault(); move(row, column, 0, event.shiftKey ? -1 : 1); }
    else if (event.key.startsWith('Arrow')) { event.preventDefault(); move(row, column, event.key === 'ArrowUp' ? -1 : event.key === 'ArrowDown' ? 1 : 0, event.key === 'ArrowLeft' ? -1 : event.key === 'ArrowRight' ? 1 : 0); }
    else if (event.key.length === 1 && !event.ctrlKey && !event.metaKey && !event.altKey) { event.preventDefault(); startEdit(row, column, event.key); }
  }
  function paste(event: React.ClipboardEvent, row: ProductImportRow, column: ImportColumn) {
    if (locked || editing) return;
    event.preventDefault();
    try {
      const next = pasteImportValues(shownRows, changesRef.current, columns, row.id, column.key, event.clipboardData.getData('text/plain'), cellEditable, rows);
      generation.current++; replaceChanges(next); setError(''); focus(row.id, column.key);
    } catch (error) { setError((error as Error).message); }
  }
  function bulk() {
    const column: ImportColumn | undefined = bulkField === 'ai_category_profile' ? { key: 'ai_category_profile', type: 'text', view: 'categories' } : IMPORT_COLUMNS.find(item => item.key === bulkField); if (!column || locked || (bulkField === 'ai_category_profile' && aiBusy)) return;
    try {
      if (rows.some(row => bulkIds.has(row.id) && !cellEditable(row, column))) throw new Error('import_identity_saved');
      const value = bulkField === 'ai_category_profile' ? bulkValue || 'auto' : parseImportValue(column, bulkValue); let next = changesRef.current;
      for (const row of rows.filter(item => bulkIds.has(item.id))) next = stageImportValue(rows, next, row, column.key, value);
      generation.current++; replaceChanges(next); setError('');
    } catch (error) { setError((error as Error).message); }
  }
  function toggleAI(enabled: boolean) { if (locked) return; let next = changesRef.current; for (const row of rows.filter(item => bulkIds.has(item.id) && !linkOnly(item))) next = stageImportValue(rows, next, row, 'ai_enabled', enabled); generation.current++; replaceChanges(next); }
  async function goBack() {
    const origin = draft?.receiving_origin;
    if (!origin) { navigate(draft ? `/suppliers/${encodeURIComponent(draft.supplier)}/catalog` : '/suppliers'); return; }
    if (busyRef.current || editingRef.current) return;
    if (Object.keys(changesRef.current).length) {
      await run('draftSaved', async value => value);
      if (Object.keys(changesRef.current).length) return;
    }
    // Navigate after the saved state renders, so the unsaved-change guard sees
    // the persisted values and does not ask to discard them.
    if (origin.kind === 'invoice') {
      setOriginDestination(`/invoices/${origin.invoice_id}`);
      return;
    }
    const receivingBatch = query.get('receiving_batch');
    setOriginDestination(receivingBatch && /^[0-9a-f-]{36}$/i.test(receivingBatch)
      ? `/receiving?batch=${encodeURIComponent(receivingBatch)}`
      : `/receiving/${encodeURIComponent(origin.invoice_no)}?${new URLSearchParams({ supplier: origin.supplier, session: String(origin.session_id) })}`);
  }
  const backLabel = draft?.receiving_origin?.kind === 'invoice'
    ? t('invoiceArchive.backToInvoice', { invoice: draft.receiving_origin.invoice_no })
    : draft?.receiving_origin
      ? (query.get('receiving_batch') ? t('receiving.mixed.backToBatch') : c('backToReceiving', { invoice: draft.receiving_origin.invoice_no }))
      : c('back');
  const categories = draft?.categories || [];
  const leafCategories = categories.filter(category => category.assignable !== false);
  const previewItems = draft?.publication?.items || [];
  const readyItems = previewItems.filter(item => item.status === 'ready');
  const onlyExisting = previewItems.length > 0 && previewItems.every(item => item.status === 'exists');
  const previewPublishable = previewItems.length > 0 && previewItems.every(item => ['ready', 'exists'].includes(item.status));
  return <div className="product-import">
    {previewRow && <ImportProductPreview row={previewRow} onClose={() => setPreviewRow(null)} />}
    <header className="import-heading"><div><button className="import-back" data-testid="import-back" disabled={!!busy || (!!draft?.receiving_origin && (!!editing || !!editor))} onClick={goBack}><ArrowLeft size={16} />{backLabel}</button><h1>{c('title')}</h1>{draft && <Link to="/product-import">{c('recent')}</Link>}<p className="import-muted">{c('subtitle')}</p></div>{draft && <div className="import-batch-meta"><strong>{draft.supplier} · {chosenShopNames || c('hubOnly')}</strong><small>{c('batch', { id: draft.id.slice(0, 8) })} · {c('revision', { count: draft.revision })}</small><span className={`import-status ${draft.status === 'saved' && !dirty ? 'is-saved' : ''}`}>{deliveryState ? c(`delivery.${deliveryState}`) : c(dirty ? 'unsaved' : draft.status === 'saved' ? 'savedHub' : 'draft')}</span></div>}</header>
    {!unlocked ? <div className="import-panel"><p>{c('loginRequired')}</p><Link to="/login">{t('accounts.login')}</Link></div> : <>
      {error && !skuRow && <div className="import-error import-panel" role="alert">{errorText(error)}{draft ? <Button variant="secondary" size="sm" disabled={!!busy} onClick={reload}>{c('reload')}</Button> : <Button variant="secondary" size="sm" disabled={!!busy} onClick={() => setLoadAttempt(value => value + 1)}>{c('retry')}</Button>}{error.startsWith('sloger_credentials_') && <Link to="/suppliers?edit=sloger">{t('slogerProbe.settingsLink')}</Link>}</div>}
      {notice && !['continued', 'sourceRetried', 'sourceSkipped'].includes(notice) && !(notice === 'published' && !publicationBusy) && <div className="import-notice" role="status">{c(`notices.${notice}`)}</div>}
      {busy === 'loading' && <p role="status">{t('common.loading')}</p>}
      {!draft && !busy && <section className="import-panel" aria-labelledby="import-recent-heading">
        <h2 id="import-recent-heading">{c('recent')}</h2><p>{c('recentHelp')}</p>
        <div className="import-recent-controls">
          <input aria-label={c('recentSearch')} placeholder={c('recentSearch')} value={recentQuery} maxLength={200} onChange={event => setRecentQuery(event.target.value)} />
          <div className="import-views import-recent-filters" role="group" aria-label={c('recentFilters')}>{['active', 'attention', 'completed', 'all'].map(tab => <button key={tab} aria-pressed={recentTab === tab} onClick={() => setRecentTab(tab)}>{c(`recentTabs.${tab}`)}</button>)}</div>
        </div>
        {!recentRows.length ? <p role="status">{c('empty')}</p> : <>
          <p id="import-recent-scroll-help" className="import-recent-scroll-help">{c('recentScrollHelp')}</p>
          <div className="import-recent-scroll" role="region" aria-label={c('recent')} aria-describedby="import-recent-scroll-help" tabIndex={0}>
            <table className="import-recent" aria-label={c('recent')}>
              <colgroup>{['name', 'codes', 'source', 'status', 'count', 'updated'].map(column => <col key={column} className={`import-recent-col-${column}`} />)}</colgroup>
              <thead><tr>{['name', 'codes', 'source', 'status', 'count', 'updated'].map(column => <th key={column} scope="col" className={`import-recent-${column}`}>{c(`recentColumns.${column}`)}</th>)}</tr></thead>
              <tbody>{recentRows.map(item => {
                const title = item.title || item.codes?.join(', ') || c('title');
                const attention = item.needs_attention || ['failed', 'partial', 'unknown'].includes(item.publication_state || '') || item.status === 'source_failed';
                const status = item.publication_state ? c(`delivery.${item.publication_state}`) : c(item.status === 'saved' ? 'savedHub' : 'draft');
                const updated = new Date(item.updated_at);
                return <tr key={item.id}>
                  <th scope="row"><Link className="import-recent-link" to={`?draft=${encodeURIComponent(item.id)}`} title={title}>{title}</Link></th>
                  <td className="import-recent-codes">{item.codes?.length ? item.codes.map((code, index) => <code key={`${code}:${index}`}>{code}</code>) : <span className="import-muted">—</span>}</td>
                  <td className="import-recent-source"><span>{item.supplier}</span><small>{shopName(item.shop)}</small></td>
                  <td><span className={`import-status${attention ? ' is-attention' : item.status === 'saved' || item.publication_state === 'completed' ? ' is-saved' : ''}`}>{status}</span></td>
                  <td className="import-recent-count">{item.rows_count.toLocaleString(i18n.language)}</td>
                  <td className="import-recent-updated"><time dateTime={item.updated_at}><span>{updated.toLocaleDateString(i18n.language)}</span><small>{updated.toLocaleTimeString(i18n.language, { hour: '2-digit', minute: '2-digit' })}</small></time></td>
                </tr>;
              })}</tbody>
            </table>
          </div>
        </>}
      </section>}
      {draft && <>
        {draft.receiving_origin?.kind === 'receiving' && <p className="import-notice" data-testid="import-receiving-help">{c('receivingHelp')}</p>}
        {(sourceLocked || draft.source_lookup?.state === 'skipped') && <section className="import-panel" data-testid="import-source-status" role="status">
          <h2>{c(`sourceStates.${draft.source_lookup?.state || 'queued'}`)}</h2>
          <p>{c(sourceLocked ? 'sourceHelp' : 'sourceSkippedHelp')}</p>
          {draft.source_lookup && <p>{c(sourceLocked ? 'sourceProgress' : 'sourceSkippedProgress', draft.source_lookup)}</p>}
          {sourceLocked && draft.source_lookup?.error && <p className="import-error">{errorText(draft.source_lookup.error)}</p>}
          {sourceActionUncertain && <p className="import-error">{c('sourceActionUncertain')}</p>}
          {draft.source_lookup?.skippable && <p>{c('sourceSkipHelp')}</p>}
          {sourceLocked && <div className="import-actions">
            <Button data-testid="import-source-refresh" variant="secondary" disabled={!!busy} onClick={reload}>{c('refresh')}</Button>
            {draft.source_lookup?.retryable && <Button data-testid="import-source-retry" disabled={!!busy || sourceActionUncertain} onClick={() => run('sourceRetried', retryProductImportSource, false)}>{c('sourceRetry')}</Button>}
            {draft.source_lookup?.skippable && <Button data-testid="import-source-skip" variant="secondary" disabled={!!busy || sourceActionUncertain} onClick={() => run('sourceSkipped', skipProductImportSource, false)}>{c('sourceSkip')}</Button>}
            <Link to={`/suppliers?edit=${encodeURIComponent(draft.supplier)}`}>{t('slogerProbe.settingsLink')}</Link>
          </div>}
        </section>}
        {profilesError && <p className="import-error" role="alert">{c('profilesLoadError')} <Button variant="ghost" size="sm" onClick={() => setLoadAttempt(value => value + 1)}>{c('retry')}</Button></p>}
        {publicationDone && <div className="import-notice" role="status"><strong>{c('delivery.completed')}</strong><p>{c('completedHelp')}</p>{aiPending && <p>{c('completedWithoutAi')}</p>}<a href="#import-publication">{c('showResult')}</a></div>}
        <div className="import-controls"><div className="import-views" role="tablist" aria-label={c('viewsLabel')}>{VIEWS.map(item => <button role="tab" aria-selected={view === item} key={item} onClick={() => { if (!editing) setView(item); }}>{c(`views.${item}`)}</button>)}</div><div className="import-control-tools"><input aria-label={c('search')} placeholder={c('search')} value={filter} onChange={event => { setFilter(event.target.value); setPage(1); setBulkScope('visible'); }} /><Button variant="ghost" size="sm" icon={<Columns size={16} />} onClick={() => setShowColumns(!showColumns)}>{c('columns')}</Button><Button variant="ghost" size="sm" disabled={!!busy || !!editing} icon={<RefreshCw size={16} />} onClick={reload}>{c('refresh')}</Button><Button variant="ghost" size="sm" disabled={locked || aiBusy || !!editing || !!editor} onClick={() => run('categoriesRefreshed', refreshProductImportCategories)}>{c('refreshCategories')}</Button></div></div>
        {showColumns && <div className="import-column-settings import-panel"><p>{c('columnsHelp')}</p>{IMPORT_COLUMNS.map(column => <label key={column.key}><input type="checkbox" checked={settings.visible.includes(column.key)} onChange={event => setSettings(old => ({ ...old, visible: event.target.checked ? [...old.visible, column.key] : old.visible.filter(key => key !== column.key) }))} />{c(`fields.${column.key}`)}<input type="number" min={100} max={600} step={10} aria-label={c('columnWidth', { field: c(`fields.${column.key}`) })} value={width(column)} onChange={event => setSettings(old => ({ ...old, widths: { ...old.widths, [column.key]: Math.max(100, Math.min(600, Number(event.target.value))) } }))} /></label>)}</div>}
        <div className="import-bulk"><strong>{c('selectionScope', { total: selected.size, visible: visibleSelected.length, hidden: selected.size - visibleSelected.length })}</strong><select aria-label={c('bulkScope')} value={bulkScope} onChange={e => setBulkScope(e.target.value)}><option value="visible">{c('visibleSelection')}</option><option value="all">{c('wholeSelection')}</option></select><small>{c(FAMILY_IMPORT_FIELDS.has(bulkField) ? 'familyScope' : 'rowScope')}</small><select aria-label={c('bulkField')} value={bulkField} disabled={locked} onChange={event => { setBulkField(event.target.value as ImportField); setBulkValue(''); }}>{IMPORT_COLUMNS.map(column => <option key={column.key} value={column.key}>{c(`fields.${column.key}`)}</option>)}<option value="ai_category_profile">{c('fields.ai_category_profile')}</option></select>
          {bulkField === 'ai_category_profile' ? <select aria-label={c('bulkValue')} value={bulkValue || 'auto'} disabled={locked || aiBusy || !!profilesError} onChange={event => setBulkValue(event.target.value)}><option value="auto">{c('autoProfile')}</option>{profiles.map(profile => <option key={profile.id} value={profile.id}>{profile.name}</option>)}</select> : bulkField === 'category_code' ? <select aria-label={c('bulkValue')} value={bulkValue} disabled={locked} onChange={event => setBulkValue(event.target.value)}><option value="">{c('noCategory')}</option>{leafCategories.map(category => <option key={category.code} value={category.code}>{categoryPath(categories, category.code, i18n.language)}{category.active === false ? ` · ${t('ai.inactiveCategory')}` : ''}</option>)}</select> : <input aria-label={c('bulkValue')} value={bulkValue} disabled={locked} onChange={event => setBulkValue(event.target.value)} placeholder={c('value')} />}
          <Button variant="secondary" size="sm" disabled={locked || !bulkIds.size || !!editing || (bulkField === 'ai_category_profile' && (aiBusy || !!profilesError))} onClick={bulk}>{c('bulkApply')}</Button><Button variant="ghost" size="sm" disabled={locked || !bulkIds.size} onClick={() => toggleAI(true)}>{c('aiSelected')}</Button><Button variant="ghost" size="sm" disabled={locked || !bulkIds.size} onClick={() => toggleAI(false)}>{c('aiNone')}</Button>
        </div>
        <div className="import-grid-scroll"><table className="import-grid" role="grid" aria-label={c('table')}><thead><tr><th className="import-fixed import-select"><input type="checkbox" aria-label={c('selectPage')} disabled={locked} checked={!!shownRows.length && shownRows.every(row => selected.has(row.id))} onChange={event => setSelected(old => { const next = new Set(old); shownRows.forEach(row => event.target.checked ? next.add(row.id) : next.delete(row.id)); return next; })} /></th><th className="import-fixed import-code">{c('fields.code')}</th><th className="import-ai-column">AI</th>{targetShops.map(shop => <th className="import-target-column" key={shop}>{c('targetColumn', { shop: shopName(shop) })}<span title={c('familyField')} className="import-shared">◇</span></th>)}{columns.map(column => <th key={column.key} style={{ minWidth: width(column), width: width(column) }}>{c(`fields.${column.key}`)}{FAMILY_IMPORT_FIELDS.has(column.key) && <span title={c('familyField')} className="import-shared">◇</span>}</th>)}<th>{c('status')}</th></tr></thead><tbody>
          {shownRows.map((row, index) => {
            const values = effectiveImportValues(row, changes);
            const first = row.is_variant && shownRows[index - 1]?.group_key !== row.group_key;
            const readySku = row.sku_preview?.status === 'new' || row.sku_preview?.status === 'existing';
            const pendingSku = pendingManufacturerSku(row);
            const displayedCode = pendingSku ? values.supplier_code : values.code;
            const reviewPausedAi = row.ai_job?.status === 'import_blocked' && row.ai_job.error === 'import_identity_review_required' && aiApplied(row);
            return <React.Fragment key={row.id}>
            {first && <tr className="import-family"><td colSpan={columns.length + 6}><strong>{values.group_name || row.group_name || row.group_key}</strong><span>{c('familyRows', { count: rows.filter(item => item.group_key === row.group_key).length })}</span><small>{c('familyField')}</small></td></tr>}
            <tr data-row={row.id} className={Object.keys(changes[row.id] || {}).length ? 'import-row-dirty' : ''}>
              <td className="import-fixed import-select"><input type="checkbox" aria-label={c('selectRow', { code: values.code })} disabled={locked} checked={selected.has(row.id)} onChange={event => setSelected(old => { const next = new Set(old); event.target.checked ? next.add(row.id) : next.delete(row.id); return next; })} /></td>
              <td className="import-fixed import-code"><div>
                <button type="button" aria-label={c('previewRow', { code: displayedCode })} onClick={() => setPreviewRow({ ...row, values })}><ProductThumb key={values.images[0]} url={catalogImageUrl(values.images[0])} name={values.name} size={36} /></button>
                <span>
                  <button type="button" className="import-product-link" onClick={() => setPreviewRow({ ...row, values })}><code title={c('productPreview')}>{displayedCode}</code></button>
                  {pendingSku && <small>{c('fields.supplier_code')}</small>}
                  <small>{row.is_variant ? c('variant') : c('standalone')}</small>
                  {!row.hub_product_id && !row.expected_hub_product_id && !linkOnly(row) && <button type="button" className="import-product-link"
                    data-testid={`import-sku-${row.id}`} disabled={locked || !!editing || !!editor} onClick={() => { setError(''); setSkuRow({ ...row, values }); }}>
                    {t(readySku ? 'skuPolicy.reviewSku' : 'skuPolicy.setupSku')}
                  </button>}
                </span>
              </div></td>
              <td className="import-ai-column"><input type="checkbox" aria-label={c('aiRow', { code: values.code })} disabled={locked || aiBusy || linkOnly(row)} checked={!linkOnly(row) && values.ai_enabled} onChange={event => stage(row, 'ai_enabled', event.target.checked)} /><label className="import-ai-profile">{c('fields.ai_category_profile')}<select aria-label={c('profileRow', { code: values.code })} disabled={locked || aiBusy || linkOnly(row) || !!profilesError} value={values.ai_category_profile || 'auto'} onChange={event => stage(row, 'ai_category_profile', event.target.value)}><option value="auto">{c('autoProfile')}</option>{values.ai_category_profile && values.ai_category_profile !== 'auto' && !profiles.some(profile => profile.id === values.ai_category_profile) && <option value={values.ai_category_profile}>{values.ai_category_profile}</option>}{profiles.map(profile => <option key={profile.id} value={profile.id}>{profile.name}</option>)}</select></label></td>
              {targetShops.map(shop => {
                const checked = targetsFor(row).includes(shop), target = draft.shops?.find(item => item.code === shop);
                const available = draft.shops ? !!target && !target.error : shop === draft.shop;
                const availableCategories = target?.categories || [];
                const leaves = availableCategories.filter(category => category.assignable !== false);
                return <td key={shop} className="import-target-column">
                  <input type="checkbox" aria-label={c('targetRow', { shop: shopName(shop), code: values.code })} disabled={locked || aiBusy || linkOnly(row) || (!available && !checked)} checked={checked}
                    onChange={event => stage(row, 'target_shops', event.target.checked ? [...targetsFor(row), shop] : targetsFor(row).filter(item => item !== shop))} />
                  {linkOnly(row) && <p className="import-muted">{t('importIdentity.linkOnlyShort')}</p>}
                  {!available && !linkOnly(row) && <p className="import-target-unavailable" title={target?.error ? errorText(target.error) : undefined}>{c('targetUnavailable')}</p>}
                  {checked && available && shop !== draft.shop && <label className="import-target-category">{c('fields.category_code')}
                    <select aria-label={c('targetCategory', { shop: shopName(shop), code: values.code })} disabled={locked || aiBusy} value={values.target_category_codes?.[shop] || ''}
                      onChange={event => stage(row, 'target_category_codes', { ...values.target_category_codes, [shop]: event.target.value || null })}>
                      <option value="">{c('noCategory')}</option>{leaves.map(category => <option key={category.code} value={category.code}>{categoryPath(availableCategories, category.code, i18n.language)}{category.active === false ? ` · ${t('ai.inactiveCategory')}` : ''}</option>)}
                    </select>
                  </label>}
                  {row.publication_links?.filter(link => link.shop === shop).map((link, n) => <div className="import-result-links" key={n}>
                    <span className={`import-status ${['created', 'exists'].includes(link.status) ? 'is-saved' : ''}`}>{t(`catalog.itemStatus.${link.status}`, { defaultValue: link.status })}</span>
                    {link.shop_admin_url && <a href={link.shop_admin_url} target="_blank" rel="noopener noreferrer"><ExternalLink size={12} />{c('adminLink')}</a>}
                    {link.shop_url && <a href={link.shop_url} target="_blank" rel="noopener noreferrer"><ExternalLink size={12} />{c('storefrontLink')}</a>}
                  </div>)}
                </td>;
              })}
              {columns.map(column => { const value = values[column.key], modified = changes[row.id] && column.key in changes[row.id], origin = modified ? 'manual' : row.provenance[column.key] || 'feed'; const text = column.type === 'category' ? categoryPath(categories, value as string | null, i18n.language) || c('noCategory') : column.key === 'images' ? c('imageCount', { count: values.images.length }) : importValueText(value); const current = editing?.id === row.id && editing.key === column.key;
                return <td key={column.key} ref={element => { if (element) cells.current.set(`${row.id}:${column.key}`, element); else cells.current.delete(`${row.id}:${column.key}`); }} data-field={column.key} role="gridcell" tabIndex={active ? active.id === row.id && active.key === column.key ? 0 : -1 : index === 0 && columns[0]?.key === column.key ? 0 : -1} aria-label={`${c(`fields.${column.key}`)}: ${values.code}`} className={modified ? 'import-cell-dirty' : ''} style={{ minWidth: width(column), maxWidth: width(column) }} onFocus={() => setActive({ id: row.id, key: column.key })} onDoubleClick={() => startEdit(row, column)} onKeyDown={event => key(event, row, column)} onPaste={event => paste(event, row, column)}>
                  {current ? <input ref={input} aria-label={c(`fields.${column.key}`)} value={editing.text} onChange={event => setEditing({ ...editing, text: event.target.value })} onBlur={() => finish(row, column)} onKeyDown={event => { if (event.key === 'Escape') { event.preventDefault(); setEditing(null); focus(row.id, column.key); } else if (event.key === 'Enter' || event.key === 'Tab') { event.preventDefault(); if (finish(row, column)) event.key === 'Tab' ? move(row, column, 0, event.shiftKey ? -1 : 1) : focus(row.id, column.key); } }} /> : <button className="import-cell-value" tabIndex={-1} disabled={!cellEditable(row, column)} onClick={() => startEdit(row, column)} title={cellEditable(row, column) ? text : sourceLocked ? c('sourceHelp') : errorText('import_identity_saved')}>{text || <span className="import-muted">—</span>}</button>}
                  <span className={`import-origin is-${origin}`}>{c(`origin.${origin}`)}</span>
                  {column.key === 'category_code' && <small className="import-source-category">{c('sourceCategory')}: {row.source_category || '—'}{value ? ` · ${c('withAncestors')}` : ''}</small>}
                </td>;
              })}
              <td className="import-row-state">
                {linkOnly(row) && <p className="import-notice" data-testid={`import-link-only-${row.id}`}>{t('importIdentity.linkOnlyTarget', { id: row.identity_decision?.product_id })}</p>}
                {row.source_status && <span className="import-status">{c(`sourceRowStates.${row.source_status}`)}</span>}
                {row.source_error && !row.errors.includes(row.source_error) && (row.source_status === 'skipped' ? <details><summary>{c('sourceSkippedDetails')}</summary><p>{errorText(row.source_error)}</p></details> : <p className="import-error">{errorText(row.source_error)}</p>)}
                {[...new Set([...row.errors, ...(row.hub_errors || [])])].map(issue => <p key={issue} className="import-error">
                  {issue === 'sku_identity_required' && values.item_type !== 'service'
                    ? t(!values.brand ? 'skuPolicy.draftNeedsManufacturer' : values.manufacturer_code ? 'skuPolicy.draftNeedsConfirmation' : 'skuPolicy.draftNeedsCode')
                    : errorText(issue)}
                </p>)}
                {row.warnings.length > 0 && <details><summary>{c('warnings', { count: row.warnings.length })}</summary>{row.warnings.map((issue, n) => <p key={n}>{errorText(issue)}</p>)}</details>}
                {row.hub_product_id && <span className="import-status is-saved">{c('savedHub')}</span>}
                {row.publication_status && <span className={`import-status ${['created', 'exists'].includes(row.publication_status) ? 'is-saved' : ''}`}>{t(`catalog.itemStatus.${row.publication_status}`, { defaultValue: row.publication_status })}</span>}
                {row.ai_job && !linkOnly(row) && <div>
                  <span className="import-ai-state">AI · {needsPreparation(row) ? c('profileNeedsPreparation')
                    : t(reviewPausedAi ? 'ai.staging.states.completed' : aiContentStatusKey(row.ai_job), { defaultValue: row.ai_job.status })}</span>
                  <Link to={`/ai-content?job=${encodeURIComponent(row.ai_job.id)}`}>{c('openAI')}</Link>
                  {row.ai_job.staging?.automation_paused && <small>{t('ai.staging.automationPaused')}</small>}
                  {row.ai_job.error && !reviewPausedAi && <small className="import-error">{errorText(row.ai_job.error)}</small>}
                  {row.ai_job.checks?.errors?.map((issue, n) => <small key={n} className="import-error">{errorText(issue)}</small>)}
                </div>}
              </td>
            </tr>
          </React.Fragment>; })}
        </tbody></table></div>
        <div className="import-grid-footer"><p>{c('keyboardHelp')}</p><span>{c('rowCount', { count: filteredRows.length })}</span><Button variant="ghost" size="sm" disabled={page <= 1 || !!editing} onClick={() => setPage(page - 1)}>{t('common.back')}</Button><span>{page} / {Math.max(1, Math.ceil(filteredRows.length / 50))}</span><Button variant="ghost" size="sm" disabled={page * 50 >= filteredRows.length || !!editing} onClick={() => setPage(page + 1)}>{t('common.next')}</Button></div>
        {!sourceLocked && !publicationDone && aiPending && <p className="import-notice">{c('aiPendingHelp')}</p>}
        {!draft.publication_result && <section className="import-panel import-save-panel">
          <div className="import-flow-heading"><div><h2><Save size={18} />{c('saveTitle')}</h2><p>{c('workflowHelp')}</p><p className="import-notice" data-testid="import-effects">{c(rows.some(row => effectiveImportValues(row, changes).ai_enabled) ? 'automationScope' : 'manualScope', { count: rows.length, shops: chosenShopNames || c('hubOnly') })} <Link to="/settings/ai-content">{t('ai.appliedRules')}</Link></p></div><span className="import-status">{chosenShopNames || c('hubOnly')}</span></div>
          {rows.some(row => !linkOnly(row) && effectiveImportValues(row, changes).ai_enabled) && <p className="import-muted">{c('aiSourcesHelp')} <Link to="/settings/ai-content">{t('ai.modelSettings.title')}</Link></p>}
          {draft.identity_review_required && <p className="import-notice" data-testid="import-identity-warning">{t('importIdentity.required', { count: draft.identity_review_count || 0 })}</p>}
          <div className="import-actions"><Button data-testid="import-identity-review" variant="secondary" disabled={locked || aiBusy || !!editing || !!editor}
            onClick={reviewExisting}>{t(dirty ? 'importIdentity.saveAndOpen' : 'importIdentity.open')}</Button></div>
          <div className="import-actions">
            <Button icon={<Upload size={16} />} disabled={primaryDisabled} onClick={continueImport}>{primaryLabel}</Button>
            <Button variant="secondary" disabled={locked || aiBusy || !!editing || !!editor || !!draft.identity_review_required} onClick={() => run('hubSaved', saveProductImport)}>{c('saveHub')}</Button>
            <Button variant="ghost" disabled={locked || !dirty || !!editing || !!editor} onClick={() => run('draftSaved', async value => value)}>{c('saveDraft', { count: dirty })}</Button>
          </div>
          {jobs.length > 0 && <p className="import-muted">{aiBusy ? c('aiRunning') : c('aiCost', { amount: actual.toFixed(3) })}{dirty && aiBusy ? ` · ${c('pollPaused')}` : ''}</p>}
        </section>}
        {(draft.publication || draft.publication_result) && <section id="import-publication" className="import-panel import-publication"><header><div><h2>{c('publicationTitle', { shop: chosenShopNames || shopName(draft.shop) })}</h2><p>{c(draft.publication_result ? 'publicationResultHelp' : 'publicationHelp')}</p>{chosenShops.some(shop => shop !== draft.shop) && <p>{c('secondaryTargetHelp', { shop: chosenShops.filter(shop => shop !== draft.shop).map(shopName).join(' + ') })}</p>}</div><span className="import-status">{deliveryState ? c(`delivery.${deliveryState}`) : c('hiddenProduct')}</span></header>
          {(draft.publication_result?.errors || draft.publication?.errors || []).map((issue, n) => <p key={n} className="import-error">{errorText(issue)}</p>)}
          <div className="import-publication-items">{(draft.publication_result?.items || draft.publication?.items || []).map(item => <details key={`${item.shop || draft.shop}:${item.code}`}><summary><code>{item.code}</code><span>{shopName(item.shop || draft.shop)}</span><span>{item.name}</span><strong>{t(`catalog.itemStatus.${item.status}`, { defaultValue: item.status })}</strong></summary>{[...item.errors, ...item.warnings].map((issue, n) => <p key={n}>{errorText(issue)}</p>)}<pre>{JSON.stringify(item.payload, null, 2)}</pre></details>)}</div>
          <div className="import-actions">{!draft.publication_result && <Button disabled={locked || aiPending || !!dirty || !previewPublishable || !!draft.publication?.errors.length || renewPreview} onClick={() => run('published', value => publishProductImport(value), false)}>{onlyExisting ? c('finishExisting') : c('publish', { count: readyItems.length, shop: chosenShopNames || shopName(draft.shop) })}</Button>}{renewPreview && <Button data-testid="import-fresh-preview" variant="secondary" disabled={!!busy || sourceLocked || publicationBusy || !!dirty} onClick={() => run('previewRenewed', previewProductImport, false)}>{c('freshPreview')}</Button>}{draft.publication_result && draft.publication_preview_retryable !== true && !publicationBusy && (draft.publication_result.status === 'failed' || draft.publication_result.items.some(item => ['failed', 'uncertain'].includes(item.status))) && <Button variant="secondary" disabled={sourceLocked || !!busy || !!dirty} onClick={() => run('published', value => publishProductImport(value, true), false)}>{c('recover')}</Button>}</div>
        </section>}
        {editor && <ImportCellEditor key={`${editor.row.id}:${editor.column.key}`} column={editor.column} row={{ ...editor.row, values: effectiveImportValues(editor.row, changes) }} value={effectiveImportValues(editor.row, changes)[editor.column.key]} draft={draft} onDirtyChange={setModalDirty} onApply={value => { stage(editor.row, editor.column.key, value); setEditor(null); }} onClose={() => setEditor(null)} />}
        {skuRow && <ImportSkuIdentityDialog row={skuRow} draft={draft} saving={busy === 'skuSaved'} savesOtherEdits={!!dirty}
          error={error ? errorText(error) : ''} onDirtyChange={setModalDirty} onClose={() => setSkuRow(null)} onApply={value => void saveSku(skuRow, value)} />}
        {identityReviewOpen && <ImportIdentityReviewPanel draft={draft} onChanged={value => { accept(value); setNotice(''); }} onClose={() => setIdentityReviewOpen(false)} />}
      </>}
    </>}
  </div>;
}
