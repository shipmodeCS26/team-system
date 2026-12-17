# ShipMode Operations Process Flows

How every day-to-day operation works, step by step, so nothing depends on memory or on someone asking.
Every step says **who** does it, **which source** proves it, **how fast**, and **what Claude does without being asked**.

> Public repo: this file holds process only. Sheet IDs, order numbers, addresses, tracking numbers,
> customer names and client data live in the private ops notes, never here.

Contents

| # | Branch | Sections |
|---|---|---|
| 0 | Ground rules, roles, sources, time limits | 0 |
| 1 | Overview of all branches | 1 |
| A | INVENTORY | A1 Expected shipment, A2 Receiving, A3 SSK booking alerts, A4 Discrepancies and shelf counts, A5 Stock shortage, A6 Daily client report |
| B | ORDER REQUESTS | B1 Intake, B2 Cancel, B3 Address change, B4 Delivery question / POD, B5 Order backlog questions |
| C | RESHIPMENTS | C1 Decide, C2 Create and release, C3 Track until delivered |
| D | NO MOVEMENT | D1 Watch rules per carrier status |
| E | WAREHOUSE FOLLOW-UPS | E1 Daily cycle, E2 Escalation |
| F | CLIENT MESSAGES | F1 Accuracy gate, F2 Approval and sending |
| G | Open business decisions | G |
| H | Automation map | H |

---

## 0. Ground rules

### 0.1 Rules that apply to every flow

| Rule | What it means in practice |
|---|---|
| One source per fact | **Units received** come only from the warehouse count posted in Slack. **Box arrived** comes from the warehouse scan or the carrier "delivered" status. **Stock** comes from ShipSidekick (SSK), pulled fresh, with the time in ET. **Expected** comes from the client's PO / packing list. |
| Carrier delivered is not units | A carrier "delivered" box counts as *arrived*, never as a number of units. Units stay "not counted yet" until the warehouse counts them. |
| Incoming is never on hand | Expected or in-transit stock is never added to on hand, never quoted as available. |
| Trace every number | Every number in a message points to its source: who + date/time, or "SSK, checked <time> ET". If a box is matched by count/date instead of tracking, write "matched by count/date". |
| Real time, not on request | When receiving info changes, the client sheet is updated within 1 hour and Gly gets an SSK alert. Nobody should have to ask. |
| Drafts for clients | Every client message is a draft. Gly sends. Internal warehouse follow-ups may be sent automatically. |
| Only offer what we can do | Once an order has a label we do not cancel it, reroute it, change its address, pull it from the carrier, or ask the carrier for photos. We offer the facts and a reship. Never write out what we cannot do. |
| Dates, not times | Give clients delivery dates only. Carrier time zones are unreliable. |
| No guessed rules | Anything not approved by Carlos stays in section G as an open decision. |
| Re-read before answering | Re-read the full source thread, including replies posted after work started, before any answer. |

### 0.2 Roles

| Role | Who | Owns |
|---|---|---|
| Ops lead | Gly | All SSK changes (POs, receiving, adjustments, SKUs, -DUPL reships), sending client messages, final call on reships |
| Business approver | Carlos | Business rules, sensitive client answers (missing inventory, counts, escalations), escalations from the warehouse |
| Warehouse lead | Orlando | Scanning box tracking on arrival, unit counts, damaged-box photos, picking, labels, processing reships, shelf counts |
| Ops assistant | Claude | Watching Slack + SSK, updating sheets, matching tracking, SSK alerts, drafts, warehouse follow-ups, no-movement watch |

### 0.3 Sources

| Source | Used for | Never used for |
|---|---|---|
| Warehouse receiving report in #inventory-updates | Boxes arrived, units per box, tracking scanned, damage | Stock levels |
| Carrier tracking (FedEx / UPS / USPS / DHL / GOFO) | Box delivered or not, dates, exceptions | Units inside a box |
| ShipSidekick (GET only) | On hand, available, committed, PO status, order status, labels, tracking status | Units received before they are booked |
| Client sheet "Incoming Stocks" + "Receipts" tabs | Expected shipments, box rows, receipts log | Live stock |
| Client Slack posts | Expected shipments, PO numbers, tracking lists, requests | Anything not in writing |

### 0.4 Time limits

| Event | Limit |
|---|---|
| Client posts an incoming shipment | Logged in sheet + SSK alert the same day |
| Warehouse posts a receiving report | Sheet updated + SSK alert within 1 hour |
| Gly says "done" on an SSK alert | Claude re-checks SSK within 1 hour and marks it in the sheet |
| Client request posted | Draft answer for Gly within 1 hour during the workday |
| Reship go-ahead asked | Warehouse answer same day, chased at every follow-up run |
| Label with no carrier scan | Chase the warehouse after 2 days |
| Tracking with no new scan | Reship due after 5 days |
| Open question to warehouse | Escalate to Carlos after 2 workdays unanswered |

---

## 1. Overview of all branches

```mermaid
flowchart LR
    OPS((ShipMode daily ops))
    OPS --> INV[INVENTORY]
    OPS --> ORD[ORDER REQUESTS]
    OPS --> RES[RESHIPMENTS]
    OPS --> NOM[NO MOVEMENT]
    OPS --> WH[WAREHOUSE FOLLOW-UPS]
    OPS --> MSG[CLIENT MESSAGES]

    INV --> A1[A1 Expected shipment]
    INV --> A2[A2 Receiving]
    INV --> A3[A3 SSK booking alerts]
    INV --> A4[A4 Discrepancies and shelf counts]
    INV --> A5[A5 Stock shortage]
    INV --> A6[A6 Daily client report]

    ORD --> B1[B1 Intake + duplicate check]
    B1 --> B2[B2 Cancel]
    B1 --> B3[B3 Address change]
    B1 --> B4[B4 Delivery question / POD]
    B1 --> B5[B5 Order backlog question]

    RES --> C1[C1 Decide: reship needed?]
    C1 --> C2[C2 Create and release -DUPL]
    C2 --> C3[C3 Track until delivered]

    NOM --> D1[D1 Watch every labeled order]

    WH --> E1[E1 Follow-ups 8:37 / 12:37 / 4:37]
    WH --> E2[E2 Escalate after 2 workdays]

    MSG --> F1[F1 Accuracy gate]
    F1 --> F2[F2 Approval + draft + Gly sends]

```

**Hand-offs between branches** (kept out of the chart so it stays readable):

| From | To | When |
|---|---|---|
| B3 Address change | C1 Reship decision | delivery fails or the package returns |
| B4 Delivery question | C1 Reship decision | client wants a reship |
| D1 No-movement watch | C1 Reship decision | reship due (5 days stalled, exception, returned) |
| A5 Stock shortage | C2 Create and release | -DUPL unallocated because the SKU is short |
| A2 Receiving | E1 Follow-ups | unknown boxes, gap list, uncounted boxes |
| C2 Create and release | E1 Follow-ups | reship go-ahead, stuck -DUPL |
| D1 No-movement watch | E1 Follow-ups | label with no scan for 2+ days |
| A6, B2-B5, C3 | F1 Accuracy gate | every message to a client |

---

# A. INVENTORY

## A1. Expected shipment (before anything arrives)

**Trigger:** a client posts a PO, packing list, booking, tracking list or "shipment on the way" message.

**What Claude captures from the client's message, field by field:**

| Field | What to capture | If missing |
|---|---|---|
| Client | the brand | - |
| Client PO / reference | client PO number, forwarder reference | ask the client |
| Master tracking + per-box tracking | carrier + one tracking per box | ask the client for the per-box list |
| Products + SKU | product names mapped to SSK SKUs | flag "SKU not in SSK" |
| Quantity per SKU | units per product | ask the client |
| Box count + units per box | boxes x units | ask the client |
| ETA / port date | date only | "ETA not given" |

```mermaid
flowchart TD
    A[Client posts shipment info in Slack] --> B[Claude reads the full message + thread<br/>and captures every field]
    B --> C{Every field given?}
    C -- no --> C1[Draft a question to the client<br/>for the missing fields]
    C1 --> D
    C -- yes --> D[Claude adds PO main row to client sheet<br/>Incoming Stocks: date, PO, products,<br/>qty, box details, status EXPECTED]
    D --> E{Per-box tracking given?}
    E -- yes --> E1[One row per box tracking under the PO row<br/>status PENDING]
    E -- no --> E2[Note: tracking not given<br/>boxes pending = box count]
    E1 --> F
    E2 --> F{PO exists in SSK<br/>for this shipment?}
    F -- no --> F1[SSK ALERT to Gly: create PO<br/>SKU + qty per line + reference]
    F -- yes --> F2{SSK PO lines =<br/>client quantities?}
    F2 -- no --> F3[SSK ALERT: fix PO lines]
    F2 -- yes --> G
    F1 --> G{Any product with<br/>no SKU in SSK?}
    F3 --> G
    G -- yes --> G1[SSK ALERT: create SKU<br/>BEFORE the boxes arrive]
    G -- no --> H[Shipment is EXPECTED<br/>never counted as on hand]
    G1 --> H
    H --> I[Heads-up to warehouse in next follow-up:<br/>client, box count, ETA, new SKUs]
```

---

## A2. Receiving (boxes arrive)

**Warehouse steps (Orlando):**
1. Scan the tracking label of **every** box as it comes in.
2. Count units per product. Note damaged boxes and take a photo before opening.
3. Post the receiving report in #inventory-updates the same day:

```
Receiving report <date>
<Client>: <boxes> boxes - <product>: <boxes> x <units> = <total>
Damaged: <box / tracking> - <what happened> (photo)
Tracking scanned: <one per line>
```

**Claude steps (within 1 hour of the report):**

```mermaid
flowchart TD
    A[Warehouse posts receiving report] --> B[Claude reads the report + any thread replies]
    B --> C[Split the report by client]
    C --> D[For each scanned tracking:<br/>find the matching box row in the client sheet]
    D --> E{Every tracking matched?}
    E -- no --> E1[Unknown box: check label reference<br/>against all open POs of that client]
    E1 --> E2{Matched by reference?}
    E2 -- yes --> F
    E2 -- no --> E3[Warehouse follow-up:<br/>label photo or reference number<br/>box stays UNMATCHED]
    E -- yes --> F[Box rows: RECEIVED + date + who<br/>clear red highlight if any]
    E3 --> G
    F --> G{Report has no tracking,<br/>only counts?}
    G -- yes --> G1[Match by count and date against<br/>carrier delivered list<br/>note: matched by count/date]
    G -- no --> H
    G1 --> H[PO main row: boxes received / pending,<br/>units per product from the warehouse count,<br/>status PARTIAL or RECEIVED]
    H --> I[Receipts tab: one row per product<br/>receipt ID, date, PO, SKU, units, source]
    I --> J{Carrier delivered count =<br/>warehouse scanned count?}
    J -- no --> J1[Gap list: delivered but not scanned<br/>-> warehouse follow-up]
    J -- yes --> K
    J1 --> K{Damaged boxes?}
    K -- yes --> K1[Note units inside + photo link<br/>flag to Gly for the client update]
    K -- no --> L
    K1 --> L{All boxes of the PO in?}
    L -- no --> L1[Undelivered boxes: carrier status in notes,<br/>row highlighted red]
    L -- yes --> L2[PO complete in sheet]
    L1 --> M[Go to A3: SSK booking alert]
    L2 --> M
    M --> N[Read the sheet back to confirm the write<br/>then tell Gly what changed]
```

**Partial arrivals:** when only part of a shipment arrives, Claude compares the warehouse scanned list with the carrier delivered list for the same dates. Any box the carrier shows delivered but the warehouse did not scan goes on the gap list until it is found.

---

## A3. SSK booking alerts (what Gly changes in ShipSidekick)

Claude sends an alert every time A1 or A2 changes something, so Gly never has to work it out.

```mermaid
flowchart TD
    A[New warehouse count, new PO info,<br/>or SSK PO status change] --> B{PO for this shipment in SSK?}
    B -- no --> B1{Client gave PO / shipment info?}
    B1 -- yes --> B2[ALERT: create PO-X with client lines,<br/>then receive it with counted units]
    B1 -- no --> B3[ALERT: manual inventory adjustment<br/>+N per SKU, reason: receipt date + source]
    B -- yes, draft or open --> C{All units counted by the warehouse?}
    C -- yes --> C1[ALERT: receive PO-X<br/>with counted units per SKU]
    C -- partly --> C2[ALERT: receive counted units only,<br/>list what is still uncounted -<br/>see open decision G1]
    B -- yes, received --> D{SSK received qty =<br/>warehouse count?}
    D -- yes --> D1[No action, mark sheet SSK BOOKED]
    D -- no --> D2[ALERT: adjust SKU by +/- N<br/>with the difference and source]
    B2 --> E[Gly makes the change and says done]
    B3 --> E
    C1 --> E
    C2 --> E
    D2 --> E
    E --> F[Claude re-pulls SSK within 1 hour:<br/>PO status + on hand per SKU]
    F --> G{On hand moved by the<br/>expected amount?}
    G -- yes --> H[Sheet: SSK BOOKED + time ET]
    G -- no --> I[Tell Gly the exact difference<br/>and what to fix]
```

**Alert format:**

```
SSK UPDATE NEEDED - <client> - checked <time> ET
Action: Receive PO-X / Create PO / Create SKU / Adjust
Lines: <SKU> +<qty> (source: <who>, <date time>)
Why: <one line>
Reply "done" and I will re-check SSK and mark it in the sheet.
```

**Bundle SKUs:** some SKUs are bundles built from component SKUs (a 2-pack, a kit). Always receive into the **component** SKU. Never add units to a bundle SKU.

---

## A4. Discrepancies and shelf counts

Use when SSK, confirmed receipts and the shelf do not agree.

```mermaid
flowchart TD
    A[Trigger: SSK on hand looks wrong,<br/>client questions a number,<br/>or a receipt was booked twice or not at all] --> B[Claude builds the 3-way check per SKU]
    B --> C[SSK on hand now + time ET]
    B --> D[Confirmed receipts since the last<br/>shelf count, each with its source]
    B --> E[Units shipped since then,<br/>from SSK labels]
    C --> F[Expected = last count + receipts - shipped]
    D --> F
    E --> F
    F --> G{SSK = expected?}
    G -- yes --> H[No action, note the check in the sheet]
    G -- no --> I[Ask the warehouse for a shelf count<br/>of that SKU, split by batch if more than one]
    I --> J[Warehouse posts shelf count + date]
    J --> K[Shelf count + labels printed but not yet<br/>picked up = physical stock]
    K --> L{Physical = SSK?}
    L -- yes --> M[Done, note it]
    L -- no --> N[A3 ALERT: adjust SKU by the difference,<br/>reason: shelf count date + who]
    N --> O[Carlos informed if the difference<br/>will be reported to the client]
```

Never quote a stock number to a client while a discrepancy is open, unless it says "system number, physical count in progress".

---

## A5. Stock shortage (available below zero)

```mermaid
flowchart TD
    A[Every SSK pull: check available per SKU] --> B{Available below 0 or<br/>below 3 days of sales?}
    B -- no --> Z[Nothing]
    B -- yes --> C{Stock already in the warehouse<br/>but not booked?}
    C -- yes --> C1[A3 ALERT: book it now,<br/>orders and reships are blocked]
    C -- no --> D{Incoming shipment expected?}
    D -- yes --> D1[Tell Gly + include in client report:<br/>shortage, incoming qty, ETA]
    D -- no --> D2[Tell Gly: client needs to send stock,<br/>draft a heads-up to the client]
    C1 --> E[Re-check blocked orders and -DUPLs<br/>after booking: allocated?]
```

---

## A6. Daily client report

```mermaid
flowchart TD
    A[Every day 7:22 AM ET] --> B[For each active client:<br/>pull SSK on hand / available per SKU]
    B --> C[Units shipped yesterday from SSK labels]
    C --> D[Receipts yesterday from the client sheet,<br/>warehouse-counted only]
    D --> E[Open items: undelivered boxes,<br/>uncounted boxes, shortages]
    E --> F[Short report: arrived, on hand,<br/>shipped, open items, days of cover]
    F --> G[F1 Accuracy gate]
    G --> H[Draft in the client channel]
    H --> I[Gly sends]
```

Keep it short. No unconfirmed counts. No promised dates. Clients on hold for reports are listed in section G.

---

# B. ORDER REQUESTS

## B1. Intake (every request from a client CS team)

Requested format (shared with client CS teams):

```
Order #:
Request: (reship / address change / delivery question)
Reason:
Product + quantity to reship:
Ship-to address:
```

```mermaid
flowchart TD
    A[Client CS posts a request] --> B[Claude reads the full thread]
    B --> C{Same order already requested<br/>by another agent or earlier?}
    C -- yes --> C1[Reply in the new thread pointing<br/>to the earlier answer, no new action]
    C -- no --> D{All fields in the format given?}
    D -- no --> D1[Draft: ask only for the missing fields]
    D -- yes --> E[Look up the order in SSK:<br/>order status, label, carrier,<br/>tracking status, last scan + date, address]
    D1 --> E
    E --> F{Order status in SSK}
    F -- confirmed / unallocated / on hold --> G[Not processed yet]
    F -- open --> G
    F -- fulfilled with label --> H[Processed]
    F -- fulfilled, no label --> I[Warehouse follow-up:<br/>did it ship? tracking?]
    G --> J{Request type}
    H --> J
    I --> J
    J -- cancel --> JB2[B2 Cancel]
    J -- address change --> JB3[B3 Address change]
    J -- not received / POD --> JB4[B4 Delivery question]
    J -- reship --> JC1[C1 Reship decision]
    J -- where are my orders --> JB5[B5 Backlog question]
```

## B2. Cancel

```mermaid
flowchart TD
    A[Cancel request] --> B{Label created?}
    B -- no --> C{Within 12 hours of the order?}
    C -- yes --> C1[Draft: please cancel it in Shopify]
    C -- no --> C2[Ask Gly before answering,<br/>no promise to the client]
    B -- yes --> D[Draft: processed on date,<br/>carrier + tracking + ship-to address]
    C1 --> E[F1 Accuracy gate]
    C2 --> E
    D --> E
```

## B3. Address change

```mermaid
flowchart TD
    A[Address change request] --> B{Label created?}
    B -- no --> C{Within 12 hours of the order?}
    C -- yes --> C1[Draft: please update the address in Shopify]
    C -- no --> C2[Ask Gly before answering]
    B -- yes --> D[Draft: shipped to the address on the label,<br/>carrier + tracking + current status + date]
    D --> E[Add the order to the D1 watch]
    E --> F{Delivery fails or package returns?}
    F -- yes --> G[C1 Reship to the corrected address]
    F -- no --> H[Done when delivered]
```

## B4. Delivery question / proof of delivery

```mermaid
flowchart TD
    A[Customer says not received,<br/>or client asks for POD] --> B[SSK: carrier, tracking,<br/>status, date, delivery address]
    B --> C{Carrier status}
    C -- delivered --> D[Draft: carrier + tracking,<br/>delivered on date to address,<br/>ask if they want a reship to the same address]
    C -- in transit, moving --> E[Draft: carrier + tracking,<br/>last scan city + date, still moving]
    C -- no scan or stalled --> F[D1 rules decide: reship due?]
    C -- returned / exception --> G[Draft: carrier + tracking + status,<br/>confirm address, offer reship]
    D --> H[F1 Accuracy gate]
    E --> H
    F --> H
    G --> H
```

Only these facts go in a POD reply: carrier, tracking number, status and date, delivery address, reship offer.

## B5. Order backlog questions ("why are these orders not shipped?")

```mermaid
flowchart TD
    A[Client asks about unshipped orders<br/>or sends a list] --> B[Check every order in the list in SSK]
    B --> C[Group by status: labeled today,<br/>labeled earlier, waiting for label,<br/>on hold, unallocated]
    C --> D[Group waiting orders by order date]
    D --> E{Orders older than<br/>the normal processing time?}
    E -- yes --> F[Warehouse follow-up: what is holding them]
    E -- no --> G
    F --> G[Draft: counts by status with exact order dates,<br/>label dates, and the few with a problem<br/>listed by order number]
    G --> H[F1 Accuracy gate]
```

Always answer with the exact order dates, so the client does not compare against an older report.

---

# C. RESHIPMENTS

## C1. Decide: is a reship needed?

```mermaid
flowchart TD
    A[Reship trigger:<br/>B3 failed delivery, B4 client wants reship,<br/>D1 reship due, wrong item picked,<br/>damaged on arrival] --> B[Check the original order in SSK]
    B --> C{Is there already a -DUPL<br/>or -RESHIP for this order?}
    C -- yes, active --> C1[No new reship. Report its status]
    C -- no, or only cancelled --> D{Original still moving<br/>with recent scans?}
    D -- yes --> D1[Not yet: tell the client it is moving,<br/>keep it on the D1 watch]
    D -- no --> E[Reship needed]
    E --> F[Claude gives Gly the READY LIST]
```

**READY LIST format (Claude to Gly):**

```
RESHIP - <client> - checked <time> ET
Original: <order #>, <order date>, <carrier + tracking>, <last status + date>
Reason: <not received / returned / damaged / wrong item>
Items: <SKU> x <qty>
Ship to: <full address> (same as original / corrected)
Stock check: <SKU> available <n> in SSK
```

## C2. Create and release

```mermaid
flowchart TD
    A[READY LIST] --> B[Gly creates order-DUPL in SSK]
    B --> C[Claude checks the -DUPL in SSK]
    C --> D{-DUPL status}
    D -- unallocated --> E[A5: SKU short in SSK.<br/>ALERT Gly: book stock already in warehouse<br/>or wait for incoming]
    E --> C
    D -- open, stuck --> F[Original is fulfilled without a shipment.<br/>Warehouse follow-up: please fulfil the -DUPL]
    D -- on hold --> G[Ask Gly: address or item to confirm]
    D -- confirmed --> H[Warehouse: Can we go ahead and<br/>process the reshipment?]
    F --> I[Label created]
    H --> I
    G --> C
    I --> J[C3 Track until delivered]
```

The warehouse is only asked "Can we go ahead and process the reshipment?". Gly creates every reship order.

## C3. Track until delivered

```mermaid
flowchart TD
    A[-DUPL has a label] --> B[Draft to client: reship sent,<br/>carrier + tracking]
    B --> C[F1 Accuracy gate, then Gly sends]
    C --> D[Add to D1 watch]
    D --> E{Delivered?}
    E -- yes --> F[Close: remove from watch]
    E -- no --> G[D1 rules apply]
```

---

# D. NO MOVEMENT

## D1. Watch every labeled order and reship until delivered

Claude checks SSK tracking twice a day (morning and evening) for: every -DUPL / -RESHIP, every order a client asked about, and every order in a warehouse follow-up.

```mermaid
flowchart TD
    A[Labeled order on the watch list] --> B{Carrier status in SSK}
    B -- label created, no scan --> C{Label older than 2 days?}
    C -- no --> W[Keep watching]
    C -- yes --> C1[Warehouse follow-up:<br/>picked up or still on the shelf?]
    C1 -- still here --> C2[Warehouse ships it, back to watch]
    C1 -- picked up --> C3[Carrier has not scanned it:<br/>count from label date]
    C3 --> F
    B -- in transit --> D{Last scan older than 5 days?}
    D -- no --> W
    D -- yes --> F[REPLACEMENT DUE alert to Gly:<br/>order, items, address,<br/>last scan city + date]
    B -- delivery exception --> E{Exception type}
    E -- address problem / no access --> E1[Alert Gly: confirm address with the client]
    E -- security / business closed --> E2[Keep watching 2 more days,<br/>then alert Gly]
    E1 --> F
    E2 --> F
    B -- returned to sender --> R[Alert Gly: returned, confirm address,<br/>reship decision]
    R --> F
    B -- delivered --> G{Client says not received?}
    G -- no --> H[Remove from watch]
    G -- yes --> I[B4 POD reply]
    F --> J[C1 Reship decision]
```

| Status seen in SSK | Rule |
|---|---|
| Label created, no carrier scan, under 2 days | Normal, keep watching |
| Label created, no carrier scan, 2+ days | Ask the warehouse: picked up or still here? |
| In transit, last scan under 5 days ago | Normal, keep watching |
| In transit, no new scan for 5+ days | Reship due: alert Gly with the facts |
| Delivery exception | Depends on type, see chart |
| Returned to sender | Alert Gly, confirm address, reship decision |
| Delivered | Stop watching unless the client says not received |

Same rules for USPS, UPS, FedEx, DHL eCommerce and GOFO. GOFO scan times have no time zone: use the date only.

---

# E. WAREHOUSE FOLLOW-UPS

## E1. Daily cycle (workdays)

```mermaid
flowchart TD
    A[Before each run] --> B[Read #inventory-updates + thread,<br/>warehouse DM, flagged orders,<br/>reshipment requests, client channels]
    B --> C[Re-check every open item in SSK]
    C --> D[Drop what is resolved,<br/>add open X days to what carries over]
    D --> E{Which run?}
    E -- 8:37 AM --> F[New post: URGENT TODAY first,<br/>yes/no and label checks at the top,<br/>then PO counts, then THIS WEEK]
    E -- 12:37 PM --> G[Thread reply: thanks for answers,<br/>what is still open, anything new]
    E -- 4:37 PM --> H[Thread reply: before end of day list,<br/>PO counts first]
    H --> I[Summary to Gly: unanswered items,<br/>SSK alerts still pending]
    F --> J[Answers that come in during the day<br/>go straight into A2 / A3 / C2 / D1]
    G --> J
    I --> J
```

What always goes in a follow-up: unconfirmed receipts and counts, gap lists from A2, unknown boxes, reship go-aheads (C2), stuck -DUPLs, labels with no scan for 2+ days (D1), shelf counts (A4).

## E2. Escalation

```mermaid
flowchart TD
    A[Item open in follow-ups] --> B{Unanswered 2 workdays?}
    B -- no --> C[Keep in follow-ups with open X days]
    B -- yes --> D[Tell Gly: list of items open 2+ days]
    D --> E[Gly or Carlos raises it with the warehouse]
    E --> F{Client waiting on it?}
    F -- yes --> G[Draft a holding update for the client<br/>with what IS confirmed, no blame]
    F -- no --> C
```

---

# F. CLIENT MESSAGES

## F1. Accuracy gate (before ANY client message)

```mermaid
flowchart TD
    A[Draft ready] --> B[Re-read the full source thread,<br/>including replies posted after the draft started]
    B --> C[Re-check SSK now, note the time ET]
    C --> D{Every number traced to a source?}
    D -- no --> X[Remove it or mark it unconfirmed]
    D -- yes --> E{Any carrier fact without<br/>a saved paste or screenshot?}
    E -- yes --> X
    E -- no --> F{Promises only what we can do?<br/>no cancel, reroute, pull, carrier POD}
    F -- no --> X
    F -- yes --> G{Contradicts anything Carlos<br/>or Gly already decided?}
    G -- yes --> X
    G -- no --> H{Gives a delivery time<br/>or an unconfirmed date?}
    H -- yes --> X
    H -- no --> I{Same wording already sent<br/>to this client?}
    I -- yes --> J[Reword]
    I -- no --> K[F2 Approval and sending]
    J --> K
    X --> B
```

## F2. Approval and sending

```mermaid
flowchart TD
    A[Draft passed F1] --> B{Sensitive?<br/>missing inventory, counts,<br/>escalation, client complaint}
    B -- yes --> C[Send to Carlos first for approval]
    C --> D[Apply Carlos's changes exactly]
    B -- no --> E
    D --> E[Save as a Slack draft in the right channel or thread<br/>+ give Gly the paste text]
    E --> F{Did this replace an older draft?}
    F -- yes --> G[Tell Gly in bold: DELETE the older draft,<br/>channel + topic]
    F -- no --> H
    G --> H[Gly reviews and sends]
    H --> I[Log any correction Gly makes<br/>so it is never repeated]
```

Client-specific wording rules (for example, brands that must never see our company name) live in the private client rules.

---

## G. Open business decisions (Carlos to confirm)

| # | Question | Why it matters |
|---|---|---|
| G1 | When a PO is received in SSK before every box is counted, do we book the full PO quantity or only the counted units? | One PO was booked at the full quantity while 35 boxes were still uncounted. |
| G2 | Is the 12-hour cancel / address-change window active at the warehouse for every client, or only one? | The client rules message promises it. |
| G3 | Which clients get a daily report right now? One client is on hold until the inventory reset. | A6 schedule. |
| G4 | Do we ask every client to send per-box tracking for inbound shipments (one client as the pilot)? | A2 matching depends on it. |
| G5 | Shared request sheet for client CS teams: yes / no? | Stops duplicate requests from several agents. |
| G6 | Are the 2-day (no scan) and 5-day (stalled) limits right for every client and carrier? | D1 triggers reships. |
| G7 | Who pays for a reship caused by a customer address error after the label was created? | C1 decisions. |

---

## H. Automation map

| When | What runs | Flows | Writes |
|---|---|---|---|
| Daily 7:22 AM ET | Arrivals check + daily client report drafts | A2, A6 | Drafts only |
| Hourly 8 AM - 7 PM ET | Receiving sync: warehouse reports + SSK PO status to client sheets, SSK alerts | A2, A3, A5 | Client sheets |
| Workdays 8:37 / 12:37 / 4:37 ET | Warehouse follow-ups | E1, E2 | Internal channel posts |
| Twice daily | No-movement watch | D1, C3 | Alerts to Gly |
| On every client request | Request intake + draft | B1 - B5, C1, F1, F2 | Drafts only |

Every run follows section 0 and F1. A run that changes nothing stays silent.
