import { hubRequest, hubUpload } from './access';

const path = '/api/reports/neprepojene';
export type Snapshot = { revision: string } & (
  { html: string, scriptHash: string } | { html: null, scriptHash: null }
);

export function loadReport(signal: AbortSignal) {
  return hubRequest<Snapshot>(path, undefined, signal);
}

export function publishReport(file: File, expected: string) {
  const form = new FormData();
  form.set('file', file);
  form.set('expected', expected);
  return hubUpload<{ revision: string }>(path, form);
}
