# Invoice archive, settlements and product investigation

The Hub archives documents issued by suppliers and by BIKETREK/xTrek. It does not issue, number or send sales invoices. Existing e-shop invoicing remains authoritative. Importing a document does not create a receiving session, a stock movement, an order or a payment.

## Sloger, Husky SK and Cyklo Žitný

Use **Pridať faktúru** with the original text PDF or **Spracovať uložené PDF** for an existing unparsed purchase. The same adapters run for detection, archive and receiving preparation. Replaying a verified original preserves its document ID, payments and historical review state. An existing receipt, a different file or conflicting commercial facts prevent completion. Importing the invoice does not post stock, publish to a shop or accept supplier payment statements.

| Source | Validation and identity |
| --- | --- |
| Sloger | Check page sequence, supplier product code and EAN including leading zeros, printed line amounts, VAT base and tax per rate, then the EUR invoice total. Embedded recycling fees are already included. Keep freight, COD fees and discounts outside receiving. |
| Husky SK | Check the Helios number on each page, delivery rows, GTINs, both discount columns, quantities and tax recap. The supported layout has a zero second discount. Keep the printed unit value and calculate net cost from the discounted line total divided by quantity to four places. Exclude courier services. |
| Cyklo Žitný | Check the POHODA number and variable symbol, tax exemption, EUR rows and amount due. Preserve the printed supplier code, including dots. A CZK recap never supplies a price or an EAN. DPD delivery stays outside receiving. |

## Ticket To The Moon

The purchase PDF adapter recognizes the English originals with the issuer and VAT registration, both invoice number layouts and US calendar dates. It checks page order, line prices after discounts, zero tax, intracommunity delivery and totals in EUR. Freight and zero-value samples stay in the archive and are excluded from receiving. Upload, reprocessing and attachment to an exact existing header use the shared pipeline. An order, payment method, reminder or copy of a document cannot certify annual coverage.

Supplier readiness uses the latest saved list for that year, including a prior working name after assignment. It recomputes matches against current records. Only a full match without missing, disputed, additional or undated active documents shows agreement through the list cutoff. The expanded row identifies the list source, comparison date and document counts including credits. The supplier row still counts invoices separately. Without a list the reported count is unverified. This check is independent of parsing, settlement and the presence of original files.

## One archive with explicit sources

`uploaded_invoices` is the canonical archive header, retaining existing IDs and manual uploads. Migration 033 adds purchase/sale direction, supplier or shop ownership, source identity, original source data and payment observations. Purchase documents belong to one supplier; sales documents belong to one shop. The unique source key is scoped to that owner. Equal invoice numbers from different suppliers or shops are separate documents.

The xTrek billing profile stores supported Hub-issued sales documents in the same archive. Its issue record links the order, issued number and immutable original. The standard issued-document detail and accountant ZIP include those documents. [Fakturácia xTrek](atomer-sales-billing.md).

```mermaid
erDiagram
    SUPPLIERS ||--o{ UPLOADED_INVOICES : purchase
    SHOPS ||--o{ UPLOADED_INVOICES : sale
    UPLOADED_INVOICES ||--o{ INVOICE_FILES : originals
    UPLOADED_INVOICES ||--o{ UPLOADED_INVOICE_LINES : items
    PRODUCTS o|--o{ UPLOADED_INVOICE_LINES : verified_identity
    UPLOADED_INVOICES ||--o{ INVOICE_PAYMENTS : settlements
    UPLOADED_INVOICES ||--o{ INVOICE_PAYMENT_OPERATIONS : replay
```

| Table | Important fields and authority |
|---|---|
| `uploaded_invoices` | `id`, `direction`, `supplier_id`/`shop_id`, `source_kind`, `source_key`, `source_hash`; original invoice number, dates, currency and document totals; `receiving_session_id` only for an existing verified receipt. |
| `uploaded_invoice_lines` | Unique `(invoice_id, line_number)`; original description, supplier/shop code, quantity and unit, net/gross prices and VAT; indexed `barcode_values`; optional verified `matched_product_id`. |
| `invoice_files` | Content-addressed originals and parsed files with filename, SHA-256 and size. Existing primary original remains downloadable. Regenerated PDF variants retain separate hashes. |
| `invoice_payments` | Append-only opening balance, settlement, refund and reversal. Amounts and currency record actual operator-confirmed events. |
| `invoice_payment_operations` | Request UUID, payload hash and committed result. Retrying the same action cannot duplicate a settlement. |

Source facts and original files are retained independently of current product names, prices and mappings. Commercial source changes produce a visible conflict. Payment observations may refresh independently; they cannot overwrite a manual settlement ledger. There is no inferred link based on supplier prefixes or a globally matched supplier SKU.

## Stock cards and product preparation

Opening a supplier invoice resolves its goods against current stock-card identities and supplier catalog records, including cards saved after the invoice was uploaded. The detail links each unambiguous match to its stock card. Conflicting identifiers are marked for review. Original invoice descriptions, prices and quantities remain available as printed.

On a purchase invoice, use **Založiť skladovú kartu** for one eligible row or select several rows and choose **Pridať do prípravy**. The select-all checkbox covers the entire invoice. **Pokračovať v príprave** opens an existing draft. Repeated rows for one identified product share a draft item. The editor returns directly to the invoice. Saving a card in the Hub and physically receiving the goods are separate operations.

The operator endpoint `POST /api/invoices/{id}/products/prepare` accepts `{"line_ids":[...]}` and returns the saved `draft_id` with its `created` flag. The editor supports 500 items per draft. Larger UI selections are processed in batches with a fresh check of the invoice's saved draft links between requests. After a partial or uncertain result, the invoice shows links to the drafts that were actually recorded. Document rows such as freight and standalone discounts are outside this selection.

## Loading supplier documents

Manual upload uses one service, `services/invoice_upload.py`, from canonical `POST /invoices/upload` and compatibility `POST /suppliers/{supplier}/upload-invoice`. Both routes require operator authorization and return uncached errors and the same processing result. Invoices, Receiving and Suppliers use the same `InvoiceUploadModal`. Upload and receipt history are separate actions. Errors offer a log link in a new tab and keep the modal in context.

The shared flow validates the file and source facts, saves the exact original and parsed invoice rows, commits the archive, then prepares the existing supplier receiving CSV/index under its supplier lock. This does not create a receiving session, physical stock, payment or shop update. The result reports `complete` or `partial`, parsed/stored line counts, missing fields, preparation readiness and issue codes. A preparation failure retains the committed original and reports partial success; it is not a successful physical receipt or an automatically queued preparation retry. Existing file-first recovery records and supplier refresh/index reconciliation remain supported separately.

The optional `historical_import=true` upload field keeps settlement unknown for a newly archived supplier document without payment evidence. A replay preserves its existing payment assumptions and ledger. Ordinary uploads default to unpaid, including the first matching original for a checklist invoice without payment evidence or a manual review flag. A newly registered header without payment evidence defaults to unpaid when its issue and due dates bracket the registration date in Bratislava, inclusive. Existing records are left in place. See [payment planning](invoice-finance.md).

Duplicate checks are scoped to the supplier or service issuer. Repeating identical bytes with a new filename reuses the upload. A different original with the same exact number needs matching proof or raises a conflict. Different scans without a recognized number and numbers differing in case can still pass as distinct documents. Compare these manually before uploading. The warning for possible duplicates is tracked separately in HUB-034.

The modal accepts several files and submits them in order through the same upload API. Use the historical import checkbox for older supplier archives. Each file has its own supplier, optional document metadata and result. A failed file can be corrected and retried independently of the files already saved. For a PDF, omitting `supplier_code` requests detection from the supported invoice parsers. Exactly one parser must validate the original. An unreadable, unknown or ambiguous PDF needs a manual supplier selection before archival. Other formats use manual selection.

| Supplier | Implemented invoice input |
| --- | --- |
| Adventure Menu | ABRA Flexi B2B EU text PDF (EUR, zero VAT, no advance or EUR rounding). Upload or reprocess an existing PDF. Validate page sequence, supplier, dates, pieces, printed unit prices, line totals, recap and amount due. Preserve supplier codes, carton counts and lot numbers separately. Optional embedded ISDOC must agree on identity and EUR figures before recording a checksum-validated catalogue ID. It appears under the supplier code, in source_facts.isdoc_catalogue_id, and never enters piece EAN lookup or the receiving CSV because the retail pack can differ. Local CZK unit prices never replace printed EUR prices. Freight, payment fees and free display stands remain outside receiving and product preparation. |
| Summit Trade | Czech tax-exempt EUR PDF, including split totals and VAT recap. Upload or reprocess an original. Check issuer, issue and due dates, page and delivery references, prices after discount, quantities and totals. A pair stays one selling unit. A printed EAN with a letter suffix stays a distinct supplier reference. Never use its shared digits as a GTIN. Freight and cash-on-delivery fees stay out of receiving. The PDF alone cannot post a payment or stock movement. |
| ARIGA | Validated text PDF via the existing supplier parser. |
| Sloger | [Text PDF with VAT recap](#sloger-husky-sk-and-cyklo-žitný) and verified product codes. |
| Husky SK | Helios text PDF with line discounts and EAN. |
| Spokey | Slovak I6 EUR PDFs, including multi-page originals and totals-only final pages. Verify the issuer, sequence, dates, order, tax treatment, quantities, net prices, discounts and totals. Preserve the printed supplier references. Recycling fees remain outside receiving. Cash on delivery allows only nearest five-cent rounding, recorded separately from line values. No payment is inferred. |
| Gramino | ABRA Flexi text invoices in EUR with zero VAT. The verified invoice code and printed net price after discount are kept. Supplier product codes preserve leading zeros, no EAN is inferred, and free shipping stays outside receiving. Reprocessing an original validates the page sequence, discount, EUR totals and printed balance without changing Hub payments. The XML feed in CZK and the printed exchange rate are not purchase prices. |
| Cyklo Žitný | VAT-exempt EUR text PDF from POHODA. |
| SK Profi Bike | Text PDF including the separate negative code 06 for an early payment bonus. The allowance reduces totals, stays outside receiving and never marks an invoice paid. Recycling fees explicitly included in the unit price must reconcile per product and in total. They create no extra charge or receiving line. Saved PDFs support the same validated replay. |
| Zookee | Original PDF with embedded ISDOC; arbitrary scanned/text PDFs are not equivalent. |
| Lasting | ISDOC source or PDF with embedded ISDOC. Both formats resolve to the same verified invoice. See [Lasting](lasting.md). |
| Vertone | Text PDF in EUR with zero VAT and a CZK recap. Freight and used samples are separate. Only verified embedded ISDOC identifiers can prepare receiving. |
| Warmpeace | Pavel Habětín EUR reverse-charge text PDF with variant EANs. Model references and tariff numbers are evidence only. GLS freight stays outside receiving. |
| Northfinder | Text PDF in the verified Money S5 layouts, including multi-page invoices, or the supported XLS/XLSX export with explicit EUR/net columns. If a spreadsheet omits the invoice number, enter it in the modal. |
| Paul Lange | Supplier CSV obtained through the existing verified download adapter. Generic manual CSV can be archived but does not manufacture the trusted currency/tax/source contract required for receiving. |

Normalized supplier CSV/index files populate the archive automatically without an extra operator approval or “Zaradiť” step. The protected `POST /invoices/reconcile` endpoint remains for technical recovery with supplier, bounded limit and continuation key; it reads local files and never repeats receiving.

Unsupported or malformed formats retain their original with explicit unparsed/unknown fields and a warning; universal OCR is not implemented. Conflicting parsed/manual commercial facts and invalid required metadata are rejected before saving. Missing prices, VAT, dates, currency or payment evidence remain unknown. Verified supplier net prices remain net regardless of the generic upload checkbox. Northfinder preparation never invents an invoice date from upload time.

Replay is based on the exact original bytes and supplier-scoped source identity. Index adoption can retain already parsed upload rows only after original-byte equality, exact commercial fingerprint and equal row count have been proved; local product links and audit remain intact. Changed source facts fail visibly. Source retirement is checked under the supplier lock both before archiving and before preparation, including retirement between those two phases. Archived or manually processed documents cannot be silently prepared for a new receipt.

Northfinder PDF stores all printed lines and totals, including coded freight and standalone discounts. Receiving uses the invoiced quantity and the **Cena po zľave** net unit value printed on each goods row. The parser recognizes `pr` for pairs and keeps the quantity and price per invoiced pair. Freight and standalone discounts are excluded from the receiving CSV. The parser verifies the issuer, invoice number on each page, page order, EUR, line amounts and the final totals. It supports a VAT summary on a later page after the goods table has closed and accepts VAT rounded at the invoice tax-rate level. A PDF without EAN uses the existing supplier-code and catalog identity checks in Receiving. A previous XLSX receipt remains bound to its spreadsheet proof, even when its index also has a PDF attachment.

### Supplier invoice facts and credit notes

An invoice detail returns the structured source evidence alongside the primary PDF. The header preserves the printed supplier, buyer, delivery address, document and payment references, and VAT breakdown. Line items preserve the supplier code, printed unit where present, price before discount, percentage and final net unit price, VAT rate and extended amounts. A printed balance or accounting entry describes the document at issue time. Recording a later payment or a set-off remains an explicit financial operation.

Northfinder Money S5 credit notes use the same upload and supplier detection as invoices. The archive records the document as `credit_note`, with signed totals, negative credited quantities and the original invoice numbers printed on the document. A reference may point to an invoice outside the Hub. Credit notes remain available for review and download, without preparing a receiving CSV, changing physical inventory or applying a credit to another invoice. Separate settlement notices are distinct evidence and are outside this parser.

A second PDF print can join the same invoice when both prints verify the issuer, buyer, number, issue date, currency, ordered SKU lines, quantities, discounts, prices, taxes and totals. A shorter printed description must match the beginning of the longer one. Known units must agree. Each original retains its own SHA-256 and the email print retains its own parsed header and lines under `invoice_files.parsed_document`. An alternate print leaves the receipt source and posted costs in place. When due dates differ the detail shows both dates. Choosing **Použiť túto splatnosť** records the selected file, date, operator and time, updates the payment calendar and keeps the original evidence. Conflicting quantities, prices or ambiguous identities require review.

An existing unparsed Northfinder PDF can use **Spracovať uložené PDF** in the invoice detail, or replay the exact original with the shared uploader. `POST /invoices/{id}/reparse-northfinder-pdf` fills the same record only with verified facts. It also handles older supplier-archived PDFs with a filename-derived key. The printed invoice number becomes their reconciliation key. Conflicting known metadata, other matching documents, existing receipt lines or sessions, and archived or processed records block completion. The original file, invoice ID, notes and payment history remain attached. The previous source key and original SHA-256 are recorded in `source_data.pdf_parse_completion` so a pending original-only archive retry can recognize the same document. Preparation can still report a separate conflict against an existing receiving source.

The archive worker starts with the PostgreSQL API, elects one worker using a PostgreSQL advisory lock, and scans local supplier indexes every five seconds. It commits batches of 100 source keys and persists the continuation only after commit, so a crash can safely replay the batch. Index modification time/size changes restart the pass; unchanged completed indexes are skipped. Upload retries and transient failures wait 60 seconds; completed passes with source conflicts retry after five minutes. Each supplier progresses independently. This also backfills existing local indexes after deployment, including those larger than the initial 200-document refresh batch. It never downloads new supplier documents or performs receiving.

Recovery records live under `suppliers/<code>/invoices/archive-state/`; they contain local source references and cursors and must remain with the original supplier files. Protected, uncached `GET /invoices/archive-status` exposes pending work and document conflict codes without private filesystem paths. The invoice page polls this status and refreshes its list after progress; conflicting source evidence is retained for correction, never silently overwritten. Filesystem and database backups should be restored together.

CSV/TSV parsing skips leading blank/whitespace lines before detecting the delimiter and reading the header. This supports supplier-native headers such as Paul-Lange's comma-delimited `SČM,EAN,Názov,Počet kusov,Jednotková cena` through the configured mapping. A present mapped column stays authoritative: a blank price remains unknown, and a missing/invalid quantity or invalid price rejects the document instead of falling back to another column or skipping a line. Canonical `UNIT_PRICE_EX` is also recognized as an explicit net unit price without a mapping; gross prices, VAT, totals and units are not derived from it. Source bytes remain unchanged.

Replays use source identity and content evidence, not filenames alone. Two matching historical archive candidates require review. Original files are written atomically before the database commits, so a committed record never points at a half-written file. Interrupted transactions may leave reusable content-addressed files.

Supplier index reconciliation groups duplicate rows by the owner-scoped source key before applying the limit and continuation key. Processing status, notes and download timestamps may differ: candidates are imported once only when their validated commercial header/lines and nonempty sets of original SHA-256 hashes agree. All candidate rows and observed file paths/hashes are retained in `source_data.index_candidates`; distinct parsed attachments are retained too. Proven original bytes are frozen before ingestion. Different commercial facts or original bytes produce a per-document `invoice_index_ambiguous` conflict; other keys in the batch continue, and the cursor advances across conflicting keys as well. An upload's filtered reconciliation does not inspect unrelated candidates. Multiple existing receiving sessions across index aliases produce `invoice_receiving_ambiguous` instead of choosing one.

## Downloading issued shop invoices

Protected `POST /invoices/sync/shop/{shop_code}` reads an explicit date range in bounded batches. It uses the configured Upgates connection and shared API budget, fixed authenticated invoice/PDF GET endpoints, size/time limits and no redirects or automatic retries. The API's arbitrary PDF URL is never followed. A continuation resumes the bounded page; if its source identity changes, refresh the page instead of silently skipping documents.

On 23 October 2026, live BIKETREK diagnostics identified HTTP 400 rejection of `creation_time_to`, then sent as `23:59:59.999999` with the Bratislava offset; a fully historical end date produced the same parameter rejection. The Hub now serializes that cutoff at whole-second precision, `23:59:59`, retaining the selected end date and its Europe/Bratislava UTC offset. The start remains `00:00:00` on the selected first day with its own offset, including across daylight-saving transitions. Both bounds, pagination and page identity remain in place; no unfiltered fallback or retry is added. Acceptance of the corrected request remains a separate live check.

The shop-scoped source identity is Upgates `invoice_number`. Original PDF bytes and source line data are retained. A line can use an unambiguous verified shop mapping; raw codes do not globally identify products. Exact source payments and date-only evidence stay distinct from manually recorded payments.

Transport errors keep their existing error codes and Hub HTTP status mapping. Safe diagnostics add only `upstream_status` (an actual integer HTTP status, 100–599) and `operation` (`list` or `pdf`). A list failure returns these in the HTTP error's `detail`; a stopped PDF download returns them beside `stopped_error`, retaining its exact continuation. The existing invoice screen shows the translated operation and numeric HTTP status. Network/local budget failures have no invented upstream status. URLs, invoice numbers, response bodies, headers and credentials are excluded from these diagnostics; no request is retried automatically.

For list HTTP 400/422 only, `rejected_parameters` may identify an exact `creation_time_from`, `creation_time_to` or `page` from a documented JSON `messages[].property` with `error`/`fatal_error` severity, and only if that query key was sent. The diagnostic error-body read stops at 64 KiB or its five-second elapsed read budget, retaining the existing transport timeout. Invalid, truncated, oversized, slow or unreadable JSON preserves the original HTTP error without parameter details. Known names are deduplicated; unknown names, property paths and message text are ignored. The UI translates only this fixed allowlist into creation-period/page labels, never parameter values or provider messages. See the official [ErrorMessages schema](https://docs.upgates.com/api-reference/~schemas), checked 23 October 2026. An absent exact property remains unknown; the filters are not changed based on a generic HTTP 400.

Reference: [Upgates invoice API](https://docs.upgates.com/api-reference/faktury), checked 23 October 2026. The documented GET list/PDF paths, ISO 8601 creation-period filters and integer page match the current requests. This does not establish credentials, historical coverage or permissions of a particular live shop; a generic HTTP failure alone does not prove that the request format is wrong.

## Invoice screen

**Faktúry / Invoices** at `/invoices` is the document list. The old `/receiving/invoices` address redirects there. A valid linked batch is carried through for a return to the open receipt. The removed list read the supplier's receiving CSV index, so archived originals without a receiving source did not appear there. The invoice detail links active and archived receipts to their existing detail and recovery controls. The supplier dropdown uses an exact `supplier_code`, including inactive suppliers with historical documents and configured suppliers without invoices. Selecting a supplier updates the URL and resets pagination. Other filters and header sorting retain the chosen supplier. The legacy `f_supplier` parameter remains a partial supplier-name/code search for purchase documents and shop-name/code search for sales documents.

**Stiahnuť od dodávateľa / Download from supplier** runs the existing downloader for a configured supplier and shows its result and archive progress. If the B2B service blocks access, use the original sent by the supplier. The [email intake proposal](invoice-email-intake.md) describes a separate way to collect those attachments.

The financial overview and charts are collapsed by default and load only when requested. Table headers sort invoice number, supplier/shop, issue date, due date, displayed total, outstanding amount, settlement state, receiving state and filename. Financial sorts use the same authoritative snapshots as display, with exact decimal values, unknowns last and stable ID ties before pagination. Amount sorting compares original numeric amounts; it does not convert currencies.

The **Pridať faktúru / Add invoice** button opens the shared modal with a drop area and keyboard-accessible file chooser. Both add one original at a time through the shared upload service; the modal restores focus to its caller when closed. A configured supplier without a database row is resolved through the same owner service as reconciliation; the first upload creates only its supplier row, never a product or stock. PDF, document formats and JPG/PNG scans/photos share the same format, nonempty-file and 50 MiB limits. Dropping selects the file in the open supplier/metadata form; it never submits a document automatically or changes stock. Scans remain downloadable originals with unknown financial fields when unparsed; camera capture and OCR are not implemented.

## Payments and financial overview

The invoice page separates purchases from sales. The purchase dashboard reports billed values, planned payments, overdue amounts, monthly totals and aging buckets per currency. The compact detail puts gross, net, VAT, issue date, due date and balance above the lines. Unverified estimates are labelled. The information buttons explain payment and pricing. Expand processing, payment history and source details as needed. The unknown-date checkbox and its label form one control in both payment forms.

Amounts use `Decimal`, explicit cents and source precision. Zero and unknown values are different. Imported commercial totals are retained rather than reconstructed from today's tax rate or catalog. Credit notes reduce net financial totals while original source signs remain preserved.

The settlement form defaults to today in Europe/Bratislava and the known outstanding amount (the full amount for a new unpaid invoice). If the outstanding amount is unknown, it suggests the document gross amount while still requiring explicit historical opening-balance confirmation. Negative outstanding amounts suggest a refund with a positive magnitude.

For the first manual settlement, a known paid balance becomes an opening entry. If historical payment evidence is missing, the operator explicitly confirms the opening balance. A source's default/unspecified status never becomes proof of zero paid. Later payments/refunds and corrections append entries; a reversal does not delete the original event. Revision checks prevent stale tabs from overwriting each other. Network recovery queries the saved request UUID before retrying.

A document's outstanding value is derived from its financial total and recorded settlements. Overdue means a known remaining balance after its due date. Unknown amounts are visibly counted, not silently treated as paid or zero. No bank connection, automatic payment execution or email delivery is added.

## Processing without receiving and reversible archival

Migration `051_invoice_processing.sql` adds explicit document handling and archival, separate from stock receiving and the settlement ledger. A supplier invoice can be marked **Spracovaná bez skladového pohybu / Processed without stock movement** and returned to **Nespracovaná / Unprocessed**. Both directions require an operator note and a preview followed by confirmation. These actions do not receive goods, change quantities or FIFO costs, confirm a count, or record a payment. A missing historical paid amount remains unknown.

An invoice backed by a current, nonarchived posted receipt is shown as **Spracovaná príjemkou / Processed by receipt** and cannot be relabeled as processed without stock. The check includes exact supplier-scoped invoice/source/index aliases, even when the older `receiving_session_id` link is missing. An active receiving session must be resolved through the receiving workflow first. Receiving creation, finalization, resumption and recovery likewise reject archived invoices and invoices explicitly processed without stock. The invoice and receipt operations serialize on the same supplier lock, followed by receipt rows and the invoice row; neither path relies on filesystem flags for authorization.

**Archivovať doklad / Archive document** hides a purchase or sales document from active views without deleting its original files, lines, settlements or receipt history. **Obnoviť doklad / Restore document** restores its visibility and previous processing state. Archive and restore require their own notes and previews. Archive a linked active receipt first; restoring follows the reverse order, invoice first and receipt afterwards. Archiving a completed receipt does not reverse its physical effect: its `received=true` fact and original movements stay visible as archived history. It no longer owns current invoice processing. After retiring a test receipt and restoring its invoice, the operator may explicitly process the document without a **new** stock receipt; the UI explains that prior archived receipts remain. To restore that old receipt instead, reopen the manual invoice processing first. Actual stock reversal is a separate receipt operation with its own validation and counter-movements.

The invoice table, financial summary and due-date calendar exclude archived invoices by default. Their explicit `include_archived=true` option and the **Zobraziť aj archivované doklady / Include archived documents** filter show them again. Direct detail and original-file downloads remain available. New metadata and settlement edits require restoring an archived invoice first; recovery of an already completed payment UUID still returns its original result. Source refresh/reconciliation preserves `archived_at` and manual processing state and cannot reactivate a retired invoice. The legacy supplier invoice index overlays database invoice/receipt state and hides archived entries by default, without rewriting the original source index.

| Endpoint | Contract |
|---|---|
| `POST /invoices/{id}/processing/preview` | Read-only review of `action`, current `expected_revision` and nonblank `note` (up to 2,000 characters). Returns before/after state, explicit zero stock/payment effects and `preview_hash`. |
| `POST /invoices/{id}/processing/apply` | Same reviewed fields plus a new `request_id` UUID, exact `preview_hash` and boolean `confirmed=true`. Revalidates receipt facts and revision under locks, then commits state and audit atomically. |
| `GET /invoices/{id}/processing-operations/{request_id}` | Exact original result of this completed operation, including after subsequent actions. |
| `GET /invoices/{id}` | `processing` contains effective state, manual state, archive state, related receipts, allowed actions, blockers and the latest 50 immutable audit entries. |

Actions are `process_without_stock`, `reopen`, `archive` and `restore`. The independent `processing_revision` prevents two stale tabs from applying different changes. A changed preview or receipt state fails before a write. `invoice_processing_operations` retains the exact request identity, authenticated actor, note and before/after snapshots and rejects updates or deletions. Reusing a UUID with changed content is a conflict; exact replay returns the saved result without another operation. Deleting an invoice with this history is also rejected.

Before sending a processing or payment write, the UI saves and verifies its exact pending request in session storage. If storage is unavailable, no write is sent. After an ambiguous response, recovery or retry retains the same UUID and payload, including across a page reload, and is bound to the original signed-in user. A missing recovery result does not itself authorize a fresh UUID.

## Due date calendar

Supplier invoices include a week, month and year calendar, collapsed behind **Kalendár splatností / Due date calendar** by default. It loads only when opened and is absent from **Doklady z e-shopov / Shop documents**. Weeks start on Monday; the date selector, previous/next controls and Today action navigate without changing invoice facts. Selecting an invoice opens its existing detail. Crowded dates show a count and a selected-day list, so records beyond the compact cell preview remain accessible. Year view shows all twelve months and lets the operator open a month or a day.

The selected period shows payment sums by currency. Month/week views include expandable Monday–Sunday rows with date ranges, remaining amounts and invoice links. Month boundaries clip the first and last weeks to avoid double counting. Each month in the year view has its own sum. Planning sums include positive balances and clearly labelled purchase estimates. Recorded partial payments reduce the estimate. Fully paid invoices contribute zero, and unrelated credit notes never reduce the budget. A currency group with no usable amounts displays an unknown sum. Mixed groups show the planned subtotal, the estimated portion and a count of excluded documents.

Protected `GET /invoices/calendar` returns `totals`, `weeks` and `months` alongside invoice items and accepts `range_from`/`range_to` for an inclusive period of at most 366 days. The calendar is independent of the table page and follows the applied direction, exact supplier, source/number, issue-date, due-date, amount, currency, receiving and payment filters. `date_from`/`date_to` still mean invoice issue dates; they are not reinterpreted as calendar due dates. Sorting does not restrict calendar coverage.

The read is limited to 5,000 candidate invoices after the SQL filters and before the financial status/overdue filters. A larger period fails visibly with `invoice_calendar_range_too_large`; no partial calendar is presented as complete. Choose a month or supplier to reduce the range. Errors and filter changes clear old calendar events, including a late response to an aborted request.

Due dates come from saved invoice data. Documents without a due date remain in the table and cannot appear on a calendar date. Payment state and overdue markers use the settlement ledger and the explicit new-upload unpaid default. Amounts retain their currency and are never summed across currencies. This endpoint has no writes, external API calls, file downloads or new migration.

The calendar displays gross and outstanding amounts by currency for each day, week and month. Switch the toolbar between both values, outstanding only and totals only. The first column in month view shows the ISO week, invoice count and sums for the month dates in that week.

## Service invoices and completeness

For supplier PDFs and scans, operators may transcribe the printed gross total and currency together under the optional document fields. The upload compares these values with parsed facts and registered headers. A matching original retains the registered settlement. A header alone does not establish product lines or a receipt.

Select **Faktúra za služby** when uploading in Faktúry to record the issuer as free text without a supplier card. Supply the issue date, due date, currency, gross total and the document number if printed. The form may leave explicitly readable PDF fields blank. The archive retains the original and the service document takes part in payments, exports and the calendar. No stock or receiving lines are created.

In **Kontrola úplnosti faktúr**, select an issue-date period and read a CSV, XLSX or text-based PDF checklist. Include Vystaviteľ and Číslo faktúry headers. The preview displays optional issue date, total and currency plus unparseable rows. Comparison uses the issuer and invoice number in the selected period. Findings include links to matched documents and reasons for duplicates, ambiguity or differing facts. Neither endpoint writes invoice data.

## Vertone and Warmpeace originals

**Process saved PDF** in a purchase invoice uses the supplier already attached to the original. The operator endpoint `POST /invoices/{id}/reparse-supplier-pdf` uses the replay adapters registered in `invoice_pdf.COMPLETABLE_PDFS`. The previous Northfinder endpoint retains its scope. The original, identity, header, payment history and receiving safeguards also apply to replay via upload. Uploading an old original for the first time requires selecting historical import if its payment state is unknown.

Vertone requires an exact invoice number, matching variable symbol, issuer, dates, zero tax, all row amounts, subtotal and amount due in EUR. A second page can contain the Czech currency recap and footer. When a single ISDOC is embedded, the parser checks supplier ID, currency, dates, number, symbol, ordered descriptions, quantities and EUR totals against the PDF. CZK unit costs never replace printed EUR prices. Seller codes and validated barcodes identify goods only. Unprinted zero-value stickers stay in the document facts. Freight, samples and unprinted items do not enter the receiving file. Without ISDOC only the printed lines are archived. On a previously parsed text-only invoice, **Process saved PDF** can add identifiers to the same unchanged lines after rechecking the original bytes, previous facts, absence of receipts, and missing identities. This preserves invoice IDs and settlements.

On first import or identifier enrichment a conflicting Vertone barcode, a discrepancy with the active supplier catalogue or an unrelated card cannot authorise a match. To corroborate an existing barcode owner, the card needs the same SKU or the explicit supplier-scoped code. The source identifiers remain visible. Review rows have no product link or draft action. No receiving CSV is generated for the document while a row needs review. Reprocessing an unchanged original retains that decision.

Warmpeace checks page sequence, the number on every page, unique line numbers, EAN checksums, discounts, rounded line totals and amount due. A one-cent difference between the sum of rounded rows and the total is accepted only when the unrounded discounted positions reproduce the printed total on rounding once. The archive keeps both printed values. Advances and unsupported layouts require review. The effective unit cost is the printed discounted line net divided by the invoiced quantity to four decimals. Only goods with verified EANs enter the receiving file. Neither operation changes physical stock.

### Total Outdoor

Select Total Outdoor in the annual checklist before importing the original B2B **Faktúry** XLSX. The first column says **Číslo objednávky** even on the invoice report. Only this supplier's invoice layout qualifies. Compare issue dates, due dates, EUR amounts, paid and outstanding amounts. Register only missing, reviewed headers. Paid amounts reflect the supplier's statement cut-off. The import does not assign a bank, transaction date or payment method.

The Helios text PDF parser checks the issuer, invoice number on every page, variable symbol, page order, printed quantities, original prices, discounts, line totals, zero tax and both totals in EUR. The second half of an item and the final total can continue onto another page. The archive retains brand, supplier code, country, pre-discount price, printed weight and costs after discount. Only goods enter the receiving file. Shipping and collection charges remain separate. The PDF has no EAN. Never infer a Hub SKU from the supplier code. Adding a matching PDF to a registered header keeps its ID and settlement evidence and does not receive stock.

In the annual checklist, an administrator can also compare the B2B detail against saved, unprocessed invoices. Use a UTF-8 TSV without a header. Fields in order are invoice number, barcode, supplier code, portal item name, brand, integer quantity and net line amount in EUR with two decimals. Include all goods together so conflicting uses of a code across invoices are visible. Leave out freight and fees.

Preview checks one-to-one line identity, code, name, brand, quantity and amount. Ambiguous or conflicting rows are skipped. Confirming records the matched EAN with a **B2B** label and an audit reference, separately from the original PDF fields. Check each offered card and select only verified variants. This links the selected invoice lines only. It creates no permanent supplier alias, product, payment or movement. The server verifies the preview again and recognises an exact retry. After an uncertain response check the invoice and sync log before any further action.

### Existing Warmpeace variants in xTrek

In a parsed, unprocessed Warmpeace invoice an administrator can select missing goods and choose **Overiť vybrané varianty v xTreku**. The preview uses the complete stored administrative export. Only an explicit Atomer variant code equal to its own unique, verified EAN can be retained as a legacy SKU. The parent must have the W prefix and the exact printed reference. Both records must identify Warmpeace. Check names, colors and sizes before confirming **Vytvoriť karty iba v Hube**.

The application rechecks the export, selected invoice lines, pending drafts and current identity owners under locks. A changed export, ambiguous selection or existing owner blocks the whole selection. The matching line stores the original export fingerprint, native ID, parent, operator and card ID. Retrying the same confirmation returns the recorded outcome. This creates no Upgates mapping, receipt, purchase cost, payment or shop write. Existing new-card tracking policy is unchanged.

## Activent 365 documents

Activent 365 accepts Czech and English Altus VARIO EUR originals with zero-rated VAT. It validates page numbers, document identity, quantities and printed totals. Freight, payment discounts and turnover credits stay in the archive and are excluded from goods receiving. Uploading the same original can complete an unparsed record while preserving manual payments. Completion requires matching original bytes and compatible stored financial and date fields; a different print remains subject to reconciliation.

## Vavrys documents

Vavrys SK accepts item summaries split from their repeated detail SKU by the numbered continuation header. Vavrys CZ retains explicitly itemized euro postage in the invoice totals and excludes it from goods receiving.

The first validated Vavrys PDF creates its supplier entry if needed. The Czech and Slovak issuers share the commercial supplier. Reconciliation and goods receiving use the issuer and number as the key, even when both issuers print the same number. The archive displays the number as printed. Both PDFs are sufficient for archive and goods receiving. The Slovak document's postage is part of the invoice gross and VAT recap and is excluded from the receiving CSV. Upload the matching ISDOC after the PDF, or include both in one upload batch. An attachment is accepted only when issuer, number, currency, totals and item quantities/net amounts agree. The source files are available from the invoice detail.

## Accountant download

Select documents and download a ZIP through authenticated `POST /invoices/export`. Each archive includes original/parsed attachments and `manifest.csv` with document IDs, source, dates, original currency, totals, payment state, outstanding balance, filenames and SHA-256. Multiple PDF versions have distinct file IDs; the manifest identifies them. Source bytes are preserved. Spreadsheet formulas in source text are neutralized in the manifest.

The export is bounded to 200 selected documents, 50 MiB per file and 200 MiB total. Missing, unsafe, changed or oversized files fail before any partial archive is returned. A download is not an email to the accountant.

## EAN/SKU investigation

`/product-trace` accepts a scanner EAN, exact Hub SKU, supplier/manufacturer code or supplier feed name search. Linked product names and SKUs in invoice details open this full overview by product ID. `GET /product-trace` performs local database reads only. Leading zeros are preserved. Multiple matching cards require explicit selection; independent supplier codes are not matched globally.

The screen provides:

- Product image, identifiers, type and base unit, plus stored storefront/admin links for each linked shop and a link to the stock card. Variant observations are taken from the exact variant; unsafe URLs are omitted.
- Warehouse quantities only where stock is confirmed; unknown stock is not zero.
- Supplier, shop and manually set prices with their source, currency and observation date. Unknown currency or tax basis stays visible.
- Paginated invoice item occurrences, including barcode-only items not yet assigned to a card. A proven different product owner wins over a repeated barcode.
- Paginated immutable stock movements, with document and order references.
- Recorded Hub sale/return quantities and monthly history, explicitly limited to the Hub ledger.
- Separately, quantities from downloaded sales invoices/credit notes, grouped by the original invoice unit. These are never added to stock-ledger sales or converted from packs to pieces without evidence.

Shop price currency comes from the exact observed price or its language in the connection-scoped saved shop options. The observed amount must match the stored shop price. Missing or ambiguous currency remains explicit; no EUR default or external request is added to a trace lookup.

Feed results are a separate bounded list of up to 100 supplier-owned records, including products without a Hub card. Exact supplier/manufacturer codes and all saved EANs preserve leading zeros; name searches use normalized text and escape SQL wildcard characters. Only explicit `product_supply_sources` ownership provides a Hub-card link. Supplier availability remains separate from warehouse stock, and inactive entries and observation timestamps remain visible. Searching never imports or links a card and never refreshes an external feed.

Feed storage uses `supplier_products` for normalized catalog records, `supplier_feed_items_raw` for raw parsed input records and `supplier_feed_runs` for refresh history; original feed files remain in supplier directories. Search coverage depends on the most recent successful local feed import. See [supplier-catalog.md](supplier-catalog.md).

Unparsed invoices and incomplete historical downloads limit search coverage. The screen reports that limitation; it does not claim a complete external sales history from a partial local archive.

## Deployment and validation

Migration 033 is additive and preserves prior invoice IDs and files. The explicit migration runner and API image include it after 032. It does not automatically download historical invoices, issue documents, apply payments or activate stock authority. New supplier upload/refresh actions and automatic recovery populate the archive; the visible shop download control still explicitly requests external shop documents. The automatic archive worker adds no schema migration.

Migration 051 is additive and starts existing invoices as manually unprocessed and unarchived; it does not change any physical receipt facts or archive documents automatically. Its runner and image packaging are required before using processing and archived-view endpoints. Reversing a document action uses the audited opposite operation, retaining all history; do not drop its columns or operation table after use. One-time retirement of test documents is a separate explicit API operation against a frozen ID list, not a migration side effect.

The October 2026 planning/recovery changes add tests for decimal weekly/monthly sums, payment defaults, hidden UI, supplier-scoped feed search, variant image/link/currency observations, commit-before-cursor ordering and recovery across more than 200 records. Tests cover source ownership and replay, exact invoice amounts, original-file boundaries, payment concurrency and recovery, private routes, bounded downloads, barcode ambiguity, zero/unknown values and UI interactions. PostgreSQL cases run in isolated CI schemas; local skips are not counted as successful database verification. Production migrations and the deployment health/auth checks must complete before this feature is described as deployed.

The November 2026 invoice handling tests cover process/reopen/archive/restore with unchanged original bytes and unknown money, receipt ownership and exact supplier aliases, replay after later actions, simultaneous requests, rollback, stale receipt previews, immutable audit, source replay without resurrection, archived finance guards and active-only table/stats/calendar/index views. The UI suite exercises mandatory reasons, explicit preview/confirmation, exact retry after a lost response or remount, storage failure, account changes, archive restoration and receipt-owned action blocking. These isolated checks do not assert that production data has already been reset or stock authority activated.

## One-time test reset and exact source restoration

Freeze the intended receipt IDs, invoice IDs and supplier source keys before the reset. Archive receipts first, then invoices. Each change uses its normal preview/apply API with a reason and UUID; original files, stock movements and payments remain intact. Adopting an operational opening quantity is a separate stock adjustment and must not replay old supplier invoices. See [receipt recovery](receiving-recovery.md).

A malformed supplier source may not yet have an invoice row. Its exact index key can be retired through operator-only `POST /api/invoices/source-archives/preview` with `{request_id,supplier_code,source_key,action:"archive",note}`, followed by `POST /api/invoices/source-archives/apply` with the same fields plus `{preview_hash,confirmed:true}`. The key follows the saved index's `original_number`, then `number`, then raw `invoice_id`; do not replace it with a guessed filename or stripped alias. Existing active invoices must be archived before retiring their source. Reuse the UUID after an uncertain response; `GET /api/invoices/source-archives/operations/{request_id}` retrieves the recorded result.

Source retirement blocks automatic reconciliation and both parsed and original-only upload ingestion under the same supplier lock. A queued upload for a retired key finishes with `archived_skipped:1`, creates no invoice and leaves the original document untouched; it does not keep retrying a deliberately excluded source. The latest event for that exact supplier/key determines the state.

Restore the source through the same preview/apply endpoints using `action:"restore"`, a new UUID and a reason. Restoration itself creates no invoice, receipt, payment or stock movement. A subsequent upload/reconciliation can ingest the source again; repeated attempts retain one invoice through the existing source identity. Restore an archived invoice before restoring its receipt. If a restored historical invoice is marked processed without stock, first reopen that manual handling before restoring an old receipt. Historical receipt movements remain visible throughout.

## Identifikácia v riadku faktúry

Tabuľka zobrazuje pôvodný EAN z dokladu. Pri chýbajúcom EAN využije jednoznačný variant v katalógu daného dodávateľa alebo overenú väzbu na kartu. Konflikt alebo viac neekvivalentných EAN sa zobrazí pomlčkou. Krátky názov pochádza z feedu či karty a zachováva rozlišujúce variantové hodnoty. Pôvodný názov zostáva dostupný nad riadkom. Doplnenie slúži na zobrazenie a zachováva pôvodné údaje dokladu.

## Register documents without an original

In **Faktúry → Kontrola a doplnenie faktúr**, choose the supplier and review CSV, TSV, text, XLS, XLSX or a text PDF. A screenshot is transcribed locally with Tesseract. Check the editable transcription and preview before comparing. Northfinder's gross, currency, dates, document type, paid and outstanding columns are supported. The buyer column does not identify the supplier. Use the same panel for manual entry. A supplier and document number suffice. Keep the issue date, due date, gross amount and currency where available. Leave an unknown issue date empty until verified. Annual reference lists still require issue dates. Dates of payment and maturity, currency, and gross amounts may remain unknown. Monetary observations require a gross amount and currency. A blank historical payment stays unknown.

The register endpoint rechecks all submitted identities while holding the supplier archive lock and only creates missing purchase documents. Conflicts and archived matches are reported separately. A header has no original or lines and creates no stock. The normal upload/reconciliation path can enrich the same ID when the supplier, number, issue date, document type and known financial facts agree. The original can complete fields left blank on the registered header. Any existing manual payment history remains on that ID. The list, invoice detail, annual report and readiness use the same evidence classification. The technical role of the primary source file is independent of the invoice PDF.

| Invoice PDF | Parsed rows | State |
| --- | --- | --- |
| No | No | Iba základné údaje |
| Yes | No | Originál bez spracovaných položiek |
| No | Yes | Spracované položky, bez originálu |
| Yes | Yes | Originál s položkami |

Only the actual invoice PDF counts as an original. Attach it as **Originál PDF** on the existing record. CSV, ISDOC, spreadsheets and other files can supply data or items and remain downloadable. A pro forma, delivery note or generic PDF attachment never establishes invoice coverage. Attachment alone does not replace existing lines, amounts or payment history. The primary download prefers the invoice PDF. An import source keeps its original bytes and replay identity.

In the annual report an administrator can preview and confirm missing values from the latest B2B list for the exact goods supplier. The service skips multi-issuer Vavrys, conflicting fields and non-unique numbers. The review identifies each archived, undated CSV invoice with parsed items that would also be restored. Confirmation rechecks the list revision, record versions, proposed changes and receipt snapshots under locks. It uses the existing restoration audit and appends the changed fields to source_data.b2b_fills. A stale confirmation fails without writes. No change to receipts, stock, payments or shops. No schema migration.

Warmpeace documents without a discount column require quantity times price to match each row. Vertone can retain a validated zero-value ISDOC chalk extra as supporting data only, outside the printed lines and receiving.

The Activent adapter also accepts the Czech single-page format with decimal-point line prices. It verifies the tax recap and printed rounding. Freight and a prepayment discount stay outside the goods lines. Conflicting final and tax totals are both retained for review, using a separately printed amount due when it agrees with the item and tax recap, otherwise the final boxed amount if no separate amount due is printed. An unexplained difference must be a whole-euro print of the verified subtotal and remains visible.

The existing shop archive sync can also select an exact invoice number within the chosen period. Only its original is downloaded and archived.

If a shop sends a monetary value that cannot be represented exactly in the archive, the existing shop sync can use the amounts printed on the same issued Slovak Upgates EUR invoice. It verifies number, dates, number of rows, VAT recap, document and line totals. The original source JSON, fingerprint and PDF are retained. The source payment observation stays independent of the printed item prices. Unsupported or inconsistent originals remain flagged.

## Annual supplier check

Creating a goods supplier through `POST /api/suppliers` checks configured and database suppliers, inactive cards, working names and aliases under a PostgreSQL advisory lock. A single exact working name (case and whitespace ignored) gets the new code on its existing row. Its reference lists and portal reviews remain accessible via the previous subject. A conflicting identity, including a loose normalized match, returns 409 for review. Service issuers are independent. Rollback on a failed configuration save leaves the working name unassigned.

Open **Faktúry → Kontrola a doplnenie faktúr**. The year selector uses the issue date. A direct link such as `/invoices?progress=2026` opens that year's table. Goods are the default. Select **Iba služby** for service issuers. Search includes aliases. Open a row for document links, the reference list, comparison issues and local source coverage. The one-time comparison and manual header tools remain separate.

- The active total includes purchase invoices and credits dated in the selected year. The archive column counts archived rows with dates in that year. The undated column includes all undated rows, even archived ones, for every year. Each row belongs to one of these categories. A timestamp suffix can flag a possible copy but never merges identities or assigns an issue date.
- Missing originals are active, dated documents without an accessible invoice PDF. The protected path, PDF signature and known length are checked for the primary file, alternate prints and explicit invoice PDFs. This does not certify the document contents. The detail also shows local CSV counts and unlinked supplier index/CSV evidence across years. Those sources can overlap and never increase the document total.
- Administrators can enter one private name per line. For goods, `Name | supplier-code | alias` links the working entry to an existing owner. Leave the code blank for a pending name. Later, enter the same name with its code to link it. A known code cannot be reassigned. Multiple issuer identities remain separate from searchable aliases. The roster never creates cards, credentials or invoice records.
- Preview a statement from 1 January through the chosen date, inspect matches, missing numbers and conflicts, select its source, then explicitly save a complete reference for that period. Replacing it appends a version. Review combined evidence before saving a combined list. A saved statement records document facts, provenance, coverage, time and actor. Explicit B2B statements also retain structured paid and outstanding amounts for comparison with the ledger. The table rechecks it against the current archive on refresh, including newly uploaded originals and archived conflicts. No statement means unknown coverage. An available original and a matching registration are distinct checks.
- Authenticated invoice endpoints under `/api/invoices/progress` provide GET by year, POST `/compare` for preview, POST `/lists` with expected revision, and admin POST `/names`. Migration 078 is additive. None of these requests connects to email or B2B, registers invoice headers, posts stock, restores archives, or changes payments.

### Rýchle akcie v zozname
Dátum vystavenia aj splatnosti sa zobrazí vždy na jednom riadku. Ak je text stavu príjmu dlhý, môže sa zalomiť vo vlastnom stĺpci, aby ostalo miesto na stav originálu a tlačidlo stiahnutia. Na úzkych zariadeniach sa tabuľka posúva vodorovne.

Číslo dokladu otvára celý detail. Stav úhrady otvára dialóg tej istej evidencie platieb. Pri neuhradenom alebo čiastočne uhradenom doklade možno hneď doplniť platbu, pri uhradenom sa zobrazí história. Zatvorenie zachová filtre a stranu. Stav príjmu otvára príjemku alebo ručné vybavenie s náhľadom a potvrdením. Pre podporovaný rozparsovaný dodávateľský zdroj možno založiť príjemku priamo z tohto miesta. Priama dodávka celého dokladu do objednávok používa existujúce spracovanie bez skladového pohybu.

V príjemke zadajte skutočne prijaté množstvá. V potvrdení zapnite rozdelenie zvyšku a pri každej položke uveďte počet kusov pre objednávky. Hub zobrazí aj počet chýbajúcich kusov. Z piatich napríklad prijmete dva na sklad, jeden dáte priamo do objednávky a dva ostanú otvorené. Do skladu sa zapíšu dva kusy. Zvyšné dva neskôr naskenujete cez Príjem proti tej istej faktúre. Pri opakovaní požiadavky zostáva pôvodný rozpis a pohyby sa neduplikujú. Keď sú všetky kusy rozdelené, príjemka sa uzavrie. Klasifikácia neodosiela objednávky zákazníkom.

Na telefóne tlačidlo **Vyhľadávanie a filtre** sprístupní číslo faktúry, dodávateľa a dátumy. Rozšírené pohľady sú pod **Prehľady**. Stavové filtre sú priamo nad zoznamom. Pri posúvaní tabuľky do strán zostáva číslo faktúry viditeľné.

Individual and batch settlements accept an explicitly unknown payment date. The amount settles the balance immediately. The ledger keeps the date empty and records the entry creation time separately. Operators can select a bank transfer or card for Tatra banka or Slovenská sporiteľňa, cash on delivery, or cash. The method is optional.

## Related documents and duplicate review (HUB-032, HUB-034)

Use **Pridať doklad alebo prílohu** for a pro forma, delivery note, packing slip or another supporting file. Provide the supplier and optionally the final invoice number. Only a single active purchase invoice with that supplier and final reference can resolve the file automatically. If this becomes ambiguous, the file returns to the review list. An operator can explicitly assign a pending file from the final invoice detail. That detail also accepts PDF and ISDOC attachments. Use the normal validated upload to complete a registered invoice or prepare receiving. Only that path interprets commercial facts.

Migration 084 installs the independent non-posting file index. The operator endpoints under /invoices/documents use confined archive paths, content hashes and attachment downloads. Files in this index are outside financial reports and stock. The primary file and validated alternate prints remain in invoice_files.

The shared upload checks the issuer, document type, case-insensitive number, currency and gross amount under the archive owner lock. A different file with the same number and gross amount cannot create a new invoice. Existing verified print and header-completion rules remain in force. A number collision with different or uncertain amounts, or an unnumbered scan matching issue date, currency and gross, returns HTTP 409 with comparison details. Cancel leaves the archive unchanged. To create a separate invoice resubmit the unchanged file and metadata with the displayed decision token. The server rechecks the match and allocates the first free suffix B through Z. It retains the printed number for later checks. If no number was printed it remains unknown. A second supplier index key with the same number is reported as a conflict by the background reconciler. Conflicting numbers require manual receiving review to protect the original receiving source.
