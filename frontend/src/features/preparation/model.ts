import type { PreparationEvent, PreparationPlan, PreparationTask, Role, StepState } from '../../api/preparation';

export function duration(seconds: number | null): string {
  if (seconds == null) return '—';
  const value = Math.abs(seconds);
  const fields = [Math.floor(value / 3600), Math.floor(value / 60) % 60, value % 60];
  const parts = fields.map((n, i) => n ? n + [' h', ' min', ' s'][i] : '').filter(Boolean);
  return (seconds < 0 ? '−' : '') + (parts.join(' ') || '0 min');
}

export function elapsed(event: PreparationEvent | undefined, now: number): number | null {
  if (event?.state !== 'running') return event?.seconds ?? null;
  return (event.seconds ?? 0) + Math.max(0, Math.floor((now - Date.parse(event.at)) / 1000));
}

export function estimate(tasks: PreparationTask[], codey = false) {
  return tasks.flatMap(task => task.steps).reduce((sum, step) =>
    sum + ((step.role === 'C') === codey ? step.min * 60 : 0), 0);
}

export const initial = ['H1', 'H2', 'H4', 'H6'];
export const followup = ['H3', 'H5'];
export const costs = ['N1', 'N2'];
export const development = new Set(['H1', 'H2', 'H3', 'H5', 'H6', ...costs]);
export type Status = StepState | 'waiting' | 'review' | 'ready' | 'conditional';

export interface TaskView extends PreparationTask {
  records: Partial<Record<Role, PreparationEvent>>;
  missing: string[];
  pendingFinish: string[];
  next?: Role;
  status: Status;
}

export function taskViews(plan: PreparationPlan): TaskView[] {
  const events = new Map(plan.events.map(row => [row.id + '.' + row.role, row]));
  const last = new Map(plan.catalog.map(t => [t.id, t.steps[t.steps.length - 1].role]));
  const unmet = (key: string) => {
    const [id, role] = key.split('.');
    return events.get(id + '.' + (role || last.get(id)))?.state !== 'done';
  };
  return plan.catalog.map(task => {
    const records: TaskView['records'] = {};
    for (const step of task.steps) records[step.role] = events.get(task.id + '.' + step.role);
    const next = task.steps.find(s => records[s.role]?.state !== 'done')?.role;
    const missing = task.requires.filter(unmet);
    const pendingFinish = (task.finish || []).filter(unmet);
    let status: Status = 'done';
    if (missing.length) status = 'waiting';
    else if (next) {
      status = records[next]?.state ?? (next === 'K' ? 'review' : task.hook ? 'conditional' : 'ready');
    }
    return { ...task, records, next, missing, pendingFinish, status };
  });
}
