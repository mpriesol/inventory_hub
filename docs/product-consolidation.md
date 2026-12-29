# Reviewed consolidation of one physical product identity

The operator can retire duplicate Hub cards after establishing that they describe
the **same complete retail unit**. One current card then owns all explicitly
reviewed shop listings. The original product IDs, SKUs, identifiers, balances and
historical movements remain on their original records.

This V1 changes current identity ownership only. It does not add quantities,
transfer stock or costs, confirm a count, create FIFO layers, delete native
products, send shop updates, or enable a collector or publisher. For example,
historical unconfirmed quantities of 3 and 2 remain 3 and 2 on their respective
original IDs. They do not become a confirmed quantity of 5 on the surviving card.
Current stock still requires the existing separately confirmed opening or
receiving workflow.

## One-off atomic identity migration

The separate operator API supports an explicitly reviewed set of up to 64
disjoint groups in **one local database transaction**. This route is for a
bounded migration whose physical identities have already been reviewed. Its
native inputs are operator-attested saved catalog evidence; the server performs
no remote requests. It does not assert that the global publication graph is
clear, that historical native effects never occurred, or that source/content
publication has completed. The ordinary UI workflow below keeps its existing
fresh native reads and dependency admission.

All three routes require operator access and return `Cache-Control: no-store`:

| Route | Contract |
| --- | --- |
| `POST /api/product-consolidations/one-off/preview` | Read-only, repeatable-read local snapshot; returns the exact request hash, preview hash, groups, plans and preserved-row hashes |
| `POST /api/product-consolidations/one-off/apply` | `{ "request": <exact preview request>, "preview_hash": "<returned hash>", "confirmed": true }`; rechecks all groups and commits all or none |
| `GET /api/product-consolidations/one-off/{request_id}` | Returns the complete immutable batch result, or 404 when no committed batch is visible |

The preview request has one fresh `request_id`, `approved_scope_sha256`,
`groups`, `native_catalogs`, and three literal acknowledgements:
`identity_scope_confirmed=true`, `preserve_all_raw_history=true` and
`keep_catalog_campaigns_paused=true`. Each group uses the ordinary consolidation
request fields with **no `request_id`**. The server derives its new child UUID
from the batch UUID and exact keeper/retired IDs; it never reuses an earlier
single-group preview UUID. Product IDs, existing mapping IDs, target native
identities and target codes must be disjoint across the batch. The approval-file
hash is provenance; a separate canonical request hash binds the actual full
group/evidence/acknowledgement body.

Each native catalog supplies `shop_code`, the current connection `fingerprint`,
timezone-aware `captured_at`, `export_sha256`, `complete=true`,
`unfiltered_products_export=true`, the exact selected `leaves`, `absent_native`
tuples and `absent_codes`. Leaf fields are the normalized
`product_link_source._leaf` output, including supplier identity when required.
An absent tuple is `{is_variant, parent_id, external_id}` with native IDs as
positive decimal strings. The selected leaf and absence sets must exactly
match all plans; unrelated extras, omitted claims, contradictory codes and
changed parent/native identities are rejected. The input records a complete
unfiltered products export, **not independent verification of separate archived
partitions**. Its absence claims remain explicit operator-reviewed evidence.
Capture age is limited to four hours, and the server rechecks current local
connection fingerprints without HTTP.

If an embedded catalog variant omits axes, previously reviewed axes can be
supplied separately as `reviewed_attributes`, `reviewed_attributes_sha256`
(the canonical compact sorted-key JSON hash of that list), and
`reviewed_attributes_source_sha256` (the retained evidence-file hash). This
requires an empty catalog `attributes` list. The original list remains in
`catalog_attributes`; the effective comparison is labelled
`operator_reviewed_retained_evidence`. This does not turn the older evidence
into a fresh observation. Exact local/supplier GTIN, article and axis checks
still run. Raw native barcodes are independently classified by the existing
normalizer; a caller cannot hide an invalid barcode by omitting it from the
supplied classification.

Before any mutation, the server reuses the existing complete mapping plan,
whole-piece units, active keeper, alias exclusion, GTIN/axis, supplier and
foreign-owner checks. The one-off route preserves all original typed product
references, including invoice/receiving and source-card evidence, on their
original IDs. It still rejects confirmed nonlegacy physical movements,
reservations, quarantine, FIFO/tracking and order/native stock dependencies.
An imported `INITIAL` movement may retain a SKU from before a rename. The
one-off route accepts that original reference only when it equals the current
SKU or an exact `internal_sku` on the same raw product ID with no supplier
scope. The historical alias must not also identify another product through a
current SKU or internal alias, including another card in the reviewed group.
The import type, creator and matching Upgates source must still satisfy all
legacy-history checks. Movement references and identifier rows remain unchanged;
the ordinary consolidation route keeps its existing admission.
Indexed current publication gates cover selected IDs/codes and parent codes;
pending external delivery cannot be waived by the acknowledgements. Atomer
worker/review/local locks require runnable campaigns to remain explicitly
paused. Retained pending jobs and category intents are neither completed nor
withdrawn by this operation.
An unresolved publication returns
`consolidation_batch_pending_publication_<table>`, where the suffix names the
fixed gate that blocked the request; it contains no publication payload.
An AI job with no `update_preview`, or the JSON `null` written by review/reopen,
is not an unresolved update at this gate. Actual unresolved previews and malformed
non-null values still block the batch; the operation never edits those jobs.

Apply takes the identity and warehouse/product locks, then fences the complete
installed product-FK tables and relevant writers. A fixed census checks the
enabled 047 audit, mapping, alias, retired-reference and shared-sale guards.
Migration 085 installs the same retired-reference guard for supplier packs.
Active and disabled pack records keep their original card and block consolidation
of referenced cards. The empty registry allows unrelated consolidations.
Full original row hashes cover every typed product reference; protected product
fields and original mapping price/quantity observations are also compared
before and after. No identifier, supplier relation, balance, movement, invoice
or source-proof foreign key is transferred. Existing maps are retired with the
normal audit stamps, new current mappings point to the keeper, and former
cards become inactive with normal one-hop canonical aliases. All normal child
audits become completed before the existing deferred constraints are checked.
Only then does the single batch transaction commit. A failure in the last
group rolls back every earlier group and child audit too.

The route adds no schema. Batch metadata lives inside the ordinary child's
`dependencies.one_off_batch`; the first child also retains the exact normalized
batch request. This is explicit migration admission, not a fabricated complete
typed dependency scan. Completed children remain readable by the existing
strict consolidation parser. The stored result includes all child IDs/results,
the batch request and preview hashes, and the unchanged full-history hash.

Save the exact request and UUID before sending. After a lost response or a busy
error, use GET for that same batch UUID. A 404 while an earlier POST may still
be running is **not proof of rollback**. No batch error claims `known_unapplied`
merely because the current invocation rolled back. An exact replay returns the
completed immutable result; a changed body or preview hash under a completed
UUID is rejected. Do not allocate a replacement UUID to work around an unknown
outcome. Payload/proof size is bounded at 5 MB, each scoped history selection at
100,000 rows, and local capture/apply at 180 seconds. Limit and lock failures
never admit a partial batch.

## Operator workflow in Products

The unified **Sklad → Produkty** editor exposes **Zlúčiť karty** for 2–10
selected cards. Save or discard outstanding editor changes first. The dialog
loads the complete current selection, shows each card's SKU, barcode and axes,
and requires an explicit choice of the card to keep. Search and selection use
the existing product editor; the dialog does not infer that similar names prove
the same physical unit.

Every existing mapping is shown, including unlisted mappings and mappings to
inactive or unsupported shops. Complete native identities can prefill the
unchanged keeper `retain` and duplicate `bind` actions. Missing IDs remain
missing and require an explicit exact target; they are never derived from a
title or SKU. Advanced mapping decisions reuse the existing reviewed absence
and replacement contracts below. A shop or identity conflict remains visible
and must pass the server's original checks.

Enter the physical retail unit, the reason the cards describe that same unit,
and primary-source HTTPS links. Confirm the physical identity and preservation
of existing history, then prepare the preview. The preview displays the exact
keeper, retired cards, mapping plan and dependency blockers. Applying requires
an eligible preview and a separate final confirmation of that displayed plan.
Editing a prepared review first explicitly expires that saved review; otherwise
its pending dependency would block the replacement preview. The original
request and audit remain stored. Closing the dialog instead retains the review
for recovery.
The optional keeper-invoice/receiving and supplier-GTIN proofs remain explicit
opt-ins; opening the dialog does not activate them.

The form keeps the original request UUID and exact preview/apply payload in
this tab's session storage before submission. **Obnoviť zlúčenie** reopens that
operation after closing the dialog or reloading. After a lost response, read
the original result or retry exactly that operation. A prepared GET following
an uncertain apply is not evidence that apply did not run. The UI keeps that
operation frozen until a completed result or the server's explicit
`known_unapplied` response or persisted `expired` state settles it. Discarding a
review also has a persisted exact request and recovery path; it never treats a
missing response as successful cancellation. It never starts a replacement operation
to work around an uncertain result. Credentials stay outside browser storage.

Completion reloads the editor when the dialog closes. The original IDs, codes,
identifiers and history remain auditable through the saved operation. This
reusable workflow needs no per-card code change or PR. Existing limitations on
alias groups, supplier ownership, physical stock and dependencies still apply.

The UI and selection API add no migration or configuration requirement. A
code rollback can remove the controls while retaining the existing consolidation
tables and records; never reverse completed consolidations by deleting their
history. Automated checks use synthetic data and do not establish that any
particular live group has been merged.

## Physical identity and allowed scope

The keeper and every duplicate must be `item_type=stock`, `stock_unit=pcs`. The
keeper must be active. By default, the keeper must have exactly one registered verified GTIN identity;
equivalent valid UPC/EAN representations count as one identity. Every other
verified barcode must belong to that same identity. Unrelated owners, including
inactive owners, remain conflicts. Missing or contradictory physical variant
evidence requires an independent review before using this workflow.

The review records public manufacturer or other primary source URLs, a concrete
description of the complete physical unit, and the reason the existing cards
refer to it. A common name alone is insufficient. The server also compares
available canonical axes on the cards and fresh native listings. Any conflicting
common color, size or other canonical axis blocks the operation, apart from the
explicitly scoped size equivalence below. It never
invents an EAN, manufacturer code or conversion factor.

Each sales target has factor **1**. A complete sealed pair or complete cookware
set can be one stock piece when that is the unchanged retail unit. Consolidating
two listings for that same complete set does not split it into its components.
This factor-1 alias case is distinct from the reviewed loose-piece multiples
described in [shared stock sales](shared-stock-sales.md). When several targets
exist in one shop, their mappings use the same explicit shared-sale mechanism,
each with its own native identity and a factor of 1. A single target stays an
ordinary mapping. Existing shared groups cannot be consolidated or extended by
V1; use their dedicated review workflow.

Existing aliases cannot be reversed, extended or chained by V1. A previously
retired card cannot become a keeper. Every existing mapping of every selected
card must be enumerated, including unlisted mappings. A duplicate with a scoped
`supplier_sku` identifier is unsupported in V1: deployment migration032 still
validates original supplier ownership, and its deployed SQL is unchanged.
Keeper supplier aliases and bindings remain supported. Existing pending pushes,
non-unit factors, unsupported shop platforms and inactive shop integrations
block the operation.

### Keeper identified by one linked supplier offer

`use_keeper_supplier_gtin=true` is a separate strict boolean opt-in for an
existing keeper with **no registered or manual barcode**. False and omission
retain the original request hashes and behavior. It does not copy, move or
delete any identifier and cannot repair an incorrectly registered barcode.
The existing direct-GTIN path and ordinary editor/supplier-link ownership
checks are unchanged.

The server requires exactly one supplier relation on the keeper, including any
inactive historical relations in that count. The relation must be active,
orderable and `pack_size=1`; its supplier and offer must be active and the offer
must not be discontinued. A keeper-owned scoped `supplier_sku` alias must name
that exact offer. Its stored supplier article, stored manufacturer article and
normalized catalog manufacturer article must be equal; the catalog shop SKU
must equal the keeper SKU. Supplier/catalog/keeper brands must agree. A missing,
contradictory or unparseable source, an import blocker or a mismatched catalog
observation timestamp blocks the proof.

There must be exactly one checksum-normalized GTIN across both source barcode
representations and all registered barcodes of the selected group. Its original
registered owner must be a selected retired card; every outside registered
identity owner, including an inactive card, remains a conflict. Two fresh reviewed native leaves provide
independent corroboration: a leaf originally mapped to the keeper must have the
exact supplier article in its own `code_supplier`, and a leaf originally mapped
to a selected retired card must provide that same verified GTIN. A parent SKU,
parent supplier code, title, guessed prefix or additional unbound sales target
cannot supply those two proofs. The same existing bounded GETs include the leaf
supplier-code projection only for this opt-in; no new remote request is added.

All reviewed native leaves must have nonempty complete agreeing axis sets.
Every available local or catalog variant axis must agree with that set. Raw
general catalog parameters are not inferred to be variant axes. Only within
this fully corroborated branch, the named apparel size spellings `XXXL` and
`3XL` compare as the same size. All other sizes and all non-size axes retain
their existing comparison. Raw source, local and native attributes remain in
the proof and remain unchanged in their original records. This rule does not
alter the shared `product_links.axes()` normalizer.

The public preview and completed/recovered response include
`supplier_gtin_proof` with a typed source identity, its exact relation and alias
IDs, activity/pack facts, observation time, full SHA256 hashes of supplier,
offer, relation and alias rows, raw source attributes/axes, registered barcode
IDs and owners, exact native mappings/IDs/codes/EANs and raw attributes/axes,
raw local axes, the named `axis_rule` and the resulting common `physical_axes`.
The operator supplies only the boolean opt-in; client-supplied exemption IDs,
GTIN proofs or ignored axes are not accepted.

The source snapshot is compared before and after native reads, including a
fresh local comparison before apply consumes any remote quota. The locked
comparison uses the existing identity/Product lock order and supplier input
`SHARE NOWAIT` fences. Selected source, relation and alias row `FOR SHARE` reads make concurrent
changes in the preview's repeatable-read snapshot fail explicitly. Apply
rechecks the same complete proof while the source and ownership fences remain
held through commit; an existing writer returns a known-unapplied busy result.
No native HTTP executes while these database fences are held. GTIN evidence is
not an availability freshness claim: its exact source observation is frozen and
must match the current database and fresh native identity, without inventing a
stock-feed age threshold.

The original identifier rows and all stock/history records stay on their
original IDs. Only the normal consolidation alias makes the retained GTIN
visible on the keeper. `typed-catalog-scope-v5` validates the complete new proof
against its frozen request, source, local owners and native lineage before
classifying a saved consolidation. Unknown or changed proof fields remain
blocking. Older prepared reviews require a fresh preview after this parser
change; completed UUID replays remain readable. No SQL migration or stock
authority change is required. Synthetic tests are not evidence that a live
group has been consolidated.

## API contract

All endpoints require operator access. Cookie writes retain the shared
same-origin protection. Responses have `Cache-Control: no-store`.

| Endpoint | Effect |
| --- | --- |
| `GET /api/product-consolidations/selection?product_ids=101&product_ids=102` | Reads complete local card and mapping context for 2–10 distinct IDs, without native requests or writes. |
| `POST /api/product-consolidations/preview` | Reads exact current native identities and stores a durable review. |
| `GET /api/product-consolidations/{id}` | Returns the original review and any completed result. |
| `POST /api/product-consolidations/{id}/apply` | Rechecks the frozen review and atomically records local ownership changes. |
| `POST /api/product-consolidations/{id}/discard` | Explicitly expires the exact saved preview under the same identity/review fences; returns completion if apply already won. |

Selection context is a read-only repeatable-read observation, not merge
eligibility or a durable preview. It includes all selected mappings, not only
the editor's active-shop projection; missing cards or an oversized selection
fail as a whole instead of returning partial scope. Preview and apply still
re-read and validate every mapping and dependency under their existing fences.

Discard accepts the exact `preview_hash` and `confirmed=true`. It verifies the
stored document hash, then serializes against apply with the identity advisory
lock and review-row lock. A completed operation stays completed; an expired one
replays its expired result; a prepared one becomes expired. Blocked and older
parser-version reviews can be discarded without weakening the checks required
to apply. This performs no native requests, product/stock writes or deletion,
and preserves the original proof and any completed result. A fresh preview
rechecks the actual current state. Merely reaching `expires_at` while a review
still reads `prepared` is not the same as this persisted fenced decision.

A preview contains one `keeper_product_id`, one to nine `retired_product_ids`,
the exact mode `identity_only_preserve_unconfirmed_history`, and two literal
boolean confirmations: `same_physical_retail_unit_confirmed=true` and
`legacy_initial_history_preserved=true`. It also includes `identity_evidence`,
up to 50 `mapping_actions`, and up to 20 `additional_sales`.

Each existing mapping has one explicit action:

| Action | Required evidence and result |
| --- | --- |
| `retain` | The exact current mapping already belongs to the keeper. Its native kind, IDs, code and parent remain unchanged. |
| `bind` | Name the exact live native leaf. Preserve the original mapping as an immutable retired row and create a new current mapping on the keeper. |
| `retire_absent` | Prove the old exact native claim absent from both active and archived partitions. Preserve the mapping without creating a replacement. |
| `retire_unverified_code_absent` | Explicitly retire a standalone historical claim whose normalized and preserved legacy IDs are all SQL NULL, after proving its exact code absent from both namespaces and archive partitions. The old native identity remains unverified. |

`additional_sales` names independently verified live leaves with no foreign
current owner. Every target includes `shop_code`, `code`, `parent_code`,
`is_variant`, `native_product_id`, an appropriate `native_variant_id`, and an
integer `sale_to_stock_factor` of 1. A standalone target uses its own code as
`parent_code` and omits `native_variant_id`. Codes and native identities must be
unique within each shop.

A true null-ID mapping can bind only its unchanged exact code, kind and parent,
and discovery must find exactly one matching live leaf. A pinned variant whose
parent ID is missing can obtain its parent from that same fresh exact variant.
Other changes of native identity require proof that the old exact target is
absent. A preserved positive legacy `external_id` can be used only as an old
standalone absence claim; it never certifies current ownership. Admin URLs,
titles and a normalized null ID are not absence evidence. A hidden target that
still exists fails `retire_absent`.

### Historical claims with no recorded native ID

`retire_unverified_code_absent` is a separate action with `target=null`. The
server reads the original mapping by `mapping_id`; the request cannot supply an
old ID or a replacement code. This action requires `is_variant=false`, a null
`parent_code`, null normalized product and variant IDs, and an actual SQL NULL
in the physical legacy `external_id` column. A missing database column, empty
string, invalid value or positive legacy ID blocks this action. The column is
verified through the PostgreSQL catalog before a direct SQL null check. There
is no schema repair or fallback from a missing JSON key.

For each shop, the original codes are read through four complete, bounded
[`GET /products/simple` scopes](https://docs.upgates.com/api-reference/produkty-seznamy):
`codes` and `variant_codes`, each with `archived_yn=false` and
`archived_yn=true`. `variants_yn=false` omits sibling payloads; no `active_yn`
filter is applied. The variant-code filter returns the containing product,
so any returned row blocks the action even when the result is a parent, set,
hidden item, differently cased code or unexpected record. All four results
must be complete and empty. Authentication failure, rate limiting, timeout,
incomplete pagination, connection change or exhausted shared request budget
cannot produce an absence proof. These four reads consume the existing maximum
of eight requests per shop and review phase, together with other identity reads.

The preview separates `plan.unverified_code_absence` from native-ID `absence`.
Its observation records the exact codes, four checked scopes, connection
fingerprint, request count and check time. Both preview and completed apply
state `old_native_identity_status="unverified"`,
`native_id_absence_proven=false`, and `exact_code_absence_proven=true` in that
observation. Apply repeats all four reads and stores its fresh observation in
`result.unverified_code_absence`, preserving the original preview separately.

Code absence does **not** establish that an unknown original native record was
deleted: that record could previously have been renamed. The action retires an
unverified local claim after an independent physical identity review. It does
not reconstruct an ID, assign a new native owner or certify full native catalog
coverage. The original code, owner, null IDs, shop observations and history remain
on the retired mapping. Existing dependency and stock guards still apply. A
foreign current mapping claiming the same shop code also blocks retirement,
including a differently cased claim. Local claim changes or a code reappearing
before apply expire the review without an ownership mutation. External absence
observations are point-in-time reads; the API does not offer an atomic catalog
snapshot across the subsequent local transaction.

Use `retire_absent` whenever a preserved exact old native ID is available; its
native-ID absence checks remain unchanged. Neither action deletes a shop item.

Synthetic example, with every mapping explicitly enumerated:

```json
{
  "request_id": "98d2ad5b-c4b5-4257-a221-c985b1b11bc8",
  "keeper_product_id": 101,
  "retired_product_ids": [102],
  "mode": "identity_only_preserve_unconfirmed_history",
  "same_physical_retail_unit_confirmed": true,
  "legacy_initial_history_preserved": true,
  "identity_evidence": {
    "review_note": "Both existing cards describe the same verified manufacturer article and complete retail unit.",
    "physical_unit": "One complete synthetic cookware set",
    "source_urls": ["https://manufacturer.example/products/synthetic-set"]
  },
  "mapping_actions": [
    {
      "mapping_id": 201,
      "action": "retain",
      "target": {
        "shop_code": "biketrek", "code": "SYN-SET", "parent_code": "SYN-SET",
        "is_variant": false, "native_product_id": 301, "sale_to_stock_factor": 1
      }
    },
    {
      "mapping_id": 202,
      "action": "bind",
      "target": {
        "shop_code": "biketrek", "code": "SYN-SET-ALIAS", "parent_code": "SYN-SET-ALIAS",
        "is_variant": false, "native_product_id": 302, "sale_to_stock_factor": 1
      }
    }
  ],
  "additional_sales": []
}
```

Inspect `eligible`, `dependencies.blockers`, the full action plan, exact native
identities and preserved-history hashes before applying. Confirmation sends only
`{"preview_hash":"<exact preview hash>","confirmed":true}`. It cannot change
the keeper, factor, native selection or evidence. Previews expire after 30
minutes. Repeating an identical completed request returns its saved result
without another native read or mutation. Reusing a UUID for a changed request is
rejected. A definitively failed apply expires the prepared review before
returning `known_unapplied=true`; a lost response is recovered by GET or the
identical apply request, not a new operation.

## Dependencies and concurrency

V1 admits only precisely recorded historical `INITIAL` movements from the
Upgates import, with matching source, creator and original SKU reference. It
preserves their full-precision records and all unconfirmed balances unchanged.
Any confirmed tracking, FIFO state/layer/receipt/cutover, reservation,
quarantine, nonlegacy movement, receiving or inventory-count dependency blocks
the group by default. A narrowly verified keeper receipt can use the explicit
option below. Existing order lines by product ID, sale mapping or former/current
sales code also block it. Supplier bindings and editor/SKU overrides can remain
on the keeper. A duplicate's editor row is preserved only when its entire stored
`data` document is exactly `{}`, its positive revision and timestamp are valid,
and the installed table has the complete known columns and types. This is the
normalized inheritance state retained by an editor reset. The full original row
hash remains in the dependency inventory, with a separate
`preserved_empty_editor_overrides` proof; its row, revision and audit are never
deleted, moved or changed. A projection of null common/variant/shop fields is
insufficient: manual availability/visibility, warehouse settings, publication receipts, unknown keys, null or
malformed documents and every nonempty value still block a duplicate. Existing
Product locks and the required retired-reference trigger fence concurrent
writers, and any row drift invalidates the preview. Other duplicate supplier,
editor or SKU dependencies still require a later supported design.
Completed dictionary/warehouse save receipts remain read-only history: a label
or warehouse code matching a product SKU does not create a pending product operation.

The dependency inventory reads the installed PostgreSQL catalog. Unknown
nonempty product references, missing required tables, missing or disabled
retired-ID guards, matching unsettled JSON operation documents and active
catalog campaigns block apply. The inspection includes preserved identifier
values, original/current sales codes, mapping IDs and native IDs. Catalog import
files are bounded and read with their durable result/event journals; an old
completed file snapshot cannot hide a later sending or uncertain event. The
review stores counts and hashes instead of copying order or invoice contents.

Fresh native HTTP reads finish before database row locks. Apply then obtains
the shared identity lock, review row, warehouse admission and selected Product
and mapping locks. Physical writers recheck retirement after their Product
lock. Once those row locks are held, short table `SHARE NOWAIT` locks freeze
foreign SKU/GTIN/native/supplier ownership through the final identity scan and
commit. Existing writers cause an immediate
`consolidation_identity_writer_busy` conflict instead of a new blocking lock
cycle. No HTTP request runs inside that database critical section. New writers
can wait briefly until the transaction completes; reads remain available.

Catalog publication also holds the shared identity lock for its final current
owner check and durable sending checkpoint. Its HTTP POST remains outside the
lock. A stale preparation cannot publish a former SKU as a new canonical card
after retirement.

### Explicit keeper invoice and paused receiving preservation

`preserve_keeper_invoice_receiving` is a strict boolean preview option, default
`false`. Omission and explicit `false` retain the original request hash and old
UUID replay behavior. `true` freezes an additional server-generated proof in
the preview. The client cannot specify exempt invoice IDs, receiving lines or
dependency tables. This option changes neither archive matching nor physical
receiving. It does not call reconcile, resume or finalize.

The server scans the complete receiving scope, including NULL-product lines,
raw supplier SKU/GTIN values, stored supplier-product references and referenced
saved drafts. Both the raw resolver used by finalization and the enriched
receiving projection must independently and unambiguously resolve each relevant
line to the keeper before and after the identity alias is created. The stored
line may already point to the keeper or remain NULL. Its session must remain
paused. A reference, candidate, pin or referenced draft identity on a retired
card blocks the group. Missing configuration, incomplete discovery, unresolved
source evidence and relevant warnings also block it. A directly linked import
draft on a related receiving session remains a hold even if it is settled or
its document is empty and contains no selected product token. This option does
not exempt import intentions. Discovery currently bounds
the installation to 1,000 sessions, 20,000 receiving lines and 2,000 selected
invoice claims; exceeding a bound returns a hold rather than a partial scan.

Only parsed purchase invoice claims already pinned to the keeper qualify. They
must have a verified source hash and independently consistent raw identity and
stored supplier source. An optional receiving header link must identify the
same supplier and invoice number in a paused session with a proven relevant
line. It is not treated as a line-to-line foreign key. Any retired invoice
claim remains blocked. The existing guards for orders, tracking, FIFO, reserved
stock, other financial references and active operation documents are unchanged.

The proof stores IDs, counts and full stored-row hashes for the complete relevant
invoice documents and receiving sessions, including all their lines, scan
records, source snapshots and referenced drafts. It does not expose invoice
contents in a preview. Apply compares the proof with the frozen preview, then
repeats both identity resolutions and all preservation hashes after alias
creation. Any difference rolls back the entire consolidation and expires that
review with its existing known-unapplied fence. Original quantities, prices,
costs, product pins, NULLs, session status and timestamps are preserved.

Input tables use `SHARE NOWAIT` after the existing identity/Product lock order.
This prevents a concurrent unbound line or source row appearing between the
final scan and commit. The proof does not acquire receiving row locks, because
receiving writers acquire their session before the shared identity lock.
An already active writer produces a busy conflict rather than a lock cycle.

Supplier configuration is read under a shared filesystem lease on the existing
prefix registry lock, held through proof and commit. The proof never calls the
ordinary loader, which can discover and write registry entries. Normal config
load/save/claim/rotate first try the exclusive lock without waiting. Contention
inside an asyncio event loop returns HTTP409 `supplier_configuration_busy`
before that config operation changes data; synchronous worker threads/processes
retain their serialized waiting behavior. The global response does not assert
that an entire enclosing batch was unapplied: existing per-item journals and
uncertain-write recovery still apply.

This extension requires no SQL migration. Isolated PostgreSQL tests exercise
two keeper invoice claims, a paused NULL-product line, unchanged full rows and
stock, raw/enriched disagreements, retired pins, a new unbound phantom, writer
contention, session/identity lock order and post-alias rollback. A separate
synthetic future receiving test verifies that an explicit later reconcile and
finalize still use the same keeper, quantity, cost and movement UUID. Those
tests do not authorize or perform a production receipt.

## Current reads and historical records

### Typed catalog dependency scope

The dependency inventory parses the known import-draft, AI-job, Atomer-job,
consolidation-review and catalog-journal writer schemas. Hub product IDs,
supplier product IDs, mapping IDs and shop-qualified native product/variant
IDs have separate namespaces. Dictionary keys in an Atomer selection and
dictionary values in a saved Hub-owner map are inspected as identities.
Unknown fields, missing lineage, unsupported barcode shapes and incomplete observations
produce an explicit hold, including unsupported documents otherwise unrelated
to the selected group. Unknown JSON tables keep the conservative existing
reference guard.

A known shop selector's display name and a create-only family container can be
reported as context after all executable leaves, aliases, GTINs and pinned
owners are inspected. An existing-parent content update remains a dependency
of every affected leaf in that shop. A historical other-shop container in an
Atomer receipt can be context only when its exact current code, native leaf,
mapping and Hub owner are independently consistent. Pending Atomer selections
remain blockers; pausing a campaign does not withdraw its jobs.

Atomer's persisted `family_name` is a display label. Its source code, Hub owner,
GTINs and native anchors remain identity inputs. Completing an automatic review
advances the current review revision while retaining the job's frozen guards.
A well-formed revision difference is inspected as the union of the saved
selection and every member of the exact current family, with both saved and
current effective shop scopes. Previously blocked or excluded members are
included in that union. No campaign or job status makes the job harmless.
Every saved/current guard is validated before comparison; a missing or added
family member, unknown field or malformed scope retains an explicit hold.

The original Atomer progress `ean`, `target_ean`, saved card receipt `ean` and
barcode-correction `before` are audited raw identities. They may contain a
legacy value that the migration worker still refuses to publish. The scope
parser retains the complete scalar and compares its exact raw value and each
token against registered aliases/SKUs. It uses the existing identifier
splitter for slash, comma, semicolon and whitespace compounds and checks every
checksum-valid GTIN member. Alphanumeric legacy tokens remain literal; an
embedded numeric substring, invalid checksum, zero sentinel or trailing letter
never becomes a verified GTIN. An exact repeated source SKU also retains its
documented placeholder meaning. Unsupported separators, non-string values and
unbounded compounds remain holds. This does not change barcode registration,
the worker's rejection, or strict barcode validation in other document types.

The closed raw-token grammar also recognizes the source/report writer's
historical 13-digit value with one leading ASCII apostrophe or one trailing
period, a numeric `6.3.2` article, bounded manufacturer articles
(`AAA-1234-567`, `AA0-1234`, `AA-1234BB-123xs`), and alphabetic words including
Unicode letters. These are literal unverified tokens, not alternative GTIN
spellings. Neither punctuation nor letters are removed; `.0`, arbitrary
numeric punctuation compounds and embedded numeric substrings remain
unsupported. Words split by the existing whitespace rule are each compared
against registered raw aliases/SKUs too: a word such as `13` can conservatively
match that exact registered code, but is never padded or extracted as a GTIN.
Each checksum-valid member of a supported compound is still inspected in the
barcode namespace. Synthetic tests use the real XML/report writer, retain its
publication rejection, and exercise exact raw ownership, hostile separators,
apply/replay and literal-only drift without rewriting the original records.

`apply_availability_reviews` can persist exactly
`availability_review={atomer: string, xtrek: string|null}` on a variant report.
The parser requires the recorded `review` state, `availability_differs` reason,
unchanged source/target code, complete positive native variant IDs, and
different case-insensitive labels. The labels are context, including a missing
observed label; the ordinary Hub, barcode, native leaf and possible parent-write
scope is still checked. Extra keys, nested values, a different lifecycle or
missing native identity remain unknown. This does not resolve the availability
conflict, change stock or restart a worker. The complete field stays in the
frozen row hash, so a later label change invalidates the old preview. No new
database query, scan budget or writer exception is introduced.

Saved native card receipts may include exactly `shop_url` and
`shop_admin_url`, each a nullable URL sanitized by the existing link-source
writer. They are navigation context; every code, native ID, mapping and Hub
owner is still checked. An extra field or malformed navigation value remains
unknown. The immutable report can also explicitly record `state=review` with
`kind_differs`: an Atomer source variant and an observed shop standalone (or
the reverse) are two distinct, known shapes. The parser checks the source
family/parent and the native code/product/variant/parent independently, retains
the actual shop leaf and all possible native parent effects, and leaves the
migration conflict unresolved. A missing conflict record, inconsistent family
or incomplete native leaf cannot use this interpretation.

Possible xTrek parent effects include the current native family, frozen card
receipts and their exact mapping-owner lineage, the old document, and native
IDs in acknowledgements and content results. A later content phase is included
even before a job reaches that phase. Unproved nested `previous_*` receipts or
source-card history, pending content intents and extension plans remain holds;
they are not discarded when current reviews differ. The complete raw and
linked rows still participate in preview hashes and apply's input fences.
The latest progress-run header is included too: its ID and source/admin hashes
must agree with the campaign's checked run, matching the executor's next read.
A newer run or a concurrent header writer blocks the existing preview.
This changes only read-only dependency classification, with no SQL migration
or activation of an Atomer job. Synthetic tests exercise the real review
completion transition, affected owners, changed parents, malformed guards and
preview-to-apply drift while preserving the stock ledger. Additional tests use
the real source/report writer for invalid source values and kind conflicts;
PostgreSQL preview/apply/replay tests retain the exact original Atomer rows,
registered identifiers and stock, and recheck raw-identity/navigation drift.

Staged AI requires the actual stored draft ID, reciprocal row/job links, exact
source selection and the original AI baseline. The complete current draft is
checked because one finished family can advance save/publication for every
row. The authoritative per-shop publications are followed; an aggregate display
preview ID is not mistaken for a missing importer file. Supplier catalog IDs
are resolved through their current source rows and normal identity policy.
Unsaved manufacturer proofs use the same read-only SKU policy as draft save.

Known database documents are read without the old string-only prefilter. Every
complete original row is hashed, including documents classified as disjoint.
The v2 inventory uses deterministic primary-key pages, with identical database
collation in ordering and keyset continuation. It has no global 1,000-job or
20,000-family-leaf cutoff. Each operation loads its complete exact linked
family, draft, supplier/feed source and saved mapping claims. Full-row and
logical-link manifests use length-framed records independent of page size.
Repeated linked rows remain represented for every operation that uses them.

Bounds are 16,000,000 serialized bytes per raw row, 64,000,000 retained input
and reuse bytes, and 256,000,000 charged database body bytes per scan.
These are decimal bytes, not resident-memory guarantees. A linked selection
for a single indivisible operation remains limited to 20,000 rows, and distinct
identity queries to 20,000. Charged work includes repeated source/draft reads;
an immutable cache hit is reported as reused input instead of a new database
body read. An admitted row can be charged before a cancelled fetch finishes. Overflow
produces an explicit incomplete hold, never a successful prefix of the scope.
Samples share a 1,000,000-byte allowance, normally retain 25 rows per table and
prioritize bounded examples of later unknown/reference reasons. Full counts,
reason histograms and manifests cover every inspected operation. Matched/context
paths are separately limited to 100 per record; truncation changes output only.

Within one inspection, repeated complete importer identity queries reuse their
serialized resolver results. The key includes the full path-independent query
(including supplier, GTINs, expected owner and SKU-policy inputs) and the exact
supplier namespace. This reuse lives only inside the current repeatable-read
snapshot or apply's held input fences. Every proof still records its own paths,
owner references and full resolution hash. A later inspection, including apply
after preview, resolves fresh.
The optimization keeps at most 4,000,000 serialized bytes **within** the existing
64,000,000-byte retained allowance. Deterministic eviction makes room for each
complete raw operation; cache pressure causes another read, never a new
eligibility exception or limit increase. Work metadata reports the bounded
reuse footprint and hit/miss counts separately from logical link coverage.

Complete linked selections also reuse immutable serialized inputs within that
same inspection. Their key includes the exact table, selection predicate,
all parameters and any fixed header profile. A hit decodes a fresh copy in the original dictionary order;
the parser runs again and every operation still contributes its complete row
hashes and logical edges. Selection statistics and the per-operation row,
largest-row and retained-payload guards are checked on every use. The original
count, bytes and largest row are kept only alongside a fully read, verified
selection and compared with its decoded rows; a hit needs no repeated SQL
serialization for those same statistics in the stable snapshot. Proven empty
selections are included. No partial page, standalone statistics, classification
or truncated projection is reused.

On a linked-selection cache miss, complete selection statistics and the first
bounded primary-key page can share one SQL round trip. The statistics still
cover every matched row; bodies are gated by the whole-selection row/payload
limits and the original per-page row/work/byte rules. Before the query, the
reader reserves sufficient payload headroom for the largest possible decoded
prefix. If that speculative reservation would evict cached evidence, it uses
the original statistics-only query and exact-size reservation instead, so a
small or empty miss cannot cause extra charged re-reads. Observed payload
accounting records the actual decoded prefix, not unused reservation space.
Continuation starts only after the last accepted row; a gated tail is read
again under the usual cursor and full count/byte checks. Synthetic PostgreSQL
comparisons require identical complete classifications and manifests, including
late references and tight payload/work boundaries. No scan limit is raised.

Only the shared Atomer campaign and current source-run headers use fixed,
versioned interpreter profiles. The campaign profile retains `id`, `state`,
`checked_run_id`, `source_sha`, `admin_sha` and the **entire raw `selection`**,
including every barcode correction. The source-run profile retains `id`,
`source_sha256` and `admin_export_sha256`. Each initial database read still
hashes and accounts for the complete original row, including omitted display
and operational metadata. Every later logical edge retains that original
key, byte count and hash. A change outside the projected fields therefore
still changes the complete proof and invalidates a stale apply. Profiles are
bound to exact roles/tables, have separate cache keys, and reject missing
fields. All family, job, review, mapping, source and publication documents
remain complete. This reduces repeated decoding without changing semantic
classification, scope, row/work/time limits or mutation isolation.

Linked-input reuse has a 16,000,000-byte sublimit inside the same 64,000,000-byte
allowance, shared with the full current operation and the identity cache.
Deterministic eviction happens before decoding; lack of cache headroom falls
back to a fresh bounded read. Every actual repeated body read is still charged
against 256,000,000 bytes. `work.linked_input_reuse`, `reused_linked_rows` and
`reused_linked_bytes` distinguish avoided reads from the unchanged complete
`linked_manifest` coverage. Cache accounting is included in dependency equality,
so a review prepared before this change needs a fresh preview. No identity,
stock, history, lifecycle or unknown-shape guard is relaxed, and no SQL migration
or operator configuration is required.

Catalog journals use the pure merged base/result/event loader. No recovery
reader, AI public serializer or network request runs during dependency proof.
Base files and sidecars are hashed before and after parsing and database owner
resolution; directory membership is compared too. There are at most 1,000
base journals per shop, 16 MB per file and 64 MB in total. An `invalid` item is
not treated as settled. Complete disjoint create intent may be classified as
context, while matching uncertain/missing/malformed intent remains blocked.
File bytes are separately reported for each of the two observations; they are
not charged as database work. The per-pass byte limit is unchanged. These
numbers describe serialized file sets, not physical I/O or memory consumption.

The catalog variant writer's singular `image` is recognized only as an exact
`{"url": "nonempty string"}` object on a variant. Unknown image keys, nested URL
objects and the same unrecognized field on a parent remain blocked. Image
content does not replace code, GTIN or native-leaf checks; the entire payload
remains part of the unchanged journal hash.

`catalog_import.build_item` can also retain its default literal `{}` payload
when a source blocker or construction error makes an item `invalid` before
dispatch. That exact shape is known only with nonempty textual errors and no
product-send intent (the marker is absent or exactly `false`). The item code,
source grouping and variant count must agree with its complete frozen source
selection. A saved result must preserve the same invalid, unsent item and its
errors. Ready, failed, uncertain or sent items, partial payloads without a code,
unknown fields and inconsistent lineage remain holds. All source identity
queries, current draft owners and complete journal hashes are retained; the
item remains unsettled and a matching source still blocks consolidation.
Tests construct this shape through the real builder and queue/executor, verify
that no product is sent, and exercise disjoint apply and file drift. This does
not change import validation, recovery or publication, and does not by itself
verify the shape of a particular historical production journal.

A staged journal retains both its complete frozen source/payload scope and the
complete linked current draft. The draft UUID, supplier, selected source IDs and
feed namespaces must agree, and every selected current Hub owner must be
present. A nonempty frozen `saved_product_ids` map must cover exactly all journal
sources; its original Hub claims remain in the proof even if the current owners
differ. Legacy missing/empty maps use the same current-draft owner lookup as
`catalog_import.register_created`. Current codes, GTINs, expected owners, AI
baselines, other draft rows and publication references are still inspected.

A changed staging content hash on an unsettled journal records this combined
scope; it never proves completion or erases an uncertain/invalid item. The
publication writer's `assert_snapshot` and `register_created` guards are
unchanged. Matching either
the frozen or current scope still blocks consolidation, while a complete
disjoint journal can be preserved without running recovery. Missing owners or
sources, unknown fields and incomplete lineage remain holds. Full journal and
linked-draft hashes still reject changes between preview and apply. These are
read-only proof changes, with no migration, remote write or limit increase.
Already settled items retain all owner checks without recomputing the extra
current-content digest; full row and file hashes still cover their evidence.

Preview starts one repeatable-read database snapshot before the first
post-native advisory-lock statement. A serialization race rolls back and
returns a sanitized known-unapplied conflict without repeating native reads.
Only the exact consolidation UUID primary-key collision can replay an already
committed review after rollback and a fresh request-hash check. Apply remains
read committed under its existing complete input fences. A prepared v1 inventory
requires a new v2 review; already completed reviews retain idempotent replay.

The typed scanner has a 120-second deadline, including awaited database reads.
Expiry cancels the in-flight await and explicitly rolls back. Preview returns
`consolidation_dependency_inventory_timeout` with known-unapplied status and
does not save a partial prepared review; apply uses its existing expiry fence.
The diagnostic GET may return captured plain metadata and incomplete progress
after rollback, with no further database or expired ORM reads. The deadline
covers this scanner, not preceding native discovery or unrelated endpoint work.

Apply repeats the full proof under the identity lock and `SHARE NOWAIT` table
fences for the known document/source inputs, then compares it with the preview.
This fences concurrent inserts as well as updates. It does not wait for a
writer that already holds a draft/job row before requesting the identity lock.
A busy writer or changed document expires the apply through the existing
rollback/result protocol. Filesystem checks remain bounded observations;
no filesystem lock is held through the database commit. A new unsent journal
can appear after the last observation. Publication executors still verify the
current canonical SKU and identity before their durable sending intent; an old
retired-SKU plan is not authorized by a stale file. A genuinely new keeper plan
is evaluated by the current executor guards.

The dependency-diagnostics GET includes bounded `typed_scope` classifications
and keeps the legacy matched-word explanation separate. It exposes identity
paths, counts and hashes, not document bodies, prompts or financial contents.
Top-level `complete` describes the legacy explanation;
`typed_scope.projection_complete` separately describes the typed projection.
`typed_scope.inventory_complete` states whether the full typed inventory was
covered. Error-code histograms are deterministic per table and classification;
recognized AI lifecycle labels never substitute for executable-scope proof.
Only the reviewed product-AI, strict rules-only proposal and Atomer document
shapes are understood. A [validated rule proposal](product-consolidation-rules-scope.md)
can save only an unpublished rule version. Other AI kinds or additional Atomer
receipt fields stay on hold until their actual writer contract is reviewed;
this parser is not a generic exemption for them.
This change performs no catalog, stock, invoice, receiving or publisher writes
and needs no new migration.

The diagnostics GET also returns a metadata-only `scope_inventory` before the
bounded loader runs. For every known table it reports the exact selected row
count, total full-row JSON bytes, largest row and each exceeded scanner limit.
The Atomer current-family join has the same separate totals. Fixed lifecycle
buckets distinguish SQL NULL, JSON null, known states and an `other` bucket;
unknown text, prompts and full documents are not returned. The census uses the
same read-only repeatable-read snapshot as the rest of the diagnostics. Its
`complete` flag means the metadata queries completed, and does not make a
blocked review eligible. Base-table bytes are a work lower bound. The separate
family join total repeats family-work per leaf and omits campaign, mapping,
source and draft closures, so it is reference metadata rather than the new
scanner's exact charged work. Current scan limits and actual work are reported
separately; paging changes no identity, lifecycle or financial eligibility rule.

`product_canonical_aliases` is an audited, immutable one-hop map from a retired
ID to its keeper. Current SKU, scoped supplier-code and barcode ownership use
that map before checking for multiple owners. Unrelated inactive products are
still included in conflict detection. An explicit retired `expected_product_id`
is rejected rather than silently rewritten.

Current product lists exclude retired cards. Searching a preserved old SKU or
identifier returns the keeper. Exact historical editor detail remains readable
on the original ID and includes `retired` and `canonical_product_id`. The
original identifiers remain on the retired card; current scanners and
suggestions project their ownership onto the keeper. Supplier relationships
remain on the keeper; V1 blocks supplier aliases on a duplicate. Original product
SKUs stay reserved. The keeper's SKU, physical unit and identity edits require a
separate review after consolidation.

Current ORM mapping queries automatically exclude rows with `retired_at` set.
An explicit historical query can opt in with
`execution_options(include_retired_shop_mappings=True)`. Raw SQL current readers
use the same `retired_at IS NULL` condition. Retired mapping rows cannot be
updated, deleted, revived or used as new current owners. Direct and bulk writes
against retired product IDs are also rejected by database guards after Product
locking, including stale ORM instances. Ledger, FIFO and invoice/history readers
keep original IDs and never aggregate old quantities through canonical aliases.

## Deployment and recovery

Migration `047_product_consolidation.sql` is additive and explicitly packaged
and run after `046` by `python -m inventory_hub.migrate`. The runner now includes
36 upgrade modules. Installing the migration creates the review/alias tables,
mapping retirement fields, current-owner indexes and guards; it does not
consolidate any card or activate stock operations. Required feature tables must
exist before apply. A new product-referencing table added later without a
retired-ID guard causes review to fail closed until its integration is reviewed.

Before first production use, retain a restorable backup, verify the complete
plan and dependencies, and apply one reviewed group. Verify the durable result,
exact current leaf ownership, original stock/history hashes and unchanged
publisher settings before continuing. Busy or unsupported groups remain
unapplied and need a new review after the specific blocker is resolved.

After a completed operation, keep the migration, retired rows, aliases and
immutable review. Do not deploy an older application that treats retired
mappings as current or bypasses the retired-ID guards. There is no generic undo,
quantity transfer or alias-chain workflow in V1; use a reviewed forward fix.
Code tests and a successful migration are not evidence that a production group
has been reviewed or applied.
