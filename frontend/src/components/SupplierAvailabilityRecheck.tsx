import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { accessRevision, hubUnlocked } from '../api/access';
import { canRecheck, readRecheckPage, recheckSelected, RECHECK_ERRORS, type RecheckError, type RecheckPage } from '../api/supplierAvailabilityRecheck';
import { ActionScope } from './ui/ActionScope';
import { Button } from './ui/Button.new';

export function SupplierAvailabilityRecheck({ supplier, shop }: { supplier: string; shop: string }) {
  const { t, i18n } = useTranslation();
  const text = (key: string, options?: Record<string, unknown>) => t(`supplierAvailabilityRecheck.${key}`, options);
  const [reason, setReason] = useState<RecheckError>(RECHECK_ERRORS[0]);
  const [page, setPage] = useState<RecheckPage | null>(null);
  const [selected, setSelected] = useState(new Set<string>());
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [readError, setReadError] = useState(false);
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), [supplier, shop]);

  async function load(filter: RecheckError, offset: number, write = false) {
    if (active.current || !hubUnlocked() || (write && (!page || !selected.size))) return;
    const request = new AbortController();
    const credential = accessRevision();
    const current = () => !request.signal.aborted && credential === accessRevision();
    active.current = request;
    setBusy(true);
    setNotice('');
    setReadError(false);
    setSelected(new Set());
    setPage(null);
    setReason(filter);
    try {
      if (write && page) {
        try {
          const queued = await recheckSelected(page, selected, request.signal);
          if (current()) setNotice(text('queued', { count: queued }));
        } catch (error) {
          if (current()) setNotice(text((error as { status?: number })?.status === 409 ? 'changed' : 'uncertain'));
        }
      }
      if (!current()) return;
      const refreshed = await readRecheckPage(supplier, shop, filter, offset, request.signal);
      if (current()) setPage(refreshed);
    } catch {
      if (current()) setReadError(true);
    } finally {
      active.current = null;
      if (current()) setBusy(false);
    }
  }

  const variants = page?.items.filter(row => row.is_variant === true) || [];
  const eligible = page ? variants.filter(row => canRecheck(page, row)) : [];
  const allSelected = eligible.length > 0 && selected.size === eligible.length;
  function toggle(id: string) {
    setSelected(previous => {
      const next = new Set(previous);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  }

  return <section className="availability-result" data-testid="supplier-recheck">
    <h4>{text('title')}</h4>
    <div className="opening-stock-actions">
      <label>{text('reason')} <select data-testid="supplier-recheck-reason" value={reason} disabled={busy}
        onChange={event => void load(event.target.value as RecheckError, 0)}>
        {RECHECK_ERRORS.map(value => <option key={value} value={value}>{text(value)}</option>)}
      </select></label>
      <Button type="button" variant="secondary" disabled={busy} data-testid="supplier-recheck-load"
        onClick={() => void load(reason, page?.offset || 0)}>{text('load')}</Button>
    </div>
    {notice && <p role="status">{notice}</p>}
    {readError && <p role="alert">{text('readError')}</p>}
    {page && <>
      {!page.enabled ? <p>{text('disabled')}</p> : !page.allow_unmanaged_stock && <p>{text('managedOnly')}</p>}
      {variants.length === 0 ? <p>{text('empty')}</p> : <>
        <div className="opening-stock-table-scroll"><table><thead><tr>
          <th><input type="checkbox" aria-label={text('selectPage')} data-testid="supplier-recheck-all" checked={allSelected}
            disabled={!eligible.length} onChange={() => setSelected(new Set(allSelected ? [] : eligible.map(row => row.publication_id)))} /></th>
          <th scope="col">SKU</th><th scope="col">{text('state')}</th>
        </tr></thead><tbody>{variants.map(row => <tr key={row.publication_id}>
          <td><input type="checkbox" aria-label={text('selectSku', { sku: row.sku })} data-testid={`supplier-recheck-row-${row.product_id}`}
            checked={selected.has(row.publication_id)} disabled={!canRecheck(page, row)} onChange={() => toggle(row.publication_id)} /></td>
          <td><Link to={`/products/card/${row.product_id}`}>{row.sku}</Link></td>
          <td>{text(row.retry_at ? 'scheduled' : canRecheck(page, row) ? 'eligible' : 'blocked')}
            {row.retry_at && <> · <time dateTime={row.retry_at}>{new Date(row.retry_at).toLocaleString(i18n.language)}</time></>}</td>
        </tr>)}</tbody></table></div>
        <div className="opening-stock-actions"><Button type="button" data-testid="supplier-recheck-submit" disabled={!selected.size}
          onClick={() => void load(reason, page.offset, true)}>{text('submit', { count: selected.size })}</Button>
          <ActionScope effects={['hub-write', 'queued-upgates']} shop={shop} /></div>
      </>}
      {(page.offset > 0 || page.total > page.limit) && <div className="opening-stock-actions">
        <Button type="button" variant="secondary" data-testid="supplier-recheck-prev" disabled={!page.offset}
          onClick={() => void load(reason, Math.max(0, page.offset - page.limit))}>{t('availabilitySync.previousPage')}</Button>
        <span>{text('range', { from: page.items.length ? page.offset + 1 : 0, to: page.items.length ? page.offset + page.items.length : 0, total: page.total })}</span>
        <Button type="button" variant="secondary" data-testid="supplier-recheck-next" disabled={page.offset + page.limit >= page.total}
          onClick={() => void load(reason, page.offset + page.limit)}>{t('availabilitySync.nextPage')}</Button>
      </div>}
    </>}
  </section>;
}
