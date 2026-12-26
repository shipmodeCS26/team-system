"""Issue #100: read-only ShipSidekick daily usage. Synthetic shipments only; no network."""
import base64
import json
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from werkzeug.security import generate_password_hash

import eod
import ledger_sources
import ssk_sales
import ssk_source
from app import app

KEY_ENV = {"SSK_API_ENABLED": "true", "SSK_API_KEY_ALL": "ssk_secret_puravita"}
NOW = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)      # 10 AM ET on Dec 21
CODE = "CAP-MAGNESIUM-360"                                      # PuraVita's rule-package code


def shipment(sid, created, qty=1, sku=CODE, void=None, name="Magnesium"):
    return {"id": sid, "createdAt": created, "trackingCode": f"TRK{sid}", "voidStatus": void,
            "order": {"name": f"#{sid}"}, "tracker": {"status": "in_transit"},
            "toAddress": {"name": "Jane Private", "street1": "1 Secret St", "city": "Nowhere"},
            "packages": [{"lineItems": [{"quantity": qty, "productVariant": {"sku": sku, "product": {"name": name}}}]}]}


def window_api(by_window, truncated=()):
    """Fake get_all: returns the shipments listed for the requested window day."""
    calls = []

    def get_all(key, path, params=None):
        calls.append((path, dict(params)))
        day = date.fromisoformat(params["from"][:10])
        return list(by_window.get(day, [])), day in truncated
    return get_all, calls


class MappingTests(unittest.TestCase):
    def test_row_has_only_daily_sales_columns_and_no_private_fields(self):
        row = ssk_sales.to_sales_row(shipment(1, "2026-12-10T15:00:00Z", qty=2), "PuraVita")
        self.assertEqual(tuple(row), eod.REQUIRED_COLUMNS)
        self.assertEqual(row["Items"], f"2x Magnesium ({CODE})")
        text = json.dumps(row)
        for private in ("Jane", "Secret", "Nowhere"):
            self.assertNotIn(private, text)

    def test_created_date_is_the_eastern_day_at_the_utc_midnight_boundary(self):
        self.assertEqual(ssk_sales.to_sales_row(shipment(1, "2026-12-10T03:00:00Z"), "P")["Created Date"], "2026-12-09")
        self.assertEqual(ssk_sales.to_sales_row(shipment(2, "2026-12-10T05:30:00Z"), "P")["Created Date"], "2026-12-10")

    def test_voided_shipments_are_excluded_from_usage(self):
        import client_rules
        rules = client_rules.package("puravita")
        rows = [ssk_sales.to_sales_row(shipment(1, "2026-12-10T15:00:00Z", qty=3), rules.organization),
                ssk_sales.to_sales_row(shipment(2, "2026-12-10T16:00:00Z", qty=5, void="voided"), rules.organization)]
        report = eod.build_eod(rows, rules)[date(2026, 12, 10)]
        self.assertEqual((report.usage["PVT001"], report.voided_excluded), (3, 1))

    def test_a_pack_sku_with_no_rule_is_an_unknown_item_not_usage(self):
        import client_rules
        rules = client_rules.package("puravita")
        row = ssk_sales.to_sales_row(shipment(1, "2026-12-10T15:00:00Z", sku=CODE + "X3"), rules.organization)
        report = eod.build_eod([row], rules)[date(2026, 12, 10)]
        self.assertEqual(report.usage["PVT001"], 0)
        self.assertTrue(report.unknown_items and report.needs_review)

    def test_a_line_without_a_whole_quantity_is_never_counted(self):
        bad = shipment(1, "2026-12-10T15:00:00Z", qty="2")
        self.assertTrue(ssk_sales.to_sales_row(bad, "P")["Items"].startswith("0x "))


class CoverageTests(unittest.TestCase):
    def setUp(self):
        for store in (ssk_sales._windows, ssk_sales._snapshots, ssk_sales._refreshing):
            store.clear()
            self.addCleanup(store.clear)

    def read(self, by_window, start=date(2026, 12, 17), truncated=()):
        get_all, calls = window_api(by_window, truncated)
        with patch.dict("os.environ", KEY_ENV, clear=True), patch("ssk_source.get_all", get_all):
            return ssk_sales.read_sales("puravita", start, "PuraVita", now=NOW), calls

    def test_complete_read_covers_every_day_through_yesterday_including_empty_days(self):
        out, calls = self.read({date(2026, 12, 17): [shipment(1, "2026-12-17T15:00:00Z")],
                                date(2026, 12, 19): [shipment(2, "2026-12-19T20:00:00Z")]})
        self.assertEqual(out["covered"], [date(2026, 12, d) for d in (17, 18, 19, 20)])  # never today (21st)
        self.assertEqual([r["Created Date"] for r in out["rows"]], ["2026-12-17", "2026-12-19"])
        # Windows run from the start through the day after yesterday, so each ET day has two windows.
        self.assertEqual([c[1]["from"][:10] for c in calls],
                         ["2026-12-17", "2026-12-18", "2026-12-19", "2026-12-20", "2026-12-21"])
        self.assertTrue(all(c[0] == "/shipments" and c[1]["to"] for c in calls))

    def test_a_shipment_seen_in_two_windows_counts_once(self):
        late = shipment(7, "2026-12-18T00:00:00Z")      # Dec 17 ET, on the edge of both windows
        out, _ = self.read({date(2026, 12, 17): [late], date(2026, 12, 18): [late]})
        self.assertEqual(len(out["rows"]), 1)

    def test_today_is_never_in_the_rows(self):
        out, _ = self.read({date(2026, 12, 21): [shipment(9, "2026-12-21T14:00:00Z")]})
        self.assertEqual(out["rows"], [])

    def test_a_truncated_window_fails_the_whole_read(self):
        with self.assertRaises(ssk_source.SourceError) as caught:
            self.read({}, truncated={date(2026, 12, 18)})
        self.assertEqual(caught.exception.code, "window_truncated")

    def test_rows_far_outside_the_window_mean_the_filter_was_ignored(self):
        with self.assertRaises(ssk_source.SourceError) as caught:
            self.read({date(2026, 12, 17): [shipment(1, "2026-11-01T15:00:00Z")]})
        self.assertEqual(caught.exception.code, "window_ignored")

    def test_plausible_nearby_rows_also_mean_the_filter_was_ignored(self):
        for created in ("2026-12-16T23:59:59Z", "2026-12-18T00:00:01Z"):
            with self.subTest(created), patch("ssk_source.get_all", return_value=([shipment(1, created)], False)), \
                    self.assertRaises(ssk_source.SourceError) as caught:
                ssk_sales.read_window("k", date(2026, 12, 17), "Org")
            self.assertEqual(caught.exception.code, "window_ignored")

    def test_a_refused_window_is_a_named_error(self):
        def refuse(key, path, params=None):
            raise ssk_source.SourceError("read_failed", 400)
        with patch.dict("os.environ", KEY_ENV, clear=True), patch("ssk_source.get_all", refuse), \
                self.assertRaises(ssk_source.SourceError) as caught:
            ssk_sales.read_sales("puravita", date(2026, 12, 17), "PuraVita", now=NOW)
        self.assertEqual(caught.exception.code, "window_refused")

    def test_only_get_to_the_allowlisted_shipments_path_is_sent(self):
        sent = []

        class Response:
            status_code = 200

            @staticmethod
            def json():
                return {"data": [], "hasMore": False}

        def fake_get(url, params=None, timeout=None, headers=None):
            sent.append((url, params))
            return Response()
        with patch.dict("os.environ", KEY_ENV, clear=True), patch("ssk_source.requests.get", fake_get), \
                patch("ssk_source.requests.post", side_effect=AssertionError("no POST")):
            ssk_sales.read_sales("puravita", date(2026, 12, 19), "PuraVita", now=NOW)
        self.assertTrue(sent)
        self.assertTrue(all(url.endswith("/shipments") for url, _ in sent))

    def test_no_key_is_not_configured(self):
        with patch.dict("os.environ", {"SSK_API_ENABLED": "true"}, clear=True), \
                self.assertRaises(ssk_source.SourceError) as caught:
            ssk_sales.read_sales("puravita", date(2026, 12, 17), "PuraVita", now=NOW)
        self.assertEqual(caught.exception.code, "not_configured")


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        for store in (ssk_sales._windows, ssk_sales._snapshots, ssk_sales._refreshing):
            store.clear()
            self.addCleanup(store.clear)

    def test_first_call_is_loading_then_the_finished_read_or_its_error_is_served(self):
        started = []
        with patch("ssk_sales._spawn", lambda target, args: started.append(args)):
            with self.assertRaises(ssk_source.SourceError) as caught:
                ssk_sales.snapshot("puravita", date(2026, 12, 17), "PuraVita")
            self.assertEqual(caught.exception.code, "loading")
            with self.assertRaises(ssk_source.SourceError):
                ssk_sales.snapshot("puravita", date(2026, 12, 17), "PuraVita")
        self.assertEqual(len(started), 1)  # a read already running is not started twice
        with patch("ssk_sales.read_sales", return_value={"rows": [], "covered": [], "read_at": "x"}):
            ssk_sales._refresh(*started[0])
        with patch("ssk_sales._spawn", lambda target, args: None):
            self.assertEqual(ssk_sales.snapshot("puravita", date(2026, 12, 17), "PuraVita")["read_at"], "x")
        with patch("ssk_sales.read_sales", side_effect=ssk_source.SourceError("window_truncated")):
            ssk_sales._refresh(*started[0])
        with patch("ssk_sales._spawn", lambda target, args: None), \
                self.assertRaises(ssk_source.SourceError) as caught:
            ssk_sales.snapshot("puravita", date(2026, 12, 17), "PuraVita")
        self.assertEqual(caught.exception.code, "window_truncated")
        self.assertEqual(ssk_sales._refreshing, set())


class SourceSwitchTests(unittest.TestCase):
    def test_default_and_unreadable_settings_keep_the_sheet(self):
        for raw in (None, "not json", '["ssk"]', '{"puravita": "other"}'):
            env = {} if raw is None else {"INVENTORY_SALES_SOURCE_JSON": raw}
            with patch.dict("os.environ", env, clear=True):
                self.assertEqual(ssk_sales.sales_source("puravita"), "sheet")
        with patch.dict("os.environ", {"INVENTORY_SALES_SOURCE_JSON": '{"puravita": "ssk"}'}, clear=True):
            self.assertEqual(ssk_sales.sales_source("puravita"), "ssk")
            self.assertEqual(ssk_sales.sales_source("muravai"), "sheet")


class CalculateClientTests(unittest.TestCase):
    def setUp(self):
        ledger_sources._cache.clear()
        self.addCleanup(ledger_sources._cache.clear)

    def run_client(self, env, snapshot=None, error=None, sheet_rows=()):
        reader = ledger_sources.SheetReader.__new__(ledger_sources.SheetReader)
        reader.daily_sales = lambda: list(sheet_rows)
        reader.approved_records = lambda wanted: ([], [], [], [])

        def snap(client_id, start, organization):
            if error:
                raise ssk_source.SourceError(error)
            return snapshot
        with patch("ledger_sources.SheetReader", return_value=reader), patch.dict("os.environ", env, clear=True), \
                patch("ssk_sales.snapshot", side_effect=snap) as called:
            return ledger_sources.calculate_client("puravita", "sheet", {}), called

    def test_sheet_is_the_default_and_ssk_is_not_read(self):
        out, called = self.run_client(KEY_ENV)
        self.assertEqual(out["sales_source"], {"source": "sheet"})
        called.assert_not_called()

    def test_ssk_source_uses_shipsidekick_rows(self):
        env = {**KEY_ENV, "INVENTORY_SALES_SOURCE_JSON": '{"puravita": "ssk"}'}
        row = ssk_sales.to_sales_row(shipment(1, "2026-12-18T15:00:00Z", qty=4), "PuraVita")
        snap = {"rows": [row], "covered": [date(2026, 12, 18), date(2026, 12, 19)], "read_at": NOW.isoformat()}
        out, called = self.run_client(env, snapshot=snap)
        self.assertEqual(out["sales_source"]["source"], "ssk")
        self.assertEqual((out["sales_source"]["covered_from"], out["sales_source"]["covered_through"]),
                         ("2026-12-18", "2026-12-19"))
        self.assertEqual(out["latest_eod"]["date"], "2026-12-18")
        called.assert_called_once()

    def test_ssk_without_a_key_or_still_loading_gives_a_named_error_and_no_number(self):
        env = {**KEY_ENV, "INVENTORY_SALES_SOURCE_JSON": '{"puravita": "ssk"}'}
        for code in ("loading", "not_configured", "window_truncated"):
            out, _ = self.run_client(env, error=code)
            self.assertEqual(out["error_code"], "sales_" + code)
            self.assertNotIn("skus", out)
        out, _ = self.run_client({**env, "SSK_API_ENABLED": "false"})
        self.assertEqual(out["error_code"], "sales_not_configured")


class ParityTests(unittest.TestCase):
    def test_differences_are_listed_per_day_and_sku_and_missing_sheet_days_are_named(self):
        import client_rules
        rules = client_rules.package("puravita")
        a = [ssk_sales.to_sales_row(shipment(1, "2026-12-18T15:00:00Z", qty=2), rules.organization)]
        b = [ssk_sales.to_sales_row(shipment(1, "2026-12-18T15:00:00Z", qty=3), rules.organization)]
        out = ssk_sales.parity(eod.build_eod(a, rules), eod.build_eod(b, rules),
                               [date(2026, 12, 18), date(2026, 12, 19)], rules.skus)
        self.assertEqual(out["differences"], [{"date": "2026-12-18", "sku": "PVT001", "sheet": 2,
                                               "shipsidekick": 3, "difference": 1}])
        self.assertEqual(out["days_missing_from_sheet"], ["2026-12-19"])
        self.assertEqual(out["writes"], "disabled")

    def test_parity_route_requires_sign_in(self):
        env = {"SSK_API_ENABLED": "true", "WORKSPACE_USER": "owner", "SECRET_KEY": "s",
               "WORKSPACE_PASSWORD_HASH": generate_password_hash("pw", method="pbkdf2:sha256")}
        with patch.dict("os.environ", env, clear=True):
            self.assertEqual(app.test_client().get("/api/inventory/sales-parity?client_id=puravita").status_code, 401)
            auth = {"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()}
            self.assertEqual(app.test_client().get("/api/inventory/sales-parity?client_id=nope",
                                                   headers=auth).status_code, 400)


if __name__ == "__main__":
    unittest.main()
