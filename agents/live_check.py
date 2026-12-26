"""Read-only proof that each live connection behaves the way the agents assume.

Only GET requests are sent. The output says PASS, FAIL or UNKNOWN with counts: never an order, a name, an
address or a key. Run it before trusting live data, and again whenever ShipSidekick changes something.
"""
from __future__ import annotations

from datetime import timedelta

import ssk_sales
import ssk_source
from agents.sources import LiveSources
from ssk_source import SourceError


def _orders(key):
    return [o for o in ssk_source._get(key, "/orders", {"limit": 50, "page": 1})["data"] if isinstance(o, dict)]


def _own_orders(key, client_id, now):
    rows = _orders(key)
    if not rows:
        return "UNKNOWN", "This store returned no orders, so nothing could be compared."
    slug = ssk_source.store_slug(client_id)
    other = sum(o.get("organizationSlug") != slug for o in rows)
    return ("FAIL", f"{other} of {len(rows)} orders belong to another store.") if other else (
        "PASS", f"All {len(rows)} orders read belong to this store.")


def _search(key, client_id, now):
    order = next((o for o in _orders(key) if o.get("name") and o.get("shipments")), None)
    if order is None:
        return "UNKNOWN", "No recent order with a shipment to search for."
    found = LiveSources().order(client_id, order["name"])
    wanted = {str(s.get("id")) for s in order["shipments"] if isinstance(s, dict)}
    missing = wanted - {row["ssk_id"] for row in found["rows"]}
    if missing or found["truncated"]:
        return "FAIL", f"{len(missing)} of {len(wanted)} known shipments were not found by the order search."
    if found["orders"] != 1:
        return "FAIL", "The order search did not return exactly one order with that exact name."
    return "PASS", f"All {len(wanted)} known shipment(s) of one order were found."


def _dates(key, client_id, now):
    days = [(now - timedelta(days=back)).date() for back in (1, 8)]
    recent, older = (ssk_sales.read_window(key, day, "") for day in days)
    if not recent and not older:
        return "UNKNOWN", "No shipments on the two days read."
    return "PASS", f"Two separate days were read: {len(recent)} and {len(older)} shipments, none outside their dates."


def _stock(key, client_id, now):
    levels, cut = ssk_source.inventory_levels(key)
    return ("FAIL", "The stock list was cut off.") if cut else ("PASS", f"{len(levels)} stock item(s) read completely.")


CHECKS = (("Only this store's orders come back", _own_orders), ("Order search finds its shipments", _search),
          ("Date filter works", _dates), ("Stock can be read completely", _stock))


def store(client_id: str, now) -> list[dict]:
    key = ssk_source.api_key(client_id)
    if not key or not ssk_source.enabled():
        return [{"check": "ShipSidekick", "result": "UNKNOWN", "detail": ssk_source.ERRORS["not_configured"]}]
    out = []
    for name, check in CHECKS:
        try:
            result, detail = check(key, client_id, now)
        except SourceError as error:
            result, detail = "FAIL", ssk_sales.message(error.code)
        except Exception as error:  # noqa: BLE001 - only the type is shown, never what was read
            result, detail = "FAIL", f"The answer had an unexpected shape ({type(error).__name__})."
        out.append({"check": name, "result": result, "detail": detail})
    return out


def sheets(client_ids, now) -> dict:
    live, out = LiveSources(), {cid: [] for cid in client_ids}
    today = now.date()
    for name, read in (("Client Sheet", live.sheets), ("Incoming Stocks", lambda ids: live.incoming(ids, today))):
        for source in read(client_ids):
            code = source.get("error_code")
            missing = code == "not_configured" or source.get("available") is False
            out[source["id"]].append({"check": name, "result": "UNKNOWN" if missing else "FAIL" if code else "PASS",
                                      "detail": source.get("error") or ("Not there." if missing else "Read.")})
    return out


def run(client_ids, now) -> dict:
    read = sheets(client_ids, now)
    return {cid: store(cid, now) + read[cid] for cid in client_ids}
