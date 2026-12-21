import React, { useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { ItemSplit } from '../../api/suppliers';
import { formatNumber } from '../../utils/format';
import './itemCounts.css';

export type CountColumn = {
  label: string;
  total: number | null;
  linked?: number | null;
  missing?: number | null;
  split?: ItemSplit;
  families?: number | null;
  mapped?: number;
};

/** The first split is visible as soon as the enclosing report is opened. */
export function ItemCounts({ columns, label }: { columns: CountColumn[]; label: string }) {
  const { t, i18n } = useTranslation();
  const [expanded, setExpanded] = useState({ linked: false, missing: false });
  const number = (value?: number | null) => formatNumber(value, i18n.language, 0);
  return <div className="item-counts" role="table" aria-label={label}
    style={{ '--columns': columns.length } as React.CSSProperties}>
    <div role="row">
      <span role="columnheader">{label}</span>
      {columns.map(col => <span key={col.label} role="columnheader">{col.label}</span>)}
    </div>
    {(['total', 'linked', 'missing'] as const).map(key => {
      if (key !== 'total' && !columns.some(col => col[key] != null)) return null;
      const open = key === 'total' || expanded[key];
      const title = t(key === 'total' ? 'itemCounts.total' : 'readiness.' + key);
      return <React.Fragment key={key}>
        <div role="row" className={'item-' + key}>
          <span role="rowheader">{key === 'total' ? title :
            <button type="button" aria-expanded={open} onClick={() => setExpanded(prev => ({ ...prev, [key]: !prev[key] }))}>
              <span aria-hidden="true">{open ? '▾' : '▸'}</span> {title}
            </button>}</span>
          {columns.map(col => <span key={col.label} role="cell">{number(col[key])}</span>)}
        </div>
        {open && (['parents', 'variants'] as const).map(kind =>
          <div key={kind} role="row" className="item-part">
            <span role="rowheader">{t('itemCounts.' + kind)}</span>
            {columns.map(col => <span key={col.label} role="cell">{number(col.split?.[key]?.[kind])}</span>)}
          </div>)}
        {key === 'total' && columns.some(col => col.families != null) &&
          <div role="row" className="item-families">
            <span role="rowheader">{t('itemCounts.families')}</span>
            {columns.map(col => <span key={col.label} role="cell">{number(col.families)}</span>)}
          </div>}
        {key === 'linked' && columns.some(col => col.mapped != null) &&
          <div role="row" className="item-mapped">
            <span role="rowheader">{t('itemCounts.mapped')}</span>
            {columns.map(col => <span key={col.label} role="cell">{number(col.mapped)}</span>)}
          </div>}
      </React.Fragment>;
    })}
  </div>;
}
