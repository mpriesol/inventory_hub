import React from 'react';
import { useTranslation } from 'react-i18next';
import type { PreparationPlan, PreparationTask } from '../../api/preparation';
import { duration, estimate, followup, initial, taskViews, type TaskView } from './model';

interface Props {
  tab: 'schedule' | 'time' | 'how';
  plan: PreparationPlan;
  jump: (id: string) => void;
}

type Row = React.ReactNode[];

function Table({ columns, rows, totals = [] }: { columns: string[]; rows: Row[]; totals?: number[] }) {
  return <div className="prep-table-scroll">
    <table>
      <thead><tr>{columns.map((label, i) => <th key={i} scope="col">{label}</th>)}</tr></thead>
      <tbody>{rows.map((row, i) => <tr key={i}>{row.map((cell, j) => {
        const value = totals.includes(i) ? <strong>{cell}</strong> : cell;
        return j === 0 ? <th key={j} scope="row">{value}</th> : <td key={j}>{value}</td>;
      })}</tr>)}</tbody>
    </table>
  </div>;
}

const inGroups = <T extends PreparationTask>(tasks: T[], groups: string) => tasks.filter(task => groups.includes(task.id[0]));

function byRole(tasks: PreparationTask[], roles: string) {
  if (roles === 'ZPK' || roles === 'C') return estimate(tasks, roles === 'C');
  return tasks.reduce((sum, task) => sum + task.steps.reduce(
    (spent, step) => spent + (roles.includes(step.role) ? step.min * 60 : 0), 0), 0);
}

const range = (low: number, high: number) => low === high ? String(low) : `${low}–${high}`;

function Schedule({ catalog }: Pick<PreparationPlan, 'catalog'>) {
  const { t } = useTranslation(undefined, { keyPrefix: 'preparation.reports.schedule' });
  const hour = 3600;
  const assignment = 15 * 60;
  const prep = byRole(inGroups(catalog, 'PHT'), 'PK') + 2 * assignment;
  const count = estimate(inGroups(catalog, 'I'));
  const select = (...ids: string[]) => catalog.filter(task => ids.includes(task.id));
  const scanning = estimate(select('I2', 'I3'));
  const other = count - scanning;
  const cases = [[2, 3, 15, 15], [4, 4, 18, 18], [5, 6, 20, 25]].map(([a, b, c, d], i) => {
    const minPrep = Math.ceil(prep / (b * hour)), maxPrep = Math.ceil(prep / (a * hour));
    const minCount = Math.ceil(count / (d * hour)), maxCount = Math.ceil(count / (c * hour));
    return [t('cases.' + i), range(a, b) + ' h', range(c, d) + ' h', range(minPrep, maxPrep),
      range(minCount, maxCount), <strong>{range(minPrep + minCount, maxPrep + maxCount)}</strong>];
  });
  const first = select(...initial);
  const second = select(...followup);
  const timing = [
    [assignment + estimate(inGroups(catalog, 'P')), estimate(first, true)],
    [byRole(first, 'K') + assignment, estimate(second, true)],
    [byRole(second, 'K') + estimate(select('T1')), estimate(select('T1'), true)],
    ...[select('I1', 'I2', 'I3', 'I4'), select('I5', 'I6', 'I7', 'I8', 'I9')].map(tasks =>
      [estimate(tasks), estimate(tasks, true)]),
    [prep + count, estimate(inGroups(catalog, 'PHTI'), true)],
  ];
  return <>
    <h2>{t('title')}</h2>
    <p>{t('intro', { prep: duration(prep), inventory: duration(count) })}</p>
    <section className="prep-box">
      <h3>{t('scenarios')}</h3>
      <Table columns={t('columns', { returnObjects: true }) as string[]} rows={cases} totals={[1]} />
      <p>{t('days')}</p>
    </section>
    <div className="prep-tip">
      <strong>{t('oneDay')}</strong>{' '}
      {t('limit', { high: duration(25 * hour - other), low: duration(20 * hour - other),
        other: duration(other), scan: duration(scanning) })}
    </div>
    <section className="prep-box">
      <h3>{t('sequence')}</h3>
      <Table columns={t('steps', { returnObjects: true }) as string[]} totals={[5]}
        rows={timing.map(([team, codey], i) => [
          t('stepNames.' + i), t('team.' + i), duration(team), t('codey.' + i), duration(codey),
        ])} />
      <p>{t('capacity')}</p>
    </section>
    <section className="prep-box">
      <h3>{t('gates')}</h3>
      {(t('conditions', { returnObjects: true }) as string[]).map(line => <p key={line}>{line}</p>)}
      <p>{t('exception')}</p>
    </section>
  </>;
}

function TimeReport({ plan, jump }: Pick<Props, 'plan' | 'jump'>) {
  const { t, i18n } = useTranslation();
  const { t: label } = useTranslation(undefined, { keyPrefix: 'preparation.reports.time' });
  const { events } = plan;
  const catalog = taskViews(plan);
  const formatter = new Intl.DateTimeFormat(i18n.language === 'en' ? 'en-GB' : 'sk-SK', {
    dateStyle: 'medium', timeStyle: 'medium', timeZone: 'Europe/Bratislava',
  });
  const link = (id: string) => <button type="button" className="prep-button" onClick={() => jump(id)}>{id}</button>;

  // The journal stores totals, not deltas. A correction supersedes the earlier value.
  function compare(tasks: TaskView[], roles: string) {
    let count = 0, done = 0, known = 0, actual = 0, expected = 0;
    for (const task of tasks) {
      for (const step of task.steps) {
        if (!roles.includes(step.role)) continue;
        count++;
        const entry = task.records[step.role];
        if (entry?.state !== 'done') continue;
        done++;
        if (entry.seconds == null) continue;
        known++;
        expected += step.min * 60;
        actual += entry.seconds;
      }
    }
    const diff = actual - expected;
    return {
      total: count ? duration(byRole(tasks, roles)) : '—',
      done: count ? done + ' / ' + count : '—',
      known: done ? known + ' / ' + done : '—',
      expected: known ? duration(expected) : '—',
      actual: known ? duration(actual) : '—',
      diff: known ? (diff > 0 ? '+' : '') + duration(diff) : '—',
      mark: known > 0 && known < count ? ' *' : '',
    };
  }
  const groups = ['PHT', 'I', 'PHTI', 'S', 'N', 'K', 'A', 'SNKA'].map((group, i) =>
    ({ name: label('groups.' + i), tasks: inGroups(catalog, group) }));
  const detail = (task: TaskView, roles: string) => {
    const data = compare([task], roles);
    return [data.total, data.actual + data.mark, data.diff + data.mark];
  };
  return <>
    <h2>{label('title')}</h2>
    <p>{label('scope')}</p>
    <section className="prep-box">
      <h3>{label('breakdown')}</h3>
      <Table columns={label('columns', { returnObjects: true }) as string[]} totals={[2, 7]}
        rows={groups.map(({ name, tasks }) => [name,
          ...['Z', 'P', 'K', 'ZPK', 'C'].map(roles => duration(byRole(tasks, roles)))])} />
      <p>{label('batch')}</p>
      <p>{label('later')}</p>
    </section>
    {['ZPK', 'C'].map(roles => <section key={roles} className="prep-box">
      <h3>{label(roles === 'C' ? 'codey' : 'team')}</h3>
      <Table columns={label('compare', { returnObjects: true }) as string[]} totals={[2, 7]}
        rows={groups.map(({ name, tasks }) => {
          const data = compare(tasks, roles);
          return [name, data.total, data.done, data.known, data.expected, data.actual, data.diff];
        })} />
    </section>)}
    <section className="prep-box">
      <h3>{label('journal')}</h3>
      {events.length === 0 ? <p>{label('empty')}</p> : <>
        <p>{label('history')}</p>
        <Table columns={label('journalColumns', { returnObjects: true }) as string[]}
          rows={[...events].reverse().map(e => [
            formatter.format(new Date(e.at)), link(e.id), t('preparation.role.' + e.role),
            label('actions.' + e.action, { defaultValue: e.action }), t('preparation.state.' + e.state),
            duration(e.seconds), e.actor, <>{e.note || (!e.brief && '—')}{e.brief &&
              <details><summary>{t('preparation.briefTitle')}</summary><p className="prep-note">{e.brief}</p></details>}</>,
          ])} />
      </>}
    </section>
    <section className="prep-box">
      <h3>{label('details')}</h3>
      <p>{label('partial')}</p>
      <Table columns={label('taskColumns', { returnObjects: true }) as string[]}
        rows={catalog.map(task => [<>{link(task.id)} {task.title}</>, ...detail(task, 'ZPK'), ...detail(task, 'C')])} />
    </section>
  </>;
}

export function Reports({ tab, plan, jump }: Props) {
  const { t } = useTranslation(undefined, { keyPrefix: 'preparation.reports.how' });
  if (tab === 'schedule') return <Schedule catalog={plan.catalog} />;
  if (tab === 'time') return <TimeReport plan={plan} jump={jump} />;
  const sections = t('sections', { returnObjects: true }) as string[][];
  return <>
    <h2>{t('title')}</h2>
    {sections.map(([title, ...paragraphs]) => <section className="prep-box" key={title}>
      <h3>{title}</h3>
      {paragraphs.map(p => <p key={p}>{p}</p>)}
    </section>)}
    <div className="prep-tip">{t('guard')}</div>
  </>;
}
