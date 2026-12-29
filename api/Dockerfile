FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app

WORKDIR /app

# System deps for lxml/pyarrow + Playwright browser requirements
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl fonts-dejavu-core tesseract-ocr tesseract-ocr-slk \
    # Playwright Chromium dependencies
    libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 \
    libcups2 libdrm2 libxkbcommon0 libxcomposite1 \
    libxdamage1 libxfixes3 libxrandr2 libgbm1 libasound2 \
    libpango-1.0-0 libcairo2 libatspi2.0-0 \
  && rm -rf /var/lib/apt/lists/*

COPY api/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# Install Playwright browsers (Chromium only)
RUN playwright install chromium

COPY api/inventory_hub /app/inventory_hub
COPY infra/db-init/005_ai_content.sql /app/inventory_hub/migrations/005_ai_content.sql
COPY infra/db-init/006_opening_stock.sql /app/inventory_hub/migrations/006_opening_stock.sql
COPY infra/db-init/007_order_stock.sql /app/inventory_hub/migrations/007_order_stock.sql
COPY infra/db-init/008_order_collection.sql /app/inventory_hub/migrations/008_order_collection.sql
COPY infra/db-init/009_stock_automation.sql /app/inventory_hub/migrations/009_stock_automation.sql
COPY infra/db-init/010_stock_publication.sql /app/inventory_hub/migrations/010_stock_publication.sql
COPY infra/db-init/011_fifo.sql /app/inventory_hub/migrations/011_fifo.sql
COPY infra/db-init/012_product_editor.sql /app/inventory_hub/migrations/012_product_editor.sql
COPY infra/db-init/013_receiving_scan_requests.sql /app/inventory_hub/migrations/013_receiving_scan_requests.sql
COPY infra/db-init/014_supplier_availability.sql /app/inventory_hub/migrations/014_supplier_availability.sql
COPY infra/db-init/015_stock_sync.sql /app/inventory_hub/migrations/015_stock_sync.sql
COPY infra/db-init/016_product_publication.sql /app/inventory_hub/migrations/016_product_publication.sql
COPY infra/db-init/017_stock_adjustments.sql /app/inventory_hub/migrations/017_stock_adjustments.sql
COPY infra/db-init/018_fifo_cost_sync.sql /app/inventory_hub/migrations/018_fifo_cost_sync.sql
COPY infra/db-init/019_stock_tracking.sql /app/inventory_hub/migrations/019_stock_tracking.sql
COPY infra/db-init/020_user_sessions.sql /app/inventory_hub/migrations/020_user_sessions.sql
COPY infra/db-init/021_product_feed_mapping.sql /app/inventory_hub/migrations/021_product_feed_mapping.sql
COPY infra/db-init/022_product_import_drafts.sql /app/inventory_hub/migrations/022_product_import_drafts.sql
COPY infra/db-init/023_ai_content_settings.sql /app/inventory_hub/migrations/023_ai_content_settings.sql
COPY infra/db-init/024_upgates_api_budget.sql /app/inventory_hub/migrations/024_upgates_api_budget.sql
COPY infra/db-init/025_stock_native.sql /app/inventory_hub/migrations/025_stock_native.sql
COPY infra/db-init/026_stock_delta.sql /app/inventory_hub/migrations/026_stock_delta.sql
COPY infra/db-init/027_product_links.sql /app/inventory_hub/migrations/027_product_links.sql
COPY infra/db-init/028_supplier_card_links.sql /app/inventory_hub/migrations/028_supplier_card_links.sql
COPY infra/db-init/029_sku_policy.sql /app/inventory_hub/migrations/029_sku_policy.sql
COPY infra/db-init/030_shop_identity.sql /app/inventory_hub/migrations/030_shop_identity.sql
COPY infra/db-init/031_item_units.sql /app/inventory_hub/migrations/031_item_units.sql
COPY infra/db-init/032_supplier_authority.sql /app/inventory_hub/migrations/032_supplier_authority.sql
COPY infra/db-init/033_invoice_archive.sql /app/inventory_hub/migrations/033_invoice_archive.sql
COPY infra/db-init/034_supplier_availability_delivery.sql /app/inventory_hub/migrations/034_supplier_availability_delivery.sql
COPY infra/db-init/035_order_webhooks.sql /app/inventory_hub/migrations/035_order_webhooks.sql
COPY infra/db-init/036_stock_sync_dirty.sql /app/inventory_hub/migrations/036_stock_sync_dirty.sql
COPY infra/db-init/037_atomer_progress.sql /app/inventory_hub/migrations/037_atomer_progress.sql
COPY infra/db-init/038_atomer_review.sql /app/inventory_hub/migrations/038_atomer_review.sql
COPY infra/db-init/039_atomer_variant_repairs.sql /app/inventory_hub/migrations/039_atomer_variant_repairs.sql
COPY infra/db-init/040_atomer_catalog_campaign.sql /app/inventory_hub/migrations/040_atomer_catalog_campaign.sql
COPY infra/db-init/041_atomer_catalog_content.sql /app/inventory_hub/migrations/041_atomer_catalog_content.sql
COPY infra/db-init/042_atomer_category_restore.sql /app/inventory_hub/migrations/042_atomer_category_restore.sql
COPY infra/db-init/043_atomer_source_cards.sql /app/inventory_hub/migrations/043_atomer_source_cards.sql
COPY infra/db-init/044_atomer_progress_target.sql /app/inventory_hub/migrations/044_atomer_progress_target.sql
COPY infra/db-init/045_atomer_catalog_usage.sql /app/inventory_hub/migrations/045_atomer_catalog_usage.sql
COPY infra/db-init/046_shared_stock_sales.sql /app/inventory_hub/migrations/046_shared_stock_sales.sql
COPY infra/db-init/047_product_consolidation.sql /app/inventory_hub/migrations/047_product_consolidation.sql
COPY infra/db-init/048_atomer_catalog_control.sql /app/inventory_hub/migrations/048_atomer_catalog_control.sql
COPY infra/db-init/049_atomer_catalog_job_control.sql /app/inventory_hub/migrations/049_atomer_catalog_job_control.sql
COPY infra/db-init/050_atomer_catalog_handoff.sql /app/inventory_hub/migrations/050_atomer_catalog_handoff.sql
COPY infra/db-init/051_invoice_processing.sql /app/inventory_hub/migrations/051_invoice_processing.sql
COPY infra/db-init/052_receiving_operations.sql /app/inventory_hub/migrations/052_receiving_operations.sql
COPY infra/db-init/053_attention.sql /app/inventory_hub/migrations/053_attention.sql
COPY infra/db-init/054_mixed_receiving.sql /app/inventory_hub/migrations/054_mixed_receiving.sql
COPY infra/db-init/055_atomer_availability.sql /app/inventory_hub/migrations/055_atomer_availability.sql
COPY infra/db-init/056_receiving_manual.sql /app/inventory_hub/migrations/056_receiving_manual.sql
COPY infra/db-init/057_setting_catalogs.sql /app/inventory_hub/migrations/057_setting_catalogs.sql
COPY infra/db-init/058_supplier_availability_policy.sql /app/inventory_hub/migrations/058_supplier_availability_policy.sql
COPY infra/db-init/059_sku_brand_management.sql /app/inventory_hub/migrations/059_sku_brand_management.sql
COPY infra/db-init/060_invoice_workflows.sql /app/inventory_hub/migrations/060_invoice_workflows.sql
COPY infra/db-init/061_supplier_preorders.sql /app/inventory_hub/migrations/061_supplier_preorders.sql
COPY infra/db-init/062_invoice_document_facts.sql /app/inventory_hub/migrations/062_invoice_document_facts.sql
COPY infra/db-init/063_stock_sync_supplier_scope.sql /app/inventory_hub/migrations/063_stock_sync_supplier_scope.sql
COPY infra/db-init/064_atomer_feed_access.sql /app/inventory_hub/migrations/064_atomer_feed_access.sql
COPY infra/db-init/065_order_collection_window_evidence.sql /app/inventory_hub/migrations/065_order_collection_window_evidence.sql
COPY infra/db-init/066_atomer_order_exports.sql /app/inventory_hub/migrations/066_atomer_order_exports.sql
COPY infra/db-init/067_atomer_inventory.sql /app/inventory_hub/migrations/067_atomer_inventory.sql
COPY infra/db-init/068_atomer_warehouse_sync.sql /app/inventory_hub/migrations/068_atomer_warehouse_sync.sql
COPY infra/db-init/069_hub_sales_invoicing.sql /app/inventory_hub/migrations/069_hub_sales_invoicing.sql
COPY infra/db-init/070_partial_sales_credits.sql /app/inventory_hub/migrations/070_partial_sales_credits.sql
COPY infra/db-init/071_xtrek_delivery.sql /app/inventory_hub/migrations/071_xtrek_delivery.sql
COPY infra/db-init/072_sales_invoice_replacements.sql /app/inventory_hub/migrations/072_sales_invoice_replacements.sql
COPY infra/db-init/073_stocktakes.sql /app/inventory_hub/migrations/073_stocktakes.sql
COPY infra/db-init/074_stocktake_scopes.sql /app/inventory_hub/migrations/074_stocktake_scopes.sql
COPY infra/db-init/075_stocktake_review.sql /app/inventory_hub/migrations/075_stocktake_review.sql
COPY infra/db-init/076_stocktake_recovery.sql /app/inventory_hub/migrations/076_stocktake_recovery.sql
COPY infra/db-init/077_invoice_offsets.sql /app/inventory_hub/migrations/077_invoice_offsets.sql
COPY infra/db-init/078_invoice_progress.sql /app/inventory_hub/migrations/078_invoice_progress.sql
COPY infra/db-init/079_invoice_payment_method.sql /app/inventory_hub/migrations/079_invoice_payment_method.sql
COPY infra/db-init/080_preparation.sql /app/inventory_hub/migrations/080_preparation.sql
COPY infra/db-init/081_stocktake_sections.sql /app/inventory_hub/migrations/081_stocktake_sections.sql
COPY infra/db-init/082_stocktake_findings.sql /app/inventory_hub/migrations/082_stocktake_findings.sql
COPY infra/db-init/083_stocktake_batches.sql /app/inventory_hub/migrations/083_stocktake_batches.sql
COPY infra/db-init/084_invoice_related_files.sql /app/inventory_hub/migrations/084_invoice_related_files.sql
COPY infra/db-init/085_supplier_packs.sql /app/inventory_hub/migrations/085_supplier_packs.sql
COPY api/pl_pdf_invoice_extractor.py /app/pl_pdf_invoice_extractor.py

EXPOSE 8000
# Caddy is the only ingress (the API publishes no host port). Trust its
# X-Forwarded-For so login rate limits see the real client address instead of
# one shared Caddy container IP. Caddy ignores client-supplied X-Forwarded-For.
CMD ["uvicorn", "inventory_hub.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
