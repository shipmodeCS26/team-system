import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

import ssk_source
import start_of_day as S

TODAY = date(2026, 11, 30)  # a Monday


def at(day, hour=12):
    """That Eastern day and hour, as a UTC time."""
    return datetime(day.year, day.month, day.day, hour, tzinfo=S.ET).astimezone(timezone.utc)


FASCIAL = next(e for e in S.CATALOG if e["store"] == "fascial-labs")
HEADER = ["Store", "Product", "Type", "Units", "Date", "Timing", "Confirmed by", "Note"]


class ParseTests(unittest.TestCase):
    def test_valid_rows_and_every_reason_a_row_is_refused(self):
        entries, problems = S.parse_entries([
            HEADER,
            ["Fascial Lab", "TrueForm", "Count", "27,616", "11/26/2026", "After labels", "Orlando", ""],
            ["Fascial", "TS", "Received", "4968", "2026-11-27", "", "Orlando", "PO"],
            ["Nowhere", "TrueForm", "Count", "1", "11/26/2026", "After labels", "Orlando"],
            ["Onset", "Gummies", "Count", "1", "11/26/2026", "After labels", "Orlando"],
            ["Onset", "Shaker", "Guess", "1", "11/26/2026", "After labels", "Orlando"],
            ["Onset", "Shaker", "Count", "about 10", "11/26/2026", "After labels", "Orlando"],
            ["Onset", "Shaker", "Count", "10", "", "After labels", "Orlando"],
            ["Onset", "Shaker", "Count", "10", "11/26/2026", "After labels", ""],
            ["Onset", "Shaker", "Count", "10", "11/26/2026", "", "Orlando"],
            ["", "", "", "", "", "", ""],
        ])
        self.assertEqual([(e.store, e.product, e.kind, e.units, e.day, e.timing) for e in entries],
                         [("fascial-labs", "TF", "count", 27616, date(2026, 11, 26), S.AFTER),
                          ("fascial-labs", "TS", "received", 4968, date(2026, 11, 27), "")])
        self.assertEqual(len(problems), 7)
        for reason in ("store not recognised", "product not recognised", "type must be", "not a whole number",
                       "date missing", "not confirmed", "timing must be"):
            self.assertTrue(any(reason in p for p in problems), reason)

    def test_missing_columns_are_reported_not_guessed(self):
        entries, problems = S.parse_entries([["Store", "Product", "Units"], ["Onset", "Shaker", "5"]])
        self.assertEqual(entries, [])
        self.assertIn("needs the columns", problems[0])

    def test_no_sheet_means_waiting_on_count(self):
        with patch.dict("os.environ", {}, clear=True):
            entries, problems = S.read_entries()
        self.assertEqual(entries, [])
        self.assertIn("waiting on count", problems[0])


class CalculationTests(unittest.TestCase):
    def labels(self):
        return [
            (at(date(2026, 11, 26)), False, [("FASCSUPP-1", 10)]),            # count day
            (at(date(2026, 11, 27)), False, [("FASCSUPPx2", 5), ("FAC3XBDL", 1)]),  # 13 TF
            (at(date(2026, 11, 28)), False, [("TrueForm Bundle-3", 2)]),        # 4 TF + 2 TS
            (at(date(2026, 11, 28)), True, [("FASCSUPP-1", 999)]),             # voided: ignored
            (at(date(2026, 11, 29), 23), False, [("FASCSUPP-1", 7), ("MYSTERY", 3)]),  # 11 PM Eastern
            (at(TODAY), False, [("FASCSUPP-1", 50)]),                           # today: not yet
        ]

    def test_bundles_voids_unmapped_and_eastern_days(self):
        used, unmapped = S.units_by_day(self.labels(), FASCIAL["units"])
        self.assertEqual(used[date(2026, 11, 27)], {"TF": 13})
        self.assertEqual(used[date(2026, 11, 28)], {"TF": 4, "TS": 2})
        self.assertEqual(used[date(2026, 11, 29)], {"TF": 7})  # 11 PM Eastern stays on the 29th
        self.assertEqual(unmapped, {date(2026, 11, 29): {"MYSTERY": 3}})

    def rows(self, entries, on_hand=None):
        used, _ = S.units_by_day(self.labels(), FASCIAL["units"])
        return {r["key"]: r for r in S.product_rows(FASCIAL, entries, used, TODAY, on_hand or {})}

    def entry(self, product, kind, units, day, timing=S.AFTER, row=2):
        return S.Entry("fascial-labs", product, kind, units, day, timing, "Orlando", row)

    def test_after_labels_count_subtracts_from_the_next_day(self):
        rows = self.rows([self.entry("TF", "count", 1000, date(2026, 11, 26))], {"FASCSUPP-1": 990})
        tf = rows["TF"]
        self.assertEqual((tf["labels_since"], tf["real"], tf["status"]), (24, 976, "ok"))
        self.assertEqual(tf["labels_yesterday"], 7)
        self.assertEqual(tf["ssk_difference"], 64)  # 990 - (976 - 50 units on today's labels)
        self.assertEqual(rows["TS"]["status"], "waiting_on_count")
        self.assertIsNone(rows["TS"]["real"])

    def test_before_labels_count_includes_that_day_and_its_receipts(self):
        rows = self.rows([self.entry("TF", "count", 1000, date(2026, 11, 26), S.BEFORE),
                          self.entry("TF", "received", 500, date(2026, 11, 26), row=3),
                          self.entry("TF", "received", 200, date(2026, 11, 28), row=4)])
        self.assertEqual((rows["TF"]["labels_since"], rows["TF"]["received_since"], rows["TF"]["real"]),
                         (34, 700, 1666))

    def test_receipt_on_the_day_of_an_after_count_is_already_in_the_count(self):
        rows = self.rows([self.entry("TF", "count", 1000, date(2026, 11, 26)),
                          self.entry("TF", "received", 500, date(2026, 11, 26), row=3)])
        self.assertEqual(rows["TF"]["received_since"], 0)

    def test_latest_count_wins_and_negative_is_flagged_not_hidden(self):
        rows = self.rows([self.entry("TF", "count", 1000, date(2026, 11, 20)),
                          self.entry("TF", "count", 10, date(2026, 11, 27), row=3)])
        self.assertEqual((rows["TF"]["count"]["units"], rows["TF"]["real"], rows["TF"]["status"]),
                         (10, -1, "negative"))

    def test_count_older_than_the_limit_gives_no_number(self):
        rows = self.rows([self.entry("TF", "count", 1000, date(2026, 10, 1))])
        self.assertEqual((rows["TF"]["status"], rows["TF"]["real"]), ("count_too_old", None))

    def test_labels_are_read_back_to_the_oldest_count_used(self):
        entries = [self.entry("TF", "count", 1, date(2026, 11, 21)),
                   self.entry("TS", "count", 1, date(2026, 11, 25), S.BEFORE)]
        self.assertEqual(S.earliest_day(FASCIAL, entries, TODAY), date(2026, 11, 22))
        self.assertEqual(S.earliest_day(FASCIAL, [], TODAY), date(2026, 11, 29))


class ExplainTests(unittest.TestCase):
    COUNT = S.Entry("fascial-labs", "TF", "count", 1000, date(2026, 11, 26), S.AFTER, "Orlando", 2)

    def row(self, ssk, real=1000):
        return {"key": "TF", "real": real, "ssk_on_hand": ssk, "status": "ok", "received_since": 0}

    def po(self, name, status, day, qty, sku="FASCSUPPx2"):
        return {"name": name, "status": status, "received_at": at(day), "lines": [(sku, qty)]}

    def test_match_and_todays_labels_already_deducted(self):
        row = self.row(990)
        S.explain(row, self.COUNT, [], FASCIAL["units"], "TF", today_units=10)
        self.assertEqual((row["check"]["status"], row["ssk_difference"]), ("match", 0))

    def test_full_po_received_after_the_count_is_added(self):
        row = self.row(1400)
        S.explain(row, self.COUNT, [self.po("#PO-5", "received", date(2026, 11, 28), 200)], FASCIAL["units"], "TF", 0)
        self.assertEqual((row["check"]["status"], row["real"], row["received_since"], row["ssk_difference"]),
                         ("po_added", 1400, 400, 0))

    def test_po_received_before_an_after_labels_count_is_not_used(self):
        row = self.row(1400)
        S.explain(row, self.COUNT, [self.po("#PO-5", "received", date(2026, 11, 26), 200)], FASCIAL["units"], "TF", 0)
        self.assertEqual((row["check"]["status"], row["real"]), ("higher", 1000))

    def test_partial_po_is_flagged_not_added(self):
        row = self.row(1300)
        S.explain(row, self.COUNT, [self.po("#PO-5", "partially-received", date(2026, 11, 28), 200)],
                  FASCIAL["units"], "TF", 0)
        self.assertEqual((row["check"]["status"], row["real"]), ("po_partial", 1000))
        self.assertIn("#PO-5", row["check"]["text"])

    def test_placeholder_is_flagged_and_never_counted(self):
        row = self.row(11000)
        S.explain(row, self.COUNT, [self.po("#PO-5", "received", date(2026, 11, 28), 200)], FASCIAL["units"], "TF", 0)
        self.assertEqual((row["check"]["status"], row["real"], row["ssk_difference"]), ("higher", 1000, 10000))
        self.assertIn("Orlando", row["check"]["text"])

    def test_lower_means_a_receipt_may_be_missing(self):
        row = self.row(600)
        S.explain(row, self.COUNT, [], FASCIAL["units"], "TF", 0)
        self.assertEqual((row["check"]["status"], row["ssk_difference"]), ("lower", -400))

    def test_a_po_can_fix_a_negative_number(self):
        row = self.row(500, real=-100)
        row["status"] = "negative"
        S.explain(row, self.COUNT, [self.po("#PO-5", "received", date(2026, 11, 28), 300)], FASCIAL["units"], "TF", 0)
        self.assertEqual((row["real"], row["status"]), (500, "ok"))

    def test_muravai_kits_come_from_teflon_tape_lines(self):
        muravai = next(e for e in S.CATALOG if e["store"] == "muravai")
        count = S.Entry("muravai", "K", "count", 100, date(2026, 11, 26), S.AFTER, "Orlando", 2)
        po = {"name": "#PO-29", "status": "received", "received_at": at(date(2026, 11, 28)),
              "lines": [("shower hose", 51), ("shower connector", 50), ("Teflon Tape-360-USA", 50)]}
        row = {"key": "K", "real": 100, "ssk_on_hand": 150, "status": "ok", "received_since": 0}
        S.explain(row, count, [po], muravai["po_units"], "K", 0)
        self.assertEqual((row["check"]["status"], row["real"]), ("po_added", 150))


class StoreAndMessageTests(unittest.TestCase):
    def test_store_without_a_key_is_could_not_check(self):
        result = S.build_store(FASCIAL, [], TODAY, credential_for=lambda store: "")
        self.assertEqual(result["error"], "not_configured")

    def test_store_read_end_to_end_with_fake_shipsidekick(self):
        levels = [{"sku": "FASCSUPP-1", "on_hand": 900}, {"sku": "FASCSUPP-1", "on_hand": 5}]
        labels = [(at(date(2026, 11, 29)), False, [("FASCSUPPx2", 3)])]
        with patch("ssk_source.inventory_levels", return_value=(levels, False)), \
                patch("ssk_source.purchase_orders", return_value=[]), \
                patch("ssk_source.labels_since", return_value=(labels, False)) as since:
            result = S.build_store(FASCIAL, [S.Entry("fascial-labs", "TF", "count", 100, date(2026, 11, 28),
                                                     S.AFTER, "Orlando", 2)], TODAY,
                                   credential_for=lambda store: ssk_source.Credential("k", store))
        self.assertEqual(since.call_args[0][1], S.start_utc(date(2026, 11, 29)))
        tf = result["products"][0]
        self.assertEqual((tf["real"], tf["ssk_on_hand"], result["labels_yesterday"]), (94, 905, 1))

    def test_ssk_error_is_reported_per_store(self):
        with patch("ssk_source.inventory_levels", side_effect=ssk_source.SourceError("access_denied")):
            result = S.build_store(FASCIAL, [], TODAY, credential_for=lambda store: "k")
        self.assertEqual(result["error"], "access_denied")

    def test_orlando_message_format(self):
        stores = [
            {"brand": "Fascial Lab", "products": [
                {"key": "TF", "product": "TrueForm", "real": 20730, "status": "ok"},
                {"key": "TS", "product": "TrueSleep", "real": None, "status": "waiting_on_count"}]},
            {"brand": "Vitalia", "products": [{"key": "VIT", "product": "Cayenne", "real": -5, "status": "negative"}]},
            {"brand": "Onset", "products": [{"key": "CAN", "product": "Canister", "real": None,
                                             "status": "waiting_on_count"}]},
            {"brand": "PuraVita", "error": "unavailable"},
        ]
        text = S.orlando_text(stores, TODAY)
        self.assertTrue(text.startswith("Hi Orlando,\nHere's our inventory available for Monday, Nov 30, "
                                        "after yesterday's labels, organized by brand:"))
        self.assertIn("Fascial Lab\n• TrueForm: 20,730 units\n• TrueSleep: waiting on count", text)
        self.assertIn("• Cayenne: needs a recount", text)
        self.assertNotIn("Canister", text)
        self.assertIn("PuraVita\n• Could not check this morning", text)
        self.assertTrue(text.endswith("Please let us know if you have any questions or see any discrepancies."))

    def test_one_failing_store_never_stops_the_others(self):
        def boom(entry, entries, today, credential_for):
            if entry["store"] == "onset":
                raise RuntimeError("x")
            return {"store": entry["store"], "brand": entry["brand"], "products": []}
        with patch("start_of_day.build_store", boom), patch("start_of_day.read_entries", return_value=([], [])):
            result = S.build(TODAY)
        errors = [s["store"] for s in result["stores"] if s.get("error")]
        self.assertEqual(errors, ["onset"])
        self.assertEqual(len(result["stores"]), len(S.CATALOG))


class LabelReaderTests(unittest.TestCase):
    def test_reads_pages_until_an_older_label_and_only_gets(self):
        since = datetime(2026, 11, 29, 5, tzinfo=timezone.utc)
        pages = [
            {"data": [{"createdAt": "2026-11-30T01:00:00Z", "voidStatus": None,
                       "packages": [{"lineItems": [{"quantity": 2, "productVariant": {"sku": "A"}}]}]}],
             "hasMore": True},
            {"data": [{"createdAt": "2026-11-29T06:00:00Z", "voidStatus": "voided", "packages": []},
                      {"createdAt": "2026-11-28T23:00:00Z", "packages": []}], "hasMore": True},
        ]
        calls = []

        def fake_get(key, path, params=None, method="GET"):
            calls.append((path, params["page"], method))
            return pages[params["page"] - 1]
        with patch("ssk_source._get", fake_get):
            rows, truncated = ssk_source.labels_since("k", since)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][2], [("A", 2)])
        self.assertTrue(rows[1][1])
        self.assertFalse(truncated)
        self.assertEqual(calls, [("/shipments", 1, "GET"), ("/shipments", 2, "GET")])


if __name__ == "__main__":
    unittest.main()
