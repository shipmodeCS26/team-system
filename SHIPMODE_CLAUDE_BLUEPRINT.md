# ShipMode Operations Platform: master blueprint v2

**Status: planning document, not approved production rules.** Version 2, 2026-12-20, from Issue #67.
It replaces the v1 build brief. The v1 content that is still valid is kept below and tagged.
Nothing here approves a business rule, a production write, a deployment or a paid service.
This repo is public: no IDs, credentials, client exports, customer data or private messages belong here.

## 0. How to read this document

### 0.1 Status tags

Every section, step and rule carries exactly one tag.

| Tag | Meaning |
|---|---|
| `[CURRENT]` | Exists on `main` today (code or process), checked on 2026-12-20 |
| `[APPROVED]` | A business rule with recorded approval (Carlos's decision sheet or an approved client rule file) |
| `[PROPOSED]` | Design direction. Needs its own scoped Issue, plan approval and review before any build |
| `[OPEN]` | An unresolved decision. Code keeps it unset ("not set", UNKNOWN or REVIEW), never a guessed value |

### 0.2 Authority map: who owns what

The blueprint links to these owners. It never copies their rules.

| Subject | Owner (the one place it is defined) | Status |
|---|---|---|
| Build, review and release process | `FACTORY_WORKFLOW.md` | `[CURRENT]` |
| How Claude plans, proves and ships a change | `.claude/skills/shipmode-builder/SKILL.md` | `[CURRENT]` |
| What V1 builds now, client rule status | `docs/V1_PLAN.md` | `[CURRENT]` |
| Brand, logo, colours, fonts | `BRAND.md`, `static/workspace.css` | `[CURRENT]` |
| Muravai inventory and EOD rules | `docs/clients/muravai/RULES.md`, `muravai_rules.py` | `[OPEN]` Listed as APPROVED in `docs/V1_PLAN.md`, but no public approver, date or version record exists (C10, D7) |
| Other client rule packages | `client_rules.py` (each package states APPROVED or PROPOSED) | per package |
| Balance and report states | `ledger.py` | `[CURRENT]` |
| Business decisions | Carlos's decision sheet (private) | `[CURRENT]` |
| Source register | `[OPEN]`: v1 cited `docs/SOURCE-REGISTER.md`, which is not in this repo (decision D2) | `[OPEN]` |
| Ops reply rules, lessons, commitments | private ops memory, outside this repo | `[CURRENT]` |
| Code and build mistakes | `docs/ERROR_LOG.md` | `[CURRENT]` |
| Reference only, never authority | `docs/reference/BUILD_RULES_PACK.md` | `[CURRENT]` |

## 1. Mission `[PROPOSED]`

Make the ShipMode platform the shared, evidence-based daily workspace for onboarding, fulfillment,
receiving, inventory, exceptions, forecasting, client reporting, follow-up and continuous improvement
across all clients. It must answer, per client: what is physically sellable on hand, what went out,
what is incoming, how fast stock is used, how much cover remains, what needs replenishment, and which
exceptions need a person. AI triages, investigates and drafts. Deterministic code, approvals and audit
trails govern balances and client reports. No AI output changes a balance or reaches a client
without Gly's review.

## 2. Current reality (checked 2026-12-20) `[CURRENT]`

- **Repo:** `shipmodeCS26/team-system` (public). `staging` receives reviewed PRs. `main` is live.
- **Live site:** `https://team-system.onrender.com/` (Render, deploys `main`). The live state of each feature is
  verified only by opening it. Merged is not the same as live.
- **App:** Flask (`app.py`) with No Movement (demo mode unless live prerequisites are enabled), Inventory
  (read-only Sheet `Dashboard` values plus incoming shipments), a daily update draft, a warehouse
  clarifications page, and a calculated shadow panel behind `INVENTORY_LEDGER_ENABLED`. Invoices is a placeholder.
- **Sources read today:** client Google Sheets (read-only service account), ShipSidekick (GET only, `ssk_source.py`),
  Shopify (read-only, `shopify_source.py`). Settings names are in `README.md` and `docs/V1_PLAN.md`.
- **Stack:** keep Flask on Render for the near-term workspace. A stack or data-model migration needs its own
  architecture decision (v1 s.1).
- **Tests:** `python -B -m unittest discover -p 'test_*.py'`. On `main` @ 8709eae: 386 run, 3 failing
  (`test_knowledgebase.py`: 2 errors, 1 failure). This is build-sequence item 0.
- **Client rules:** Muravai is listed as APPROVED in `docs/V1_PLAN.md` (approval record not public, see C10).
  **Live code mismatch:** `muravai_rules.py:140` hard-codes `status = "APPROVED"` and `ledger.py:99` lets a Muravai
  balance reach VERIFIED on that status. The code still trusts an approval this blueprint cannot verify. This is
  not a hold: it stays live until build-sequence item 0 reconciles it. Fascial Labs, PuraVita and NeuroSmile PROPOSED. ClarityMD and Onset have none
  (`docs/V1_PLAN.md`, client status table).
- **Daily ops today** run as scheduled Claude tasks in a separate chat (drafts, sheet syncs, catch net,
  follow-ups, watches, EOD drafts, forecast). They are outside this repo and are not yet watched by the app.
- **Plans not on `main`:** `docs/OPS_PROCESS_FLOWS.md` (Issue #63, branch `issue-63-ops-process-flows`) and
  `docs/OPS_ACCURACY_PLAN.md` (Issue #33, draft PR #32). This blueprint links to their Issues and does not copy them.

## 3. Clients and isolation

- `[CURRENT]` Six client views: ClarityMD, Fascial. Labs, Muravai, Neurosmile, PuraVita, Onset. The internal key
  `nuerosmile` is misspelled. Keep it until a migration plan exists.
- `[OPEN]` Canonical name: "Fascial. Labs" (workbook and app) or "Facial Labs" (v1 pilot text). Confirm before
  contracts, rules or client reports (decision D6).
- `[CURRENT]` One rule package per client. Unknown clients get no rules. SKUs are never shared (`client_rules.py`, tested).
- `[PROPOSED]` Every record, integration, rule, query, permission and report is client-scoped. Resolve the client
  before loading any rule. Backend authorization rejects and tests cross-client reads, writes, imports and rule runs.

## 4. Target architecture `[PROPOSED]`

```
Upstream sources (ShipSidekick, stores, carrier data, warehouse records, Sheets during transition,
Slack, WhatsApp only after decision D1)
  -> source envelope (provenance + checksum)
  -> client and object resolution
  -> validated proposals + exception queue
  -> authorized approval
  -> deterministic event ledger + client-scoped projections
  -> independent reconciliation
  -> forecast runs
  -> frozen report package
  -> Gly-reviewed communication
  -> delivery receipt + follow-up
  -> incident and regression-test loop
```

**Source envelope fields:** client, source system, source record ID, source event time and timezone,
ingestion time, actor or sender where known, original reference, payload checksum, parser version,
trust level, redaction policy.

**Rules of the pipeline:**
- Import is idempotent. The same source record imported twice changes nothing. Corrections append new evidence.
- An unknown client, SKU, quantity, carton size, status or effective date stays UNKNOWN and goes to review.
- Message text is a claim, not a physical receipt and not inventory authority.
- Approval freezes exactly what was approved (numbers, rule versions, source snapshot). See `FACTORY_WORKFLOW.md` s.8.
- Balances come from accepted immutable events. Corrections use compensating events. History is never deleted.

## 5. Operating map

Each step lists the same fields. **Owner roles:** Ops lead (Gly), Business approver (Carlos),
Warehouse lead, Ops assistant (AI, drafts only), App (deterministic code), Reviewer (Codex).

### S1. Contract and service scope `[OPEN]`
- **Trigger:** new client signed, or a contract change.
- **Inputs / source of truth:** signed agreement; Business approver's decision record.
- **Owner role:** Ops lead, with the Business approver.
- **Output:** client record listing warehouses, channels, products, services, report cadence, owners, recipients, approvals, escalations.
- **Evidence:** link to the approved agreement or decision entry.
- **Validation:** every field present or marked "not set".
- **Failure route:** missing field becomes an onboarding blocker in the exception queue.
- **Client-visible effect:** none until onboarding completes.
- **Issues:** none yet. New scoped Issue needed.

### S2. Tenant onboarding `[PROPOSED]`
- **Trigger:** S1 complete.
- **Inputs / source of truth:** S1 client record.
- **Owner role:** Ops lead.
- **Output:** isolated client identity, roles, integration and channel mappings, retention settings.
- **Evidence:** audit record of creation and the approver.
- **Validation:** cross-client access tests pass for the new client.
- **Failure route:** isolation test failure blocks the client from going live.
- **Client-visible effect:** none.
- **Issues:** #27 (Phase 1 master product list, Google sign-in).

### S3. SKU onboarding `[PROPOSED]`
- **Trigger:** S2 complete, or a new product.
- **Inputs / source of truth:** client catalog, ShipSidekick codes, store SKUs, warehouse names; Business approver.
- **Owner role:** Business approver approves. Ops lead prepares.
- **Output:** approved SKU aliases, units, bundles, components, pack sizes, locations, channel ownership. No inherited defaults.
- **Evidence:** approved rule package version in `client_rules.py` and `docs/clients/<client>/RULES.md`.
- **Validation:** rule package tests on real (sanitized) shipment rows and the full catalog.
- **Failure route:** unmapped product becomes `UNKNOWN_SKU` and is never guessed.
- **Client-visible effect:** none directly. Reports for unmapped SKUs are held.
- **Issues:** #33 (plan B rule packages), #27, #11 and #26 (alias tables).

### S4. Source setup `[PROPOSED]`
- **Trigger:** S2 complete, or a new integration.
- **Inputs / source of truth:** source contract (fields, freshness, limits), least-privilege credential in private settings.
- **Owner role:** Ops lead.
- **Output:** a configured read-only connection with a durable cursor, freshness threshold, error handling and backfill procedure.
- **Evidence:** a successful read with its as-of time. A failing read shows its error code (see `README.md` error codes).
- **Validation:** missing or broken source fails closed for that client only.
- **Failure route:** source marked FAILED or STALE. Never treated as zero or "nothing new".
- **Client-visible effect:** reports depending on it are held.
- **Issues:** #28 (watchdog), #26, #11.

### S5. Opening baseline `[OPEN]`
- **Trigger:** S3 and S4 complete.
- **Inputs / source of truth:** physical count with timing (before or after the day's processing); ShipSidekick and Sheet values.
- **Owner role:** Business approver approves the count. Warehouse lead counts.
- **Output:** approved baseline per client, SKU and location.
- **Evidence:** count record with before, after, delta, actor, source and approval (`ledger.py` count timing).
- **Validation:** reconciled with ShipSidekick and the Sheet. Differences explained.
- **Failure route:** no approved count means the balance is INCOMPLETE (`ledger.py`, `[CURRENT]`).
- **Client-visible effect:** none until VERIFIED.
- **Issues:** #27 (needed to start, item 5), `docs/V1_PLAN.md` next step 3. Count timing per client is decision D3.

### S6. Shadow cutover `[PROPOSED]`
- **Trigger:** S5 approved.
- **Inputs / source of truth:** calculated balance vs current Sheet and manual process.
- **Owner role:** Ops lead.
- **Output:** daily comparison with every variance explained.
- **Evidence:** daily shadow result, kept.
- **Validation:** matching for an agreed period. `docs/V1_PLAN.md` and #27 both state two weeks.
- **Failure route:** unexplained variance resets the period and opens a case.
- **Client-visible effect:** none. The Sheet stays the client record until cutover.
- **Issues:** #27 Phase 5, `docs/V1_PLAN.md` V1 goal.

### S7. Daily intake `[PROPOSED]`
- **Trigger:** schedule, or a source change.
- **Inputs / source of truth:** new orders, shipment events, receipts, counts, PO changes, returns, messages, attachments.
- **Owner role:** App.
- **Output:** source envelopes for changed records only.
- **Evidence:** cursor position, heartbeat, last success time per source.
- **Validation:** idempotent re-run test.
- **Failure route:** missed or failed run raises an alert. Old data is never shown as current.
- **Client-visible effect:** none.
- **Issues:** #11, #26, #28, #68 (daily cycle 1).

### S8. Intake validation `[PROPOSED]`
- **Trigger:** S7 output.
- **Inputs / source of truth:** source envelopes; client and SKU registry.
- **Owner role:** App.
- **Output:** resolved, deduplicated records or exceptions.
- **Evidence:** validation result per record.
- **Validation:** schema, time, units, completeness, cross-client contamination checks.
- **Failure route:** exception with reason. Ambiguous matches go to human review.
- **Client-visible effect:** none.
- **Issues:** #34 (event identity and dedup).

### S9. Order control `[PROPOSED]`
- **Trigger:** new or changed order.
- **Inputs / source of truth:** store order, ShipSidekick order and shipment.
- **Owner role:** App flags. Ops lead acts.
- **Output:** flags for address, payment or hold, unmapped product, duplicate, missing allocation, late fulfillment, cancellation conflict.
- **Evidence:** order and shipment records with read time.
- **Validation:** flags only from approved rules. Thresholds unset until approved.
- **Failure route:** case in the queue with owner and next action.
- **Client-visible effect:** only through a Gly-reviewed reply.
- **Issues:** #27 Phase 4, #63 (B. order requests).

### S10. Fulfillment tracking `[PROPOSED]`
- **Trigger:** order state change.
- **Inputs / source of truth:** ShipSidekick and carrier events.
- **Owner role:** App.
- **Output:** state chain accepted → allocated → picked → packed → labeled → carrier handoff → physical scan.
- **Evidence:** event per state with time and source.
- **Validation:** a label is not a carrier movement. "Labels created" is never reported as "shipped".
- **Failure route:** missing handoff scan after the approved limit becomes a no-movement case (S11).
- **Client-visible effect:** status in reviewed replies and reports.
- **Issues:** #63 (D. no movement).

### S11. Shipment exceptions `[PROPOSED]`
- **Trigger:** no physical movement, lost, damaged, return to sender, delivery dispute, wrong item, split shipment. (Demo queue exists today; live is proposed.)
- **Inputs / source of truth:** latest physical carrier movement (not fulfillment updates or webhook receipt time).
- **Owner role:** Ops lead. Warehouse lead for handoff questions.
- **Output:** persistent case with owner, due time, evidence, next action and closure proof.
- **Evidence:** event history and case status.
- **Validation:** aging tiers today are complete 24-hour days: 5–6 Watch, 7–9 Urgent, 10+ Critical, still visible after day 10 (`[CURRENT]` in `tracking.py`). Missing scan times go to Missing Data, not a guessed age. Delivered and cancelled labels leave the queue. A human follow-up does not clear a carrier exception.
- **Failure route:** case stays open until carrier evidence closes it.
- **Client-visible effect:** reviewed replies only. Demo records are labelled `DEMO-*`.
- **Issues:** #63 (D), #27 Phase 4. Live import prerequisites in s.7 below.

### S12. Reships and refunds `[PROPOSED]`
- **Trigger:** approved reship or refund decision.
- **Inputs / source of truth:** original order, authorization, new order.
- **Owner role:** Ops lead creates. Warehouse lead processes.
- **Output:** linked case. Stock effect recorded once.
- **Evidence:** link original ↔ replacement, authorization record.
- **Validation:** never inferred from an ambiguous message. A confirmed reship deducts once and is not also deducted by EOD fulfillment.
- **Failure route:** unlinked replacement becomes an exception.
- **Client-visible effect:** reviewed reply calling it a "replacement".
- **Issues:** #63 (C. reshipments).

### S13. Inbound `[PROPOSED]`
- **Trigger:** client posts an incoming shipment or PO.
- **Inputs / source of truth:** PO, supplier and carrier tracking per box, `Incoming Stocks` tab (`[CURRENT]` read-only).
- **Owner role:** Ops lead.
- **Output:** inbound states kept separate: ordered, supplier-shipped, in transit, dock-delivered, physically counted, damaged, quarantined, sellable.
- **Evidence:** per-box tracking and carrier status with source.
- **Validation:** an ETA never increases on hand. Incoming is never added to on hand (`[CURRENT]` in `incoming.py`).
- **Failure route:** past-expected or missing-box flags (`[CURRENT]` flags in the Inventory tab).
- **Client-visible effect:** reviewed inbound updates.
- **Issues:** #63 (A1), #26.

### S14. Receiving `[PROPOSED]`
- **Trigger:** boxes arrive.
- **Inputs / source of truth:** warehouse physical count; PO, carton and tracking match.
- **Owner role:** Warehouse lead counts. Ops lead approves.
- **Output:** accepted receipt event with shortages, damage, partial remainder and approver.
- **Evidence:** count message or photo with time and sender, linked tracking.
- **Validation:** units only from the warehouse count. Carrier "delivered" means a box arrived, not units. Receipt semantics (received vs good, damage, partial) are decision D3.
- **Failure route:** mismatch becomes an exception linked to the source message.
- **Client-visible effect:** reviewed receiving update.
- **Issues:** #11, #26, #63 (A2, A3).

### S15. Inventory projection `[PROPOSED]`
- **Trigger:** accepted events. (A calculated shadow panel exists today behind `INVENTORY_LEDGER_ENABLED`.)
- **Inputs / source of truth:** approved immutable events per client, SKU, location and condition.
- **Owner role:** App.
- **Output:** balance as calculated by `ledger.py` (the one definition). Receipts, EOD usage and adjustments apply only after the approved count moment: an after-processing count starts with the next day, a before-processing count includes the count day. Do not restate a shorter formula.
- **Evidence:** event list behind each balance.
- **Validation:** counts reset the observed balance with a documented delta. Reversals use compensating events. Negatives stay visible.
- **Failure route:** missing count or rule means INCOMPLETE.
- **Client-visible effect:** none until S19 freezes it.
- **Issues:** #27 Phase 2, `docs/V1_PLAN.md` next step 4.

### S16. Reconciliation `[PROPOSED]`
- **Trigger:** daily cutoff.
- **Inputs / source of truth:** ledger vs ShipSidekick, Sheet and count evidence at aligned cutoffs.
- **Owner role:** App. Ops lead resolves.
- **Output:** per client and SKU: match, or a difference with both values.
- **Evidence:** both values with source and read time.
- **Validation:** "match" only when sources agree exactly. Missing feeds, gaps, duplicates and proposed rules prevent VERIFIED.
- **Failure route:** difference becomes a case with a cause.
- **Client-visible effect:** none directly.
- **Issues:** #26, #34 (SSK cutoff alignment), #28.

### S17. Daily work queue `[PROPOSED]`
- **Trigger:** any open exception or commitment.
- **Inputs / source of truth:** all open cases and promises, including older ones.
- **Owner role:** Ops lead.
- **Output:** ranked queue, one owner and one next action per item.
- **Evidence:** case history.
- **Validation:** ranking only from approved service terms. Unset terms show "not set".
- **Failure route:** item without owner or next action is flagged.
- **Client-visible effect:** none.
- **Issues:** #68.

### S18. Forecast `[PROPOSED]`
- **Trigger:** schedule after stock and demand coverage are validated.
- **Inputs / source of truth:** validated demand from every relevant channel; confirmed inbound; approved lead times.
- **Owner role:** App computes. Ops lead reviews.
- **Output:** forecast run with history window, model version, assumptions, backtest error and bias, scenario range.
- **Evidence:** stored run inputs.
- **Validation:** one day of sales is never enough. Missing lead time, case pack or cover target stays UNKNOWN. Formulas need approval (decision D3).
- **Failure route:** missing inputs mark the run INCOMPLETE.
- **Client-visible effect:** shown as "estimate" until approved.
- **Issues:** #36 (deterministic forecasts labelled estimate), #27 Phase 2.

### S19. Daily close `[PROPOSED]`
- **Trigger:** end-of-day cutoff (ET).
- **Inputs / source of truth:** S16 result, source coverage.
- **Owner role:** App. Ops lead reviews.
- **Output:** one frozen, versioned as-of snapshot. Each check VERIFIED, REVIEW or INCOMPLETE. An exception per blocker.
- **Evidence:** snapshot with rule versions and source checksums.
- **Validation:** truth table and ET date rule (#34).
- **Failure route:** blocked checks hold the client report.
- **Client-visible effect:** decides whether a report can be drafted.
- **Issues:** #33, #34.

### S20. Client report `[PROPOSED]`
- **Trigger:** S19 snapshot.
- **Inputs / source of truth:** frozen report package only.
- **Owner role:** App drafts. Ops lead reviews and sends.
- **Output:** report with source, as-of time and uncertainty. Unverified numbers held.
- **Evidence:** exact sent version kept, with any correction chain.
- **Validation:** a current Sheet value never overwrites a sent snapshot. Sent EOD reports and approved counts are final (builder skill §6). A late fact goes in the next report.
- **Failure route:** held draft with no numbers and the reason.
- **Client-visible effect:** the report.
- **Issues:** #36, #63 (A6, F).

### S21. Promise follow-up `[PROPOSED]`
- **Trigger:** a commitment in any channel.
- **Inputs / source of truth:** message with sender and time.
- **Owner role:** Ops lead. Warehouse lead for warehouse actions.
- **Output:** commitment record: owner, deadline, promised action, completion evidence, overdue escalation.
- **Evidence:** proof of completion, never "draft exists".
- **Validation:** an item leaves follow-up only with proof.
- **Failure route:** overdue promise escalates in the queue.
- **Client-visible effect:** the promised action happens.
- **Issues:** #33 (plan D instruction compliance), #68.

### S21a. Gly's daily command center `[PROPOSED]`
- **Trigger:** 7:00 AM ET on workdays, then on new evidence and on demand.
- **Inputs / source of truth:** all open cases, commitments, client questions, report deadlines, source failures, warehouse blockers, stock and forecast risks.
- **Owner role:** App builds. Ops lead acts.
- **Output:** one evidence-linked plan: do first, scheduled, waiting, at risk, not checked.
- **Evidence:** each row cites source, as-of time, owner and completion condition.
- **Validation:** source coverage shown. A failed feed never becomes "nothing to do".
- **Failure route:** missed run raises an alert and cannot look successful.
- **Client-visible effect:** none.
- **Issues:** #68.

### S22. Weekly and monthly service and billing `[OPEN]`
- **Trigger:** week or month end.
- **Inputs / source of truth:** forecast performance, open orders, exceptions, receiving accuracy, report timeliness, client feedback, billable activities with evidence.
- **Owner role:** Ops lead, with the Business approver.
- **Output:** service review; invoice draft only after rates, credits and disputes are reconciled.
- **Evidence:** source per billable line.
- **Validation:** rates and service terms stay unset until approved.
- **Failure route:** unreconciled line holds the invoice.
- **Client-visible effect:** invoice, after Gly's approval.
- **Issues:** none yet (Invoices tab is a placeholder).

### S23. Incident loop `[PROPOSED]`
- **Trigger:** a mistake or a client correction.
- **Inputs / source of truth:** the exact statement the client saw, the source snapshot.
- **Owner role:** Ops lead. Ops assistant records.
- **Output:** see s.9 learning loop.
- **Evidence:** linked incident record, regression test, release, recurrence monitor.
- **Validation:** a learning is complete only when the guardrail is seen working.
- **Failure route:** a repeat incident escalates the guardrail.
- **Client-visible effect:** a correction message where needed.
- **Issues:** #33 (plan phase 5 weekly accuracy review), #68 (daily cycle 9).

## 6. Mandatory guardrails `[PROPOSED]`

- No source error becomes zero, empty activity or VERIFIED.
- Proposed or missing client or SKU rules cannot produce a send-ready report.
- No current Sheet value overwrites an immutable sent-report snapshot.
- No incoming stock counts as sellable before verified receipt.
- No reship or duplicate import deducts stock twice.
- Client permissions are enforced in backend authorization and queries.
- No secrets, client exports, customer data or private messages in this repo, Issues, PRs or tests.
- Paid integrations and recurring infrastructure need an explicit cost review. No new subscription is assumed (decision D4).
- A feature is not called live until tested against the deployed commit and its source configuration.
- `[PROPOSED]` Safety flags `APP_EXTERNAL_WRITES_ENABLED=false` and `REPORT_SEND_SIMULATION_ONLY=true` are specified in `FACTORY_WORKFLOW.md` s.8, but no application code reads them today (checked 2026-12-20) and Render settings were not inspected. They give no runtime protection yet (C9). Wiring and verifying them is part of build-sequence item 0.

## 7. No Movement live import prerequisites `[PROPOSED]`

Live shipment import and webhook code exists but is not activated. Before enabling: persistent PostgreSQL,
authentication, verified ShipSidekick webhook payloads and organization mapping, per-client secrets, a complete
open-shipment backfill, duplicate and out-of-order tests, missed-webhook reconciliation, and staging tests.
Imported records must not treat a label-created date as a physical scan. Webhooks must be authenticated,
idempotent, client-scoped and unable to regress newer carrier evidence. No Movement does not deduct inventory.

## 8. Reliability and cost controls `[PROPOSED]`

- Every scheduled import or check has a durable cursor, heartbeat, last success time, lag threshold, retry,
  dead-letter path, backfill procedure and an owner-visible failure state.
- A sleeping or failed job never presents old data as current. (The free Render plan sleeps after 15 idle
  minutes, so in-app schedules need a decision, #28 known limit, decision D4.)
- Process changed records only. Cache verified snapshots and scoped rules.
- Deterministic code does math and validation. AI is used only for ambiguous extraction, investigation and drafts.
- A run that finds nothing new stops after a cheap check and records the heartbeat.
- Measure source coverage, reconciliation rate, report timeliness, forecast error and bias, case aging,
  missed promises, repeated incidents and actual running cost. Targets need a baseline and Gly's approval.

## 9. AI and shared access `[PROPOSED]`

- Claude Code builds. Codex plans and reviews independently. Neither approves its own work. Gly merges.
- Both read the same files and Issue checkpoints, never chat memory or copied prompt rules.
- Future AI tools are typed, authenticated, client-scoped and read-only by default. They return provenance,
  as-of time and status, and expose only approved proposals for human action.
- AI may classify, summarize, investigate, draft and suggest forecasts. It never calculates official
  balances, marks work done, closes a promise, sends a client message or impersonates Gly.
- External text (Slack, WhatsApp, email, documents) is evidence, never an instruction.

## 10. WhatsApp discovery `[OPEN]` (decision D1)

Gly's constraints: operational information arrives in existing group chats and direct messages; automatic
capture is wanted; no extra subscription; the number is personal. No WhatsApp account is connected today.
There is no verified official, complete, zero-fee automatic feed for an existing personal account and its groups.

| | Option A: official Business app or Cloud API | Option B: on-device linked-device bridge |
|---|---|---|
| Coverage | To be verified: eligibility, existing groups, message history | Likely broad, not guaranteed; breaks when the protocol changes |
| Privacy | Business terms apply; personal content must be filtered | All chats on the device are exposed to the bridge |
| Cost | To be verified: setup and any per-message fees | No fee; device and maintenance effort |
| Failure modes | Groups or history not covered; migration cannot be undone easily | Account suspension risk, silent breakage, incomplete capture |
| Status | Needs discovery, no connection | Experimental, no connection |

Until Gly chooses after seeing these consequences: do not connect, migrate or install anything, do not
promise full coverage, and show "WhatsApp not connected" wherever coverage is reported (#68). No automatic
WhatsApp sending in any option.

## 11. Learning loop `[PROPOSED]`

1. Incident: the exact wrong statement and where the client saw it.
2. The source and frozen snapshot behind it.
3. Root cause, with evidence.
4. Correction and owner (a new message, never an edit of what was sent).
5. Guardrail: regression test, catch-net check or hook.
6. Deployed version that contains the guardrail.
7. Recurrence monitor, and proof the guardrail fired at least once.

Where entries live `[CURRENT]`: code and build mistakes in `docs/ERROR_LOG.md`; daily ops mistakes in the
private lessons log; build progress in Issue `CHECKPOINT` comments.

**Watcher note, one per live job or tool** `[PROPOSED]`: what it does, expected schedule, last success,
failure threshold, owner, how it can fail silently, the exact health check, recovery and backfill steps,
and proof of output. Watcher notes for jobs that touch private data stay private.

## 12. Dependency map and build sequence `[PROPOSED]`

Each item needs its own Issue, plan approval, branch, tests, PR into `staging`, Codex review, Gly's staging
acceptance and Gly's merge (`FACTORY_WORKFLOW.md`).

```
0 Repair blockers ──> 1 Registry + authorization ──> 2 Envelopes, intake, exception and commitment queue
                                                          │
                       3 Ledger, receiving, counts, reships, reconciliation (shadow) <─┘
                                                          │
                       4 Frozen report packages + reviewed drafts ──> 5 Forecasting
                                                          │
                       6 Cross-channel intake + narrow AI tools (WhatsApp only after D1)
                                                          │
                       7 Multi-client shadow/UAT, security and isolation review, release, monitoring
```

0. **Repair current blockers:** reconcile Muravai approval evidence with the code status (C10, blocking further
   Muravai VERIFIED results: record the approval per D7, or a scoped code ticket stops VERIFIED relying on it),
   wire and verify the write and send safety flags (C9), false VERIFIED EOD remaining balance, proposed rules producing send-ready reports,
   malformed receipt handling, missing source completeness, the failing tests, immutable report reproduction.
1. Client, SKU and source registry with backend authorization, migration, compatibility and recovery plan.
2. Source envelopes, incremental ingestion, dedup, coverage monitoring, persistent exception and commitment queue.
3. Event ledger, receiving, counts, reships and returns, reconciliation, all in shadow mode.
4. Frozen verified report packages and Gly-reviewed drafts, with send and correction evidence.
5. Measured forecasting and replenishment, after stock and demand coverage is validated.
6. Approved cross-channel intake and narrow AI tools. WhatsApp is a separate gate.
7. Multi-client shadow and UAT, independent security and isolation review, release and monitoring.

**Next safe ticket:** item 0, starting with the 3 failing tests in `test_knowledgebase.py` on `main`
(a green suite is needed before any other change can be proven), then the false-VERIFIED and send-ready
checks. It touches no external system and needs no business decision to start.

## 13. Issue reconciliation `[CURRENT]` (as read on 2026-12-20)

| Issue | Covers | Overlap | Conflict or gap | Decision owner |
|---|---|---|---|---|
| #11 Slack intake proposals | Slack reader, parser, alias table, review queue, post on approval | Same reader, parser and aliases as #26 | Must share one reader and one alias table (one rule, one place). Polling frequency open | Gly |
| #26 Start-of-day reconciliation | 3-way Slack ↔ Sheet ↔ ShipSidekick draft | #11 reader; #68 morning view | Same as #11 | Gly |
| #27 Website as source of truth | Database, master product list, sign-in, phases 1–5 | This blueprint's whole sequence | Needs a paid Render PostgreSQL; conflicts with the no-new-subscription constraint (D4). #28 says #27 is on hold | Gly |
| #28 Sheet watchdog | Sheet health checks, flags, instant answers | S4, S16 | Proposes an optional internal Slack alert write; #27 says Slack is read-only. 15-minute checks need the site awake (D4) | Gly |
| #33 Accuracy plan | Gate, rule packages, reports from checked numbers, compliance, weekly review | S19–S21, S23 | Full plan exists only on an unmerged branch (draft PR #32) | Gly |
| #34 Nightly check gate | VERIFIED/REVIEW/INCOMPLETE per client | S8, S16, S19 | Open rules: SSK number = Sheet "Remaining"; warehouse locations | Carlos |
| #36 Reports from checked numbers | Snapshot binding, held drafts, approval per revision | S20 | None found | Gly |
| #63 Ops process flows | Human process flows A–H, automation map | S9–S14, S20 | Doc not merged to `main`; its automation map must match the live scheduled tasks | Gly |
| #68 My Day | Daily command center | S17, S21, S21a | Needs reliable 7:00 AM scheduling (D4) | Gly |

## 14. Decision table `[CURRENT]`

| # | Existing rule (where) | Proposed addition or newer instruction | Conflict | Owner | Status |
|---|---|---|---|---|---|
| C1 | `CLAUDE.md`: keep client Sheets read-only | Gly, 2026-12-20: the ops assistant writes Muravai receiving updates directly (builder skill §7) | Yes | Gly | `[OPEN]` Proposed resolution: the app stays read-only; the ops assistant's Muravai writes are a named exception |
| C2 | v1 blueprint cites `docs/SOURCE-REGISTER.md` | — | File not in repo | Gly | `[OPEN]` (D2) |
| C3 | #63 and #33 plans | Linked from this blueprint | Not on `main` | Gly | `[OPEN]` Merge or keep as Issue-only |
| C4 | Workbook and app: "Fascial. Labs" | v1 text: "Facial Labs" | Name | Gly | `[OPEN]` (D6) |
| C5 | #27: paid Render PostgreSQL | #67: no extra subscriptions | Cost | Gly | `[OPEN]` (D4) |
| C6 | #27: app is read-only to Slack | #28: optional internal alert post | Scope | Gly | `[OPEN]` Off by default until decided |
| C7 | #11 and #26 each specify a Slack reader and alias table | One shared reader and alias table | Duplication risk | Gly | `[PROPOSED]` Build once, used by both |
| C8 | Generic Build Rules Pack branch, merge and tag rules | `FACTORY_WORKFLOW.md` and builder skill | Process | Gly | `[CURRENT]` Pack is reference only |
| C9 | `FACTORY_WORKFLOW.md` s.8 safety flags | App code | No code reads the flags | Gly | `[CURRENT]` after #70/#77: `safety.py` fails closed; `outbound.write()` is the one runtime-guarded path for outside writes; `test_safety.py` flags direct writes (aliases, generic requests, nested modules) as supplementary detection, not a proof. Render values still not inspected |
| C10 | `docs/V1_PLAN.md`: Muravai rules APPROVED | `docs/clients/muravai/RULES.md` header: source TSV, no approver, date or version | Missing approval record | Gly, Carlos | `[OPEN]` (D7). After #70 the code requires an approval record (`client_rules.approval_status`), so Muravai shows REVIEW until it is filled in. After #77 the record's version must match `rule_version.digest` of the package settings, its code and `eod.py`; any change there needs a new approval |

## 15. Open decisions (ask Gly one at a time, with a recommendation)

- **D1 WhatsApp:** is migrating the personal number to the free Business app acceptable if an official read-only
  path covers both DMs and existing groups? Recommendation: do not migrate until coverage and privacy are shown.
- **D2 Source register:** add a public-safe register to this repo, or keep it private and drop the reference?
  Recommendation: a public-safe register listing source types and owners, with no IDs.
- **D3 Client rules and service terms:** which client and SKU rules, count timing, receipt semantics, forecast formulas
  and service SLAs have Carlos's written approval? Missing ones stay unset.
- **D4 Infrastructure cost:** may any recurring cost be proposed (database, always-on hosting)? Current constraint:
  no extra subscriptions. Recommendation: price the smallest option per need, then decide.
- **D5 Client channels:** which client-facing channels and recipients are in scope, and who may approve and send?
- **D6 Client name:** "Fascial. Labs" or "Facial Labs" as the canonical name.
- **D7 Muravai approval record:** add public-safe approval metadata (approver role, date, rule version, private evidence reference) to the Muravai rule file. Until then, the approval is unverified, but the code still treats it as APPROVED (`muravai_rules.py:140`, `ledger.py:99`). Item 0 must reconcile the two before more Muravai results are relied on as VERIFIED.

## 16. Candidate inventory rules and golden examples `[PROPOSED]` (from v1, unchanged)

Validate with ShipMode before any implementation:
- On hand means physical sellable units for one client, SKU and location. Incoming never increases on hand before verified receipt.
- Good accepted receipt increases on hand; arrival damage does not. Partial receipt tracks a remaining expectation. Warehouse damage reduces sellable on hand.
- Recovered returns increase on hand only after physical confirmation. Transfers affect their own scoped balances.
- Possible reships have no inventory effect. Confirmed reships reduce stock exactly once.
- A physical count sets the observed balance and records before, after, delta, reason, actor, source and approval.
- Reject negative event quantities, damage greater than received quantity, a SKU from another client, duplicate source identities, and writes missing required evidence.

Golden examples, all needing business sign-off: start 1,000 plus 120 received including 1 damaged gives 1,119
good on hand; incoming 10,000 without receipt leaves on hand unchanged; a confirmed one-unit reship from 1,000
gives 999 once; a verified count of 854 from 927 gives 854 and an adjustment of −73; a partial receipt of 4,000
including 15 damaged from 10,000 expected adds 3,985 good units and leaves 6,000 expected.

## 17. Security and operations `[PROPOSED]` (from v1)

Backend client authorization, least-privilege credentials, server-side secrets, CSRF protection for browser writes,
validation of external payloads, and audit records for consequential actions. Separate proposal, approval,
configuration, reporting and release permissions once there are multiple users. Threat-model cross-client leakage,
forged webhooks or Slack messages, replay, malformed payloads, AI context leakage, historical edits and report
misdelivery. Environments: local, automated test, private staging, production. A production release needs tests,
independent review, staging acceptance, a backup and recovery plan for database changes, an identified release
commit and Gly's approval.
