import React, { useEffect, useState, useSyncExternalStore } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { ChevronDown, ChevronRight, RefreshCw } from 'lucide-react';
import { accessRevision, subscribeAccess, hubUser } from '../api/access';
import {
  portalStatuses, PortalStatus, savePortalReviews,
  previewReadiness, confirmReadiness, ReadinessReview, ReadinessReceipt,
  CardCoverage, Coverage, ItemSplit, CoverageSource, ReadinessBrand, GapPage, readinessGaps, cachedReadiness, SupplierReadiness, SupplierReadinessReport, supplierReadiness,
} from '../api/suppliers';
import { ItemCounts } from '../components/ui/ItemCounts';
import { HelpHint } from '../components/ui/HelpHint';
import { Modal } from '../components/ui/Modal';
import { Button } from '../components/ui/Button.new';
import { formatNumber, todayDate } from '../utils/format';
import { downloadCategoryCsv, spreadsheetCsv } from '../utils/categoryMappingCsv';
import { SupplierBrandRules } from './SupplierBrandRules';
import { StockOfferReview } from './StockOfferReview';
import { InventoryMatching } from './InventoryMatching';
import './supplierReadiness.css';

const sources: CoverageSource[] = ['feed', 'b2b', 'xtrek', 'xtrek_upgates', 'biketrek'];
const filters = ['all', 'gaps', 'unparsed', 'noFeed', 'noB2b', 'noParser', 'unknown'];

function matches(row: SupplierReadiness, filter: string) {
  switch (filter) {
    case 'gaps': return sources.some(key => {
      const data = row.coverage?.[key];
      return (data?.missing ?? data?.preview?.candidate ?? 0) > 0;
    });
    case 'unparsed': return row.invoices && row.invoices.total > row.invoices.parsed;
    case 'noFeed': return row.feed_configured === false;
    case 'noB2b': return row.b2b_configured === false;
    case 'noParser': return row.formats?.length === 0;
    case 'unknown': return sources.some(key => row.coverage?.[key]?.missing == null);
    default: return true;
  }
}

function Capability({ value }: { value: boolean | null }) {
  const { t } = useTranslation();
  if (value == null) return <span aria-label={t('readiness.unknown')}>—</span>;
  return <span className={value ? 'sr-ready' : 'sr-muted'}>{t(value ? 'common.yes' : 'common.no')}</span>;
}

function Counts({ data, open }: { data?: CardCoverage; open: () => void }) {
  const { t, i18n } = useTranslation();
  if (data?.source === 'hub_links') {
    return <span className="sr-muted">{t('readiness.links', { n: formatNumber(data.linked, i18n.language) })}</span>;
  }
  if (data?.total == null) return <span className="sr-muted" aria-label={t('readiness.unknown')}>—</span>;
  return <>{formatNumber(data.total, i18n.language)} <span className="sr-muted">/</span>{' '}
    {data.missing ? <button type="button" className="sr-gap sr-gap-button" onClick={event => {
      event.stopPropagation(); open();
    }}>{formatNumber(data.missing, i18n.language)}</button> :
      <span className="sr-muted">{formatNumber(data.missing, i18n.language)}</span>}
    {data.missing == null && !!data.preview?.candidate && <button type="button" className="sr-gap-button sr-partial"
      title={t('readiness.indexedMatches', {count: data.preview.candidate})}
      aria-label={t('readiness.indexedMatches', {count: data.preview.candidate})}
      onClick={event => { event.stopPropagation(); open(); }}>
      {t('readiness.shortMatches', {count: data.preview.candidate})}
    </button>}</>;
}

function Preview({ data }: { data?: CardCoverage['preview'] }) {
  const { t } = useTranslation();
  if (!data) return null;
  return <p><strong>{t('readiness.proposals')}</strong> · {t('readiness.previewCounts', {
    matches: data.candidate || 0, conflicts: (data.conflict || 0) + (data.changed || 0), unmatched: data.unresolved || 0,
  })}</p>;
}

function InvoiceCheck({row, detail = false}: {row: SupplierReadiness; detail?: boolean}) {
  const { t, i18n } = useTranslation();
  const check = row.invoice_check;
  if (!check) return detail ? <p>{t('readiness.unverifiedHelp')}</p> : <small>{t('readiness.unverified')}</small>;
  const date = (value: string) => new Date(value).toLocaleDateString(i18n.language, {timeZone: 'Europe/Bratislava'});
  const label = t('readiness.' + (check.complete ? 'confirmedList' : check.missing ? 'incompleteList' : 'reviewList'),
    {date: date(check.through)});
  const source = t('invoiceProgress.sources.' + check.source);
  const facts = t('readiness.reference', {...check, checked: date(check.checked)});
  return detail ? <p>{label} · {source} · {facts}</p> :
    <small className={check.complete ? 'sr-ready' : 'sr-gap'} title={source + ' · ' + facts}>{label}</small>;
}

function CoverageCounts({ coverage, name }: { coverage: Coverage; name: string }) {
  const { t, i18n } = useTranslation();
  return <><ItemCounts label={name} columns={[
    { label: 'Hub', total: coverage.cards, split: { total: coverage.card_split?.total } },
    { label: t('readiness.linkedCards'), total: coverage.linked_cards, split: { total: coverage.card_split?.linked } },
    ...sources.map(key => ({ label: t('readiness.' + key), ...coverage[key] })),
  ]}/>
  <p className="sr-muted">{t('readiness.withoutOffer', {
    n: formatNumber(coverage.cards - coverage.linked_cards, i18n.language, 0) })}</p></>;
}

function Details({ row, year }: { row: SupplierReadiness; year: number }) {
  const { t, i18n } = useTranslation();
  const { code, coverage, invoices, formats } = row;
  const excluded = coverage?.feed.excluded;
  const number = (value: number | null) => formatNumber(value, i18n.language);
  const supplier = encodeURIComponent(code || '');
  const dates = new Intl.DateTimeFormat(i18n.language, { dateStyle: 'medium', timeZone: 'Europe/Bratislava' });
  return <div className="sr-detail" tabIndex={-1} id="supplier-item-counts">
    {coverage && <CoverageCounts coverage={coverage} name={row.name}/>}
    <div className="sr-actions">
      <details>
        <summary>{t('itemCounts.sources')}</summary>
        <p>{t('itemCounts.help')}</p>
        <strong>{row.name}</strong> · {t('invoiceProgress.states.' + row.card)}
        {formats?.length > 0 && <span> · {t('readiness.parser')} {formats.join(', ')}</span>}
        {invoices && <p>{t('readiness.breakdown', { year, total: invoices.total, headers: invoices.headers,
          original: invoices.total - invoices.parsed - invoices.headers, parsed: invoices.parsed - (invoices.lines_only || 0),
          linesOnly: invoices.lines_only || 0, credits: invoices.credits })}</p>}
        <InvoiceCheck row={row} detail/>
        {coverage && <dl className="sr-sources">{sources.map(key => {
          const data = coverage[key];
          if (!data) return null;
          return <div key={key}>
            <dt>{t('readiness.' + key)}</dt><dd>{t('readiness.sources.' + data.source)}</dd>
            <dd>{data.as_of && <time dateTime={data.as_of}>{dates.format(new Date(data.as_of))}</time>}</dd>
          </div>;
        })}</dl>}
        {row.availability && <div>
          <strong>{t('readiness.availability')}</strong> · {t('readiness.origin.' + row.availability.source)}
          {row.availability.as_of && <> · {dates.format(new Date(row.availability.as_of))}</>}
          {row.availability.error && <strong className="sr-gap"> · {t('readiness.stockFailed')}</strong>}
        </div>}
        {!!row.brands?.length && <small>{t('readiness.brandNote')}</small>}
      </details>
      {!code && <p>{t('invoiceProgress.pendingHelp')}</p>}
      {code && ['active', 'inactive'].includes(row.card) && <>
        <Link to={'/suppliers?edit=' + supplier}>{t('invoiceProgress.openCard')}</Link>
        <Link to={'/suppliers/' + supplier + '/catalog'}>{t('readiness.catalog')}</Link>
      </>}
      {code && <Link to={'/invoices?direction=purchase&supplier_code=' + supplier +
        '&date_from=' + year + '-01-01&date_to=' + year + '-12-31'}>{t('invoiceProgress.openYear')}</Link>}
      <Link to={'/invoices?progress=' + year}>{t('invoiceArchive.completeness.title')}</Link>
    </div>
    {excluded && <p>{t('readiness.exclusions', {
      accepted: number(coverage.feed.total), missing: excluded.missing || 0, invalid: excluded.invalid || 0,
      duplicate: excluded.duplicate || 0, incomplete: excluded.incomplete || 0,
    })}</p>}
    <Preview data={coverage?.feed.preview}/>
    {coverage?.b2b.preview && !coverage.feed.preview && <Preview data={coverage.b2b.preview}/>}
  </div>;
}

type GapQuery = { snapshot: string; supplier: string; active: boolean; source: CoverageSource; brand?: string; title: string; preview?: CardCoverage['preview']; items: CardCoverage };

function isCatalog(source: CoverageSource) {
  return source === 'feed' || source === 'b2b';
}

function ReviewAxes({ values }: { values?: Array<{name: string; value: string}> }) {
  const { t } = useTranslation();
  return <small>{values?.length ? values.map(a => [a.name, a.value].join(' ')).join(' · ') : t('readiness.noVariantFields')}</small>;
}

function CardReview({query, references}: {query: GapQuery; references?: string}) {
  const { t } = useTranslation();
  const [offset, setOffset] = useState(0);
  const [review, setReview] = useState<ReadinessReview>();
  const [selected, setSelected] = useState<string[]>([]);
  const [receipt, setReceipt] = useState<ReadinessReceipt>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const source = { snapshot: query.snapshot, supplier: query.supplier, source: query.source, brand: query.brand,
    variant_evidence: references || undefined };
  const existing = isCatalog(query.source);
  const bike = query.source === 'biketrek';
  const hasAliases = !existing && review?.items.some(row => !!row.hub_sku);
  async function preview(next: number) {
    setBusy(true); setError(false);
    try {
      const result = await previewReadiness({ ...source, offset: next });
      setOffset(next); setReview(result); setReceipt(undefined); setSelected([]);
    } catch { setError(true); } finally { setBusy(false); }
  }
  async function confirm() {
    if (!review || !selected.length || receipt || busy) return;
    setBusy(true); setError(false);
    try { setReceipt(await confirmReadiness({ ...source, offset }, review.preview_hash, selected)); }
    catch { setError(true); } finally { setBusy(false); }
  }
  useEffect(() => { void preview(0); }, []);
  return <>
    <p>{t(bike ? 'readiness.verifyBike' : existing ? 'readiness.verifyLink' : query.supplier === 'vertone' ? 'readiness.verifyOffer'
      : query.supplier === 'tilak' ? 'readiness.verifyTilak' : query.supplier === 'vavrys' ? 'readiness.verifyPrimus' : 'readiness.verifyNew')}</p>
    {busy && <p role="status">{t('common.loading')}</p>}
    {error && <p role="alert">{t(review ? 'readiness.checkResult' : 'readiness.expired')}</p>}
    {review && <>
      <div className="sr-actions">
        <button type="button" disabled={busy || !offset} onClick={() => preview(offset - 50)}>←</button>
        {offset + 1}–{offset + review.checked} / {review.total}
        <button type="button" disabled={busy || offset + review.checked >= review.total} onClick={() => preview(offset + 50)}>→</button>
        <span>{t('readiness.eligible', {count:review.items.length})}</span>
      </div>
      {hasAliases && <p>{t('readiness.aliasHelp')}</p>}
      {!!review.excluded?.length && <details key={offset} open={!review.items.length}>
        <summary>{t('readiness.excludedCount', { count: review.excluded.length })}</summary>
        <div className="sr-gap-list">{review.excluded.map((row, index) =>
          <div key={index}><div><strong>{row.code}</strong> · {t('readiness.excludedReason.' + row.reason)}</div></div>)}</div>
      </details>}
      {receipt ? <p role="status">{t('readiness.receipt', receipt)}</p> : <>
        <label><input type="checkbox" disabled={busy || error || !review.items.length}
          checked={!!review.items.length && selected.length === review.items.length}
          onChange={event => setSelected(event.target.checked ? review.items.map(row => row.code) : [])}/>
          {' '}{t('readiness.reviewPage')}</label>
        <div className="sr-gap-list" key={offset}>{review.items.map(row =>
          <div key={row.code}>
            <input type="checkbox" aria-label={row.code} disabled={busy || error} checked={selected.includes(row.code)}
              onChange={event => setSelected(event.target.checked ? [...selected,row.code] : selected.filter(c => c !== row.code))}/>
            <div><strong>{row.code}</strong> {row.name}<small>{row.brand} · EAN {row.ean || '—'}
              {references && row.native_id && <> · {bike ? 'BIKETREK' : 'xTrek'} ID {row.native_id}</>}</small>
              {existing && <ReviewAxes values={row.attributes}/>}</div>
            <span>{row.hub_sku ? <><b>{existing ? '' : '→ '}{row.hub_sku}</b><small>{row.hub_name || row.offer_name}</small>
              {existing && <ReviewAxes values={row.hub_attributes}/>}</> :
              <>{row.bike_code || row.bike_parent ? <>BIKETREK · {row.bike_code || row.bike_parent}</> : row.parent}<small>{row.offer_name}</small></>}</span>
          </div>)}</div>
        <Button type="button" disabled={busy || error || !selected.length} onClick={confirm}>
          {t(existing ? 'readiness.saveLinks' : hasAliases ? 'readiness.saveSelection' : 'readiness.saveCards')} ({selected.length})
        </Button>
      </>}
    </>}
  </>;
}

function GapList({ query, close }: {query: GapQuery; close: () => void}) {
  const { t } = useTranslation();
  const [offset, setOffset] = useState(0);
  const [reviewing, setReviewing] = useState(false);
  const bike = query.source === 'biketrek';
  const [references, setReferences] = useState('');
  const [reading, setReading] = useState(false);
  const [badFile, setBadFile] = useState(false);
  async function loadReferences(file?: File) {
    setReferences(''); setBadFile(false);
    if (!file) return;
    setReading(true);
    try {
      if (!file.size || file.size > 96000) throw Error();
      const value = (await file.text()).trimEnd();
      if (!value || value.split(/\r?\n/).some(line => !/^(?:TI-[A-Z0-9-]+|[1-9]\d*)\t[1-9]\d*\t[^\t]+\t[^\t]+\t[^\t]+(?:\t[A-Za-z0-9_.-]+\t[A-Za-z0-9_.-]+\t[1-9]\d*)?$/.test(line))) throw Error();
      setReferences(value);
    } catch { setBadFile(true); } finally { setReading(false); }
  }
  const [result, setResult] = useState<{offset: number; page: GapPage}>();
  const page = result?.offset === offset ? result.page : undefined;
  const canReview = (!hubUser() || hubUser()?.role === 'admin') && (
    ((['total-outdoor','vertone'].includes(query.supplier) || (query.supplier === 'vavrys' && query.brand === 'Primus')
      || (query.supplier === 'tilak' && query.brand === 'Tilak')) && query.source === 'xtrek' && !!query.brand && page?.items.some(item => item.reason === 'unresolved')) ||
    (bike && query.supplier === 'tilak' && query.brand === 'Tilak' && page?.items.some(i => i.reason === 'unresolved')) ||
    (query.active && isCatalog(query.source) && query.brand === undefined && !!query.preview?.candidate));
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    setFailed(false);
    readinessGaps(query.snapshot, query.supplier, query.source, query.brand, offset, controller.signal)
      .then(data => { if (!controller.signal.aborted) setResult({ offset, page: data }); })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [query, offset]);
  return <Modal open onClose={close} align="center" title={query.title}>
    <div role="dialog" aria-label={query.title} className="sr-gaps">
      {reviewing ? <CardReview query={query} references={references}/> : failed ? <p role="alert">{t('readiness.expired')}</p> : !page ? <p>{t('common.loading')}</p> : <>
        <ItemCounts label={t('itemCounts.title')} columns={[{
          label: t('readiness.missing'), total: page.total,
          split: { total: page.total === query.items.missing ? query.items.split?.missing : null },
        }]}/>
        <Preview data={query.preview}/>
        {canReview && query.supplier === 'tilak' && <div>
          <label>{t(bike ? 'readiness.bikeFile' : 'readiness.variantFile')} <input type="file" accept=".tsv,.txt" disabled={reading}
            onChange={event => void loadReferences(event.currentTarget.files?.[0])}/></label>
          <p>{t('readiness.bikeEvidence')}</p>
          {badFile && <p role="alert">{t('readiness.invalidFile')}</p>}
          {references && <p role="status">{t('readiness.variantRows', { count: references.split('\n').length })}</p>}
        </div>}
        {canReview && <Button type="button" disabled={reading || badFile || (bike && !references)} variant="secondary" onClick={() => setReviewing(true)}>
          {t(bike ? 'readiness.previewBike' : isCatalog(query.source) ? 'readiness.previewLinks' : 'readiness.previewCards')}
        </Button>}
        <p>{t(query.preview ? 'readiness.proposalHelp' : 'readiness.gapHelp')}</p>
        <div className="sr-gap-list">{page.items.map((item, index) =>
          <div key={index}><div><strong>{item.code}</strong> {item.name}
            {item.ean && item.ean !== item.code && <small>EAN {item.ean}</small>}</div>
            <span>{t('readiness.reasons.' + item.reason)}{item.hub_sku && <small>{item.hub_sku}</small>}</span></div>)}</div>
        <div className="sr-actions">
          <button type="button" disabled={!offset} onClick={() => setOffset(n => n - 50)}>←</button>
          {offset + 1}–{offset + page.items.length} / {page.total}
          <button type="button" disabled={offset + 50 >= page.total} onClick={() => setOffset(n => n + 50)}>→</button>
        </div>
      </>}
    </div>
  </Modal>;
}

function ReadinessTable({ rows, year, snapshot, revision, saved }: {
  rows: SupplierReadiness[]; year: number; snapshot: string; revision?: number; saved: () => void;
}) {
  const { t, i18n } = useTranslation();
  const [selected, setSelected] = useState('');
  const [selectedBrand, setSelectedBrand] = useState<string>();
  const [gap, setGap] = useState<GapQuery>();
  const [editing, setEditing] = useState(false);
  const [changes, setChanges] = useState(new Map<string, PortalStatus>());
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  async function submit() {
    if (busy || failed || !changes.size || revision == null) return;
    setBusy(true);
    try {
      await savePortalReviews(snapshot, revision, [...changes].map(([subject, status]) => ({subject, status})));
      setEditing(false);
      setChanges(new Map());
      saved();
    } catch { setFailed(true); } finally { setBusy(false); }
  }
  function portal(row: SupplierReadiness) {
    const current = row.invoice_download?.status || 'unknown';
    const value = changes.get(row.subject) || current;
    if (editing) return <select disabled={busy} value={value}
      aria-label={t('readiness.download') + ' · ' + row.name} onClick={e => e.stopPropagation()}
      onChange={e => {
        const next = new Map(changes);
        next.set(row.subject, e.target.value as PortalStatus);
        setChanges(next);
      }}>
      {portalStatuses.map(key => <option key={key} value={key}>{t('readiness.portal.' + key)}</option>)}
    </select>;
    const item = row.invoice_download;
    return <><span className={current === 'order' || current === 'list' ? 'sr-ready' : ''}>
      {t('readiness.portal.' + current)}</span>
      {item?.configured && <small>{t('readiness.hubConfigured')}</small>}
      {item?.checked && <small>{date(item.checked)}</small>}</>;
  }
  const date = (value: string) => new Date(value).toLocaleDateString(i18n.language, {timeZone: 'Europe/Bratislava'});
  const columns = [
    ['supplier', t('invoiceProgress.supplier')], ['products', t('readiness.products')],
    ['availability', t('readiness.availability')], ['b2b', 'B2B'], ['parser', t('readiness.parser')],
    ['invoices', t('nav.invoices') + ' ' + year, t('readiness.invoicePair')],
    ['download', t('readiness.download')], ['listCount', t('readiness.listCount') + ' ' + year],
    ['cards', t('readiness.cards'), 'Hub'], ['linkedCards', t('readiness.linkedCards')],
    ...sources.map(key => [key + 'Count', t('readiness.' + key), t('readiness.pair')]),
  ];
  function cells(row: SupplierReadiness, brand?: ReadinessBrand) {
    const coverage = brand?.coverage || row.coverage;
    const availability = row.availability;
    const status = (configured: boolean | null, loaded: boolean) => loaded
      ? <span className="sr-ready">{t('readiness.loaded')}</span>
      : configured ? <span className="sr-configured">{t('readiness.configured')}</span> : <Capability value={configured}/>;
    return <>
      <td data-label={columns[1][1]}>{status(row.feed_configured, row.coverage?.feed.total != null)}</td>
      <td data-label={columns[2][1]}>
        <span className={availability?.error ? 'sr-gap' : availability?.as_of ? 'sr-ready' : ''}
          title={t('readiness.origin.' + (availability?.source || 'unknown'))}>
          {availability?.error && '⚠ '}{t('readiness.short.' + (availability?.source || 'unknown'))}
        </span>
      </td>
      <td data-label="B2B">{status(row.b2b_configured, row.coverage?.b2b.total != null)}</td>
      <td data-label={columns[4][1]}><Capability value={row.formats && row.formats.length > 0}/></td>
      <td data-label={columns[5][1]}>{brand ? <>— / {formatNumber(brand.invoices, i18n.language)}</> : row.invoices
        ? <>{row.invoices.total - row.invoices.parsed} <span className="sr-muted">/</span> {row.invoices.parsed}</> : '—'}{!brand && <InvoiceCheck row={row}/>}</td>
      <td data-label={columns[6][1]}>{brand ? '—' : portal(row)}</td>
      <td data-label={columns[7][1]}>{brand ? '—' : row.invoice_check?.invoice_count != null
        ? <><strong>{row.invoice_check.invoice_count}</strong><small>{t('readiness.throughDate', {date: date(row.invoice_check.through)})}</small></>
        : t('readiness.notKnown')}</td>
      <td data-label={columns[8][1]}><strong>{formatNumber(coverage?.cards, i18n.language)}</strong></td>
      <td data-label={columns[9][1]}>{formatNumber(coverage?.linked_cards, i18n.language)}</td>
      {sources.map(key => <td key={key} data-label={t('readiness.' + key)}>
        <Counts data={coverage?.[key]} open={() => setGap({
          snapshot, supplier: row.code, active: row.card === 'active', source: key, brand: brand?.name, items: coverage[key], preview: coverage?.[key]?.preview,
          title: [row.name, brand && (brand.name || t('readiness.noBrand')), t('readiness.' + key), t('readiness.missing')].filter(Boolean).join(' · ')
        })}/></td>)}
    </>;
  }
  return <>
    {revision != null && <div className="sr-controls">
      {!editing ? <Button variant="secondary" onClick={() => setEditing(true)}>{t('readiness.editPortals')}</Button> : <>
        <Button disabled={!changes.size || busy || failed || changes.size > 200} onClick={submit}>
          {t('readiness.saveRules', {count: changes.size})}
        </Button>
        <Button variant="secondary" disabled={busy} onClick={() => {setEditing(false); setChanges(new Map()); setFailed(false);}}>
          {t('common.cancel')}
        </Button>
        <p>{t('readiness.reviewHelp')}</p>
        {failed && <p role="alert">{t('readiness.portalError')}</p>}
      </>}
    </div>}
    <details className="sr-mobile-help"><summary>{t('readiness.helpTitle')}</summary>
      {columns.map(([key, title]) => <p key={key}><b>{title}</b> {t('readiness.help.' + key)}</p>)}
    </details>
    <div className="sr-scroll">
      <table aria-label={t('readiness.title')}>
        <thead><tr>{columns.map(([key, title, caption]) =>
          <th key={key} scope="col">{title}<HelpHint symbol="i" label={title}>{t('readiness.help.' + key)}</HelpHint>
            {caption && <small>{caption}</small>}</th>)}</tr></thead>
        <tbody>{rows.map(row => {
          const open = selected === row.subject;
          const toggle = () => { setSelectedBrand(undefined); setSelected(open ? '' : row.subject); };
          return <React.Fragment key={row.subject}>
            <tr className="sr-row" data-open={open} onClick={toggle}>
              <th scope="row"><button type="button" aria-expanded={open} onClick={event => { event.stopPropagation(); toggle(); }}>
                {open ? <ChevronDown size={16}/> : <ChevronRight size={16}/>}
                <span>{row.name}{row.card !== 'active' && <small>{t('invoiceProgress.states.' + row.card)}</small>}</span>
              </button>
              {open && row.brands?.length > 3 && <button className="sr-jump" type="button" onClick={event => {
                event.stopPropagation();
                document.getElementById('supplier-item-counts')?.focus();
              }}>{t('itemCounts.jump')}</button>}</th>
              {cells(row)}
            </tr>
            {open && <>
              {row.brands?.map(brand => {
                const shown = selectedBrand === brand.name;
                const name = brand.name || t('readiness.noBrand');
                return <React.Fragment key={brand.name}>
                  <tr className="sr-row sr-brand">
                    <th scope="row"><button type="button" aria-expanded={shown}
                      onClick={() => setSelectedBrand(shown ? undefined : brand.name)}>
                      {shown ? <ChevronDown size={14}/> : <ChevronRight size={14}/>}{name}
                    </button></th>
                    {cells(row, brand)}
                  </tr>
                  {shown && <tr className="sr-expanded"><td colSpan={columns.length}>
                    <div className="sr-detail"><CoverageCounts coverage={brand.coverage} name={name}/></div>
                  </td></tr>}
                </React.Fragment>;
              })}
              <tr className="sr-expanded"><td colSpan={columns.length}><Details row={row} year={year}/></td></tr>
            </>}
          </React.Fragment>;
        })}</tbody>
      </table>
      {!rows.length && <p className="p-4">{t('invoiceProgress.empty')}</p>}
    </div>
    {gap && <GapList query={gap} close={() => setGap(undefined)}/>}
  </>;
}

function shopSum(shops: Array<{ split?: ItemSplit } | null>, key: 'total' | 'linked') {
  const result = { parents: 0, variants: 0 };
  for (const shop of shops) {
    if (!shop) continue;
    const counts = shop.split?.[key];
    if (!counts) return null;
    result.parents += counts.parents;
    result.variants += counts.variants;
  }
  return result;
}

function UnassignedBrands({ report, saved, loading }: { report: SupplierReadinessReport; saved: () => void; loading: boolean }) {
  const { t, i18n } = useTranslation();
  const [search, setSearch] = useState('');
  const [opened, setOpened] = useState<string>();
  const rows = report.unassigned_brands;
  const shops = (['xtrek', 'xtrek_upgates', 'biketrek'] as const).filter(key =>
    key !== 'xtrek_upgates' || report.unassigned[key] != null);
  if (!rows || shops.every(key => report.unassigned[key] == null)) {
    return <p>{t('readiness.unknown')}</p>;
  }
  const number = (value: number | null) => formatNumber(value, i18n.language);
  const headers = [t('readiness.brand'), ...shops.map(key => t('readiness.' + key)), t('readiness.shopTotal'), t('readiness.ofLinked')];
  const query = search.trim().toLowerCase();
  const listing = rows.map(row => {
    const name = row.name;
    const parts = shops.map(key => row[key] ?? null);
    const total = parts.reduce((sum, p) => sum + (p?.total ?? 0), 0);
    const linked = parts.reduce((sum, p) => sum + (p?.linked ?? 0), 0);
    return {
      name, label: name || t('readiness.noBrand'),
      values: [...parts.map(p => p?.total ?? null), total, linked],
      linked: parts.map(p => p?.linked),
      columns: [...parts.map((p, i) => ({ label: headers[i + 1], total: null, ...p })),
        { label: headers[shops.length + 1], total, linked, split: {
          total: shopSum(parts, 'total'), linked: shopSum(parts, 'linked'),
        } }],
    };
  });
  const visible = listing.filter(row => row.label.toLowerCase().includes(query));
  function download() {
    const linked = t('readiness.linked');
    downloadCategoryCsv('znacky-bez-dodavatela.csv', spreadsheetCsv([
      [...headers, ...shops.map(key => t('readiness.' + key) + ' · ' + linked), t('invoiceProgress.supplier')],
      ...listing.map(row => [row.name, ...row.values, ...row.linked, '']),
    ]));
  }
  return <>
    <div className="sr-controls">
      <input type="search" aria-label={t('readiness.searchBrand')} placeholder={t('readiness.searchBrand')}
        value={search} onChange={event => setSearch(event.target.value)} />
      <Button type="button" disabled={!listing.length} variant="secondary" onClick={download}>
        {t('readiness.downloadBrands')}
      </Button>
    </div>
    {!loading && (!hubUser() || hubUser()?.role === 'admin') && <SupplierBrandRules report={report} saved={saved}/>}
    <div className="sr-summary">
      <span>{t('readiness.namedBrands')} <strong>{rows.filter(row => row.name).length}</strong></span>
      {shops.map(key => <span key={key}>{t('readiness.' + key)} <strong>{number(report.unassigned[key])}</strong></span>)}
      <span>{t('readiness.ofLinked')} <strong>{number(listing.reduce((n, row) => n + (row.values[shops.length + 1] ?? 0), 0))}</strong></span>
    </div>
    <p className="sr-muted">{t('readiness.unassignedHelp')}</p>
    <div className="sr-scroll sr-unassigned">
      <table aria-label={t('readiness.unassignedBrands')}>
        <thead><tr>{headers.map(header => <th key={header} scope="col">{header}</th>)}</tr></thead>
        <tbody>{visible.map(row => <React.Fragment key={row.name}>
          <tr className="sr-row sr-brand">
            <th scope="row"><button type="button" aria-expanded={opened === row.name}
              onClick={() => setOpened(opened === row.name ? undefined : row.name)}>
              {opened === row.name ? <ChevronDown size={14}/> : <ChevronRight size={14}/>}{row.label}
            </button></th>
            {row.values.map((value, i) => <td key={headers[i + 1]} data-label={headers[i + 1]}>
              {i === shops.length ? <strong>{number(value)}</strong> : number(value)}
            </td>)}
          </tr>
          {opened === row.name && <tr className="sr-expanded"><td colSpan={headers.length}>
            <div className="sr-detail"><ItemCounts label={row.label} columns={row.columns}/></div>
          </td></tr>}
        </React.Fragment>)}</tbody>
      </table>
      {!visible.length && <p className="p-4">{t('readiness.noBrandRows')}</p>}
    </div>
  </>;
}

export function SupplierReadinessPage() {
  const { t, i18n } = useTranslation();
  const [params, setParams] = useSearchParams();
  const unassigned = params.get('view') === 'unassigned';
  const current = Number(todayDate().slice(0, 4));
  const requested = Number(params.get('year'));
  const year = Number.isInteger(requested) && requested >= 2000 && requested <= current ? requested : current;
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState('all');
  const [refresh, setRefresh] = useState(0);
  const [latest, setLatest] = useState<{ report: SupplierReadinessReport; access: number }>();
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const access = useSyncExternalStore(subscribeAccess, accessRevision);
  const report = latest?.access === access && latest.report.year === year ? latest.report : undefined;
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    let completed = false;
    cachedReadiness(year, controller.signal).then(result => {
      if (!completed && !controller.signal.aborted && result?.year === year) {
        setLatest(old => old?.access === access && old.report.year === year && old.report.as_of >= result.as_of
          ? old : { report: result, access });
      }
    }).catch(() => { /* The fresh request still runs on a cold cache. */ });
    setFailed(false);
    supplierReadiness(year, controller.signal).then(result => {
      completed = true;
      if (!controller.signal.aborted) setLatest({report: result, access});
    }).catch(() => { if (!controller.signal.aborted) setFailed(true); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [year, refresh, access]);
  const rows = report?.year === year ? report.items : [];
  const query = search.trim().toLowerCase();
  const visible = rows.filter(row => matches(row, filter) &&
    [row.name, row.code, ...row.aliases, ...(row.brands || []).map(b => b.name)].some(name => name?.toLowerCase().includes(query)))
    .sort((a, b) => a.name.localeCompare(b.name, i18n.language));
  const asOf = report?.as_of && new Intl.DateTimeFormat(i18n.language, { dateStyle: 'medium', timeStyle: 'medium',
    timeZone: 'Europe/Bratislava' }).format(new Date(report.as_of));
  return <section className="supplier-readiness">
    {unassigned ? <Link to={'?year=' + year}>← {t('readiness.title')}</Link> :
      <Link to="/suppliers">{t('nav.suppliers')}</Link>}
    <header>
      <h1>{t(unassigned ? 'readiness.unassignedBrands' : 'readiness.title')}</h1>
      <div className="sr-updating" role="status">
        {asOf && <time dateTime={report.as_of}>{t('readiness.asOf', { date: asOf })}</time>}
        {loading && <><RefreshCw size={14} className="sr-spin"/>{t('readiness.refreshing')}</>}
      </div>
      <Button variant="secondary" disabled={loading} onClick={() => setRefresh(n => n + 1)} icon={<RefreshCw size={15}/>}>
        {t('common.refresh')}
      </Button>
    </header>
    {!unassigned && <div className="sr-controls">
      <input type="search" aria-label={t('invoiceProgress.search')} placeholder={t('invoiceProgress.search')}
        value={search} onChange={event => setSearch(event.target.value)} />
      <select aria-label={t('common.filter')} value={filter} onChange={event => setFilter(event.target.value)}>
        {filters.map(key => <option key={key} value={key}>{t('readiness.filters.' + key)}</option>)}
      </select>
      <label>{t('nav.invoices')} <select aria-label={t('invoiceProgress.year')} value={year}
        onChange={event => setParams({year: event.target.value})}>
        {Array.from({length: current - 1999}, (_, i) => <option key={i}>{current - i}</option>)}
      </select></label>
      {(!hubUser() || hubUser()?.role === 'admin') && <React.Fragment key={access}>
        <InventoryMatching/><StockOfferReview suppliers={rows.filter(row=>row.card==='active')}/>
      </React.Fragment>}
      <Link to={'?view=unassigned&year=' + year}>{t('readiness.unassignedBrands')}</Link>
    </div>}
    {failed && <p role="alert">{t('invoiceProgress.failed')}</p>}
    {report?.year === year && (unassigned ? <UnassignedBrands key={access} report={report} loading={loading} saved={() => setRefresh(n => n+1)}/> : <>
      <div className="sr-summary">
        <span>{t('nav.suppliers')} <strong>{visible.length} / {rows.length}</strong></span>
        <span>{t('readiness.feed')} <strong>{visible.filter(x => x.feed_configured).length}</strong></span>
        <span>{t('readiness.b2b')} <strong>{visible.filter(x => x.b2b_configured).length}</strong></span>
        <span>{t('readiness.parser')} <strong>{visible.filter(x => x.formats?.length).length}</strong></span>
        <span>{t('readiness.parsed')} <strong>{visible.reduce((n, r) => n + (r.invoices?.parsed || 0), 0)}
          {' / '}{visible.reduce((n, r) => n + (r.invoices?.total || 0), 0)}</strong></span>
      </div>
      <p className="sr-muted">{t('readiness.scope')}</p>
      {report.shop_audit && <details className="sr-muted">
        <summary>{t('readiness.audit')}</summary>
        {report.shop_audit.atomer_vs_saved && <p>{t('readiness.savedComparison', report.shop_audit.atomer_vs_saved)}</p>}
        {(['xtrek_upgates', 'biketrek'] as const).map(key => {
          const audit = report.shop_audit[key];
          return <div key={key}><strong>{t('readiness.' + key)}</strong> · {audit
            ? t('readiness.verification', {...audit, date: new Date(audit.as_of).toLocaleDateString(i18n.language)})
            : t('readiness.unknown')}
            {!!audit?.identified_cards?.length && <details>
              <summary>{t('readiness.identifiedCards', {n: audit.identified_cards.length})}</summary>
              {audit.identified_cards.map((v, i) => <p key={i}>Hub #{v.product_id} · <code>{v.sku}</code> → {t('readiness.' + key)}
                {' '}{v.parent && <><code>{v.parent}</code> / </>}<code>{v.code}</code></p>)}
            </details>}
            {audit?.atomer && <p>{t('readiness.comparison', audit.atomer)}</p>}
            {!!audit?.atomer?.differences?.length && <details>
              <summary>{t('readiness.differences', {n: audit.atomer.differences.length})}</summary>
              {audit.atomer.differences.map((v, i) => <p key={i}><strong>{v.code}</strong> · Atomer
                {' '}GTIN {v.atomer_gtin.join(', ') || '—'} (Hub ID {v.atomer_card ?? '—'}) · Upgates
                {' '}GTIN {v.upgates_gtin.join(', ') || '—'} (Hub ID {v.upgates_card ?? '—'})</p>)}
            </details>}
          </div>;
        })}
      </details>}
      <ReadinessTable key={access + ':' + report.snapshot} rows={visible} year={year} snapshot={report.snapshot}
        revision={!loading && (!hubUser() || hubUser()?.role === 'admin') ? report.portal_revision : undefined}
        saved={() => setRefresh(n => n + 1)}/>
      <p className="sr-muted">{t('readiness.attribution', {
        xtrek: formatNumber(report.unassigned.xtrek, i18n.language),
        upgates: formatNumber(report.unassigned.xtrek_upgates, i18n.language),
        biketrek: formatNumber(report.unassigned.biketrek, i18n.language) })}</p>
    </>)}
  </section>;
}
