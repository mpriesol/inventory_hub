import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useSearchParams } from 'react-router-dom';
import { hubUser } from '../api/access';
import { loadReport, publishReport, Snapshot } from '../api/unlinkedReport';

export function UnlinkedReport() {
  const { t } = useTranslation();
  const [params] = useSearchParams();
  const [report, setReport] = useState<Snapshot>();
  const [error, setError] = useState('');
  const [file, setFile] = useState<File>();
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    loadReport(controller.signal).then(result => {
      if (!controller.signal.aborted) setReport(result);
    }).catch(() => {
      if (!controller.signal.aborted) setError('unlinkedReport.error');
    });
    return () => controller.abort();
  }, []);

  if (error) return <p role="alert" className="p-6">{t(error)}</p>;
  if (!report) return <p role="status">{t('common.loading')}</p>;

  // Only an explicit administrator link opens the replacement form.
  if (params.get('aktualizovat') === '1' && hubUser()?.role === 'admin') {
    async function publish() {
      if (!file || !report || saving) return;
      setSaving(true);
      try {
        await publishReport(file, report.revision);
        window.location.replace('/neprepojene');
      } catch (e) {
        const status = (e as {status?: number}).status;
        setError(status === 409 ? 'unlinkedReport.changed' :
          status === 422 || status === 413 ? 'unlinkedReport.invalid' : 'unlinkedReport.error');
      }
    }
    return <main className="mx-auto max-w-xl p-8 space-y-4">
      <h1 className="text-xl font-semibold">{t('unlinkedReport.title')}</h1>
      <p className="break-all">{t('unlinkedReport.version')} {report.html ? report.revision : t('unlinkedReport.empty')}</p>
      <label className="block">{t('unlinkedReport.file')}
        <input type="file" accept=".html" className="block my-2" disabled={saving}
          onChange={event => setFile(event.target.files?.[0])} />
      </label>
      <button className="bg-slate-800 text-white px-4 py-2 rounded disabled:opacity-50"
        disabled={!file || saving} onClick={publish}>{t('unlinkedReport.publish')}</button>
    </main>;
  }
  if (!report.html) return <p role="status" className="p-6">{t('unlinkedReport.empty')}</p>;

  // A separate opaque origin: the renderer cannot read the Hub session or its parent.
  const policy = `default-src 'none'; script-src 'sha256-${report.scriptHash}'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'`;
  const html = report.html.replace('<head>', `<head><meta http-equiv="Content-Security-Policy" content="${policy}">`);
  return <iframe title={t('unlinkedReport.title')} className="fixed inset-0 w-full h-full border-0"
    referrerPolicy="no-referrer" sandbox="allow-scripts allow-downloads allow-popups allow-popups-to-escape-sandbox"
    srcDoc={html} />;
}
