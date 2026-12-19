import React, { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { compareOutdoorDetails, saveOutdoorDetails, TotalOutdoorPreview, TotalOutdoorReceipt } from '../api/invoiceArchive';

export function InvoiceOutdoorEvidence({ year }: { year: number }) {
  const { t } = useTranslation();
  const [file, setFile] = useState<File>();
  const [report, setReport] = useState<TotalOutdoorPreview & { detail: string }>();
  const [selected, setSelected] = useState<string[]>([]);
  const [receipt, setReceipt] = useState<TotalOutdoorReceipt>();
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState('');
  async function preview() {
    if (!file || busy) return;
    setBusy(true); setIssue(''); setSelected([]); setReport(undefined);
    try {
      if (!file.size || file.size > 600000) throw Error();
      const detail = await file.text();
      setReport({ ...await compareOutdoorDetails(year, detail), detail });
    } catch { setIssue('invoiceProgress.b2bError'); } finally { setBusy(false); }
  }
  async function submit() {
    if (!report || busy || receipt || issue) return;
    setBusy(true);
    try { setReceipt(await saveOutdoorDetails(year, report.detail, report.preview_hash, selected)); }
    catch { setIssue('invoiceProgress.b2bCheck'); } finally { setBusy(false); }
  }
  return <details>
    <summary>{t('invoiceProgress.b2bDetail')}</summary>
    <p>{t('invoiceProgress.b2bHelp')}</p>
    <div className="actions">
      <label>{t('invoiceProgress.b2bFile')}<input data-testid="outdoor-tsv" type="file" accept=".tsv,.txt" disabled={busy}
        onChange={event => {
          setFile(event.target.files?.[0]); setSelected([]); setReport(undefined); setReceipt(undefined); setIssue('');
        }}/></label>
      <button type="button" onClick={preview} disabled={!file || busy || !!receipt} data-testid="outdoor-preview">
        {t('invoiceProgress.b2bCompare')}</button>
    </div>
    {issue && <p role="alert">{t(issue)}</p>}
    {busy && <p role="status">{t('common.loading')}</p>}
    {receipt ? <p role="status" data-testid="outdoor-saved">{t('invoiceProgress.b2bSaved', { ...receipt })}</p>
      : report && <>
        <p>{t('invoiceProgress.b2bResult', { matched: report.matched, total: report.total, skipped: report.total - report.matched })}</p>
        <p>{t('invoiceProgress.b2bScope')}</p>
        <fieldset disabled={busy || !!issue}>
          {!!report.items.length && <label className="check"><input type="checkbox" checked={selected.length === report.items.length}
            onChange={e => setSelected(e.target.checked ? report.items.map(r => r.code) : [])}/>{t('invoiceProgress.b2bSelect')}</label>}
          {report.items.map(r => <label key={r.code} className="check">
            <input type="checkbox" aria-label={r.code} checked={selected.includes(r.code)}
              onChange={e => setSelected(e.target.checked ? [...selected,r.code] : selected.filter(code => code !== r.code))}/>
            <span>{r.brand} · {r.code} · {r.name} · EAN {r.ean} · {r.count}×<br/><strong>{r.hub_sku}</strong> · {r.hub_name}</span>
          </label>)}
          <button type="button" disabled={!report.matched} className="primary" data-testid="outdoor-apply" onClick={submit}>
            {t('invoiceProgress.b2bApply', { matched: report.matched, cards: selected.length })}</button>
        </fieldset>
      </>}
  </details>;
}
