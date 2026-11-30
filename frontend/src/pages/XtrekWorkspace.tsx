import React, { useEffect, useState, useSyncExternalStore } from 'react';
import { Link, Navigate, NavLink, useLocation } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { accessRevision, hubRequest, hubUser, subscribeAccess } from '../api/access';
import type { AtomerAvailabilityRun } from '../api/atomerAvailability';
import { AtomerInventoryPanel } from '../components/AtomerInventoryPanel';
import { AtomerOrderExportsPanel } from '../components/AtomerOrderExportsPanel';
import { AtomerBillingPanel } from '../components/AtomerBillingPanel';
import { XtrekDeliverySettings } from '../components/XtrekDelivery';
import { AtomerSourceSettings } from '../components/AtomerSourceSettings';
import { AtomerAvailabilityPage } from './AtomerAvailabilityPage';
import './AtomerAvailabilityPage.css';

interface Overview {
  pending?: number | null; direct_daily:boolean; daily: boolean; next_run_at: string | null; last_csv: AtomerAvailabilityRun | null;
  suppliers: {code: string; name: string; automatic: boolean; last_checked_at: string | null; last_movement_at: string | null}[];
  orders: {configured: boolean; enabled: boolean; paused: boolean; checkpoint: string | null};
  billing: {enabled: boolean; issuer: boolean; series: boolean; source: boolean};
}
const paths = { overview: '/xtrek', availability: '/xtrek/availability', stock: '/xtrek/stock',
  orders: '/xtrek/orders', billing: '/xtrek/billing' };
type Tab = keyof typeof paths;
export const connections = '/settings/connections/atomer';
export function LegacyAtomerRedirect() {
  const location = useLocation();
  return <Navigate to={paths.availability + location.search + location.hash} replace />;
}
function OverviewPage() {
  const { t, i18n } = useTranslation();
  const [data, setData] = useState<Overview | null>(null), [error, setError] = useState(false), [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const c = new AbortController();
    setError(false);
    hubRequest<Overview>('/api/atomer-availability/overview', undefined, c.signal).then(v => { if (!c.signal.aborted) setData(v); })
      .catch(() => { if (!c.signal.aborted) setError(true); });
    return () => c.abort();
  }, [attempt]);
  const date = (v: string) => new Date(v).toLocaleString(i18n.language,{dateStyle:'short',timeStyle:'short',timeZone:'Europe/Bratislava'});
  if (error) return <div role="alert">{t('xtrek.loadFailed')} <button onClick={() => setAttempt(n => n + 1)}>{t('atomerAvailability.refresh')}</button></div>;
  if (!data) return <p role="status">{t('common.loading')}</p>;
  const pending = data.pending ?? data.last_csv?.summary.unconfirmed ?? 0;
  function card(key: Tab, description: React.ReactNode, action: string, url: string, alert = false) {
    return <section className={'atomer-panel xtrek-card' + (alert ? ' xtrek-attention' : '')}><h2>{t('xtrek.'+key)}</h2>
      <div>{description}</div><Link className="xtrek-action" to={url}>{t('xtrek.'+action)}</Link></section>;
  }
  return <>
    <p className="atomer-panel">{data.direct_daily && <strong>{t('xtrek.dailyPushOn')} </strong>}{t(data.daily ? 'xtrek.dailyOn':'xtrek.dailyOff')}
      {data.daily && data.next_run_at && ' '+t('atomerAvailability.nextRun',{date:date(data.next_run_at)})}</p>
    <div className="xtrek-grid">
      {card('availability', <>{data.last_csv ? <p>{t('xtrek.lastCsv')} {date(data.last_csv.completed_at || data.last_csv.created_at)} · {t('atomerAvailability.changedCount',{count:data.last_csv.summary.exportable || 0})}</p> : t('atomerAvailability.noHistory')}
        {pending > 0 && <p>{t('xtrek.unconfirmedMessage',{count:pending})}</p>}</>, 'openAvailability', paths.availability, pending > 0)}
      {card('stock', data.suppliers.length ? data.suppliers.map(s => <p key={s.code}><strong>{s.name}</strong> · {t(s.automatic?'atomerWarehouse.active':'atomerWarehouse.hubOnly')}
        {s.last_checked_at && <small>{t('atomerWarehouse.lastCheck',{date:date(s.last_checked_at)})}</small>}{s.last_movement_at && <small>{t('xtrek.lastTransfer')} {date(s.last_movement_at)}</small>}</p>) : t('xtrek.hubOnly'), 'openStock', paths.stock)}
      {card('orders', <>{t(data.orders.configured ? data.orders.enabled ? 'atomerOrders.dailyOn':'atomerOrders.dailyOff' : 'xtrek.missingOrderAccess')}
        {data.orders.checkpoint && <p>{date(data.orders.checkpoint)}</p>}</>, data.orders.configured?'openOrders':'connect', data.orders.configured?paths.orders:connections+'#orders',data.orders.paused)}
      {card('billing', <>{t(data.billing.enabled?'salesBilling.active':'salesBilling.inactive')}
        {(!data.billing.issuer || !data.billing.series || !data.billing.source) && <p>{t('xtrek.billingNeeds',{fields:[
          !data.billing.issuer && t('xtrek.issuer'), !data.billing.series && t('xtrek.series'), !data.billing.source && t('xtrek.orderAccess').toLocaleLowerCase(i18n.language)].filter(Boolean).join(', ')})}</p>}</>,
        data.billing.issuer && data.billing.series && data.billing.source?'openBilling':'completeBilling',
        data.billing.issuer && data.billing.series && data.billing.source?paths.billing:connections+'#billing')}
    </div>
  </>;
}
export function XtrekWorkspace({ tab }: {tab: Tab | 'connections'}) {
  const { t } = useTranslation(), location = useLocation();
  const rev = useSyncExternalStore(subscribeAccess, accessRevision, accessRevision);
  const admin = !hubUser() || hubUser()?.role === 'admin';
  useEffect(() => { if (location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView?.(); }, [location.hash, tab]);
  if (tab === 'connections') return <main className="atomer-availability"><header><Link to="/xtrek">xTrek</Link><h1>{t('xtrek.connections')}</h1></header>
    {admin ? <React.Fragment key={rev}><AtomerSourceSettings canConfigure /><XtrekDeliverySettings /><AtomerOrderExportsPanel admin configure />
      <AtomerInventoryPanel admin settings /><AtomerBillingPanel configure /></React.Fragment> : <p>{t('atomerAvailability.adminRequired')}</p>}</main>;
  return <main className="atomer-availability"><header><h1>xTrek{tab !== 'overview' && ' · '+t('xtrek.'+tab)}</h1></header>
    <nav className="xtrek-tabs" aria-label="xTrek">{(Object.keys(paths) as Tab[]).map(k =>
      <NavLink end key={k} to={paths[k]}>{t('xtrek.'+k)}</NavLink>)}</nav>
    <React.Fragment key={rev}>{tab === 'overview' && <OverviewPage />}{tab === 'availability' && <AtomerAvailabilityPage />}
      {tab === 'stock' && <AtomerInventoryPanel admin={admin} />}{tab === 'orders' && <AtomerOrderExportsPanel admin={admin} />}
      {tab === 'billing' && (admin ? <AtomerBillingPanel /> : <p>{t('atomerAvailability.adminRequired')}</p>)}</React.Fragment>
  </main>;
}
