"""Issue #85 A0: inbound check queue proposal. Synthetic values only (PO-SYN, TRACK-*)."""
import base64
import json
import logging
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import app as app_module
import inbound_policy
import inbound_queue as q
from incoming import parse_incoming

UNSET = {"state": "UNSET", "error": None}
POLICY = {"holidays": UNSET, "owner": {"state": "UNSET", "map": {}, "error": None}, "escalation": UNSET, "max_age": UNSET}
MON = date(2026, 12, 21)  # a Monday


def line(row, po="PO-SYN", tracking="", product="Sample", eta="12/23/2026", status="", received_date="", sku="SKU-1"):
    return {"po": po, "tracking": tracking, "product": product, "sku": sku, "expected_date": eta,
            "status": status, "received_date": received_date, "_row": row}


def shipment(lines):
    return {"po": lines[0]["po"] or "No PO", "tracking": lines[0]["tracking"], "lines": lines}


def policy(**changes):
    return {**POLICY, **changes}


class CadenceTests(unittest.TestCase):
    def test_two_business_days_before_on_and_after_eta_across_a_weekend(self):
        eta = date(2026, 12, 28)  # Monday; two business days before is Thursday Dec 24
        cases = [(date(2026, 12, 23), "UPCOMING"), (date(2026, 12, 24), "REVIEW_DUE"), (date(2026, 12, 26), "REVIEW_DUE"),
                 (eta, "REVIEW_DUE"), (date(2026, 12, 29), "PAST_ETA")]
        for today, state in cases:
            with self.subTest(today=today):
                result = q.schedule(eta, today, POLICY)
                self.assertEqual(result["state"], state)
                self.assertEqual(result["first_review_on"], "2026-12-24")
        self.assertEqual(q.schedule(eta, date(2026, 12, 30), POLICY)["review_on"], "2026-12-30")  # then daily

    def test_unset_calendar_dates_are_visibly_provisional(self):
        self.assertEqual(q.schedule(date(2026, 12, 28), MON, POLICY)["dates_note"], q.UNCHECKED_DATES)

    def test_a_listed_holiday_is_skipped_and_past_coverage_is_calendar_missing(self):
        calendar = {"state": "SET", "through": date(2026, 12, 31), "dates": frozenset({date(2026, 12, 24)}), "error": None}
        result = q.schedule(date(2026, 12, 28), MON, policy(holidays=calendar))
        self.assertEqual(result["first_review_on"], "2026-12-23")
        self.assertIsNone(result["dates_note"])
        missing = q.schedule(date(2027, 1, 4), MON, policy(holidays=calendar))
        self.assertEqual(missing["state"], "BLOCKED")
        self.assertIn("CALENDAR_MISSING", missing["reasons"][0])
        self.assertNotIn("review_on", missing)

    def test_missing_eta_is_blocked(self):
        self.assertEqual(q.schedule(None, MON, POLICY)["state"], "BLOCKED")


class IdentityTests(unittest.TestCase):
    def items(self, shipments):
        return q.items_for("onset", "Onset", shipments, MON, POLICY)

    def test_two_tracking_numbers_under_one_po_are_two_items(self):
        items = self.items([shipment([line(2, tracking="TRACK-A")]), shipment([line(3, tracking="TRACK-B")])])
        self.assertEqual([i["key"] for i in items], ["onset|PO-SYN|TRACK-A", "onset|PO-SYN|TRACK-B"])
        self.assertFalse(any(i["provisional"] for i in items))

    def test_missing_tracking_rows_are_never_collapsed(self):
        # The reader groups blank-tracking rows of one PO; the queue splits them back per row.
        parsed = parse_incoming({"po": [["PO-SYN"]] * 3, "tracking": [[""]] * 3, "product": [["A"], ["B"], ["C"]],
                                 "sku": [["SKU-1"]] * 3, "units": [["1"]] * 3, "status": [[""]] * 3,
                                 "treatment": [[""]] * 3, "boxes_expected": [[""]] * 3, "boxes_received": [[""]] * 3,
                                 "units_received": [[""]] * 3, "received_date": [[""]] * 3, "where": [[""]] * 3,
                                 "expected_date": [["12/23/2026"]] * 3}, MON)
        items = self.items(parsed["shipments"])
        self.assertEqual([i["key"] for i in items], ["onset|PO-SYN|row:2", "onset|PO-SYN|row:3", "onset|PO-SYN|row:4"])
        self.assertTrue(all(i["provisional"] for i in items))

    def test_missing_po_is_blocked_and_never_invented(self):
        items = self.items([shipment([line(5, po="", tracking="TRACK-A")])])
        self.assertEqual((items[0]["state"], items[0]["po"], items[0]["key"]), ("BLOCKED", "", "onset|row:5"))

    def test_duplicate_po_tracking_and_product_rows_are_both_shown_for_review(self):
        items = self.items([shipment([line(2, tracking="TRACK-A"), line(3, tracking="TRACK-A")])])
        self.assertEqual([(i["state"], i["rows"]) for i in items], [("COLLISION_REVIEW", [2]), ("COLLISION_REVIEW", [3])])

    def test_different_products_in_one_tracked_shipment_are_one_item(self):
        items = self.items([shipment([line(2, tracking="TRACK-A"), line(3, tracking="TRACK-A", product="Other", sku="SKU-2")])])
        self.assertEqual([(i["key"], i["rows"]) for i in items], [("onset|PO-SYN|TRACK-A", [2, 3])])

    def test_received_note_does_not_close_the_item(self):
        item = self.items([shipment([line(2, tracking="TRACK-A", eta="12/18/2026", status="Delivered")])])[0]
        self.assertEqual(item["state"], "PAST_ETA")
        self.assertIn("not verified receipt evidence", item["sheet_claims"][0])
        self.assertEqual((item["confirmation_request"], item["acknowledgement"]), (q.NOT_RECORDED,) * 2)
        self.assertEqual(item["receipt_evidence"]["state"], "NONE")  # #85 B0: a status word is not evidence


class ReviewFixTests(unittest.TestCase):
    """Findings from the independent review of PR #93's first head."""

    def items(self, lines):
        return q.items_for("onset", "Onset", [shipment(lines)], MON, POLICY)

    def test_an_absurd_date_is_unreadable_not_a_crash(self):
        item = self.items([line(2, tracking="TRACK-A", eta="1/1/0001")])[0]
        self.assertEqual(item["state"], "BLOCKED")

    def test_a_row_without_a_readable_eta_is_named_and_differing_etas_are_noted(self):
        item = self.items([line(2, tracking="TRACK-A", eta="12/30/2026"),
                           line(3, tracking="TRACK-A", product="Other", sku="SKU-2", eta="soon"),
                           line(4, tracking="TRACK-A", product="Third", sku="SKU-3", eta="12/31/2026")])[0]
        self.assertIn("No readable expected date on Sheet row 3.", item["reasons"])
        self.assertIn("Rows have different expected dates; the earliest is used.", item["reasons"])
        self.assertEqual(item["eta"], "2026-12-30")

    def test_a_late_possible_duplicate_sorts_with_late_items(self):
        sources = [{"id": "onset", "available": True, "shipments": [
            shipment([line(2, tracking="TRACK-A", eta="12/01/2026"), line(3, tracking="TRACK-A", eta="12/01/2026")]),
            shipment([line(4, tracking="TRACK-B", eta="12/22/2026")])]}]
        items = q.build_queue(sources, {}, MON, POLICY)["items"]
        self.assertEqual([i["state"] for i in items], ["COLLISION_REVIEW", "COLLISION_REVIEW", "REVIEW_DUE"])
        self.assertTrue(items[0]["past_eta"])

    def test_counted_rows_are_reported_as_not_listed(self):
        sources = [{"id": "onset", "available": True, "shipments": [],
                    "history": [{"lines": [line(2), line(3)]}]}]
        self.assertEqual(q.build_queue(sources, {}, MON, POLICY)["sources"][0]["counted_rows_not_listed"], 2)

    def test_a_non_ascii_digit_age_is_a_policy_error(self):
        with patch.dict("os.environ", {"INBOUND_SOURCE_MAX_AGE_MINUTES": "\u00b2"}, clear=True):
            self.assertEqual(inbound_policy.max_age_minutes()["state"], "ERROR")


class PolicyTests(unittest.TestCase):
    def env(self, **values):
        return patch.dict("os.environ", values, clear=True)

    def test_everything_is_unset_by_default_and_nothing_is_seeded(self):
        with self.env():
            loaded = inbound_policy.load()
        self.assertEqual({k: v["state"] for k, v in loaded.items()},
                         {"holidays": "UNSET", "owner": "UNSET", "escalation": "UNSET", "max_age": "UNSET"})
        item = q.items_for("onset", "Onset", [shipment([line(2, tracking="TRACK-A", eta="12/18/2026")])], MON, loaded)[0]
        self.assertEqual(item["owner"], "UNSET")
        self.assertEqual(item["escalation"], "BLOCKED: escalation policy not set")

    def test_configured_owner_and_escalation_levels(self):
        with self.env(INBOUND_OWNER_JSON=json.dumps({"default": "Ops lead"}),
                      INBOUND_ESCALATION_JSON=json.dumps({"business_days_after_eta": [0, 1, 3]})):
            loaded = inbound_policy.load()
        eta = date(2026, 12, 17)  # Thursday; Dec 21 is 2 business days later
        item = q.items_for("onset", "Onset", [shipment([line(2, tracking="TRACK-A", eta="12/17/2026")])], MON, loaded)[0]
        self.assertEqual((item["owner"], item["escalation"]), ("Ops lead", 2))
        self.assertEqual(q.schedule(eta, eta, loaded)["escalation"], 1)

    def test_invalid_settings_fail_closed_for_that_policy_only(self):
        with self.env(INBOUND_HOLIDAYS_JSON="{broken", INBOUND_OWNER_JSON=json.dumps({"default": "Ops lead"}),
                      INBOUND_ESCALATION_JSON=json.dumps({"business_days_after_eta": [3, 1]}),
                      INBOUND_SOURCE_MAX_AGE_MINUTES="soon"):
            loaded = inbound_policy.load()
        self.assertEqual(loaded["holidays"]["error"], "INBOUND_HOLIDAYS_JSON is not valid JSON.")
        self.assertEqual(loaded["escalation"]["state"], "ERROR")
        self.assertEqual(loaded["max_age"]["state"], "ERROR")
        self.assertEqual(loaded["owner"]["state"], "SET")
        blocked = q.schedule(date(2026, 12, 28), MON, loaded)
        self.assertEqual((blocked["state"], blocked["reasons"]), ("BLOCKED", ["INBOUND_HOLIDAYS_JSON is not valid JSON."]))


class SourceTests(unittest.TestCase):
    now = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)

    def test_read_time_is_shown_and_never_called_current(self):
        source = {"id": "onset", "available": True, "shipments": [], "read_at": (self.now - timedelta(minutes=90)).isoformat()}
        status = q.source_status(source, self.now, POLICY)
        self.assertEqual((status["state"], status["source_changed_at"], status["read_age_minutes"]), ("READ", "UNKNOWN", 90))
        old = q.source_status(source, self.now, policy(max_age={"state": "SET", "minutes": 60, "error": None}))
        self.assertEqual(old["state"], "READ_OLD")

    def test_a_failed_missing_or_truncated_read_is_a_gap_for_that_client_only(self):
        sources = [{"id": "onset", "error_code": "read_failed", "error": "Could not read."},
                   {"id": "muravai", "available": False},
                   {"id": "puravita", "available": True, "truncated": True,
                    "shipments": [shipment([line(2, tracking="TRACK-A")])]},
                   {"id": "fascial-labs", "available": True, "shipments": [shipment([line(2, tracking="TRACK-B")])]}]
        result = q.build_queue(sources, {}, MON, POLICY, self.now)
        self.assertEqual([s["state"] for s in result["sources"]], ["SOURCE_GAP", "SOURCE_GAP", "SOURCE_GAP", "READ"])
        self.assertEqual(sorted(i["client_id"] for i in result["items"]), ["fascial-labs", "puravita"])

    def test_read_time_survives_the_cache(self):
        import incoming
        incoming._cache.clear()
        self.addCleanup(incoming._cache.clear)

        class Reader:
            def __init__(self, *a): pass

            def batch(self, ranges, optional=False):
                if optional:
                    return [[list(incoming.COLUMNS.values())]]
                return [[["x"]] for _ in ranges]
        with patch("incoming.SheetReader", Reader):
            first = incoming._read_one("onset", "S" * 25, {}, MON)
            second = incoming._read_one("onset", "S" * 25, {}, MON)
        self.assertEqual(first["read_at"], second["read_at"])


class RouteTests(unittest.TestCase):
    ENV = {"SECRET_KEY": "k", "WORKSPACE_USER": "owner", "WORKSPACE_PASSWORD": "pw", "INVENTORY_SHEETS_ENABLED": "true",
           "INVENTORY_SHEETS_JSON": json.dumps({"onset": "MARKER-SHEET-ID-000000000000"}),
           "INVENTORY_SERVICE_ACCOUNT_JSON": json.dumps({"type": "service_account"})}
    AUTH = {"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()}

    def setUp(self):
        self.client = app_module.app.test_client()

    def fake_read(self, ids, today):
        return [{"id": cid, "available": True, "read_at": "2026-12-21T14:00:00+00:00",
                 "shipments": [shipment([line(2, tracking="TRACK-MARKER-" + cid)])]} if cid == "onset"
                else {"id": cid, "error_code": "not_configured", "error": "No source."} for cid in ids]

    def test_sign_in_get_only_and_client_filter(self):
        with patch.dict("os.environ", self.ENV, clear=True), patch("app.read_incoming", side_effect=self.fake_read):
            self.assertEqual(self.client.get("/api/inbound/queue").status_code, 401)
            self.assertEqual(self.client.post("/api/inbound/queue", headers=self.AUTH).status_code, 405)
            self.assertEqual(self.client.get("/api/inbound/queue?client_id=nobody", headers=self.AUTH).status_code, 400)
            everyone = self.client.get("/api/inbound/queue", headers=self.AUTH).get_json()
            one = self.client.get("/api/inbound/queue?client_id=muravai", headers=self.AUTH).get_json()
        self.assertEqual(len(everyone["sources"]), 7)
        self.assertEqual(everyone["writes"], "disabled")
        self.assertIn("Owner-only", everyone["access"])
        self.assertEqual(one["items"], [])  # a filter, not authorization: it narrows what is shown
        self.assertEqual([s["client_id"] for s in one["sources"]], ["muravai"])
        vitalia = [s for s in everyone["sources"] if s["client_id"] == "vitalia"][0]
        self.assertEqual(vitalia["state"], "SOURCE_GAP")

    def test_no_tracking_po_or_sheet_id_in_logs(self):
        with patch.dict("os.environ", self.ENV, clear=True), patch("app.read_incoming", side_effect=self.fake_read), \
                self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger("test").warning("start")
            self.client.get("/api/inbound/queue", headers=self.AUTH)
        text = "\n".join(logs.output)
        for marker in ("TRACK-MARKER", "PO-SYN", "MARKER-SHEET-ID"):
            self.assertNotIn(marker, text)

    def test_ui_wording_never_claims_a_request_or_receipt(self):
        page = open("templates/workspace.html").read() + open("static/workspace.js").read()
        start = page.index('id="inbound-card"')
        card = page[start:page.index("</div></div>", start)]
        for phrase in ("request sent", "confirmed", "acknowledged", "checked with the warehouse"):
            self.assertNotIn(phrase, card.lower())
        self.assertIn("Nothing is sent to the warehouse", card)


if __name__ == "__main__":
    unittest.main()
