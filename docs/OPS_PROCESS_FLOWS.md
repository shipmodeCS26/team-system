# ShipMode Operations Process Flows

How every day-to-day operation works, step by step, so nothing depends on memory or on someone asking.
Each flow says **who** does each step, **what source** proves it, and **what Claude does without being asked**.

> Public repo: this file holds process only. Sheet IDs, order numbers, addresses, tracking numbers and
> client data live in the private ops notes, never here.

---

## 0. Ground rules (apply to every flow)

| Rule | What it means |
|---|---|
| One source per fact | Units received come only from the warehouse count (Orlando's Slack report). Carrier "delivered" proves a box arrived, not what is inside. Stock levels come from ShipSidekick (SSK), checked fresh, with the time in ET. |
| Trace every number | Every number sent to a client points to its source: who + date/time, or SSK + time checked. If a match is by count/date and not by tracking, say "matched by count/date". |
| Real time, not on request | When receiving info changes, the client sheet is updated in the same hour and Gly gets an SSK alert. Nobody should have to ask. |
| Drafts for clients | Client messages are drafts. Gly sends. Internal warehouse follow-ups can be sent automatically. |
| Only promise what we can do | We cannot cancel or reroute an order once it has a label, pull a package, contact carriers for photos, or change a label address. Offer what we can: facts + a reship. |
| No guessed business rules | Anything not yet approved by Carlos stays listed in section 10 as an open decision. |

### Roles

| Role | Who | Owns |
|---|---|---|
| Ops lead | Gly | SSK changes (POs, receiving, adjustments, -DUPL reships), sending client messages |
| Business approver | Carlos | Final wording on sensitive client answers, business rules |
| Warehouse | Orlando | Scanning box tracking on arrival, unit counts, picking, labels, processing reships |
| Ops assistant | Claude | Watching Slack + SSK, updating sheets, matching tracking, alerts, drafts, follow-ups |

---

## 1. The full picture

```mermaid
flowchart LR
    A[Client announces<br/>incoming shipment] --> B[1. Expected shipment<br/>logged in sheet + SSK PO]
    B --> C[2. Boxes arrive<br/>warehouse scans + counts]
    C --> D[3. Sheet updated<br/>same hour]
    D --> E[4. SSK alert to Gly<br/>receive PO / adjust]
    E --> F[5. Daily client report]
    G[Customer order issue<br/>from client CS] --> H[6. Request intake<br/>+ SSK check]
    H --> I[7. Reship flow]
    H --> J[Answer draft<br/>for Gly]
    C -.questions.-> K[8. Warehouse follow-ups<br/>3x per workday]
    I -.go-ahead.-> K
    J --> L[9. Accuracy gate<br/>before any client message]
    F --> L
```

---

## 2. Expected shipment (before anything arrives)

Trigger: a client posts a shipment, packing list, tracking list or PO in Slack.

```mermaid
flowchart TD
    A[Client posts shipment info] --> B{Has carrier tracking<br/>per box?}
    B -- yes --> C[Claude: add PO main row +<br/>one row per box tracking in<br/>client sheet Incoming Stocks]
    B -- no --> D[Claude: add PO main row,<br/>mark 'tracking not given'<br/>+ ask client for it]
    C --> E{PO exists in SSK?}
    D --> E
    E -- no --> F[ALERT Gly: create PO in SSK<br/>SKU + qty per line + reference]
    E -- yes --> G[Check PO lines match<br/>packing list]
    F --> H{New SKU in<br/>shipment?}
    G --> H
    H -- yes --> I[ALERT Gly: create SKU in SSK<br/>BEFORE boxes arrive]
    H -- no --> J[Done: shipment is 'expected'<br/>never counted as on hand]
    I --> J
```

Claude does this the same day the client posts, without being asked.

---

## 3. Receiving (boxes arrive)

```mermaid
flowchart TD
    A[Carrier delivers boxes] --> B[Warehouse scans every box tracking<br/>+ counts units per product]
    B --> C[Warehouse posts receiving report<br/>in #inventory-updates:<br/>client, boxes, units, tracking list]
    C --> D[Claude matches each scanned tracking<br/>to the expected box rows]
    D --> E{All scanned boxes<br/>match a PO?}
    E -- no --> F[Unknown box: ask warehouse for<br/>label photo / reference number]
    E -- yes --> G[Claude updates sheet same hour:<br/>box rows RECEIVED + date,<br/>PO boxes received / pending,<br/>units from warehouse count,<br/>Receipts tab row]
    F --> G
    G --> H{Carrier delivered count =<br/>warehouse scanned count?}
    H -- no --> I[Gap list: delivered but not counted<br/>-> warehouse follow-up]
    H -- yes --> J{All boxes of the PO in?}
    I --> J
    J -- no --> K[Undelivered boxes stay red<br/>with carrier status]
    J -- yes --> L[PO complete in sheet]
    K --> M[Section 4: SSK alert]
    L --> M
```

Units are written only from the warehouse count. A carrier-delivered box with no count is marked
"received, units not counted yet", never filled in with a guessed number.

---

## 4. SSK alert: what Gly needs to change

Claude sends this alert every time section 3 changes something, so Gly never has to work it out.

```mermaid
flowchart TD
    A[New warehouse count<br/>or PO change] --> B{Is there a PO in SSK<br/>for this shipment?}
    B -- yes, draft/open --> C{All units counted<br/>by warehouse?}
    C -- yes --> D[ALERT: Receive PO-X in SSK<br/>with these counted qty per SKU]
    C -- partial --> E[ALERT: Receive PO-X partially<br/>with counted qty;<br/>list what is still uncounted]
    B -- yes, already received --> F{SSK received qty =<br/>warehouse count?}
    F -- no --> G[ALERT: adjust SKU by +/- N<br/>reason + source]
    F -- yes --> H[No action]
    B -- no PO --> I{Client gave PO/shipment info?}
    I -- yes --> J[ALERT: create PO-X, then receive it<br/>with counted qty]
    I -- no --> K[ALERT: manual inventory adjustment<br/>+N per SKU, reason 'receipt date + source']
```

Alert format (in this session, and in the daily summary):

```
SSK UPDATE NEEDED (<client>, checked <time> ET)
Action: Receive PO-X | Create PO | Adjust
SKU / qty: <sku> +<qty> (source: <who, date/time>)
Why: <one line>
After you do it: tell Claude "done" -> Claude re-checks SSK and marks it complete in the sheet.
```

---

## 5. Daily client report (every day, every active client)

```mermaid
flowchart TD
    A[Every morning 7:22 AM ET] --> B[Pull SSK on hand / available<br/>+ yesterday's shipped units]
    B --> C[Pull yesterday's receipts<br/>from the client sheet]
    C --> D[Build short report:<br/>arrived today, on hand, open items]
    D --> E[Accuracy gate, section 9]
    E --> F[Draft in client channel]
    F --> G[Gly sends]
```

Keep it short: what arrived, what is on hand, what is still open. No unconfirmed counts, no promises of dates.

---

## 6. Client request intake (cancel, address change, reship, delivery question)

```mermaid
flowchart TD
    A[Client CS posts request] --> B[Claude: duplicate check<br/>same order already requested?]
    B -- duplicate --> B1[Point to the earlier thread,<br/>no new action]
    B -- new --> C[Claude: look up order in SSK<br/>status, label, tracking, last scan]
    C --> D{Request type}
    D -- cancel --> E{Label created?}
    E -- no --> E1[Client cancels in Shopify<br/>within 12 h of order]
    E -- yes --> E2[Draft: processed on date,<br/>carrier + tracking + address]
    D -- address change --> F{Label created?}
    F -- no --> F1[Client updates address<br/>in Shopify]
    F -- yes --> F2[Draft: shipped to address on label,<br/>tracking + status.<br/>If it fails to deliver -> reship]
    D -- not received / POD --> G[Draft: carrier + tracking,<br/>status + date, delivery address,<br/>ask if they want a reship]
    D -- reship --> H[Section 7]
    E2 --> Z[Accuracy gate -> draft -> Gly sends]
    F2 --> Z
    G --> Z
    E1 --> Z
    F1 --> Z
```

Client request format (shared with client CS teams):

```
Order #:
Request: (reship / address change / delivery question)
Reason:
Product + quantity to reship:
Ship-to address:
```

---

## 7. Reship flow

```mermaid
flowchart TD
    A[Reship needed] --> B[Claude gives Gly a ready list:<br/>original order, items + qty,<br/>ship-to address, reason]
    B --> C[Gly creates -DUPL order in SSK]
    C --> D[Claude checks the -DUPL in SSK]
    D --> E{Status}
    E -- unallocated --> F[ALERT Gly: SKU out of stock in SSK<br/>-> receive pending PO / stock]
    E -- open, stuck --> G[Ask warehouse to fulfil it]
    E -- confirmed --> H[Ask warehouse: 'Can we go ahead and<br/>process the reshipment?']
    F --> D
    G --> I
    H --> I[Label created]
    I --> J{First carrier scan<br/>within 2 days?}
    J -- no --> K[Warehouse follow-up:<br/>picked up or still here?]
    J -- yes --> L[Draft tracking reply to client]
    K --> J
    L --> M[Gly sends]
```

Claude watches every open -DUPL until it has a carrier scan, and lists the stuck ones in every warehouse follow-up.

---

## 8. Warehouse follow-ups (every workday)

| Time (ET) | What |
|---|---|
| 8:37 AM | New post in #inventory-updates: urgent today (PO counts, yes/no label checks) + this week |
| 12:37 PM | Thread reply: thanks for anything answered, what is still open, anything new |
| 4:37 PM | Thread reply: "before end of day" list, PO counts first. Then a summary to Gly of what carries over + SSK alerts |

Every run re-checks SSK, drops what is resolved and adds "(open X days)" to what carries over.

---

## 9. Accuracy gate (before ANY client message)

```mermaid
flowchart TD
    A[Draft ready] --> B[Re-read the full source thread<br/>incl. replies after the draft started]
    B --> C[Re-check SSK now, note time ET]
    C --> D{Every number traced<br/>to a source?}
    D -- no --> X[Remove it or mark it unconfirmed]
    D -- yes --> E{Promises only what<br/>we can do?}
    E -- no --> X
    E -- yes --> F{Contradicts anything Carlos<br/>or Gly already decided?}
    F -- yes --> X
    F -- no --> G{Wording reused for<br/>this client?}
    G -- yes --> H[Reword]
    G -- no --> I[Save as draft, give Gly paste text]
    H --> I
    X --> B
```

Sensitive answers (missing inventory, counts, anything a client escalated) go to Carlos before Gly sends.

---

## 10. Open business decisions (Carlos to confirm)

| # | Question | Why it matters |
|---|---|---|
| 1 | When a PO is received in SSK before every box is counted, do we book the full PO quantity or only the counted units? | Muravai PO-29 was booked at full PO quantity while 35 boxes were still uncounted. |
| 2 | Is the 12-hour cancel / address-change window active at the warehouse for every client, or only Vitalia? | The client rules message promises it. |
| 3 | Which clients get a daily report right now? (Onset is on hold until the inventory reset.) | Report schedule. |
| 4 | Do we ask every client to send per-box tracking for inbound shipments (Muravai pilot first)? | Receiving matches depend on it. |
| 5 | Shared request sheet for client CS teams: yes / no? | Stops duplicate requests from several agents. |

---

## 11. Automation map

| When | What runs | Writes |
|---|---|---|
| Daily 7:22 AM ET | Arrivals check + daily client report drafts | Drafts only |
| Hourly 8 AM–7 PM ET | Receiving sync: Slack reports + SSK PO status -> client sheets, SSK alerts | Client sheets |
| Workdays 8:37 / 12:37 / 4:37 ET | Warehouse follow-ups | Internal channel posts |
| Twice daily | Watched orders (stuck labels, reships) | Alerts to Gly |

Every run follows sections 0 and 9. A run that changes nothing stays silent.
