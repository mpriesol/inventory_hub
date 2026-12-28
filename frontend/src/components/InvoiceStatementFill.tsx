import React, { useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { accessRevision } from '../api/access';
import { fillFromStatement, StatementFill } from '../api/invoiceArchive';
import { invoiceDate } from '../pages/invoiceArchiveUi';

export function InvoiceStatementFill({year, code, revision, onSaved}: {
  year: number; code: string; revision: number; onSaved: () => void;
}) {
  const {t, i18n} = useTranslation();
  const [result, setResult] = useState<StatementFill>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const lock = useRef(false);
  async function run(hash?: string) {
    if (lock.current) return;
    const access = accessRevision();
    lock.current = true;
    setBusy(true); setError(false); setResult(undefined);
    try {
      const plan = await fillFromStatement(code, year, revision, hash);
      if (access !== accessRevision()) return;
      setResult(plan);
      if (plan.applied) onSaved();
    } catch {
      if (access === accessRevision()) setError(true);
    } finally { lock.current = false; setBusy(false); }
  }
  return <section>
    <button type="button" disabled={busy} onClick={() => run()}>{t('invoiceProgress.fillPreview')}</button>
    {error && <p role="alert">{t('invoiceProgress.fillError')}</p>}
    {result && (result.applied ? <p role="status">{t('invoiceProgress.fillSaved', {count: result.items.length})}</p> : <>
      {!!result.skipped.length && <p>{t('invoiceProgress.fillSkipped')} · {result.skipped.join(', ')}</p>}
      {!result.items.length ? <p>{t('invoiceProgress.nothing')}</p> : <>
        <p>{t('invoiceProgress.fillHelp')}</p>
        <div className="table-scroll"><table><thead><tr>
          {['invoice_number', 'invoice_date', 'due_date', 'amount', 'currency'].map(key =>
            <th key={key}>{t('invoiceArchive.' + key)}</th>)}
        </tr></thead><tbody>
          {result.items.map(({id, number, restore, changes: c}) => <tr key={id}>
            <td><Link to={'/invoices/' + id}>{number}</Link> {restore && <strong>{t('invoiceProgress.restore')}</strong>}</td>
            <td>{invoiceDate(c.invoice_date || null, i18n.language)}</td>
            <td>{invoiceDate(c.due_date || null, i18n.language)}</td>
            <td>{c.total_with_vat || '—'}</td><td>{c.currency || '—'}</td>
          </tr>)}
        </tbody></table></div>
        <button type="button" className="primary" disabled={busy} onClick={() => run(result.preview_hash)}>
          {t('invoiceProgress.fillApply', {count: result.items.length, restore: result.items.filter(i => i.restore).length})}
        </button>
      </>}
    </>)}
  </section>;
}
