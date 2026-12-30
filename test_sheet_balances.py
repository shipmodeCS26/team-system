"""Issue #111 step 1A: a Sheet balance is shown only when every day and input behind it was read.
Synthetic data only. Each case goes from the Sheet's cells to the served result."""
import base64
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import requests

import app as app_module
import clarifications
import client_rules
import eod
import evidence
import incoming
import ledger_sources

CLIENT, SKU, OTHER = "puravita", "PVT001", "muravai"
ITEM = "x Magnesium (CAP-MAGNESIUM-360)"
READER = ledger_sources.SheetReader
NOW = datetime(2026, 9, 7, 15, 0, tzinfo=timezone.utc)      # Mon Sep 7 in New York: the cutoff is Sep 6
COUNTS = ["Record ID", "Count Date", "SKU", "Count Quantity", "Count Type", "Approval Status", "Approved By"]
RECEIPTS = ["Record ID", "Receipt Date", "SKU", "Quantity", "PO / Tracking", "Approval Status", "Approved By"]
ADJUSTMENTS = ["Record ID", "Effective Date", "SKU", "Quantity Delta", "Approval Status", "Approved By"]
OK = ("APPROVED", "Approver")


def sale(day, qty=1, n=[0], **change):
    n[0] += 1
    row = {"Tracking Code": f"T{n[0]}", "Created Date": f"9/{day}/26", "Organization": "PuraVita", "Order Name": f"#{n[0]}",
           "Tracking Status": "delivered", "Voided": "No", "Mission Num": "M1", "Items": f"{qty}{ITEM}",
           "Origin Address": "Miami, FL, 33166, US"}
    return {**row, **change}


def count(day=3, qty="100", kind="PHYSICAL CLOSING COUNT", record="C1"):
    return [record, f"09/{day:02}/2026", SKU, qty, kind, *OK]


def receipt(day, qty="50", record="R1"):
    return [record, f"09/{day:02}/2026", SKU, qty, "PO", *OK]


def adjustment(day, qty="-5", record="A1"):
    return [record, f"09/{day:02}/2026", SKU, qty, *OK]


def book(sales=None, counts=None, receipts=(), adjustments=(), extra=None):
    """The cells of one workbook, answered the way Google answers a batch read. `extra` adds columns to a
    tab: {tab: (headings, cells for every row)}."""
    extra = extra or {}
    sales = [sale(4), sale(5), sale(6)] if sales is None else sales
    tabs = {"Manual Counts": [COUNTS, *([count()] if counts is None else counts)], "Receipts": [RECEIPTS, *receipts],
            "Adjustments & Reships": [ADJUSTMENTS, *adjustments]}

    for tab, (headings, cells) in extra.items():
        if tab in tabs:
            tabs[tab] = [tabs[tab][0] + headings, *([*row, *cells] for row in tabs[tab][1:])]

    def batch(ranges, optional=False):
        if ranges == ["'Daily Sales'!1:1"]:
            return [[[*eod.REQUIRED_COLUMNS, *extra.get("Daily Sales", ([],))[0]]]]
        if ranges[0].startswith("'Daily Sales'"):
            columns = [[[row[name]] if row[name] != "" else [] for row in sales] for name in eod.REQUIRED_COLUMNS]
            return [*columns, *batch(["'Daily Sales'!1:1"])][:len(ranges)]
        tab = tabs[ranges[0].split("'")[1]]
        return [[tab[0][:10], *(row[:10] for row in tab[1:])] if r.endswith(("J", "K")) else tab[:1] for r in ranges]
    return batch


def answer(*blocks, sheet="sheet"):
    """Google's batchGet reply. An empty range has no "values" key."""
    ranges = [{k: v for k, v in (("range", name), ("majorDimension", "ROWS"), ("values", cells)) if v is not None} for name, cells in blocks]
    return {**({"spreadsheetId": sheet} if sheet else {}), "valueRanges": ranges}


GRID = {"Daily Sales": (1000, 26), "Manual Counts": (1000, 10), "Receipts": (1000, 10), "Adjustments & Reships": (1000, 11)}


def sizes(grid=GRID, sheet="sheet"):
    """Google's description of a workbook: each tab's name, rows and columns."""
    return {"spreadsheetId": sheet, "sheets": [{"properties": {"title": title, "gridProperties": {
        "rowCount": rows, "columnCount": columns}, "sheetType": "GRID"}} for title, (rows, columns) in grid.items()]}


def google(body, sheet_id="sheet", grid=GRID, about=None):
    """A real reader whose session returns `body` (or body(ranges)); None is an answer that isn't JSON.
    `about` replaces the workbook description, which otherwise lists the tabs in `grid`."""
    class Answer:
        def __init__(self, url, params):
            asked = {v.rpartition("!")[0].strip("'").replace("''", "'") for k, v in params if k == "ranges"}
            self.status_code = 200 if asked <= set(grid) else 400      # Google refuses a tab it doesn't have
            if self.status_code != 200:
                self.body = {"error": {"code": 400}}
            elif url.endswith("values:batchGet"):
                self.body = body([v for k, v in params if k == "ranges"]) if callable(body) else body
            else:
                self.body = sizes(grid, sheet_id) if about is None else about

        def json(self):
            if self.body is None:
                raise requests.exceptions.JSONDecodeError("x", "", 0)
            return self.body
    reader = READER.__new__(READER)
    reader.sheet_id, reader.session = sheet_id, type("Session", (), {"get": lambda self, url, timeout, params: Answer(url, params)})()
    return reader


def workbook(written=None, grid=GRID, about=None, headings=None, **cells):
    """book() read through the real reader. `written` replaces the end Google writes back for a tab.
    `headings` replaces a tab's heading row where it is answered next to the tab's cells (None: empty)."""
    made = book(**cells)

    def reply(ranges):
        blocks = []
        for asked, values in zip(ranges, made(ranges)):
            tab, _, span = asked.partition("!")
            if span == "1:1" and len(ranges) > 1 and tab.strip("'") in (headings or {}):
                values = [headings[tab.strip("'")]] if headings[tab.strip("'")] else []
            rows, columns = grid[tab.strip("'")]
            start, end = ("A1", f"{ledger_sources.column_letter(columns - 1)}1") if span == "1:1" else span.split(":")
            end = (written or {}).get(tab.strip("'")) or (end if end[-1].isdigit() else f"{end}{rows}")
            room = int("".join(c for c in end if c.isdigit())) - int(start[1:]) + 1
            blocks.append((f"{tab}!{start}:{end}", values[:room] or None))
        return answer(*blocks)
    return google(reply, grid=grid, about=about).batch


class Case(unittest.TestCase):
    def setUp(self):
        ledger_sources._cache.clear()
        self.addCleanup(ledger_sources._cache.clear)

    def read(self, call, batches, now=NOW, env=None):
        """Runs `call` with one made-up workbook per sheet id and a fixed clock."""
        def reader(sheet_id, credentials):
            made = READER.__new__(READER)
            made.batch = batches[sheet_id]
            return made

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return now.astimezone(tz) if tz else now
        with patch("ledger_sources.SheetReader", side_effect=reader), patch("ledger_sources.datetime", Clock), \
                patch("ledger.approval_status", return_value="APPROVED"), patch.dict("os.environ", env or {}, clear=True):
            return call()

    def client(self, batch=None, now=NOW, env=None, **cells):
        return self.read(lambda: ledger_sources.calculate_client(CLIENT, "sheet", {}), {"sheet": batch or book(**cells)}, now, env)

    def row(self, **options):
        return next(r for r in self.client(**options)["skus"] if r["sku"] == SKU)

    def held(self, *words, **options):
        """The balance is withheld everywhere, and a reason says why."""
        row = self.row(**options)
        self.assertEqual([row[k] for k in ("calculated", "usage", "receipts", "adjustments")], [None] * 4, row["reasons"])
        self.assertEqual(row["status"], "INCOMPLETE")
        for word in words:
            self.assertIn(word, " ".join(row["reasons"]))
        return row


class RequiredDayTests(Case):
    def test_a_complete_range_is_calculated_but_never_verified(self):
        row = self.row()
        self.assertEqual((row["calculated"], row["usage"], row["status"]), (97, 3, "REVIEW"))
        self.assertEqual(row["calculated_through"], {"date": "2026-09-06", "moment": "end of day"})
        self.assertIn("reconcil", " ".join(row["reasons"]).lower())

    def test_a_missing_day_in_the_middle_withholds(self):
        row = self.held("09/05", sales=[sale(4), sale(6)])
        self.assertEqual(row["required_through"], {"date": "2026-09-06", "moment": "end of day"})
        self.assertEqual(row["proven_through"], {"date": "2026-09-04", "moment": "end of day"})

    def test_a_missing_last_day_withholds(self):
        row = self.held("09/06", sales=[sale(4), sale(5)])
        self.assertEqual(row["proven_through"]["date"], "2026-09-05")

    def test_nothing_proven_after_the_count_is_unknown(self):
        self.assertIsNone(self.held("09/04", sales=[sale(5), sale(6)])["proven_through"])

    def test_count_timing_decides_whether_the_count_day_is_needed(self):
        opening = [count(kind="PHYSICAL OPENING COUNT")]
        self.held("09/03", counts=opening)
        ledger_sources._cache.clear()
        row = self.row(counts=opening, sales=[sale(3, 10), sale(4), sale(5), sale(6)])
        self.assertEqual(row["calculated"], 87)
        ledger_sources._cache.clear()
        row = self.row(sales=[sale(3, 10), sale(4), sale(5), sale(6)])      # a closing count already has Sep 3
        self.assertEqual(row["calculated"], 97)

    def test_todays_and_future_activity_never_leaks_into_yesterdays_balance(self):
        row = self.row(sales=[sale(4), sale(5), sale(6), sale(7, 40), sale(9, 40)], receipts=[receipt(7), receipt(6, "20", "R2")],
                       adjustments=[adjustment(8)])
        self.assertEqual((row["usage"], row["receipts"], row["adjustments"], row["calculated"]), (3, 20, 0, 117))

    def test_a_count_with_no_full_day_after_it_stands_as_counted(self):
        for day, kind in ((6, "PHYSICAL CLOSING COUNT"), (7, "PHYSICAL OPENING COUNT"), (7, "PHYSICAL CLOSING COUNT")):
            with self.subTest(day=day, kind=kind):
                ledger_sources._cache.clear()
                row = self.row(counts=[count(day, kind=kind)], sales=[sale(7, 40)], receipts=[receipt(7)])
                self.assertEqual((row["calculated"], row["usage"], row["receipts"]), (100, 0, 0))
                self.assertEqual(row["calculated_through"], {"date": f"2026-09-0{day}", "moment": "as counted"})

    def test_a_future_count_withholds(self):
        self.held("future", counts=[count(9)])

    def test_the_cutoff_follows_new_york_through_the_clock_change(self):
        sales = [sale(1, **{"Created Date": f"{m}/{d}/26"}) for m, d in ((10, 31), (11, 1))]
        counts = [["C1", "10/30/2026", SKU, "100", "PHYSICAL CLOSING COUNT", *OK]]
        for now, last in ((datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc), "2026-10-31"),    # 1:30 AM, before the change
                          (datetime(2026, 11, 2, 4, 30, tzinfo=timezone.utc), "2026-10-31"),    # 11:30 PM, after it
                          (datetime(2026, 11, 2, 5, 30, tzinfo=timezone.utc), "2026-11-01")):   # past midnight
            with self.subTest(now):
                ledger_sources._cache.clear()
                self.assertEqual(self.row(now=now, sales=sales, counts=counts)["calculated_through"]["date"], last)

    def test_a_sku_not_sold_on_a_read_day_is_a_real_zero(self):
        voided = [sale(d, 9, Voided="Yes") for d in (4, 5, 6)]
        row = self.row(sales=voided)
        self.assertEqual((row["usage"], row["calculated"]), (0, 100))

    def test_a_day_with_only_another_stores_rows_is_not_covered(self):
        self.held("09/05", sales=[sale(4), sale(5, Organization="Other Store"), sale(6)])

    def test_another_stores_row_on_a_required_day_withholds_even_next_to_a_good_row(self):
        row = self.held("row 4", "another store", sales=[sale(4), sale(5), sale(5, Organization="Other Store"), sale(6)])
        self.assertEqual(row["proven_through"]["date"], "2026-09-04")


class ZeroDayTests(Case):
    GAP = {"sales": [sale(4), sale(6)]}

    def env(self, days, client=CLIENT):
        return {"INVENTORY_ZERO_DAYS_JSON": json.dumps({client: days})}

    def test_a_named_zero_day_counts_while_estimates_are_off(self):
        self.assertEqual(self.row(env=self.env({"2026-09-05": "Confirmer"}), **self.GAP)["calculated"], 98)

    def test_an_unnamed_unreadable_or_other_clients_entry_does_not(self):
        for env in (self.env({"2026-09-05": ""}), self.env({"someday": "Confirmer"}), self.env({"2026-09-05": "C"}, OTHER),
                    self.env(["2026-09-05"]), {"INVENTORY_ZERO_DAYS_JSON": "not json"}):
            with self.subTest(env):
                ledger_sources._cache.clear()
                self.held(env=env, **self.GAP)

    def test_an_unreadable_zero_day_list_is_named(self):
        self.held("zero-activity day list", env={"INVENTORY_ZERO_DAYS_JSON": "not json"})

    def test_a_zero_day_that_has_orders_is_a_contradiction(self):
        self.held("09/05", "zero", env=self.env({"2026-09-05": "Confirmer"}))

    def test_a_zero_day_never_hides_an_unreadable_row(self):
        self.held("row 3", env=self.env({"2026-09-05": "Confirmer"}), sales=[sale(4), sale(5, Items=""), sale(6)])


class UnreadableRowTests(Case):
    def test_each_unreadable_sales_row_withholds_and_is_named_by_its_sheet_row(self):
        blank = {name: "" for name in eod.REQUIRED_COLUMNS}
        for change in ({"Items": ""}, {"Items": ";"}, {"Items": " ; ;"}, {"Items": "0" + ITEM}, {"Items": "#REF!"}, {"Items": "two" + ITEM}, {"Items": "1x Mystery (NOPE-1)"},
                       {"Organization": ""}, {"Voided": "maybe"}, {"Created Date": ""}, {"Created Date": "soon"}):
            with self.subTest(change):
                ledger_sources._cache.clear()
                self.held("Daily Sales", "row 4", sales=[sale(4), blank, sale(5, **change), sale(5), sale(6)])

    def test_an_unreadable_row_never_stands_in_for_a_confirmed_zero_day(self):
        env = {"INVENTORY_ZERO_DAYS_JSON": json.dumps({CLIENT: {"2026-09-05": "Confirmer"}})}
        for change in ({"Items": ";"}, {"Organization": "Other Store"}, {"Voided": ""}):
            with self.subTest(change):
                ledger_sources._cache.clear()
                self.held("row 3", env=env, sales=[sale(4), sale(5, **change), sale(6)])

    def muravai(self, items):
        rows = [sale(d, Organization="Muravai", Items="1x Replacement Filters (3 Pack)") for d in (4, 5, 6)]
        rows[1]["Items"] = items
        counts = [["C1", "09/03/2026", "MUR001", "100", "PHYSICAL CLOSING COUNT", *OK]]
        ledger_sources._cache.clear()
        out = self.read(lambda: ledger_sources.calculate_client(OTHER, "sheet", {}), {"sheet": book(sales=rows, counts=counts)})
        return next(r for r in out["skus"] if r["sku"] == "MUR001")

    def test_a_kit_the_eod_rules_call_ambiguous_withholds(self):
        for items in ("1x Connector Kit; 1x Teflon Tape", "2x Teflon Tape; 1x Shower Hose; 1x Shower Connector"):
            with self.subTest(items):
                self.assertTrue(client_rules.package(OTHER).order_usage(items).flags)     # the existing rule says so
                row = self.muravai(items)
                self.assertEqual((row["calculated"], row["status"]), (None, "INCOMPLETE"))
                self.assertIn("Daily Sales row 3 (09/05)", " ".join(row["reasons"]))
        self.assertEqual(self.muravai("1x Teflon Tape; 1x Shower Hose; 1x Shower Connector")["calculated"], 98)

    def test_one_order_with_two_identical_shipments_withholds_until_it_is_confirmed(self):
        twice = [sale(5, 2, **{"Order Name": "#SAME"}), sale(5, 2, **{"Order Name": "#SAME"})]
        rules = client_rules.package(CLIENT)
        self.assertTrue(eod.build_eod(twice, rules)[eod.parse_created_date("9/5/26")].flags)    # the existing rule says so
        self.held("rows 3, 4", "duplicate", sales=[sale(4), *twice, sale(6)])
        ledger_sources._cache.clear()
        split = [sale(5, 2, **{"Order Name": "#SAME"}), sale(5, 3, **{"Order Name": "#SAME"})]
        self.assertEqual(self.row(sales=[sale(4), *split, sale(6)])["calculated"], 93)

    def test_an_identical_pair_withholds_even_next_to_a_different_third_shipment(self):
        def order(*items):
            return [sale(5, Items=text, **{"Order Name": "#SAME"}) for text in items]
        one, two, other = "1" + ITEM, "2" + ITEM, "1x Kit (CAP-MAGNESIUM-360)"
        for items, named in (((one, one, two), "rows 3, 4"), ((one, two, one), "rows 3, 5"), ((two, one, "1 X  magnesium  (CAP-MAGNESIUM-360) ;"), "rows 4, 5"),
                             ((f"{one}; {other}", two, f"{other}; {one}"), "rows 3, 5")):
            with self.subTest(items):
                ledger_sources._cache.clear()
                self.held(f"Daily Sales {named} (09/05)", "duplicate", sales=[sale(4), *order(*items), sale(6)])
        ledger_sources._cache.clear()
        self.assertEqual(self.row(sales=[sale(4), *order(one, two, "3" + ITEM), sale(6)])["calculated"], 92)

    def test_an_exact_repeat_and_a_different_origin_are_notes_and_still_calculate(self):
        repeat = sale(5)
        self.assertEqual(self.row(sales=[sale(4), repeat, dict(repeat), sale(6)])["calculated"], 97)
        ledger_sources._cache.clear()
        elsewhere = sale(5, **{"Origin Address": "Reno, NV, US"})
        self.assertEqual(self.row(sales=[sale(4), sale(5), elsewhere, sale(6)])["calculated"], 96)

    def test_an_unreadable_row_before_the_count_does_not_matter(self):
        self.assertEqual(self.row(sales=[sale(1, Items=""), sale(4), sale(5), sale(6)])["calculated"], 97)

    def test_one_tracking_code_with_two_different_contents_withholds(self):
        two = [sale(5, 1, **{"Tracking Code": "SAME"}), sale(5, 6, **{"Tracking Code": "SAME"})]
        self.held("tracking", sales=[sale(4), *two, sale(6)])

    def test_unreadable_quantities_withhold_and_name_the_tab_and_row(self):
        for bad in ("", "abc", "12.7", "nan", "inf", "1e999", "1,2", "TRUE"):
            for tab, cells in (("Manual Counts row 2", {"counts": [count(qty=bad)]}),
                               ("Receipts row 2", {"receipts": [receipt(5, bad)]}),
                               ("Adjustments & Reships row 2", {"adjustments": [adjustment(5, bad)]})):
                with self.subTest(bad=bad, tab=tab):
                    ledger_sources._cache.clear()
                    out = self.client(**cells)
                    self.assertIn(tab, " ".join(out["source_errors"]))
                    self.assertEqual({r["calculated"] for r in out["skus"]}, {None})

    def test_the_latest_day_card_says_when_a_row_was_left_out(self):
        for bad in (sale(6, Items=""), sale(6, **{"Created Date": "soon"})):
            ledger_sources._cache.clear()
            latest = self.client(sales=[sale(4), sale(5), sale(6), bad])["latest_eod"]
            self.assertTrue(latest["needs_review"])
            self.assertIn("row 5", latest["findings"][0])
            self.assertIn("not final", latest["audit"])
        ledger_sources._cache.clear()
        self.assertNotIn("not final", self.client()["latest_eod"]["audit"])

    def test_a_real_zero_is_kept(self):
        self.assertEqual([ledger_sources.whole_number(v) for v in (0, "0", "0.0", "(5)", "1,200", 7)], [0, 0, 0, -5, 1200, 7])
        self.assertEqual(self.row(counts=[count(qty="0")], receipts=[receipt(5, "10")])["calculated"], 7)

    def test_the_shared_number_reader_keeps_zero_and_survives_nonfinite_text(self):
        self.assertEqual([ledger_sources.parse_int(v) for v in (0, "0", None, "", "inf", "1e999", "nan")],
                         [0, 0, None, None, None, None, None])

    def test_a_count_for_a_product_without_a_mapping_withholds_even_when_every_day_was_read(self):
        env = {"INVENTORY_BASELINES_JSON": json.dumps({CLIENT: {"XX999": {
            "quantity": 5, "date": "2026-09-03", "timing": "after_processing", "approved_by": "Approver"}}})}
        rows = {r["sku"]: r["calculated"] for r in self.client(env=env)["skus"]}
        self.assertEqual((rows["XX999"], rows[SKU]), (None, 97))

    def test_a_missing_tab_withholds(self):
        cells = book()
        self.held("Receipts tab not found",
                  batch=lambda ranges, optional=False: [None] * len(ranges) if ranges[0].startswith("'Receipts'") else cells(ranges, optional))


class RepeatedHeadingTests(Case):
    def test_a_repeated_input_heading_withholds_and_is_named_with_its_columns(self):
        cells = {"receipts": [receipt(5)], "adjustments": [adjustment(5)]}
        self.assertEqual(self.row(batch=workbook(**cells))["calculated"], 142)
        for tab, heading, value, columns in (("Receipts", " Quantity ", "5", "D, H"), ("Receipts", "Quantity", "50", "D, H"),
                                             ("Receipts", "quantity", "5", "D, H"), ("Receipts", "Receipt  Date", "09/01/2026", "B, H"),
                                             ("Receipts", "Record ID", "R9", "A, H"), ("Receipts", "Approval Status", "DRAFT", "F, H"),
                                             ("Receipts", "Approved By", "", "G, H"), ("Receipts", "SKU", "PVT001", "C, H"),
                                             ("Manual Counts", "Count Quantity", "90", "D, H"), ("Manual Counts", "Count Type", "OPENING", "E, H"),
                                             ("Adjustments & Reships", "Quantity Delta", "5", "D, G"), ("Adjustments & Reships", "Record ID", "", "A, G")):
            with self.subTest(tab=tab, heading=heading, value=value):
                ledger_sources._cache.clear()
                self.held(f"{tab} tab", f"columns {columns}", batch=workbook(extra={tab: ([heading], [value])}, **cells))

    def test_a_repeat_past_the_columns_that_are_read_is_still_found(self):
        grid = {**GRID, "Receipts": (1000, 14)}
        extra = {"Receipts": (["Note", "Other", "Third", "", "Quantity"], ["", "", "", "", "5"])}
        self.held("Receipts tab", "columns D, L", batch=workbook(grid=grid, extra=extra, receipts=[receipt(5)]))

    def test_a_heading_row_answered_two_ways_withholds_even_when_neither_shows_a_repeat(self):
        repeat = {"Receipts": ([" Quantity "], ["5"])}
        renamed = [*RECEIPTS[:3], "Received", *RECEIPTS[4:]]
        for name, extra, row in (("the repeat is left out", repeat, RECEIPTS), ("the repeat is blank", repeat, [*RECEIPTS, ""]),
                                 ("reported empty", repeat, None), ("unique headings, reported empty", None, None),
                                 ("unique headings, one left out", None, RECEIPTS[:-1]), ("unique headings, one renamed", None, renamed),
                                 ("only the heading row has more", None, [*RECEIPTS, "Note"]),
                                 ("moved one column", None, ["", *RECEIPTS])):
            with self.subTest(name):
                ledger_sources._cache.clear()
                self.held("Receipts tab", "two different ways",
                          batch=workbook(headings={"Receipts": row}, extra=extra, receipts=[receipt(5)]))

    def test_a_counts_heading_answered_two_ways_never_falls_back_to_the_private_count(self):
        env = {"INVENTORY_BASELINES_JSON": json.dumps({CLIENT: {SKU: {
            "quantity": 100, "date": "2026-09-03", "timing": "after_processing", "approved_by": "Approver"}}})}
        self.held("Manual Counts tab", "two different ways", env=env,
                  batch=workbook(headings={"Manual Counts": None}, counts=[count(5, "200")]))

    def test_trailing_blank_headings_and_headings_past_the_columns_read_are_not_a_disagreement(self):
        for row in (RECEIPTS, [*RECEIPTS, "", ""], [*RECEIPTS, "", " ", "", "Note", "Note"]):
            with self.subTest(row=row):
                ledger_sources._cache.clear()
                batch = workbook(grid={**GRID, "Receipts": (1000, 14)}, headings={"Receipts": row}, receipts=[receipt(5)])
                self.assertEqual(self.row(batch=batch)["calculated"], 147)

    def test_daily_sales_headings_that_change_between_the_two_requests_stop_the_client(self):
        names = list(eod.REQUIRED_COLUMNS)
        for row in (None, ["New", *names], names[:-1], [*names, "Items"]):
            with self.subTest(row=row), self.assertRaises(ledger_sources.SourceError) as caught:
                ledger_sources._cache.clear()
                self.client(batch=workbook(headings={"Daily Sales": row}))
            self.assertEqual(caught.exception.code, "sales_layout")
            self.assertIn("changed while it was being read", caught.exception.detail)
        ledger_sources._cache.clear()
        self.assertEqual(self.row(batch=workbook(headings={"Daily Sales": [*names, "", ""]}))["calculated"], 97)

    def test_repeated_blank_or_unused_headings_do_not_matter(self):
        extra = {"Receipts": (["", "", "Note"], ["", "x", ""]), "Manual Counts": (["Note", "Note"], ["", ""]),
                 "Daily Sales": (["", "", "Carrier", "Carrier"], [])}
        self.assertEqual(self.row(batch=workbook(extra=extra, receipts=[receipt(5)]))["calculated"], 147)

    def test_a_repeated_daily_sales_heading_stops_the_client_with_a_named_reason(self):
        for heading, first in (("Items", "H"), (" Created Date", "B"), ("voided", "F")):
            with self.subTest(heading):
                ledger_sources._cache.clear()
                ids = {CLIENT: "sheet".ljust(30, "x")}
                with patch("ledger_sources.source_config", return_value=(ids, {})):
                    out = self.read(lambda: ledger_sources.calculate_clients([CLIENT]),
                                    {ids[CLIENT]: workbook(extra={"Daily Sales": ([heading], [])})})[0]
                self.assertEqual((out["error_code"], out["status"], "skus" in out), ("sales_layout", "INCOMPLETE", False))
                self.assertIn(f"more than once (columns {first}, J)", out["error"])
                view = evidence.combine(CLIENT, [SKU], {}, None, None, "off", out, None)["skus"][0]["calculated"]
                self.assertEqual((view["value"], view["ledger_status"]), (None, "INCOMPLETE"))
                self.assertIn("more than once", view["reason"])


class CountAndMovementTests(Case):
    def test_a_count_type_that_says_both_or_neither_withholds(self):
        for kind in ("COUNT BEFORE / AFTER PROCESSING", "OPENING AND CLOSING", "CLOSING COUNT BEFORE PROCESSING", "SPOT CHECK", ""):
            with self.subTest(kind):
                ledger_sources._cache.clear()
                self.held("unclear", counts=[count(kind=kind)])

    def test_a_row_marked_approved_without_its_evidence_withholds_and_is_named(self):
        tabs = (("Manual Counts row 3", "counts", lambda s, who: [count(), [*count(record="C2")[:5], s, who]]),
                ("Receipts row 2", "receipts", lambda s, who: [[*receipt(5)[:5], s, who]]),
                ("Adjustments & Reships row 2", "adjustments", lambda s, who: [[*adjustment(5)[:4], s, who]]))
        for name, key, rows in tabs:
            for status, who in (("APPROVED", ""), ("approved", " "), ("", "Approver"), ("APPROVED?", "Approver")):
                with self.subTest(tab=name, status=status, who=who):
                    ledger_sources._cache.clear()
                    self.held(name, **{key: rows(status, who)})
            for status, who in (("DRAFT", ""), ("PENDING", "Approver"), ("NOT APPROVED", "Approver"), ("REJECTED", "Approver"), ("", "")):
                with self.subTest(tab=name, status=status, who=who):
                    ledger_sources._cache.clear()
                    self.assertEqual(self.row(**{key: rows(status, who)})["calculated"], 97)

    def test_a_negative_receipt_or_count_withholds_but_a_negative_adjustment_is_allowed(self):
        self.held("Receipts row 2", "below zero", receipts=[receipt(5, "-50")])
        ledger_sources._cache.clear()
        self.held("Manual Counts row 2", "below zero", counts=[count(qty="(5)")])
        ledger_sources._cache.clear()
        self.assertEqual(self.row(adjustments=[adjustment(5, "-50")], receipts=[receipt(5, "0")])["calculated"], 47)

    def test_two_different_counts_for_one_moment_are_not_chosen_between(self):
        self.held("count", counts=[count(qty="100"), count(qty="90", record="C2")])

    def test_the_same_count_twice_or_an_opening_then_closing_count_is_clear(self):
        self.assertEqual(self.row(counts=[count(), count(record="C2")])["calculated"], 97)
        for counts in ([count(kind="PHYSICAL OPENING COUNT", qty="120"), count(record="C2")],
                       [count(record="C2"), count(kind="PHYSICAL OPENING COUNT", qty="120")]):
            ledger_sources._cache.clear()
            self.assertEqual(self.row(counts=counts)["calculated"], 97)

    def test_one_record_id_with_two_counts_withholds(self):
        self.held("C1", counts=[count(2, "90"), count(3, "100")])

    def test_a_newer_count_settles_an_older_conflict(self):
        self.assertEqual(self.row(counts=[count(1, "90"), count(1, "80", record="C2"), count(3, record="C3")])["calculated"], 97)

    def test_a_movement_without_an_id_withholds_only_when_it_is_used(self):
        self.held("Receipts row 2", "Record ID", receipts=[receipt(5, record="")])
        ledger_sources._cache.clear()
        self.held("Adjustments & Reships row 2", adjustments=[adjustment(5, record="")])
        for day in (2, 7):
            ledger_sources._cache.clear()
            self.assertEqual(self.row(receipts=[receipt(day, record="")])["calculated"], 97)

    def test_one_id_with_two_quantities_withholds_and_an_exact_repeat_counts_once(self):
        self.held("R1", receipts=[receipt(5, "50"), receipt(5, "60")])
        ledger_sources._cache.clear()
        self.assertEqual(self.row(receipts=[receipt(5), receipt(5)])["calculated"], 147)

    def test_private_counts_are_checked_too(self):
        def env(**change):
            entry = {"quantity": 100, "date": "2026-09-03", "timing": "after_processing", "approved_by": "Approver", **change}
            return {"INVENTORY_BASELINES_JSON": json.dumps({CLIENT: {SKU: entry}})}
        self.assertEqual(self.row(counts=[], env=env())["calculated"], 97)
        ledger_sources._cache.clear()
        self.assertEqual(self.row(counts=[], env=env(quantity=0), receipts=[receipt(5, "10")])["calculated"], 7)
        for change in ({"quantity": 12.7}, {"quantity": None}, {"quantity": -5}, {"date": "soon"}, {"approved_by": ""}):
            with self.subTest(change):
                ledger_sources._cache.clear()
                self.held("private", counts=[], env=env(**change))
        ledger_sources._cache.clear()
        self.held("count", env=env(quantity=90))        # the Sheet says 100 for the same moment


class FailureTests(Case):
    def clients(self, **readers):
        ids = {client: client.ljust(30, "x") for client in readers}
        with patch("ledger_sources.source_config", return_value=(ids, {})):
            out = self.read(lambda: ledger_sources.calculate_clients(list(readers)), {ids[c]: b for c, b in readers.items()})
        return {c["client_id"]: c for c in out}

    def broken(self, *_, **__):
        raise ledger_sources.SourceError("unavailable")

    def test_a_failed_read_never_brings_back_the_old_number(self):
        good = self.clients(puravita=book())[CLIENT]
        self.assertEqual(good["skus"][0]["calculated"], 97)
        later = ledger_sources.time.monotonic() + 300
        with patch("ledger_sources.time.monotonic", return_value=later):
            bad = self.clients(puravita=self.broken)[CLIENT]
        self.assertEqual((bad["error_code"], bad["status"], bad["proven_through"]), ("unavailable", "INCOMPLETE", None))
        self.assertNotIn("97", json.dumps(bad))

    def test_sales_that_break_the_eod_engine_are_a_named_failure(self):
        with patch("ledger_sources.eod.build_eod", side_effect=RuntimeError("boom")):
            out = self.clients(puravita=book())[CLIENT]
        self.assertEqual((out["error_code"], out["status"]), ("sales_unreadable", "INCOMPLETE"))

    def test_one_clients_failure_leaves_the_other_alone(self):
        out = self.clients(muravai=self.broken, puravita=book())
        self.assertEqual((out[OTHER]["error_code"], out[CLIENT]["skus"][0]["calculated"]), ("unavailable", 97))

    def test_a_result_from_before_midnight_is_not_reused(self):
        late = datetime(2026, 9, 8, 3, 59, tzinfo=timezone.utc)      # 11:59 PM Sep 7
        self.assertEqual(self.row(now=late)["calculated"], 97)
        self.held("09/07", now=late + timedelta(minutes=2))

    def ask(self, body, ranges=("'Daily Sales'!A2:A", "'Daily Sales'!B2:B"), **options):
        return google(body, **options).batch(list(ranges))

    def test_a_shortened_receipts_answer_never_looks_like_no_receipts(self):
        cells = {"receipts": [receipt(5)]}
        self.assertEqual(self.row(batch=workbook(**cells))["calculated"], 147)
        for end in ("J1", "J2", "J999", "G1000"):
            with self.subTest(end), self.assertRaises(ledger_sources.SourceError):
                ledger_sources._cache.clear()
                self.client(batch=workbook(written={"Receipts": end}, **cells))
        ledger_sources._cache.clear()
        with patch("ledger_sources.source_config", return_value=({CLIENT: "sheet".ljust(30, "x")}, {})):
            out = self.read(lambda: ledger_sources.calculate_clients([CLIENT]),
                            {"sheet".ljust(30, "x"): workbook(written={"Receipts": "J1"}, **cells)})[0]
        self.assertEqual((out["error_code"], out["status"], out["proven_through"], "skus" in out), ("read_failed", "INCOMPLETE", None, False))

    def test_a_tab_that_really_is_that_short_reads_as_empty(self):
        grid = {**GRID, "Receipts": (1, 7), "Adjustments & Reships": (1, 6)}
        self.assertEqual(self.row(batch=workbook(grid=grid, written={"Receipts": "G1", "Adjustments & Reships": "F1"}))["calculated"], 97)

    def test_a_tab_is_missing_only_when_the_workbook_says_so(self):
        grid = {tab: size for tab, size in GRID.items() if tab != "Receipts"}
        self.held("Receipts tab not found", batch=workbook(grid=grid))
        reader = google(answer(("Receipts!A1:J1000", None)), grid=grid)
        self.assertEqual(reader.batch(["'Receipts'!A1:J"], optional=True), [None])
        with self.assertRaises(ledger_sources.SourceError):
            reader.batch(["'Receipts'!A1:J"])

        class Refused:
            status_code = 400
        described = google(None)
        real = described.session.get
        described.session = type("Session", (), {"get": lambda self, url, timeout, params: Refused() if "values" in url else real(
            url, timeout=timeout, params=params)})()
        with self.assertRaises(ledger_sources.SourceError):      # the tab is there, so a refusal is a failure
            described.batch(["'Receipts'!A1:J"], optional=True)

    def test_a_chart_tab_without_cells_does_not_stop_the_read(self):
        about = sizes()
        about["sheets"].append({"properties": {"title": "Chart", "sheetType": "OBJECT"}})
        good = answer(("'Daily Sales'!A2:A1000", [["a"]]), ("'Daily Sales'!B2:B1000", None))
        self.assertEqual(self.ask(good, about=about), [[["a"]], []])

    PRIVATE = {"INVENTORY_BASELINES_JSON": json.dumps({CLIENT: {SKU: {
        "quantity": 100, "date": "2026-09-03", "timing": "after_processing", "approved_by": "Approver"}}})}

    def test_a_listed_counts_tab_that_cant_be_read_never_falls_back_to_the_private_count(self):
        counts = [count(5, "200")]
        self.assertEqual(self.row(batch=workbook(counts=counts), env=self.PRIVATE)["calculated"], 199)
        for change in ({"gridProperties": None}, {"sheetType": "OBJECT"}, {"sheetType": None}):
            about = sizes()
            about["sheets"][1]["properties"].update(change)
            about["sheets"][1]["properties"] = {k: v for k, v in about["sheets"][1]["properties"].items() if v is not None}
            with self.subTest(change), self.assertRaises(ledger_sources.SourceError):
                ledger_sources._cache.clear()
                self.client(batch=workbook(counts=counts, about=about), env=self.PRIVATE)
        # The list leaves the tab out, but Google still answers for it: the list is wrong, not the tab absent.
        short = sizes()
        del short["sheets"][1]
        with self.assertRaises(ledger_sources.SourceError):
            ledger_sources._cache.clear()
            self.client(batch=workbook(counts=counts, about=short), env=self.PRIVATE)

    def test_an_unlisted_tab_is_absent_only_when_google_refuses_it_as_unknown(self):
        about = sizes()
        del about["sheets"][1]
        for status, code in ((503, "unavailable"), (403, "access_denied")):      # a failed check proves nothing
            reader = google(None, about=about)
            real = reader.session.get
            busy = type("Busy", (), {"status_code": status})()
            reader.session = type("Session", (), {"get": lambda self, url, timeout, params, busy=busy, real=real: (
                busy if "values" in url else real(url, timeout=timeout, params=params))})()
            with self.subTest(status), self.assertRaises(ledger_sources.SourceError) as caught:
                reader.batch(["'Manual Counts'!A1:J"], optional=True)
            self.assertEqual(caught.exception.code, code)
        with self.assertRaises(ledger_sources.SourceError):      # every workbook has a tab
            google(None, grid={}, about=sizes({})).batch(["'Manual Counts'!A1:J"], optional=True)

    def test_a_counts_tab_that_really_is_absent_uses_the_private_count(self):
        grid = {tab: size for tab, size in GRID.items() if tab != "Manual Counts"}
        about = sizes(grid)
        about["sheets"].append({"properties": {"title": "Chart", "sheetType": "OBJECT"}})
        self.assertEqual(self.row(batch=workbook(grid=grid, about=about), env=self.PRIVATE)["calculated"], 97)

    def test_an_unreadable_workbook_description_is_a_named_failure(self):
        good = answer(("'Daily Sales'!A2:A1000", [["a"]]), ("'Daily Sales'!B2:B1000", [["b"]]))
        def broken(**change):
            about = sizes()
            about["sheets"][-1]["properties"].update(change)
            return about
        untyped, unsized = sizes(), sizes()
        del untyped["sheets"][0]["properties"]["sheetType"]
        del unsized["sheets"][0]["properties"]["gridProperties"]
        self.assertEqual(self.ask(good), [[["a"]], [["b"]]])
        for about in ([], {}, {"spreadsheetId": "sheet"}, {"spreadsheetId": "sheet", "sheets": []}, sizes(sheet="other"), untyped, unsized,
                      broken(sheetType="SHEET_TYPE_UNSPECIFIED"), broken(sheetType="NEW KIND"), broken(title=""), broken(title=None),
                      broken(title="daily sales"), broken(gridProperties=None), broken(gridProperties={"rowCount": 10}),
                      *(broken(gridProperties={"rowCount": bad, "columnCount": 9}) for bad in (0, -1, "1000", 10.5, True, None))):
            with self.subTest(about=about), self.assertRaises(ledger_sources.SourceError):
                self.ask(good, about=about)

    def test_a_partial_or_unreadable_answer_from_google_is_a_named_failure(self):
        for body in (None, [], {}, answer(("'Daily Sales'!A2:A9", [["a"]])), {"spreadsheetId": "sheet", "valueRanges": [None, None]}):
            with self.subTest(body=body), self.assertRaises(ledger_sources.SourceError):
                self.ask(body)

    def test_an_answer_for_other_cells_or_another_workbook_is_refused(self):
        a, b = ("'Daily Sales'!A2:A1000", [["a"]]), ("'Daily Sales'!B2:B1000", [["b"]])
        self.assertEqual(self.ask(answer(a, b)), [[["a"]], [["b"]]])
        for name, body in {"same column twice": answer(a, a), "swapped": answer(b, a), "one missing": answer(a),
                           "another workbook": answer(a, b, sheet="other"), "no workbook": answer(a, b, sheet=None),
                           "another tab": answer(a, ("Receipts!B2:B1000", [["b"]])), "wider": answer(a, ("'Daily Sales'!B2:C1000", [["b"]])),
                           "starts a column early": answer(a, ("'Daily Sales'!A2:B1000", [["b"]])),
                           "a row wider than its range": answer(a, ("'Daily Sales'!B2:B1000", [["b", "c"]])),
                           "starts lower": answer(a, ("'Daily Sales'!B3:B1000", [["b"]])), "no range": answer(a, (None, [["b"]])),
                           "columns first": {**answer(a, b), "valueRanges": [{**r, "majorDimension": "COLUMNS"} for r in answer(a, b)["valueRanges"]]},
                           "more than the range": answer(a, ("'Daily Sales'!B2:B3", [["b"], ["b"], ["b"]]))}.items():
            with self.subTest(name), self.assertRaises(ledger_sources.SourceError):
                self.ask(body)

    def test_a_fixed_or_open_end_that_is_not_the_tabs_real_end_is_refused(self):
        grid = {"Clarifications": (600, 26), "Receipts": (1000, 26), "Daily Sales": (1000, 26)}
        for asked, answered in (("'Clarifications'!A1:H500", "'Clarifications'!A1:H2"), ("'Clarifications'!A1:H500", "'Clarifications'!A1:H600"),
                                ("'Receipts'!A1:J", "'Receipts'!A1:G1000"), ("'Receipts'!A1:J", "'Receipts'!A1:J1"),
                                ("'Receipts'!A1:J", "'Receipts'!A1:J2000"), ("'Daily Sales'!1:1", "'Daily Sales'!A1:C1")):
            with self.subTest(answered), self.assertRaises(ledger_sources.SourceError):
                self.ask(answer((answered, [["x"]])), [asked], grid=grid)
        with self.assertRaises(ledger_sources.SourceError):      # more rows than the tab has
            self.ask(answer(("'Receipts'!A1:J", [["x"]] * 3)), ["'Receipts'!A1:J"], grid={"Receipts": (2, 26)})
        with self.assertRaises(ledger_sources.SourceError):      # two columns of one tab that end in different places
            self.ask(answer(("'Daily Sales'!A2:A2", [["a"]]), ("'Daily Sales'!B2:B1000", [["b"]])), grid=grid)

    def test_google_ways_of_writing_a_range_and_a_truly_empty_range_are_accepted(self):
        for asked, answered, size in (("'Receipts'!A1:J", "Receipts!A1:J1000", (1000, 26)), ("'Receipts'!A1:J", "Receipts!A1:H50", (50, 8)),
                                      ("'Receipts'!A1:J", "Receipts!A1:J", (50, 8)), ("'Daily Sales'!1:1", "'Daily Sales'!A1:AD1", (9, 30)),
                                      ("'Daily Sales'!1:1", "'Daily Sales'!1:1", (9, 30)), ("'Daily Sales'!A2:A", "'Daily Sales'!A2:A", (9, 30)),
                                      ("'Daily Sales'!A2:A", "'Daily Sales'!A2", (2, 30)), ("'It''s'!A1:C2000", "'It''s'!A1:C40", (40, 3)),
                                      ("'It''s'!A1:C2000", "'It''s'!A1:C2000", (40, 3)), ("'It''s'!A1:C2000", "'It''s'!A1:C2000", (9000, 3))):
            with self.subTest(asked=asked, answered=answered):
                grid = {asked.split("!")[0][1:-1].replace("''", "'"): size}
                self.assertEqual(self.ask(answer((answered, None)), [asked], grid=grid), [[]])
                self.assertEqual(self.ask(answer((answered, [["x"]])), [asked], grid=grid), [[["x"]]])

    def test_the_other_pages_on_this_reader_also_get_a_named_failure_and_no_data(self):
        sheet = "s" * 30
        def reader(sheet_id, credentials):
            def reply(ranges):       # the header is right; every other range is cut off after one row
                if ranges[0].endswith("!1:1"):
                    names = list(incoming.COLUMNS.values())
                    return answer((ranges[0].replace("!1:1", "!A1:Z1"), [names]), sheet=sheet_id)
                cut = [f"{r.split(':')[0]}:{r.split(':')[1].rstrip('0123456789')}2" for r in ranges]
                return answer(*[(r, [["x"]]) for r in cut], sheet=sheet_id)
            return google(reply, sheet_id, {t.strip("'"): (900, 26) for t in (incoming.TAB, clarifications.TAB)})
        today = NOW.date()
        for cache in (incoming._cache, clarifications._cache):
            cache.clear()
            self.addCleanup(cache.clear)
        with patch("incoming.SheetReader", side_effect=reader), patch("incoming.source_config", return_value=({CLIENT: sheet}, {})):
            out = incoming.read_incoming([CLIENT], today)[0]
        self.assertEqual((out["error_code"], "shipments" in out), ("read_failed", False))
        with patch("clarifications.SheetReader", side_effect=reader), patch("clarifications.source_config", return_value=({}, {})), \
                patch.dict("os.environ", {"CLARIFICATIONS_SHEET_ID": sheet}):
            out = clarifications.read(today)
        self.assertEqual((out["error_code"], sorted(out)), ("read_failed", ["error", "error_code"]))


class ServedResultTests(Case):
    ENV = {"INVENTORY_SHEETS_ENABLED": "true", "INVENTORY_SHEETS_JSON": "{}", "INVENTORY_SERVICE_ACCOUNT_JSON": "{}",
           "INVENTORY_LEDGER_ENABLED": "true", "WORKSPACE_USER": "owner", "WORKSPACE_PASSWORD": "pw", "SECRET_KEY": "s"}
    AUTH = {"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()}

    def get(self, path, result):
        with patch.dict("os.environ", self.ENV, clear=True), patch("app.calculate_clients", return_value=[result]), \
                patch("app.read_dashboards", return_value=[{"id": CLIENT, "error": "off", "error_code": "x"}]), \
                patch("app.read_incoming", return_value=[{"id": CLIENT, "error": "off", "error_code": "x"}]):
            return app_module.app.test_client().get(path, headers=self.AUTH, base_url="https://localhost").get_json()

    def test_the_api_and_the_evidence_view_say_null_with_reasons_and_dates(self):
        result = self.client(sales=[sale(4), sale(6)])
        served = self.get(f"/api/inventory/calculated?client_id={CLIENT}", result)["clients"][0]["skus"][0]
        self.assertEqual((served["calculated"], served["usage"], served["status"]), (None, None, "INCOMPLETE"))
        view = self.get(f"/api/inventory/evidence?client_id={CLIENT}", result)["skus"][0]["calculated"]
        self.assertEqual((view["value"], view["ledger_status"]), (None, "INCOMPLETE"))
        self.assertEqual((view["required_through"]["date"], view["proven_through"]["date"]), ("2026-09-06", "2026-09-04"))
        self.assertIn("09/05", " ".join(view["reasons"]))
        for headings, why in ((None, "more than once"), ({"Receipts": None}, "two different ways")):
            ledger_sources._cache.clear()
            result = self.client(batch=workbook(headings=headings, extra={"Receipts": (["Quantity"], ["5"])}, receipts=[receipt(5)]))
            served = self.get(f"/api/inventory/calculated?client_id={CLIENT}", result)["clients"][0]["skus"][0]
            view = self.get(f"/api/inventory/evidence?client_id={CLIENT}", result)["skus"][0]["calculated"]
            self.assertEqual((served["calculated"], served["status"], view["value"]), (None, "INCOMPLETE", None))
            for reasons in (served["reasons"], view["reasons"]):
                self.assertIn(why, " ".join(reasons))

    def test_a_whole_source_failure_stays_null_and_incomplete_in_the_evidence_view(self):
        failed = {"client_id": CLIENT, "error_code": "unavailable", "error": "Google did not answer.", "status": "INCOMPLETE",
                  "required_through": {"date": "2026-09-06", "moment": "end of day"}, "proven_through": None}
        view = evidence.combine(CLIENT, [SKU], {}, None, None, "off", failed, None)["skus"][0]["calculated"]
        self.assertEqual((view["value"], view["ledger_status"], view["proven_through"]), (None, "INCOMPLETE", None))
        self.assertIn("Google did not answer.", view["reason"])


if __name__ == "__main__":
    unittest.main()
