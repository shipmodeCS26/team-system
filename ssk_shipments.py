"""ShipSidekick shipments -> No Movement queue rows (Issue #17).

Pure mapping. Only the fields the queue needs are copied; return and ship-to
addresses, prices and label files are never read into a row, so they cannot
reach the browser, the CSV export or the logs. Line items keep only SKU,
product name and quantity (for the Shopify order cross-check, #13). Field names come
from staging's read-only field probe of real Muravai shipments (6 Oct 2026).
"""
from __future__ import annotations

import sys
from datetime import timedelta

import item_lines
from tracking import STATUS, is_physical, parse_date, utcnow


EVENTS_KEPT = 15  # the detail view's scan history; older scans never change the movement clock


def status(value):
    """ShipSidekick writes "pre-transit"; the queue uses "pre_transit". Anything unrecognised is unknown."""
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    return text if text in STATUS else "unknown"


def _date(value, now):
    try:
        stamp = parse_date(value)
    except (TypeError, ValueError):
        return None
    return stamp if stamp and stamp <= now + timedelta(minutes=5) else None


def _dict(value):
    return value if isinstance(value, dict) else {}


def to_row(shipment, client_id, now=None):
    now = now or utcnow()
    if not isinstance(shipment, dict):
        return None
    tracker = _dict(shipment.get("tracker"))
    events = []
    for detail in tracker.get("trackingDetails") or []:
        if not isinstance(detail, dict):
            continue
        at = _date(detail.get("createdAt"), now)
        if not at:
            continue
        state = status(detail.get("status"))
        description = str(detail.get("message") or detail.get("statusDetail") or state)[:200]
        description = sys.intern(description)  # the same few scan texts repeat on thousands of shipments
        events.append({"at": at.isoformat(), "status": state, "description": description,
                       "movement": is_physical(state, description)})
    events.sort(key=lambda e: e["at"])
    movement = [e["at"] for e in events if e["movement"]]
    packages = shipment.get("packages")
    items_incomplete = not isinstance(packages, list) or not packages  # contents not known: never compared (#127)
    packages = [] if items_incomplete else packages
    labels = [_date(_dict(p.get("shippingLabel")).get("createdAt"), now) for p in packages if isinstance(p, dict)]
    labels = [d for d in labels if d] or [d for d in [_date(shipment.get("createdAt"), now)] if d]
    received = _date(shipment.get("updatedAt"), now)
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
            shown = tuple(text.strip()[:item_lines.LONGEST] if isinstance(text, str) else "" for text in (sku, name))
            # Items that only look alike once shortened or left blank are never added together.
            item = items.setdefault(shown if exact else repr((sku, name)), {"sku": shown[0], "name": shown[1], "qty": 0})
            # One unusable quantity leaves the whole item without a number: a net or partial amount would look real.
            item["qty"] = item["qty"] + qty if counts and item["qty"] is not None else None
    carrier_status = "cancelled" if shipment.get("voidStatus") else status(tracker.get("status"))
    url = str(tracker.get("trackingUrl") or "")
    return {
        "client_id": client_id,
        "ssk_id": str(shipment.get("id") or "")[:64],
        "order_number": str(_dict(shipment.get("order")).get("name") or "")[:100] or None,
        "tracking_number": str(shipment.get("trackingCode") or tracker.get("trackingCode") or "")[:120],
        "carrier": str(tracker.get("carrierCode") or _dict(shipment.get("carrierAccount")).get("carrierCode")
                       or "unknown").lower()[:40],
        "fulfillment_status": "In carrier network" if movement else "Label created",
        "carrier_status": carrier_status,
        "shipped_at": None,
        "label_created_at": min(labels).isoformat() if labels else None,
        "last_movement_at": max(movement) if movement else None,
        "last_received_at": received.isoformat() if received else None,
        "tracking_url": url[:500] if url.startswith("https://") else None,
        "source": "ShipSidekick API",
        "case_status": "open",
        "notes": "",
        "events": events[-EVENTS_KEPT:],
        "items_truncated": items_incomplete,
        "items": list(items.values()),  # all of them: a cut list would make a false "items differ"
    }
