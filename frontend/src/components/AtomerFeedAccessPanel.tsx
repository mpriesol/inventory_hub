import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { accessRevision } from '../api/access';
import { changeNorthfinderFeedAccess, getAtomerAvailabilityOptions, northfinderFeedPath, type AtomerFeedAccess } from '../api/atomerAvailability';
import { Button } from './ui/Button.new';

interface Props {
  current: AtomerFeedAccess;
  disabled: boolean;
  visible: boolean;
  onStatus: (status: AtomerFeedAccess) => void;
}

export function AtomerFeedAccessPanel({ current, disabled, visible, onStatus }: Props) {
  const { t } = useTranslation();
  const label = (name: string) => t(`atomerAvailability.feedAccess.${name}`);
  const [issued, setIssued] = useState<{ username: string; password: string; revision: number } | null>(null);
  const [confirm, setConfirm] = useState<'rotate' | 'disable' | null>(null);
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);
  const [needsRead, setNeedsRead] = useState(false);
  const inFlight = useRef(false);
  const mounted = useRef(false);
  const showing = useRef(visible); showing.current = visible;
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    if (!visible) { setIssued(null); setConfirm(null); setStatus(''); }
  }, [visible]);
  useEffect(() => { setConfirm(null); }, [current.revision]);
  const locked = disabled || busy;
  const viewIssued = visible && current.enabled && issued?.revision === current.revision ? issued : null;
  async function update(enabled?: boolean) {
    if (inFlight.current || disabled) return;
    const actor = accessRevision();
    const active = () => mounted.current && actor === accessRevision();
    inFlight.current = true; setBusy(true); setConfirm(null); setStatus(''); setIssued(null);
    try {
      if (enabled === undefined) {
        const latest = (await getAtomerAvailabilityOptions()).northfinder_feed_access;
        if (!latest || latest.path !== northfinderFeedPath) throw new Error();
        if (active()) { onStatus(latest); setNeedsRead(false); setStatus('checked'); }
      } else {
        const result = await changeNorthfinderFeedAccess(current.revision, enabled);
        if (!active()) return;
        const { revision, path } = result;
        onStatus({ enabled, revision, path });
        if (enabled && showing.current) setIssued({ username: result.username!, password: result.password!, revision });
        if (!enabled) setStatus('disabled');
      }
    } catch {
      if (active()) { setNeedsRead(true); setStatus('uncertain'); }
    } finally {
      inFlight.current = false;
      if (active()) setBusy(false);
    }
  }
  async function copy(value: string) {
    try { await navigator.clipboard.writeText(value); setStatus('copied'); }
    catch { setStatus('copyFailed'); }
  }
  const fields = [
    ['url', window.location.origin + northfinderFeedPath],
    ...(viewIssued ? [['username', viewIssued.username], ['password', viewIssued.password]] : []),
  ];
  return <section aria-label={label('title')} data-testid="atomer-feed-access">
    <h3>{label('title')}</h3>
    <p>{label(current.enabled ? 'enabled' : 'off')}</p>
    {current.enabled && <p className="atomer-muted">{label('setup')}</p>}
    {viewIssued && <p className="atomer-notice">{label('oneTime')}</p>}
    {visible && current.enabled && <div className="atomer-fields">{fields.map(([field, value]) =>
      <div key={field}>
        <label>{label(field)}<input type={field === 'password' ? 'password' : 'text'} autoComplete="off" readOnly
          data-testid={`atomer-feed-${field}-value`} value={value} onFocus={event => event.target.select()} /></label>
        <Button variant="secondary" size="sm" aria-label={label(`copy_${field}`)} data-testid={`atomer-feed-copy-${field}`}
          onClick={() => void copy(value)}>{label('copy')}</Button>
      </div>)}</div>}
    <div className="atomer-actions">
      {needsRead ? <Button variant="secondary" disabled={locked} data-testid="atomer-access-check" onClick={() => void update()}>{label('check')}</Button>
        : confirm ? <><p>{label(confirm === 'rotate' ? 'confirmRotate' : 'confirmDisable')}</p>
          <Button disabled={locked} data-testid="atomer-access-confirm" onClick={() => void update(confirm === 'rotate')}>{t('common.confirm')}</Button>
          <Button variant="secondary" disabled={locked} onClick={() => setConfirm(null)}>{t('common.cancel')}</Button></>
        : current.enabled ? <>
          <Button variant="secondary" disabled={locked} data-testid="atomer-access-rotate" onClick={() => setConfirm('rotate')}>{label('rotate')}</Button>
          <Button variant="secondary" disabled={locked} data-testid="atomer-access-disable" onClick={() => setConfirm('disable')}>{label('disable')}</Button></>
        : <Button disabled={locked} data-testid="atomer-access-enable" onClick={() => void update(true)}>{label('enable')}</Button>}
      {viewIssued && <Button variant="secondary" size="sm" data-testid="atomer-access-dismiss" onClick={() => { setIssued(null); setStatus(''); }}>{label('dismiss')}</Button>}
    </div>
    {status && <p role={needsRead ? 'alert' : 'status'}>{label(status)}</p>}
  </section>;
}
