# V1 plan and status

Source of truth for scope: `SHIPMODE_CLAUDE_BLUEPRINT.md` (vision) and this file (what V1 builds now).
Process: `FACTORY_WORKFLOW.md`. Business rules awaiting approval: Carlos's decision sheet.

## V1 goal

A read-only, signed-in workspace where ShipMode can see, per client and SKU, a **calculated** balance
(approved count + approved receipts − EOD usage ± approved adjustments) next to what each client Sheet
shows, until the two match every day for two weeks (shadow mode).

## Built in this change

| Blueprint area | What exists | Where |
|---|---|---|
| Rule isolation (s.7–8) | One rule package per client; unknown clients get no rules; SKUs never shared (tested) | `client_rules.py` |
| Muravai rules (s.8) | Approved Muravai EOD rules, golden test = verified Sep 1 EOD (681 units) | `muravai_rules.py`, `docs/clients/muravai/RULES.md` |
| Daily fulfillment (s.20–21) | ShipSidekick export → per-date usage with void, duplicate, loose-shipment, origin, org audits | `eod.py` |
| Ledger + counts (s.5, 6, 16) | Deterministic balance; count timing before/after processing; negatives kept; no count → INCOMPLETE | `ledger.py` |
| Report states (s.36) | VERIFIED only when rules approved, count approved, audits clean, balance ≥ 0 | `ledger.py` |
| Sources (s.44, 48) | Reads only 9 required export columns (no customer names/addresses) and approved rows; Sheets stay read-only | `ledger_sources.py` |
| Shadow validation (s.81) | Calculated panel under the Sheet values on the Inventory tab | `templates/workspace.html`, `static/workspace.js` |
| Shopify SKU mapping (#12) | Read-only store catalog vs. each client's rules; write-scope tokens refused; queries allowlisted | `shopify_source.py`, `sku_check.py`, `docs/SHOPIFY_SETUP.md` |
| ShipSidekick API stock (#16) | Per-store GET-only reader; SSK available/committed vs. Sheet Remaining per SKU | `ssk_source.py`, `ssk_check.py` |
| Safety (Factory s.8) | Endpoint off unless `INVENTORY_LEDGER_ENABLED=true`; sign-in required; reports `writes: disabled` | `app.py` |

## Settings (Render environment, never Git)

- `INVENTORY_LEDGER_ENABLED=true` — turns on the calculated panel (also needs the Sheets settings).
- `SHOPIFY_ENABLED=true` + `SHOPIFY_STORES_JSON` — read-only Shopify connection (see `docs/SHOPIFY_SETUP.md`).
- `SSK_API_ENABLED=true` + `SSK_API_KEY_ALL` (one main key for every store) — read-only ShipSidekick stock (see README).
- `INVENTORY_BASELINES_JSON` — approved counts for clients without a Manual Counts tab:
  `{"fascial-labs": {"FAS001": {"quantity": 10990, "date": "2026-09-03", "timing": "after_processing", "approved_by": "Carlos"}}}`

- `INVENTORY_ESTIMATES_ENABLED` (default `false`) + estimate entries in `INVENTORY_BASELINES_JSON` (issue #86 slice E): a labelled starting balance for a SKU with no approved count. Synthetic example:
  `{"client-x": {"SKU-A": {"basis": "ESTIMATE", "quantity": 1000, "cutoff_day": "2027-01-04", "timing": "before_processing", "aligned": "opening", "aligned_checked_by": "Name", "source": "system snapshot + warehouse receipts", "set_by": "Name", "included_receipts": ["Receipts:RC-11"], "receipts_reviewed_by": "Name"}}}`
  - Only an opening (`before_processing`) or closing (`after_processing`) snapshot is accepted; a mid-day snapshot is rejected.
  - The number is withheld (INCOMPLETE) when any receipt or adjustment for the SKU has no Record ID, is on or before the snapshot without being listed in `included_receipts`, shares a Record ID with a different row, or when a day from the snapshot through yesterday has no Daily Sales rows and no entry in `INVENTORY_ZERO_DAYS_JSON` (`{"client-x": {"2027-01-09": "Name"}}`).
  - The result is labelled with the date it is calculated through (never today) and is never VERIFIED.
  - An approved count for the SKU always replaces the estimate; the calculation restarts from the approved count's cutoff.
  - Rollback: set `INVENTORY_ESTIMATES_ENABLED=false` or remove the entry; nothing is stored, so the next request returns "No approved count" again.
  - Real values live only in private Render settings, never in Git.

- `INVENTORY_SALES_SOURCE_JSON` (default: every client uses its Sheet) — issue #100, daily usage read-only from ShipSidekick instead of a pasted Daily Sales tab: `{"client-x": "ssk"}`. Needs `SSK_API_ENABLED=true` and the client's key.
  - Only `GET /shipments` is sent, one date window at a time (`dateRange[from]=W`, `dateRange[to]=W+1`). An Eastern day counts as covered only when its window and the next were read in full, so the result holds whether ShipSidekick reads those dates in UTC or in the store's own time zone. A cut-off, refused or unfiltered window fails the whole read, and the client shows a named source problem with no number.
  - The read starts at the earliest approved count (or estimate, when enabled) and never goes further back than `SSK_SALES_MAX_DAYS` (default 90). Without a count, it starts 30 days back. Covered days with no shipments count as zero activity proven by ShipSidekick.
  - Pack SKUs (for example `…X3`) convert only through the client's rule package. A pack SKU with no rule is an unknown item, so the day is REVIEW and its usage is never guessed. Pack rules are a Carlos change.
  - The origin address is not read (no verified field name), so origin splits are not checked on this path.
  - `GET /api/inventory/sales-parity?client_id=` compares ShipSidekick usage with the Sheet's Daily Sales per day and SKU, read-only. Use it before switching a client.
  - Rollback: remove the client from `INVENTORY_SALES_SOURCE_JSON`.

## Client status

| Client | Rules | Approved count | Blocking |
|---|---|---|---|
| Muravai | APPROVED | Manual Counts tab | Initial Stock tab disagrees with approved counts (decision sheet 4b) |
| Fascial Labs | PROPOSED (FASCSUPP-1 → FAS001) | none | Three conflicting starting numbers; receipt damage unknown |
| PuraVita | PROPOSED (CAP-MAGNESIUM-360 → PVT001) | none | Count and rule approval |
| NeuroSmile | PROPOSED (NEURO-120 → NEU001, MAG-SPRAY-360 → NEU002 from Sep 2026 exports; Pill Carrier held) | none | Needs ShipMode approval of both codes |
| ClarityMD, Onset | none | none | Sheets not supplied |

## Next, in order (each its own Issue)

1. Staging service + verify all four Sheets load with the service account (real-data check of the Sep 1 Muravai EOD).
2. Google sign-in replacing the shared password.
3. Carlos approves decision sheet → enter counts in `INVENTORY_BASELINES_JSON`, mark rule packages APPROVED.
4. PostgreSQL event ledger (append-only events, idempotency keys, approvals, audit log) replacing Sheet-held approvals.
5. Receiving and physical-count entry screens (internal writes only; external writes stay off).
6. Forecast / coverage per client profile.
