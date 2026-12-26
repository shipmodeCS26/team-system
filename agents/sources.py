"""The app's existing read-only readers, behind one object so tests and the demo can replace them."""
from __future__ import annotations

import os

import inventory
import ssk_source
from incoming import read_incoming
from ledger_sources import calculate_clients
from ssk_shipments import to_row


def _on(name) -> bool:
    return os.getenv(name, "false").lower() == "true"


def _off(ids, code, text):
    return [{"id": cid, "client_id": cid, "error_code": code, "error": text} for cid in ids]


class LiveSources:
    """Obeys the same on/off switches as the pages, so switching a source off stops the agents too."""

    @staticmethod
    def _sheets(ids, read, *switches):
        if not all(map(_on, ("INVENTORY_SHEETS_ENABLED", *switches))):
            return _off(ids, "not_configured", "Google Sheets is not connected.")
        try:
            return read(ids)
        except KeyError:
            return _off(ids, "not_configured", "Google Sheets is not connected.")
        except ValueError:
            return _off(ids, "settings_invalid", "The Google Sheets settings can't be read, so no Sheet was checked.")

    @staticmethod
    def _ssk(ids, read):
        if not ssk_source.enabled():
            return _off(ids, "not_configured", ssk_source.ERRORS["not_configured"])
        refused = []
        for client_id in ids:
            key = ssk_source.api_key(client_id)
            try:
                if key:     # without one, the reader itself reports the store as not configured
                    ssk_source.prove_store(key, client_id)
            except ssk_source.SourceError as error:
                refused += _off([client_id], error.code, ssk_source.ERRORS.get(error.code, ssk_source.ERRORS["read_failed"]))
        proven = [client_id for client_id in ids if client_id not in {source["id"] for source in refused}]
        return (read(proven) if proven else []) + refused

    def shipments(self, ids):
        return self._ssk(ids, ssk_source.read_shipment_stores)

    def stock(self, ids):
        return self._ssk(ids, ssk_source.read_stores)

    def sheets(self, ids):
        return self._sheets(ids, inventory.read_dashboards)

    def ledger(self, ids):
        return self._sheets(ids, lambda ids: calculate_clients(ids, wait=True), "INVENTORY_LEDGER_ENABLED")

    def incoming(self, ids, today):
        return self._sheets(ids, lambda ids: read_incoming(ids, today))

    def order(self, client_id, name):
        """Everything ShipSidekick finds for one order name. Raises ssk_source.SourceError."""
        key = ssk_source.api_key(client_id)
        if not key or not ssk_source.enabled():
            raise ssk_source.SourceError("not_configured")
        ssk_source.prove_store(key, client_id)
        shipments, cut = ssk_source.get_all(key, "/shipments", {"search": name})
        found, orders_cut = ssk_source.get_all(key, "/orders", {"search": name, "includeArchived": "true"})
        if found and not ssk_source.belongs(found, client_id):
            raise ssk_source.SourceError("wrong_store")
        exact = [o for o in found if isinstance(o, dict) and str(o.get("name") or "").strip() == name.strip()]
        return {"orders": None if orders_cut else len(exact), "truncated": cut,
                "rows": [row for row in (to_row(raw, client_id) for raw in shipments) if row]}
