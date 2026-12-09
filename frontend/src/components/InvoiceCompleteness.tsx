import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { compareInvoiceChecklist, previewInvoiceChecklist, registerChecklist, InvoiceSupplierOption, InvoiceChecklistResult, InvoiceChecklistRow } from '../api/invoiceArchive';
import { invoiceDate, invoiceError, invoiceMoney } from '../pages/invoiceArchiveUi';
import { todayDate } from '../utils/format';

export function InvoiceCompleteness({ from, to, suppliers, initialSupplier, onSaved }: {
  from: string; to: string; suppliers: InvoiceSupplierOption[]; initialSupplier: string; onSaved: () => void;
}) {
  const { t, i18n } = useTranslation();
  const label = (key: string) => t(`invoiceArchive.completeness.${key}`);
  const [dateFrom, setDateFrom] = useState(from || todayDate().slice(0, 4) + '-01-01');
  const [dateTo, setDateTo] = useState(to || todayDate());
  const [supplier, setSupplier] = useState(initialSupplier);
  const [pasted, setPasted] = useState('');
  const [created, setCreated] = useState<number | null>(null);
  const [manual, setManual] = useState<InvoiceChecklistRow>({
    row: 1, issuer: '', number: '', invoice_date: todayDate(), due_date: '', document_type: 'invoice',
    amount: '', currency: null, paid: null, issue: null
  });
  const [file, setFile] = useState<File | null>(null);
  const [rows, setRows] = useState<InvoiceChecklistRow[]>([]);
  const [report, setReport] = useState<InvoiceChecklistResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function preview() {
    if ((!file && !pasted.trim()) || busy) return;
    setBusy(true); setRows([]); setReport(null); setError('');
    try {
      const input = pasted.trim() ? new File([pasted], 'checklist.txt', {type:'text/plain'}) : file!;
      const value = await previewInvoiceChecklist(input, supplier);
      if (value.text) setPasted(value.text);
      setRows(value.rows); setCreated(null);
    }
    catch (reason) { setError(invoiceError(reason, label('failed'))); }
    finally { setBusy(false); }
  }
  async function compare() {
    if (!rows.length || busy || !dateFrom || !dateTo || dateFrom > dateTo) return;
    setBusy(true); setReport(null); setError('');
    try { setReport(await compareInvoiceChecklist(dateFrom, dateTo, rows, supplier || undefined)); }
    catch (reason) { setError(invoiceError(reason, label('failed'))); }
    finally { setBusy(false); }
  }

  async function save(manualEntry = false) {
    if (busy || !supplier) return;
    setBusy(true); setError(''); setCreated(null);
    try {
      const submitted = manualEntry ? [{...manual, issuer:supplier, due_date:manual.due_date || null, currency:manual.currency || null,
        amount:manual.amount?.replace(',', '.') || null,
        paid:manual.paid?.replace(',', '.') || null}] : rows;
      const start = manualEntry ? manual.invoice_date! : dateFrom;
      const result = await registerChecklist(start, manualEntry ? start : dateTo, submitted, supplier);
      setReport(result); setCreated(result.created.length); onSaved();
    } catch (reason) { setError(invoiceError(reason, label('failed'))); }
    finally { setBusy(false); }
  }

  function table(items: InvoiceChecklistRow[]) {
    return <div className="table-scroll"><table>
      <thead><tr>{['row', 'issuer', 'number', 'date', 'due', 'type', 'amount', 'paid', 'reason'].map(key => <th scope="col" key={key}>{label(key)}</th>)}</tr></thead>
      <tbody>{items.map(row => <tr key={row.row}>
        <td>{row.row}</td><td>{row.issuer || '—'}</td>
        <td>{row.invoice_id ? <Link to={`/invoices/${row.invoice_id}`}>{row.number}</Link> : row.number || '—'}</td>
        <td>{invoiceDate(row.invoice_date, i18n.language)}</td><td>{invoiceDate(row.due_date, i18n.language)}</td><td>{t(`invoiceArchive.documentType.${row.document_type || 'invoice'}`)}</td><td>{invoiceMoney(row.amount, row.currency, i18n.language)}</td>
        <td>{invoiceMoney(row.paid, row.currency, i18n.language)}</td><td>{row.issue ? label(`issues.${row.issue}`) : '—'}{row.issue === 'unreadable' && row.raw && <small className="secondary">{row.raw}</small>}</td>
      </tr>)}</tbody>
    </table></div>;
  }

  return <section className="panel">
    <h2>{label('title')}</h2><p className="small muted">{label('help')}</p>
    <fieldset disabled={busy}><label>{t('invoiceArchive.supplier')}<select value={supplier} onChange={event => {
      setSupplier(event.target.value); setRows([]); setReport(null); setCreated(null);
    }}><option value="">{t('invoiceArchive.allSuppliers')}</option>{suppliers.map(s => <option key={s.code} value={s.code}>{s.name}</option>)}</select></label>
    <details><summary>{label('manual')}</summary><form onSubmit={event => {event.preventDefault(); void save(true);}}>
      <div className="fields">{(['number','invoice_date','due_date','amount','currency','paid'] as const).map(field =>
        <label key={field}>{label(field)}<input type={field.endsWith('date') ? 'date' : 'text'} required={field === 'number' || field === 'invoice_date' || (field === 'currency' && !!manual.amount)}
          maxLength={field === 'currency' ? 3 : undefined} value={manual[field] || ''} onChange={e =>
            setManual({...manual, [field]:field === 'currency' ? e.target.value.toUpperCase() : e.target.value})}/></label>)}
      <label>{label('type')}<select value={manual.document_type} onChange={e => setManual({...manual, document_type:e.target.value as 'invoice' | 'credit_note'})}>
        {(['invoice','credit_note'] as const).map(kind => <option key={kind} value={kind}>{t(`invoiceArchive.documentType.${kind}`)}</option>)}</select></label></div>
      <button disabled={!supplier}>{label('manualSave')}</button></form></details>
    <div className="fields">
      <label>{t('invoiceArchive.date_from')}<input type="date" value={dateFrom} onChange={event => { setDateFrom(event.target.value); setReport(null); }} /></label>
      <label>{t('invoiceArchive.date_to')}<input type="date" value={dateTo} onChange={event => { setDateTo(event.target.value); setReport(null); }} /></label>
      <label>{label('file')}<input type="file" accept=".csv,.tsv,.txt,.xls,.xlsx,.pdf,.png,.jpeg,.jpg,.webp" onChange={event => { setFile(event.target.files?.[0] || null); setPasted(''); setReport(null); setRows([]); setCreated(null); }} /></label>
    </div><label>{label('pasted')}<textarea value={pasted} onChange={e => {
      setPasted(e.target.value); setRows([]); setReport(null); setCreated(null);
    }} placeholder={label('textExample')}/></label><div className="actions">
      <button type="button" disabled={!file && !pasted.trim()} onClick={preview}>{label('preview')}</button>
      <button type="button" className="primary" disabled={!rows.length || !dateFrom || !dateTo || dateFrom > dateTo} onClick={compare}>{label('compare')}</button>
      {report && !!report.missing.length && <button type="button" disabled={!supplier} onClick={() => save()}>{label('register')} ({report.missing.length})</button>}
    </div></fieldset>
    {created !== null && <p role="status">{label('created')} {created}</p>}
    {busy && <p role="status">{t('common.loading')}</p>}
    {error && <p role="alert">{error}</p>}
    {!report && !!rows.length && <section><h3>{label('preview')}</h3>{table(rows)}</section>}
    {report && (['found', 'missing', 'review'] as const).map(group => <details key={group} open>
      <summary>{label(group)} ({report[group].length})</summary>{!!report[group].length && table(report[group])}
    </details>)}
  </section>;
}
