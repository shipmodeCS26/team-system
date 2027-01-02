"""Shopify order next to a No Movement shipment (#13). Pure functions, display-only flags.

Flags never change a shipment's age or exception tier. Items are compared by internal SKU using
the client's own rules; an item either side can't map makes the comparison inconclusive, never
a guessed match.
"""
from __future__ import annotations

from collections import Counter

import client_rules
import daily_orders

FLAG_TEXT = {
    "unlinked": "ShipSidekick has no order number for this shipment, so Shopify was not searched",
    "not_found": "Order not found in Shopify",
    "not_found_recent": "Not found in Shopify's last 60 days of orders (older orders need read_all_orders access)",
    "recent_match_only": "Matched in Shopify's last 60 days only; an older order could have the same name",
    "search_incomplete": "Shopify returned too many similar order names to confirm a unique match",
    "several_orders": "More than one Shopify order has this name",
    "cancelled": "Cancelled in Shopify, but a label exists",
    "refunded": "Refunded in Shopify",
    "partially_refunded": "Partially refunded in Shopify",
    "items_differ": "Items differ between the Shopify order and this shipment",
    "items_unverified": "Items could not be compared (unmapped SKU, incomplete contents, a very long order, a split shipment, or a shipment in this client's queue that could not be read)",
    "several_shipments": "More than one shipment for this order (possible reship or split)",
}


def _units(rules, items):
    """Units per internal SKU, applying the client's rules to the whole item list at once, the
    way the EOD does (a Muravai kit is tape + hose + connector across three lines). Any item the
    rules can't map makes the comparison inconclusive."""
    if rules is None:
        return Counter(), True
    if any(not isinstance(item.get("qty"), int) or isinstance(item.get("qty"), bool) for item in items):
        return Counter(), True
    result = daily_orders.shopify_usage(rules, {"items": items})
    # A rule warning (e.g. a Muravai kit whose parts don't line up) means the mapping needs
    # confirmation, even when every item was recognised.
    return Counter({k: v for k, v in result.usage.items() if v}), bool(result.unknown_items or result.flags)


def _known(items, least):
    """(the items with a whole-number quantity of at least `least`, whether anything else was in the list)."""
    if not isinstance(items, list):
        return [], True
    known = [i for i in items if isinstance(i, dict) and type(i.get("qty")) is int and i["qty"] >= least]
    return known, len(known) != len(items)


def check(client_id, shipment, orders, shipments_for_order=1, unlinked=False, complete=True, search_complete=True,
          queue_complete=True):
    if unlinked:
        return {"flags": ["unlinked"], "flag_text": [FLAG_TEXT["unlinked"]]}
    flags = []
    if not search_complete:
        flags.append("search_incomplete")  # an unchecked page could hold a duplicate: never pick one
    elif not orders:
        flags.append("not_found" if complete else "not_found_recent")
    elif len(orders) > 1:
        flags.append("several_orders")
    order = orders[0] if len(orders) == 1 and search_complete else None
    numbers = (order or {}).get("tracking_numbers") or []
    split = max(shipments_for_order, len(numbers), (order or {}).get("fulfillment_count") or 0) > 1
    # An unread or cut-off fulfillment list can hide a sibling parcel: never prove "not split" from it.
    # A cut-off ShipSidekick queue can hide a sibling label, the same as an unread fulfillment list.
    split_unknown = bool(order) and (order.get("fulfillment_count") is None or order.get("fulfillments_truncated")
                                     or not queue_complete)
    if order:
        if not complete:
            flags.append("recent_match_only")
        if order.get("cancelled_at"):
            flags.append("cancelled")
        financial = str(order.get("financial") or "").upper()
        if financial == "REFUNDED":
            flags.append("refunded")
        elif financial == "PARTIALLY_REFUNDED":
            flags.append("partially_refunded")
        rules = client_rules.package(client_id)
        ordered, unknown_a = _known(order.get("items"), 0)
        sent, unknown_b = _known(shipment.get("items"), 1)
        shopify, unmapped_a = _units(rules, [i for i in ordered if i["qty"]])
        shipped, unmapped_b = _units(rules, sent)
        # A split shipment carries only part of the order, so a whole-order comparison would be wrong.
        # Partly fulfilled: the rest of the order hasn't shipped yet, so this parcel is only part of it.
        partial = str(order.get("fulfillment") or "").upper() == "PARTIALLY_FULFILLED"
        # Refunded or edited lines: the order's current quantities no longer show what was shipped.
        changed = any(item.get("changed") for item in ordered)
        if unknown_a or unknown_b or unmapped_a or unmapped_b or not shipped or order.get("items_truncated") or split or split_unknown or partial \
                or changed \
                or shipment.get("items_truncated"):
            flags.append("items_unverified")
        elif shopify != shipped:
            # Shopify gave no fulfillment status: this parcel may be only part of the order, so no difference is claimed.
            flags.append("items_unverified" if order.get("fulfillment") == "" else "items_differ")
    # Shopify's own fulfillments also count: a sibling package may already be delivered or older
    # than the No Movement start date, so it is not in the queue.
    if split:
        flags.append("several_shipments")
    return {"flags": flags, "flag_text": [FLAG_TEXT[f] for f in flags]}
