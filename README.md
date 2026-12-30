# Shipmode operations workspace

Build and release process: [BUILD_WORKFLOW.md](BUILD_WORKFLOW.md).
Full Claude handoff: [SHIPMODE_CLAUDE_BLUEPRINT.md](SHIPMODE_CLAUDE_BLUEPRINT.md).

Six client views: ClarityMD, Fascial. Labs, Muravai, Neurosmile, PuraVita, Onset.
The No Movement and Inventory tabs share one workspace. Inventory reads the
displayed `Dashboard` values from each client's Google Sheet when the private
read-only connection is configured. It refreshes about every minute while open.
It preserves each workbook's as-of date, report status, pending values, and
formula errors; it does not independently calculate or verify balances.
Invoices is reserved for the next phase.

## Current deployment: sample mode

`APP_MODE` defaults to `demo`. All shipments are synthetic `DEMO-*` records.
Client switching, search, carrier/tier filters, pagination, shipment history, and
CSV export work. Imported records and case-note writes are deliberately disabled.
Only the selected-client preference is stored in the browser. No real shipment
or inventory data is stored there or committed to this public repository.

## Google Sheets inventory connection (not yet configured)

The deployed app cannot use a desktop Google Drive connector. Give it its own
Google Cloud service account with the **Sheets API enabled** and share only the
six current client inventory workbooks with that service account as **Viewer**.
Keep the service-account JSON and spreadsheet IDs in private Render environment
settings, never in this public repository:

- `INVENTORY_SHEETS_ENABLED=true`
- `INVENTORY_SERVICE_ACCOUNT_JSON` = complete service-account JSON
- `INVENTORY_SHEETS_JSON` = JSON object mapping `claritymd`, `fascial-labs`,
  `muravai`, `nuerosmile`, `puravita`, and `onset` to their spreadsheet IDs
- `WORKSPACE_USER`, `WORKSPACE_PASSWORD_HASH`, `SECRET_KEY` = private workspace
  authentication settings. The inventory connection fails closed without them.

`nuerosmile` is the existing app's internal ID; its display name is NeuroSmile.
`APP_MODE` may remain `demo` for shipment tracking while Inventory reads Sheets.
When inventory is enabled, the whole workspace requires Basic authentication.
The server fetches only bounded `Dashboard!A1:S39` displayed values via the
read-only Sheets scope. It caches each read for at most 45 seconds. The browser
requests new data every 60 seconds while Inventory is open, or when Refresh is
clicked. A failed or unshared sheet is reported per client; no saved numbers are
substituted. A missing or malformed mapping for one client fails only that
client. Each failure carries an `error_code` for staging verification:
`not_configured` (no valid ID mapped), `access_denied` (not shared with the
service account), `not_found` (wrong ID), `no_dashboard` (no readable
`Dashboard!A1:S39`), `layout_changed` (headers not recognized), `unavailable`
(timeout or Google error), or `read_failed`. The server log records the client,
code, and HTTP status only, never spreadsheet IDs or credentials. Cells with
`PENDING` or formula errors are highlighted; a blank as-of date, no product rows,
possible products past row 39, summary errors, negative balances, and reorder
summary mismatches are listed as warnings. Verify the six mappings and access in
a private environment before enabling this on Render.

## Incoming shipments (read-only)

With one client selected, the Inventory tab shows open shipments from that
client's `Incoming Stocks` tab (`/api/incoming?client_id=…`, signed in).
Only these headers are read: PO (Every Row), Tracking (Every Row), Product
(Report Name), Verified SKU, Verified Inventory Units, Status, Forecast
Treatment, Boxes Expected, Boxes Received, Units Received, Received Date, Where
It Is Now, Expected in Miami. A missing header shows `incoming_layout` for that
client only; a workbook without the tab shows "not available".

Rows marked `INCLUDED IN LATEST COUNT` are received history (hidden by default,
never flagged). Other rows are grouped by PO and tracking number and flagged:
missing boxes (received date set, boxes received < expected), receipt not
recorded (status arrived/delivered, boxes received blank), needs transfer, SKU
not verified, and past expected date (nothing received). Incoming totals per
SKU use verified open rows only and are never added to on-hand or to the
calculated panel. Flags change no numbers; receiving entry needs approved
receipt rules first.

## Daily update draft (nothing is sent)

With one client selected and its Dashboard loaded, **Copy daily update** opens
a review dialog with Slack-ready text built from the displayed Sheet values
(`/api/daily-update?client_id=…`, signed in): one line per product with units,
days of cover, and reorder status; products out of stock now; the earliest
product to run out (an estimate at the Sheet's daily demand); and open incoming
shipments with their flags. A REVIEW report or any warning puts a
`DRAFT (source under review)` line first. Incoming shipments without a verified
SKU or quantity are left out of the text and named in the dialog. The app has no
Slack access; staff copy the text and post it themselves.

## Aging rules

- 5–6 complete 24-hour days: Watch; 7–9: Urgent; 10 and above: Critical.
- Never remove a shipment simply because it passed ten days.
- Use the latest physical carrier event, never an order fulfillment timestamp.
- Pre-transit without a physical scan uses shipped date, or label-created date
  when shipment date is absent. The interface identifies that fallback.
- In-transit/unknown statuses without physical scan timestamps go to Missing data.
- Carrier-confirmed delivered and cancelled labels do not enter the exception queue.
- Investigation status does not clear a carrier exception.
- Receiving a webhook does not itself reset the movement clock.

## Run and test

Install `requirements.txt`, then run `flask --app app run` for development.
Render build: `pip install -r requirements.txt`.
Render start: `gunicorn app:app --bind 0.0.0.0:$PORT`.
Health check: `/api/health`. Auto-deploy: On Commit.
Tests: `python -B -m unittest -v test_tracking test_inventory test_ledger test_muravai_rules test_shopify test_ssk test_incoming test_daily_update test_order_check test_daily_orders test_frontend` (test_frontend runs `node --test test_panels.js` when Node.js is installed). On GitHub, the "Full tests" workflow runs every Python, database and page test on each pull request into `staging`, on the exact commit and on its trial merge; a skipped test is a failure (#126).

## Live mode prerequisites (not activated)

1. Provision a persistent PostgreSQL database and choose reliable always-on
   hosting for webhook reception. The current free service sleeps when idle.
   Review recurring costs with the workspace owner first.
2. Set `DATABASE_URL`, `SECRET_KEY` (long random value), `WORKSPACE_USER`, and
   `WORKSPACE_PASSWORD_HASH` (Werkzeug-generated password hash) privately in
   Render environment settings. Do not commit credentials or send them in chat.
   Owner must enter their own authentication credential. This version uses one
   HTTPS Basic-auth workspace login; it does not implement separate staff roles.
   Add appropriate rate limiting/SSO before a broader staff rollout.
3. Run `flask --app app init-db` once in the target environment. Verify the database
   backup/restore policy and persistence across deploys before importing real data.
4. Set `APP_MODE=live`. Missing access/storage settings cause the live app to fail
   closed. Browser write requests additionally require a session CSRF token.
5. Test with synthetic data end-to-end before loading client records. PostgreSQL
   transaction paths require integration testing against the chosen database.

6. Before any real follow-up note is saved (#119): Gly's decisions on how long replaced
   follow-ups are kept, who may see them, whether "what and when, but not who" is
   enough, who may order a deletion, and how long current notes and backups are kept;
   then `init-db`, `FOLLOW_UP_HISTORY_DAYS`, a daily `prune-follow-up-history`, and a
   passing "Follow-up save test" on the exact version in use. Building this decided
   none of them. It is no reason to skip the steps above.

### Follow-up notes when two people work at once (#119)

Each saved follow-up has a number, `case_revision`, that goes up only when the
status or note changes; a carrier update or an import never changes it, and a
record without one counts as 0. A save must name the number it was based on. If
the follow-up has changed since, the server refuses (409) and the page shows
the saved version next to the unsaved text. Only "Replace with my version"
replaces it, and only the version that was shown. Sending the same follow-up
again is safe: it is confirmed without a second write. The reply says which it
was (`changed`). A damaged stored follow-up is left out of the page and refused
by the server, never repaired; `test_follow_up_shapes.json` lists what counts
as damaged, and both sides are tested on it. A review time counts only in the
form the server writes: a real UTC date and time with seconds, six decimals or
none, ending in `+00:00` or `Z`.

### Earlier versions of a follow-up (#119)

A save that changes a follow-up first copies the replaced version to the table
`follow_up_history`, in the same transaction: both are stored, or neither is. Such a
save is refused while `FOLLOW_UP_HISTORY_DAYS` (a whole number from 1 to 3650, with no
default) is not set, or while the table is missing. It is also refused when the
stored record names another client, carrier or tracking number than its own row, or is
dated later than now. "Earlier versions" in the
follow-up window reads them on request. "Use this text" copies the words into the
note box; the person still has to press Save. Versions that expired, were deleted or
were never recorded are counted as not available. The app cannot say who made a
change, and anyone with direct access to the database can alter the history.

- `flask --app app prune-follow-up-history` counts the versions replaced that many
  days ago or earlier; with `--confirm` it deletes them. Nothing runs it by itself.
- `flask --app app delete-follow-up-history <shipment ID>` does the same for one
  shipment's whole history. It does not touch the current note or any backup, so it
  is not a full erasure of someone's details: clearing the current note first makes
  another history row, and a save made afterwards adds one again. Real removals need
  their own approved steps.

To undo this change, turn live writes off first. Keep the table; older code ignores
it, but would replace follow-ups without keeping them.

### Unsaved follow-up text

Unsaved text is kept for each shipment in the open page only, never in browser
storage, and is lost when the page is reloaded or closed. The page cannot say
who made a change, because everyone shares one sign-in. To undo this change,
first turn live writes off: the older code would replace notes silently again.

`test_follow_up_db.py` proves the row lock and the history on a real PostgreSQL. It runs in the
"Follow-up save test" workflow, on a throwaway database with invented rows, and
is skipped elsewhere.

## Initial imports

Select one client per file. The parser accepts the supplied ShipSidekick export
headers (`Tracking Code`, `Created Date`, `Organization`, `Order Name`, `Carrier`,
`Tracking Status`, `Voided`, `Mission Num`, `Additional Tracking Codes`) or the
downloadable normalized CSV template. Recipient names, addresses, and billing
columns are discarded. A mismatched Organization is rejected.

`Created Date` is retained as label date, not shipping or last movement. Date-only
US-format values are interpreted at UTC midnight and marked report-date precision;
confirm the source timezone and prefer ISO timestamps before operational use.
No scan timestamp is invented from a status. Additional tracking codes require
one template row per package; the entire file is rejected if expansion is needed.
Duplicate carrier/tracking identities within a file are rejected. Re-imports
upsert on client + carrier + tracking number while preserving follow-up and newer
webhook evidence. Imports are transactional and limited to 10,000 rows / 5 MB.

## ShipSidekick integration adapter (not connected)

Official reference: https://apidocs.shipsidekick.com/docs/guides/webhooks

The receiver implements the documented EasyPost-compatible `tracker.created` and
`tracker.updated` shape. Per-client endpoints:

| Client | Endpoint | Secret environment variable |
|---|---|---|
| ClarityMD | `/api/shipsidekick/claritymd` | `SSK_WEBHOOK_SECRET_CLARITYMD` |
| Fascial. Labs | `/api/shipsidekick/fascial-labs` | `SSK_WEBHOOK_SECRET_FASCIAL_LABS` |
| Muravai | `/api/shipsidekick/muravai` | `SSK_WEBHOOK_SECRET_MURAVAI` |
| Neurosmile | `/api/shipsidekick/nuerosmile` | `SSK_WEBHOOK_SECRET_NUEROSMILE` |
| PuraVita | `/api/shipsidekick/puravita` | `SSK_WEBHOOK_SECRET_PURAVITA` |
| Onset | `/api/shipsidekick/onset` | `SSK_WEBHOOK_SECRET_ONSET` |

Use a distinct secret and correct ShipSidekick organization per endpoint.
The server verifies `X-SSK-Signature` using HMAC-SHA256 over the exact raw body.
Only production-mode events enter the live queue. Event IDs are deduplicated in
the same transaction as shipment updates; out-of-order snapshots do not regress
carrier state. Unsupported payloads fail explicitly, rather than guessing fields.
No raw webhook payload or recipient address is retained. There is no carrier API
key configured and no direct carrier polling running.

Before activating: validate a redacted actual webhook payload and organization
mapping; backfill every open shipment; test duplicates and out-of-order events;
test notes and imports against PostgreSQL; configure periodic reconciliation
against ShipSidekick/carrier records so missed webhooks are recovered. A dashboard
refresh recalculates age while open; it is not a background alerting service.
No email, Slack alerts, scheduler, or guaranteed shipment coverage is active.

## Inventory reference findings

The supplied three inventory reports use product, starting stock, units sold,
remaining stock, demand, days of cover, projected stock, reorder status and order
quantity. Muravai also has receipts, physical counts, adjustments/reships and
audit exceptions. Some displayed summary statuses and calculation guides disagree;
validate the business formulas rather than blindly porting those cells. Preserve
the original Sheets as read-only references until a separate migration is agreed.

## Shopify SKU mapping (read-only, off by default)

Setup and safety rules: [docs/SHOPIFY_SETUP.md](docs/SHOPIFY_SETUP.md). With
`SHOPIFY_ENABLED=true` and `SHOPIFY_STORES_JSON` set privately, the Inventory tab
shows each Shopify variant matched to the client's ShipSidekick code and internal
SKU, with blank, duplicate, draft/archived and unmapped SKUs flagged. ShipMode
never writes to Shopify: only allowlisted read queries can be sent, and a token
with any write scope is refused. Enabling Shopify makes the whole workspace
require sign-in.

## ShipSidekick API stock (read-only, off by default)

`ssk_source.py` reads each store's `GET /inventory/levels` with the
main API key and shows ShipSidekick available / committed / incoming / damaged next to
the Sheet's Remaining (Inventory tab, "ShipSidekick stock vs. Sheet"). ShipMode
never writes to ShipSidekick: only GET requests to an allowlist of read paths on
ShipSidekick's own hosts can be sent. Private Render settings:

- `SSK_API_ENABLED=true` (also makes the whole workspace require sign-in)
- `SSK_API_KEY_ALL`: the one main organisation key, used for every store (Issue #56). Each
  request names its store with an `X-SSK-Client` header (NeuroSmile as `neurosmile`). Per-store
  keys (`SSK_API_KEY_<CLIENT>`) are not read; any still set are listed as unused on `/api/registry`.
- Limits: at most 24 ShipSidekick reads at once (6 stores, 4 status reads each). A 429 waits for
  `Retry-After` (1 second if absent, never more than 5) and is retried once; then only that store fails.
  `python memory_check.py` checks the No Movement page against the 512 MB instance with synthetic data.
- optional `SSK_API_BASE=https://test.shipsidekick.com/api/v1` to read the test environment

Without the key every store shows "not configured"; if one store's read fails, the others still load. Which
ShipSidekick number should equal the Sheet's Remaining is undecided (#16), so
both differences are shown.

One-day ShipSidekick check (#100): the Inventory tab can compare one client's ShipSidekick shipments with its
Daily Sales rows for one finished Eastern day. It replaces the 30-day `sales-parity` comparison, changes no balance,
report or usage source, and stores nothing. Private Render settings, all needed, all unset by default:

- `SSK_COMPARE_ENABLED=true`
- `SSK_COMPARE_KEY`: a key used only here. No other ShipSidekick read uses it.
- `SSK_COMPARE_SCOPE`: the one allowed client and day, for example `client-x 2027-01-04`.

`POST /api/inventory/sales-parity` starts a run (sign-in and page token); `GET` only shows its state. A run sends at most
60 requests, one second apart, with no retry, and the next can start ten minutes later. These limits hold for one
server process. Every shipment's order must name the client's own store, and the pages and totals must agree;
otherwise no ShipSidekick number is shown. **Even with the settings on, results stay UNKNOWN** until ShipSidekick's
live behaviour is reviewed and `API_BEHAVIOUR_REVIEWED` is changed in code. Equal means the two records agree for that
day. It is not a stock count and does not approve a SKU rule. A finished result leaves the server and an open page after
30 minutes, or slightly sooner on the page. To turn it off, remove `SSK_COMPARE_ENABLED`.

ShipSidekick stock check (#16): the Inventory tab can show ShipSidekick's own quantities for one client's SKUs. It is
ShipSidekick's record, never a physical count; it changes no balance, report or usage source and stores nothing. Private
Render settings, all needed, all unset by default:

- `SSK_STOCK_ENABLED=true`
- `SSK_STOCK_KEY`: a key used only here. It must be an Admin key set to read-only. The main key is never used instead.
- `SSK_STOCK_SCOPE`: the one allowed client, for example `client-x`.

`POST /api/inventory/ssk-stock` starts a run (sign-in and page token); `GET` only shows its state. A run sends at most 20
requests, one second apart, with no retry. Numbers appear only when ShipSidekick's client list, every product and every
stock row name the client's own store, the pages and totals agree, and stock, items and products link by ID. A quantity
ShipSidekick does not give is unknown, never 0. A SKU that depends on
kit parts, or whose item has a code with an open question in the client's rules, shows no number. SKUs whose rules are not
approved are at most "Needs review". **Even with
the settings on, results stay UNKNOWN** for a client that is not in `REVIEWED_CLIENTS` in the code. A client is added only
after one live run for it was reviewed; until then a run only reports which checks and fields passed or failed. Being on
the list approves no SKU rule and verifies no quantity, and every later run must still pass every check. A finished result expires as above. The shipment check above has its own settings, key, code gate and result; neither turns on the other.
They share one turn: they never run together, and any two starts are ten minutes apart. That holds for one server process
only, so before any live run confirm in Render that there is one instance and one worker, and start none during a deploy.
To turn it off, remove `SSK_STOCK_ENABLED`.

No Movement from ShipSidekick (#17): with `SSK_API_ENABLED=true` (and not
`APP_MODE=live`), the No Movement queue shows each store's real shipments
instead of sample data. For each store it reads, GET only, every shipment
whose tracking status is not delivered, one status at a time, oldest first (ShipSidekick
ignores a date filter on this list). Shipments made before 2026 (`QUEUE_START` in
`ssk_source.py`), or made in the next 60 days for an order placed before 2026, are left out,
because carriers no longer show their tracking. The page says how many, and how many it kept
because the order date could not be confirmed. Each status is checked against
what comes back: if the status filter is ignored, the store shows an error
instead of a partial queue. The existing aging rules apply unchanged: only
physical carrier scans reset the clock, and label-only shipments fall back to
the label date. Addresses, prices and label files are never copied into a row; line
items keep only SKU, product name and quantity (for the Shopify order check). Follow-up notes stay off until the database exists.

What No Movement shows when shipments were not read (#117): each client on the client list is fully read, partly read,
loading, not read, or unclear (the server's answer is missing, duplicated or contradictory). One rule decides it for
the notice, the sidebar, every count, the table and the CSV. A number, including a real 0, appears only for a full
read; otherwise a count is "…" (loading), "12+" (at least 12) or "—" (unknown), and a line above the table names what
is missing. A shipment without a known client is never shown, counted or exported, and makes the all-clients view
incomplete. Rows that share an ID, hold a value of the wrong kind, or contradict themselves (such as "under 5 days"
with 12 days, or "Missing data" with a known scan) are left out too, and their clients become unclear. The page has
its own copy of the server's rule for this check only (`expectedTier`); a test runs it against `tracking.py`. If a new
answer cannot be drawn, the last good one is put back. "Fully read" means the server reports it read its whole queue;
it does not prove ShipSidekick's own list was complete (#107). The CSV's last column, `client_data`, says this on
every record. A selected client with no matching shipment still gets one record with its name, and its `client_data`
starts with `COVERAGE ONLY`. To count shipments, leave out exactly those records. Do not go by the tracking number: a
real shipment can be missing one. Export is off while a selected client is loading, and after a failed refresh until
one succeeds. A refresh that takes over 45 seconds counts as failed, and the automatic timers never replace one that
is still waiting. A failed refresh keeps the last good data with its original read time.

Shopify order behind a shipment (#13): with `SHOPIFY_ENABLED=true` and the
ShipSidekick queue on, opening a shipment in No Movement offers "Show Shopify
order and address". It reads that one order by its exact name (read-only, needs
`read_orders`; the address also needs Shopify protected customer data access) and shows payment and
fulfillment status, items on both sides, and the current ship-to address. Flags
(not found, cancelled, refunded, items differ, several shipments) are for review
only and never change a shipment's age or priority. If any package, line or quantity on
either side is missing or unreadable, the items are never compared, and the list is
marked incomplete (#127). The address is shown only when
Shopify can search all orders (`read_all_orders`), so an older order with the same
name can never be mistaken for it. The address is never cached,
logged, exported or stored, and is cleared from the page when the panel closes.

Shopify orders vs. shipped (#14): on the Inventory tab, for one client and one
day, the panel compares per SKU the units ordered in Shopify, the units shipped
in the EOD (calculated from the Daily Sales tab exactly as the EOD is) and the
Dashboard's units sold (only when the Dashboard shows that day). It needs
`SHOPIFY_ENABLED`, the Sheets connection and `read_orders`; it reads order names,
dates, statuses and line items only, never customer fields. Defaults (proposed
2026-10-06, change in `daily_orders.py`):
- A day is midnight to midnight US Eastern, by Shopify's order created time and
  the label's Created Date.
- Every order that is not cancelled counts as ordered, including on-hold and
  pre-orders. Cancelled and test orders are excluded and counted separately.
  A refund after shipping is flagged, never subtracted.
- Shopify lines go through the client's own rules (kits included), as a Daily
  Sales Items cell would.
- Ordered on the day but shipped later (or not shipped yet), or ordered earlier
  and shipped on the day, is **timing**. Whatever is left is **unexplained**.
  Orders not shipped yet also appear in the exception list.
- An order Shopify marks fulfilled but with no label is never counted as timing.
- An earlier order counts as timing only up to the units it still owes. A reship
  or extra units stay unexplained and are flagged.
- Order exceptions:
  - in Shopify with no label
  - shipped but not in Shopify
  - quantity differs
  - unmapped item
  - cancelled or test order but shipped
  - refunded after shipping
  - several orders with the same name
- Gift-card and digital-only orders need no label and are left out of the
  comparison.
- Shopify orders are read from two days before the chosen day, newest first.
  Orders shipped on the day but placed earlier than that are looked up by name
  (up to 40). An order is reported "not in Shopify" only after that lookup.
- If any of these happen, the Shopify column and timing stay blank rather than
  showing a partial number:
  - the chosen day can't be read in full
  - an order has more than 30 lines
  - the day is older than 60 days without `read_all_orders`

Shopify paces reads, so the read runs in the background and the page polls. A
result is reused for 10 minutes (3 minutes for today). Nothing here changes the
EOD, the ledger, Shopify or the Sheets.

## Standard EOD report (#9, read-only, never sent)

On the Inventory tab, **EOD report** builds one client's end-of-day report in the same six
sections for every client: Inventory, Forecast, Incoming, Alerts, Actions needed and Data status.
Every number is restated from the client's Sheet Dashboard, which is the official number; nothing
is recalculated.

The shipped counts are cross-checked against a recount of the client's own **Daily Sales** tab
(the ShipSidekick export), using only that client's rule package. A CSV can also be posted as an
override.
- **VERIFIED:** every product matches, and the report is ready to send.
- **REVIEW:** a gap (named per SKU), an unknown or unapproved item, a duplicate, another client's
  row, or a Sheet warning.
- **INCOMPLETE:** no shipments for the date. "No shipments on this day (confirmed)" passes only
  when the Sheet shows 0.

When what shipped that day isn't fully known (see "Held days" below), the recount and every gap are
withheld. The Sheet's own figures stay, as the Sheet's.

Anything not VERIFIED starts with `HOLD, DO NOT SEND` and lists the reasons.

The window also shows a dashboard image drawn from the same read (`dashboard_image.py`, Pillow),
and the draft text. The client's channel comes from private `CLIENT_CHANNELS_JSON`
(`{"muravai": "C…"}`). There is no Slack sending code; a person copies the text and image into
the client's own channel.

Open rules held in code, never guessed:
- Fascial Labs `FASCSUPPx2` and `FAC3XBDL` (units and bundle contents not approved yet).
- Neurosmile `PILL-CARRIER-360` (whether it is tracked).

Entry points:
- `POST /api/eod-report`: signed in, CSRF token required, one client.
- `eod_cli.py`: builds the report from saved values. `--out` is required.

## Held days: an unidentified item withholds the totals (#123)

A client's day is **held** when one of its own shipments, not voided and not an exact repeat, has:
- an item the client's rules can't identify, or a quantity that is 0 or can't be read
- no Items at all
- a structure the client's rules flag as unclear, such as kit parts that don't line up
- a tracking code used twice with a different order, date or items (both dates are held)

The unknown item could be any product, so the whole day is held. `eod.build_eod` then gives `None`
for the quantities, never 0 and never the part that could be read. Everything that adds days up follows:
- **Balances** that need the day are INCOMPLETE, with the date in the reason, for approved counts and estimates.
  A count that already includes the day isn't affected. A confirmed zero never covers a held day.
- **EOD text and the latest EOD card** say INCOMPLETE and name the items. There is nothing to paste.
- **Shopify vs. shipped and its CSV** write "withheld" in the columns that depend on the item. A dash or an
  empty cell still means the data is missing.
- **Sheet vs. ShipSidekick** lists the day as held and doesn't compare it.

Fix the item, or approve its rule, and the numbers come back by themselves.

**Muravai items** count only when the whole item text is in `SHIPPED_ITEMS` (`muravai_rules.py`), ignoring case
and spacing. A set, a single filter (`1filter`), filters with no pack size, or a name with another product's code
is an unknown item, so it holds its day. The same list reads Shopify order lines in Shopify vs. shipped. Stock
cards and the Shopify listing check keep their own name match (`classify`). An item read from ShipSidekick (any
client) or from a Muravai Shopify order goes through `item_lines.py`: if its name and code can't be written as one
line and read back unchanged, it is an unknown item. It is never cleaned, cut or split. A new wording is added only after Carlos
decides what it is.

## Calculated inventory (shadow check)

See `docs/V1_PLAN.md`. Off by default; set `INVENTORY_LEDGER_ENABLED=true` in the private Render settings after the Sheets connection works. Approved counts for clients without a Manual Counts tab go in `INVENTORY_BASELINES_JSON` (format in the plan). Only nine ShipSidekick columns are read; customer names and addresses are never requested.

## Warehouse questions page (Issue #54)

`/clarifications` shows the warehouse one list of everything we need, per client: Needs your answer,
Not arrived yet, Received, and Done. It is read-only, always requires the workspace sign-in, and shows
no questions (never sample ones) when its Sheet is not configured.

- `CLARIFICATIONS_SHEET_ID` = ID of the private "Warehouse Clarifications" Sheet. Share it with the
  inventory service account as Viewer. Keep the ID in Render settings only; never commit it.
- Tab `Clarifications`, header row (case-insensitive; the first four marked * are required):
  Client*, Group*, PO / Shipment, Question*, What we need, Tracking numbers, Carrier says, Carrier date,
  Opened (MM/DD/YYYY), Urgency (`Today` = urgent), Status* (Open / Answered / Closed), Answer,
  Answered by, Answered date.
- Group is one of Received, Needs your answer, Not arrived. Unknown clients, groups or statuses are listed
  as rows to fix, never guessed.
- When inventory is configured, shipments flagged in the Incoming Stocks tabs (missing boxes, receipt not
  recorded, past expected) are added automatically unless the Sheet already has a row for that PO.
- "Copy for Slack" copies the open list for #inventory-updates. The app sends nothing.
