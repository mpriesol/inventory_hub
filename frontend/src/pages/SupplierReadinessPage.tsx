import React, { useEffect, useState, useSyncExternalStore } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { ChevronDown, ChevronRight, RefreshCw } from 'lucide-react';
import { accessRevision, subscribeAccess } from '../api/access';
import {
  CardCoverage, CoverageSource, SupplierReadiness, SupplierReadinessReport, supplierReadiness,
} from '../api/suppliers';
import { Button } from '../components/ui/Button.new';
import { formatNumber, todayDate } from '../utils/format';
import './supplierReadiness.css';

const sources: CoverageSource[] = ['feed', 'b2b', 'xtrek', 'biketrek'];
const filters = ['all', 'gaps', 'unparsed', 'noFeed', 'noB2b', 'noParser', 'unknown'];

function matches(row: SupplierReadiness, filter: string) {
  switch (filter) {
    case 'gaps': return sources.some(key => row.coverage?.[key].missing > 0);
    case 'unparsed': return row.invoices && row.invoices.total > row.invoices.parsed;
    case 'noFeed': return row.feed_configured === false;
    case 'noB2b': return row.b2b_configured === false;
    case 'noParser': return row.formats?.length === 0;
    case 'unknown': return sources.some(key => row.coverage?.[key].missing == null);
    default: return true;
  }
}

function Capability({ value }: { value: boolean | null }) {
  const { t } = useTranslation();
  if (value == null) return <span aria-label={t('readiness.unknown')}>—</span>;
  return <span className={value ? 'sr-ready' : 'sr-muted'}>{t(value ? 'common.yes' : 'common.no')}</span>;
}

function Counts({ data }: { data?: CardCoverage }) {
  const { t, i18n } = useTranslation();
  if (data?.source === 'hub_links') {
    return <span className="sr-muted">{t('readiness.links', { n: formatNumber(data.linked, i18n.language) })}</span>;
  }
  if (data?.total == null) return <span className="sr-muted" aria-label={t('readiness.unknown')}>—</span>;
  return <>{formatNumber(data.total, i18n.language)} <span className="sr-muted">/</span>{' '}
    <span className={data.missing ? 'sr-gap' : 'sr-muted'}>{formatNumber(data.missing, i18n.language)}</span></>;
}

function Details({ row, year }: { row: SupplierReadiness; year: number }) {
  const { t, i18n } = useTranslation();
  const { code, coverage, invoices, formats } = row;
  const number = (value: number | null) => formatNumber(value, i18n.language);
  const supplier = encodeURIComponent(code || '');
  const dates = new Intl.DateTimeFormat(i18n.language, { dateStyle: 'medium', timeZone: 'Europe/Bratislava' });
  return <div className="sr-detail">
    <div>
      <strong>{row.name}</strong> · {t('invoiceProgress.states.' + row.card)}
      {formats?.length > 0 && <span> · {t('readiness.parser')} {formats.join(', ')}</span>}
      {invoices && <p>{t('readiness.breakdown', { year, total: invoices.total, headers: invoices.headers,
        original: invoices.total - invoices.parsed - invoices.headers, parsed: invoices.parsed, credits: invoices.credits })}</p>}
      {!code && <p>{t('invoiceProgress.pendingHelp')}</p>}
    </div>
    {coverage && <div className="sr-sources">
      {sources.map(key => {
        const data = coverage[key];
        return <div key={key}>
          <strong>{t('readiness.' + key)}</strong>
          <div className="sr-muted">{t('readiness.sources.' + data.source)}</div>
          {data.as_of && <time dateTime={data.as_of}>{dates.format(new Date(data.as_of))}</time>}
          {data.linked != null && <div>{t('readiness.linked')} <strong>{number(data.linked)}</strong></div>}
          {data.total != null && <div>{t('readiness.missing')} <strong className={data.missing ? 'sr-gap' : ''}>
            {number(data.missing)}</strong></div>}
        </div>;
      })}
    </div>}
    <div className="sr-actions">
      {code && ['active', 'inactive'].includes(row.card) && <>
        <Link to={'/suppliers?edit=' + supplier}>{t('invoiceProgress.openCard')}</Link>
        <Link to={'/suppliers/' + supplier + '/catalog'}>{t('readiness.catalog')}</Link>
      </>}
      {code && <Link to={'/invoices?direction=purchase&supplier_code=' + supplier +
        '&date_from=' + year + '-01-01&date_to=' + year + '-12-31'}>{t('invoiceProgress.openYear')}</Link>}
      <Link to={'/invoices?progress=' + year}>{t('invoiceArchive.completeness.title')}</Link>
    </div>
  </div>;
}

function ReadinessTable({ rows, year }: { rows: SupplierReadiness[]; year: number }) {
  const { t, i18n } = useTranslation();
  const [selected, setSelected] = useState('');
  const capabilityKeys = ['feed', 'b2b', 'parser'];
  return <div className="sr-scroll">
    <table aria-label={t('readiness.title')}>
      <thead><tr>
        <th scope="col">{t('invoiceProgress.supplier')}</th>
        {capabilityKeys.map(key => <th key={key} scope="col">{t('readiness.' + key)}</th>)}
        <th scope="col">{t('nav.invoices')} {year}<small>{t('readiness.invoicePair')}</small></th>
        <th scope="col">{t('readiness.cards')}<small>Hub</small></th>
        {sources.map(key => <th key={key} scope="col">{t('readiness.' + key)}<small>{t('readiness.pair')}</small></th>)}
      </tr></thead>
      <tbody>{rows.map(row => {
        const open = selected === row.subject;
        const toggle = () => setSelected(open ? '' : row.subject);
        const { invoices } = row;
        return <React.Fragment key={row.subject}>
          <tr className="sr-row" data-open={open} onClick={toggle}>
            <th scope="row"><button type="button" aria-expanded={open} onClick={event => { event.stopPropagation(); toggle(); }}>
              {open ? <ChevronDown size={16}/> : <ChevronRight size={16}/>}
              <span>{row.name}{row.card !== 'active' && <small>{t('invoiceProgress.states.' + row.card)}</small>}</span>
            </button></th>
            {[row.feed_configured, row.b2b_configured, row.formats && row.formats.length > 0].map((value, i) =>
              <td key={capabilityKeys[i]} data-label={t('readiness.' + capabilityKeys[i])}><Capability value={value}/></td>)}
            <td data-label={t('readiness.invoicePair')}>{invoices
              ? <>{invoices.total - invoices.parsed} <span className="sr-muted">/</span> {invoices.parsed}</> : '—'}</td>
            <td data-label={t('readiness.cards')}><strong>{formatNumber(row.coverage?.cards, i18n.language)}</strong></td>
            {sources.map(key => <td key={key} data-label={t('readiness.' + key)}>
              <Counts data={row.coverage?.[key]}/></td>)}
          </tr>
          {open && <tr className="sr-expanded"><td colSpan={10}><Details row={row} year={year}/></td></tr>}
        </React.Fragment>;
      })}</tbody>
    </table>
    {!rows.length && <p className="p-4">{t('invoiceProgress.empty')}</p>}
  </div>;
}

export function SupplierReadinessPage() {
  const { t, i18n } = useTranslation();
  const [params, setParams] = useSearchParams();
  const current = Number(todayDate().slice(0, 4));
  const requested = Number(params.get('year'));
  const year = Number.isInteger(requested) && requested >= 2000 && requested <= current ? requested : current;
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState('all');
  const [refresh, setRefresh] = useState(0);
  const [report, setReport] = useState<SupplierReadinessReport>();
  const [failed, setFailed] = useState(false);
  const access = useSyncExternalStore(subscribeAccess, accessRevision);
  useEffect(() => {
    const controller = new AbortController();
    setReport(undefined);
    setFailed(false);
    supplierReadiness(year, controller.signal).then(result => {
      if (!controller.signal.aborted) setReport(result);
    }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [year, refresh, access]);
  const rows = report?.year === year ? report.items : [];
  const query = search.trim().toLowerCase();
  const visible = rows.filter(row => matches(row, filter) &&
    [row.name, row.code, ...row.aliases].some(name => name?.toLowerCase().includes(query)))
    .sort((a, b) => a.name.localeCompare(b.name, i18n.language));
  const loading = !failed && report?.year !== year;
  return <section className="supplier-readiness">
    <Link to="/suppliers">{t('nav.suppliers')}</Link>
    <header>
      <h1>{t('readiness.title')}</h1>
      <Button variant="secondary" disabled={loading} onClick={() => setRefresh(n => n + 1)} icon={<RefreshCw size={15}/>}>
        {t('common.refresh')}
      </Button>
    </header>
    <div className="sr-controls">
      <input type="search" aria-label={t('invoiceProgress.search')} placeholder={t('invoiceProgress.search')}
        value={search} onChange={event => setSearch(event.target.value)} />
      <select aria-label={t('common.filter')} value={filter} onChange={event => setFilter(event.target.value)}>
        {filters.map(key => <option key={key} value={key}>{t('readiness.filters.' + key)}</option>)}
      </select>
      <label>{t('nav.invoices')} <select aria-label={t('invoiceProgress.year')} value={year}
        onChange={event => setParams({year: event.target.value})}>
        {Array.from({length: current - 1999}, (_, i) => <option key={i}>{current - i}</option>)}
      </select></label>
    </div>
    {failed && <p role="alert">{t('invoiceProgress.failed')}</p>}
    {loading && <p role="status">{t('common.loading')}</p>}
    {report?.year === year && <>
      <div className="sr-summary">
        <span>{t('nav.suppliers')} <strong>{visible.length} / {rows.length}</strong></span>
        <span>{t('readiness.feed')} <strong>{visible.filter(x => x.feed_configured).length}</strong></span>
        <span>{t('readiness.b2b')} <strong>{visible.filter(x => x.b2b_configured).length}</strong></span>
        <span>{t('readiness.parser')} <strong>{visible.filter(x => x.formats?.length).length}</strong></span>
        <span>{t('readiness.parsed')} <strong>{visible.reduce((n, r) => n + (r.invoices?.parsed || 0), 0)}
          {' / '}{visible.reduce((n, r) => n + (r.invoices?.total || 0), 0)}</strong></span>
      </div>
      <p className="sr-muted">{t('readiness.scope')}</p>
      <ReadinessTable rows={visible} year={year}/>
      <p className="sr-muted">{t('readiness.attribution', {
        xtrek: formatNumber(report.unassigned.xtrek, i18n.language),
        biketrek: formatNumber(report.unassigned.biketrek, i18n.language) })}</p>
    </>}
  </section>;
}
