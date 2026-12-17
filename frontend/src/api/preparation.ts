import { hubRequest } from './access';
import { API_BASE } from './client';

export type Role = 'Z' | 'P' | 'C' | 'K';
export type StepState = 'assigned' | 'running' | 'paused' | 'done';
export interface PreparationStep { role: Role; min: number; items: string[] }
export interface PreparationTask {
  id: string;
  title: string;
  requires: string[];
  finish?: string[];
  steps: PreparationStep[];
  test: string;
  hook: string;
  desc: string;
  goal: string;
  example: string;
  stop: string;
  ask: string;
  kind: string;
  why: string;
}
export interface Change {
  id: string;
  role: Role;
  action: 'assign' | 'start' | 'pause' | 'complete' | 'correct' | 'reopen';
  seconds?: number | null;
  note?: string;
  brief?: string;
}
export interface PreparationEvent extends Change {
  state: StepState;
  seconds: number | null;
  note: string;
  at: string;
  actor: string;
  request_id: string;
}
export interface PreparationPlan {
  catalog: PreparationTask[];
  version: number;
  server_time: string;
  events: PreparationEvent[];
}
export interface Command { request_id: string; version: number; changes: Change[] }

export const loadPlan = (signal?: AbortSignal) =>
  hubRequest<PreparationPlan>(API_BASE + '/priprava', undefined, signal);

export const saveProgress = (command: Command) =>
  hubRequest<PreparationPlan>(API_BASE + '/priprava/events', command);
