"""Reship desk: gathers the evidence for one reship and stops at a person.

Only one open case can exist per original shipment and item (a database rule). Nothing here creates a
shipment. A person approves on the My Day page and creates it in ShipSidekick; the case then follows
the real shipment ShipSidekick shows.
"""
from __future__ import annotations

import sqlite3

import registry
from agents import orders
from agents.store import stamp
from tracking import classify

REASONS = {"lost": "Lost in transit", "damaged": "Arrived damaged", "wrong_item": "Wrong item sent",
           "missing_item": "Item missing", "wrong_address": "Wrong address", "never_shipped": "Never shipped"}
CONFIRMATIONS = {
    "address": "The delivery address was confirmed after the problem was reported",
    "activity_log": "The Activity Log and Mission in ShipSidekick show no earlier reship or reprint",
    "evidence": "The photo or message that proves the problem was seen",
    "other_shipments": "The other shipments on this order are explained and are not already the reship",
}
NEEDS_EVIDENCE = ("damaged", "wrong_item", "missing_item")
UNDECIDED = ("REQUESTED", "NEEDS_INFO", "READY_FOR_APPROVAL")
BATCH = 5


class Refused(ValueError):
    """The request is not allowed; the message says why."""


def open_case(store, client_id, order, shipment_id, sku, quantity, reason, now) -> int:
    if client_id not in registry.ids():
        raise Refused("Unknown client.")
    if reason not in REASONS:
        raise Refused("Reason must be one of: " + ", ".join(REASONS))
    if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity < 1:
        raise Refused("Quantity must be a whole number of one or more.")
    if not all(isinstance(value, str) and value.strip() for value in (order, shipment_id, sku)):
        raise Refused("Order, original shipment and SKU are all needed.")
    try:
        with store.write() as db:
            case_id = db.execute(
                "INSERT INTO cases(client_id,order_name,shipment_id,sku,quantity,reason,state,opened_at,updated_at) "
                "VALUES(?,?,?,?,?,?,'REQUESTED',?,?)", (client_id, order.strip(), shipment_id.strip(), sku.strip().upper(),
                                                         quantity, reason, stamp(now), stamp(now))).lastrowid
            store.event(db, case_id, "agent", "REQUESTED", REASONS[reason], now)
            return case_id
    except sqlite3.IntegrityError:
        raise Refused("A reship case is already open for this shipment and item.") from None


def _case(store, case_id, *states) -> dict:
    case = store.case(case_id)
    if case is None:
        raise Refused("That reship case does not exist.")
    if states and case["state"] not in states:
        raise Refused(f"This case is {case['state']}; that step is no longer possible.")
    return case


def _named(by, what) -> tuple[str, str]:
    by, what = (by or "").strip()[:80], (what or "").strip()[:500]
    if not by:
        raise Refused("Enter your name.")
    return by, what


def confirm(store, case_id, kind, by, note, now) -> dict:
    """A person says what they checked. Only the signed-in page calls this."""
    case = _case(store, case_id, *UNDECIDED)
    by, note = _named(by, note)
    if kind not in CONFIRMATIONS:
        raise Refused("Unknown confirmation.")
    if not note:
        raise Refused("Write what you saw.")
    entry = {"by": by, "note": note, "at": stamp(now), "covers": case["others"]}
    return store.update_case(case, by, "CONFIRMED", f"{CONFIRMATIONS[kind]}: {note}", now,
                             confirmations={**case["confirmations"], kind: entry})


def _evaluate(sources, case, now) -> tuple[list[dict], list[str], list[str], str]:
    checks = []

    def add(name, state, detail):
        checks.append({"name": name, "state": state, "detail": detail})

    def ask(kind, detail=""):
        if kind in case["confirmations"]:
            add(kind, "PASS", f"{case['confirmations'][kind]['by']}: {case['confirmations'][kind]['note']}")
        else:
            add(kind, "ASK", detail or CONFIRMATIONS[kind])

    found = orders.read(sources, case["client_id"], case["order_name"])
    if "error" in found:
        add("order", "BLOCK", found["error"])
        return checks, case["others"], case["known"], "NEEDS_INFO"
    rows = found["rows"]
    original = next((row for row in rows if row["ssk_id"] == case["shipment_id"]), None)
    add("order", *(("PASS", "One order has this name.") if found["orders"] == 1 else
                   ("BLOCK", "ShipSidekick did not show exactly one order with this name.")))
    if not found["complete"]:
        add("shipments", "BLOCK", "The shipment list was not read completely, so a duplicate can't be ruled out.")
    if original is None:
        add("original", "BLOCK", "The original shipment was not found under this order.")
        return checks, [], [row["ssk_id"] for row in rows], "NEEDS_INFO"

    view, not_needed = classify(original, now), False
    age = f"{view['reason']}; {view['days']} calendar day(s) since {view['anchor_source'].lower()}."
    if case["reason"] == "lost" and original["carrier_status"] == "delivered":
        ask("evidence", "The carrier says delivered. Record what proves it was not received.")
    elif case["reason"] == "lost" and view["tier"] == "monitoring":
        not_needed = True
        add("original", "STOP", f"Too early to call this lost. {age}")
    else:
        add("original", "PASS", age)

    others = sorted(row["ssk_id"] for row in rows
                    if row["ssk_id"] != case["shipment_id"] and row["carrier_status"] != "cancelled")
    if others and not set(others) <= set(case["confirmations"].get("other_shipments", {}).get("covers", [])):
        add("other_shipments", "ASK", f"{len(others)} other active shipment(s) on this order. This may already be the "
                                      "reship. Check them before going on.")
    elif others:
        ask("other_shipments")

    shipped = sum(item["qty"] for item in original["items"] if item["sku"].upper() == case["sku"])
    if original.get("items_truncated") or shipped < case["quantity"]:
        add("items", "BLOCK", f"The original shipment shows {shipped} of this SKU; {case['quantity']} requested.")
    else:
        add("items", "PASS", f"{case['quantity']} of the {shipped} originally shipped.")

    stock = sources.stock([case["client_id"]])[0]
    if stock.get("error_code") or stock.get("truncated"):
        add("stock", "BLOCK", "ShipSidekick stock could not be read completely.")
    else:
        levels = [level for level in stock["levels"] if level["sku"].upper() == case["sku"]]
        available = sum(level["available"] for level in levels)
        if not levels or available < case["quantity"]:
            add("stock", "BLOCK", f"ShipSidekick shows {available} available; {case['quantity']} needed.")
        else:
            add("stock", "WARN", f"ShipSidekick shows {available} available. The balance is not verified by a count, "
                                 "so check the shelf before packing.")
    ask("address")
    ask("activity_log")
    if case["reason"] in NEEDS_EVIDENCE:
        ask("evidence")
    state = ("NOT_NEEDED" if not_needed else
             "NEEDS_INFO" if any(c["state"] in ("ASK", "BLOCK") for c in checks) else "READY_FOR_APPROVAL")
    return checks, others, [row["ssk_id"] for row in rows], state


def check(store, sources, case_id, now) -> dict:
    """Read everything again and decide what is still missing. Never approves."""
    case = _case(store, case_id, *UNDECIDED)
    checks, others, known, state = _evaluate(sources, case, now)
    return store.update_case(case, "agent", "CHECKED", state, now, checks=checks, others=others, known=known,
                             state=state)


def approve(store, sources, case_id, by, now) -> dict:
    """A named person approves. Everything is read again first, so an old check can't be approved."""
    by, _ = _named(by, "")
    case = check(store, sources, case_id, now)
    if case["state"] != "READY_FOR_APPROVAL":
        raise Refused("Something changed or is missing. Look at the checks again.")
    return store.update_case(case, by, "APPROVED", f"{case['quantity']} x {case['sku']}", now,
                             state="APPROVED", approved_by=by)


def reject(store, case_id, by, note, now) -> dict:
    case = _case(store, case_id, *UNDECIDED, "APPROVED")
    by, note = _named(by, note)
    if not note:
        raise Refused("Write why it is rejected.")
    return store.update_case(case, by, "REJECTED", note, now, state="REJECTED")


def follow(store, sources, case, now) -> tuple[dict, str, int]:
    """Move an approved case along using only what ShipSidekick shows.
    Returns the case, an error text and how many new shipments there are."""
    found = orders.read(sources, case["client_id"], case["order_name"])
    if "error" in found:
        return case, found["error"], 0
    new = [row for row in found["rows"] if row["ssk_id"] not in case["known"]]
    live = [row for row in new if row["carrier_status"] != "cancelled"]
    if len(live) > 1:
        return case, "", len(live)
    row = live[0] if live else next((r for r in new if r["ssk_id"] == case["new_shipment_id"]), None)
    if row is None:
        return case, "", 0
    state = {"cancelled": "CANCELLED", "delivered": "CLOSED"}.get(
        row["carrier_status"], "SHIPPED" if row["last_movement_at"] else "CREATED")
    if (state, row["ssk_id"]) != (case["state"], case["new_shipment_id"]):
        case = store.update_case(case, "agent", state, f"ShipSidekick shipment {row['ssk_id']}", now,
                                 state=state, new_shipment_id=row["ssk_id"])
    return case, "", len(live)
