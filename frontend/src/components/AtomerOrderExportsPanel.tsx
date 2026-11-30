import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { accessRevision, hubUser } from '../api/access';
import {
  downloadOrderExport, listOrderExports, queueOrderExport, readOrderExportSettings, updateOrderExportCredentials,
  updateOrderExportSchedule, type OrderExportRequest, type OrderExportRun, type OrderExportSettings,
  type OrderExportTrigger, type OrderExportWindow,
} from '../api/atomerOrderExports';
import { AtomerOrderItems } from './AtomerOrderItems';
import { Button } from './ui/Button.new';

const activeRun = (row: OrderExportRun) => ['queued', 'fetching'].includes(row.status);

function savedOrderRequest(key: string, receipt?: string): OrderExportRequest | null {
  try {
    const body = JSON.parse(sessionStorage.getItem(key) || 'null');
    if (!body || !/^[a-f0-9-]{36}$/i.test(body.request_id) || !['today', 'since_checkpoint'].includes(body.window)) return null;
    if (body.trigger === 'manual') return !body.receipt_run_id && !receipt ? body : null;
    return ['before_import', 'after_import'].includes(body.trigger) && body.window === 'since_checkpoint' && body.receipt_run_id === receipt ? body : null;
  } catch { return null; }
}

export function AtomerOrderExportsPanel({ admin, receiptRunId, configure = false }: { admin: boolean; receiptRunId?: string; configure?: boolean }) {
  const { t, i18n } = useTranslation();
  const label = (key: string, values = {}) => t('atomerOrders.' + key, values);
  const date = (value: string) => new Date(value).toLocaleString(i18n.language, { timeZone: 'Europe/Bratislava' });
  const [settings, setSettings] = useState<OrderExportSettings | null>(null);
  const [runs, setRuns] = useState<OrderExportRun[]>([]);
  const [review, setReview] = useState<{ id: string; compare: boolean } | null>(null);
  function toggleReview(id: string, compare: boolean) {
    setReview(old => old?.id === id && old.compare === compare ? null : { id, compare });
  }
  const pendingKey = 'hub.atomer-orders.pending.' + (hubUser()?.id ?? 'token') + '.' + (receiptRunId ?? 'all');
  const [uncertain, setUncertain] = useState<OrderExportRequest | null>(() => savedOrderRequest(pendingKey, receiptRunId));
  const unconfirmed = useRef(uncertain);
  function rememberRequest(body: OrderExportRequest | null) {
    unconfirmed.current = body;
    setUncertain(body);
    try { if (body) sessionStorage.setItem(pendingKey, JSON.stringify(body)); else sessionStorage.removeItem(pendingKey); }
    catch { /* Keep recovery in memory when tab storage is unavailable. */ }
  }
  const [username, setUsername] = useState(''), [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('');
  const current = useRef<AbortController | null>(null), mounted = useRef(false);

  async function perform(action: (signal: AbortSignal) => Promise<void>, fallback = 'failed') {
    if (!mounted.current || current.current) return;
    const controller = new AbortController();
    current.current = controller; setBusy(true); setError('');
    try { await action(controller.signal); }
    catch (failure) {
      if (!controller.signal.aborted) {
        const code = (failure as { code?: string }).code;
        setError(code && i18n.exists('atomerOrders.errors.' + code) ? 'errors.' + code : fallback);
      }
    }
    finally {
      if (current.current === controller) { current.current = null; if (mounted.current) setBusy(false); }
    }
  }
  async function read(signal: AbortSignal) {
    const actor = accessRevision();
    const [options, history] = await Promise.all([readOrderExportSettings(signal), listOrderExports(receiptRunId, signal)]);
    if (signal.aborted || actor !== accessRevision()) return;
    if (!options || typeof options.enabled !== 'boolean' || typeof options.credentials_configured !== 'boolean' || !Array.isArray(history?.items)) throw new Error('Invalid order export status');
    setSettings(options); setRuns(history.items);
    if (unconfirmed.current && history.items.some(row => row.id === unconfirmed.current?.request_id)) rememberRequest(null);
  }
  const refresh = () => void perform(read);
  useEffect(() => {
    mounted.current = true; refresh();
    return () => { mounted.current = false; current.current?.abort(); current.current = null; };
  }, []);
  const pending = runs.some(activeRun);
  useEffect(() => {
    if (!pending) return;
    const timer = window.setInterval(refresh, 3000);
    return () => window.clearInterval(timer);
  }, [pending]);

  function start(trigger: OrderExportTrigger, window: OrderExportWindow, retry?: OrderExportRequest) {
    const body = retry || { request_id: crypto.randomUUID(), trigger, window, ...(trigger === 'manual' ? {} : { receipt_run_id: receiptRunId }) };
    void perform(async signal => {
      rememberRequest(body);
      try {
        const row = await queueOrderExport(body, signal);
        if (signal.aborted) return;
        rememberRequest(null); setNotice('');
        setRuns(existing => [row, ...existing.filter(candidate => candidate.id !== row.id)]);
      } catch (failure) {
        if (signal.aborted) return;
        const status = (failure as { status?: number }).status || 0;
        if (status >= 400 && status < 500 && ![408, 429].includes(status)) rememberRequest(null);
        throw failure;
      }
    });
  }

  function saveCredentials(event: React.FormEvent) {
    event.preventDefault();
    if (!admin || !username.trim() || !password) return;
    const login = username.trim(), secret = password;
    setUsername(''); setPassword(''); setNotice('');
    void perform(async signal => {
      const result = await updateOrderExportCredentials(login, secret, signal);
      if (signal.aborted) return;
      if (!result.configured) throw new Error();
      setNotice('credentialsSaved'); await read(signal);
    }, 'settingsFailed');
  }
  function saveSchedule(enabled: boolean) {
    if (!settings || !admin) return;
    setNotice('');
    void perform(async signal => {
      const updated = await updateOrderExportSchedule(settings.revision, enabled, signal);
      if (!signal.aborted) setSettings(updated);
    }, 'settingsFailed');
  }
  const pause = settings?.paused_reason;
  const accessRejected = !!pause && [
    'atomer_orders_authentication_failed', 'atomer_orders_wrong_shop',
    'atomer_order_credentials_unavailable', 'atomer_order_credentials_not_configured', 'atomer_orders_credentials_missing',
  ].includes(pause);
  const orderError = (code: string) => t('atomerOrders.errors.' + code, { defaultValue: label('exportFailed') });
  const actionable = !!settings?.credentials_configured && !settings?.paused_reason && !busy && !pending && !uncertain;
  const showRow = (row: OrderExportRun) => <React.Fragment key={row.id}><div className="atomer-download" data-testid={'atomer-order-run-' + row.id}>
    <div><strong>{label(row.trigger === 'manual' ? 'window.' + row.window : 'trigger.' + row.trigger)} · {label('status.' + row.status)}</strong>
      <small>{date(row.created_at)}{row.date_from && row.date_to && ` · ${row.date_from} – ${row.date_to} (${row.timezone})`}</small>
      {row.order_count !== null && <small>{label('count', { count: row.order_count })}</small>}
      {row.status === 'completed' && row.order_count === 0 && !row.source_sha256 && <small>{label('emptyExport')}</small>}
      {row.error && (row !== runs[0] || row.error !== pause) && <small className="atomer-error">{orderError(row.error)}</small>}
    </div>
    <div className="atomer-actions">
      {row.status === 'completed' && (row.download_available || row.order_count === 0) && <Button variant="secondary" size="sm" aria-expanded={review?.id === row.id && !review.compare}
        onClick={() => toggleReview(row.id, false)} data-testid={'atomer-order-items-' + row.id}>
        {label(review?.id === row.id && !review.compare ? 'hideItems' : 'showItems')}</Button>}
      {row.trigger === 'after_import' && row.receipt_run_id && row.status === 'completed' && <Button variant="secondary" size="sm"
        aria-expanded={review?.id === row.id && review.compare} onClick={() => toggleReview(row.id, true)}
        data-testid={'atomer-order-compare-' + row.id}>{label('comparison')}</Button>}
      {admin && row.download_available && <Button variant="secondary" size="sm" disabled={busy} data-testid={'atomer-order-download-' + row.id}
      onClick={() => void perform(signal => downloadOrderExport(row.id, signal))}>{label('download')}</Button>}
    </div>
  </div>{review?.id === row.id && <AtomerOrderItems key={row.id + String(review.compare)} runId={row.id} compare={review.compare} />}</React.Fragment>;
  return <section id="orders" className="atomer-panel" aria-label={label('title')} data-testid="atomer-orders">
    <div className="atomer-heading"><h2>{configure ? t('xtrek.orderAccess') : label('title')}</h2>
      <Button variant="secondary" size="sm" disabled={busy} onClick={refresh} data-testid="atomer-order-refresh">{t('atomerAvailability.refresh')}</Button></div>

    {error && <p role="alert" className="atomer-error">{label(error)}</p>}
    {notice && <p role="status">{label(notice)}</p>}
    {settings && <>
      {!receiptRunId && <p>{label(settings.enabled ? 'dailyOn' : 'dailyOff')}{settings.enabled && settings.next_run_at && ' · ' + label('next', { date: date(settings.next_run_at) })}</p>}
      {settings.checkpoint_at && <p className="atomer-muted">{label('checkpoint', { date: date(settings.checkpoint_at) })}</p>}
      {!settings.credentials_configured && <p className="atomer-notice">{label(admin ? 'missingAdmin' : 'missingOperator')}</p>}
      {pause && <div className="atomer-notice atomer-actions">
        <p role="alert">{orderError(pause)} {!admin && label('resumeOperator')}</p>
        {admin && settings.credentials_configured && (configure || !accessRejected) && <Button variant="secondary" size="sm"
          disabled={busy || pending} data-testid="atomer-order-resume" onClick={() => saveSchedule(settings.enabled)}>
          {label(settings.enabled ? 'resume' : 'resumeManual')}</Button>}
        {admin && !configure && accessRejected && <Link to="/settings/connections/atomer#orders">{t('xtrek.connect')}</Link>}
      </div>}
      {!configure && <>
      {!settings.credentials_configured && (!pause || !accessRejected) && <Link to="/settings/connections/atomer#orders">{t('xtrek.connect')}</Link>}
      <div className="atomer-actions">
        {!receiptRunId && <>
          <Button variant="secondary" disabled={!actionable} data-testid="atomer-order-today" onClick={() => start('manual', 'today')}>{label('today')}</Button>
          <Button variant="secondary" disabled={!actionable} data-testid="atomer-order-changes" onClick={() => start('manual', 'since_checkpoint')}>{label('changes')}</Button>
        </>}
        {receiptRunId && <><Button variant="secondary" disabled={!actionable} data-testid="atomer-order-before" onClick={() => start('before_import', 'since_checkpoint')}>{label('before')}</Button>
        <Button variant="secondary" disabled={!actionable} data-testid="atomer-order-after" onClick={() => start('after_import', 'since_checkpoint')}>{label('after')}</Button></>}
      </div>
      {uncertain && !busy && <p role="alert" className="atomer-notice">{label('uncertain')}{' '}
        <Button variant="secondary" size="sm" disabled={busy} data-testid="atomer-order-retry" onClick={() => start(uncertain.trigger, uncertain.window, uncertain)}>{label('retry')}</Button></p>}
      {runs.length > 0 && showRow(runs[0])}
      {runs.length > 1 && <section><h3>{label(receiptRunId ? 'receiptHistory' : 'history')}</h3>{runs.slice(1).map(showRow)}</section>}
      </>}
      {configure && admin && <section data-testid="atomer-order-settings">
        <form className="atomer-fields" onSubmit={saveCredentials}>
          <label>{label('username')}<input type="text" autoComplete="off" value={username} maxLength={200} onChange={e => setUsername(e.target.value)} data-testid="atomer-order-user" /></label>
          <label>{label('password')}<input type="password" autoComplete="new-password" value={password} maxLength={500} onChange={e => setPassword(e.target.value)} data-testid="atomer-order-secret" /></label>
          <Button type="submit" variant="secondary" disabled={busy || !username.trim() || !password} data-testid="atomer-order-save">{label('saveCredentials')}</Button>
        </form>
        <Button variant="secondary" size="sm" disabled={busy || (!settings.enabled && !settings.credentials_configured)} data-testid="atomer-order-schedule" onClick={() => saveSchedule(!settings.enabled)}>{label(settings.enabled ? 'disable' : 'enable')}</Button>
      </section>}
    </>}
  </section>;
}
