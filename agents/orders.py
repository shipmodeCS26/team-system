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


def related(name: str, other: str | None) -> bool:
    """The order itself and names built on it ("#1001-R"), never a longer number ("#10012")."""
    base = name.strip().lstrip("#").lower()
    return bool(base) and re.match(re.escape(base) + r"(?![0-9])", (other or "").strip().lstrip("#").lower()) is not None


def read(sources, client_id: str, name: str) -> dict:
    """{"error"} or {"orders", "complete", "rows"}: every shipment related to this order name."""
    try:
        found = sources.order(client_id, name)
    except SourceError as error:
        return {"error": ERRORS.get(error.code, ERRORS["read_failed"])}
    return {"orders": found["orders"], "complete": not found["truncated"],
            "rows": [row for row in found["rows"] if related(name, row["order_number"])]}


def lookup(store, sources, client_id: str, name: str, now) -> dict:
    found = read(sources, client_id, name)
    if "error" in found:
        return {"facts": [], "note": found["error"]}
    live = [row for row in found["rows"] if row["carrier_status"] != "cancelled"]
    if not live:
        return {"facts": [], "note": "ShipSidekick's search showed no active shipment with this order name. That is "
                                     "not proof that nothing shipped: check the order in ShipSidekick."}
    facts = []
    for number, row in enumerate(live, start=1):
        words, scan = STATUS_WORDS.get(row["carrier_status"]), row["last_movement_at"]
        proven = found["complete"] and found["orders"] == 1 and words and (scan or row["carrier_status"] == "pre_transit")
        part = f" (shipment {number} of {len(live)})" if len(live) > 1 else ""
        statement = (f"Order {row['order_number']}{part}: carrier status is {words or 'unknown'}, "
                     + (f"last carrier scan {eastern(scan)}, " if scan else "no carrier scan yet, ")
                     + f"{row['carrier'].upper()} tracking {row['tracking_number']}, checked {eastern(now)}")
        status = "VERIFIED" if proven else "REVIEW"
        fact_id = store.add_fact(client_id, "order", f"{row['order_number']}/{row['ssk_id']}", statement, status,
                                 "ShipSidekick shipments", now, now + FRESH)
        facts.append({"id": fact_id, "status": status, "statement": statement, "shipment_id": row["ssk_id"],
                      "items": row["items"]})
    voided = len(found["rows"]) - len(live)
    return {"facts": facts, "note": f"{voided} voided label(s) left out." if voided else ""}
