import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { inventoryMatching, MatchingAction, MatchingState } from '../api/suppliers';
import { Button } from '../components/ui/Button.new';
import { Modal } from '../components/ui/Modal';
import { formatNumber } from '../utils/format';

const issues = ['identity','proof','variant','conflict','held'];

function MatchingDialog({close}: {close: () => void}) {
  const { t, i18n } = useTranslation();
  const [data, setData] = useState<MatchingState>();
  const [minutes, setMinutes] = useState(5);
  const [hours, setHours] = useState(24);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const controller = useRef<AbortController>();
  const state = data?.state || 'off';
  const running = ['checking','queued','applying'].includes(state);
  const num = (n = 0) => formatNumber(n, i18n.language);
  const tr = (key: string) => t('inventoryMatching.' + key);
  async function load(action?: MatchingAction, initial = false) {
    controller.current?.abort();
    const request = new AbortController();
    controller.current = request;
    if (action) setBusy(true);
    try {
      const row = await inventoryMatching(request.signal, action ? {
        action, expected: data?.id || 0, minutes, hours,
        preview: action === 'once' || action === 'enable' ? data?.preview : undefined,
      } : undefined);
      if (request.signal.aborted) return;
      if (initial || action) {setMinutes(row.minutes); setHours(row.hours);}
      setData(row);
      setError(false);
    } catch { if (!request.signal.aborted) setError(true); }
    finally { if (!request.signal.aborted) setBusy(false); }
  }
  useEffect(() => {
    void load(undefined, true);
    return () => controller.current?.abort();
  }, []);
  useEffect(() => {
    if (!running || busy || error) return;
    const timer = setTimeout(() => void load(), 3000);
    return () => clearTimeout(timer);
  }, [data, busy, error]);
  const invalid = !Number.isInteger(minutes) || minutes < 1 || minutes > 1440 ||
    !Number.isInteger(hours) || hours < 1 || hours > 168 || minutes > hours*60;
  const rows = Object.entries(data?.stats || {}).filter(([,v])=>Object.keys(v).length > 0);
  const cumulative = Object.values(data?.cumulative || {});
  const sum = (r: Record<string,number>, names: string[]) => names.reduce((s, key) => s+(r[key] || 0), 0);
  const total = (names: string[]) => rows.reduce((s,[,row])=>s+sum(row,names),0);
  return <Modal open onClose={close} align="center" title={tr('title')}>
    <div className="sr-match">
      <p>{tr('scope')}</p>
      {error ? <div role="alert">{tr('reload')} <Button onClick={() => void load(undefined,true)}>{t('common.refresh')}</Button></div> :
        data && <>
          <p role="status"><strong>{tr(state)}</strong> {running && state !== 'checking' && num(data.done) + ' / ' + num(data.total)}
            {data.error && ' · ' + data.error} {data.finished && new Date(data.finished).toLocaleString(i18n.language)}</p>
          {data.rescan && <p role="status">{tr('rescan')}</p>}
          {cumulative.length>0 && <p>{tr('cumulative')} · {tr('saved_links')} {num(cumulative.reduce((s,r)=>s+(r.saved_links || 0), 0))}
            {' · '}{tr('saved_cards')} {num(cumulative.reduce((s,r)=>s+(r.saved_cards || 0), 0))}</p>}
          {data.changed && <p role="alert">{tr('changed')}</p>}
          <div className="sr-actions">
            {state === 'ready' && <strong>{tr('link')} {num(total(['link']))} · {tr('create')} {num(total(['xtrek','xtrek_upgates','biketrek','invoice','catalog','stock']))}</strong>}
            {data.stats && state !== 'ready' && <strong>{tr('saved_links')} {num(data.linked)} · {tr('saved_cards')} {num(data.created)} · {tr('skipped')} {num(data.skipped)}</strong>}
          </div>
          {!running && <div className="sr-controls">
            <label>{tr('minutes')} <input type="number" min={1} max={1440} value={minutes || ''} onChange={e=>setMinutes(Number(e.target.value))}/></label>
            <label>{tr('hours')} <input type="number" min={1} max={168} value={hours || ''} onChange={e=>setHours(Number(e.target.value))}/></label>
          </div>}
          <div className="sr-actions">
            {!running && !data.enabled && <Button variant="secondary" disabled={busy || invalid} onClick={()=>void load('preview')}>{tr('preview')}</Button>}
            {state === 'ready' && <>
              <Button variant="secondary" disabled={busy || invalid || !data.total} onClick={()=>void load('once')}>{tr('once')}</Button>
              <Button disabled={busy || invalid} onClick={()=>void load('enable')}>{tr('enable')}</Button>
            </>}
            {state === 'watching' && <Button disabled={busy || invalid || (minutes === data.minutes && hours === data.hours)}
              onClick={()=>void load('schedule')}>{tr('schedule')}</Button>}
            {(data.enabled || running) && <Button variant="secondary" disabled={busy} onClick={()=>void load('stop')}>{tr('stop')}</Button>}
          </div>
          {rows.length>0 && <>
            <p>{tr('help')}</p>
            <div className="sr-scroll"><table>
              <thead><tr>{['supplier','link','priority','catalog','stock','issues','saved_links','saved_cards'].map(k=><th key={k}>{tr(k)}</th>)}</tr></thead>
              <tbody>{rows.map(([code,r])=><tr key={code} className="sr-row"><th>{code}</th>
                <td>{num(r.link)}</td><td>{num(sum(r,['xtrek','xtrek_upgates','biketrek','invoice']))}</td><td>{num(r.catalog)}</td>
                <td>{num(r.stock)}</td><td>{num(sum(r,issues))}</td><td>{num(r.saved_links)}</td><td>{num(r.saved_cards)}</td></tr>)}</tbody>
            </table></div>
            <p>{issues.map(k=>tr(k)+' '+num(total([k]))).join(' · ')}</p>
            {total(['unavailable']) > 0 && <p>{tr('unavailable')} {num(total(['unavailable']))}</p>}
          </>}
        </>}
    </div>
  </Modal>;
}

export function InventoryMatching() {
  const {t} = useTranslation();
  const [open, setOpen] = useState(false);
  return <>
    <Button variant="secondary" onClick={()=>setOpen(true)}>{t('inventoryMatching.title')}</Button>
    {open && <MatchingDialog close={()=>setOpen(false)}/>}
  </>;
}
