"""Issue #85 B0: receipt evidence from Incoming Stocks rows. Synthetic rows only."""
import unittest
from datetime import date

import inbound_queue
import receipt_evidence as ev
from incoming import parse_incoming

COMPLETE = {"received_date": "12/18/2026", "boxes_expected": "4", "boxes_received": "4",
            "units_received": "480", "where": "Aisle 3", "_row": 2}
POLICY = {"holidays": {"state": "UNSET", "error": None}, "owner": {"state": "UNSET", "map": {}, "error": None},
          "escalation": {"state": "UNSET", "error": None}, "max_age": {"state": "UNSET", "error": None}}


class AssessTests(unittest.TestCase):
    def test_sheet_complete_is_labelled_not_verified(self):
        result = ev.assess(COMPLETE)
        self.assertEqual((result["state"], result["missing"], result["note"]),
                         ("SHEET_COMPLETE", [], "Complete on the Sheet, not verified."))

    def test_a_status_word_alone_is_no_evidence(self):
        self.assertEqual(ev.assess({"status": "Delivered", "boxes_expected": "4"})["state"], "NONE")

    def test_partial_names_each_missing_field(self):
        result = ev.assess({**COMPLETE, "units_received": "", "where": ""})
        self.assertEqual((result["state"], result["missing"]), ("PARTIAL", ["units received", "location"]))

    def test_bad_numbers_are_named_and_never_used(self):
        for value in ("10.9", "-1", "#REF!"):
            with self.subTest(value=value):
                result = ev.assess({**COMPLETE, "units_received": value})
                self.assertEqual(result["state"], "PARTIAL")
                self.assertIn("units received (not a whole number)", result["missing"])
        self.assertIn("received date (unreadable)", ev.assess({**COMPLETE, "received_date": "soon"})["missing"])

    def test_box_short(self):
        result = ev.assess({**COMPLETE, "boxes_received": "3"})
        self.assertEqual(result["state"], "BOX_SHORT")
        self.assertIn("1 of 4 expected boxes not received", result["missing"])

    def test_more_boxes_than_expected_is_not_complete(self):
        result = ev.assess({**COMPLETE, "boxes_received": "7"})
        self.assertEqual((result["state"], result["missing"]), ("PARTIAL", ["7 boxes received but 4 expected"]))

    def test_a_numeric_zero_is_a_value_not_a_blank(self):
        self.assertEqual(ev.assess({**COMPLETE, "boxes_expected": 0, "boxes_received": 0})["state"], "SHEET_COMPLETE")

    def test_blank_boxes_expected_cannot_be_complete(self):
        result = ev.assess({**COMPLETE, "boxes_expected": ""})
        self.assertEqual((result["state"], result["missing"]), ("PARTIAL", ["boxes expected"]))

    def test_the_weakest_row_decides_and_gaps_are_named_by_row(self):
        summary = ev.summarize([COMPLETE, {**COMPLETE, "_row": 3, "where": ""}])
        self.assertEqual((summary["state"], summary["missing"]), ("PARTIAL", ["Row 3: location"]))


class QueueTests(unittest.TestCase):
    def test_sheet_complete_keeps_the_item_open_and_its_state(self):
        line = {**COMPLETE, "po": "PO-SYN", "tracking": "TRACK-A", "product": "Sample", "sku": "SKU-1",
                "expected_date": "12/18/2026", "status": "Received"}
        item = inbound_queue.items_for("onset", "Onset", [{"po": "PO-SYN", "tracking": "TRACK-A", "lines": [line]}],
                                       date(2026, 12, 21), POLICY)[0]
        self.assertEqual(item["state"], "PAST_ETA")
        self.assertEqual(item["receipt_evidence"]["state"], "SHEET_COMPLETE")

    def test_evidence_changes_no_incoming_or_on_hand_number(self):
        columns = {"po": [["PO-SYN"]], "tracking": [["TRACK-A"]], "product": [["Sample"]], "sku": [["SKU-1"]],
                   "units": [["480"]], "status": [["Received"]], "treatment": [[""]], "boxes_expected": [["4"]],
                   "boxes_received": [["4"]], "units_received": [["480"]], "received_date": [["12/18/2026"]],
                   "where": [["Aisle 3"]], "expected_date": [["12/18/2026"]]}
        before = parse_incoming(columns, date(2026, 12, 21))
        ev.summarize(before["shipments"][0]["lines"])
        after = parse_incoming(columns, date(2026, 12, 21))
        self.assertEqual(before["incoming_by_sku"], after["incoming_by_sku"])
        self.assertEqual(after["incoming_by_sku"], [{"sku": "SKU-1", "product": "Sample", "units": 480}])

    def test_ui_never_calls_sheet_evidence_verified_or_confirmed(self):
        js = open("static/workspace.js").read()
        start = js.index("function evidenceText")
        block = js[start:js.index("\n}\n", start)]
        self.assertIn("not verified", block)
        self.assertNotIn("confirmed", block.lower())
        self.assertNotIn(">verified", block.lower())


if __name__ == "__main__":
    unittest.main()
