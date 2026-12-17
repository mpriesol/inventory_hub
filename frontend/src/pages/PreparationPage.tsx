import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { loadPlan, saveProgress, type PreparationPlan } from '../api/preparation';
import { Brief, Clock, StepControls, type Save } from '../features/preparation/Progress';
import { costs, development, duration, estimate, followup, initial, taskViews, type TaskView } from '../features/preparation/model';
import { Reports } from '../features/preparation/Reports';
import '../features/preparation/preparation.css';

const tabs = ['inbox', 'jobs', 'schedule', 'time', 'how'] as const;
const filters = ['all', 'ready', 'dev', 'assigned', 'active', 'review', 'waiting', 'done'] as const;
type Filter = typeof filters[number];
const strip = (text: string) => text.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
const groups = 'PHTISNKA'.split('');
const canBrief = (task: TaskView) => task.next === 'Z' && !task.missing.length;

function matches(task: TaskView, filter: Filter) {
  switch (filter) {
    case 'all': return true;
    case 'dev': return development.has(task.id);
    case 'active': return ['running','paused'].includes(task.status);
    case 'waiting': return ['waiting','conditional'].includes(task.status);
    default: return task.status === filter;
  }
}

function State({ task, offset }: {task: TaskView; offset: number}) {
  const { t } = useTranslation(undefined, {keyPrefix:'preparation'});
  const record = task.next && task.records[task.next];
  return <span className={'prep-badge ' + task.status}>
    {t('state.' + task.status)}
    {task.status === 'running' && record && <> · <Clock event={record} offset={offset}/></>}
  </span>;
}

const modulePaths: Record<string, string> = {
  P1:'/stocktakes', H1:'/stocktakes', H2:'/stocktakes', H3:'/stocktakes', H4:'/orders/stock',
  H5:'/stocktakes', H6:'/stocktakes', T1:'/stocktakes', I1:'/stocktakes', I2:'/stocktakes', I3:'/stocktakes',
  I4:'/stocktakes', I5:'/stocktakes', I6:'/stocktakes', I7:'/stocktakes', I8:'/orders/stock',
  S1:'/orders/stock', S2:'/receiving', N1:'/product-trace', N2:'/product-trace', N3:'/product-trace', A1:'/orders/stock',
};

export default function PreparationPage() {
  const { t } = useTranslation(undefined, { keyPrefix: 'preparation' });
  const [plan, setPlan] = useState<PreparationPlan>();
  const [offset, setOffset] = useState(0);
  const [tab, setTab] = useState<typeof tabs[number]>('inbox');
  const [query, setQuery] = useState('');
  const [area, setArea] = useState('');
  const [filter, setFilter] = useState<Filter>('all');
  const [opened, setOpened] = useState<string[]>([]);
  const [brief, setBrief] = useState<string[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const top = useRef<HTMLDivElement>(null);

  function accept(snapshot: PreparationPlan) {
    setPlan(previous => previous && previous.version > snapshot.version ? previous : snapshot);
    setOffset(Date.parse(snapshot.server_time) - Date.now());
  }

  async function refresh(signal?: AbortSignal) {
    try {
      accept(await loadPlan(signal));
      setError('');
    } catch {
      if (!signal?.aborted) setError('loadError');
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    void refresh(controller.signal);
    return () => controller.abort();
  }, []);

  const save: Save = async changes => {
    if (lock.current || !plan) return false;
    lock.current = true;
    setBusy(true);
    setError('');
    const request_id = crypto.randomUUID();
    try {
      accept(await saveProgress({version:plan.version, request_id, changes}));
      return true;
    } catch (reason) {
      // A lost response may have followed a commit. Read the journal before doing anything else.
      try {
        const snapshot = await loadPlan();
        accept(snapshot);
        if (snapshot.events.some(e => e.request_id === request_id)) return true;
        const code = (reason as {code?:string})?.code;
        setError(code === 'blocked' ? 'blocked' : code === 'stale_version' ? 'conflict' : 'failed');
      } catch {
        setError('uncertain');
      }
      return false;
    } finally {
      lock.current = false;
      setBusy(false);
    }
  };
  const problem = error && <div className="prep-problem" role="alert">{t(error)}
    <button className="prep-button" disabled={busy} onClick={() => refresh()}>{t('refresh')}</button></div>;
  if (!plan) return <div className="prep-plan">{problem || t('loading')}</div>;

  const tasks = taskViews(plan);
  const byId = (id: string) => tasks.find(task => task.id === id)!;
  const launch = tasks.filter(task => 'PHTI'.includes(task.id[0]));
  const prep = launch.filter(task => task.id[0] !== 'I');
  const inventory = launch.filter(task => task.id[0] === 'I');
  const visible = tasks.filter(task => (!area || task.id.startsWith(area)) && matches(task, filter) &&
    strip([task.id,task.title,task.kind,task.goal,task.example,...task.steps.flatMap(s=>s.items)].join(' ')).includes(strip(query.trim())));
  const write = { save, busy:busy || ['loadError','uncertain'].includes(error), offset };
  const showBrief = (ids: string[]) => {
    setBrief(ids);
    window.requestAnimationFrame(() => top.current?.scrollIntoView?.({block:'start'}));
  };
  function jump(id: string) {
    setTab('jobs'); setFilter('all'); setArea(''); setQuery(''); setOpened([id]);
    window.requestAnimationFrame(() => document.getElementById('prep-'+id)?.scrollIntoView?.({block:'start'}));
  }
  function dependency(key: string) {
    const [id, role] = key.split('.');
    return <button key={key} className="prep-link" type="button" onClick={e => {
      e.preventDefault(); e.stopPropagation(); jump(id);
    }}>{id}{role ? ' · ' + t('tech') : ''}</button>;
  }
  function printTask(id: string) {
    const item = document.getElementById('prep-'+id);
    item?.classList.add('prep-print');
    window.addEventListener('afterprint', () => item?.classList.remove('prep-print'), {once:true});
    window.print();
  }
  const assignment = (task: TaskView) => <button className="prep-button" onClick={() => showBrief([task.id])}>{t('briefTitle')}</button>;
  function offer(ids: string[], name: string) {
    const items = ids.map(byId);
    const available = items.filter(canBrief).map(task => task.id);
    return <section className="prep-box">
      <div className="prep-between"><h3>{t(name)} · {duration(estimate(items,true))}</h3>
        {!!available.length && <button className="prep-button primary" data-brief={available.join(',')}
          onClick={()=>showBrief(available)}>{t('prepare')} {available.join(', ')}</button>}
      </div>
      <p>{t(name+'Help')}</p>
      {items.map(task=><article className="prep-offer" key={task.id}>
        <button className="prep-link" onClick={()=>jump(task.id)}>{task.id}</button>
        <div><strong>{task.title}</strong><p>{task.ask}</p>
          <div className="prep-actions"><State task={task} offset={offset}/>
            <small>{task.kind} · Codey {duration(estimate([task],true))} · {t('role.K')} {duration(task.steps.find(s=>s.role==='K')!.min*60)}</small>
          </div>
        </div>
        <div className="prep-side"><button className="prep-button" onClick={()=>jump(task.id)}>{t('detail')}</button>
          {canBrief(task) && assignment(task)}</div>
      </article>)}
    </section>;
  }
  function row(task: TaskView) {
    const open = opened.includes(task.id);
    const href = modulePaths[task.id];
    const current = task.next;
    return <details className="prep-task" open={open} key={task.id} id={'prep-'+task.id}>
      <summary onClick={e=>{ e.preventDefault(); setOpened(open ? opened.filter(id=>id!==task.id) : [...opened,task.id]); }}>
        <span className="prep-code">{task.id}</span>
        <span className="prep-name"><strong>{task.title}</strong><small>{task.kind}
          {current && !task.missing.length && ' · '+t('role.'+current)}</small></span>
        <span className="prep-deps">{task.requires.length ? <>{t('first')} {task.requires.map(key=><span key={key}>{dependency(key)}{!task.missing.includes(key) && ' ✓'}</span>)}</> : '—'}</span>
        <State task={task} offset={offset}/>
        <span className="prep-estimate">{t('you')} {duration(estimate([task]))}<small>Codey {duration(estimate([task],true))}</small></span>
        <span className="prep-chevron" aria-hidden>{open?'−':'+'}</span>
      </summary>
      {open && <div className="prep-detail">
        <div className="prep-between"><h3>{t('goal')}</h3><button className="prep-button" onClick={()=>printTask(task.id)}>{t('print')} {task.id}</button></div>
        <p>{task.goal}</p>
        {(task.hook || task.why) && <div className="prep-tip">{[...new Set([task.hook,task.why])].filter(Boolean).join(' ')}</div>}
        {task.steps.map((step,i) => {
          const record = task.records[step.role];
          return <div className={'prep-step'+(current===step.role&&!task.missing.length?' next':'')} key={step.role} data-role={step.role}>
            <div><b>{i+1}. {t('role.'+step.role)}</b><small>{t('planned')} {duration(step.min*60)}</small>
              {record && <small>{t('actual')} <Clock event={record} offset={offset}/></small>}</div>
            <div><ol>{step.items.map(item => <li key={item}>{item}</li>)}</ol>
              {record?.brief && <details><summary>{t('briefTitle')}</summary><p className="prep-note">{record.brief}</p></details>}
              {record?.note && <p className="prep-note">{record.note}</p>}
              <StepControls key={record?.request_id ?? 'pending'} task={task} role={step.role} {...write}/>
            </div>
          </div>;
        })}
        <div className="prep-results">
          <div><b>{t('example')}</b><p>{task.example}</p></div>
          <div><b>{t('success')}</b><p>{task.test}</p></div>
        </div>
        <div className="prep-tip warn"><b>{t('ifWrong')}</b><p>{task.stop}</p></div>
        {task.desc && <p>{task.desc}</p>}
        <div className="prep-actions">
          {href && <a className="prep-link" href={href} target="_blank" rel="noopener">{t('module')} ↗</a>}
          {canBrief(task) && <>
            {assignment(task)}
            <button className="prep-button" aria-pressed={selected.includes(task.id)}
              onClick={()=>setSelected(selected.includes(task.id)?selected.filter(id=>id!==task.id):[...selected,task.id])}>
              {t(selected.includes(task.id)?'unselect':'select')} {task.id}</button>
          </>}
        </div>
      </div>}
    </details>;
  }
  const picked = selected.filter(id=>canBrief(byId(id)));
  return <div className="prep-plan">
    <div className="prep-between">
      <h1>{t('title')}</h1>
      <div className="prep-actions"><button className="prep-button" disabled={busy} onClick={()=>refresh()}>{t('refresh')}</button>
        <button className="prep-button" onClick={()=>window.print()}>{t('print')}</button></div>
    </div>
    <div className="prep-stats">
      <section>{t('prepTime')}<b>{duration(estimate(prep) - prep.flatMap(task=>task.steps).reduce((sum,s)=>sum+(s.role==='Z'?s.min*60:0),0) + 2*900)}</b><small>{t('grouped')}</small></section>
      <section>{t('devTime')}<b>{duration(estimate(prep,true))}</b><small>{t('includes')}</small></section>
      <section>{t('countTime')}<b>{duration(estimate(inventory))}</b><small>{t('orders')}</small></section>
      <section>{t('progress')}<b>{launch.filter(task=>task.status==='done').length} / {launch.length}</b><small>{t('afterLaunch',{n:tasks.length-launch.length})}</small></section>
    </div>
    <nav>{tabs.map(k=><button key={k} data-tab={k} aria-pressed={tab===k}
      onClick={()=>setTab(k)}>{t('tabs.'+k)}</button>)}</nav>
    {problem}
    <div ref={top} className="prep-anchor">
      {!!brief.length && <Brief key={brief.join(',')} tasks={brief.map(byId)} {...write}
        close={()=>{setBrief([]);setSelected([]);}}/>}
    </div>
    {tab==='inbox' ? <>
      <h2>{t('intro')}</h2>
      <div className="prep-results intro">{['give','process','check'].map(item=><div key={item}>
        <b>{t(item)}</b><p>{t(item+'Help')}</p></div>)}</div>
      {offer(initial,'initial')}{offer(followup,'followup')}
      <div className="prep-tip">{dependency('T1')} {t('trial')}</div>
      {offer(costs,'costs')}
      <div className="prep-box"><h3>{t('other')}</h3>
        {tasks.filter(task=>task.ask && ![...initial,...followup,...costs].includes(task.id)).map(task=>
          <p key={task.id}>{dependency(task.id)} {task.ask}</p>)}</div>
    </> : tab==='jobs' ? <>
      <div className="prep-actions prep-tools">
        {filters.map(k=><button className="prep-button" data-filter={k} key={k} aria-pressed={filter===k}
          onClick={()=>setFilter(k)}>{t('filter.'+k)}</button>)}
        <select value={area} aria-label={t('allGroups')} onChange={e=>setArea(e.target.value)}>
          <option value="">{t('allGroups')}</option>
          {groups.map(key=><option key={key} value={key}>{t('group.'+key)}</option>)}
        </select>
        <input type="search" value={query} aria-label={t('search')} placeholder={t('search')} onChange={e=>setQuery(e.target.value)}/>
      </div>
      <div className="prep-between"><small>{visible.length} / {tasks.length} · {t('openHelp')}</small>
        {!!picked.length && <button className="prep-button primary" onClick={()=>showBrief(picked)}>{t('prepare')} {picked.join(', ')}</button>}
        <button className="prep-button" onClick={()=>setOpened(opened.length?[]:visible.map(t=>t.id))}>{t(opened.length?'collapse':'expand')}</button>
      </div>
      {groups.map(key=>{
        const items=visible.filter(task=>task.id[0]===key);
        return items.length>0 && <section key={key} className="prep-box prep-group">
          <div className="prep-between"><h3>{key} · {t('group.'+key)}</h3>
            <small>{t('you')} {duration(estimate(items))} · Codey {duration(estimate(items,true))}</small></div>
          {items.map(row)}
        </section>;
      })}
    </> : <Reports tab={tab} plan={plan} jump={jump}/>}
  </div>;
}
