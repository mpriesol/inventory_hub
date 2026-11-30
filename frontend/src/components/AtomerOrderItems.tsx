import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { readOrderComparison, readOrderItems, type OrderReviewPage, type OrderComparison } from '../api/atomerOrderExports';
import { hubUser } from '../api/access';
import { Button } from './ui/Button.new';

export function AtomerOrderItems({ runId, compare }: { runId: string; compare: boolean }) {
  const { t } = useTranslation();
  const canBill = !hubUser() || hubUser()?.role === 'admin';
  const label = (name: string, values = {}) => t('atomerOrders.' + name, values);
  const [input, setInput] = useState(''), [orderNumber, setOrderNumber] = useState('');
  const [query, setQuery] = useState({ code: '', orderNumber: '', offset: 0 });
  const [page, setPage] = useState<OrderReviewPage | null>(null), [comparison, setComparison] = useState<OrderComparison | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    setError(''); setPage(null); setComparison(null);
    const request = compare
      ? readOrderComparison(runId, query.offset, controller.signal).then(result => { if (!controller.signal.aborted) setComparison(result); })
      : readOrderItems(runId, query.offset, query.code, controller.signal, query.orderNumber).then(result => { if (!controller.signal.aborted) setPage(result); });
    request.catch(failure => { if (!controller.signal.aborted) setError((failure as { code?: string })?.code || 'failed'); });
    return () => controller.abort();
  }, [runId, compare, query]);
  const total = comparison?.total ?? page?.matched_total ?? 0;
  const result = comparison || page;
  return <div data-testid={compare ? 'atomer-order-comparison' : 'atomer-order-items'}>
    {!compare && <form className="atomer-fields" onSubmit={event => { event.preventDefault(); setQuery({ code: input.trim(), orderNumber: orderNumber.trim(), offset: 0 }); }}>
      <label>{label('orderNumber')}<input type="search" value={orderNumber} maxLength={100} data-testid="atomer-order-number-filter"
        onChange={event => setOrderNumber(event.target.value)} /></label>
      <label>{label('exactCode')}<input type="search" value={input} maxLength={100} data-testid="atomer-order-filter"
        onChange={event => setInput(event.target.value)} /></label>
      <Button type="submit" variant="secondary" size="sm" data-testid="atomer-order-search">{label('findItems')}</Button>
    </form>}
    {error ? <p role="alert" className="atomer-error">{t('atomerOrders.errors.' + error, { defaultValue: label('itemsFailed') })} <Button variant="secondary" size="sm" onClick={() => setQuery({ ...query })}>{t('atomerAvailability.refresh')}</Button></p>
      : !result ? <p role="status">{t('atomerAvailability.loading')}</p> : null}
    {comparison && <>
      <p>{label('comparisonHelp')}</p>
      {comparison.total === 0 ? <p>{label('unchanged')}</p> : <>
        <p>{Object.entries(comparison.counts).filter(([,count]) => count > 0).map(([kind,count]) => label('change.' + kind) + ' (' + count + ')').join(' · ')}</p>
        <div className="atomer-table-scroll"><table className="atomer-table"><caption>{label('comparison')}</caption>
          <thead><tr>{['orderNumber','changeKind','code','ean','previous','nextState'].map(key => <th scope="col" key={key}>{label(key)}</th>)}</tr></thead>
          <tbody>{comparison.items.map((item, index) => <tr key={comparison.offset + index}>
            <td>{item.order_number}</td><td>{label('change.' + item.kind)}{item.reason && <small>{label('reason.' + item.reason)}</small>}</td>
            <td>{item.code || '–'}</td><td>{item.ean || '–'}</td><td>{[item.before_state, item.before_quantity].filter(value => value !== null).join(' · ') || '–'}</td>
            <td>{[item.after_state, item.after_quantity].filter(value => value !== null).join(' · ') || '–'}</td>
          </tr>)}</tbody>
        </table></div>
      </>}
    </>}
    {page && <>
        {(!page.complete || page.issue_count > 0) && <p className="atomer-notice">{label('issues', { count: page.issue_count })}</p>}
        {page.items.length > 0 ? <>
          <div className="atomer-table-scroll"><table className="atomer-table"><caption>{label('itemCount', { count: page.matched_total, total: page.source_total })}</caption>
            <thead><tr>{['orderNumber','orderState','code','ean','quantity'].map(key => <th scope="col" key={key}>{label(key)}</th>)}</tr></thead>
            <tbody>{page.items.map((item, index) => <tr key={page.offset + index}>
              <td>{item.order_number && canBill && /^[1-9][0-9]{0,19}$/.test(item.order_number) ? <Link to={'/xtrek/billing?order=' + encodeURIComponent(item.order_number)}>{item.order_number} · {t('xtrek.invoiceOrder')}</Link> : item.order_number || '–'}{item.issues.length > 0 && <small>{label('checkItem')}</small>}</td><td>{item.state || '–'}</td>
              <td>{item.code || '–'}</td><td>{item.ean || '–'}</td><td>{item.quantity ?? '–'}</td>
            </tr>)}</tbody>
          </table></div>
        </> : <p>{query.orderNumber && !query.code ? label('orderMissingFromExport', { number: query.orderNumber })
          : label(query.code ? 'noMatch' : 'noItems')}</p>}
      </>}
    {result && total > result.limit && <div className="atomer-pagination">
      <Button variant="secondary" size="sm" disabled={result.offset === 0} onClick={() => setQuery({ ...query, offset: Math.max(0, result.offset - result.limit) })}>{t('atomerAvailability.previous')}</Button>
      <span>{result.offset + 1} – {result.offset + result.items.length} / {total}</span>
      <Button variant="secondary" size="sm" disabled={result.offset + result.items.length >= total} onClick={() => setQuery({ ...query, offset: result.offset + result.limit })}>{t('atomerAvailability.next')}</Button>
    </div>}
  </div>;
}
