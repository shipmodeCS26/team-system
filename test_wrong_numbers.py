"""Phase 0: a wrong or incomplete number is never shown as proven. Synthetic data only; no network."""
import json
import pathlib
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

import ledger
import ledger_sources
import ssk_check
import ssk_sales
import ssk_source
import test_ledger
from test_ledger import _Approved, reports

COUNT_DAY = date(2026, 12, 1)
D2, D3, D4, TODAY = (date(2026, 12, d) for d in (2, 3, 4, 5))
ALL_DAYS = {D2: 100, D3: 100, D4: 100}


def setUpModule():
    test_ledger.setUpModule()


def tearDownModule():
    test_ledger.tearDownModule()


def balance(usage, movements=(), zero_days=None, today=TODAY, timing=ledger.AFTER, day=COUNT_DAY):
    base = {"A1": ledger.Baseline("A1", 1000, day, timing, "Approver", "count")}
    return ledger.calculate("client-x", _Approved(), reports(usage), base, list(movements),
                            zero_days=zero_days, today=today)["skus"][0]


def movement(quantity, day, kind="RECEIPT"):
    return ledger.Movement("A1", quantity, day, kind, "Approver", "PO-1", f"{kind}-{day}", "Receipts")


class MissingDayTests(unittest.TestCase):
    """F1: a balance from an approved count needs every day since the count."""

    def test_every_day_present_gives_the_balance(self):
        row = balance(ALL_DAYS)
        self.assertEqual(row.calculated, 700)
        self.assertEqual(row.calculated_through, {"date": "2026-12-04", "moment": "end of day"})

    def test_a_missing_day_withholds_the_number_and_names_the_day(self):
        row = balance({D2: 100, D4: 100})
        self.assertEqual((row.calculated, row.status), (None, "INCOMPLETE"))
        self.assertTrue(any("12/03" in reason for reason in row.reasons), row.reasons)

    def test_missing_latest_day_withholds_the_number(self):
        self.assertEqual((balance({D2: 100, D3: 100}).calculated), None)

    def test_no_sales_data_at_all_withholds_the_number(self):
        for today in (TODAY, None):
            row = balance({}, today=today)
            self.assertEqual((row.calculated, row.status), (None, "INCOMPLETE"), today)

    def test_a_confirmed_zero_day_is_not_missing(self):
        self.assertEqual(balance({D2: 100, D4: 100}, zero_days={D3: "Confirmer"}).calculated, 800)

    def test_an_opening_count_needs_its_own_day(self):
        row = balance(ALL_DAYS, timing=ledger.BEFORE)
        self.assertIsNone(row.calculated)
        self.assertTrue(any("12/01" in reason for reason in row.reasons), row.reasons)

    def test_today_is_never_part_of_the_balance(self):
        row = balance({**ALL_DAYS, TODAY: 40}, [movement(500, TODAY)])
        self.assertEqual((row.usage, row.receipts, row.calculated), (300, 0, 700))
        self.assertTrue(any("not included yet" in note for note in row.notes), row.notes)

    def test_a_count_made_today_stands_on_its_own(self):
        for timing, moment in ((ledger.BEFORE, "start of day"), (ledger.AFTER, "end of day")):
            row = balance(ALL_DAYS, day=TODAY, timing=timing)
            self.assertEqual(row.calculated, 1000)
            self.assertEqual(row.calculated_through, {"date": "2026-12-05", "moment": moment})

    def test_yesterdays_closing_count_stands_on_its_own(self):
        self.assertEqual(balance(ALL_DAYS, day=D4).calculated, 1000)

    def test_a_count_dated_in_the_future_is_refused(self):
        row = balance(ALL_DAYS, day=date(2026, 12, 9))
        self.assertEqual((row.calculated, row.status), (None, "INCOMPLETE"))

    def test_confirmed_zero_days_are_read_when_estimates_are_off(self):
        class Reader:
            def __init__(self, *args):
                pass

            def approved_records(self, private_counts=False):
                count = {"Count Date": "12/01/2026", "SKU": "PVT001", "Count Quantity": "1000",
                         "Count Type": "CLOSING", "Approved By": "Approver"}
                return [count], [], [], []

            def daily_sales(self):
                return [test_ledger.sale(n, "100x Magnesium (CAP-MAGNESIUM-360)", "PuraVita", created=day)
                        for n, day in enumerate(("12/02/2026", "12/04/2026"))]

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 5, 15, tzinfo=timezone.utc).astimezone(tz)

        env = {"INVENTORY_ZERO_DAYS_JSON": json.dumps({"puravita": {"2026-12-03": "Confirmer"}})}
        ledger_sources._cache.clear()
        self.addCleanup(ledger_sources._cache.clear)
        with patch.dict("os.environ", env, clear=True), patch("ledger_sources.SheetReader", Reader), \
                patch("ledger_sources.datetime", Clock):
            result = ledger_sources.calculate_client("puravita", "sheet", {})
        self.assertEqual(result["skus"][0]["calculated"], 800)


class NotReconciledTests(unittest.TestCase):
    """F2: no balance is VERIFIED until it is compared with ShipSidekick at the same cutoff."""

    def test_a_clean_balance_is_review_until_reconciled(self):
        row = balance(ALL_DAYS)
        self.assertEqual((row.status, row.reasons), ("REVIEW", [ledger.NOT_RECONCILED]))

    def test_the_inventory_page_says_stock_is_not_verified(self):
        html = (pathlib.Path(__file__).parent / "templates" / "workspace.html").read_text()
        self.assertIn('id="stock-not-verified"', html)


class ZeroTests(unittest.TestCase):
    """F3: a real zero is a number, not a blank."""

    def test_numeric_zero_is_zero_and_blank_is_unknown(self):
        for read in (ledger_sources.parse_int, ledger_sources.whole_number, ssk_check._int):
            self.assertEqual([read(0), read("0"), read(None), read("")], [0, 0, None, None], read)

    def test_an_approved_count_of_zero_is_kept(self):
        entry = {"quantity": 0, "date": "2026-12-01", "timing": "after_processing", "approved_by": "Approver"}
        with patch.dict("os.environ", {"INVENTORY_BASELINES_JSON": json.dumps({"puravita": {"PVT001": entry}})}):
            self.assertEqual(ledger_sources.private_baselines("puravita")["PVT001"].quantity, 0)


def level(**changes):
    return {"id": "L1", "availableQuantity": 5, "committedQuantity": 0, "incomingQuantity": 0,
            "reservedQuantity": 0, "damagedQuantity": 0, "safetyStockQuantity": 0, "qualityControlQuantity": 0,
            "productVariant": {"id": "V1", "sku": "S1", "title": "Item"}, **changes}


class Api:
    """Answers GET with prepared pages and records the parameters sent."""

    def __init__(self, *pages):
        self.pages, self.sent = list(pages), []

    def __call__(self, url, params=None, headers=None, timeout=None):
        self.sent.append(dict(params))
        body = self.pages[len(self.sent) - 1]

        class Response:
            status_code = 200

            @staticmethod
            def json():
                return body
        return Response()


def page(ids, total, cursor=None):
    body = {"object": "list", "data": [{"id": i} for i in ids], "hasMore": cursor is not None, "totalCount": total}
    return {**body, "nextCursor": cursor} if cursor else body


class QuantityTests(unittest.TestCase):
    """F4: an unreadable ShipSidekick quantity fails the store's read; it is never 0."""

    def levels(self, row):
        with patch("ssk_source.requests.get", Api({"data": [row], "hasMore": False, "totalCount": 1})):
            return ssk_source.inventory_levels("k")

    def test_a_real_zero_is_read(self):
        self.assertEqual(self.levels(level(availableQuantity=0))[0][0]["available"], 0)

    def test_missing_or_text_quantity_is_refused(self):
        missing = level()
        del missing["committedQuantity"]
        for row in (missing, level(availableQuantity=None), level(availableQuantity="25")):
            with self.assertRaises(ssk_source.SourceError) as caught:
                self.levels(row)
            self.assertEqual(caught.exception.code, "quantity_unreadable")

    def test_the_store_shows_a_named_error(self):
        ssk_source._cache.clear()
        api = Api({"data": [level(availableQuantity=None)], "hasMore": False, "totalCount": 1})
        with patch.dict("os.environ", {"SSK_API_KEY_ALL": "k"}, clear=True), patch("ssk_source.requests.get", api):
            store = ssk_source.read_stores(["puravita"])[0]
        self.assertEqual(store["error_code"], "quantity_unreadable")
        self.assertIn("quantity", store["error"])


class CompleteReadTests(unittest.TestCase):
    """F6: follow ShipSidekick's cursor, and compare what arrived with its own total."""

    def read(self, *pages, **kwargs):
        api = Api(*pages)
        with patch("ssk_source.requests.get", api):
            return *ssk_source.get_all("k", "/shipments", {"trackingStatus": "in-transit"}, **kwargs), api.sent

    def test_the_next_page_is_asked_for_by_cursor_with_the_same_filter(self):
        rows, truncated, sent = self.read(page(["a", "b"], 3, "CUR"), page(["c"], 3))
        self.assertEqual(([r["id"] for r in rows], truncated), (["a", "b", "c"], False))
        self.assertEqual((sent[1]["cursor"], sent[1]["trackingStatus"]), ("CUR", "in-transit"))
        self.assertNotIn("page", sent[1])

    def test_fewer_rows_than_the_total_is_incomplete(self):
        self.assertTrue(self.read(page(["a", "b"], 3))[1])

    def test_a_repeated_row_does_not_hide_a_missing_one(self):
        self.assertTrue(self.read(page(["a", "b"], 3, "CUR"), page(["b"], 3))[1])

    def test_a_row_added_during_the_read_is_not_a_gap(self):
        self.assertFalse(self.read(page(["a", "b"], 3, "CUR"), page(["c"], 4))[1])

    def test_rows_dropped_by_the_caller_still_count_as_received(self):
        self.assertFalse(self.read(page(["a", "b"], 2), each=lambda rows: rows[:1])[1])


class SalesWindowTests(unittest.TestCase):
    """F5 and F7: documented date filters, and no invented shipment identity."""

    def test_the_documented_date_filters_are_sent_as_exact_utc_times(self):
        api = Api({"data": [], "hasMore": False, "totalCount": 0})
        with patch("ssk_source.requests.get", api):
            ssk_sales.read_window("k", D2, "PuraVita")
        self.assertEqual((api.sent[0]["from"], api.sent[0]["to"]), ("2026-12-02T00:00:00Z", "2026-12-03T00:00:00Z"))
        self.assertFalse([name for name in api.sent[0] if name.startswith("dateRange")])

    def test_a_shipment_without_an_id_fails_the_read(self):
        shipment = {"createdAt": "2026-12-02T15:00:00Z", "packages": []}
        with patch("ssk_source.requests.get", Api({"data": [shipment], "hasMore": False, "totalCount": 1})), \
                self.assertRaises(ssk_source.SourceError) as caught:
            ssk_sales.read_window("k", D2, "PuraVita")
        self.assertEqual(caught.exception.code, "missing_id")
        self.assertIn("ID", ssk_sales.message("missing_id"))


if __name__ == "__main__":
    unittest.main()
