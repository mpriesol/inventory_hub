import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { ChevronDown, ChevronRight, Plus } from 'lucide-react';
import { hubUser } from '../api/access';
import { addProgressNames, invoiceProgress, InvoiceSupplierOption, ProgressDocument, SupplierProgress } from '../api/invoiceArchive';
import { invoiceDate } from '../pages/invoiceArchiveUi';
import { todayDate } from '../utils/format';
import { InvoiceCompleteness } from './InvoiceCompleteness';
import { InvoiceStatementFill } from './InvoiceStatementFill';
import { InvoiceOutdoorEvidence } from './InvoiceOutdoorEvidence';
import './invoiceProgress.css';

const summarize = (item: SupplierProgress) => {
  const active = item.documents.filter(d => d.date && !d.archived);
  const gaps = active.filter(d => d.state !== 'available');
  const archived = item.documents.filter(d => d.date && d.archived);
  const undated = item.documents.filter(d => !d.date);
  const copies = item.documents.filter(d => d.possible_copy);
  const extra = active.filter(d => item.check?.extra.includes(d.id));
  const pending = archived.length || undated.length || copies.length || extra.length || item.check?.review.length ||
    (item.evidence && ('unlinked' in item.evidence ? item.evidence.unlinked : true)) || item.card === 'error';
  return {item, active, gaps, archived, undated, copies, extra, pending: !!pending};
};
type Summary = ReturnType<typeof summarize>;

function Breakdown({docs}: {docs: ProgressDocument[]}) {
  const {t} = useTranslation();
  return <div className="actions">{['withLines', 'originalOnly', 'linesOnly', 'headerOnly'].map(state =>
    <span key={state} className="small">{t('invoiceArchive.completeness.' + state)} <strong>{docs.filter(d => d.evidence_state === state).length}</strong></span>)}</div>;
}

function DocumentLinks({ docs, title }: { docs: ProgressDocument[]; title: string }) {
  const { t } = useTranslation();
  if (!docs.length) return null;
  return <div className="progress-docs"><strong>{title} ({docs.length})</strong>
    <div>{docs.map(doc => <Link key={doc.id} to={'/invoices/' + doc.id}>
      {doc.number || '#' + doc.id}
      {doc.evidence_state && ' · ' + t('invoiceArchive.completeness.' + doc.evidence_state)}
      {doc.credit && ' · ' + t('invoiceArchive.documentType.credit_note')}
      {!doc.date && doc.archived && ' · ' + t('invoiceProgress.archived')}
      {doc.state === 'unavailable' && ' · ' + t('invoiceProgress.unavailable')}
      {doc.possible_copy && ' · ' + t('invoiceProgress.copy')}
    </Link>)}</div></div>;
}

function Detail({ row, year, onSaved }: {row: Summary; year: number; onSaved: () => void}) {
  const { t, i18n } = useTranslation();
  const {item, active, gaps, archived, undated, extra} = row;
  const {check, evidence} = item;
  const today = todayDate();
  const dateTo = today.startsWith(String(year)) ? today : year + '-12-31';
  const base = '/invoices?direction=purchase&supplier_code=' + encodeURIComponent(item.code || '');
  return <div className="progress-detail">
    <div className="actions">
      {item.code && <Link to={base + '&date_from=' + year + '-01-01&date_to=' + year + '-12-31'}>{t('invoiceProgress.openYear')}</Link>}
      {item.code && <Link to={base + '&include_archived=true'}>{t('invoiceProgress.allYears')}</Link>}
      {item.code && ['active','inactive'].includes(item.card) && <Link to={'/suppliers?edit=' + encodeURIComponent(item.code)}>{t('invoiceProgress.openCard')}</Link>}
      {!!item.aliases.length && <span className="muted">{item.aliases.join(' · ')}</span>}
    </div>
    <span>{t('invoiceProgress.details', {invoices: active.filter(d => !d.credit).length,
      credits: active.filter(d => d.credit).length, originals: active.length - gaps.length})}</span>
    {check && <strong>{t('invoiceProgress.checked', {source: t('invoiceProgress.sources.' + check.source),
      date: invoiceDate(check.through, i18n.language), found: check.found, expected: check.expected})}</strong>}
    {!!check?.missing.length && <div><strong>{t('invoiceProgress.missing')} </strong>{check.missing.join(', ')}</div>}
    {!!check?.review.length && <div><strong>{t('invoiceProgress.review')} </strong>{check.review.map(x =>
      x.number + ' (' + t('invoiceArchive.completeness.issues.' + x.reason, {defaultValue: x.reason}) + ')').join(', ')}</div>}
    <Breakdown docs={active} />
    <DocumentLinks docs={active.filter(d => d.evidence_state === 'originalOnly')} title={t('invoiceArchive.completeness.originalOnly')} />
    <DocumentLinks docs={gaps} title={t('invoiceProgress.gaps')} />
    <DocumentLinks docs={extra} title={t('invoiceProgress.extra')} />
    <DocumentLinks docs={archived} title={t('invoiceProgress.archiveYear')} />
    <DocumentLinks docs={undated} title={t('invoiceProgress.undated')} />
    {evidence?.error ? <div role="alert">{t('invoiceProgress.fileError')}</div> :
      evidence && 'csv' in evidence && (evidence.csv > 0 || evidence.unlinked > 0) && <div className="muted">
        {t('invoiceProgress.csv', {files: evidence.csv, other: evidence.unlinked})}
        {!!evidence.numbers.length && <div>{evidence.numbers.join(', ')}</div>}
      </div>}
    {item.card === 'pending' && <p className="muted">{t('invoiceProgress.pendingHelp')}</p>}
    <details><summary>{t(check ? 'invoiceProgress.update' : 'invoiceProgress.compare')}</summary>
      <InvoiceCompleteness progress={item} from={year + '-01-01'} to={dateTo} suppliers={[]}
        initialSupplier={item.code || ''} onSaved={onSaved} />
    </details>
    {check?.source === 'b2b' && item.code && item.code !== 'vavrys' && !item.service && (!hubUser() || hubUser()?.role === 'admin')
      && <InvoiceStatementFill key={item.code + '/' + year + '/' + check.revision} year={year} code={item.code}
        revision={check.revision} onSaved={onSaved} />}
    {item.code === 'total-outdoor' && !item.service && (!hubUser() || hubUser()?.role === 'admin')
      && <InvoiceOutdoorEvidence year={year} key={year}/>}
  </div>;
}

function AddNames({service, onSaved}: {service: boolean; onSaved: () => void}) {
  const { t } = useTranslation();
  const [lines, setLines] = useState('');
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState('');
  async function save() {
    if (!lines.trim() || busy) return;
    const names = lines.split(/\r?\n/).map(x => x.trim()).filter(Boolean).map(line => {
      const [name, code, ...aliases] = line.split('|').map(v => v.trim());
      return {name, code: code || null, aliases: aliases.filter(Boolean)};
    });
    if (/[\t@=]|:\/\//.test(lines) || names.some(row => !row.name || (service && row.code))) {
      setStatus('namesError'); return;
    }
    setBusy(true); setStatus('');
    try {
      await addProgressNames(service ? 'service' : 'goods', names);
      setStatus('added'); setLines(''); onSaved();
    } catch { setStatus('namesError'); }
    finally { setBusy(false); }
  }
  return <fieldset className="progress-add" disabled={busy}>
    <label>{t('invoiceProgress.namesHelp')}
      <textarea data-testid="progress-names" rows={5} value={lines} onChange={event => {
        setLines(event.target.value); setStatus('');
      }} /></label>
    {!service && <p className="small muted">{t('invoiceProgress.linkHelp')}</p>}
    <button className="primary" type="button" data-testid="progress-names-save" disabled={!lines.trim()} onClick={save}>
      {t(service ? 'invoiceProgress.addServices' : 'invoiceProgress.addGoods')}</button>
    {status && <p role={status === 'added' ? 'status' : 'alert'}>{t('invoiceProgress.' + status)}</p>}
  </fieldset>;
}

export function InvoiceProgress({year, changeYear, refresh, ...legacy}: {
  year: number; changeYear: (year: number) => void; refresh: number; from: string; to: string;
  suppliers: InvoiceSupplierOption[]; initialSupplier: string; onSaved: () => void;
}) {
  const { t, i18n } = useTranslation();
  const [service, setService] = useState(false);
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState('all');
  const [adding, setAdding] = useState(false);
  const [selected, setSelected] = useState('');
  const [report, setReport] = useState<{year: number; rows: Summary[]}>();
  const [failure, setFailure] = useState(false);
  const [busy, setBusy] = useState(true);
  const current = Number(todayDate().slice(0, 4));
  useEffect(() => {
    const controller = new AbortController();
    setBusy(true); setFailure(false);
    invoiceProgress(year, controller.signal).then(result => {
      if (!controller.signal.aborted) setReport({year: result.year, rows: result.items.map(summarize)});
    }).catch(() => { if (!controller.signal.aborted) setFailure(true); })
      .finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [year, refresh]);
  const rows = report?.year === year && !failure ? report.rows.filter(row => row.item.service === service) : [];
  const visible = rows.filter(({item, gaps, pending}) =>
    [item.name, item.code, ...item.aliases].some(v => v?.toLowerCase().includes(search.trim().toLowerCase())) &&
    (filter === 'all' || (filter === 'files' && gaps.length) || (filter === 'lists' && !item.check) ||
      (filter === 'missing' && item.check?.missing.length) || (filter === 'review' && pending) ||
      (filter === 'cards' && item.card === 'pending')))
    .sort((a,b) => b.active.length - a.active.length || Number(b.pending) - Number(a.pending) ||
      a.item.name.localeCompare(b.item.name, i18n.language));
  return <section className="panel invoice-progress" data-testid="invoice-progress">
    <div className="toolbar">
      <h2>{t('invoiceProgress.title')}</h2>
      <select data-testid="progress-year" aria-label={t('invoiceProgress.year')} value={year}
        onChange={event => { setSelected(''); changeYear(Number(event.target.value)); }}>
        {Array.from({length: current - 1999}, (_, i) => <option key={i}>{current - i}</option>)}
      </select>
      <input type="search" data-testid="progress-search" aria-label={t('invoiceProgress.search')}
        placeholder={t('invoiceProgress.search')} value={search} onChange={event => setSearch(event.target.value)} />
      <select aria-label={t('invoiceProgress.filter')} value={filter} onChange={event => setFilter(event.target.value)}>
        {['all','files','missing','review','lists', ...(!service ? ['cards'] : [])].map(f =>
          <option value={f} key={f}>{t('invoiceProgress.filterBy.' + f)}</option>)}
      </select>
      <label className="check"><input type="checkbox" data-testid="progress-service" checked={service}
        onChange={event => { setService(event.target.checked); setFilter('all'); setSearch(''); setSelected(''); setAdding(false); }} />
        {t('invoiceProgress.services')}</label>
      {(!hubUser() || hubUser()?.role === 'admin') && <button type="button" aria-expanded={adding}
        data-testid="progress-add" onClick={() => setAdding(!adding)}><Plus size={15} />{t('invoiceProgress.names')}</button>}
    </div>
    {adding && <AddNames service={service} onSaved={legacy.onSaved} />}
    {failure && <p role="alert" className="notice error">{t('invoiceProgress.failed')}</p>}
    {busy && <p role="status">{t('common.loading')}</p>}
    {report?.year === year && !failure && <>
      <p className="small muted">{t('invoiceProgress.summary', {shown: visible.length, total: rows.length,
        documents: visible.reduce((n,r) => n + r.active.length,0), files: visible.reduce((n,r) => n + r.gaps.length,0),
        checked: visible.filter(r => r.item.check).length})}</p>
      <Breakdown docs={visible.flatMap(r => r.active)} />
      <div className="table-scroll progress-table">
        <table><thead><tr>{['supplier','card','documents','gaps','archiveYear','undated','missing','lastCheck'].map((col,i) =>
          <th key={col} scope="col" className={i >= 2 && i <= 5 ? 'amount' : ''}>{t('invoiceProgress.' + col)}</th>)}</tr></thead>
          <tbody>{visible.map(row => {
            const {item, active, gaps, archived, undated} = row;
            const {check, subject} = item;
            const open = selected === subject;
            const toggle = () => setSelected(open ? '' : subject);
            return <React.Fragment key={subject}>
              <tr className="progress-row" data-open={open} onClick={toggle}>
                <td><button className="quiet" type="button" aria-expanded={open} onClick={e => { e.stopPropagation(); toggle(); }}>
                  {open ? <ChevronDown size={15} /> : <ChevronRight size={15} />}{item.name}</button></td>
                <td><span className={'badge ' + (item.card === 'active' ? 'paid' : item.card === 'error' ? 'overdue' : '')}>
                  {t('invoiceProgress.states.' + item.card)}</span></td>
                <td className="amount"><strong>{active.length}</strong></td>
                <td className="amount">{gaps.length ? <span className="badge overdue">{gaps.length}</span> : active.length ? 0 : '—'}</td>
                <td className="amount">{archived.length || '—'}</td>
                <td className="amount">{undated.length || '—'}</td>
                <td>{!check ? <span className="muted">{t('invoiceProgress.noList')}</span>
                  : check.missing.length ? <><span className="badge overdue">{check.missing.length}</span>
                    <small className="secondary">{check.missing.slice(0, 2).join(', ')}{check.missing.length > 2 && ' …'}</small></>
                    : <span>{check.review.length ? '—' : '0'}</span>}
                  {row.pending && <small className="secondary">{t('invoiceProgress.review')}</small>}
                </td>
                <td>{check ? <>{invoiceDate(check.checked, i18n.language)}<small className="secondary">
                  {t('invoiceProgress.through', {date: invoiceDate(check.through, i18n.language)})}</small></> : '—'}</td>
              </tr>
              {open && <tr><td colSpan={8}><Detail key={year} row={row} year={year} onSaved={legacy.onSaved} /></td></tr>}
            </React.Fragment>;
          })}</tbody></table>
        {!visible.length && <p className="empty">{t('invoiceProgress.empty')}</p>}
      </div>
      <p className="small muted">{t('invoiceProgress.scope')}</p>
    </>}
    {!service && <details className="progress-legacy"><summary>{t('invoiceProgress.legacy')}</summary>
      <InvoiceCompleteness {...legacy} />
    </details>}
  </section>;
}
