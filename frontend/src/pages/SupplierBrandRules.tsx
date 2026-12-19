import React, { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { BrandRule, SupplierReadinessReport, saveBrandRules } from '../api/suppliers';
import { Button } from '../components/ui/Button.new';

export function SupplierBrandRules({report, saved}: {report: SupplierReadinessReport; saved: () => void}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState('');
  const [all, setAll] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [draft, setDraft] = useState(new Map<string, BrandRule>());
  const state = report.brand_assignments;
  if (!state) return null;
  if (!open) return <Button variant="secondary" onClick={() => setOpen(true)}>{t('readiness.editBrands')}</Button>;
  const rules = new Map(Object.values(state.rules).map(r => [r.name, r]));
  const names = new Set((report.unassigned_brands || []).map(b => b.name).filter(Boolean));
  const sources = new Map<string, string[]>();
  const suppliers = report.items.filter(r => r.card === 'active' && r.code);
  for (const row of report.items) {
    for (const b of row.brands || []) {
      if (!b.name) continue;
      if (all) names.add(b.name);
      const n = (b.coverage.feed.total || 0) + (b.coverage.b2b.total || 0);
      if (n) sources.set(b.name, [...(sources.get(b.name) || []), row.name + ' (' + n + ')']);
    }
  }
  rules.forEach(r => names.add(r.name));
  const visible = [...names].filter(n => n.toLowerCase().includes(search.trim().toLowerCase()));
  function update(rule: BrandRule) {
    const next = new Map(draft);
    const old = rules.get(rule.name);
    if ((old?.supplier ?? null) === rule.supplier && !!old?.links_only === rule.links_only) next.delete(rule.name);
    else next.set(rule.name, rule);
    setDraft(next);
  }
  async function submit() {
    if (!state || busy || !draft.size) return;
    setBusy(true);
    try {
      await saveBrandRules(report.snapshot, state.revision, [...draft.values()]);
      setOpen(false);
      saved();
    } catch { setFailed(true); setBusy(false); }
  }
  return <section className="sr-rules">
    <p>{t('readiness.ruleHelp')}</p>
    <div className="sr-controls">
      <input type="search" aria-label={t('readiness.ruleFind')} placeholder={t('readiness.ruleFind')}
        value={search} onChange={e => setSearch(e.target.value)}/>
      <label><input type="checkbox" checked={all} onChange={e => setAll(e.target.checked)}/>{t('readiness.allNames')}</label>
      <Button loading={busy} disabled={busy || failed || !draft.size || draft.size > 200} onClick={submit}>
        {t('readiness.saveRules', {count: draft.size})}
      </Button>
      <Button variant="secondary" disabled={busy} onClick={() => {setOpen(false); setDraft(new Map()); setFailed(false);}}>
        {t('common.cancel')}
      </Button>
    </div>
    {failed && <p role="alert">{t('readiness.ruleError')}</p>}
    <div className="sr-scroll">
      <table aria-label={t('readiness.editBrands')}>
        <thead><tr><th>{t('readiness.brand')}</th><th>{t('readiness.catalogEvidence')}</th>
          <th>{t('readiness.primary')}</th><th>{t('readiness.linksOnly')}</th></tr></thead>
        <tbody>{visible.map(name => {
          const rule = draft.get(name) || rules.get(name) || {name, supplier: null, links_only: false};
          return <tr className="sr-row" key={name}>
            <th scope="row">{name}{draft.has(name) && ' *'}</th>
            <td data-label={t('readiness.catalogEvidence')}>{sources.get(name)?.join(', ') || '—'}</td>
            <td data-label={t('readiness.primary')}>
              <select aria-label={t('readiness.primary') + ' · ' + name} value={rule.supplier ?? ''} disabled={busy}
                onChange={e => update({name, supplier: e.target.value || null, links_only: !!e.target.value && rule.links_only})}>
                <option value="">{t('readiness.noRule')}</option>
                {rule.supplier && !suppliers.some(r => r.code === rule.supplier) &&
                  <option value={rule.supplier} disabled>{rule.supplier}</option>}
                {suppliers.map(s => <option key={s.code} value={s.code!}>{s.name}</option>)}
              </select>
            </td>
            <td data-label={t('readiness.linksOnly')}><input type="checkbox" disabled={busy || !rule.supplier}
              aria-label={t('readiness.linksOnly') + ' · ' + name} checked={rule.links_only}
              onChange={e => update({...rule, links_only: e.target.checked})}/></td>
          </tr>;
        })}</tbody>
      </table>
    </div>
  </section>;
}
