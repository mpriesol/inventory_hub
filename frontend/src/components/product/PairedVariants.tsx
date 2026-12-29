import React, { useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { accessRevision } from '../../api/access';
import { applyPairs, Pair, PairBatch, parsePairs, previewPairs, readPairResults, ready, settled } from '../../api/pairedVariants';
import { ActionScope } from '../ui/ActionScope';
import { Button } from '../ui/Button.new';
import './PairedVariants.css';

const pendingKey = 'hub.biketrek.variant-pairs.pending.v1';
function pendingIds(): string[] {
  try {
    const ids = JSON.parse(window.sessionStorage.getItem(pendingKey) || '[]');
    return Array.isArray(ids) && ids.length <= 50 && ids.every(s => typeof s === 'string' && /^[a-f0-9-]{36}$/.test(s)) ? ids : [];
  } catch { return []; }
}

export function PairedVariants({ disabled, onChanged }: { disabled: boolean; onChanged: () => void }) {
  const { t } = useTranslation();
  const dialog = useRef<HTMLDialogElement>(null), running = useRef(false), changed = useRef(false);
  const [text, setText] = useState(''), [rows, setRows] = useState<Pair[]>([]);
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [confirmed, setConfirmed] = useState(false);
  const [ids, setIds] = useState(pendingIds);
  const [batch, setBatch] = useState<PairBatch | null>(null);
  const [phase, setPhase] = useState<'input' | 'review' | 'result'>('input');
  const canApply = phase === 'review' && batch?.status === 'completed' && rows.length === batch.items.length &&
    batch.items.every((item, i) => ready(rows[i], item.data));
  const saved = batch?.items.filter(item => settled(item.data)).length || 0;

  function reset() {
    setBatch(null); setRows([]); setConfirmed(false); setError(''); setPhase('input');
  }
  async function run(action: 'preview' | 'apply' | 'read') {
    if (running.current || disabled || (action !== 'read' && (!confirmed || ids.length))) return;
    if (action === 'apply' && !canApply) return;
    const revision = accessRevision();
    running.current = true; setBusy(true); setError(''); setConfirmed(false);
    try {
      if (action === 'preview') {
        let selection: Pair[];
        try { selection = parsePairs(text); } catch { setError(t('variantPairs.invalid')); return; }
        const result = await previewPairs(selection);
        if (revision !== accessRevision()) return;
        setRows(selection); setBatch(result); setPhase('review');
        return;
      }
      const keys = action === 'apply' ? batch.items.map(item => item.id) : ids;
      if (action === 'apply') {
        if (batch.items.some(x => !(Date.parse(x.data.expires_at) > Date.now()))) {
          setError(t('variantPairs.expired')); return;
        }
        // Persist only opaque operation IDs before the first write. Recovery is GET only.
        if (pendingIds().length) { setIds(pendingIds()); return; }
        try { window.sessionStorage.setItem(pendingKey, JSON.stringify(keys)); }
        catch { setError(t('variantPairs.storage')); return; }
        setIds(keys);
      }
      setPhase('result'); setBatch(null);
      const result = action === 'apply' ? await applyPairs(batch, rows) : await readPairResults(keys);
      if (revision !== accessRevision()) return;
      if (result.items.length !== keys.length || result.items.some((x, i) => x.id !== keys[i] || x.data && x.data.id !== x.id))
        throw Error('scope');
      setBatch(result);
      if (result.items.some(x => settled(x.data))) changed.current = true;
      if (result.items.every(x => settled(x.data) || x.data?.status === 'expired' ||
          x.outcome === 'not_attempted' || x.error?.known_unapplied)) {
        window.sessionStorage.removeItem(pendingKey); setIds([]);
      }
    } catch (e: any) {
      if (revision === accessRevision()) setError(action === 'preview' ?
        t('variantPairs.failed', { reason: [e.code, e.productId].filter(Boolean).join(' ') || '—' }) : t('variantPairs.unknown'));
    } finally { running.current = false; setBusy(false); }
  }
  const blocked = busy || disabled;
  return <>
    <Button size="sm" variant="secondary" data-testid="pairs-open" disabled={disabled}
      onClick={() => dialog.current?.showModal()}>{t('variantPairs.open')}</Button>
    <dialog ref={dialog} className="variant-pairs" aria-label={t('variantPairs.title')}
      onCancel={e => { if (running.current) e.preventDefault(); }}
      onClose={() => { if (changed.current) { changed.current = false; onChanged(); } }}>
      <div className="variant-pairs-head">
        <h2>{t('variantPairs.title')}</h2>
        <Button size="sm" variant="secondary" disabled={busy} onClick={() => dialog.current.close()}>{t('variantPairs.close')}</Button>
      </div>
      <p>{t('variantPairs.about')}</p>
      {phase === 'input' && !ids.length && <>
        <label>{t('variantPairs.fields')}
          <textarea data-testid="pairs-text" rows={6} value={text} disabled={busy} spellCheck={false}
            onChange={e => { setText(e.target.value); setConfirmed(false); setError(''); }} />
        </label>
      </>}
      {batch && <>
        <p role="status" data-testid="pairs-count">{phase === 'result' ? t('variantPairs.saved', { saved, total: batch.items.length })
          : canApply ? t('variantPairs.ready', { count: rows.length }) : t('variantPairs.blocked')}</p>
        <div className="variant-pairs-list">
          {batch.items.map(({ id, outcome, error: issue, data }, i) => <article key={id} data-testid="pair-row">
            <b>#{data?.product.id || rows[i]?.id} {data?.product.sku || rows[i]?.sales[0].code} · {settled(data)
              ? t('variantPairs.done') : phase === 'review' && data && ready(rows[i], data) ? t('variantPairs.verified')
              : t('variantPairs.check', { reason: issue?.code || data?.status || outcome })}</b>
            {data?.sales.map(({ remote: r }) => <p key={r.external_id}><strong>{r.code}</strong> · {r.parent_code} ·
              {' '}{r.parent_id}/{r.external_id} · {r.name} · {r.attributes.map(v => v.value).join(' / ')} · EAN {r.eans.join(', ') || '—'}</p>)}
            <details><summary>{t('variantPairs.evidence')}</summary>{data?.identity_evidence || rows[i]?.evidence}<br />{id}</details>
          </article>)}
        </div>
      </>}
      {error && <p role="alert">{error}</p>}
      {busy && <p role="status">{t('variantPairs.busy')}</p>}
      {!!ids.length && !busy ? <>
        <p>{t('variantPairs.unknown')}</p>
        <Button data-testid="pairs-read" disabled={blocked} onClick={() => run('read')}>{t('variantPairs.read')}</Button>
        <ActionScope effects={['hub-read']} />
      </> : !ids.length && <>
        {(phase === 'input' || canApply) && <>
          <label className="variant-pairs-confirm"><input type="checkbox" data-testid="pairs-confirm" checked={confirmed} disabled={blocked}
            onChange={e => setConfirmed(e.target.checked)} />{t(phase === 'input' ? 'variantPairs.same' : 'variantPairs.review')}</label>
          <Button data-testid="pairs-submit" disabled={blocked || !confirmed || !text.trim()} onClick={() => run(canApply ? 'apply' : 'preview')}>
            {t(canApply ? 'variantPairs.apply' : 'variantPairs.preview')}</Button>
          <ActionScope effects={['upgates-read', 'hub-write']} shop="biketrek" calls={{ kind: 'variable' }} />
        </>}
        {phase !== 'input' && <Button data-testid="pairs-reset" variant="secondary" disabled={busy}
          onClick={() => { if (phase === 'result') setText(''); reset(); }}>{t('variantPairs.reset')}</Button>}
      </>}
    </dialog>
  </>;
}
