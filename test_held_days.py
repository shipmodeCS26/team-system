"""#123 part B: an item nobody can identify withholds every total that depends on it.

A withheld number is null and says so. It is never 0 and never the part that could be read.
Made-up shipments only.
"""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import client_rules
import daily_orders
import eod
import eod_check
import eod_cli
import inventory
import ledger
import ledger_sources
import muravai_rules
import order_check
import report_package
import ssk_sales
import ssk_source
import test_eod_report as reports_fixture
from test_daily_orders import DAY, TODAY, compare, item, kinds, order
from test_muravai_rules import row
from test_sheet_balances import Case, adjustment, count, receipt, sale

RULES = muravai_rules.RULES
GOOD, OTHER = "2x THE FILTERED SHOWERHEAD (showerhead)", "1x Mystery Widget (widget)"
MIXED = f"{GOOD}; {OTHER}"
D1, D2, D3 = date(2026, 9, 1), date(2026, 9, 2), date(2026, 9, 3)
# One clear order per client, and each code whose unit count nobody has approved.
CLEAR = {"muravai": GOOD, "fascial-labs": "2x Support (FASCSUPP-1)", "puravita": "2x Capsules (CAP-MAGNESIUM-360)",
         "nuerosmile": "2x Nerve Support (NEURO-120)"}
UNCLEAR = {"an unknown item": OTHER, "a known and an unknown item": MIXED, "blank Items": "", "only separators": " ; ;",
           "a line that can't be read": "two showerheads", "a known item with an unreadable line": f"{GOOD}; lots",
           "quantity 0": "0x THE FILTERED SHOWERHEAD (showerhead)",
           "a kit whose parts don't line up": "2x Teflon Tape; 1x Shower Hose",
           "a set of several products": "1x Shower Hose & Connector Set (hose and connector set)",
           "a single filter": "1x Replacement Filters (1filter)", "filters with no pack size": "1x Replacement Filters"}


def rows_for(client, *items, created="9/1/26"):
    return [{**row(n, text, created=created), "Organization": client_rules.package(client).organization}
            for n, text in enumerate(items, start=1)]


def day(*rows, on=D1):
    return eod.build_eod(list(rows), RULES)[on]


class HeldDayTests(unittest.TestCase):
    """eod.py: the one definition."""

    def withheld(self, report):
        self.assertTrue(report.held)
        self.assertTrue(report.needs_review)
        self.assertEqual((report.usage, report.usage_by_origin, report.total_units), (None, None, None))

    def test_every_unclear_shipment_withholds_the_whole_day(self):
        for name, items in UNCLEAR.items():
            with self.subTest(name):
                self.withheld(day(row(1, GOOD), row(2, items)))
                self.withheld(day(row(1, items)))

    def test_a_withheld_quantity_is_never_turned_into_zeros(self):
        report = eod.DayReport(day=D1, skus=RULES.skus, usage=None, usage_by_origin=None, held=["x"])
        self.assertEqual((report.usage, report.total_units), (None, None))

    def test_the_part_that_was_read_is_kept_for_the_audit_only(self):
        report = day(row(1, MIXED))
        self.assertEqual(report.recognized["MUR002"], 2)
        self.assertEqual(day(row(1, GOOD)).recognized, {})

    def test_a_clear_day_is_unchanged(self):
        for client, items in CLEAR.items():
            with self.subTest(client):
                rules = client_rules.package(client)
                report = eod.build_eod(rows_for(client, items, items), rules)[D1]
                self.assertEqual((report.held, report.needs_review, report.total_units), ([], False, 4))
                self.assertEqual(report.usage_by_origin, {"Miami": report.usage})

    def test_every_pending_code_withholds_its_day(self):
        tested = 0
        for client, rules in client_rules.PACKAGES.items():
            for code in getattr(rules, "pending", {}):
                with self.subTest(client=client, code=code):
                    tested += 1
                    self.withheld(eod.build_eod(rows_for(client, CLEAR[client], f"1x Pack ({code})"), rules)[D1])
        self.assertGreater(tested, 0)

    def test_voided_and_other_store_rows_never_hold_a_day(self):
        report = day(row(1, GOOD), row(2, OTHER, voided="Yes"), {**row(3, OTHER), "Organization": "Other Store"})
        self.assertEqual((report.held, report.usage["MUR002"]), ([], 2))

    def test_other_days_are_not_held(self):
        out = eod.build_eod([row(1, GOOD), row(2, OTHER, created="9/2/26"), row(3, GOOD, created="9/3/26")], RULES)
        self.assertEqual([bool(out[d].held) for d in (D1, D2, D3)], [False, True, False])
        self.assertEqual(out[D3].usage["MUR002"], 2)

    def test_fixing_the_item_brings_the_day_back(self):
        self.withheld(day(row(1, GOOD), row(2, OTHER)))
        self.assertEqual(day(row(1, GOOD), row(2, GOOD)).usage["MUR002"], 4)

    def test_a_real_zero_stays_zero(self):
        report = day(row(1, GOOD, voided="Yes"))
        self.assertEqual((report.held, report.total_units, report.usage["MUR002"]), ([], 0, 0))

    def test_an_exact_repeat_is_counted_once_and_holds_nothing(self):
        report = day(row(1, GOOD, order="#1", tracking="T"), row(2, GOOD, order="#1", tracking="T"))
        self.assertEqual((report.held, report.usage["MUR002"], report.needs_review), ([], 2, True))

    def test_a_repeat_with_other_details_holds_whichever_row_comes_first(self):
        known, unknown = (row(1, GOOD, order="#1", tracking="T"), row(1, OTHER, order="#1", tracking="T"))
        for first, second in ((known, unknown), (unknown, known),
                              (known, row(1, "1x " + GOOD[3:], order="#1", tracking="T")),
                              (known, row(1, GOOD, order="#2", tracking="T"))):
            with self.subTest(first=first["Items"], second=second["Items"]):
                self.withheld(day(first, second))

    def test_a_repeat_on_another_date_holds_both_dates_and_no_other(self):
        for items in (GOOD, OTHER):
            for first, second in ((GOOD, items), (items, GOOD)):
                out = eod.build_eod([row(1, first, order="#1", tracking="T"),
                                     row(1, second, order="#1", tracking="T", created="9/2/26"),
                                     row(3, GOOD, created="9/3/26")], RULES)
                with self.subTest(first=first, second=second):
                    self.withheld(out[D1])
                    self.withheld(out[D2])
                    self.assertEqual(out[D3].usage["MUR002"], 2)
                    self.assertNotIn("No voids, duplicates", eod.audit_statement(out[D1]))

    def test_a_split_order_is_held_only_by_its_unclear_parcel(self):
        self.assertEqual(day(row(1, GOOD, order="#1"), row(2, "1x Replacement Filters (3 Pack)", order="#1")).held, [])
        self.withheld(day(row(1, GOOD, order="#1"), row(2, OTHER, order="#1")))

    def test_the_eod_text_has_no_quantity_to_paste(self):
        report = day(row(1, MIXED), row(2, "7x THE FILTERED SHOWERHEAD"))
        text = eod.eod_message(report, labels=RULES.labels)
        self.assertIn("INCOMPLETE", text)
        self.assertIn("Mystery Widget", text)
        for leak in ("\t", "Total units", "MUR002", "9"):
            self.assertNotIn(leak, text.replace("09/01/2026", ""))
        self.assertIn("INCOMPLETE", eod.audit_statement(report))

    def test_the_eod_text_for_a_clear_day_is_unchanged(self):
        text = eod.eod_message(day(row(1, GOOD)), labels=RULES.labels)
        self.assertIn("Total units: 2", text)
        self.assertIn("09/01/2026\tMUR002\t2\tEOD", text)
        self.assertNotIn("INCOMPLETE", text)


class Approved:
    skus, labels, status, client_id, version = ("A1",), {"A1": "A"}, "APPROVED", "x", "v"


def held_reports(usage, held):
    out = {}
    for on, qty in usage.items():
        out[on] = eod.DayReport(day=on, skus=("A1",))
        out[on].usage["A1"] = qty
    for on in held:
        out[on] = eod.DayReport(day=on, skus=("A1",), orders=1)
        out[on].usage = out[on].usage_by_origin = None
        out[on].held = ["an item"]
    return out


class LedgerTests(unittest.TestCase):
    """The balance from an approved count and from an estimate, given the same days."""
    USAGE = {date(2026, 9, n): 10 for n in (3, 4, 5, 6)}

    def calc(self, basis, held=(), timing=ledger.AFTER, zero=None):
        base, estimates = {}, {}
        if basis == "APPROVED":
            base = {"A1": ledger.Baseline("A1", 100, D3, timing, "Checker", "count")}
        else:
            estimates = {"A1": ledger.Estimate(
                sku="A1", quantity=100, day=D3, timing=timing, aligned="x", aligned_checked_by="C", source="made up",
                set_by="S", included_receipts=frozenset(), receipts_reviewed_by="R")}
        moves = [ledger.Movement("A1", 5, date(2026, 9, 4), "RECEIPT", "A", "PO", "R1", "Receipts")]
        with patch("ledger.approval_status", return_value="APPROVED"):
            return ledger.calculate("x", Approved(), held_reports(self.USAGE, held), base, moves, estimates=estimates,
                                    estimates_enabled=True, zero_days=zero or {}, today=date(2026, 9, 7))["skus"][0]

    def withheld(self, result, on):
        self.assertEqual((result.calculated, result.usage, result.receipts, result.adjustments), (None,) * 4)
        self.assertEqual((result.status, result.calculated_through), ("INCOMPLETE", None))
        self.assertIn(on, " ".join(result.reasons))

    def test_a_needed_day_withholds_the_balance_and_names_the_date(self):
        for basis in ("APPROVED", "ESTIMATE"):
            for n in (4, 5, 6):
                with self.subTest(basis=basis, day=n):
                    self.withheld(self.calc(basis, [date(2026, 9, n)]), f"09/0{n}")

    def test_the_proof_stops_before_the_first_held_day(self):
        self.assertEqual(self.calc("APPROVED", [date(2026, 9, 5), date(2026, 9, 6)]).proven_through["date"], "2026-09-04")
        self.assertIsNone(self.calc("APPROVED", [date(2026, 9, 4)]).proven_through)

    def test_the_count_moment_decides_whether_its_own_day_matters(self):
        for basis in ("APPROVED", "ESTIMATE"):
            with self.subTest(basis):
                self.assertEqual(self.calc(basis, [D3], ledger.AFTER).calculated, 75)
                self.withheld(self.calc(basis, [D3], ledger.BEFORE), "09/03")

    def test_days_before_the_count_and_after_the_cutoff_are_not_needed(self):
        for basis in ("APPROVED", "ESTIMATE"):
            for on in (D2, date(2026, 9, 7), date(2026, 9, 8)):
                with self.subTest(basis=basis, day=on):
                    self.assertEqual(self.calc(basis, [on]).calculated, 75)

    def test_a_confirmed_zero_never_covers_a_held_day(self):
        on = date(2026, 9, 5)
        for basis in ("APPROVED", "ESTIMATE"):
            with self.subTest(basis):
                self.withheld(self.calc(basis, [on], zero={on: "Confirmer"}), "09/05")

    def test_a_withheld_balance_never_claims_a_covered_date(self):
        self.USAGE = {D3: 10, date(2026, 9, 4): 10, date(2026, 9, 6): 10}      # Sep 5 is missing
        for basis in ("APPROVED", "ESTIMATE"):
            with self.subTest(basis):
                self.withheld(self.calc(basis), "09/05")


class SheetSourceTests(Case):
    def test_a_held_day_reaches_the_balance_and_the_latest_card(self):
        for items in ("1x Mystery (nope)", "", "lots"):
            with self.subTest(items):
                ledger_sources._cache.clear()
                out = self.client(sales=[sale(4), sale(5), sale(6), sale(6, Items=items)])
                self.assertEqual({(r["calculated"], r["usage"], r["calculated_through"]) for r in out["skus"]}, {(None,) * 3})
                latest = out["latest_eod"]
                self.assertEqual((latest["usage"], latest["total_units"], latest["held"]), (None, None, True))
                self.assertEqual((latest["orders"], latest["needs_review"]), (2, True))
                self.assertNotIn("in these totals", latest["audit"])
                json.dumps(out)

    def test_a_held_day_the_count_already_includes_changes_nothing(self):
        clean = self.row()
        ledger_sources._cache.clear()
        row = self.row(sales=[sale(3, Items="1x Mystery (nope)"), sale(4), sale(5), sale(6)])
        self.assertEqual((row["calculated"], row["calculated_through"]), (clean["calculated"], clean["calculated_through"]))

    def test_an_estimate_is_withheld_from_the_sheet_source_too(self):
        sku = client_rules.package("puravita").skus[0]
        estimate = ledger.Estimate(sku=sku, quantity=100, day=D3, timing=ledger.AFTER, aligned="closing",
                                   aligned_checked_by="C", source="made up", set_by="S", included_receipts=frozenset(),
                                   receipts_reviewed_by="R")
        for items, expected in ((None, False), ("1x Mystery (nope)", True)):
            ledger_sources._cache.clear()
            sales = [sale(4), sale(5), sale(6)] + ([sale(6, Items=items)] if items else [])
            with patch("ledger_sources.estimates_enabled", return_value=True), \
                    patch("ledger_sources.private_estimates", return_value={sku: estimate}):
                out = self.client(sales=sales, counts=[])
            found = next(r for r in out["skus"] if r["sku"] == sku)
            self.assertEqual(found["calculated"] is None, expected, found["reasons"])
            self.assertEqual(found["calculated_through"] is None, expected)


SSK_ENV = {"SSK_API_ENABLED": "true", "SSK_API_KEY_ALL": "made-up", "INVENTORY_SALES_SOURCE_JSON": '{"puravita": "ssk"}'}


def shipment(sid, on, lines=None, packages=None, void=None):
    lines = lines if lines is not None else [("CAP-MAGNESIUM-360", 1)]
    return {"id": sid, "createdAt": f"{on}T15:00:00Z", "trackingCode": f"TRK{sid}", "voidStatus": void,
            "order": {"name": f"#{sid}"}, "packages": packages if packages is not None else [{"lineItems": [
                {"quantity": qty, "productVariant": {"sku": sku, "product": {"name": "Capsules"}}} for sku, qty in lines]}]}


class ShipSidekickSourceTests(unittest.TestCase):
    """The same boundary when usage comes from ShipSidekick, which has no Sheet row checks behind it."""

    def client(self, *shipments):
        ledger_sources._cache.clear()
        self.addCleanup(ledger_sources._cache.clear)
        today = datetime.now(ledger_sources.ZoneInfo("America/New_York")).date()
        self.days = [today - timedelta(days=n) for n in (3, 2, 1)]
        rows = [ssk_sales.to_sales_row(s, "PuraVita") for s in shipments]
        reader = ledger_sources.SheetReader.__new__(ledger_sources.SheetReader)
        reader.approved_records = lambda wanted: ([], [], [], [])
        base = {"PVT001": ledger.Baseline("PVT001", 100, today - timedelta(days=4), ledger.AFTER, "C", "count")}
        with patch("ledger_sources.SheetReader", return_value=reader), patch.dict("os.environ", SSK_ENV, clear=True), \
                patch("ledger_sources.build_inputs", return_value=(base, [], [])), \
                patch("ssk_sales.snapshot", return_value={"rows": rows, "covered": self.days, "read_at": "now"}):
            out = ledger_sources.calculate_client("puravita", "sheet", {})
        return next(r for r in out["skus"] if r["sku"] == "PVT001"), out["latest_eod"]

    def on(self, back):
        return (datetime.now(ledger_sources.ZoneInfo("America/New_York")).date() - timedelta(days=back)).isoformat()

    def test_clear_days_and_empty_days_still_calculate(self):
        row, latest = self.client(shipment(1, self.on(3)), shipment(2, self.on(1)))
        self.assertEqual((row["calculated"], row["usage"]), (98, 2))
        self.assertEqual((latest["total_units"], latest["held"]), (1, False))

    def test_blank_or_malformed_contents_withhold(self):
        good = {"lineItems": [{"quantity": 1, "productVariant": {"sku": "CAP-MAGNESIUM-360", "product": {"name": "C"}}}]}
        for name, bad in {"no packages": {"packages": []}, "an empty package": {"packages": [{"lineItems": []}]},
                          "one good and one empty package": {"packages": [good, {"lineItems": []}]},
                          "one good package and one that isn't a package": {"packages": [good, None]},
                          "an unknown code": {"lines": [("NOPE", 1)]}, "quantity 0": {"lines": [("CAP-MAGNESIUM-360", 0)]},
                          "quantity as text": {"lines": [("CAP-MAGNESIUM-360", "2")]}}.items():
            with self.subTest(name):
                row, latest = self.client(shipment(1, self.on(3)), shipment(2, self.on(2)), shipment(3, self.on(1), **bad))
                self.assertEqual((row["calculated"], row["usage"], row["status"]), (None, None, "INCOMPLETE"))
                self.assertEqual(row["proven_through"]["date"], self.on(2))
                self.assertEqual((latest["usage"], latest["total_units"], latest["held"]), (None, None, True))

    def test_a_voided_unknown_shipment_holds_nothing(self):
        row, _ = self.client(shipment(1, self.on(3)), shipment(2, self.on(1), [("NOPE", 1)], void="approved"))
        self.assertEqual(row["calculated"], 99)


class RecountTests(unittest.TestCase):
    """The report check, the command-line report and the saved package."""

    def setUp(self):
        self.source = inventory.parse_dashboard(reports_fixture.SHEETS["muravai"])
        approved = patch("client_rules.approval_status", return_value="APPROVED")
        approved.start()
        self.addCleanup(approved.stop)

    def rows(self, *items):
        return [reports_fixture.row("muravai", "9/28/26", text, f"T{n}", f"#{n}") for n, text in enumerate(items)]

    def check(self, rows, **options):
        return eod_check.check("muravai", self.source, rows, csv_name="made-up.csv", **options)

    def withheld(self, result):
        self.assertEqual(result["status"], eod_check.REVIEW, result["reasons"])
        self.assertTrue(result["checks"])
        for line in result["checks"]:
            self.assertIsNone(line["csv"])
            self.assertNotIn("gap", line)
            self.assertNotEqual(line["sheet"], "")                 # the Sheet's own figure stays
        self.assertNotRegex(" ".join(result["reasons"]), r"recount is \d|ShipSidekick shows \d|gap")
        self.assertIn("withheld", " ".join(result["reasons"]))

    def test_a_clear_recount_still_verifies(self):
        result = self.check(self.rows("4x Replacement Filters, 3-Pack"))
        self.assertEqual((result["status"], result["checks"][0]["csv"]), (eod_check.VERIFIED, 4))

    def test_every_unclear_shipment_withholds_the_recount(self):
        for name, items in UNCLEAR.items():
            with self.subTest(name):
                self.withheld(self.check(self.rows("4x Replacement Filters, 3-Pack", items)))

    def test_confirming_no_shipments_never_covers_an_unclear_one(self):
        for rows in (self.rows(OTHER), self.rows("")):
            result = self.check(rows, no_shipments_confirmed=True)
            self.withheld(result)
            self.assertNotIn("no_shipments_confirmed", result)

    def test_rows_that_may_belong_to_the_day_withhold_the_recount(self):
        good = self.rows("4x Replacement Filters, 3-Pack")
        for name, extra in {"no readable date": {"Created Date": "soon"}, "the same tracking code on another date":
                            {"Created Date": "9/27/26", "Tracking Code": "T0"}, "Voided is an error": {"Voided": "#REF!"}}.items():
            for items in (OTHER, GOOD):              # the row's own items may be perfectly clear
                unsure = {**self.rows("1x x", items)[1], **extra}
                for rows in ([*good, unsure], [unsure, *good]):
                    with self.subTest(name, items=items):
                        self.withheld(self.check(rows))
        only = [{**good[0], "Created Date": "soon"}]
        result = self.check(only, no_shipments_confirmed=True)
        self.withheld(result)

    def test_the_command_line_report_is_held_without_a_partial_figure(self):
        import csv
        with tempfile.TemporaryDirectory() as folder:
            paths = {n: os.path.join(folder, n) for n in ("dashboard.json", "rows.csv", "out")}
            with open(paths["dashboard.json"], "w") as handle:
                json.dump({"values": reports_fixture.SHEETS["muravai"]}, handle)
            with open(paths["rows.csv"], "w", newline="") as handle:
                rows = self.rows("37x Replacement Filters, 3-Pack", OTHER)
                writer = csv.DictWriter(handle, list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                code = eod_cli.main(["muravai", "--dashboard", paths["dashboard.json"], "--csv", paths["rows.csv"],
                                     "--out", paths["out"]])
            with open(os.path.join(paths["out"], "muravai-report.json")) as handle:
                saved = json.load(handle)
        self.assertEqual(code, 2)
        self.assertIn("HOLD, DO NOT SEND", out.getvalue())
        self.assertNotIn("37", out.getvalue())
        self.withheld(saved["report"]["check"])
        self.assertFalse(saved["report"]["ready_to_send"])

    def test_the_saved_package_rebuilds_the_same_held_report(self):
        package = report_package.freeze("muravai", "Muravai", self.source, self.rows(MIXED), csv_name="made-up.csv")
        built = report_package._build(package["inputs"])
        self.withheld(built["check"])
        self.assertFalse(built["ready_to_send"])


FULL = {"MUR001": 0, "MUR002": 2, "MUR003": 0, "MUR004": 0, "MUR005": 0}
SHEET = {"as_of": "01 Sep 2026", "rows": [{"product": "Filtered Showerhead", "shipped": "2"}]}
EARLIER, LATER = "2026-08-31T15:00:00Z", "9/3/26"
SHOP = [item("THE FILTERED SHOWERHEAD", 2, "showerhead")]
ODD = [*SHOP, item("Mystery Widget", 1)]
SHOPIFY, SHIPPED, SOLD = "shopify_ordered", "eod_shipped", "sheet_sold"
DIFF, WAIT, REST, SHEET_DIFF = "eod_minus_shopify", "timing", "unexplained", "sheet_minus_eod"
EVERY = (SHOPIFY, SHIPPED, SOLD, DIFF, WAIT, REST, SHEET_DIFF)


class DailyOrdersTests(unittest.TestCase):
    def columns(self, result, withheld):
        for line in [*result["rows"], result["totals"]]:
            self.assertEqual({key for key in EVERY if line[key] is None}, set(withheld), line)
        self.assertEqual(set(result["withheld"]), set(withheld))

    def test_a_clear_day_withholds_nothing_and_shows_real_zeros(self):
        result = compare([order("#1", SHOP)], [row(1, GOOD, order="#1")], SHEET)
        self.columns(result, ())
        self.assertEqual([r[SHIPPED] for r in result["rows"]], list(FULL.values()))
        self.assertEqual(result["notes"], [])

    def test_an_unclear_shipment_withholds_the_shipped_side(self):
        for name, items in UNCLEAR.items():
            with self.subTest(name):
                result = compare([order("#1", SHOP), order("#2", SHOP)],
                                 [row(1, GOOD, order="#1"), row(2, items, order="#2")], SHEET)
                self.columns(result, (SHIPPED, DIFF, WAIT, REST, SHEET_DIFF))
                self.assertEqual(result["totals"][SHOPIFY], 4)
                self.assertIn("withheld", " ".join(result["notes"]))

    def test_an_unclear_order_withholds_the_shopify_side(self):
        for name, items in {"unknown": ODD, "kit parts": [item("Teflon Tape", 2), item("Shower Hose", 1)],
                            "quantity 0": [item("THE FILTERED SHOWERHEAD", 0)], "no lines": []}.items():
            with self.subTest(name):
                result = compare([order("#1", items)], [row(1, GOOD, order="#1")], SHEET)
                self.columns(result, (SHOPIFY, DIFF, WAIT, REST))
                self.assertEqual(result["totals"][SHIPPED], 2)

    def test_cancelled_test_and_other_day_orders_withhold_nothing(self):
        result = compare([order("#1", SHOP), order("#2", ODD, cancelled="x"), order("#3", ODD, test=True),
                          order("#4", ODD, created=EARLIER)], [row(1, GOOD, order="#1")], SHEET)
        self.columns(result, ())

    def test_a_label_on_another_day_can_withhold_the_timing_alone(self):
        later = compare([order("#1", SHOP), order("#2", SHOP)],
                        [row(1, GOOD, order="#1"), row(2, OTHER, order="#2", created=LATER)], SHEET)
        earlier = compare([order("#1", SHOP), order("#2", SHOP, created=EARLIER)],
                          [row(1, GOOD, order="#1"), row(2, OTHER, order="#2", created="8/31/26"),
                           row(3, GOOD, order="#2")], SHEET)
        for name, result, shipped in (("later", later, 2), ("earlier", earlier, 4)):
            with self.subTest(name):
                self.columns(result, (WAIT, REST))
                self.assertEqual(result["totals"][SHIPPED], shipped)

    def test_an_unclear_earlier_order_shipped_that_day_withholds_the_timing_alone(self):
        for odd in (order("#2", ODD, created=EARLIER), order("#2", SHOP, created=EARLIER, truncated=True)):
            result = compare([order("#1", SHOP), odd], [row(1, GOOD, order="#1"), row(2, GOOD, order="#2")], SHEET)
            self.columns(result, (WAIT, REST))

    def test_no_units_are_listed_for_an_unclear_order(self):
        cases = {"not in ShipSidekick": compare([order("#1", ODD, fulfillment="UNFULFILLED")], [], SHEET),
                 "fulfilled without a label": compare([order("#1", ODD)], [], SHEET),
                 "not in Shopify": compare([], [row(1, MIXED, order="#1")], SHEET, lookups={"found": {
                     "#1": {"orders": [], "search_complete": True}}, "all_orders": True})}
        for name, result in cases.items():
            with self.subTest(name):
                listed = [o for kind in result["exceptions"] + result["timing_orders"] for o in kind["orders"]]
                self.assertTrue(listed)
                self.assertEqual([o["units"] for o in listed], [{}] * len(listed))

    def test_a_repeated_code_with_other_details_withholds_across_dates(self):
        for first, second in (("9/1/26", LATER), (LATER, "9/1/26")):
            rows = [row(1, GOOD, order="#1", tracking="T", created=first), row(1, OTHER, order="#1", tracking="T", created=second)]
            result = compare([order("#1", SHOP)], rows, SHEET)
            self.columns(result, (SHIPPED, DIFF, WAIT, REST, SHEET_DIFF))
            self.assertNotIn("quantity_mismatch", kinds(result))

    def test_a_repeated_code_on_other_dates_withholds_the_timing_of_both_orders(self):
        # Order #1 was placed on the day. Its only label is on a later date and shares its code with order #9.
        mine, other = (row(1, GOOD, order="#1", tracking="T", created=LATER), row(1, GOOD, order="#9", tracking="T", created="9/4/26"))
        for pair in ([mine, other], [other, mine]):
            result = compare([order("#1", SHOP), order("#2", SHOP)], [row(2, GOOD, order="#2"), *pair], SHEET)
            self.columns(result, (WAIT, REST))
            self.assertNotIn("not_in_ssk", kinds(result))
            self.assertNotIn("fulfilled_not_in_ssk", kinds(result))

    def test_a_missing_day_is_missing_not_withheld(self):
        result = compare([order("#1", SHOP)], [row(1, GOOD, created="8/31/26")], SHEET)
        self.assertIsNone(result["totals"][SHIPPED])
        self.assertEqual(result["withheld"], [])
        self.assertIn("no labels for this day", " ".join(result["notes"]))

    def test_a_repeat_asks_shopify_for_nothing_more(self):
        rows = [row(1, GOOD, order="#1", tracking="T"), row(1, OTHER, order="#77", tracking="T")]
        self.assertEqual(daily_orders.lookup_names("muravai", DAY, {"orders": []}, rows), ["#1"])

    def test_the_order_check_still_refuses_unclear_items(self):
        for items in (ODD, [item("Teflon Tape", 2), item("Shower Hose", 1)]):
            out = order_check.check("muravai", {"items": SHOP}, [{**order("#1", items), "fulfillment_count": 1}])
            self.assertIn("items_unverified", out["flags"])


class ParityTests(unittest.TestCase):
    def test_a_day_held_on_either_side_is_listed_and_not_compared(self):
        clear, held = eod.build_eod([row(1, GOOD)], RULES), eod.build_eod([row(1, MIXED)], RULES)
        for sheet, ssk in ((clear, held), (held, clear), (held, held), (held, {})):
            out = ssk_sales.parity(sheet, ssk, [D1], RULES.skus)
            self.assertEqual((out["days_held"], out["days_compared"], out["differences"]), (["2026-09-01"], [], []))
        out = ssk_sales.parity(clear, clear, [D1], RULES.skus)
        self.assertEqual((out["days_held"], out["days_compared"], out["differences"]), ([], ["2026-09-01"], []))
        out = ssk_sales.parity({}, held, [D1], RULES.skus)
        self.assertEqual((out["days_held"], out["days_missing_from_sheet"]), (["2026-09-01"], ["2026-09-01"]))


if __name__ == "__main__":
    unittest.main()
