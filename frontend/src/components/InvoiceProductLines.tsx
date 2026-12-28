import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { hubUser } from '../api/access';
import type { ArchivedInvoiceDetail, WarmpeacePreview } from '../api/invoiceArchive';
import { invoiceMoney } from '../pages/invoiceArchiveUi';
import { StockCardLink } from './product/StockCardLink';

interface Props {
  invoice: ArchivedInvoiceDetail;
  disabled: boolean;
  onPrepare: (lineIds: number[]) => void;
  onAtomerCards: (ids: number[], hash?: string) => Promise<WarmpeacePreview | null>;
}

export function InvoiceProductLines({ invoice, disabled, onPrepare, onAtomerCards }: Props) {
  const { t, i18n } = useTranslation();
  const [selection, setSelection] = useState<Set<number>>(new Set());
  const eligible = invoice.lines.filter(line => line.can_prepare && !line.draft_id);
  const selected = eligible.filter(line => selection.has(line.id));
  const [preview, setPreview] = useState<WarmpeacePreview | null>(null);
  const canCheck = invoice.supplier_code === 'warmpeace' && invoice.is_parsed && !invoice.archived_at
    && !invoice.receiving_session_id && !invoice.processing?.receipts.length && invoice.processing_status !== 'processed_without_stock'
    && (!hubUser() || hubUser()?.role === 'admin');
  const valid = selected.length > 0 && selected.length <= 100 && selected.every(line =>
    !line.matched_product_id && line.line_type === 'goods' && line.ean && line.card_status !== 'ambiguous');
  const reviewed = valid && preview && preview.items.length === selected.length
    && preview.items.every(item => selected.some(line => line.id === item.line_id && line.ean === item.sku)) ? preview : null;
  const allSelected = eligible.length > 0 && selected.length === eligible.length;
  const money = (value: string | number | null) => invoiceMoney(value, invoice.currency, i18n.language);
  const columns = ['line', 'description', 'quantity', 'unitPrice', 'total_amount', 'ean', 'code', 'linkedProduct'];
  const isAmount = (key: string) => ['quantity', 'unitPrice', 'total_amount'].includes(key);
  function toggle(id: number) {
    setPreview(null);
    setSelection(previous => {
      const next = new Set(previous);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  }

  if (!invoice.lines.length) return <p className="muted">{t(invoice.original_filename ? 'invoiceArchive.noLines' : 'invoiceArchive.noOriginal')}</p>;
  return <>
    {eligible.length > 0 && <div className="actions">
      <label className="check"><input type="checkbox" checked={allSelected}
        ref={node => { if (node) node.indeterminate = selected.length > 0 && !allSelected; }}
        disabled={disabled} data-testid="invoice-select-products" onChange={() => { setPreview(null); setSelection(new Set(allSelected ? [] : eligible.map(line => line.id))); }} />
        {t('invoiceArchive.selectProductsForPreparation')}</label>
      <button type="button" className="primary" disabled={disabled || !selected.length} data-testid="invoice-prepare-selected"
        onClick={() => onPrepare(selected.map(line => line.id))}>{t('invoiceArchive.prepareProducts', { count: selected.length })}</button>
      {canCheck && <button type="button" disabled={disabled || !valid} data-testid="warmpeace-preview"
        onClick={async () => setPreview(await onAtomerCards(selected.map(line => line.id)))}>
        {t('invoiceArchive.checkAtomer')}</button>}
    </div>}
    {reviewed && <section className="notice" data-testid="warmpeace-review">
      <strong>{t('invoiceArchive.checkAtomerHelp', { date: new Date(reviewed.imported_at).toLocaleDateString(i18n.language) })}</strong>
      <ul>{reviewed.items.map(item => <li key={item.line_id}>{item.name} · {item.parent} · {item.sku}</li>)}</ul>
      <button type="button" disabled={disabled} data-testid="warmpeace-save" onClick={async () => {
        setPreview(null);
        await onAtomerCards(reviewed.items.map(item => item.line_id), reviewed.preview_hash);
        setSelection(new Set());
      }}>{t('invoiceArchive.saveAtomer', { count: reviewed.items.length })}</button>
    </section>}
    <div className="table-scroll"><table><thead><tr>
      {eligible.length > 0 && <th scope="col" aria-label={t('receiving.products.select')} title={t('receiving.products.select')}>✓</th>}
      {columns.map(key => <th scope="col" key={key} className={isAmount(key) ? 'amount' : ''}>{t(`invoiceArchive.${key}`)}</th>)}
    </tr></thead><tbody>{invoice.lines.map(line => <tr key={line.id}>
      {eligible.length > 0 && <td>{line.can_prepare && !line.draft_id && <input type="checkbox"
        aria-label={t('receiving.products.selectLine', { name: line.product_name || line.supplier_sku || line.line_number })}
        data-testid={`invoice-select-product-${line.id}`} disabled={disabled} checked={selection.has(line.id)} onChange={() => toggle(line.id)} />}</td>}
      <td>{line.line_number}</td>
      <td className="invoice-product-name" title={line.product_name || undefined}>{line.matched_product_id ? <StockCardLink productId={line.matched_product_id} sku={line.product_sku}>{line.short_product_name || line.product_name || line.product_sku}</StockCardLink> : line.short_product_name || line.product_name || '—'}</td>
      <td className="amount">{line.quantity ?? '—'} {line.unit || '—'}</td>
      <td className="amount">{money(invoice.vat_included ? line.unit_price_with_vat ?? line.unit_price : line.unit_price)}</td>
      <td className="amount">{money(invoice.vat_included ? line.total_price_with_vat ?? line.total_price : line.total_price)}</td>
      <td>{line.b2b_ean ? <>{line.b2b_ean} <small>B2B</small></> : line.display_ean || line.ean || '—'}</td>
      <td>{line.supplier_sku || '—'}
        {typeof line.source_facts?.isdoc_catalogue_id === 'string' &&
          <small className="secondary" title={t('invoiceArchive.isdocCatalogueHelp')}>
            {t('invoiceArchive.isdocCatalogueId', { code: line.source_facts.isdoc_catalogue_id })}
          </small>}
      </td>
      <td>{line.matched_product_id
        ? <StockCardLink productId={line.matched_product_id} sku={line.product_sku}>{line.product_sku || line.product_name}</StockCardLink>
        : line.card_status ? <span title={line.card_status === 'ambiguous' ? t('receiving.products.ambiguousHelp') : undefined}>
          {t(`receiving.products.statuses.${line.card_status}`)}</span> : line.line_type && line.line_type !== 'goods' ? '—' : t('invoiceArchive.unlinked')}
        {line.draft_id ? <span className="secondary"><Link to={`/product-import?draft=${encodeURIComponent(line.draft_id)}`}
          data-testid={`invoice-resume-product-${line.id}`}>{t('receiving.products.continuePreparation')}</Link></span>
          : line.can_prepare && <span className="secondary"><button type="button" disabled={disabled}
            data-testid={`invoice-prepare-product-${line.id}`} onClick={() => onPrepare([line.id])}>
            {t(line.card_status === 'basic_card' ? 'receiving.products.completeCard' : 'receiving.products.createCard')}</button></span>}
      </td>
    </tr>)}</tbody></table></div>
  </>;
}
