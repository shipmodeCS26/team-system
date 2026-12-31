"""ShipSidekick shipments -> No Movement queue rows (Issue #17).

Pure mapping. Only the fields the queue needs are copied; return and ship-to
addresses, prices and label files are never read into a row, so they cannot
reach the browser, the CSV export or the logs. Line items keep only SKU,
product name and quantity (for the Shopify order cross-check, #13). Field names come
from staging's read-only field probe of real Muravai shipments (6 Oct 2026).

A value that isn't in its expected form is never turned into text (#132). `unread` on a row names what could not
be read: "id", "order", "void", "scans" or "dates".
"""
from __future__ import annotations

import sys
from collections import Counter
from datetime import timedelta

import item_lines
from source_values import BAD, field, first, identity, number, obj, stamp, text
from tracking import STATUS, is_physical, utcnow


EVENTS_KEPT = 15  # the detail view's scan history; older scans never change the movement clock
ORDER_LONGEST, TRACKING_LONGEST = 100, 120
UNREAD = ("id", "order", "void", "scans", "dates")
SCAN_UNREAD = "Scan text could not be read"


def status(value):
    """ShipSidekick writes "pre-transit"; the queue uses "pre_transit". Anything unrecognised is unknown."""
    value = text(value)
    word = "" if value is None or value is BAD else value.strip().lower().replace("-", "_").replace(" ", "_")
    return word if word in STATUS else "unknown"


def _past(when, now):
    """`when` from stamp(), or None when it is missing, unreadable or still to come."""
    return when if when is not None and when is not BAD and when <= now + timedelta(minutes=5) else None


def _dict(value):
    return value if isinstance(value, dict) else {}


def void_state(value):
    """True for a voided label, False for one that isn't, BAD when it can't be told (#132)."""
    if value is None or isinstance(value, str):
        return bool(value)
    return BAD


def _events(details, now):
    """(the scans with a usable date, whether anything in the history could not be read)."""
    if details is None:
        return [], False
    if not isinstance(details, list):
        return [], True
    events, unread = [], False
    for detail in details:
        if not isinstance(detail, dict):
            unread = True
            continue
        when, state = stamp(detail.get("createdAt")), text(detail.get("status"))
        words = first(text(detail.get("message")), text(detail.get("statusDetail")))
        unread = unread or BAD in (when, state, words)
        at = _past(when, now)
        if not at:
            continue
        state = status(state)
        description = SCAN_UNREAD if words is BAD else (words or state)[:200]
        description = sys.intern(description)  # the same few scan texts repeat on thousands of shipments
        # Words that can't be read could say the scan was only electronic: never counted as movement.
        events.append({"at": at.isoformat(), "status": state, "description": description,
                       "movement": words is not BAD and is_physical(state, description)})
    events.sort(key=lambda e: e["at"])
    return events, unread


def to_row(shipment, client_id, now=None):
    now = now or utcnow()
    if not isinstance(shipment, dict):
        return None
    tracker = obj(shipment.get("tracker"))
    events, scans_unread = _events(field(tracker, "trackingDetails"), now)
    movement = [e["at"] for e in events if e["movement"]]
    packages = shipment.get("packages")
    items_incomplete = not isinstance(packages, list) or not packages  # contents not known: never compared (#127)
    packages = [] if items_incomplete else packages
    found = [stamp(field(obj(p.get("shippingLabel")), "createdAt")) for p in packages if isinstance(p, dict)]
    dates_unread = BAD in found  # not replaced by the shipment's own date, which could make it look older
    labels = [d for d in (_past(when, now) for when in found) if d]
    if not labels and not dates_unread:
        created = stamp(shipment.get("createdAt"))
        dates_unread = created is BAD
        labels = [d for d in [_past(created, now)] if d]
    updated = stamp(shipment.get("updatedAt"))
    dates_unread = dates_unread or updated is BAD
    received = _past(updated, now)
    items = {}
    for package in packages:
        lines = _dict(package).get("lineItems")
        if not isinstance(lines, list) or not lines:
            items_incomplete = True  # never hidden behind another package's items
            continue
        for line in lines:
            if not isinstance(line, dict):
                items_incomplete = True
                continue
            qty, variant = line.get("quantity"), line.get("productVariant")
            product = _dict(variant).get("product")
            readable = all(part is None or isinstance(part, dict) for part in (variant, product))
            sku, name = _dict(variant).get("sku"), _dict(product).get("name")
            if name is None or name == "":  # not {} or 0: a malformed name is never replaced by the title
                name = _dict(variant).get("title")
            unnamed = name is None or name == ""
            exact = readable and item_lines.exact("Unnamed item" if unnamed else name, sku) is not None
            counts = type(qty) is int and qty > 0  # not True, 1.0 or "1"
            if not exact or not counts:
                items_incomplete = True  # not this item's whole name and code (#123), or no usable quantity (#127)
            # Only real text is kept: an object or list here could carry an address or a note to the browser.
            shown = tuple(part.strip()[:item_lines.LONGEST] if isinstance(part, str) else "" for part in (sku, name))
            # Items that only look alike once shortened or left blank are never added together.
            item = items.setdefault(shown if exact else repr((sku, name)), {"sku": shown[0], "name": shown[1], "qty": 0})
            # One unusable quantity leaves the whole item without a number: a net or partial amount would look real.
            item["qty"] = item["qty"] + qty if counts and item["qty"] is not None else None
    ssk_id, void = identity(shipment.get("id")), void_state(shipment.get("voidStatus"))
    order = number(field(obj(shipment.get("order")), "name"), ORDER_LONGEST)
    code = first(number(shipment.get("trackingCode"), TRACKING_LONGEST), number(field(tracker, "trackingCode"), TRACKING_LONGEST))
    carrier = first(text(field(tracker, "carrierCode")), text(field(obj(shipment.get("carrierAccount")), "carrierCode")))
    url = text(field(tracker, "trackingUrl"))
    unread = {"id": ssk_id is None or ssk_id is BAD, "order": order is BAD, "void": void is BAD, "scans": scans_unread, "dates": dates_unread}
    return {
        "client_id": client_id,
        "ssk_id": None if unread["id"] else ssk_id,
        "unread": tuple(name for name in UNREAD if unread[name]),
        "order_number": None if order is BAD else order,
        "tracking_number": "" if code is None or code is BAD else code,
        "carrier": "unknown" if carrier is None or carrier is BAD else carrier.lower()[:40],
        "fulfillment_status": "In carrier network" if movement else "Label created",
        "carrier_status": "unknown" if void is BAD else "cancelled" if void else status(field(tracker, "status")),
        "shipped_at": None,
        "label_created_at": min(labels).isoformat() if labels else None,
        "last_movement_at": max(movement) if movement else None,
        "last_received_at": received.isoformat() if received else None,
        "tracking_url": url[:500] if isinstance(url, str) and url.startswith("https://") else None,
        "source": "ShipSidekick API",
        "case_status": "open",
        "notes": "",
        "events": events[-EVENTS_KEPT:],
        "items_truncated": items_incomplete,
        "items": list(items.values()),  # all of them: a cut list would make a false "items differ"
    }


def combine(copies):
    """One row for one shipment sent more than once in a read. The last copy is not proof that an earlier one was
    corrected, so whatever any copy leaves unread, or two copies disagree on, stays unread until a new read (#132).
    The scans and tracking status are the last copy's: they can move on while the pages are being read."""
    last = copies[-1]
    if all(row == last for row in copies):
        return last
    differ = lambda value: len({value(row) for row in copies}) > 1
    unread = {kind for row in copies for kind in row["unread"]}
    unread |= {kind for kind, value in (("order", lambda r: r["order_number"]), ("void", lambda r: r["carrier_status"] == "cancelled"),
                                        ("dates", lambda r: r["label_created_at"])) if differ(value)}
    received = [row["last_received_at"] for row in copies]
    row = {**last, "unread": tuple(kind for kind in UNREAD if kind in unread),
           "last_received_at": None if None in received else max(received)}
    if "order" in unread:
        row["order_number"] = None
    if "void" in unread:
        row["carrier_status"] = "unknown"
    if differ(lambda r: r["label_created_at"]):
        row["label_created_at"] = None  # either date could leave the shipment out as an old order
    contents = [Counter((i["sku"], i["name"], i["qty"]) for i in r["items"]) for r in copies]
    if any(r["items_truncated"] for r in copies) or any(c != contents[0] for c in contents):
        agreed = contents[0]
        for other in contents[1:]:
            agreed = agreed & other
        doubtful = {(sku, name) for c in contents for sku, name, _ in c - agreed}
        row["items_truncated"] = True
        row["items"] = [{"sku": sku, "name": name, "qty": qty} for sku, name, qty in
                        [*agreed.elements(), *((sku, name, None) for sku, name in sorted(doubtful))]]
    return row
