import React, { useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';

export function InvoiceDialog({ title, busy, onClose, children }: {
  title: string; busy: boolean; onClose: () => void; children: React.ReactNode;
}) {
  const { t } = useTranslation();
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const node = dialog.current;
    node?.showModal?.();
    return () => node?.close?.();
  }, []);
  return <dialog ref={dialog} className="invoice-dialog" aria-label={title} onCancel={event => {
    event.preventDefault();
    if (!busy) onClose();
  }}>
    <header><h2>{title}</h2><button type="button" disabled={busy} onClick={onClose}>{t('common.close')}</button></header>
    {children}
  </dialog>;
}
