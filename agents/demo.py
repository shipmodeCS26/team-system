"""Made-up data for trying the agents without any key. Every order starts with #DEMO."""
from __future__ import annotations

from datetime import timedelta

CLIENT, CODE = "puravita", "CAP-MAGNESIUM-360"


class DemoSources:
    def __init__(self, now):
        self.now = now

    def _row(self, number, status, moved, label, suffix=""):
        ago = lambda days: None if days is None else (self.now - timedelta(days=days)).isoformat()
        return {"client_id": CLIENT, "ssk_id": f"demo-{number}{suffix}", "order_number": f"#DEMO{number}{suffix}",
                "tracking_number": f"DEMOTRACK{number}{suffix}", "carrier": "usps", "carrier_status": status,
                "label_created_at": ago(label), "shipped_at": None, "last_movement_at": ago(moved),
                "items_truncated": False, "items": [{"sku": CODE, "name": "Magnesium", "qty": 2}]}

    def _rows(self):
        return [self._row(1001, "in_transit", 11, 14), self._row(1002, "in_transit", 1, 3),
                *[self._row(1010 + n, "pre_transit", None, 8) for n in range(6)]]

    def shipments(self, ids):
        return [{"id": CLIENT, "rows": self._rows(), "truncated": False, "skipped_statuses": []}]

    def stock(self, ids):
        return [{"id": CLIENT, "truncated": False, "levels": [
            {"sku": CODE, "title": "Magnesium", "product": "", "aliases": [], "bundle": False, "available": 940,
             "committed": 12, "incoming": 0, "reserved": 0, "damaged": 0, "quality_control": 0, "safety_stock": 0,
             "locations": 1}]}]

    def sheets(self, ids):
        return [{"id": CLIENT, "as_of": f"{self.now:%d %b %Y}",
                 "rows": [{"product": "Magnesium Performance Capsules", "remaining": "980"}]}]

    def ledger(self, ids):
        day = (self.now - timedelta(days=1)).date().isoformat()
        return [{"client_id": CLIENT, "source_errors": [], "skus": [
            {"sku": "PVT001", "label": "Magnesium", "calculated": 980, "status": "REVIEW",
             "reasons": ["Not yet compared with ShipSidekick stock at the same cutoff."],
             "calculated_through": {"date": day, "moment": "end of day"}}]}]

    def incoming(self, ids, today):
        return [{"id": CLIENT, "available": True, "truncated": False, "shipments": [
            {"po": "DEMO-PO-7", "tracking": "DEMOBOX7", "flags": ["missing_boxes"],
             "lines": [{"product": "Magnesium", "expected_date": today.isoformat()}]}]}]

    def order(self, client_id, name):
        rows = [row for row in self._rows() if client_id == CLIENT and row["order_number"] == name]
        return {"orders": len(rows), "rows": rows, "truncated": False}
