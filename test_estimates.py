"""Issue #86 slice E: estimate starting balances (off by default). Synthetic data only."""
import json
import unittest
from datetime import date
from unittest.mock import patch

import evidence
import ledger
import ledger_sources
from test_ledger import _Approved, reports  # noqa: F401  (also starts the approval-record patch below)
import test_ledger

D = date(2027, 1, 4)          # cutoff day (a Monday)
TODAY = date(2027, 1, 7)      # so the calculation runs through Jan 6


def setUpModule():
    test_ledger.setUpModule()


def tearDownModule():
    test_ledger.tearDownModule()


def est(**changes):
    values = dict(sku="A1", quantity=1000, day=D, timing=ledger.BEFORE, aligned="opening",
                  aligned_checked_by="Checker", source="synthetic snapshot", set_by="Setter",
                  included_receipts=frozenset(), receipts_reviewed_by="Reviewer")
    values.update(changes)
    return ledger.Estimate(**values)


def receipt(qty, day, event_id="", tab="Receipts", approved_by="Approver", kind="RECEIPT", reference="PO-1"):
    return ledger.Movement("A1", qty, day, kind, approved_by, reference, event_id, tab)


FULL = {D: 10, date(2027, 1, 5): 20, date(2027, 1, 6): 30}


def calc(estimate=None, usage=FULL, movements=(), baselines=None, enabled=True, zero=None, today=TODAY,
         rules=None, estimates=None):
    estimates = estimates if estimates is not None else ({"A1": estimate} if estimate else {})
    return ledger.calculate("client-x", rules or _Approved(), reports(usage), baselines or {}, list(movements),
                            estimates=estimates, estimates_enabled=enabled, zero_days=zero or {}, today=today)


def row(*args, **kwargs):
    return calc(*args, **kwargs)["skus"][0]


class EstimateCalculationTests(unittest.TestCase):
    def test_valid_estimate_gives_estimate_status_never_verified(self):
        r = row(est())
        self.assertEqual((r.calculated, r.status, r.basis), (1000 - 60, "ESTIMATE", "ESTIMATE"))
        self.assertEqual(r.calculated_through, {"date": "2027-01-06", "moment": "end of day"})
        self.assertTrue(any("estimate" in n for n in r.notes))

    def test_flag_off_is_inactive_and_reads_as_no_count(self):
        r = row(est(), enabled=False)
        self.assertIsNone(r.calculated)
        self.assertEqual(r.status, "INCOMPLETE")
        self.assertIn("No approved physical count. Balance is not calculated.", r.reasons)

    def test_rejected_entry_is_incomplete_and_named(self):
        r = row(est(problem="missing source"))
        self.assertEqual((r.calculated, r.status), (None, "INCOMPLETE"))
        self.assertIn("Estimate entry rejected: missing source", r.reasons)

    def test_same_day_overlap_opening_vs_closing(self):
        opening = row(est())
        closing = row(est(timing=ledger.AFTER, aligned="closing"))
        self.assertEqual(opening.usage, 60)   # the cutoff day's 10 is subtracted
        self.assertEqual(closing.usage, 50)   # already reflected in a closing snapshot

    def test_never_presents_today(self):
        r = row(est(), usage={**FULL, TODAY: 99})
        self.assertEqual(r.usage, 60)
        self.assertEqual(r.calculated_through["date"], "2027-01-06")

    def test_future_cutoff_withholds(self):
        self.assertEqual(row(est(day=date(2027, 1, 9))).status, "INCOMPLETE")

    def test_snapshot_today_is_labelled_as_the_snapshot(self):
        r = row(est(day=TODAY), usage={**FULL, TODAY: 5})
        self.assertEqual(r.calculated_through, {"date": "2027-01-07", "moment": "start of day"})
        self.assertEqual(r.calculated, 1000)

    def test_listed_receipt_with_delayed_booking_is_skipped(self):
        r = row(est(included_receipts=frozenset({"Receipts:RC-1"})),
                movements=[receipt(500, date(2027, 1, 5), "RC-1")])
        self.assertEqual((r.receipts, r.calculated, r.status), (0, 940, "ESTIMATE"))

    def test_referenced_receipt_clearly_after_is_counted(self):
        r = row(est(), movements=[receipt(500, date(2027, 1, 5), "RC-2")])
        self.assertEqual((r.receipts, r.calculated), (500, 1440))

    def test_unreferenced_receipt_after_cutoff_withholds_the_number(self):
        r = row(est(), movements=[receipt(500, date(2027, 1, 5))])
        self.assertEqual((r.calculated, r.status), (None, "INCOMPLETE"))

    def test_unlisted_receipt_on_or_before_snapshot_withholds_even_with_a_reviewed_list(self):
        closing = est(timing=ledger.AFTER, aligned="closing", included_receipts=frozenset({"Receipts:RC-9"}))
        r = row(closing, movements=[receipt(500, D, "RC-3")])
        self.assertEqual((r.calculated, r.status), (None, "INCOMPLETE"))
        self.assertTrue(any("may already be in the estimate" in t for t in r.reasons))

    def test_adjustment_without_record_id_withholds(self):
        r = row(est(), movements=[receipt(-5, date(2027, 1, 5), kind="ADJUSTMENT", tab="Adjustments & Reships")])
        self.assertEqual(r.status, "INCOMPLETE")

    def test_unapproved_adjustment_is_left_out_and_listed(self):
        r = row(est(), movements=[receipt(-5, date(2027, 1, 5), "AD-1", tab="Adjustments & Reships",
                                          kind="ADJUSTMENT", approved_by="")])
        self.assertEqual((r.adjustments, r.calculated), (0, 940))
        self.assertTrue(any("no approver" in n for n in r.notes))

    def test_usage_rows_need_no_record_id(self):
        r = row(est())  # Daily Sales usage carries no Record ID and still counts
        self.assertEqual(r.usage, 60)

    def test_missing_weekday_withholds_and_is_listed(self):
        r = row(est(), usage={D: 10, date(2027, 1, 6): 30})
        self.assertEqual((r.calculated, r.status), (None, "INCOMPLETE"))
        self.assertTrue(any("01/05" in t for t in r.reasons))

    def test_confirmed_zero_day_covers_the_gap(self):
        r = row(est(), usage={D: 10, date(2027, 1, 6): 30}, zero={date(2027, 1, 5): "Confirmer"})
        self.assertEqual((r.calculated, r.status), (960, "ESTIMATE"))

    def test_data_through_before_cutoff_withholds(self):
        r = row(est(day=date(2027, 1, 6), timing=ledger.AFTER, aligned="closing"),
                usage={date(2027, 1, 1): 5})
        self.assertEqual((r.calculated, r.status), (None, "INCOMPLETE"))

    def test_any_ledger_source_error_withholds(self):
        r = ledger.calculate("client-x", _Approved(), reports(FULL), {}, [], ["Receipts tab not found"],
                             estimates={"A1": est()}, estimates_enabled=True, today=TODAY)["skus"][0]
        self.assertEqual((r.calculated, r.status), (None, "INCOMPLETE"))

    def test_proposed_rules_make_it_review_not_estimate(self):
        class Proposed(_Approved):
            status = "PROPOSED"
        r = row(est(), rules=Proposed())
        self.assertEqual((r.calculated, r.status), (940, "REVIEW"))


class EventIdentityTests(unittest.TestCase):
    def test_same_po_reference_on_distinct_events_both_count(self):
        moves = [receipt(100, date(2027, 1, 5), "RC-1", reference="PO-7"),
                 receipt(200, date(2027, 1, 5), "RC-2", reference="PO-7")]
        self.assertEqual(row(est(), movements=moves).receipts, 300)

    def test_receipt_and_adjustment_sharing_a_reference_both_count(self):
        moves = [receipt(100, date(2027, 1, 5), "RC-1", reference="T-1"),
                 receipt(-3, date(2027, 1, 5), "RC-1", tab="Adjustments & Reships", kind="ADJUSTMENT",
                         reference="T-1")]
        r = row(est(), movements=moves)
        self.assertEqual((r.receipts, r.adjustments), (100, -3))

    def test_exact_duplicate_counts_once(self):
        moves = [receipt(100, date(2027, 1, 5), "RC-1"), receipt(100, date(2027, 1, 5), "RC-1")]
        r = row(est(), movements=moves)
        self.assertEqual(r.receipts, 100)
        self.assertEqual(r.status, "REVIEW")

    def test_collision_holds_and_lists_both(self):
        moves = [receipt(100, date(2027, 1, 5), "RC-1"), receipt(150, date(2027, 1, 5), "RC-1")]
        r = row(est(), movements=moves)
        self.assertEqual((r.calculated, r.status), (None, "INCOMPLETE"))
        self.assertTrue(any("100" in t and "150" in t for t in r.reasons))

    def test_collision_also_holds_an_approved_count_row(self):
        base = {"A1": ledger.Baseline("A1", 1000, D, ledger.AFTER, "Approver", "count")}
        moves = [receipt(100, date(2027, 1, 5), "RC-1"), receipt(150, date(2027, 1, 6), "RC-1")]
        r = row(None, baselines=base, movements=moves)
        self.assertEqual((r.calculated, r.status), (None, "INCOMPLETE"))

    def test_approved_row_movement_without_record_id_is_withheld(self):
        base = {"A1": ledger.Baseline("A1", 1000, D, ledger.AFTER, "Approver", "count")}
        r = row(None, baselines=base, movements=[receipt(100, date(2027, 1, 5))])
        self.assertEqual((r.calculated, r.receipts, r.status), (None, None, "INCOMPLETE"))
        self.assertTrue(any("no Record ID" in t for t in r.reasons))


class SupersedeTests(unittest.TestCase):
    def test_partial_count_switches_one_sku_and_keeps_the_other_estimated(self):
        class Two(_Approved):
            skus = ("A1", "B1")
            labels = {"A1": "A", "B1": "B"}
        usage = {d: 0 for d in FULL}
        approved = {"A1": ledger.Baseline("A1", 700, date(2027, 1, 5), ledger.AFTER, "Approver", "count")}
        estimates = {"A1": est(included_receipts=frozenset({"Receipts:RC-1"})),
                     "B1": est(sku="B1")}
        moves = [receipt(500, date(2027, 1, 5), "RC-1"), receipt(40, date(2027, 1, 6), "RC-2")]
        result = calc(usage=usage, baselines=approved, movements=moves, rules=Two(), estimates=estimates)
        a, b = result["skus"]
        # A1: recomputed from the approved cutoff only; the estimate's skip list is not carried over.
        self.assertEqual((a.basis, a.calculated, a.receipts, a.estimate_superseded), ("APPROVED", 740, 40, True))
        self.assertEqual((b.basis, b.status, b.calculated), ("ESTIMATE", "ESTIMATE", 1000))

    def test_serialized_view_keeps_superseded_estimate_history(self):
        approved = {"A1": ledger.Baseline("A1", 700, D, ledger.AFTER, "Approver", "count")}
        result = calc(est(), baselines=approved)
        view = ledger_sources.serialize(result, {}, type("R", (), {"source": "test"})())
        sku = view["skus"][0]
        self.assertEqual(sku["basis"], "APPROVED")
        self.assertEqual(sku["estimate"]["state"], "SUPERSEDED")
        self.assertEqual(sku["estimate"]["quantity"], 1000)


VALID = {"basis": "ESTIMATE", "quantity": 1000, "cutoff_day": "2027-01-04", "timing": "before_processing",
         "aligned": "opening", "aligned_checked_by": "Checker", "source": "synthetic", "set_by": "Setter",
         "included_receipts": ["Receipts:RC-1"], "receipts_reviewed_by": "Reviewer"}


def parsed(entry, client="client-x"):
    with patch.dict("os.environ", {"INVENTORY_BASELINES_JSON": json.dumps({client: {"A1": entry}})}, clear=True):
        return ledger_sources.private_estimates(client), ledger_sources.private_baselines(client)


class EntryParsingTests(unittest.TestCase):
    def test_valid_entry(self):
        estimates, baselines = parsed(VALID)
        self.assertEqual(estimates["A1"].problem, "")
        self.assertEqual(estimates["A1"].included_receipts, frozenset({"Receipts:RC-1"}))
        self.assertEqual(baselines, {})  # an estimate is never an approved count

    def test_empty_included_list_is_allowed_with_a_reviewer(self):
        self.assertEqual(parsed({**VALID, "included_receipts": []})[0]["A1"].problem, "")

    def test_rejections_are_named(self):
        cases = {
            "missing included_receipts": {k: v for k, v in VALID.items() if k != "included_receipts"},
            "missing receipts_reviewed_by": {k: v for k, v in VALID.items() if k != "receipts_reviewed_by"},
            "receipts_reviewed_by is empty": {**VALID, "receipts_reviewed_by": " "},
            "unknown basis": {**VALID, "basis": "GUESS"},
            "aligned must be opening or closing": {**VALID, "aligned": "midday"},
            "aligned_checked_by is empty": {**VALID, "aligned_checked_by": "  "},
            "aligned and timing disagree": {**VALID, "aligned": "closing"},
            "quantity is not a whole number": {**VALID, "quantity": "12.5"},
            "included_receipts must be a list": {**VALID, "included_receipts": "RC-1"},
        }
        for expected, entry in cases.items():
            with self.subTest(expected):
                self.assertIn(expected, parsed(entry)[0]["A1"].problem)

    def test_flag_defaults_off(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(ledger_sources.estimates_enabled())

    def test_zero_day_needs_a_confirmer(self):
        env = {"INVENTORY_ZERO_DAYS_JSON": json.dumps({"client-x": {"2027-01-05": "Confirmer", "2027-01-06": ""}})}
        with patch.dict("os.environ", env, clear=True):
            days, problems = ledger_sources.zero_days("client-x")
        self.assertEqual(days, {date(2027, 1, 5): "Confirmer"})
        self.assertEqual(len(problems), 1)

    def test_movements_carry_record_id_and_tab(self):
        receipts = [{"Receipt Date": "01/05/2027", "SKU": "A1", "Quantity": "5", "PO / Tracking": "PO-1",
                     "Record ID": "RC-1", "Approved By": "Approver", "_row": 2}]
        with patch.dict("os.environ", {}, clear=True):
            _, moves, problems = ledger_sources.build_inputs("client-x", [], receipts, [], skus={"A1"})
        self.assertEqual((moves[0].identity, problems), ("Receipts:RC-1", []))


class ReaderPathTests(unittest.TestCase):
    """Missing Receipts or Adjustments tabs, read through calculate_client(), withhold the estimate."""
    HEADERS = {"Manual Counts": ["Record ID", "Count Date", "SKU", "Count Quantity", "Count Type",
                                 "Approval Status", "Approved By"],
               "Receipts": ["Record ID", "Receipt Date", "SKU", "Quantity", "PO / Tracking", "Approval Status",
                            "Approved By"],
               "Adjustments & Reships": ["Record ID", "Effective Date", "SKU", "Quantity Delta",
                                         "Approval Status", "Approved By"]}

    def result(self, missing=()):
        import client_rules
        import eod
        from datetime import datetime
        from zoneinfo import ZoneInfo
        today = datetime.now(ZoneInfo("America/New_York")).date()
        sku = client_rules.package("puravita").skus[0]
        report = eod.DayReport(day=today, skus=(sku,))
        reader = ledger_sources.SheetReader.__new__(ledger_sources.SheetReader)
        reader.daily_sales = lambda numbered=False: ([], [])

        def batch(ranges, optional=False):
            tab = ranges[0].split("'")[1]
            return [None] * len(ranges) if tab in missing else [[self.HEADERS[tab]]] * len(ranges)
        reader.batch = batch
        entry = {**VALID, "cutoff_day": today.isoformat(), "included_receipts": []}
        env = {"INVENTORY_BASELINES_JSON": json.dumps({"puravita": {sku: entry}}),
               "INVENTORY_ESTIMATES_ENABLED": "true"}
        ledger_sources._cache.clear()
        with patch("ledger_sources.SheetReader", return_value=reader), patch.dict("os.environ", env, clear=True), \
                patch("eod.build_eod", return_value={today: report}):
            out = ledger_sources.calculate_client("puravita", "sheet", {})
        ledger_sources._cache.clear()
        return next(r for r in out["skus"] if r["sku"] == sku)

    def test_all_tabs_present_returns_a_labelled_number(self):
        r = self.result()
        self.assertEqual((r["basis"], r["calculated"]), ("ESTIMATE", 1000))
        self.assertNotEqual(r["status"], "VERIFIED")

    def test_missing_receipts_or_adjustments_tab_withholds(self):
        for tab in ("Receipts", "Adjustments & Reships"):
            with self.subTest(tab):
                r = self.result(missing={tab})
                self.assertEqual((r["calculated"], r["status"]), (None, "INCOMPLETE"))


class DisplayTests(unittest.TestCase):
    def ledger_view(self, estimate_state="IN_USE"):
        return {"data_through": "2027-01-06", "fetched_at": "x", "skus": [{
            "sku": "A1", "status": "ESTIMATE", "reasons": [], "calculated": 940, "basis": "ESTIMATE",
            "calculated_through": {"date": "2027-01-06", "moment": "end of day"}, "baseline": None,
            "estimate": {"state": estimate_state, "quantity": 1000, "cutoff_day": "2027-01-04",
                         "timing": "before_processing", "source": "synthetic", "set_by": "Setter",
                         "problem": None}}]}

    def test_evidence_row_shows_estimate_not_count(self):
        out = evidence.combine("client-x", ["A1"], {}, None, None, "off", self.ledger_view(), None)["skus"][0]
        self.assertIsNone(out["last_count"])
        self.assertEqual(out["estimate"]["quantity"], 1000)
        self.assertEqual(out["calculated"]["calculated_through"]["date"], "2027-01-06")
        self.assertIn("Only an estimate", out["physical_on_hand"]["reason"])
        self.assertEqual(out["physical_on_hand"]["state"], "UNKNOWN")

    def test_inactive_estimate_is_not_shown(self):
        out = evidence.combine("client-x", ["A1"], {}, None, None, "off", self.ledger_view("INACTIVE"),
                               None)["skus"][0]
        self.assertIsNone(out["estimate"])

    def test_card_and_calculated_view_label_estimates(self):
        with open("static/workspace.js") as f:
            js = f.read()
        self.assertIn("Estimate, not a count", js)
        self.assertIn("calculated through", js)
        self.assertNotIn("Counted ${esc(x.estimate", js)

    def test_daily_update_never_uses_the_ledger(self):
        with open("app.py") as f:
            source = f.read()
        block = source[source.index("def daily_update"):source.index("def daily_update") + 1500]
        self.assertNotIn("balances_verified", block)
        self.assertNotIn("calculate_clients", block)


if __name__ == "__main__":
    unittest.main()
