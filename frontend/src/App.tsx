import StocktakePage from './pages/StocktakePage';
import PreparationPage from './pages/PreparationPage';
import React from 'react';
import { UnlinkedReport } from './pages/UnlinkedReport';
import { AccountPage } from './pages/AccountPage';
import { AtomerMigrationProgress } from './pages/AtomerMigrationProgress';
import { AtomerContentMigration } from './pages/AtomerContentMigration';
import { XtrekWorkspace, LegacyAtomerRedirect } from './pages/XtrekWorkspace';
import { MixedReceivingPage } from './pages/MixedReceivingPage';
import { LegacyInvoiceListRedirect } from './pages/InvoicesPage';
import { SessionBootstrap } from './components/SessionBootstrap';
import { RequireHubSession } from './components/RequireHubSession';
import { AvailabilitySyncPage } from './pages/AvailabilitySyncPage';
import { AttentionCenter } from './components/AttentionCenter';
import { OperationLogsPage } from './pages/OperationLogsPage';
import { FifoCostSyncPage } from './pages/FifoCostSyncPage';
import { AiContentPage } from './pages/AiContentPage';
import { ProductTracePage } from './pages/ProductTracePage';
import { ProductImportPage } from './pages/ProductImportPage';
import { FeedMappingPage } from './pages/FeedMappingPage';
import { SlogerProbePage } from './pages/SlogerProbePage';
import { SkuBrandsPage } from './pages/SkuBrandsPage';
import { createBrowserRouter, createRoutesFromElements, RouterProvider, Route, Navigate } from 'react-router-dom';

// Styles
import './styles/design-system.css';

import { SupplierReadinessPage } from './pages/SupplierReadinessPage';
import { SupplierPreordersPage } from './pages/SupplierPreordersPage';

// Layout
import { Layout } from './components/layout';

// Pages
import {
  DashboardPage,
  ReceivingSessionPage,
  StockHistoryPage,
  OpeningStockPage,
  OrdersAuditPage,
  OrdersStockPage,
  OrdersInboxPage,
  StockSettingsPage,
  StockPublicationPage,
  ProductEditorPage,
  SuppliersPage,
  SupplierCatalogPage,
  ShopsPage,
  SettingsPage,
  InvoicesPage,
  InvoiceDetailPage,
  ProductDetailPage,
} from './pages';

// A data router lets editable imports use the supported navigation blocker.
const router = createBrowserRouter(createRoutesFromElements(
      <>
        <Route path="/neprepojene" element={<SessionBootstrap><RequireHubSession><UnlinkedReport /></RequireHubSession></SessionBootstrap>} />
        <Route element={<SessionBootstrap><RequireHubSession><Layout /></RequireHubSession></SessionBootstrap>}>
          {/* Dashboard */}
          <Route path="/" element={<DashboardPage />} />

          {/* Invoices - between Dashboard and Receiving */}
          <Route path="/invoices" element={<InvoicesPage />} />
          <Route path="/invoices/:invoiceId" element={<InvoiceDetailPage />} />

          {/* Receiving */}
          <Route path="/receiving" element={<MixedReceivingPage />} />
          <Route path="/receiving/invoices" element={<LegacyInvoiceListRedirect />} />
          <Route path="/receiving/:invoiceId" element={<ReceivingSessionPage />} />

          {/* Stock */}
          <Route path="/stocktakes" element={<StocktakePage />} />
          <Route path="/priprava" element={<PreparationPage />} />
          <Route path="/stock" element={<ProductEditorPage />} />
          <Route path="/stock/movements" element={<StockHistoryPage />} />
          <Route path="/stock/opening" element={<OpeningStockPage />} />
          <Route path="/stock/publication" element={<StockPublicationPage />} />
          <Route path="/orders" element={<OrdersAuditPage />} />
          <Route path="/orders/stock" element={<OrdersStockPage />} />
          <Route path="/orders/inbox" element={<OrdersInboxPage />} />

          {/* Products */}
          <Route path="/products" element={<Navigate to="/stock" replace />} />
          <Route path="/products/card/:productId" element={<ProductDetailPage />} />
          <Route path="/products/:sku" element={<ProductDetailPage />} />
          <Route path="/product-import" element={<ProductImportPage />} />
          <Route path="/product-trace" element={<ProductTracePage />} />

          {/* Suppliers */}
          <Route path="/suppliers" element={<SuppliersPage />} />
          <Route path="/suppliers/readiness" element={<SupplierReadinessPage />} />
          <Route path="/supplier-preorders" element={<SupplierPreordersPage />} />
          <Route path="/supplier-preorders/:preorderId" element={<SupplierPreordersPage />} />
          <Route path="/suppliers/sloger/b2b-test" element={<SlogerProbePage />} />
          <Route path="/suppliers/:supplier/catalog" element={<SupplierCatalogPage />} />
          <Route path="/suppliers/:supplier/feed-mapping" element={<FeedMappingPage />} />

          {/* Shops */}
          <Route path="/shops" element={<ShopsPage />} />
          <Route path="/migration/atomer-progress" element={<AtomerMigrationProgress />} />
          <Route path="/migration/atomer" element={<AtomerContentMigration />} />
          <Route path="/sync/atomer" element={<LegacyAtomerRedirect />} />
          <Route path="/xtrek" element={<XtrekWorkspace tab="overview" />} />
          {(['availability', 'stock', 'orders', 'billing'] as const).map(tab =>
            <Route key={tab} path={'/xtrek/'+tab} element={<XtrekWorkspace tab={tab} />} />)}
          <Route path="/settings/connections/atomer" element={<XtrekWorkspace tab="connections" />} />

          <Route path="/login" element={<AccountPage />} />
          <Route path="/settings/users" element={<AccountPage />} />
          {/* Settings */}
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="/settings/sku-brands" element={<SkuBrandsPage />} />
          <Route path="/settings/availability" element={<AvailabilitySyncPage />} />
          <Route path="/settings/attention" element={<AttentionCenter />} />
          <Route path="/settings/logs" element={<OperationLogsPage />} />
          <Route path="/settings/purchase-costs" element={<FifoCostSyncPage />} />
          <Route path="/settings/stock" element={<StockSettingsPage />} />
          <Route path="/settings/ai-content" element={<AiContentPage />} />
          <Route path="/ai-content" element={<AiContentPage />} />

          {/* Fallback */}
          <Route
            path="*"
            element={
              <div
                className="flex items-center justify-center h-64"
                style={{ color: 'var(--color-text-tertiary)' }}
              >
                <div className="text-center">
                  <div className="text-4xl mb-2">404</div>
                  <div>Stránka nenájdená</div>
                </div>
              </div>
            }
          />
        </Route>
      </>
));

function App() {
  return <RouterProvider router={router} />;
}

export default App;
