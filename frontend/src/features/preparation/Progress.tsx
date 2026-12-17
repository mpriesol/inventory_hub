import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { Change, PreparationEvent, Role } from '../../api/preparation';
import { duration, elapsed, estimate, type TaskView } from './model';

export type Save = (changes: Change[]) => Promise<boolean>;
interface Props { save: Save; busy: boolean; offset: number }

export function Clock({ event, offset }: { event: PreparationEvent; offset: number }) {
  const [time, setTime] = useState(Date.now);
  useEffect(() => {
    if (event.state !== 'running') return;
    const interval = window.setInterval(() => setTime(Date.now()), 1000);
    return () => window.clearInterval(interval);
  }, [event]);
  return <time>{duration(elapsed(event, time + offset))}</time>;
}

function ManualTime({ event, save, busy, onClose }: {
  event?: PreparationEvent; save: (seconds: number | null, note: string) => Promise<boolean>;
  busy: boolean; onClose: () => void;
}) {
  const { t } = useTranslation(undefined, {keyPrefix:'preparation'});
  const [minutes, setMinutes] = useState(event?.seconds == null ? '' : String(Math.floor(event.seconds / 60)));
  const [seconds, setSeconds] = useState(event?.seconds == null ? '' : String(event.seconds % 60));
  const [note, setNote] = useState(event?.note ?? '');
  const total = minutes || seconds ? Number(minutes) * 60 + Number(seconds) : null;
  return <form className="prep-edit" onSubmit={async e => {
    e.preventDefault();
    if (await save(total, note)) onClose();
  }}>
    <small>{t('manualHelp')}</small>
    <div className="prep-actions">
      <label>{t('minutes')}<input type="number" min="0" max="35791393" step="1" value={minutes}
        onChange={e => setMinutes(e.target.value)} /></label>
      <label>{t('seconds')}<input type="number" min="0" max="59" step="1" value={seconds}
        onChange={e => setSeconds(e.target.value)} /></label>
      <label className="prep-grow">{t('note')}<input maxLength={2000} value={note} onChange={e => setNote(e.target.value)} /></label>
      <button className="prep-button primary" disabled={busy}>{t('save')}</button>
      <button className="prep-button" type="button" disabled={busy} onClick={onClose}>{t('cancel')}</button>
    </div>
  </form>;
}

export function StepControls({ task, role, save, busy, offset }: Props & {task: TaskView; role: Role}) {
  const { t } = useTranslation(undefined, {keyPrefix:'preparation'});
  const [mode, setMode] = useState<'complete'|'correct'|'reopen'>();
  const record = task.records[role];
  const active = task.next === role && !task.missing.length;
  const running = record?.state === 'running';
  const canFinish = !(task.steps[task.steps.length - 1].role === role && task.pendingFinish.length);
  const commit = (action: Change['action'], seconds?: number | null, note?: string) =>
    save([{id: task.id, role, action, seconds, note}]);
  const completeLabel = role === 'Z' ? 'submit' : 'complete';
  return <>
    <div className="prep-actions">
      {record && <span className={'prep-badge ' + record.state}>{t('state.' + record.state)} · <Clock event={record} offset={offset}/></span>}
      {active && role !== 'Z' && !record && <button className="prep-button" disabled={busy}
        onClick={() => commit('assign')}>{t('submit')}</button>}
      {active && <button className="prep-button" disabled={busy} onClick={() => {setMode(undefined); void commit(running ? 'pause' : 'start');}}>
        {t(running ? 'pause' : record?.state === 'paused' ? 'resume' : 'start')}</button>}
      {active && canFinish && <button className="prep-button primary" disabled={busy}
        onClick={() => record?.seconds != null ? commit('complete') : setMode('complete')}>{t(completeLabel)}</button>}
      {record && !running && <button className="prep-button" disabled={busy} onClick={() => setMode('correct')}>{t('correct')}</button>}
      {record?.state === 'done' && <button className="prep-button" disabled={busy} onClick={() => setMode('reopen')}>{t('reopen')}</button>}
    </div>
    {active && !canFinish && <small>{t('finishAfter', {ids: task.pendingFinish.join(', ')})}</small>}
    {mode === 'reopen' && <div className="prep-actions">
      <span>{t('reopenHelp')}</span>
      <button className="prep-button" disabled={busy} onClick={async () => {if (await commit('reopen')) setMode(undefined);}}>{t('reopen')}</button>
      <button className="prep-button" disabled={busy} onClick={() => setMode(undefined)}>{t('cancel')}</button>
    </div>}
    {!running && (mode === 'correct' || mode === 'complete') && <ManualTime event={record} busy={busy}
      save={(seconds, note) => commit(mode, seconds, note)} onClose={() => setMode(undefined)} />}
  </>;
}

export function Brief({ tasks, save, busy, offset, close }: Props & {tasks: TaskView[]; close: () => void}) {
  const { t } = useTranslation(undefined, { keyPrefix: 'preparation' });
  const first = tasks[0];
  const event = first.records.Z;
  const ids = tasks.map(task => task.id).join(', ');
  const [manual, setManual] = useState(false);
  const [copied, setCopied] = useState('');
  const [text, setText] = useState(() => t('briefIntro', {ids}) + '\n' +
    tasks.map(task => task.id + ' – ' + task.ask).join('\n') + '\n' + t('briefEnd'));
  const ready = tasks.every(task => !task.missing.length && task.next === 'Z');
  const hasOtherTimer = tasks.slice(1).some(task => task.records.Z != null);
  const submit = async (seconds?: number | null, note?: string) => {
    const ok = await save(tasks.map((task, index) => ({
      id:task.id, role:'Z', action:'complete', seconds: index ? 0 : seconds,
      brief: index ? undefined : text,
      note: [tasks.length > 1 ? t('joint',{ids, id:first.id}) : '', note].filter(Boolean).join(' · ').slice(0,2000)
    })));
    if (ok) close();
    return ok;
  };
  return <section className="prep-box prep-brief">
    <div className="prep-between"><h3>{t('briefTitle')} · {ids}</h3>
      <button className="prep-button" onClick={close}>{t('close')}</button></div>
    <p>{t('briefCosts', {codey:duration(estimate(tasks,true)), checks:duration(tasks.flatMap(task=>task.steps).reduce((sum,s)=>sum+(s.role==='K'?s.min*60:0),0))})}</p>
    <textarea maxLength={8000} aria-label={t('briefTitle')} value={text} rows={tasks.length+4}
      onChange={e=>{setText(e.target.value); setCopied('');}}/>
    <div className="prep-actions"><button className="prep-button" onClick={async () => {
      try { await navigator.clipboard.writeText(text); setCopied('copied'); }
      catch { setCopied('manualCopy'); }
    }}>{t('copy')}</button>
    {copied && <span role="status">{t(copied)}</span>}</div>
    <p>{t('briefHelp')}</p>
    {ready && !hasOtherTimer ? <>
      <div className="prep-actions">
        {event && <Clock event={event} offset={offset} />}
        <button className="prep-button" disabled={busy} onClick={() => {setManual(false); void save([{
          id:first.id,role:'Z',action: event?.state === 'running' ? 'pause' : 'start'
        }]);}}>{t(event?.state === 'running' ? 'pause' : event?.state==='paused' ? 'resume' : 'timeBrief')}</button>
        <button className="prep-button primary" disabled={busy} onClick={() =>
          event?.seconds != null ? submit() : setManual(true)}>{t('submit')}</button>
      </div>
      {manual && <ManualTime busy={busy} save={submit} onClose={()=>setManual(false)}/>}
    </> : <strong>{t('checkSelection')}</strong>}
  </section>;
}
