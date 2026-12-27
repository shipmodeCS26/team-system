"""Calculated inventory: client isolation, ledger math, approved-only inputs,
customer-data minimization, and the read-only endpoint."""
import base64
import json
import unittest
from datetime import date
from unittest.mock import MagicMock, patch

from werkzeug.security import generate_password_hash

import client_rules
import eod
import ledger
import ledger_sources
import rule_approvals
from app import app


def sale(n, items, org, created="9/10/26", tracking=None, voided="No"):
    return {"Tracking Code": tracking or f"T{n}", "Created Date": created, "Organization": org,
            "Order Name": f"#{n}", "Tracking Status": "pre-transit", "Voided": voided,
            "Mission Num": "M1", "Items": items, "Origin Address": "Miami, FL, 33166, US"}


class ClientRuleTests(unittest.TestCase):
    def test_alias_counts_csv_quantity_directly(self):
        rules = client_rules.package("puravita")
        usage = rules.order_usage("3x Puravita Magnesium Performance Capsules (CAP-MAGNESIUM-360)").usage
        self.assertEqual(usage, {"PVT001": 3})

    def test_fascial_code_maps_to_internal_sku(self):
        rules = client_rules.package("fascial-labs")
        self.assertEqual(rules.order_usage("1x TrueForm Fascial Release Support (FASCSUPP-1)").usage,
                         {"FAS001": 1})

    def test_unknown_code_is_listed_never_guessed(self):
        result = client_rules.package("nuerosmile").order_usage("1x Neurosmile Magnesium Spray (SPRAY-9)")
        self.assertEqual(result.usage, {"NEU001": 0, "NEU002": 0})
        self.assertEqual(len(result.unknown_items), 1)

    def test_unknown_client_gets_no_rules(self):
        self.assertIsNone(client_rules.package("claritymd"))

    def test_packages_never_share_skus(self):
        seen = {}
        for client_id, rules in client_rules.PACKAGES.items():
            for sku in rules.skus:
                self.assertNotIn(sku, seen, f"{sku} is in both {seen.get(sku)} and {client_id}")
                seen[sku] = client_id

    def test_other_clients_rows_never_count(self):
        rows = [sale(1, "1x TrueForm (FASCSUPP-1)", "Fascial Labs"),
                sale(2, "5x Replacement Filters (3 Pack)", "Muravai")]
        report = eod.build_eod(rows, client_rules.package("fascial-labs"))[date(2026, 9, 10)]
        self.assertEqual((report.orders, report.usage), (1, {"FAS001": 1}))
        self.assertTrue(report.needs_review)


class _Approved:
    client_id = "test-client"
    skus = ("A1",)
    labels = {"A1": "Product A"}
    status = "APPROVED"
    version = "v1"


RECORD = {"approver_role": "Business approver", "date": "2026-09-01", "version": "v1",
          "evidence_ref": "decision sheet item (test)"}
_approvals = patch.dict(rule_approvals.APPROVALS, {"test-client": RECORD})


def setUpModule():
    _approvals.start()


def tearDownModule():
    _approvals.stop()


def reports(day_usage, review=False):
    out = {}
    for day, qty in day_usage.items():
        r = eod.DayReport(day=day, skus=("A1",))
        r.usage["A1"] = qty
        if review:
            r.flags.append("check")
        out[day] = r
    return out


class LedgerTests(unittest.TestCase):
    def base(self, timing=ledger.AFTER, qty=1000):
        return {"A1": ledger.Baseline("A1", qty, date(2026, 9, 3), timing, "Carlos", "count")}

    def calc(self, baselines, usage, movements=(), rules=_Approved()):
        return ledger.calculate("x", rules, reports(usage), baselines, list(movements))["skus"][0]

    def test_closing_count_excludes_that_days_orders(self):
        row = self.calc(self.base(ledger.AFTER), {date(2026, 9, 3): 50, date(2026, 9, 4): 20})
        self.assertEqual((row.usage, row.calculated, row.status), (20, 980, "REVIEW"))

    def test_opening_count_includes_that_days_orders(self):
        row = self.calc(self.base(ledger.BEFORE), {date(2026, 9, 3): 50, date(2026, 9, 4): 20})
        self.assertEqual(row.calculated, 930)

    def test_no_approved_count_means_no_number(self):
        row = self.calc({}, {date(2026, 9, 4): 20})
        self.assertIsNone(row.calculated)
        self.assertEqual(row.status, "INCOMPLETE")

    def test_unclear_count_timing_is_not_guessed(self):
        row = self.calc(self.base("unclear: SPOT CHECK"), {date(2026, 9, 4): 20})
        self.assertIsNone(row.calculated)

    def test_negative_balance_is_kept_and_flagged(self):
        row = self.calc(self.base(qty=10), {date(2026, 9, 4): 13})
        self.assertEqual((row.calculated, row.status), (-3, "REVIEW"))

    def test_receipts_before_the_count_are_not_added_again(self):
        moves = [ledger.Movement("A1", 500, date(2026, 9, 1), "RECEIPT", "Carlos", event_id="R1"),
                 ledger.Movement("A1", 200, date(2026, 9, 5), "RECEIPT", "Carlos", event_id="R2")]
        row = self.calc(self.base(), {date(2026, 9, 4): 20, date(2026, 9, 5): 0}, moves)
        self.assertEqual((row.receipts, row.calculated), (200, 1180))

    def test_eod_review_blocks_verified(self):
        result = ledger.calculate("x", _Approved(), reports({date(2026, 9, 4): 5}, review=True),
                                  self.base(), [])["skus"][0]
        self.assertEqual(result.status, "REVIEW")

    def test_proposed_rules_never_verified(self):
        class Proposed(_Approved):
            status = "PROPOSED"
        self.assertEqual(self.calc(self.base(), {date(2026, 9, 4): 1}, rules=Proposed()).status, "REVIEW")

    def test_baseline_sku_without_mapping_is_withheld(self):
        baselines = {**self.base(), "B2": ledger.Baseline("B2", 5, date(2026, 9, 3), ledger.AFTER, "C", "c")}
        rows = ledger.calculate("x", _Approved(), reports({}), baselines, [])["skus"]
        self.assertEqual((rows[1].status, rows[1].calculated), ("INCOMPLETE", None))  # its sales can't be counted


class SourceInputTests(unittest.TestCase):
    def test_latest_approved_count_wins_and_timing_is_read(self):
        counts = [{"Count Date": "09/01/2026", "SKU": "MUR001", "Count Quantity": "10,785",
                   "Count Type": "PHYSICAL OPENING COUNT", "Approved By": "Carlos", "Approval Status": "APPROVED"},
                  {"Count Date": "09/03/2026", "SKU": "MUR001", "Count Quantity": "9,423",
                   "Count Type": "PHYSICAL CLOSING COUNT", "Approved By": "Carlos", "Approval Status": "APPROVED"}]
        with patch.dict("os.environ", {}, clear=True):
            baselines, _, problems = ledger_sources.build_inputs("muravai", counts, [], [])
        self.assertEqual(problems, [])
        self.assertEqual((baselines["MUR001"].quantity, baselines["MUR001"].timing), (9423, ledger.AFTER))

    def test_unapproved_rows_are_ignored(self):
        self.assertFalse(ledger_sources._is_approved({"Approval Status": "DRAFT", "Approved By": "x"}))
        self.assertFalse(ledger_sources._is_approved({"Approval Status": "APPROVED", "Approved By": ""}))

    def test_private_baselines_need_an_approver(self):
        env = {"INVENTORY_BASELINES_JSON": json.dumps({"fascial-labs": {
            "FAS001": {"quantity": "10,990", "date": "2026-09-03", "timing": "after_processing",
                       "approved_by": "Carlos"},
            "FAS002": {"quantity": "5", "date": "2026-09-03", "timing": "after_processing"}}})}
        with patch.dict("os.environ", env):
            result = ledger_sources.private_baselines("fascial-labs")
        self.assertEqual(list(result), ["FAS001"])
        self.assertEqual(result["FAS001"].quantity, 10990)

    def test_column_letters(self):
        self.assertEqual([ledger_sources.column_letter(i) for i in (0, 25, 26, 30)], ["A", "Z", "AA", "AE"])

    def test_customer_names_and_addresses_are_never_requested(self):
        header = ["Tracking Code", "Created Date", "Organization", "Order Name", "Order Alias", "Ship To Name",
                  "Ship To Company", "Ship To Street", "Ship To City", "Ship To State", "Ship To Postal Code",
                  "Ship To Country", "Carrier", "Service", "Rate", "Currency", "Weight lbs", "Zone",
                  "Tracking Status", "Est Delivery Date", "Voided", "Customs Type", "Mission Num", "Num Items",
                  "Items", "Item Lots", "Item Expirations", "Num Packages", "Packaging", "Origin Address"]
        reader = ledger_sources.SheetReader.__new__(ledger_sources.SheetReader)
        requested = []

        def fake_batch(ranges, optional=False):
            requested.extend(ranges)
            if ranges == ["'Daily Sales'!1:1"]:
                return [[header]]
            return [[header] if r.endswith("!1:1") else [["v"]] for r in ranges]

        reader.batch = fake_batch
        rows = reader.daily_sales()
        self.assertEqual(set(rows[0]), set(eod.REQUIRED_COLUMNS))
        for letter in "FGHIJK":  # Ship To Name .. Ship To Postal Code
            self.assertFalse(any(r.startswith(f"'Daily Sales'!{letter}2") for r in requested), letter)

    def test_missing_required_column_fails_closed(self):
        reader = ledger_sources.SheetReader.__new__(ledger_sources.SheetReader)
        reader.batch = MagicMock(return_value=[[["Tracking Code", "Created Date"]]])
        with self.assertRaises(ledger_sources.SourceError):
            reader.daily_sales()


class MalformedRowTests(unittest.TestCase):
    """Issue #73: an approved row that can't be read is named and holds the balance, never dropped."""
    def receipt(self, row=5, **change):
        record = {"Receipt Date": "09/02/2026", "SKU": "MUR001", "Quantity": "1,200", "PO / Tracking": "PO1",
                  "Approved By": "Carlos", "Approval Status": "APPROVED", "_row": row}
        record.update(change)
        return record

    def inputs(self, receipts=(), adjustments=(), counts=()):
        with patch.dict("os.environ", {}, clear=True):
            return ledger_sources.build_inputs("muravai", list(counts), list(receipts), list(adjustments),
                                               skus={"MUR001"})

    def test_good_receipt_is_counted_as_before(self):
        _, movements, problems = self.inputs([self.receipt()])
        self.assertEqual(problems, [])
        self.assertEqual([(m.sku, m.quantity, m.day) for m in movements], [("MUR001", 1200, date(2026, 9, 2))])

    def test_each_malformed_receipt_is_named_by_tab_and_row(self):
        cases = {
            "Receipts row 7: Receipt Date '' is blank or can't be read.": self.receipt(7, **{"Receipt Date": ""}),
            "Receipts row 8: Receipt Date 'soon' is blank or can't be read.": self.receipt(8, **{"Receipt Date": "soon"}),
            "Receipts row 9: Quantity 'abc' is not a whole number.": self.receipt(9, Quantity="abc"),
            "Receipts row 10: Quantity '12.7' is not a whole number.": self.receipt(10, Quantity="12.7"),
            "Receipts row 11: SKU is blank.": self.receipt(11, SKU=""),
            "Receipts row 12: SKU MUR999 is not in this client's rules.": self.receipt(12, SKU="MUR999"),
        }
        for message, record in cases.items():
            _, movements, problems = self.inputs([record])
            self.assertEqual((problems, movements), ([message], []), message)

    def test_malformed_count_and_adjustment_are_named(self):
        count = {"Count Date": "09/01/2026", "SKU": "MUR001", "Count Quantity": "", "_row": 4,
                 "Count Type": "PHYSICAL OPENING COUNT", "Approved By": "Carlos", "Approval Status": "APPROVED"}
        adjustment = {"Effective Date": "", "SKU": "MUR001", "Quantity Delta": "(5)", "_row": 3,
                      "Approved By": "Carlos", "Approval Status": "APPROVED"}
        baselines, _, problems = self.inputs(adjustments=[adjustment], counts=[count])
        self.assertNotIn("MUR001", baselines)
        self.assertEqual(problems, ["Manual Counts row 4: Count Quantity '' is not a whole number.",
                                    "Adjustments & Reships row 3: Effective Date '' is blank or can't be read."])

    def test_negative_and_comma_quantities_still_parse(self):
        self.assertEqual(ledger_sources.whole_number("1,200"), 1200)
        self.assertEqual(ledger_sources.whole_number("(5)"), -5)
        self.assertIsNone(ledger_sources.whole_number("12.7"))

    def test_sheet_rows_keep_their_physical_row_number(self):
        records = ledger_sources._records([["SKU", "Quantity"], ["A", "1"], ["", ""], ["B", "2"]])
        self.assertEqual([(r["SKU"], r["_row"]) for r in records], [("A", 2), ("B", 4)])

    def test_a_problem_holds_every_sku_of_the_client(self):
        reader = MagicMock()
        reader.daily_sales.return_value = ([], [])
        count = {"Count Date": "09/01/2026", "SKU": "MUR001", "Count Quantity": "100", "_row": 2,
                 "Count Type": "PHYSICAL CLOSING COUNT", "Approved By": "Carlos", "Approval Status": "APPROVED"}
        reader.approved_records.return_value = ([count], [self.receipt(6, Quantity="12.7")], [], [])
        ledger_sources._cache.clear()
        # Rules count as approved here so the only thing that can hold MUR001 is the bad receipt row.
        with patch("ledger_sources.SheetReader", return_value=reader), patch.dict("os.environ", {}, clear=True), \
                patch("ledger.approval_status", return_value="APPROVED"):
            result = ledger_sources.calculate_client("muravai", "sheet", {})
        ledger_sources._cache.clear()
        self.assertEqual(result["source_errors"], ["Receipts row 6: Quantity '12.7' is not a whole number."])
        mur001 = next(row for row in result["skus"] if row["sku"] == "MUR001")
        self.assertEqual((mur001["calculated"], mur001["status"]), (None, "INCOMPLETE"))
        self.assertIn(result["source_errors"][0], mur001["reasons"])
        self.assertFalse([row["sku"] for row in result["skus"] if row["status"] == "VERIFIED"])


class MissingTabTests(unittest.TestCase):
    """Issue #75: a missing ledger tab or column holds the balance and is named, never read as zero."""
    HEADERS = {
        "Manual Counts": ["Record ID", "Count Date", "SKU", "Count Quantity", "Count Type", "Approval Status",
                          "Approved By"],
        "Receipts": ["Receipt Date", "SKU", "Quantity", "PO / Tracking", "Approval Status", "Approved By"],
        "Adjustments & Reships": ["Effective Date", "SKU", "Quantity Delta", "Approval Status", "Approved By"],
    }
    ROWS = {
        "Manual Counts": [["C1", "09/01/2026", "MUR001", "100", "PHYSICAL CLOSING COUNT", "APPROVED", "Carlos"]],
        "Receipts": [["09/02/2026", "MUR001", "50", "PO1", "APPROVED", "Carlos"]],
        "Adjustments & Reships": [],
    }

    def reader(self, missing=(), headers=None):
        headers = {**self.HEADERS, **(headers or {})}
        reader = ledger_sources.SheetReader.__new__(ledger_sources.SheetReader)

        def batch(ranges, optional=False):
            tab = ranges[0].split("'")[1]
            if tab in missing:
                self.assertTrue(optional)
                return [None] * len(ranges)
            return [[headers[tab], *self.ROWS[tab]], [headers[tab]]]  # the tab's cells, then its heading row
        reader.batch = batch
        return reader

    def test_all_tabs_present_reads_as_before(self):
        counts, receipts, adjustments, problems = self.reader().approved_records()
        self.assertEqual((len(counts), len(receipts), adjustments, problems), (1, 1, [], []))

    def test_one_missing_tab_only_affects_itself(self):
        counts, receipts, adjustments, problems = self.reader(missing={"Adjustments & Reships"}).approved_records()
        self.assertEqual((len(counts), len(receipts), adjustments), (1, 1, []))
        self.assertEqual(problems, ["Adjustments & Reships tab not found; its rows are not counted, "
                                    "so balances can't be verified."])

    def test_missing_approval_column_is_named(self):
        receipts = [name for name in self.HEADERS["Receipts"] if name != "Approval Status"]
        _, rows, _, problems = self.reader(headers={"Receipts": receipts}).approved_records()
        self.assertEqual(rows, [])
        self.assertEqual(problems, ["Receipts tab is missing column(s): Approval Status; its rows are not "
                                    "counted, so balances can't be verified."])

    def test_manual_counts_may_be_missing_only_with_private_baselines(self):
        *_, problems = self.reader(missing={"Manual Counts"}).approved_records(private_counts=True)
        self.assertEqual(problems, [])
        *_, problems = self.reader(missing={"Manual Counts"}).approved_records()
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("Manual Counts tab not found"))

    def test_missing_receipts_tab_means_no_sku_is_verified(self):
        reader = self.reader(missing={"Receipts"})
        reader.daily_sales = lambda numbered=False: ([], [])
        ledger_sources._cache.clear()
        with patch("ledger_sources.SheetReader", return_value=reader), patch.dict("os.environ", {}, clear=True), \
                patch("ledger.approval_status", return_value="APPROVED"):
            result = ledger_sources.calculate_client("muravai", "sheet", {})
        ledger_sources._cache.clear()
        self.assertEqual(result["source_errors"], ["Receipts tab not found; its rows are not counted, "
                                                   "so balances can't be verified."])
        mur001 = next(row for row in result["skus"] if row["sku"] == "MUR001")
        self.assertEqual((mur001["calculated"], mur001["status"]), (None, "INCOMPLETE"))
        self.assertIn(result["source_errors"][0], mur001["reasons"])
        self.assertFalse([row["sku"] for row in result["skus"] if row["status"] == "VERIFIED"])


class CalculatedApiTests(unittest.TestCase):
    env = {"INVENTORY_SHEETS_ENABLED": "true", "INVENTORY_SHEETS_JSON": "{}",
           "INVENTORY_SERVICE_ACCOUNT_JSON": "{}", "WORKSPACE_USER": "owner",
           "WORKSPACE_PASSWORD_HASH": generate_password_hash("pw", method="pbkdf2:sha256"),
           "SECRET_KEY": "s"}

    def setUp(self):
        self.client = app.test_client()
        self.auth = {"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()}

    def test_switched_off_by_default(self):
        with patch.dict("os.environ", self.env):
            self.assertEqual(self.client.get("/api/inventory/calculated", headers=self.auth).status_code, 503)

    def test_requires_sign_in_and_reports_writes_disabled(self):
        with patch.dict("os.environ", {**self.env, "INVENTORY_LEDGER_ENABLED": "true"}):
            self.assertEqual(self.client.get("/api/inventory/calculated").status_code, 401)
            with patch("app.calculate_clients", return_value=[{"client_id": "muravai"}]) as calc:
                response = self.client.get("/api/inventory/calculated?client_id=muravai", headers=self.auth)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["writes"], "disabled")
            calc.assert_called_once_with(["muravai"])
            self.assertEqual(self.client.get("/api/inventory/calculated?client_id=zzz",
                                             headers=self.auth).status_code, 400)


class ApprovalRecordTests(unittest.TestCase):
    """Issue #70: "APPROVED" without an approval record never yields VERIFIED."""

    def calc(self, rules):
        base = {"A1": ledger.Baseline(sku="A1", quantity=10, day=date(2026, 9, 1), timing=ledger.AFTER,
                                     approved_by="Business approver", source="test")}
        return ledger.calculate("client", rules, reports({date(2026, 9, 2): 1}), base, [])

    def test_record_present_clears_the_approval_reason_but_never_verifies(self):
        result = self.calc(_Approved())
        self.assertEqual(result["rules_status"], "APPROVED")
        self.assertEqual((result["skus"][0].status, result["skus"][0].reasons), ("REVIEW", [ledger.NOT_RECONCILED]))

    def test_missing_record_is_review(self):
        class NoRecord(_Approved):
            client_id = "no-record"
        result = self.calc(NoRecord())
        self.assertEqual(result["rules_status"], "APPROVAL_RECORD_MISSING")
        self.assertEqual(result["skus"][0].status, "REVIEW")
        self.assertIn("no approval record", " ".join(result["skus"][0].reasons))

    def test_partial_or_null_record_is_review(self):
        for bad in (dict(RECORD, version="", evidence_ref=" "), dict.fromkeys(client_rules.APPROVAL_FIELDS, None)):
            with patch.dict(rule_approvals.APPROVALS, {"test-client": bad}):
                self.assertEqual(client_rules.approval_status(_Approved()), "APPROVAL_RECORD_MISSING", bad)
                self.assertEqual(self.calc(_Approved())["skus"][0].status, "REVIEW")

    def test_changed_rules_need_a_new_approval(self):
        class Changed(_Approved):
            version = "v2"  # the package changed; the record still names v1
        self.assertEqual(client_rules.approval_status(Changed()), "APPROVAL_RECORD_MISSING")
        self.assertEqual(self.calc(Changed())["skus"][0].status, "REVIEW")

    def test_alias_package_version_follows_its_rules(self):
        first = client_rules.AliasRules("c", "C", {"A": "S1"}, {"S1": "One"}, "APPROVED", "src")
        same = client_rules.AliasRules("c", "C", {"A": "S1"}, {"S1": "One"}, "APPROVED", "src")
        changed = client_rules.AliasRules("c", "C", {"A": "S2"}, {"S2": "One"}, "APPROVED", "src")
        self.assertEqual(first.version, same.version)
        self.assertNotEqual(first.version, changed.version)

    def test_changed_behavior_code_needs_a_new_approval(self):
        """Issue #77: changing the code that applies a package's rules invalidates its approval."""
        import eod, muravai_rules, rule_version
        real_source = rule_version.source
        alias = client_rules.AliasRules("c", "C", {"A": "S1"}, {"S1": "One"}, "APPROVED", "src")
        for rules, behavior in ((alias, [client_rules.AliasRules, eod]),
                                (muravai_rules.RULES, [muravai_rules, eod])):
            record = dict(RECORD, version=rules.version)
            with patch.dict(rule_approvals.APPROVALS, {rules.client_id: record}), \
                    patch.object(type(rules), "status", "APPROVED", create=True):
                self.assertEqual(client_rules.approval_status(rules), "APPROVED")
                for changed in behavior:
                    edited = lambda obj, changed=changed: real_source(obj) + ("\n# edited" if obj is changed else "")
                    with patch("rule_version.source", side_effect=edited):
                        self.assertEqual(client_rules.approval_status(rules), "APPROVAL_RECORD_MISSING",
                                         (rules.client_id, getattr(changed, "__name__", changed)))
                self.assertEqual(client_rules.approval_status(rules), "APPROVED")

    def test_every_panel_publishes_the_same_rule_status(self):
        """No module may publish a package's raw status; all go through approval_status."""
        import pathlib, re
        raw = re.compile(r"""["']rules?_status["']\s*:\s*(?:getattr\()?rules\b|["']rules["']\s*:\s*getattr\(rules""")
        here = pathlib.Path(__file__).resolve().parent
        offenders = [p.name for p in here.glob("*.py") if not p.name.startswith("test_") and raw.search(p.read_text())]
        self.assertEqual(offenders, [])

    def test_muravai_has_no_record_yet(self):
        self.assertEqual(client_rules.approval_status(client_rules.package("muravai")), "APPROVAL_RECORD_MISSING")


if __name__ == "__main__":
    unittest.main()
