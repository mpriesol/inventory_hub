import React from 'react';
import { useTranslation } from 'react-i18next';
import './HubSection.css';

export function HubSection({ title, children, id, open = true }: {
  title: string; children: React.ReactNode; id?: string; open?: boolean;
}) {
  const { t } = useTranslation();
  return <details className="hub-section" open={open} id={id}>
    <summary><strong>{title}</strong><span className="hub-section-open">{t('sections.collapse')} ▴</span>
      <span className="hub-section-closed">{t('sections.expand')} ▾</span></summary>
    <div className="hub-section-body">{children}</div>
  </details>;
}
export function showHubSection(id: string) {
  const section = document.getElementById(id) as HTMLDetailsElement | null;
  if (section) { section.open = true; section.scrollIntoView?.({ block: 'start' }); section.querySelector('summary')?.focus(); }
}
