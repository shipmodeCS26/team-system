"""One order's shipments, turned into facts a reply may quote."""
from __future__ import annotations

import re
from datetime import timedelta
from zoneinfo import ZoneInfo

from ssk_source import ERRORS, SourceError
from tracking import parse_date

ET = ZoneInfo("America/New_York")
FRESH = timedelta(hours=2)
STATUS_WORDS = {"pre_transit": "label created, not yet scanned by the carrier", "in_transit": "in transit",
                "out_for_delivery": "out for delivery", "available_for_pickup": "available for pickup",
                "delivered": "delivered", "return_to_sender": "being returned to sender",
                "failure": "a delivery problem"}


def eastern(value, time=True) -> str:
    at = parse_date(value).astimezone(ET)
    day = f"{at:%b} {at.day}, {at.year}"
    return f"{day} at {at.hour % 12 or 12}:{at:%M} {at:%p} ET" if time else day


def base(name: str) -> str:
    return name.strip().lstrip("#").lower()


def related(name: str, other: str | None) -> bool:
    """The order itself, names built around it ("#1001-R", "RESHIP #1001"), and a shipment with no order name.
    Never a longer number ("#10012"). A false match only asks a person; a missed one could mean a duplicate."""
    if not (other or "").strip():
        return True
    return bool(base(name)) and re.search(rf"(?<![0-9]){re.escape(base(name))}(?![0-9])", other.lower()) is not None


def read(sources, client_id: str, name: str) -> dict:
    """{"error"} or {"orders", "complete", "rows"}: every shipment related to this order name."""
    try:
        found = sources.order(client_id, name)
    except SourceError as error:
        return {"error": ERRORS.get(error.code, ERRORS["read_failed"])}
    return {"orders": found["orders"], "complete": not found["truncated"],
            "rows": [row for row in found["rows"] if related(name, row["order_number"])]}


def _doubts(row) -> list[str]:
    """Why one shipment's record can't be quoted as it stands."""
    scan, state = row["last_movement_at"], row["carrier_status"]
    return [text for wrong, text in (
        (state not in STATUS_WORDS, "the carrier status is unknown"),
        (not scan and state != "pre_transit", "there is no carrier scan"),
        (scan and state == "pre_transit", "it has a scan but the status says it was not scanned"),
        (not row["tracking_number"], "there is no tracking number"),
        (row.get("label_count", 0) > 1, f"it has {row.get('label_count')} boxes with their own labels; only one is shown"),
        (row.get("is_return"), "it is a return shipment"),
        (row.get("void_pending"), "a request to void the label is pending"),
        (not row["order_number"], "it has no order name")) if wrong]


def lookup(store, sources, client_id: str, name: str, now) -> dict:
    found = read(sources, client_id, name)
    if "error" in found:
        return {"facts": [], "note": found["error"]}
    live = [row for row in found["rows"] if row["carrier_status"] != "cancelled"]
    subject = "#" + base(name)
    if not live:
        text = ("ShipSidekick's search showed no active shipment with this order name. That is not proof that nothing "
                "shipped: check the order in ShipSidekick.")
        store.add_fact(client_id, "order", f"{subject}/none", text, "REVIEW", "ShipSidekick shipments", now, now + FRESH)
        return {"facts": [], "note": text}
    facts, notes = [], []
    if not found["complete"]:
        notes.append("ShipSidekick did not return the whole list.")
    if found["orders"] != 1:
        notes.append("ShipSidekick did not show exactly one order with this name.")
    for number, row in enumerate(live, start=1):
        words, scan, doubts = STATUS_WORDS.get(row["carrier_status"]), row["last_movement_at"], _doubts(row)
        part = f" (shipment {number} of {len(live)})" if len(live) > 1 else ""
        boxes = f" in {row['label_count']} boxes" if row.get("label_count", 0) > 1 else ""
        statement = (f"Order {row['order_number'] or name}{part}{boxes}: carrier status is {words or 'unknown'}, "
                     + (f"last carrier scan {eastern(scan)}, " if scan else "no carrier scan yet, ")
                     + f"{row['carrier'].upper()} tracking {row['tracking_number'] or 'not given'}, checked {eastern(now)}")
        status = "REVIEW" if doubts or notes else "VERIFIED"
        fact_id = store.add_fact(client_id, "order", f"{subject}/{row['ssk_id']}", statement, status,
                                 "ShipSidekick shipments", now, now + FRESH)
        facts.append({"id": fact_id, "status": status, "statement": statement, "shipment_id": row["ssk_id"],
                      "items": row["items"], **({"doubts": doubts} if doubts else {})})
    voided = len(found["rows"]) - len(live)
    if voided:
        notes.append(f"{voided} voided label(s) left out.")
    return {"facts": facts, "note": " ".join(notes)}
