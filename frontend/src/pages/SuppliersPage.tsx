// src/pages/SuppliersPage.tsx
// Complete suppliers management page with editor, history, and validation

import { ZookeeCodeReconciliation } from '../components/ZookeeCodeReconciliation';
import { InvoiceUploadModal } from '../components/InvoiceUploadModal';
import React, { useState, useEffect, useCallback } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
  Package,
  Plus,
  Settings,
  RefreshCw,
  Upload,
  History,
  CheckCircle,
  AlertTriangle,
  XCircle,
  ChevronRight,
  Save,
  X,
  Eye,
  EyeOff,
  Code,
  FileText,
  Truck,
  Globe,
  Key,
  Trash2,
  RotateCcw,
  FileUp,
  Check,
  AlertCircle,
} from 'lucide-react';
import { Button } from '../components/ui/Button.new';
import { Modal } from '../components/ui/Modal';
import { HuskyConnectorSettings } from '../features/suppliers/HuskyConnectorSettings';
import { SupplierPacks } from '../features/suppliers/SupplierPacks';
import { SlogerCredentials } from '../features/suppliers/SlogerCredentials';
import {
  listSuppliers,
  getSupplierConfig,
  updateSupplierConfig,
  createSupplier,
  getSupplierHistory,
  getSupplierHistoryVersion,
  restoreSupplierVersion,
  validateSupplierConfig,
  deleteSupplier,
  SupplierSummary,
  SupplierConfig,
  SupplierHistoryEntry,
  ValidationResult,
} from '../api/suppliers';

// -----------------------------------------------------------------------------
// Supplier List Component
// -----------------------------------------------------------------------------
interface SupplierCardProps {
  supplier: SupplierSummary;
  onEdit: (code: string) => void;
  onCatalog: (code: string) => void;
  onMapping: (code: string) => void;
}

function SupplierCard({ supplier, onEdit, onCatalog, onMapping }: SupplierCardProps) {
  const { t } = useTranslation();
  const strategyLabels: Record<string, string> = {
    'paul-lange-web': 'Auto-download',
    'web': 'Web scraping',
    'manual': 'Manuálny upload',
    'api': 'API',
    'disabled': 'Vypnuté',
  };

  const feedModeLabels: Record<string, string> = {
    'remote': 'Online',
    'ariga-b2b': 'ARIGA B2B',
    'local': 'Lokálny',
    'none': 'Žiadny',
  };

  return (
    <div
      className="rounded-xl border p-4 transition-all cursor-pointer group"
      style={{
        backgroundColor: 'var(--color-bg-secondary)',
        borderColor: 'var(--color-border-subtle)',
      }}
      onClick={() => onEdit(supplier.code)}
      onMouseEnter={(e) => {
        e.currentTarget.style.borderColor = 'var(--color-border-accent)';
        e.currentTarget.style.backgroundColor = 'var(--color-bg-tertiary)';
      }}
      onMouseLeave={(e) => {
        e.currentTarget.style.borderColor = 'var(--color-border-subtle)';
        e.currentTarget.style.backgroundColor = 'var(--color-bg-secondary)';
      }}
    >
      <div className="flex items-start justify-between">
        <div className="flex items-center gap-3">
          <div
            className="w-10 h-10 rounded-lg flex items-center justify-center"
            style={{ backgroundColor: 'var(--color-accent-subtle)' }}
          >
            <Package size={20} style={{ color: 'var(--color-accent)' }} />
          </div>
          <div>
            <h3
              className="font-medium"
              style={{ color: 'var(--color-text-primary)', fontFamily: 'var(--font-display)' }}
            >
              {supplier.name}
            </h3>
            <p className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
              {supplier.product_prefix ? `${supplier.product_prefix} prefix` : 'Bez prefixu'}
              {' • '}
              {supplier.invoice_count} faktúr
              {' • '}
              Feed: {feedModeLabels[supplier.feed_mode] || supplier.feed_mode}
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <span
            className={`px-2 py-0.5 rounded-full text-xs font-medium ${
              supplier.is_active
                ? 'bg-green-500/10 text-green-400'
                : 'bg-gray-500/10 text-gray-400'
            }`}
          >
            {supplier.is_active ? '● Aktívny' : '○ Neaktívny'}
          </span>
          <ChevronRight
            size={18}
            className="opacity-0 group-hover:opacity-100 transition-opacity"
            style={{ color: 'var(--color-text-tertiary)' }}
          />
        </div>
      </div>
      <div className="mt-3 flex items-center gap-4 text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
        <span>{strategyLabels[supplier.download_strategy] || supplier.download_strategy}</span>
        {supplier.last_invoice_date && (
          <span>Posledná faktúra: {supplier.last_invoice_date}</span>
        )}
      </div>
      {supplier.config_error && <p role="alert" className="mt-3 text-sm text-red-400">{t('suppliers.prefixConfigError', { code: supplier.config_error })}</p>}
      <Button variant="secondary" size="sm" className="mt-4" icon={<Package size={14} />}
        onClick={(event) => { event.stopPropagation(); onCatalog(supplier.code); }}>
        {t('catalog.openCatalog')}
      </Button>
      <Button variant="ghost" size="sm" className="mt-4 ml-2" icon={<Settings size={14} />}
        onClick={(event) => { event.stopPropagation(); onMapping(supplier.code); }}>
        {t('feedMapping.open')}
      </Button>
    </div>
  );
}

// -----------------------------------------------------------------------------
// Create Supplier Modal
// -----------------------------------------------------------------------------
interface CreateSupplierModalProps {
  open: boolean;
  onClose: () => void;
  onCreated: () => void;
}

function CreateSupplierModal({ open, onClose, onCreated }: CreateSupplierModalProps) {
  const { t } = useTranslation();
  const [code, setCode] = useState('');
  const [name, setName] = useState('');
  const [prefix, setPrefix] = useState('');
  const [strategy, setStrategy] = useState('manual');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!code.trim() || !name.trim()) {
      setError('Kód a názov sú povinné');
      return;
    }

    setLoading(true);
    setError(null);
    try {
      await createSupplier({
        code: code.trim(),
        name: name.trim(),
        product_prefix: prefix.trim(),
        download_strategy: strategy,
      });
      onCreated();
      onClose();
      setCode('');
      setName('');
      setPrefix('');
      setStrategy('manual');
    } catch (err: any) {
      setError(err.detail?.code === 'supplier_identity_conflict'
        ? t('readiness.duplicateSupplier') : err.message || 'Nepodarilo sa vytvoriť dodávateľa');
    } finally {
      setLoading(false);
    }
  };

  return (
    <Modal open={open} onClose={onClose} title="Nový dodávateľ" align="center">
      <form onSubmit={handleSubmit} className="space-y-4">
        {error && (
          <div className="p-3 rounded-lg bg-red-500/10 border border-red-500/30 text-red-400 text-sm">
            {error}
          </div>
        )}

        <div>
          <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
            Kód dodávateľa *
          </label>
          <input
            type="text"
            value={code}
            onChange={(e) => setCode(e.target.value.toLowerCase().replace(/\s+/g, '-'))}
            placeholder="napr. shimano-europe"
            className="w-full"
            autoFocus
          />
          <p className="text-xs mt-1" style={{ color: 'var(--color-text-tertiary)' }}>
            Použije sa ako názov priečinka. Len malé písmená a pomlčky.
          </p>
        </div>

        <div>
          <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
            Názov *
          </label>
          <input
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="napr. Shimano Europe"
            className="w-full"
          />
        </div>

        <div>
          <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
            {t('suppliers.productPrefix')} *
          </label>
          <input
            type="text"
            value={prefix}
            required
            maxLength={20}
            onChange={(e) => setPrefix(e.target.value.toUpperCase())}
            placeholder="napr. SE-"
            className="w-full"
          />
          <p className="text-xs mt-1" style={{ color: 'var(--color-text-tertiary)' }}>{t('suppliers.prefixHelp')}</p>
        </div>

        <div>
          <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
            Stratégia sťahovania faktúr
          </label>
          <select
            value={strategy}
            onChange={(e) => setStrategy(e.target.value)}
            className="w-full"
          >
            <option value="manual">Manuálny upload</option>
            <option value="web">Web scraping</option>
            <option value="api">API</option>
            <option value="disabled">Vypnuté</option>
          </select>
        </div>

        <div className="flex gap-3 justify-end pt-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            Zrušiť
          </Button>
          <Button type="submit" loading={loading}>
            Vytvoriť
          </Button>
        </div>
      </form>
    </Modal>
  );
}

// -----------------------------------------------------------------------------
// Supplier Editor
// -----------------------------------------------------------------------------
interface SupplierEditorProps {
  code: string;
  onClose: () => void;
  onSaved: () => void;
}

type EditorTab = 'general' | 'prices' | 'feeds' | 'invoices' | 'packs' | 'mapping' | 'json' | 'history';

function validPriceCoefficient(value: unknown): boolean {
  return (typeof value === 'number' || (typeof value === 'string' && /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(value.trim())))
    && Number.isFinite(Number(value)) && Number(value) > 0;
}

function validPriceCoefficients(value: unknown): boolean {
  if (value === undefined || value === null) return true;
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const brands = Object.keys(value);
  return brands.every(brand => brand.trim() !== '')
    && new Set(brands.map(brand => brand.trim().toUpperCase())).size === brands.length
    && Object.values(value).every(validPriceCoefficient);
}

function SupplierEditor({ code, onClose, onSaved }: SupplierEditorProps) {
  const { t } = useTranslation();
  const [activeTab, setActiveTab] = useState<EditorTab>('general');
  const [config, setConfig] = useState<SupplierConfig | null>(null);
  const [originalConfig, setOriginalConfig] = useState<SupplierConfig | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [hasChanges, setHasChanges] = useState(false);
  const [showPasswords, setShowPasswords] = useState(false);
  const [jsonInvalid, setJsonInvalid] = useState(false);
  const pricesInvalid = !validPriceCoefficients(config?.adapter_settings?.price_coefficients);

  // History state
  const [history, setHistory] = useState<SupplierHistoryEntry[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [selectedHistoryVersion, setSelectedHistoryVersion] = useState<string | null>(null);
  const [historyConfig, setHistoryConfig] = useState<SupplierConfig | null>(null);

  // Validation state
  const [validation, setValidation] = useState<ValidationResult | null>(null);
  const [validating, setValidating] = useState(false);

  // Upload state
  const [showInvoiceUpload, setShowInvoiceUpload] = useState(false);

  // Load config
  useEffect(() => {
    loadConfig();
  }, [code]);

  const loadConfig = async () => {
    setLoading(true);
    setError(null);
    try {
      const cfg = await getSupplierConfig(code);
      setConfig(cfg);
      setOriginalConfig(JSON.parse(JSON.stringify(cfg)));
      setHasChanges(false);
    } catch (err: any) {
      setError(err.message || 'Nepodarilo sa načítať konfiguráciu');
    } finally {
      setLoading(false);
    }
  };

  // Load history when tab changes
  useEffect(() => {
    if (activeTab === 'history') {
      loadHistory();
    }
  }, [activeTab, code]);

  const loadHistory = async () => {
    setHistoryLoading(true);
    try {
      const h = await getSupplierHistory(code);
      setHistory(h);
    } catch (err) {
      console.error('Failed to load history:', err);
    } finally {
      setHistoryLoading(false);
    }
  };

  // Update config helper
  const updateConfig = useCallback((updater: (cfg: SupplierConfig) => SupplierConfig) => {
    setConfig((prev) => {
      if (!prev) return prev;
      const updated = updater({ ...prev });
      setHasChanges(JSON.stringify(updated) !== JSON.stringify(originalConfig));
      return updated;
    });
  }, [originalConfig]);

  // Save config
  const handleSave = async () => {
    if (!config || pricesInvalid || (activeTab === 'json' && jsonInvalid)) return;
    setSaving(true);
    setError(null);
    try {
      const savedConfig = await updateSupplierConfig(code, config);
      setConfig(savedConfig);
      setOriginalConfig(JSON.parse(JSON.stringify(savedConfig)));
      setHasChanges(false);
      onSaved();
    } catch (err: any) {
      setError(err.message || 'Nepodarilo sa uložiť');
    } finally {
      setSaving(false);
    }
  };

  // Validate config
  const handleValidate = async (checkUrls: boolean = false) => {
    setValidating(true);
    try {
      const result = await validateSupplierConfig(code, checkUrls);
      setValidation(result);
    } catch (err: any) {
      setError(err.message);
    } finally {
      setValidating(false);
    }
  };

  // Restore from history
  const handleRestore = async (version: string) => {
    if (!confirm('Naozaj chcete obnoviť túto verziu? Aktuálna konfigurácia bude uložená do histórie.')) {
      return;
    }
    try {
      const restored = await restoreSupplierVersion(code, version);
      setConfig(restored);
      setOriginalConfig(JSON.parse(JSON.stringify(restored)));
      setHasChanges(false);
      setActiveTab('general');
      await loadHistory();
    } catch (err: any) {
      setError(err.message);
    }
  };

  // View history version
  const handleViewHistoryVersion = async (version: string) => {
    try {
      const cfg = await getSupplierHistoryVersion(code, version);
      setHistoryConfig(cfg);
      setSelectedHistoryVersion(version);
    } catch (err: any) {
      setError(err.message);
    }
  };

  // Tab definitions
  const tabs: { id: EditorTab; label: string; icon: React.ReactNode }[] = [
    { id: 'general', label: 'Obecné', icon: <Settings size={16} /> },
    { id: 'prices', label: t('suppliers.tabs.prices'), icon: <FileText size={16} /> },
    { id: 'feeds', label: 'Feedy', icon: <Globe size={16} /> },
    { id: 'invoices', label: 'Faktúry', icon: <FileText size={16} /> },
    { id: 'packs', label: t('supplierPacks.title'), icon: <Package size={16} /> },
    { id: 'mapping', label: t('feedMapping.invoiceMapping'), icon: <Truck size={16} /> },
    { id: 'json', label: 'JSON', icon: <Code size={16} /> },
    { id: 'history', label: 'História', icon: <History size={16} /> },
  ];

  if (loading) {
    return (
      <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60">
        <div className="animate-pulse" style={{ color: 'var(--color-text-tertiary)' }}>
          Načítavam...
        </div>
      </div>
    );
  }

  if (!config) {
    return (
      <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60">
        <div className="p-6 rounded-xl" style={{ backgroundColor: 'var(--color-bg-secondary)' }}>
          <p style={{ color: 'var(--color-error)' }}>{error || 'Konfigurácia nenájdená'}</p>
          <Button variant="secondary" onClick={onClose} className="mt-4">
            Zavrieť
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className="fixed inset-0 z-50">
      {/* Backdrop */}
      <div className="absolute inset-0 bg-black/60" onClick={onClose} />

      {/* Editor panel */}
      <div
        className="absolute inset-y-0 right-0 w-full max-w-4xl overflow-hidden flex flex-col"
        style={{ backgroundColor: 'var(--color-bg-primary)' }}
      >
        {/* Header */}
        <div
          className="flex items-center justify-between px-6 py-4 border-b"
          style={{ borderColor: 'var(--color-border-subtle)' }}
        >
          <div className="flex items-center gap-3">
            <button
              onClick={onClose}
              className="p-2 rounded-lg transition-colors"
              style={{ color: 'var(--color-text-secondary)' }}
              onMouseEnter={(e) => (e.currentTarget.style.backgroundColor = 'var(--color-bg-secondary)')}
              onMouseLeave={(e) => (e.currentTarget.style.backgroundColor = 'transparent')}
            >
              <X size={20} />
            </button>
            <div>
              <h2
                className="text-lg font-semibold"
                style={{ color: 'var(--color-text-primary)', fontFamily: 'var(--font-display)' }}
              >
                {config.name || code}
              </h2>
              <p className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
                {code}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            {hasChanges && (
              <span className="text-xs px-2 py-1 rounded-full bg-amber-500/20 text-amber-400">
                Neuložené zmeny
              </span>
            )}
            <Button
              variant="secondary"
              size="sm"
              onClick={() => handleValidate(false)}
              loading={validating}
              icon={<CheckCircle size={16} />}
            >
              Validovať
            </Button>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => handleValidate(true)}
              loading={validating}
              icon={<Globe size={16} />}
            >
              Test URL
            </Button>
            <Button
              onClick={handleSave}
              loading={saving}
              disabled={!hasChanges || pricesInvalid || (activeTab === 'json' && jsonInvalid)}
              icon={<Save size={16} />}
            >
              Uložiť
            </Button>
          </div>
        </div>

        <p className="px-6 py-3 text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
          {t('security.savedSecretsHelp')}
        </p>

        {/* Error/Validation display */}
        {(error || validation || pricesInvalid) && (
          <div className="px-6 py-3 space-y-2">
            {pricesInvalid && <p role="alert" className="text-sm text-red-400">{t('suppliers.prices.invalid')}</p>}
            {error && (
              <div className="p-3 rounded-lg bg-red-500/10 border border-red-500/30 text-red-400 text-sm flex items-center gap-2">
                <XCircle size={16} />
                {error}
                <button onClick={() => setError(null)} className="ml-auto">
                  <X size={14} />
                </button>
              </div>
            )}
            {validation && (
              <div
                className={`p-3 rounded-lg border text-sm ${
                  validation.valid
                    ? 'bg-green-500/10 border-green-500/30 text-green-400'
                    : 'bg-amber-500/10 border-amber-500/30 text-amber-400'
                }`}
              >
                <div className="flex items-center gap-2 font-medium">
                  {validation.valid ? <CheckCircle size={16} /> : <AlertTriangle size={16} />}
                  {validation.valid ? 'Konfigurácia je platná' : 'Nájdené problémy'}
                </div>
                {validation.errors.length > 0 && (
                  <ul className="mt-2 space-y-1 text-red-400">
                    {validation.errors.map((e, i) => (
                      <li key={i}>• {e}</li>
                    ))}
                  </ul>
                )}
                {validation.warnings.length > 0 && (
                  <ul className="mt-2 space-y-1">
                    {validation.warnings.map((w, i) => (
                      <li key={i}>⚠ {w}</li>
                    ))}
                  </ul>
                )}
                {validation.feed_url_reachable !== null && (
                  <p className="mt-2">
                    Feed URL: {validation.feed_url_reachable ? '✓ Dostupná' : '✗ Nedostupná'}
                  </p>
                )}
                {validation.login_url_reachable !== null && (
                  <p>
                    Login URL: {validation.login_url_reachable ? '✓ Dostupná' : '✗ Nedostupná'}
                  </p>
                )}
                <button
                  onClick={() => setValidation(null)}
                  className="mt-2 text-xs underline"
                >
                  Zavrieť
                </button>
              </div>
            )}
          </div>
        )}

        {/* Tabs */}
        <div
          className="flex gap-1 px-6 py-2 border-b overflow-x-auto"
          style={{ borderColor: 'var(--color-border-subtle)' }}
        >
          {tabs.map((tab) => (
            <button
              key={tab.id}
              onClick={() => setActiveTab(tab.id)}
              className={`flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-medium transition-colors whitespace-nowrap ${
                activeTab === tab.id ? 'bg-amber-500/20 text-amber-400' : ''
              }`}
              style={{
                color: activeTab === tab.id ? undefined : 'var(--color-text-secondary)',
              }}
              onMouseEnter={(e) => {
                if (activeTab !== tab.id) {
                  e.currentTarget.style.backgroundColor = 'var(--color-bg-secondary)';
                }
              }}
              onMouseLeave={(e) => {
                if (activeTab !== tab.id) {
                  e.currentTarget.style.backgroundColor = 'transparent';
                }
              }}
            >
              {tab.icon}
              {tab.label}
            </button>
          ))}
        </div>

        {/* Content */}
        <div className="flex-1 overflow-y-auto p-6">
          {activeTab === 'general' && (
            <><GeneralTab
              config={config}
              identity={originalConfig}
              updateConfig={updateConfig}
              showPasswords={showPasswords}
              setShowPasswords={setShowPasswords}
            />{code === 'sloger' && <SlogerCredentials />}{code === 'husky' && <HuskyConnectorSettings config={config} updateConfig={updateConfig} />}</>
          )}
          {activeTab === 'prices' && (
            <PricesTab config={config} updateConfig={updateConfig} />
          )}
          {activeTab === 'feeds' && (
            <FeedsTab
              supplier={code}
              config={config}
              updateConfig={updateConfig}
              showPasswords={showPasswords}
            />
          )}
          {activeTab === 'invoices' && (
            <InvoicesTab
              config={config}
              updateConfig={updateConfig}
              showPasswords={showPasswords}
              onUpload={() => setShowInvoiceUpload(true)}
              uploading={false}
            />
          )}
          {activeTab === 'packs' && <SupplierPacks key={code} supplier={code} />}
          {activeTab === 'mapping' && (
            <MappingTab config={config} updateConfig={updateConfig} />
          )}
          {activeTab === 'json' && (
            <JsonTab config={config} setConfig={setConfig} setHasChanges={setHasChanges} originalConfig={originalConfig} setInvalid={setJsonInvalid} />
          )}
          {activeTab === 'history' && (
            <HistoryTab
              history={history}
              loading={historyLoading}
              selectedVersion={selectedHistoryVersion}
              historyConfig={historyConfig}
              onViewVersion={handleViewHistoryVersion}
              onRestore={handleRestore}
              onClose={() => {
                setSelectedHistoryVersion(null);
                setHistoryConfig(null);
              }}
            />
          )}
        </div>

        <InvoiceUploadModal open={showInvoiceUpload} initialSupplier={code} onClose={() => setShowInvoiceUpload(false)} />
      </div>
    </div>
  );
}

// -----------------------------------------------------------------------------
// Tab Components
// -----------------------------------------------------------------------------

interface TabProps {
  config: SupplierConfig;
  updateConfig: (updater: (cfg: SupplierConfig) => SupplierConfig) => void;
  showPasswords?: boolean;
  setShowPasswords?: (show: boolean) => void;
}

function GeneralTab({ config, updateConfig, showPasswords, setShowPasswords, identity }: TabProps & { identity: SupplierConfig | null }) {
  const { t } = useTranslation();

  return (
    <div className="space-y-6 max-w-2xl">
      <div>
        <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
          Názov dodávateľa
        </label>
        <input
          type="text"
          value={config.name || ''}
          onChange={(e) =>
            updateConfig((cfg) => ({ ...cfg, name: e.target.value }))
          }
          className="w-full"
        />
      </div>

      <div className="flex items-center gap-3">
        <input
          type="checkbox"
          id="isActive"
          checked={config.is_active !== false}
          onChange={(e) =>
            updateConfig((cfg) => ({ ...cfg, is_active: e.target.checked }))
          }
        />
        <label htmlFor="isActive" style={{ color: 'var(--color-text-secondary)' }}>
          Aktívny dodávateľ
        </label>
      </div>

      <div className="grid grid-cols-2 gap-4">
        <div>
          <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
            Mena
          </label>
          <select
            value={config.adapter_settings?.currency || 'EUR'}
            onChange={(e) =>
              updateConfig((cfg) => ({
                ...cfg,
                adapter_settings: { ...cfg.adapter_settings, currency: e.target.value },
              }))
            }
            className="w-full"
          >
            <option value="EUR">EUR</option>
            <option value="CZK">CZK</option>
            <option value="USD">USD</option>
          </select>
        </div>
        <div>
          <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
            DPH sadzba (%)
          </label>
          <input
            type="number"
            value={config.adapter_settings?.vat_rate || 20}
            onChange={(e) =>
              updateConfig((cfg) => ({
                ...cfg,
                adapter_settings: { ...cfg.adapter_settings, vat_rate: parseInt(e.target.value) || 0 },
              }))
            }
            className="w-full"
          />
        </div>
      </div>

      <div>
        <label htmlFor="supplier-default-shop" className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
          {t('suppliers.defaultShop')}
        </label>
        <select id="supplier-default-shop" value={config.default_shop || ''} className="w-full"
          onChange={event => updateConfig(cfg => ({ ...cfg, default_shop: event.target.value as SupplierConfig['default_shop'] }))}>
          <option value="">{t('suppliers.defaultShopUnset')}</option>
          <option value="biketrek">BIKETREK</option><option value="xtrek">xTrek</option>
        </select>
        <p className="text-xs mt-1" style={{ color: 'var(--color-text-tertiary)' }}>{t('suppliers.defaultShopHelp')}</p>
      </div>

      <div>
        <label htmlFor="supplier-product-prefix" className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
          {t('suppliers.productPrefix')}
        </label>
        <input
          id="supplier-product-prefix"
          type="text"
          maxLength={20}
          disabled={identity?.product_prefix_locked !== false}
          aria-describedby="supplier-prefix-help"
          value={config.adapter_settings?.mapping?.postprocess?.product_code_prefix || ''}
          onChange={(e) =>
            updateConfig((cfg) => ({
              ...cfg,
              adapter_settings: {
                ...cfg.adapter_settings,
                mapping: {
                  ...cfg.adapter_settings?.mapping,
                  postprocess: {
                    ...cfg.adapter_settings?.mapping?.postprocess,
                    product_code_prefix: e.target.value,
                  },
                },
              },
            }))
          }
          placeholder="napr. PL-"
          className="w-full"
        />
        <p id="supplier-prefix-help" className="text-xs mt-1" style={{ color: 'var(--color-text-tertiary)' }}>
          {t(identity?.product_prefix_locked === true ? 'suppliers.prefixLocked' : identity?.product_prefix_locked === false ? 'suppliers.prefixHelp' : 'suppliers.prefixStatusUnknown')}
        </p>
      </div>

      <fieldset className="space-y-3">
        <legend className="text-sm font-medium" style={{ color: 'var(--color-text-primary)' }}>
          {t('suppliers.availability.title')}
        </legend>
        <p id="supplier-availability-help" className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
          {t('suppliers.availability.help')}
        </p>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          {(['orderable', ...(config.adapter_settings?.availability?.unavailable !== undefined ? ['unavailable' as const] : []), 'unknown'] as const).map((key) => (
            <div key={key}>
              <label htmlFor={`supplier-availability-${key}`} className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
                {t(`suppliers.availability.${key}`)}
              </label>
              <input
                id={`supplier-availability-${key}`}
                type="text"
                maxLength={100}
                value={config.adapter_settings?.availability?.[key] ?? (key === 'orderable' ? 'do 5 dní' : 'overíme')}
                placeholder={key === 'orderable' ? 'do 5 dní' : 'overíme'}
                aria-describedby="supplier-availability-help supplier-availability-defaults"
                onChange={(e) => {
                  const value = e.target.value;
                  updateConfig((cfg) => ({
                    ...cfg,
                    adapter_settings: {
                      ...cfg.adapter_settings,
                      availability: { ...cfg.adapter_settings?.availability, [key]: value },
                    },
                  }));
                }}
                className="w-full"
              />
            </div>
          ))}
        </div>
        <p id="supplier-availability-defaults" className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
          {t('suppliers.availability.defaults')}
        </p>
      </fieldset>

      {config.code === 'zookee' && <ZookeeCodeReconciliation />}

      <div className="flex items-center gap-3 pt-4 border-t" style={{ borderColor: 'var(--color-border-subtle)' }}>
        <button
          onClick={() => setShowPasswords?.(!showPasswords)}
          className="flex items-center gap-2 text-sm"
          style={{ color: 'var(--color-text-tertiary)' }}
        >
          {showPasswords ? <EyeOff size={16} /> : <Eye size={16} />}
          {showPasswords ? 'Skryť heslá' : 'Zobraziť heslá'}
        </button>
      </div>
    </div>
  );
}

function PricesTab({ config, updateConfig }: TabProps) {
  const { t } = useTranslation();
  const [newBrand, setNewBrand] = useState('');
  const rawCoefficients = config.adapter_settings?.price_coefficients;
  const coefficients = rawCoefficients && typeof rawCoefficients === 'object' && !Array.isArray(rawCoefficients) ? rawCoefficients : {};
  const brands = Object.keys(coefficients).sort((a, b) => a.localeCompare(b));
  const brandKey = newBrand.trim().toUpperCase();
  const duplicate = brands.some(brand => brand.trim().toUpperCase() === brandKey);

  const updateCoefficient = (brand: string, value: number | string) => {
    updateConfig(cfg => ({
      ...cfg,
      adapter_settings: {
        ...cfg.adapter_settings,
        price_coefficients: { ...cfg.adapter_settings?.price_coefficients, [brand]: value },
      },
    }));
  };

  return (
    <div className="space-y-4 max-w-2xl">
      <h3 className="font-medium" style={{ color: 'var(--color-text-primary)' }}>{t('suppliers.prices.title')}</h3>
      <p id="supplier-prices-help" className="text-sm" style={{ color: 'var(--color-text-secondary)' }}>{t('suppliers.prices.help')}</p>
      <p className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>{t('suppliers.prices.importHelp')}</p>
      {brands.length > 0 ? (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr className="text-left" style={{ color: 'var(--color-text-secondary)' }}>
              <th scope="col" className="py-2 pr-4">{t('suppliers.prices.brand')}</th>
              <th scope="col" className="py-2">{t('suppliers.prices.coefficient')}</th>
            </tr></thead>
            <tbody>{brands.map(brand => (
              <tr key={brand} className="border-t" style={{ borderColor: 'var(--color-border-subtle)' }}>
                <th scope="row" className="py-2 pr-4 font-normal text-left">
                  <label htmlFor={`supplier-price-coefficient-${encodeURIComponent(brand)}`}>{brand}</label>
                </th>
                <td className="py-2">
                  <input
                    id={`supplier-price-coefficient-${encodeURIComponent(brand)}`}
                    data-price-brand={brand}
                    type="number"
                    step="any"
                    min="0"
                    className="w-32"
                    aria-label={t('suppliers.prices.brandCoefficient', { brand })}
                    aria-describedby="supplier-prices-help"
                    aria-invalid={!validPriceCoefficient(coefficients[brand])}
                    value={typeof coefficients[brand] === 'number' || typeof coefficients[brand] === 'string' ? coefficients[brand] : ''}
                    onChange={e => updateCoefficient(brand, e.target.value)}
                  />
                </td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      ) : <p className="text-sm" style={{ color: 'var(--color-text-tertiary)' }}>{t('suppliers.prices.empty')}</p>}
      <div>
        <label htmlFor="supplier-price-new-brand" className="block text-sm mb-1.5">{t('suppliers.prices.newBrand')}</label>
        <div className="flex flex-wrap gap-2">
          <input id="supplier-price-new-brand" value={newBrand} onChange={e => setNewBrand(e.target.value)} className="flex-1 min-w-0" aria-describedby="supplier-prices-brand-help" />
          <Button type="button" variant="secondary" disabled={!brandKey || duplicate} onClick={() => { updateCoefficient(brandKey, 1); setNewBrand(''); }}>
            {t('suppliers.prices.addBrand')}
          </Button>
        </div>
        <p id="supplier-prices-brand-help" className="text-xs mt-1" style={{ color: duplicate ? 'var(--color-error)' : 'var(--color-text-tertiary)' }}>
          {t(duplicate ? 'suppliers.prices.duplicate' : 'suppliers.prices.brandHelp')}
        </p>
      </div>
    </div>
  );
}

function FeedsTab({ config, updateConfig, showPasswords, supplier }: TabProps & { supplier: string }) {
  const { t } = useTranslation();
  const sources = config.feeds?.sources || {};
  const [urlsText, setUrlsText] = useState(() => (sources.products?.remote?.urls ?? (sources.products?.remote?.url ? [sources.products.remote.url] : [])).join('\n'));
  useEffect(() => {
    const remote = sources.products?.remote;
    if (remote?.urls_configured && !remote.urls?.length && !remote.url) setUrlsText('');
  }, [sources.products?.remote?.urls, sources.products?.remote?.url, sources.products?.remote?.urls_configured]);
  
  // Ensure both products and stock exist
  const feedKeys = ['products', 'stock'];
  
  const updateSource = (feedKey: string, updates: any) => {
    const currentSource = sources[feedKey] || { mode: 'remote', remote: { url: '', auth: { mode: 'none' } } };
    updateConfig((cfg) => ({
      ...cfg,
      feeds: {
        ...cfg.feeds,
        ...(updates.mode === 'ariga-b2b' ? { current_key: feedKey } : {}),
        sources: {
          ...cfg.feeds?.sources,
          [feedKey]: {
            ...currentSource,
            ...updates,
          },
        },
      },
    }));
  };

  const FeedCard = ({ feedKey, label, description }: { feedKey: string; label: string; description: string }) => {
    const source: {
      mode: 'remote' | 'local' | 'ariga-b2b';
      scheduled_refresh?: boolean;
      local_path?: string | null;
      remote?: Partial<SupplierConfig['feeds']['sources'][string]['remote']>;
    } = sources[feedKey] || { mode: 'remote', remote: { url: '', auth: { mode: 'none' } } };
    const multiSource = supplier === 'sloger' && feedKey === 'products';
    const configured = source.mode === 'ariga-b2b' ? !!source.remote?.auth?.username &&
      (!!source.remote?.auth?.password || !!source.remote?.auth?.password_configured) : !!source.remote?.url || !!source.remote?.urls?.length ||
      !!source.remote?.url_configured || !!source.remote?.urls_configured ||
      (source.mode === 'local' && !!source.local_path);
    
    return (
      <div
        className="p-4 rounded-lg border space-y-4"
        style={{ borderColor: 'var(--color-border-subtle)', backgroundColor: 'var(--color-bg-secondary)' }}
      >
        <div className="flex items-center justify-between">
          <div>
            <h4 className="font-medium" style={{ color: 'var(--color-text-primary)' }}>
              {label}
            </h4>
            <p className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
              {description}
            </p>
          </div>
          <span
            className={`px-2 py-0.5 rounded-full text-xs ${
              configured ? 'bg-green-500/20 text-green-400' : 'bg-gray-500/20 text-gray-400'
            }`}
          >
            {configured ? 'Nakonfigurovaný' : 'Nenakonfigurovaný'}
          </span>
        </div>

        <div>
          <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
            Režim
          </label>
          <select
            aria-label={supplier === 'ariga' && feedKey === 'products' ? t('suppliers.ariga.sourceMode') : undefined}
            value={source.mode || 'remote'}
            onChange={(e) => updateSource(feedKey, { mode: e.target.value })}
            className="w-full"
          >
            <option value="remote">Remote (URL)</option>
            <option value="local">Lokálny súbor</option>
            {supplier === 'ariga' && feedKey === 'products' && <option value="ariga-b2b">{t('suppliers.ariga.mode')}</option>}
          </select>
        </div>

        {supplier === 'paul-lange' && feedKey === 'products' && source.mode === 'remote' && (
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={source.scheduled_refresh ?? true}
              onChange={event => updateSource(feedKey, { scheduled_refresh: event.target.checked })}
            />
            {t('suppliers.feeds.schedulePaulLange')}
          </label>
        )}

        {source.mode === 'ariga-b2b' && supplier === 'ariga' && (
          <div className="space-y-3">
            <p className="text-sm">{t('suppliers.ariga.help')}</p>
            <label className="block" htmlFor="ariga-b2b-username">{t('suppliers.ariga.email')}</label>
            <input id="ariga-b2b-username" type="email" className="w-full" autoComplete="off"
              value={source.remote?.auth?.username || ''}
              onChange={e => updateSource(feedKey, { remote: { ...source.remote,
                auth: { ...source.remote?.auth, mode: 'form', username: e.target.value } } })} />
            <label className="block" htmlFor="ariga-b2b-password">{t('suppliers.ariga.password')}</label>
            <input id="ariga-b2b-password" type="password" className="w-full" autoComplete="new-password"
              value={source.remote?.auth?.password || ''}
              placeholder={source.remote?.auth?.password_configured ? t('security.savedSecret') : ''}
              onChange={e => updateSource(feedKey, { remote: { ...source.remote,
                auth: { ...source.remote?.auth, mode: 'form', password: e.target.value } } })} />
            <p className="text-xs">{t('suppliers.ariga.prices')}</p>
            <p className="text-xs">{t('suppliers.ariga.refresh')}</p>
          </div>
        )}

        {source.mode === 'remote' && (
          <>
            <div>
              <label htmlFor={multiSource ? 'supplier-sloger-feed-urls' : undefined} className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
                {multiSource ? t('suppliers.feeds.brandUrls') : 'URL feedu'}
              </label>
              {multiSource ? <>
                <textarea
                  id="supplier-sloger-feed-urls"
                  rows={10}
                  value={urlsText}
                  placeholder={configured ? t('security.savedSecret') : 'https://...'}
                  aria-describedby="supplier-sloger-feed-urls-help"
                  onChange={e => {
                    setUrlsText(e.target.value);
                    updateSource(feedKey, { remote: { ...source.remote, url: '', urls: e.target.value.split(/\r?\n/).map(url => url.trim()).filter(Boolean) } });
                  }}
                  className="w-full font-mono text-sm"
                />
                <p id="supplier-sloger-feed-urls-help" className="text-xs mt-1" style={{ color: 'var(--color-text-tertiary)' }}>{t('suppliers.feeds.brandUrlsHelp')} {t('security.replaceFeedList')}</p>
              </> : <input
                type="text"
                value={source.remote?.url || ''}
                onChange={(e) =>
                  updateSource(feedKey, { remote: { ...source.remote, url: e.target.value } })
                }
                placeholder={configured ? t('security.savedSecret') : 'https://...'}
                className="w-full font-mono text-sm"
              />}
            </div>

            <div>
              <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
                Autentifikácia
              </label>
              <select
                value={source.remote?.auth?.mode || 'none'}
                onChange={(e) =>
                  updateSource(feedKey, {
                    remote: {
                      ...source.remote,
                      auth: { ...source.remote?.auth, mode: e.target.value },
                    },
                  })
                }
                className="w-full"
              >
                <option value="none">Žiadna</option>
                <option value="basic">Basic Auth</option>
                <option value="bearer">Bearer Token</option>
                <option value="form">Form Login</option>
              </select>
            </div>

            {source.remote?.auth?.mode === 'basic' && (
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
                    Username
                  </label>
                  <input
                    type="text"
                    value={source.remote?.auth?.basic_user || ''}
                    onChange={(e) =>
                      updateSource(feedKey, {
                        remote: {
                          ...source.remote,
                          auth: { ...source.remote?.auth, basic_user: e.target.value },
                        },
                      })
                    }
                    className="w-full"
                  />
                </div>
                <div>
                  <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
                    Heslo
                  </label>
                  <input
                    type={showPasswords ? 'text' : 'password'}
                    value={source.remote?.auth?.basic_pass || ''}
                    autoComplete="new-password"
                    placeholder={source.remote?.auth?.basic_pass_configured ? t('security.savedSecret') : ''}
                    onChange={(e) =>
                      updateSource(feedKey, {
                        remote: {
                          ...source.remote,
                          auth: { ...source.remote?.auth, basic_pass: e.target.value },
                        },
                      })
                    }
                    className="w-full"
                  />
                </div>
              </div>
            )}

            {source.remote?.auth?.mode === 'bearer' && (
              <div>
                <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
                  Token
                </label>
                <input
                  type={showPasswords ? 'text' : 'password'}
                  value={source.remote?.auth?.token || ''}
                  autoComplete="new-password"
                  placeholder={source.remote?.auth?.token_configured ? t('security.savedSecret') : ''}
                  onChange={(e) =>
                    updateSource(feedKey, {
                      remote: {
                        ...source.remote,
                        auth: { ...source.remote?.auth, token: e.target.value },
                      },
                    })
                  }
                  className="w-full font-mono text-sm"
                />
              </div>
            )}
          </>
        )}

        {source.mode === 'local' && (
          <div>
            <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
              Cesta k súboru
            </label>
            <input
              type="text"
              value={source.local_path || ''}
              onChange={(e) => updateSource(feedKey, { local_path: e.target.value })}
              placeholder="/path/to/feed.xml"
              className="w-full font-mono text-sm"
            />
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="space-y-6 max-w-2xl">
      <p className="text-sm" style={{ color: 'var(--color-text-tertiary)' }}>
        Nakonfigurujte oba feedy pre tohto dodávateľa. Feed produktov slúži na import nových produktov,
        feed skladu na synchronizáciu stavov zásob.
      </p>

      {FeedCard({ feedKey: 'products', label: 'Feed: Produkty', description: 'XML/CSV feed pre import nových produktov a aktualizáciu informácií' })}
      {FeedCard({ feedKey: 'stock', label: 'Feed: Sklad', description: 'XML/CSV feed pre synchronizáciu stavov zásob' })}
    </div>
  );
}

function InvoicesTab({ config, updateConfig, showPasswords, onUpload, uploading }: TabProps & { onUpload: () => void; uploading: boolean }) {
  const { t } = useTranslation();
  const download = config.invoices?.download || { strategy: 'manual', web: { login: {} } };
  const webLogin: Partial<SupplierConfig['invoices']['download']['web']['login']> = download.web?.login || {};

  const updateDownload = (updates: any) => {
    updateConfig((cfg) => ({
      ...cfg,
      invoices: {
        ...cfg.invoices,
        download: {
          ...cfg.invoices?.download,
          ...updates,
        },
      },
    }));
  };

  const updateWebLogin = (updates: any) => {
    updateConfig((cfg) => ({
      ...cfg,
      invoices: {
        ...cfg.invoices,
        download: {
          ...cfg.invoices?.download,
          web: {
            ...cfg.invoices?.download?.web,
            login: {
              ...cfg.invoices?.download?.web?.login,
              ...updates,
            },
          },
        },
      },
    }));
  };

  return (
    <div className="space-y-6 max-w-2xl">
      <div className="flex items-center justify-between">
        <h3 className="font-medium" style={{ color: 'var(--color-text-primary)' }}>
          Nastavenie faktúr
        </h3>
        <Button
          variant="secondary"
          size="sm"
          onClick={onUpload}
          loading={uploading}
          icon={<Upload size={16} />}
        >
          Nahrať faktúru
        </Button>
      </div>

      <div className="grid grid-cols-2 gap-4">
        <div>
          <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
            Štruktúra priečinkov
          </label>
          <select
            value={config.invoices?.layout || 'flat'}
            onChange={(e) =>
              updateConfig((cfg) => ({
                ...cfg,
                invoices: { ...cfg.invoices, layout: e.target.value as 'flat' | 'yearly' },
              }))
            }
            className="w-full"
          >
            <option value="flat">Plochá (všetky v jednom)</option>
            <option value="yearly">Podľa rokov</option>
          </select>
        </div>
        <div>
          <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
            Mesiace dozadu
          </label>
          <input
            type="number"
            value={config.invoices?.months_back_default || 3}
            onChange={(e) =>
              updateConfig((cfg) => ({
                ...cfg,
                invoices: { ...cfg.invoices, months_back_default: parseInt(e.target.value) || 3 },
              }))
            }
            className="w-full"
          />
        </div>
      </div>

      <div>
        <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
          Stratégia sťahovania
        </label>
        <select
          value={download.strategy || 'manual'}
          onChange={(e) => updateDownload({ strategy: e.target.value })}
          className="w-full"
        >
          <option value="manual">Manuálny upload</option>
          {config.code === 'zookee' && <option value="zookee-web">ZOOKEE B2B</option>}
          <option value="paul-lange-web">Paul-Lange Web (scraping)</option>
          <option value="web">Vlastný web scraping</option>
          <option value="api">API</option>
          <option value="disabled">Vypnuté</option>
        </select>
      </div>

      {(['web', 'paul-lange-web', 'zookee-web'].includes(download.strategy)) && (
        <div
          className="space-y-4 p-4 rounded-lg border"
          style={{ borderColor: 'var(--color-border-subtle)', backgroundColor: 'var(--color-bg-secondary)' }}
        >
          <h4 className="font-medium text-sm flex items-center gap-2" style={{ color: 'var(--color-text-primary)' }}>
            <Key size={16} />
            Prihlasovacie údaje
          </h4>

          {download.strategy === 'zookee-web' ? <label>{t('suppliers.invoiceBuyerCompanyId')}
            <input value={config.invoices?.download?.buyer_company_id || ''} inputMode="numeric" maxLength={8}
              onChange={event => updateDownload({ buyer_company_id: event.target.value })} />
          </label> : <div>
            <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
              Login URL
            </label>
            <input
              type="text"
              value={webLogin.login_url || ''}
              onChange={(e) => updateWebLogin({ login_url: e.target.value })}
              placeholder="https://..."
              className="w-full font-mono text-sm"
            />
          </div>}

          <div className="grid grid-cols-2 gap-4">
            <div>
              <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
                Používateľské meno
              </label>
              <input
                type="text"
                value={webLogin.username || ''}
                onChange={(e) => updateWebLogin({ username: e.target.value })}
                className="w-full"
              />
            </div>
            <div>
              <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
                Heslo
              </label>
              <input
                type={showPasswords ? 'text' : 'password'}
                value={webLogin.password || ''}
                autoComplete="new-password"
                placeholder={webLogin.password_configured ? t('security.savedSecret') : ''}
                onChange={(e) => updateWebLogin({ password: e.target.value })}
                className="w-full"
              />
            </div>
          </div>

          {download.strategy !== 'zookee-web' && <div className="grid grid-cols-2 gap-4">
            <div>
              <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
                Názov poľa pre login
              </label>
              <input
                type="text"
                value={webLogin.user_field || 'login'}
                onChange={(e) => updateWebLogin({ user_field: e.target.value })}
                className="w-full"
              />
            </div>
            <div>
              <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
                Názov poľa pre heslo
              </label>
              <input
                type="text"
                value={webLogin.pass_field || 'password'}
                onChange={(e) => updateWebLogin({ pass_field: e.target.value })}
                className="w-full"
              />
            </div>
          </div>}
        </div>
      )}
    </div>
  );
}

function MappingTab({ config, updateConfig }: TabProps) {
  const mapping: Partial<SupplierConfig['adapter_settings']['mapping']> = config.adapter_settings?.mapping || {};
  const invoiceToCanon = mapping.invoice_to_canon || {};

  const updateInvoiceToCanon = (field: string, value: string | null) => {
    updateConfig((cfg) => ({
      ...cfg,
      adapter_settings: {
        ...cfg.adapter_settings,
        mapping: {
          ...cfg.adapter_settings?.mapping,
          invoice_to_canon: {
            ...cfg.adapter_settings?.mapping?.invoice_to_canon,
            [field]: value,
          },
        },
      },
    }));
  };

  const fields = [
    { key: 'SCM', label: 'Kód produktu (SKU)' },
    { key: 'EAN', label: 'EAN / Čiarový kód' },
    { key: 'TITLE', label: 'Názov produktu' },
    { key: 'QTY', label: 'Množstvo' },
    { key: 'UNIT_PRICE_EX', label: 'Cena bez DPH' },
    { key: 'UNIT_PRICE_INC', label: 'Cena s DPH' },
  ];

  return (
    <div className="space-y-6 max-w-2xl">
      <div>
        <h3 className="font-medium mb-4" style={{ color: 'var(--color-text-primary)' }}>
          Mapovanie stĺpcov faktúry
        </h3>
        <p className="text-sm mb-4" style={{ color: 'var(--color-text-tertiary)' }}>
          Zadajte názvy stĺpcov vo faktúrach od tohto dodávateľa. Systém ich použije na automatické
          rozpoznanie údajov.
        </p>

        <div className="space-y-3">
          {fields.map(({ key, label }) => (
            <div key={key} className="grid grid-cols-2 gap-4 items-center">
              <label className="text-sm" style={{ color: 'var(--color-text-secondary)' }}>
                {label}
              </label>
              <input
                type="text"
                value={invoiceToCanon[key] || ''}
                onChange={(e) => updateInvoiceToCanon(key, e.target.value || null)}
                placeholder={`Názov stĺpca pre ${key}`}
                className="w-full text-sm"
              />
            </div>
          ))}
        </div>
      </div>

      <div
        className="p-4 rounded-lg border"
        style={{ borderColor: 'var(--color-border-subtle)', backgroundColor: 'var(--color-bg-secondary)' }}
      >
        <h4 className="font-medium text-sm mb-2" style={{ color: 'var(--color-text-primary)' }}>
          Postprocess nastavenia
        </h4>
        <div className="grid grid-cols-2 gap-4">
          <div>
            <label className="block text-sm mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
              Zdroj ceny
            </label>
            <select
              value={mapping.postprocess?.unit_price_source || 'ex'}
              onChange={(e) =>
                updateConfig((cfg) => ({
                  ...cfg,
                  adapter_settings: {
                    ...cfg.adapter_settings,
                    mapping: {
                      ...cfg.adapter_settings?.mapping,
                      postprocess: {
                        ...cfg.adapter_settings?.mapping?.postprocess,
                        unit_price_source: e.target.value,
                      },
                    },
                  },
                }))
              }
              className="w-full"
            >
              <option value="ex">Cena bez DPH</option>
              <option value="inc">Cena s DPH</option>
            </select>
          </div>
        </div>
      </div>
    </div>
  );
}

function JsonTab({
  config,
  setConfig,
  setHasChanges,
  originalConfig,
  setInvalid,
}: {
  config: SupplierConfig;
  setConfig: (cfg: SupplierConfig) => void;
  setHasChanges: (has: boolean) => void;
  originalConfig: SupplierConfig | null;
  setInvalid: (value: boolean) => void;
}) {
  const { t } = useTranslation();
  const [jsonText, setJsonText] = useState(() => JSON.stringify(config, null, 2));
  const [parseError, setParseError] = useState<string | null>(null);

  useEffect(() => {
    setJsonText(JSON.stringify(config, null, 2));
    setInvalid(false);
  }, [config]);

  const handleJsonChange = (text: string) => {
    setJsonText(text);
    try {
      const parsed = JSON.parse(text);
      if (originalConfig?.product_prefix_locked !== false && parsed?.adapter_settings?.mapping?.postprocess?.product_code_prefix !== originalConfig?.adapter_settings?.mapping?.postprocess?.product_code_prefix) {
        setParseError(t('suppliers.prefixLocked'));
        setInvalid(true);
        return;
      }
      // A JSON draft may edit configuration, never server-owned lock metadata.
      for (const key of ['product_prefix', 'product_prefix_locked', 'product_prefix_lock_reason'] as const) {
        if (originalConfig && key in originalConfig) parsed[key] = originalConfig[key];
        else delete parsed[key];
      }
      setParseError(null);
      setInvalid(false);
      setConfig(parsed);
      setHasChanges(JSON.stringify(parsed) !== JSON.stringify(originalConfig));
    } catch (e: any) {
      setParseError(e.message);
      setInvalid(true);
    }
  };

  const handleFormat = () => {
    try {
      const parsed = JSON.parse(jsonText);
      setJsonText(JSON.stringify(parsed, null, 2));
    } catch (e: any) {
      setParseError(e.message);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Code size={16} style={{ color: 'var(--color-text-tertiary)' }} />
          <span className="text-sm" style={{ color: 'var(--color-text-secondary)' }}>
            JSON konfigurácia
          </span>
        </div>
        <div className="flex items-center gap-2">
          {parseError && (
            <span className="text-xs text-red-400 flex items-center gap-1">
              <AlertCircle size={14} />
              Neplatný JSON
            </span>
          )}
          <Button variant="secondary" size="sm" onClick={handleFormat}>
            Formátovať
          </Button>
        </div>
      </div>

      {parseError && <p role="alert" className="text-sm text-red-400">{parseError}</p>}

      <div
        className="rounded-lg border overflow-hidden"
        style={{ borderColor: parseError ? 'var(--color-error)' : 'var(--color-border-subtle)' }}
      >
        <textarea
          value={jsonText}
          onChange={(e) => handleJsonChange(e.target.value)}
          className="w-full h-[500px] p-4 font-mono text-sm resize-none"
          style={{
            backgroundColor: 'var(--color-bg-primary)',
            color: 'var(--color-text-primary)',
            border: 'none',
            outline: 'none',
          }}
          spellCheck={false}
        />
      </div>

      <p className="text-xs flex items-center gap-2" style={{ color: 'var(--color-text-tertiary)' }}>
        <AlertTriangle size={14} />
        Heslá sú zobrazené - dajte pozor pri zdieľaní screenshotov
      </p>
    </div>
  );
}

function HistoryTab({
  history,
  loading,
  selectedVersion,
  historyConfig,
  onViewVersion,
  onRestore,
  onClose,
}: {
  history: SupplierHistoryEntry[];
  loading: boolean;
  selectedVersion: string | null;
  historyConfig: SupplierConfig | null;
  onViewVersion: (version: string) => void;
  onRestore: (version: string) => void;
  onClose: () => void;
}) {
  if (loading) {
    return (
      <div className="flex items-center justify-center py-12" style={{ color: 'var(--color-text-tertiary)' }}>
        Načítavam históriu...
      </div>
    );
  }

  if (selectedVersion && historyConfig) {
    return (
      <div className="space-y-4">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <button onClick={onClose} className="text-sm" style={{ color: 'var(--color-accent)' }}>
              ← Späť na zoznam
            </button>
            <span style={{ color: 'var(--color-text-tertiary)' }}>•</span>
            <span className="text-sm" style={{ color: 'var(--color-text-secondary)' }}>
              Verzia: {selectedVersion}
            </span>
          </div>
          <Button variant="secondary" size="sm" onClick={() => onRestore(selectedVersion)} icon={<RotateCcw size={16} />}>
            Obnoviť túto verziu
          </Button>
        </div>

        <div
          className="rounded-lg border overflow-hidden"
          style={{ borderColor: 'var(--color-border-subtle)' }}
        >
          <pre
            className="p-4 text-sm overflow-auto max-h-[500px]"
            style={{
              backgroundColor: 'var(--color-bg-primary)',
              color: 'var(--color-text-secondary)',
              fontFamily: 'var(--font-mono)',
            }}
          >
            {JSON.stringify(historyConfig, null, 2)}
          </pre>
        </div>
      </div>
    );
  }

  if (history.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center py-12" style={{ color: 'var(--color-text-tertiary)' }}>
        <History size={32} className="mb-2 opacity-50" />
        <p>Zatiaľ žiadna história</p>
        <p className="text-xs mt-1">História sa vytvorí po prvom uložení zmien</p>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <p className="text-sm" style={{ color: 'var(--color-text-tertiary)' }}>
        Posledných {history.length} verzií konfigurácie
      </p>

      {history.map((entry, index) => (
        <div
          key={entry.version}
          className="flex items-center justify-between p-4 rounded-lg border"
          style={{
            borderColor: 'var(--color-border-subtle)',
            backgroundColor: index === 0 ? 'var(--color-bg-tertiary)' : 'var(--color-bg-secondary)',
          }}
        >
          <div>
            <div className="flex items-center gap-2">
              {index === 0 && (
                <span className="text-xs px-2 py-0.5 rounded-full bg-green-500/20 text-green-400">
                  Najnovšia
                </span>
              )}
              <span className="text-sm" style={{ color: 'var(--color-text-primary)' }}>
                {new Date(entry.timestamp).toLocaleString('sk-SK')}
              </span>
            </div>
            <p className="text-xs mt-1" style={{ color: 'var(--color-text-tertiary)' }}>
              {(entry.size_bytes / 1024).toFixed(1)} KB
            </p>
          </div>
          <div className="flex items-center gap-2">
            <Button variant="ghost" size="sm" onClick={() => onViewVersion(entry.version)}>
              Zobraziť
            </Button>
            <Button variant="secondary" size="sm" onClick={() => onRestore(entry.version)} icon={<RotateCcw size={14} />}>
              Obnoviť
            </Button>
          </div>
        </div>
      ))}
    </div>
  );
}

// -----------------------------------------------------------------------------
// Main Page Component
// -----------------------------------------------------------------------------
export function SuppliersPage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  
  const [suppliers, setSuppliers] = useState<SupplierSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [showCreateModal, setShowCreateModal] = useState(false);
  
  // Editor state from URL
  const editingCode = searchParams.get('edit');

  const loadSuppliers = async () => {
    setLoading(true);
    setError(null);
    try {
      const list = await listSuppliers();
      setSuppliers(list);
    } catch (err: any) {
      setError(err.message || 'Nepodarilo sa načítať dodávateľov');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadSuppliers();
  }, []);

  const handleEdit = (code: string) => {
    setSearchParams({ edit: code });
  };

  const handleCloseEditor = () => {
    setSearchParams({});
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap gap-3 items-center justify-between">
        <div>
          <h1
            className="text-2xl font-semibold"
            style={{ fontFamily: 'var(--font-display)', color: 'var(--color-text-primary)' }}
          >
            Dodávatelia
          </h1>
          <p className="text-sm mt-1" style={{ color: 'var(--color-text-tertiary)' }}>
            Správa dodávateľov a ich konfigurácií
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Link className="inline-flex items-center gap-1 px-2 py-2 font-medium" style={{ color: 'var(--color-accent)' }}
            to="/suppliers/readiness">{t('readiness.link')}<ChevronRight size={16} /></Link>
          <Button variant="secondary" onClick={loadSuppliers} icon={<RefreshCw size={16} />}>
            Obnoviť
          </Button>
          <Button onClick={() => setShowCreateModal(true)} icon={<Plus size={16} />}>
            Nový dodávateľ
          </Button>
        </div>
      </div>

      {/* Error */}
      {error && (
        <div className="p-4 rounded-lg bg-red-500/10 border border-red-500/30 text-red-400">
          {error}
        </div>
      )}

      {/* Loading */}
      {loading && (
        <div className="flex items-center justify-center py-12" style={{ color: 'var(--color-text-tertiary)' }}>
          Načítavam...
        </div>
      )}

      {/* Supplier list */}
      {!loading && suppliers.length === 0 && (
        <div
          className="rounded-xl border p-12 text-center"
          style={{
            backgroundColor: 'var(--color-bg-secondary)',
            borderColor: 'var(--color-border-subtle)',
          }}
        >
          <Package size={48} className="mx-auto mb-4" style={{ color: 'var(--color-text-tertiary)' }} />
          <h2 className="text-lg font-medium mb-2" style={{ color: 'var(--color-text-primary)' }}>
            Zatiaľ žiadni dodávatelia
          </h2>
          <p className="text-sm mb-6" style={{ color: 'var(--color-text-tertiary)' }}>
            Pridajte prvého dodávateľa pre začatie práce s faktúrami
          </p>
          <Button onClick={() => setShowCreateModal(true)} icon={<Plus size={16} />}>
            Pridať dodávateľa
          </Button>
        </div>
      )}

      {!loading && suppliers.length > 0 && (
        <div className="grid gap-4">
          {suppliers.map((supplier) => (
            <SupplierCard key={supplier.code} supplier={supplier} onEdit={handleEdit} onCatalog={(code) => navigate(`/suppliers/${encodeURIComponent(code)}/catalog`)} onMapping={(code) => navigate(`/suppliers/${encodeURIComponent(code)}/feed-mapping`)} />
          ))}
        </div>
      )}

      {/* Create modal */}
      <CreateSupplierModal
        open={showCreateModal}
        onClose={() => setShowCreateModal(false)}
        onCreated={loadSuppliers}
      />

      {/* Editor */}
      {editingCode && (
        <SupplierEditor
          code={editingCode}
          onClose={handleCloseEditor}
          onSaved={loadSuppliers}
        />
      )}
    </div>
  );
}

export default SuppliersPage;
