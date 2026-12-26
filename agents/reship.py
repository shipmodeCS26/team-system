"""Reship desk: gathers the evidence for one reship and stops at a person.

Only one open case can exist per original shipment and item (a database rule). Nothing here creates a
shipment. A person approves on the My Day page and creates it in ShipSidekick; the case then follows
the real shipment ShipSidekick shows.
"""
from __future__ import annotations

import sqlite3
from datetime import timedelta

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
CONFIRMED_FOR = timedelta(hours=24)   # an older confirmation has to be made again
SCANNED = ("in_transit", "out_for_delivery", "available_for_pickup", "delivered", "return_to_sender")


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


def confirm(store, case_id, kind, by, note, now, covers=None) -> dict:
    """A person says what they checked. Only the signed-in page calls this. `covers`: the other shipments
    the page showed; if the list changed since, the confirmation is refused."""
    case = _case(store, case_id, *UNDECIDED)
    by, note = _named(by, note)
    if kind not in CONFIRMATIONS:
        raise Refused("Unknown confirmation.")
    if not note:
        raise Refused("Write what you saw.")
    if kind == "other_shipments" and covers is not None and sorted(covers) != case["others"]:
        raise Refused("The other shipments changed since you opened the page. Look at them again.")
    entry = {"by": by, "note": note, "at": stamp(now), "covers": case["others"]}
    return store.update_case(case, by, "CONFIRMED", f"{CONFIRMATIONS[kind]}: {note}", now,
                             confirmations={**case["confirmations"], kind: entry})


def _describe(row) -> str:
    items = ", ".join(f"{item['qty']} x {item['sku'] or item['name']}" for item in row["items"]) or "no items listed"
    return (f"{row['order_number'] or 'no order name'} ({row['carrier_status'].replace('_', ' ')}, tracking "
            f"{row['tracking_number'] or 'none'}, {items}{', return label' if row.get('is_return') else ''})")


def _reason_check(case, row, now) -> tuple[str, str]:
    """Does the carrier's record allow this reason? PASS, STOP, BLOCK, WARN, or ASK for proof."""
    view, reason, status = classify(row, now), case["reason"], row["carrier_status"]
    since = f"{view['days']} calendar day(s) since {view['anchor_source'].lower()}" if view["days"] is not None else "no dates"
    age = f"{view['reason']}; {since}."
    words = status.replace("_", " ")
    if row.get("void_pending"):
        return "BLOCK", "A request to void the original label is still pending. Wait for the result."
    if reason == "never_shipped":
        if row["last_movement_at"] or status in SCANNED:
            return "BLOCK", (f"The carrier has it ({words}), so 'never shipped' is not right. Reject this and open it "
                             "again with the right reason.")
        if status not in ("pre_transit", "cancelled"):
            return "ASK", f"The carrier status is {words}. Record what proves the parcel never left."
    if reason == "lost":
        if status == "cancelled":
            return "BLOCK", "The original label was voided, so it was not lost. Reject this and use 'never shipped'."
        if status == "delivered":
            return "ASK", "The carrier says delivered. Record what proves it was not received."
        if status == "return_to_sender":
            return "ASK", "The parcel is coming back, not lost. Record why a reship is still needed now."
        if view["tier"] == "data_gap" or status not in orders.STATUS_WORDS:
            return "ASK", f"The carrier record is not clear ({age}) Record what proves it is lost."
        if view["tier"] == "monitoring":
            return "STOP", f"Too early to call this lost. {age}"
    if reason in NEEDS_EVIDENCE and status != "delivered":
        return "WARN", f"The carrier does not show this as delivered ({words}). {age}"
    return "PASS", age


def _evaluate(sources, case, now) -> tuple[list[dict], list[str], list[str], str]:
    checks = []

    def add(name, state, detail):
        checks.append({"name": name, "state": state, "detail": detail})

    def ask(kind, detail=""):
        given = case["confirmations"].get(kind)
        if given and given["at"] > stamp(now - CONFIRMED_FOR):
            add(kind, "PASS", f"{given['by']}: {given['note']}")
        else:
            add(kind, "ASK", (detail or CONFIRMATIONS[kind]) + (" The last confirmation is more than a day old."
                                                               if given else ""))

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

    result, detail = _reason_check(case, original, now)
    if result == "ASK":
        ask("evidence", detail)
    else:
        add("original", result, detail)

    live = [row for row in rows if row["ssk_id"] != case["shipment_id"] and row["carrier_status"] != "cancelled"]
    others = sorted(row["ssk_id"] for row in live)
    if others:
        named = f"{len(others)} other active shipment(s): {'; '.join(map(_describe, live))}. "
        if set(others) <= set(case["confirmations"].get("other_shipments", {}).get("covers", [])):
            ask("other_shipments", named + "Check them before going on.")
        else:
            add("other_shipments", "ASK", named + "One may already be the reship. Check them before going on.")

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
    state = ("NOT_NEEDED" if result == "STOP" else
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


def reject(store, sources, case_id, by, note, now) -> dict:
    case = _case(store, case_id, *UNDECIDED, "APPROVED")
    by, note = _named(by, note)
    if not note:
        raise Refused("Write why it is rejected.")
    if case["state"] == "APPROVED":     # it may have been created a minute ago
        seen = follow(store, sources, case, now)
        case = seen["case"]
        if seen["error"]:
            raise Refused("ShipSidekick could not be checked for an existing reship, so this can't be rejected yet. "
                          + seen["error"])
        if case["state"] != "APPROVED" or seen["duplicates"]:
            raise Refused("The reship already exists in ShipSidekick. Void it there first; this case will then come back.")
    return store.update_case(case, by, "REJECTED", note, now, state="REJECTED")


def follow(store, sources, case, now) -> dict:
    """Move an approved case along using only what ShipSidekick shows. Returns {"case", "error",
    "duplicates": how many matching new shipments when more than one, "unclear": what a person must look at}."""
    out = {"case": case, "error": "", "duplicates": 0, "unclear": ""}
    found = orders.read(sources, case["client_id"], case["order_name"])
    if "error" in found or not found["complete"]:
        return {**out, "error": found.get("error") or "ShipSidekick did not return the whole shipment list."}
    claimed, matching, other = store.claimed(case), [], []
    for row in found["rows"]:
        if row["ssk_id"] in case["known"] or row.get("is_return"):
            continue
        if row["ssk_id"] == case["new_shipment_id"]:
            matching.append(row)
        elif row["carrier_status"] != "cancelled":
            units = sum(item["qty"] for item in row["items"] if item["sku"].upper() == case["sku"])
            if not row.get("items_truncated") and units - claimed.get(row["ssk_id"], 0) >= case["quantity"]:
                matching.append(row)
            elif row["ssk_id"] not in claimed:
                other.append(row)
    live = [row for row in matching if row["carrier_status"] != "cancelled"]
    if other:
        out["unclear"] = "; ".join(map(_describe, other)) + ". It does not match the approved item and quantity."
    if len(live) > 1:
        return {**out, "duplicates": len(live)}
    if not live:
        if case["new_shipment_id"] and matching:
            detail = "The reship's label was voided, so nothing is on its way. Check it again and approve it again, or reject it."
            out["case"] = store.update_case(
                case, "agent", "VOIDED", f"ShipSidekick shipment {case['new_shipment_id']}", now, state="NEEDS_INFO",
                approved_by=None, new_shipment_id=None, confirmations={},
                checks=[{"name": "voided", "state": "BLOCK", "detail": detail}])
        elif case["new_shipment_id"]:
            out["unclear"] = "ShipSidekick no longer shows the reship it showed before. " + out["unclear"]
        return out
    row = live[0]
    state = "CLOSED" if row["carrier_status"] == "delivered" else "SHIPPED" if row["last_movement_at"] else "CREATED"
    if (state, row["ssk_id"]) != (case["state"], case["new_shipment_id"]):
        out["case"] = store.update_case(case, "agent", state, f"ShipSidekick shipment {row['ssk_id']}", now,
                                        state=state, new_shipment_id=row["ssk_id"])
    return out
