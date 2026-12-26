"""The scheduled jobs. Each reads through the app's own readers and returns what it saw per client.

Client states: OK (read completely), PARTIAL (read, but something is missing), FAILED (could not be
read), NOT_CONNECTED (no source is set up). Only OK can close a task.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timedelta

import clarifications
import registry
import ssk_check
from agents import orders, reship
from tracking import classify, parse_date

log = logging.getLogger(__name__)
NOT_CONNECTED = ("not_configured", "no_rules")
TIERS = {"critical": 10, "urgent": 20, "watch": 50, "data_gap": 60}
BATCH = reship.BATCH


class Result:
    def __init__(self):
        self.clients, self.tasks, self.facts = {}, [], []

    def state(self, client_id, state, detail=""):
        self.clients[client_id] = {"state": state, "detail": detail}
        if state in ("FAILED", "PARTIAL"):
            self.task(client_id, "source", 15 if state == "FAILED" else 40, "read",
                      "A source could not be read" if state == "FAILED" else "A source was read only in part",
                      detail, "Check the connection. Numbers from this source are not complete.")

    def failed(self, client_id, source) -> bool:
        """True (and recorded) when a reader returned an error instead of data."""
        code = source.get("error_code")
        if code:
            self.state(client_id, "NOT_CONNECTED" if code in NOT_CONNECTED else "FAILED", source.get("error", ""))
        return bool(code)

    def task(self, client_id, kind, priority, key, title, reason, next_step):
        self.tasks.append({"client_id": client_id, "kind": kind, "priority": priority, "key": key, "title": title,
                           "reason": reason, "next_step": next_step})


def _some(names, limit=8) -> str:
    names = list(dict.fromkeys(names))
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


def shipments(store, sources, now, out):
    """Late parcels, grouped by label day: a stuck batch is one problem, not fifty."""
    for source in sources.shipments(registry.ids()):
        client_id = source["id"]
        if out.failed(client_id, source):
            continue
        groups = defaultdict(list)
        for row in source["rows"]:
            view = classify(row, now)
            if view["tier"] in TIERS:
                label = parse_date(view["label_created_at"])
                day = label.astimezone(orders.ET).date() if label else None
                groups[(day, view["never_scanned"], view["tier"] == "data_gap")].append(view)
        for (day, never, gap), rows in groups.items():
            worst = min(rows, key=lambda r: TIERS[r["tier"]])
            count = f"{len(rows)} shipment{'s' if len(rows) != 1 else ''}"
            when = f"label day {day:%b} {day.day}" if day else "no label date"
            what = ("with missing scan data" if gap else "never scanned by the carrier" if never else
                    "stopped moving after a scan")
            batch = never and not gap and len(rows) >= BATCH
            out.task(client_id, "late_shipments", TIERS[worst["tier"]], f"{day}:{never}:{gap}",
                     f"{count} {what} ({when})",
                     (f"Up to {max(r['days'] or 0 for r in rows)} calendar days. " if not gap else "")
                     + ("Same day and never scanned: treat as one batch problem, not single reships. " if batch else "")
                     + "Orders: " + _some(r["order_number"] or "no order number" for r in rows),
                     "Ask the warehouse about the whole batch." if batch else
                     "Check with the carrier. Age alone is not a reason to reship.")
        missing = ", ".join(source.get("skipped_statuses") or [])
        partial = source.get("truncated") or missing
        out.state(client_id, "PARTIAL" if partial else "OK",
                  ("Some shipments were not returned." + (f" Not read: {missing}." if missing else "")) if partial else "")


def stock_check(store, sources, now, out):
    """ShipSidekick stock next to the client Sheet. A difference is work for a person, never corrected here."""
    ids = registry.ids()
    sheets = {sheet["id"]: sheet for sheet in sources.sheets(ids)}
    for source in sources.stock(ids):
        client_id = source["id"]
        if out.failed(client_id, source):
            continue
        sheet = sheets.get(client_id) or {"error_code": "not_configured", "error": "No Sheet is connected."}
        if sheet.get("error_code"):
            out.failed(client_id, sheet)
            continue
        result = ssk_check.compare(client_id, source["levels"], sheet, source["truncated"])
        if not result["skus"]:
            out.state(client_id, "NOT_CONNECTED", "No SKU rules for this client yet.")
            continue
        unsettled = []
        for row in result["skus"]:
            if row["status"] == "DIFFERENT":
                ssk = row["ssk"]
                out.task(client_id, "stock_difference", 30, row["sku"], f"{row['label'] or row['sku']}: stock does not match",
                         f"Sheet says {row['sheet_remaining']}. ShipSidekick says {ssk['available']} available and "
                         f"{ssk['committed']} committed. Neither is proven.",
                         "Find the cause before giving this number to anyone.")
            elif row["status"] == "REVIEW":
                unsettled.append(f"{row['label'] or row['sku']} ({'; '.join(row['notes'])})")
        if unsettled:
            out.task(client_id, "stock_review", 55, "review", f"{len(unsettled)} product(s) could not be compared",
                     _some(unsettled, 5), "Fix the Sheet row or the SKU match named here.")
        out.state(client_id, "PARTIAL" if source["truncated"] else "OK",
                  "The ShipSidekick stock list was not complete." if source["truncated"] else "")


def ledger(store, sources, now, out):
    """Calculated balances become facts with the ledger's own status, so an unproven one can't be quoted."""
    for source in sources.ledger(registry.ids()):
        client_id = source["client_id"]
        if out.failed(client_id, source):
            continue
        held = {}
        for row in source["skus"]:
            through = row.get("calculated_through")
            if row["calculated"] is not None and through:
                day = orders.eastern(through["date"] + "T17:00:00Z", time=False)
                out.facts.append({"client_id": client_id, "topic": "stock", "subject": row["sku"],
                                  "statement": f"{row['label']}: {row['calculated']:,} units on hand as of "
                                               f"{through['moment']} {day} ET",
                                  "status": row["status"], "source": "Stock calculation",
                                  "expires_at": now + timedelta(hours=26)})
            if row["status"] != "VERIFIED":
                held[row["sku"]] = row["reasons"]
        if held:
            reasons = [reason for reasons in held.values() for reason in reasons] + source.get("source_errors", [])
            out.task(client_id, "stock_unproven", 45, "unproven",
                     f"{len(held)} of {len(source['skus'])} balances can't be quoted to the client",
                     " ".join(dict.fromkeys(reasons)), "Use the holding reply until these are settled.")
        out.state(client_id, "OK")


def receiving(store, sources, now, out):
    """Open questions from Incoming Stocks: missing boxes, unrecorded counts, late arrivals."""
    today = now.astimezone(orders.ET).date()
    for source in sources.incoming(registry.ids(), today):
        client_id = source["id"]
        if out.failed(client_id, source):
            continue
        if not source.get("available"):
            out.state(client_id, "NOT_CONNECTED", "This client's workbook has no Incoming Stocks tab.")
            continue
        for item in clarifications.auto_items([source], today):
            tracking = ", ".join(item["tracking"])
            out.task(client_id, "receiving", 35 if item["urgent"] else 48, f"{item['shipment']}:{tracking}",
                     f"Incoming {item['shipment'] or 'shipment without a PO'}: {item['question']}",
                     ("Tracking " + tracking + ". " if tracking else "") + "Products: " + (_some(item["products"]) or "not listed"),
                     "Ask the warehouse for: " + item["need"])
        out.state(client_id, "PARTIAL" if source.get("truncated") else "OK",
                  "The Incoming Stocks tab has more rows than were read." if source.get("truncated") else "")


def reships(store, sources, now, out):
    """Follow approved reships in ShipSidekick and list the ones waiting for a person."""
    errors = defaultdict(list)
    for case in store.cases():
        title = f"Reship #{case['id']} for order {case['order_name']}"
        extra = 0
        if case["state"] in ("APPROVED", "CREATED", "SHIPPED"):
            case, error, extra = reship.follow(store, sources, case, now)
            if error:
                errors[case["client_id"]].append(error)
        def task(priority, text, reason, step, key=""):
            out.task(case["client_id"], "reship", priority, f"{case['id']}{key}", f"{title}: {text}", reason, step)
        if extra > 1:
            task(5, "possible duplicate", f"{extra} new shipments appeared on this order after approval.",
                 "Stop the extra one before it leaves.", ":duplicate")
        if case["state"] == "READY_FOR_APPROVAL":
            task(12, "ready for your decision", reship.REASONS[case["reason"]], "Approve or reject it on My Day.")
        elif case["state"] in ("REQUESTED", "NEEDS_INFO"):
            missing = [c["detail"] for c in case["checks"] if c["state"] in ("ASK", "BLOCK")]
            task(14, "needs information", " ".join(missing) or "Not checked yet.", "Fill in what is missing on My Day.")
        elif case["state"] == "APPROVED" and extra == 0:
            task(12, "approved, not created yet", f"Approved by {case['approved_by']}.",
                 "Create it in ShipSidekick, once.")
    for client_id in registry.ids():
        out.state(client_id, "FAILED" if errors[client_id] else "OK", _some(errors[client_id]))


JOBS = {"shipments": shipments, "stock_check": stock_check, "ledger": ledger, "receiving": receiving,
        "reships": reships}


def run(store, name: str, sources, now: datetime, slot: str | None = None) -> dict:
    """Run one job now and save the result. Without a slot (a manual run) it takes one of its own."""
    if slot is None:
        slot = f"manual:{now.isoformat()}"
        store.claim(name, slot, now)
    out = Result()
    try:
        JOBS[name](store, sources, now, out)
        states = {result["state"] for result in out.clients.values()}
        connected = states - {"NOT_CONNECTED"}
        status = ("NOT_CONNECTED" if not connected else "FAILED" if connected == {"FAILED"} else
                  "OK" if connected == {"OK"} else "PARTIAL")
    except Exception as error:  # noqa: BLE001 - recorded as FAILED; only the type is kept, never source text
        log.warning("agent job failed job=%s type=%s", name, type(error).__name__)
        out, status = Result(), "FAILED"
        out.clients = {"*": {"state": "FAILED", "detail": f"The job stopped ({type(error).__name__})."}}
    for task in out.tasks:
        task["key"] = f"{name}:{task['client_id']}:{task['kind']}:{task['key']}"
    store.finish(name, slot, status, out.clients, out.tasks, out.facts, now)
    return {"job": name, "status": status, "clients": out.clients, "tasks": len(out.tasks)}
