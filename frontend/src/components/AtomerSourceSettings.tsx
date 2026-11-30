import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { accessRevision } from '../api/access';
import { getAtomerAvailabilityOptions, saveAtomerAvailabilityOptions, uploadAtomerAvailabilityAdmin,
  type AtomerAvailabilityConfigure, type AtomerAvailabilityOptions } from '../api/atomerAvailability';
import { Button } from './ui/Button.new';

export function AtomerSourceSettings({ canConfigure }: { canConfigure: boolean }) {
  const { t, i18n } = useTranslation();
  const [options, setOptions] = useState<AtomerAvailabilityOptions | null>(null);
  const [busy, setBusy] = useState(false), [notice, setNotice] = useState(''), [error, setError] = useState('');
  const inFlight = useRef<AbortController | null>(null), adminFileInput = useRef<HTMLInputElement | null>(null);
  const date = (value: string) => new Date(value).toLocaleString(i18n.language);
  const rejected = (e: unknown) => (e as {knownUnapplied?: boolean}).knownUnapplied || (e as {status?: number}).status === 422;
  const [warehouse, setWarehouse] = useState(''), [enabled, setEnabled] = useState(false), [sourceUrl, setSourceUrl] = useState('');
  const [adminUrl, setAdminUrl] = useState(''), [adminComplete, setAdminComplete] = useState(false), [adminFile, setAdminFile] = useState<File | null>(null);
  const [pendingSettings, setPendingSettings] = useState<AtomerAvailabilityConfigure | null>(null);
  const settingsDirty = !!options && (enabled !== options.enabled || warehouse !== (options.warehouse_code || '') || !!sourceUrl || !!adminUrl || adminComplete !== !!options.admin_complete);
  function resetOptions(value: AtomerAvailabilityOptions) { setOptions(value); setWarehouse(value.warehouse_code || ''); setEnabled(value.enabled); setSourceUrl(''); setAdminUrl(''); setAdminComplete(!!value.admin_complete); setPendingSettings(null); }
  async function operation<T>(call: (s: AbortSignal) => Promise<T>, accept: (v: T) => void, fail?: (e: unknown) => void) {
    if (inFlight.current) return;
    const control = new AbortController(), revision = accessRevision();
    inFlight.current = control; setBusy(true); setError('');
    const current = () => !control.signal.aborted && revision === accessRevision();
    try { const result = await call(control.signal); if (current()) accept(result); }
    catch (e) { if (current()) { setError((e as {code?:string}).code || 'request_failed'); fail?.(e); } }
    finally { if (inFlight.current === control) { inFlight.current = null; if (current()) setBusy(false); } }
  }
  useEffect(() => {
    void operation(getAtomerAvailabilityOptions, resetOptions);
    return () => { inFlight.current?.abort(); inFlight.current = null; };
  }, []);
  function saveSettings() {
    if (!options || !warehouse || !canConfigure || inFlight.current) return;
    const body = pendingSettings || { request_id: crypto.randomUUID(), expected_revision: options.revision, enabled, warehouse_code: warehouse,
      admin_complete: adminComplete, ...(sourceUrl.trim() ? { feed_url: sourceUrl.trim() } : {}), ...(adminUrl.trim() ? { admin_export_url: adminUrl.trim() } : {}) };
    setPendingSettings(body);
    operation(() => saveAtomerAvailabilityOptions(body), value => { resetOptions(value); setNotice('settingsSaved'); },
      value => { if (rejected(value)) setPendingSettings(null); });
  }
  function uploadAdmin() {
    if (!adminFile || !canConfigure || inFlight.current) return;
    operation(async signal => { await uploadAtomerAvailabilityAdmin(adminFile, adminComplete); return getAtomerAvailabilityOptions(signal); }, value => { resetOptions(value); setAdminFile(null); if (adminFileInput.current) adminFileInput.current.value = ''; setNotice('adminUploaded'); });
  }
  return <section id="source" className="atomer-panel"><h2>{t('atomerAvailability.settings')}</h2>
    {error && <p role="alert">{t('atomerAvailability.errors.'+error,{defaultValue:t('atomerAvailability.requestFailed')})} <button onClick={() => operation(getAtomerAvailabilityOptions, resetOptions)}>{t('atomerAvailability.refresh')}</button></p>}
    {notice && <p role="status">{t('atomerAvailability.' + notice)}</p>}
    {options && <>            <div className="atomer-fields">
              <label>{t('atomerAvailability.warehouse')}<select value={warehouse} disabled={busy || !canConfigure || !!pendingSettings} data-testid="atomer-warehouse" onChange={event => setWarehouse(event.target.value)}><option value="">{t('atomerAvailability.chooseWarehouse')}</option>{options.warehouses.map(item => <option key={item.code} value={item.code}>{item.name}</option>)}</select></label>
              <label className="atomer-feed-field">{t('atomerAvailability.feedUrl')}<input type="password" autoComplete="new-password" value={sourceUrl} disabled={busy || !canConfigure || !!pendingSettings} data-testid="atomer-feed-url"
                placeholder={t(options.source_configured ? 'atomerAvailability.sourceSaved' : 'atomerAvailability.sourcePlaceholder')} onChange={event => setSourceUrl(event.target.value)} /></label>
              <label className="atomer-check-label"><input type="checkbox" checked={enabled} disabled={busy || !canConfigure || !!pendingSettings} data-testid="atomer-enabled" onChange={event => setEnabled(event.target.checked)} />{t('atomerAvailability.daily')}</label>
              <label className="atomer-feed-field">{t('atomerAvailability.adminUrl')}<input type="password" autoComplete="new-password" value={adminUrl} disabled={busy || !canConfigure || !!pendingSettings} data-testid="atomer-admin-url"
                placeholder={t(options.admin_source_configured ? 'atomerAvailability.sourceSaved' : 'atomerAvailability.sourcePlaceholder')} onChange={event => setAdminUrl(event.target.value)} /></label>
              <label className="atomer-check-label"><input type="checkbox" checked={adminComplete} disabled={busy || !canConfigure || !!pendingSettings} data-testid="atomer-admin-complete" onChange={event => setAdminComplete(event.target.checked)} />{t('atomerAvailability.adminComplete')}</label>
              <Button variant="secondary" disabled={busy || !canConfigure || !warehouse || !settingsDirty} onClick={saveSettings} data-testid="atomer-save-settings">{t('atomerAvailability.saveSettings')}</Button>
              {(settingsDirty || pendingSettings) && <Button variant="secondary" disabled={busy} onClick={() => operation(getAtomerAvailabilityOptions, resetOptions)} data-testid="atomer-reset-settings">{t('atomerAvailability.resetSettings')}</Button>}
            </div>{pendingSettings && !busy && <p className="atomer-notice">{t('atomerAvailability.settingsUncertain')}</p>}
            {canConfigure && <><p className="atomer-muted">{t('atomerAvailability.adminSourceHelp')}</p>{options.admin_upload && <p className={options.admin_upload.fresh ? 'atomer-muted' : 'atomer-notice'}>{t('atomerAvailability.adminUploadDate', { date: date(options.admin_upload.imported_at) })} {!options.admin_upload.fresh && t('atomerAvailability.adminUploadStale')}</p>}<div className="atomer-fields"><label>{t('atomerAvailability.adminFile')}<input ref={adminFileInput} type="file" accept=".csv,text/csv" disabled={busy || !!pendingSettings} data-testid="atomer-admin-file" onChange={event => setAdminFile(event.target.files?.[0] || null)} /></label><Button variant="secondary" disabled={busy || !!pendingSettings || !adminFile} onClick={uploadAdmin} data-testid="atomer-upload-admin">{t('atomerAvailability.uploadAdmin')}</Button></div></>}
            {!canConfigure && <p className="atomer-muted">{t('atomerAvailability.adminRequired')}</p>}
</>}
  </section>;
}
