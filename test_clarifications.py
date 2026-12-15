import base64
import unittest
from datetime import date
from unittest.mock import patch

from werkzeug.security import generate_password_hash

import clarifications
from app import app
from inventory import SourceError

TODAY = date(2026, 12, 15)
HEADER = ["Client", "Group", "PO / Shipment", "Question", "What we need", "Tracking numbers", "Carrier says",
          "Carrier date", "Opened", "Urgency", "Status", "Answer", "Answered by", "Answered date"]


def row(client, group, question, status="Open", shipment="", need="", tracking="", opened="", urgency="", answer=""):
    return [client, group, shipment, question, need, tracking, "", "", opened, urgency, status, answer, "", ""]


ROWS = [HEADER,
        row("Muravai", "Needs your answer", "PO-29: 35 boxes delivered but not in your count?", shipment="PO-29",
            need="Count; photo", tracking="384860012561, 384860014050", opened="12/09/2026", urgency="Today"),
        row("muravai", "Not arrived", "PO-21 box U007 never picked up", shipment="PO-21", opened="12/01/2026"),
        row("Vitalia", "Needs your answer", "27 thank-you card boxes Dec 11?", opened="12/11/2026",
            status="Answered", answer="Yes, on pallet 3"),
        row("Fascial", "Received", "TrueForm 2x250 Dec 10", status="Closed"),
        row("Nobody Inc", "Needs your answer", "Who is this?"),
        row("Onset", "Sideways", "Bad group"),
        row("Onset", "Needs your answer", ""),
        ["", "", "", "", ""],
        row("Onset", "Needs your answer", "Max Gummies 45 boxes arrived?", opened="not a date")]


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.result = clarifications.parse(ROWS, TODAY)
        self.by_id = {c["id"]: c for c in self.result["clients"]}

    def test_valid_rows_grouped_per_client_in_floor_order(self):
        self.assertEqual([c["id"] for c in self.result["clients"]], ["muravai", "onset", "vitalia"])
        mur = self.by_id["muravai"]
        self.assertEqual(len(mur["needs_answer"]), 1)
        self.assertEqual(len(mur["not_arrived"]), 1)
        first = mur["needs_answer"][0]
        self.assertEqual(first["tracking"], ["384860012561", "384860014050"])
        self.assertTrue(first["urgent"])
        self.assertEqual(first["days_open"], 6)

    def test_unknown_rows_go_to_problems_never_guessed(self):
        reasons = {p["row"]: p["reason"] for p in self.result["problems"]}
        self.assertEqual(reasons, {6: "unknown client", 7: "unknown group", 8: "no question"})

    def test_bad_date_is_kept_but_flagged(self):
        item = self.by_id["onset"]["needs_answer"][0]
        self.assertIsNone(item["days_open"])
        self.assertFalse(item["opened_ok"])

    def test_closed_goes_to_done_and_answered_is_not_open(self):
        self.assertEqual([it["question"] for it in self.result["done"]], ["TrueForm 2x250 Dec 10"])
        self.assertNotIn("fascial-labs", self.by_id)
        vit = self.by_id["vitalia"]
        self.assertEqual((vit["open"], vit["answered"]), (0, 1))

    def test_summary(self):
        self.assertEqual(self.result["summary"], {"open": 3, "urgent": 1, "answered": 1, "closed": 1, "oldest_days": 14})

    def test_urgent_sorts_before_older(self):
        items = [{"client_id": "onset", "client_name": "Onset", "group": "needs_answer", "status": "open",
                  "urgent": urgent, "days_open": d, "row": r, "question": q, "shipment": "", "need": "", "tracking": []}
                 for urgent, d, r, q in [(False, 20, 2, "old"), (True, 1, 3, "urgent"), (False, 30, 4, "oldest")]]
        result = clarifications.aggregate(items, [])
        self.assertEqual([it["question"] for it in result["clients"][0]["needs_answer"]], ["urgent", "oldest", "old"])

    def test_missing_required_header_is_a_layout_error(self):
        with self.assertRaises(SourceError) as caught:
            clarifications.parse([["Client", "Question", "Status"]], TODAY)
        self.assertEqual(caught.exception.code, "clarifications_layout")
        with self.assertRaises(SourceError):
            clarifications.parse([], TODAY)

    def test_header_is_case_insensitive_and_optional_columns_may_be_missing(self):
        result = clarifications.parse([["client", "GROUP", "question", "status"],
                                       ["Onset", "Not arrived", "Truck TZ261030321767?", ""]], TODAY)
        self.assertEqual(result["summary"]["open"], 1)


INCOMING = [{"id": "muravai", "available": True, "shipments": [
                {"po": "PO-29", "tracking": "YT2631809300100119", "flags": ["missing_boxes"],
                 "lines": [{"product": "Showerhead"}]},
                {"po": "PO-30", "tracking": "YT2633809300303034", "flags": ["past_expected", "sku_unverified"],
                 "lines": [{"product": "Single filter"}, {"product": "Showerhead"}]}]},
            {"id": "onset", "error_code": "read_failed"}]


class AutoTests(unittest.TestCase):
    def test_auto_items_from_flags_only(self):
        items = clarifications.auto_items(INCOMING)
        self.assertEqual([(it["shipment"], it["group"]) for it in items],
                         [("PO-29", "needs_answer"), ("PO-30", "not_arrived")])
        self.assertTrue(all(it["auto"] for it in items))
        self.assertEqual(items[1]["products"], ["Showerhead", "Single filter"])

    def test_with_auto_skips_shipments_the_sheet_covers(self):
        result = clarifications.with_auto(clarifications.parse(ROWS, TODAY), INCOMING)
        mur = {c["id"]: c for c in result["clients"]}["muravai"]
        self.assertEqual([it["shipment"] for it in mur["not_arrived"]], ["PO-21", "PO-30"])
        self.assertEqual([it["shipment"] for it in mur["needs_answer"]], ["PO-29"])
        self.assertFalse(mur["needs_answer"][0]["auto"])


class SlackTextTests(unittest.TestCase):
    def test_lists_open_items_only(self):
        text = clarifications.slack_text(clarifications.parse(ROWS, TODAY), "Tue Dec 15, 4:37 PM ET")
        self.assertIn("*Muravai*", text)
        self.assertIn("1. URGENT: PO-29: 35 boxes", text)
        self.assertIn("Tracking: 384860012561, 384860014050", text)
        self.assertIn("open 14 days", text)
        self.assertNotIn("thank-you card", text)
        self.assertNotIn("TrueForm", text)

    def test_empty(self):
        text = clarifications.slack_text(clarifications.aggregate([], []), "now")
        self.assertIn("Nothing open", text)


class ReadTests(unittest.TestCase):
    def setUp(self):
        clarifications._cache.clear()

    def test_not_configured_without_valid_id(self):
        for value in ("", "not an id!"):
            with patch.dict("os.environ", {"CLARIFICATIONS_SHEET_ID": value}):
                self.assertEqual(clarifications.read(TODAY)["error_code"], "not_configured")


ENV = {"WORKSPACE_USER": "staff", "WORKSPACE_PASSWORD_HASH": generate_password_hash("pw"), "SECRET_KEY": "x"}
AUTH = {"Authorization": "Basic " + base64.b64encode(b"staff:pw").decode()}


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_fails_closed_when_sign_in_not_configured(self):
        with patch.dict("os.environ", {"WORKSPACE_USER": "", "WORKSPACE_PASSWORD_HASH": "", "SECRET_KEY": ""}):
            self.assertEqual(self.client.get("/clarifications").status_code, 503)
            self.assertEqual(self.client.get("/api/clarifications").status_code, 503)

    def test_requires_sign_in(self):
        with patch.dict("os.environ", ENV):
            self.assertEqual(self.client.get("/clarifications").status_code, 401)
            self.assertEqual(self.client.get("/api/clarifications").status_code, 401)
            bad = {"Authorization": "Basic " + base64.b64encode(b"staff:nope").decode()}
            self.assertEqual(self.client.get("/api/clarifications", headers=bad).status_code, 401)

    def test_page_renders_without_inline_script(self):
        with patch.dict("os.environ", ENV):
            res = self.client.get("/clarifications", headers=AUTH)
        self.assertEqual(res.status_code, 200)
        body = res.get_data(as_text=True)
        self.assertIn('src="/static/clarifications.js"', body)
        self.assertNotIn("<script>", body)

    def test_not_configured_returns_503_and_no_items(self):
        with patch.dict("os.environ", {**ENV, "CLARIFICATIONS_SHEET_ID": ""}):
            res = self.client.get("/api/clarifications", headers=AUTH)
        self.assertEqual(res.status_code, 503)
        self.assertEqual(res.get_json()["error_code"], "not_configured")
        self.assertNotIn("clients", res.get_json())

    def test_api_returns_groups_and_slack_text(self):
        with patch.dict("os.environ", ENV), patch("app.inventory_enabled", return_value=False), \
                patch("clarifications.read", return_value=clarifications.parse(ROWS, TODAY)):
            res = self.client.get("/api/clarifications", headers=AUTH)
        data = res.get_json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(data["summary"]["open"], 3)
        self.assertNotIn("items", data)
        self.assertIn("*Muravai*", data["slack_text"])
        self.assertEqual(data["writes"], "disabled")

    def test_workspace_links_to_page(self):
        with patch.dict("os.environ", ENV):
            body = self.client.get("/", headers=AUTH).get_data(as_text=True)
        self.assertIn('href="/clarifications"', body)


if __name__ == "__main__":
    unittest.main()
