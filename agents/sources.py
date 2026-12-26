"""The app's existing read-only readers, behind one object so tests and the demo can replace them."""
from __future__ import annotations

import inventory
import ssk_source
from incoming import read_incoming
from ledger_sources import calculate_clients
from ssk_shipments import to_row


class LiveSources:
    @staticmethod
    def _sheets(ids, read):
        try:
            return read(ids)
        except (KeyError, ValueError):   # the Sheet settings are missing or not valid JSON
            return [{"id": cid, "client_id": cid, "error_code": "not_configured",
                     "error": "Google Sheets is not connected."} for cid in ids]

    def shipments(self, ids):
        return ssk_source.read_shipment_stores(ids)

    def stock(self, ids):
        return ssk_source.read_stores(ids)

    def sheets(self, ids):
        return self._sheets(ids, inventory.read_dashboards)

    def ledger(self, ids):
        return self._sheets(ids, calculate_clients)

    def incoming(self, ids, today):
        return self._sheets(ids, lambda ids: read_incoming(ids, today))

    def order(self, client_id, name):
        """Everything ShipSidekick finds for one order name. Raises ssk_source.SourceError."""
        key = ssk_source.api_key(client_id)
        if not key:
            raise ssk_source.SourceError("not_configured")
        shipments, cut = ssk_source.get_all(key, "/shipments", {"search": name})
        found, orders_cut = ssk_source.get_all(key, "/orders", {"search": name, "includeArchived": "true"})
        exact = [o for o in found if isinstance(o, dict) and str(o.get("name") or "").strip() == name.strip()]
        return {"orders": None if orders_cut else len(exact), "truncated": cut,
                "rows": [row for row in (to_row(raw, client_id) for raw in shipments) if row]}
