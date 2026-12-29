import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { checkPack, disablePack, getPacks, type SupplierPack } from '../../api/receiving';
import { Button } from '../../components/ui/Button.new';

const empty = { box_gtin: '', box_code: '', piece_gtin: '', pieces: '' };
type Key = keyof typeof empty;

export function SupplierPacks({ supplier }: { supplier: string }) {
  const { t } = useTranslation();
  const [rows, setRows] = useState<SupplierPack[]>([]);
  const [input, setInput] = useState(empty);
  const [preview, setPreview] = useState<SupplierPack | null>(null);
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(true);
  const [search, setSearch] = useState('');
  const [count, setCount] = useState('1');
  useEffect(() => {
    let current = true;
    getPacks(supplier).then(data => { if (current) setRows(data); })
      .catch(() => { if (current) setMessage('error'); })
      .finally(() => { if (current) setBusy(false); });
    return () => { current = false; };
  }, [supplier]);

  const valid = !!(input.box_gtin.trim() || input.box_code.trim()) && !!input.piece_gtin.trim()
    && /^\d+$/.test(input.pieces) && Number(input.pieces) >= 2 && Number(input.pieces) <= 999999;
  const change = async (disable?: SupplierPack) => {
    if (busy) return;
    if (disable && !window.confirm(t('supplierPacks.confirmDisable', {
      code: disable.box_gtin || disable.box_code, sku: disable.sku, pieces: disable.pieces,
    }))) return;
    setBusy(true); setMessage('');
    try {
      if (disable?.id) {
        setRows(await disablePack(supplier, disable.id)); setPreview(null); setMessage('disabled');
      } else {
        const item = await checkPack(supplier, {
          box_gtin: input.box_gtin.trim() || null, box_code: input.box_code.trim() || null,
          piece_gtin: input.piece_gtin.trim(), pieces: Number(input.pieces),
        }, preview?.product_id);
        if (!item.id) { setPreview(item); return; }
        setRows(previous => [item, ...previous.filter(row => row.id !== item.id)]);
        setMessage(preview ? 'saved' : 'exists'); setPreview(null); setInput(empty); setSearch('');
      }
    } catch (error) {
      const { code, status } = error as { code?: string; status?: number };
      setPreview(null);
      setMessage(status === 422 ? 'invalid' : status === 403 ? 'admin'
        : code === 'pack_piece_unknown' ? 'missing' : code === 'pack_conflict' ? 'conflict' : 'error');
    } finally { setBusy(false); }
  };
  const quantity = /^\d{1,7}$/.test(count) && Number(count) > 0 ? Number(count) : null;
  const visible = rows.filter(row => [row.sku, row.name, row.box_gtin, row.box_code, row.piece_gtin]
    .some(field => field?.toLowerCase().includes(search.trim().toLowerCase())));
  const summary = (row: SupplierPack, boxes: number) => t('supplierPacks.scanned',
    { boxes, pieces: row.pieces, stock_qty: boxes * row.pieces, piece_gtin: row.piece_gtin });
  return <section className="space-y-4" aria-label={t('supplierPacks.title')}>
    <h3 className="font-semibold">{t('supplierPacks.title')} · {supplier}</h3>
    <p className="text-sm">{t('supplierPacks.help')}</p>
    <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
      {(Object.keys(empty) as Key[]).map(key => <label key={key} className="text-sm">
        {t(`supplierPacks.${key}`)}
        <input className="block w-full mt-1" disabled={busy} value={input[key]} maxLength={key === 'box_code' ? 100 : 14}
          inputMode={key === 'box_code' ? 'text' : 'numeric'} autoComplete="off"
          onKeyDown={e => { if (e.key === 'Enter') e.preventDefault(); }}
          onChange={e => { setInput({ ...input, [key]: e.target.value }); setPreview(null); setMessage(''); }} />
      </label>)}
    </div>
    {preview && <div className="rounded-lg border p-3" role="status">
      <strong>{preview.sku} · {preview.name}</strong>
      <p>{[preview.box_gtin, preview.box_code].filter(Boolean).join(' · ')} → {summary(preview, 1)}</p>
      <p className="text-sm">{t('supplierPacks.verify')}</p>
    </div>}
    <Button disabled={!valid || busy} onClick={() => change()}>{t(preview ? 'supplierPacks.save' : 'supplierPacks.preview')}</Button>
    {message && <p role="status">{t(`supplierPacks.${message}`)}</p>}
    <div className="flex flex-wrap gap-3 items-end">
      <label className="flex-1 text-sm">{t('supplierPacks.find')}
        <input type="search" className="block w-full mt-1" value={search} onChange={e => setSearch(e.target.value)} />
      </label>
      <label className="text-sm">{t('supplierPacks.boxes')}
        <input type="number" min={1} step={1} className="block w-28 mt-1" value={count} onChange={e => setCount(e.target.value)} />
      </label>
    </div>
    {!busy && !message && !visible.length && <p>{t(rows.length ? 'supplierPacks.noMatch' : 'supplierPacks.empty')}</p>}
    {visible.map(row => <div key={row.id} className="flex flex-wrap items-center gap-3 border-t py-2 text-sm">
      <div className="flex-1 break-words"><strong>{row.sku} · {row.name}</strong>
        <p>{[row.box_gtin, row.box_code].filter(Boolean).join(' · ')} → {quantity ? summary(row, quantity) : '—'}</p>
        {!row.box_gtin && <p>{t('supplierPacks.codeOnly')}</p>}
      </div>
      <Button variant="secondary" disabled={busy} onClick={() => change(row)}>{t('supplierPacks.disable')}</Button>
    </div>)}
  </section>;
}
