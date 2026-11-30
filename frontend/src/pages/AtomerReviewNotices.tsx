import React from 'react';
import { useTranslation } from 'react-i18next';
import type { AtomerAvailabilityDetail } from '../api/atomerAvailability';

export function AtomerReviewNotices({ run, showIssues, showPending, openSource, automatic, canRefresh }: {
  run: AtomerAvailabilityDetail; showIssues: () => void; showPending: () => void; openSource: () => void; automatic: boolean; canRefresh: boolean;
}) {
  const { t } = useTranslation();
  const warnings = new Set(run.warnings || []);
  const stale = warnings.has('admin_upload_stale');
  const coverage = run.coverage;
  const sourceIssue = stale || (coverage?.kind && coverage.kind !== 'admin_complete') || !!coverage?.missing_parents;
  const pending = run.summary.unconfirmed || 0;
  const notice = (level: string, message: string, action: string, click: () => void, count = 0, disabled = false) =>
    <div className={'atomer-review-message ' + level}><strong>{t('xtrek.' + level)}</strong><span>{t('xtrek.' + message, { count })}</span>
      <button type="button" disabled={disabled} onClick={click}>{t('xtrek.' + action)}</button></div>;
  return <div className="atomer-review-notices" aria-live="polite">
    {pending > 0 && notice('pending', 'unconfirmedMessage', 'showRows', showPending, pending)}
    {!!coverage?.source_blocked_rows && notice('block', 'blockedCodes', 'showRows', showIssues, coverage.source_blocked_rows)}
    {sourceIssue && <div data-testid="atomer-coverage">{notice('review', stale ? 'staleSource' : 'incompleteSource', automatic ? 'catalogRefresh' : 'catalogGet', openSource, 0, automatic && !canRefresh)}</div>}
    {warnings.has('supplier_evidence_unknown') && notice('info', 'supplierUnknown', 'showRows', showIssues)}
    {warnings.has('history_details_compacted') && <p className="atomer-muted">{t('atomerAvailability.errors.history_details_compacted')}</p>}
  </div>;
}
