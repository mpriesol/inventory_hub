import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { uploadAtomerAvailabilityAdmin } from '../api/atomerAvailability';
import { accessRevision } from '../api/access';
import { Button } from './ui/Button.new';

const catalogUrl = 'https://www.atomer.com/admin/index.php?modul=eshop-tovar-kategorie';

interface Props {
  canUpload: boolean;
  disabled?: boolean;
  onSaved: () => void;
  withPreview?: boolean;
  configured?: boolean;
}

export function AtomerCatalogSource({ canUpload, disabled, onSaved, withPreview, configured }: Props) {
  const { t } = useTranslation();
  const [file, setFile] = useState<File | null>(null);
  const [complete, setComplete] = useState(false);
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const request = useRef<AbortController | null>(null);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => () => { request.current?.abort(); }, []);

  async function submit() {
    if (!file || !canUpload || disabled || request.current) return;
    const revision = accessRevision(), controller = new AbortController();
    request.current = controller;
    setBusy(true); setError('');
    const current = () => !controller.signal.aborted && revision === accessRevision();
    try {
      await uploadAtomerAvailabilityAdmin(file, complete, controller.signal);
      if (current()) {
        if (input.current) input.current.value = '';
        setFile(null); setComplete(false); onSaved();
      }
    } catch (e) {
      if (current()) setError((e as {code?: string}).code || 'request_failed');
    } finally {
      request.current = null;
      if (current()) setBusy(false);
    }
  }

  return <section className="xtrek-catalog-source" data-testid="atomer-catalog-guide">
    <p>{t('xtrek.catalogPurpose')}</p>
    <ol>
      <li><a href={catalogUrl} target="_blank" rel="noopener noreferrer">{t('xtrek.catalogOpen')}</a></li>
      <li>{t('xtrek.catalogExportStep')}</li>
      {!configured && <li>{t(canUpload ? 'xtrek.catalogUploadStep' : 'xtrek.catalogHandoff')}</li>}
    </ol>
    {configured && <p>{t('xtrek.catalogConfiguredFix')} {canUpload && <Link to="/settings/connections/atomer#source">{t('xtrek.catalogConnection')}</Link>}</p>}
    {canUpload && !configured && <form onSubmit={e => { e.preventDefault(); void submit(); }} className="xtrek-catalog-upload">
      <label>{t('atomerAvailability.adminFile')}<input ref={input} type="file" accept=".csv,text/csv"
        disabled={busy || disabled} data-testid="atomer-admin-file" onChange={e => { setFile(e.target.files?.[0] || null); setComplete(false); setError(''); }} /></label>
      {file && <label className="atomer-check-label"><input type="checkbox" checked={complete} disabled={busy || disabled}
        onChange={e => setComplete(e.target.checked)} data-testid="atomer-file-complete" />{t('xtrek.catalogAll')}</label>}
      {error && <p role="alert">{t('atomerAvailability.errors.' + error, {defaultValue:t('atomerAvailability.requestFailed')})}</p>}
      <Button type="submit" disabled={!file || busy || disabled} loading={busy} data-testid="atomer-upload-admin">
        {t(withPreview ? 'xtrek.catalogUploadPreview' : 'atomerAvailability.uploadAdmin')}</Button>
    </form>}
  </section>;
}

export function AtomerDialog({ title, close, children, closeTestId }: {
  title: string; close: () => void; children: React.ReactNode; closeTestId?: string;
}) {
  const { t } = useTranslation();
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    const opener = document.activeElement;
    if (typeof element.showModal === 'function') element.showModal();
    else element.setAttribute('open', '');
    return () => {
      element.close?.();
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, []);
  return <dialog ref={dialog} aria-label={title} className="xtrek-catalog-dialog" onCancel={close}>
    <div className="atomer-heading"><h2>{title}</h2>
      <Button type="button" variant="ghost" data-testid={closeTestId} onClick={close}>{t('common.close')}</Button></div>
    {children}
  </dialog>;
}

export function AtomerCatalogDialog({ close, ...props }: Props & { close: () => void }) {
  const { t } = useTranslation();
  return <AtomerDialog title={t('xtrek.catalogTitle')} close={close} closeTestId="atomer-close-catalog">
    <AtomerCatalogSource {...props} />
  </AtomerDialog>;
}
