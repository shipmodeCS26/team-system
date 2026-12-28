"""Issue #86 slice A: per-SKU evidence. Synthetic values only."""
import base64
import json
import unittest
from unittest.mock import patch

import app as app_module
import evidence

SHEET = {"id": "puravita", "as_of": "20 Dec 2026", "fetched_at": "2026-12-21T07:00:00+00:00", "report_status": "SOURCE VALUES"}
COMPARE = {"skus": [{"sku": "SKU-A", "sheet_remaining": 100, "ssk": {"available": 100, "committed": 0},
                     "status": "MATCH", "notes": []}], "fetched_at": "2026-12-21T07:01:00+00:00"}
LEDGER = {"skus": [{"sku": "SKU-A", "calculated": 100, "status": "VERIFIED", "reasons": [],
                    "baseline": {"quantity": 500, "date": "2026-12-01", "timing": "after_processing"}}]}
INCOMING = {"available": True, "incoming_by_sku": [{"sku": "SKU-A", "units": 40}]}


def combine(**changes):
    args = dict(compare=COMPARE, sheet=SHEET, ssk_error=None, ledger=LEDGER, incoming=INCOMING)
    args.update(changes)
    return evidence.combine("puravita", ["SKU-A"], {"SKU-A": "Sample"}, **args)["skus"][0]


class CombineTests(unittest.TestCase):
    def test_matching_sources_and_a_verified_ledger_are_still_not_physical_stock(self):
        row = combine()
        self.assertEqual((row["sheet"]["state"], row["ssk"]["state"]), ("SOURCE_OBSERVED", "SOURCE_OBSERVED"))
        self.assertEqual((row["calculated"]["state"], row["calculated"]["value"]), ("PROVISIONAL_CALCULATION", 100))
        self.assertEqual(row["physical_on_hand"]["state"], "UNKNOWN")
        self.assertIn("independent reconciliation", row["physical_on_hand"]["reason"])
        self.assertNotIn("VERIFIED", json.dumps({k: v for k, v in row.items() if k != "calculated"}))

    def test_no_count_keeps_on_hand_unknown_but_shows_the_other_sources(self):
        ledger = {"skus": [{"sku": "SKU-A", "calculated": None, "status": "INCOMPLETE", "baseline": None,
                            "reasons": ["No approved physical count. Balance is not calculated."]}]}
        row = combine(ledger=ledger)
        self.assertEqual(row["physical_on_hand"]["reason"], "No approved physical count is on file.")
        self.assertIsNone(row["last_count"])
        self.assertEqual(row["sheet"]["remaining"], 100)
        self.assertIn("No approved physical count. Balance is not calculated.", row["issues"])

    def test_review_dashboard_and_disagreement_are_issues(self):
        compare = {"skus": [dict(COMPARE["skus"][0], ssk={"available": 90, "committed": 0}, status="DIFFERENT")]}
        row = combine(sheet=dict(SHEET, report_status="REVIEW"), compare=compare)
        self.assertEqual(row["sheet"]["report_status"], "REVIEW")
        self.assertIn("The Sheet Dashboard is marked REVIEW; its values are not settled.", row["issues"])
        self.assertIn("The Sheet and ShipSidekick disagree; neither is treated as physical stock.", row["issues"])

    def test_incoming_is_listed_never_added(self):
        row = combine()
        self.assertEqual(row["incoming_verified_units"], 40)
        self.assertEqual(row["incoming_note"], "Not added to on-hand.")
        self.assertEqual(row["sheet"]["remaining"], 100)

    def test_each_failed_source_is_unavailable_never_zero(self):
        row = combine(sheet={"error_code": "read_failed", "error": "Could not read."}, ssk_error="ShipSidekick is not connected.",
                      ledger=None, incoming={"error_code": "not_configured", "error": "No source."})
        for key in ("sheet", "ssk", "calculated"):
            self.assertEqual(row[key]["state"], "UNAVAILABLE")
        self.assertIsNone(row["incoming_verified_units"])
        self.assertNotIn(": 0", json.dumps(row))


class ReviewFixTests(unittest.TestCase):
    """Exact-head review of 3353bec: completeness, mapping status and read times."""

    def run_combine(self, **changes):
        args = dict(compare=COMPARE, sheet=SHEET, ssk_error=None, ledger=LEDGER, incoming=INCOMING, rule_status="APPROVED")
        args.update(changes)
        return evidence.combine("puravita", ["SKU-A"], {"SKU-A": "Sample"}, **args)

    def test_truncated_or_unverified_incoming_is_never_loaded(self):
        for incoming, text in ((dict(INCOMING, truncated=True), "more rows than were read"),
                               (dict(INCOMING, unverified_lines=7), "7 line(s) left out")):
            with self.subTest(text=text):
                result = self.run_combine(incoming=incoming)
                self.assertNotEqual(result["sources"]["incoming"], "loaded")
                self.assertIn(text, result["sources"]["incoming"])
                self.assertIn(text, result["skus"][0]["incoming_note"])
                self.assertTrue(any(text in issue for issue in result["skus"][0]["issues"]))
        self.assertEqual(self.run_combine()["sources"]["incoming"], "loaded")

    def test_unapproved_mapping_is_labelled_provisional(self):
        for status, text in (("PROPOSED", "proposed, not approved"), ("APPROVAL_RECORD_MISSING", "no approval record")):
            with self.subTest(status=status):
                result = self.run_combine(rule_status=status)
                self.assertEqual(result["mapping"]["provisional"], True)
                self.assertIn(text, result["mapping"]["note"])
                self.assertIn(text, result["skus"][0]["issues"][0])
        approved = self.run_combine(rule_status="APPROVED")
        self.assertEqual((approved["mapping"]["provisional"], approved["mapping"]["note"]), (False, None))

    def test_every_source_carries_its_read_time_or_says_unknown(self):
        ledger = dict(LEDGER, fetched_at="2026-12-21T07:02:00+00:00", data_through="2026-12-20")
        row = self.run_combine(ledger=ledger, incoming=dict(INCOMING, read_at="2026-12-21T07:03:00+00:00"))["skus"][0]
        self.assertEqual((row["sheet"]["read_at"], row["ssk"]["read_at"]),
                         ("2026-12-21T07:00:00+00:00", "2026-12-21T07:01:00+00:00"))
        self.assertEqual((row["calculated"]["read_at"], row["calculated"]["data_through"]),
                         ("2026-12-21T07:02:00+00:00", "2026-12-20"))
        self.assertEqual(row["incoming_read_at"], "2026-12-21T07:03:00+00:00")
        bare = self.run_combine(sheet={"report_status": "SOURCE VALUES"}, compare={"skus": COMPARE["skus"]})["skus"][0]
        self.assertEqual((bare["sheet"]["as_of"], bare["sheet"]["read_at"], bare["ssk"]["read_at"],
                          bare["calculated"]["read_at"], bare["incoming_read_at"]), ("unknown",) * 5)

    def test_route_passes_the_real_rule_status(self):
        with patch.dict("os.environ", RouteTests.ENV, clear=True), \
                patch("app.read_dashboards", return_value=[dict(SHEET, rows=[])]), \
                patch("app.read_incoming", return_value=[dict(INCOMING, id="puravita", truncated=True)]):
            data = app_module.app.test_client().get("/api/inventory/evidence?client_id=puravita",
                                                    headers=RouteTests.AUTH).get_json()
        self.assertTrue(data["mapping"]["provisional"])  # PuraVita's rules are PROPOSED today
        self.assertIn("incomplete", data["sources"]["incoming"])


class CountStatusTests(unittest.TestCase):
    """An unreadable ledger is 'count unavailable', never 'no approved count'."""

    def test_unavailable_ledger_is_not_no_count(self):
        for ledger in (None, {"error_code": "read_failed", "error": "Could not read."}):
            with self.subTest(ledger=ledger):
                row = combine(ledger=ledger)
                self.assertFalse(row["count_known"])
                self.assertIsNone(row["last_count"])
                self.assertIn("whether an approved count exists is unknown", row["physical_on_hand"]["reason"])
                self.assertNotIn("No approved physical count", row["physical_on_hand"]["reason"])

    def test_a_loaded_ledger_without_a_baseline_is_no_count(self):
        ledger = {"skus": [{"sku": "SKU-A", "calculated": None, "status": "INCOMPLETE", "baseline": None, "reasons": []}]}
        row = combine(ledger=ledger)
        self.assertTrue(row["count_known"])
        self.assertEqual(row["physical_on_hand"]["reason"], "No approved physical count is on file.")

    def test_count_note_names_the_specific_reason(self):
        self.assertEqual(combine(ledger=None)["count_note"], "Count records are not connected on this site")
        self.assertEqual(combine(ledger={"error_code": "not_configured", "error": "x"})["count_note"],
                         "No count Sheet is set up for this store")
        self.assertEqual(combine(ledger={"error_code": "read_failed", "error": "x"})["count_note"],
                         "Count records could not be read")
        missing = combine(ledger={"skus": []})
        self.assertFalse(missing["count_known"])
        self.assertEqual(missing["count_note"], "No count record for this SKU")
        loaded = {"skus": [{"sku": "SKU-A", "calculated": None, "status": "INCOMPLETE", "baseline": None, "reasons": []}]}
        self.assertIsNone(combine(ledger=loaded)["count_note"])

    def test_card_shows_count_unavailable(self):
        js = open("static/workspace.js").read()
        block = js[js.index("async function loadEvidence"):js.index("async function loadInventory")]
        self.assertIn("x.count_known?", block)
        self.assertIn("Count unavailable", block)
        self.assertIn("x.count_note", block)


class RouteTests(unittest.TestCase):
    ENV = {"SECRET_KEY": "k", "WORKSPACE_USER": "owner", "WORKSPACE_PASSWORD": "pw", "INVENTORY_SHEETS_ENABLED": "true",
           "INVENTORY_SHEETS_JSON": json.dumps({"puravita": "S" * 25}),
           "INVENTORY_SERVICE_ACCOUNT_JSON": json.dumps({"type": "service_account"})}
    AUTH = {"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()}

    def setUp(self):
        self.client = app_module.app.test_client()

    def get(self, query):
        with patch.dict("os.environ", self.ENV, clear=True), \
                patch("app.read_dashboards", return_value=[dict(SHEET, rows=[])]) as sheets, \
                patch("app.read_incoming", return_value=[dict(INCOMING, id="puravita")]) as incoming:
            response = self.client.get("/api/inventory/evidence" + query, headers=self.AUTH)
        return response, sheets, incoming

    def test_sign_in_get_only_and_one_known_client(self):
        with patch.dict("os.environ", self.ENV, clear=True):
            self.assertEqual(self.client.get("/api/inventory/evidence?client_id=puravita").status_code, 401)
            self.assertEqual(self.client.post("/api/inventory/evidence", headers=self.AUTH).status_code, 405)
        self.assertEqual(self.get("?client_id=nobody")[0].status_code, 400)
        self.assertEqual(self.get("")[0].status_code, 400)

    def test_reads_only_the_chosen_client_and_never_claims_on_hand(self):
        response, sheets, incoming = self.get("?client_id=puravita")
        data = response.get_json()
        sheets.assert_called_once_with(["puravita"])
        self.assertEqual(incoming.call_args[0][0], ["puravita"])
        self.assertEqual(data["writes"], "disabled")
        self.assertEqual(data["sources"]["shipsidekick"], "ShipSidekick is not connected.")
        self.assertTrue(data["skus"])
        self.assertTrue(all(row["physical_on_hand"]["state"] == "UNKNOWN" for row in data["skus"]))

    MISSING = "ShipSidekick gave no usable number for: "

    def unknown_quantities(self, sheet, levels=1, truncated=False, **unknown):
        """The evidence row for one SKU when ShipSidekick loaded, with the given quantities replaced."""
        quantities = dict.fromkeys(("available", "committed", "incoming", "reserved", "damaged", "quality_control", "safety_stock"), 0)
        level = {"sku": "CAP-MAGNESIUM-360", "title": "Magnesium", "product": "", "aliases": [], "bundle": False,
                 "locations": 1, **quantities, **unknown}
        store = {"id": "puravita", "levels": [level] * levels, "truncated": truncated, "fetched_at": "2026-12-21T07:01:00+00:00"}
        with patch.dict("os.environ", {**self.ENV, "SSK_API_ENABLED": "true"}, clear=True), \
                patch("app.ssk_source.read_stores", return_value=[store]), patch("app.read_dashboards", return_value=[sheet]), \
                patch("app.read_incoming", return_value=[dict(INCOMING, id="puravita")]):
            data = self.client.get("/api/inventory/evidence?client_id=puravita", headers=self.AUTH).get_json()
        return data["skus"][0]

    def test_an_unknown_shipsidekick_quantity_stays_unknown_and_is_an_issue(self):
        row = self.unknown_quantities(dict(SHEET, rows=[]), available=None)
        self.assertEqual((row["ssk"]["available"], row["ssk"]["committed"]), (None, 0))
        self.assertEqual([i for i in row["issues"] if self.MISSING in i], ["Sheet vs ShipSidekick: " + self.MISSING + "available"])

    def test_an_unknown_quantity_keeps_its_reason_when_the_sheet_fails(self):
        failed = {"id": "puravita", "error_code": "read_failed", "error": "Could not read."}
        row = self.unknown_quantities(failed, available=None, reserved=None)
        self.assertEqual((row["sheet"]["state"], row["ssk"]["state"]), ("UNAVAILABLE", "SOURCE_OBSERVED"))
        self.assertEqual((row["ssk"]["available"], row["ssk"]["reserved"], row["ssk"]["committed"]), (None, None, 0))
        self.assertEqual([i for i in row["issues"] if self.MISSING in i], [self.MISSING + "available, reserved"])
        self.assertFalse(any("Sheet vs ShipSidekick" in i or "disagree" in i for i in row["issues"]))

    def test_the_missing_number_is_among_the_six_issues_the_page_shows(self):
        sheet = dict(SHEET, rows=[], as_of="", may_continue=True, report_status="REVIEW")
        issues = self.unknown_quantities(sheet, truncated=True, available=None, damaged=-1)["issues"]
        self.assertGreater(len(issues), 6)
        self.assertTrue(any(self.MISSING in i for i in issues[:6]), issues)

    def test_no_missing_number_is_claimed_when_all_are_known_or_there_is_no_record(self):
        failed = {"id": "puravita", "error_code": "read_failed", "error": "Could not read."}
        for sheet in (failed, dict(SHEET, rows=[])):
            for levels, state in ((1, "SOURCE_OBSERVED"), (0, "UNAVAILABLE")):
                row = self.unknown_quantities(sheet, levels=levels)
                self.assertEqual(row["ssk"]["state"], state)
                self.assertFalse(any(self.MISSING in i for i in row["issues"]))

    def test_a_client_without_rules_shows_nothing_as_zero(self):
        data = self.get("?client_id=vitalia")[0].get_json()
        self.assertEqual((data["skus"], data["rule_status"]), ([], "NONE"))


class PageTests(unittest.TestCase):
    def test_card_says_on_hand_is_unknown_and_incoming_is_not_added(self):
        page = open("templates/workspace.html").read()
        card = page[page.index('id="evidence-card"'):page.index('id="registry-card"')]
        self.assertIn("Real on-hand stays unknown until it is reconciled; incoming is never added.", card)
        js = open("static/workspace.js").read()
        block = js[js.index("async function loadEvidence"):js.index("async function loadInventory")]
        self.assertNotIn("innerHTML=r.", block.replace("innerHTML=r.skus", ""))  # every value passes through esc()
        self.assertIn("Provisional mapping", block)
        for field in ("x.sheet.read_at", "x.ssk.read_at", "x.calculated.read_at", "x.calculated.data_through", "x.incoming_read_at"):
            self.assertIn(field, block)
        self.assertNotIn("verified", block.replace("incoming_verified_units", "").replace('==="VERIFIED"', "").lower())


if __name__ == "__main__":
    unittest.main()
