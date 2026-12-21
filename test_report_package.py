"""Issue #81: optional EOD diagnostic export and comparison. Not a sent record, not authentication."""
import copy
import json
import os
import unittest
from unittest.mock import patch

import report_package as rp
from inventory import parse_dashboard
import test_eod_report
from test_eod_report import NAMES, SHEETS, csv_for

COMMIT = {"RENDER_GIT_COMMIT": "abc123def456"}


def package_for(client="puravita", rows="default", **kwargs):
    source = parse_dashboard(SHEETS[client]) | {"id": client, "source_url": "https://docs.google.com/spreadsheets/d/PRIVATE/edit"}
    shipments = csv_for(client) if rows == "default" else rows
    return rp.freeze(client, NAMES[client], source, shipments, csv_name="export.csv", **kwargs)


class FreezeTests(unittest.TestCase):
    def test_same_package_same_code_and_rules_is_match(self):
        with patch.dict(os.environ, COMMIT):
            for rows in ("default", []):  # a matching day and a held one (no shipments for a shipped day)
                package = package_for(rows=rows)
                first, again = rp.verify(package, "puravita"), rp.verify(copy.deepcopy(package), "puravita")
                self.assertEqual((first["state"], again["state"]), (rp.MATCH, rp.MATCH), first)

    def test_held_and_verified_reports_both_export(self):
        with patch.dict(os.environ, COMMIT):
            held = package_for(rows=[])
            ok = package_for()
        self.assertNotEqual(held["report_sha256"], ok["report_sha256"])
        self.assertEqual(ok["code_version"], COMMIT["RENDER_GIT_COMMIT"])
        self.assertIn(ok["rule_status"], ("PROPOSED", "APPROVED", "APPROVAL_RECORD_MISSING"))

    def test_only_bounded_inputs_no_names_addresses_or_sheet_link(self):
        shipments = [dict(r, **{"Ship To Name": "Jane Customer", "Ship To Address": "1 Private Lane"})
                     for r in csv_for("puravita")]
        text = json.dumps(package_for(rows=shipments))
        # Origin Address is the warehouse's own audit column, which the report already reads.
        for secret in ("Jane Customer", "1 Private Lane", "Ship To", "PRIVATE", "source_url"):
            self.assertNotIn(secret, text)

    def test_inputs_that_do_not_rebuild_the_shown_report_make_no_package(self):
        with self.assertRaises(rp.PackageError):
            package_for(report_text="some other report")

    def test_a_package_too_large_to_verify_is_never_offered(self):
        big = [dict(csv_for("puravita")[0], **{"Tracking Code": f"T{i:07d}", "Created Date": "1/1/20",
                                               "Items": "x" * 400}) for i in range(9000)]
        with self.assertRaises(rp.PackageError) as error:
            package_for(rows=big)
        self.assertIn("too large", str(error.exception))
        fits = package_for(rows=big[:6000])
        self.assertLess(len(json.dumps({"client_id": "puravita", "package": fits}).encode()), rp.MAX_BYTES)

    def test_unknown_code_version_is_never_match(self):
        with patch.dict(os.environ, {}, clear=True):
            package = package_for()
            result = rp.verify(package, "puravita")
        self.assertEqual(result["state"], rp.CANNOT_REPRODUCE)
        self.assertTrue(result["rerun_matches_text"])


class CompareTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, COMMIT)
        self.env.start()
        self.package = package_for()

    def tearDown(self):
        self.env.stop()

    def test_edited_payload_without_new_checksum_is_changed(self):
        self.package["inputs"]["source"]["as_of"] = "1 Jan 2020"
        result = rp.verify(self.package, "puravita")
        self.assertEqual(result["state"], rp.CHANGED)
        self.assertIn("checksum", result["reasons"][0])

    def test_rewritten_payload_and_checksum_is_never_called_authentic(self):
        self.package["inputs"]["shipments"] = []
        self.package["checksum"] = rp._checksum(self.package)
        result = rp.verify(self.package, "puravita")
        self.assertEqual(result["state"], rp.CHANGED)  # the rerun no longer gives the exported text
        self.assertTrue(result["authenticity"].startswith("not verified"))
        self.package["report_sha256"] = rp._sha(rp._build(self.package["inputs"])["text"])
        self.package["checksum"] = rp._checksum(self.package)
        forged = rp.verify(self.package, "puravita")
        self.assertEqual(forged["state"], rp.MATCH)  # consistent file, but...
        self.assertTrue(forged["authenticity"].startswith("not verified"))  # ...never claimed authentic

    def test_changed_rules_or_code_cannot_reproduce(self):
        with patch("rule_version.source", side_effect=lambda obj: "edited"):
            self.assertEqual(rp.verify(self.package, "puravita")["state"], rp.CANNOT_REPRODUCE)
        with patch.dict(os.environ, {"RENDER_GIT_COMMIT": "fff999"}):
            result = rp.verify(self.package, "puravita")
        self.assertEqual(result["state"], rp.CANNOT_REPRODUCE)
        self.assertIn("App code changed", result["reasons"][0])

    def test_missing_malformed_or_wrong_client_is_an_error(self):
        bad = [None, [], {}, dict(self.package, schema="x"), dict(self.package, extra=1),
               dict(self.package, inputs={"client_id": "puravita"}),
               dict(self.package, inputs=dict(self.package["inputs"], shipments="rows")),
               dict(self.package, inputs=dict(self.package["inputs"],
                                              shipments=[dict(self.package["inputs"]["shipments"][0], Name="x")]))]
        for package in bad:
            with self.assertRaises(rp.PackageError, msg=repr(package)[:80]):
                rp.verify(package, "puravita")
        with self.assertRaises(rp.PackageError):
            rp.verify(self.package, "muravai")


class VerifyEndpointTests(unittest.TestCase):
    # The EOD endpoint fixtures, without re-running EndpointTests' own tests here.
    _base = test_eod_report.EndpointTests
    setUp, tearDown, post = _base.setUp, _base.tearDown, _base.post

    def verify_post(self, body, csrf="token"):
        with self.client.session_transaction() as session:
            session["csrf"] = "token"
        return self.client.post("/api/eod-report/verify", json=body, headers={**self.auth, "X-CSRF-Token": csrf})

    @patch("app.read_incoming", return_value=[{"id": "puravita", "available": False}])
    @patch("app.read_dashboards")
    def test_report_package_round_trips_without_reading_any_sheet(self, dashboards, _incoming):
        dashboards.return_value = [parse_dashboard(SHEETS["puravita"]) | {"id": "puravita"}]
        with patch.dict(os.environ, COMMIT), \
                patch("app.daily_sales_rows", return_value=((csv_for("puravita"), None), None)):
            data = self.post({"client_id": "puravita"}).get_json()
        package = data["diagnostic_package"]
        self.assertIsNone(data["diagnostic_package_error"])
        self.assertEqual(package["report_sha256"], rp._sha(data["report"]["text"]))
        dashboards.reset_mock()
        _incoming.reset_mock()
        with patch.dict(os.environ, COMMIT), patch("app.daily_sales_rows") as sales:
            response = self.verify_post({"client_id": "puravita", "package": package})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["verification"]["state"], rp.MATCH)
        dashboards.assert_not_called()
        _incoming.assert_not_called()
        sales.assert_not_called()

    def test_verify_needs_sign_in_csrf_and_a_valid_body(self):
        self.assertEqual(self.client.post("/api/eod-report/verify", json={}).status_code, 401)
        self.assertEqual(self.verify_post({"client_id": "puravita", "package": {}}, csrf="wrong").status_code, 403)
        for body in ([], {"client_id": "nobody", "package": {}}, {"client_id": "puravita"},
                     {"client_id": "puravita", "package": {"schema": "x"}}):
            self.assertEqual(self.verify_post(body).status_code, 400, body)
        with self.client.session_transaction() as session:
            session["csrf"] = "token"
        big = self.client.post("/api/eod-report/verify", data="x" * (rp.MAX_BYTES + 1),
                               headers={**self.auth, "X-CSRF-Token": "token", "Content-Type": "application/json"})
        self.assertEqual(big.status_code, 400)
