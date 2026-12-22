"""Issue #88: the client registry is the one roster, Vitalia is a full client with no fabricated
data, and the source report never leaks a setting's value."""
import ast
import base64
import json
import logging
import pathlib
import unittest
from unittest.mock import patch

import app as app_module
import clarifications
import registry
import ssk_source
import tracking

ROOT = pathlib.Path(__file__).resolve().parent
MARKERS = ("MARKER-SHEET-ID-0000000000000", "marker-shop.myshopify.com", "MARKER-SHOP-TOKEN",
           "CMARKER00001", "MARKER-SSK-KEY", "MARKER-SSK-OWN-KEY")
SIGNIN = {"SECRET_KEY": "k", "WORKSPACE_USER": "owner", "WORKSPACE_PASSWORD": "pw"}
AUTH = {"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()}


def settings(**extra):
    """Synthetic private settings for every source, with marker values and no Vitalia entry."""
    return {**SIGNIN,
            "INVENTORY_SHEETS_ENABLED": "true", "INVENTORY_LEDGER_ENABLED": "true",
            "SHOPIFY_ENABLED": "true", "SSK_API_ENABLED": "true",
            "INVENTORY_SHEETS_JSON": json.dumps({"muravai": MARKERS[0]}),
            "INVENTORY_SERVICE_ACCOUNT_JSON": json.dumps({"type": "service_account"}),
            "SHOPIFY_STORES_JSON": json.dumps({"muravai": {"shop": MARKERS[1], "token": MARKERS[2]}}),
            "CLIENT_CHANNELS_JSON": json.dumps({"muravai": MARKERS[3]}),
            "SSK_API_KEY_ALL": MARKERS[4], **extra}


class RosterTests(unittest.TestCase):
    def test_existing_six_clients_are_unchanged(self):
        # Snapshot of tracking.CLIENTS before #88: ids, names, initials and order.
        before = [("claritymd", "ClarityMD", "CM"), ("fascial-labs", "Fascial. Labs", "FL"),
                  ("muravai", "Muravai", "MU"), ("nuerosmile", "NeuroSmile", "NS"),
                  ("puravita", "PuraVita", "PV"), ("onset", "Onset", "ON")]
        self.assertEqual([(c["id"], c["name"], c["initials"]) for c in tracking.CLIENTS[:6]], before)

    def test_vitalia_is_the_one_new_client(self):
        self.assertEqual(tracking.CLIENTS[6:], [{"id": "vitalia", "name": "Vitalia", "initials": "VI"}])
        self.assertEqual(registry.ids(), [c["id"] for c in tracking.CLIENTS])

    def test_clarifications_lists_are_views_with_the_same_order(self):
        self.assertEqual(clarifications.CLIENT_ORDER,
                         ["muravai", "onset", "vitalia", "fascial-labs", "puravita", "nuerosmile", "claritymd"])
        self.assertEqual(set(clarifications.CLIENT_ORDER), set(registry.ids()))
        self.assertEqual(clarifications.CLIENT_NAMES["vitalia"], "Vitalia")

    def test_rule_status_comes_from_the_one_approval_function(self):
        with patch("client_rules.approval_status", return_value="SENTINEL") as status:
            self.assertEqual(registry.rule_status("muravai"), "SENTINEL")
        status.assert_called_once()
        self.assertEqual(registry.rule_status("vitalia"), "NONE")  # no package, never a default


class SingleRosterTests(unittest.TestCase):
    """A second client list anywhere outside registry.py fails (the drift #88 removes)."""

    def literal_rosters(self, tree):
        ids = set(registry.ids())
        for node in ast.walk(tree):
            if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
                strings = {e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
                records = {v.value for e in node.elts if isinstance(e, ast.Dict)
                           for k, v in zip(e.keys, e.values)
                           if isinstance(k, ast.Constant) and k.value == "id" and isinstance(v, ast.Constant)}
                if len((strings | records) & ids) >= 2:
                    yield node.lineno

    def test_no_module_outside_the_registry_defines_a_client_list(self):
        found = []
        for path in sorted(ROOT.glob("*.py")):
            if path.name == "registry.py" or path.name.startswith("test_"):
                continue
            found += [f"{path.name}:{line}" for line in self.literal_rosters(ast.parse(path.read_text()))]
        self.assertEqual(found, [])

    def test_the_check_catches_a_second_roster(self):
        tree = ast.parse('ORDER = ["muravai", "onset"]\nCLIENTS = [{"id": "puravita"}, {"id": "onset"}]')
        self.assertEqual(list(self.literal_rosters(tree)), [1, 2])


class ConfigReportTests(unittest.TestCase):
    def report(self, env):
        with patch.dict("os.environ", env, clear=True):
            return registry.config_report()

    def test_each_client_and_source(self):
        report = self.report(settings())
        self.assertEqual(report["clients"]["muravai"], {"sheets": "CONFIGURED", "shopify": "CONFIGURED",
                                                        "slack": "CONFIGURED", "shipsidekick": "CONFIGURED"})
        self.assertEqual(report["clients"]["vitalia"], {"sheets": "NOT_CONFIGURED", "shopify": "NOT_CONFIGURED",
                                                        "slack": "NOT_CONFIGURED", "shipsidekick": "CONFIGURED"})
        self.assertEqual(report["findings"], [])

    def test_a_store_with_an_unchecked_slug_never_uses_the_main_key(self):
        new = registry.Client("zz-new", "New", "ZZ", shared_ssk=False)
        with patch.dict("os.environ", {"SSK_API_KEY_ALL": MARKERS[4]}, clear=True), \
                patch.dict(registry._BY_ID, {"zz-new": new}):
            self.assertEqual(ssk_source.api_key("zz-new"), "")
            self.assertTrue(all(ssk_source.api_key(cid) for cid in registry.ids()))
            self.assertEqual(ssk_source._headers(ssk_source.api_key("vitalia"))["X-SSK-Client"], "vitalia")

    def test_unknown_clients_and_unused_keys_are_findings(self):
        env = settings(INVENTORY_SHEETS_JSON=json.dumps({"muravai": MARKERS[0], "zz-not-a-client": MARKERS[0]}),
                       SSK_API_KEY_MURAVAI=MARKERS[5])
        findings = self.report(env)["findings"]
        self.assertIn('INVENTORY_SHEETS_JSON has an entry for "zz-not-a-client", which is not a registered client.', findings)
        self.assertIn("SSK_API_KEY_MURAVAI is set but not used: every store is read with SSK_API_KEY_ALL.", findings)
        self.assertEqual(len(findings), 2)

    def test_a_malformed_entry_is_an_error_not_connected(self):
        env = settings(CLIENT_CHANNELS_JSON=json.dumps({"muravai": "not-a-channel"}))
        self.assertEqual(self.report(env)["clients"]["muravai"]["slack"], "ERROR")

    def test_invalid_json_fails_closed_for_that_source_only(self):
        report = self.report(settings(SHOPIFY_STORES_JSON="{broken"))
        self.assertEqual(report["sources"]["shopify"]["error"], "SHOPIFY_STORES_JSON is not valid JSON.")
        self.assertTrue(all(c["shopify"] == "ERROR" for c in report["clients"].values()))
        self.assertEqual(report["clients"]["muravai"]["sheets"], "CONFIGURED")  # other sources still report
        self.assertEqual(report["clients"]["muravai"]["slack"], "CONFIGURED")
        self.assertEqual(self.report(settings(CLIENT_CHANNELS_JSON="[]"))["sources"]["slack"]["error"],
                         "CLIENT_CHANNELS_JSON must be a JSON object.")

    def test_no_setting_value_in_the_report_or_logs(self):
        env = settings(SHOPIFY_STORES_JSON="{broken " + MARKERS[2], SSK_API_KEY_ZZ=MARKERS[5],
                       INVENTORY_SHEETS_JSON=json.dumps({"muravai": MARKERS[0], "zz": MARKERS[0]}))
        with self.assertLogs(level=logging.DEBUG) as logs, patch.dict("os.environ", env, clear=True):
            logging.getLogger("registry").warning("start")
            text = json.dumps(registry.snapshot())
        for marker in MARKERS:
            self.assertNotIn(marker, text)
            self.assertNotIn(marker, "\n".join(logs.output))


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()

    def get(self, path, env=None):
        with patch.dict("os.environ", env or settings(), clear=True):
            return self.client.get(path, headers=AUTH)

    def test_registry_route_needs_sign_in_and_is_read_only(self):
        with patch.dict("os.environ", settings(), clear=True):
            self.assertEqual(self.client.get("/api/registry").status_code, 401)
            self.assertEqual(self.client.post("/api/registry", headers=AUTH).status_code, 405)
        data = self.get("/api/registry").get_json()
        self.assertEqual([c["id"] for c in data["clients"]], registry.ids())
        vitalia = data["clients"][-1]
        self.assertEqual(vitalia["rule_status"], "NONE")
        self.assertEqual({k for k, v in vitalia["sources"].items() if v != "NOT_CONFIGURED"}, {"shipsidekick"})
        for marker in MARKERS:
            self.assertNotIn(marker, json.dumps(data))

    def test_registry_route_reports_a_broken_setting(self):
        data = self.get("/api/registry", settings(INVENTORY_SHEETS_JSON="{broken")).get_json()
        self.assertEqual(data["sources"]["sheets"]["error"], "INVENTORY_SHEETS_JSON is not valid JSON.")

    def test_demo_mode_invents_no_vitalia_shipments(self):
        with patch.dict("os.environ", {}, clear=True):
            data = self.client.get("/api/workspace").get_json()
        self.assertEqual(data["mode"], "demo")
        self.assertIn("vitalia", [c["id"] for c in data["clients"]])
        self.assertEqual(data["not_connected"], ["vitalia"])
        self.assertFalse([s for s in data["shipments"] if s["client_id"] == "vitalia"])
        self.assertEqual({s["client_id"] for s in data["shipments"]}, set(registry.ids()) - {"vitalia"})

    def test_live_mode_with_no_vitalia_records_shows_her_not_connected(self):
        class Conn:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def execute(self, *a):
                class R:
                    def fetchall(self): return [(1, {"client_id": "muravai", "carrier": "usps", "tracking_number": "SYN-1",
                                                     "carrier_status": "in_transit", "fulfillment_status": "fulfilled"})]
                return R()
        live = settings(APP_MODE="live", DATABASE_URL="unused", INVENTORY_SHEETS_ENABLED="false",
                        SHOPIFY_ENABLED="false", SSK_API_ENABLED="false")
        with patch("app.db", return_value=Conn()):
            data = self.get("/api/workspace", live).get_json()
            self.assertEqual(data["mode"], "live")
            self.assertEqual(data["not_connected"], ["vitalia"])
            # A webhook secret alone is no proof of a complete feed, so zero is still not claimed.
            data = self.get("/api/workspace", {**live, "SSK_WEBHOOK_SECRET_VITALIA": "x"}).get_json()
            self.assertEqual(data["not_connected"], ["vitalia"])

    def test_ssk_mode_connects_every_client_with_the_main_key_and_none_without_it(self):
        def snapshot(client_ids):
            return [{"id": cid, "error_code": "not_configured", "error": "x"} if not ssk_source.api_key(cid)
                    else {"id": cid, "rows": [], "truncated": False, "skipped_statuses": [],
                          "environment": "production", "fetched_at": "t"} for cid in client_ids]
        with patch("ssk_source.queue_snapshot", side_effect=snapshot):
            self.assertEqual(self.get("/api/workspace").get_json()["not_connected"], [])
            data = self.get("/api/workspace", settings(SSK_API_KEY_ALL="", SSK_API_KEY_MURAVAI="old")).get_json()
        self.assertEqual(data["not_connected"], registry.ids())

    def test_every_vitalia_data_route_without_a_source_is_unavailable_never_zero(self):
        """No Sheet, Shopify store or rules, and ShipSidekick down: each signed-in data route says so,
        and no Sheet or Shopify request is made for Vitalia."""
        no_network = patch("requests.Session.request", side_effect=AssertionError("no request for vitalia"))
        ssk_down = patch("ssk_source.requests.get", side_effect=ssk_source.requests.ConnectionError("down"))
        with no_network, ssk_down, patch("google.auth.transport.requests.AuthorizedSession.request",
                               side_effect=AssertionError("no Sheet read for vitalia")):
            inventory = self.get("/api/inventory?client_id=vitalia").get_json()
            self.assertEqual(inventory["sources"][0]["error_code"], "not_configured")
            incoming = self.get("/api/incoming?client_id=vitalia").get_json()
            self.assertEqual(incoming["source"]["error_code"], "not_configured")
            self.assertEqual(self.get("/api/daily-update?client_id=vitalia").status_code, 409)
            calculated = self.get("/api/inventory/calculated?client_id=vitalia").get_json()
            self.assertEqual(calculated["clients"][0]["error_code"], "not_configured")
            sku = self.get("/api/shopify/sku-check?client_id=vitalia").get_json()
            self.assertEqual(sku["clients"][0]["error_code"], "not_configured")
            self.assertEqual(self.get("/api/shopify/daily-orders?client_id=vitalia&date=2026-12-20").status_code, 503)
            ssk = self.get("/api/ssk/inventory?client_id=vitalia").get_json()
            self.assertEqual(ssk["clients"][0]["error_code"], "unavailable")
            self.assertEqual(self.get("/api/ssk/shipment-fields?client_id=vitalia").status_code, 502)
            with patch.dict("os.environ", settings(), clear=True):
                with self.client.session_transaction() as session:
                    session["csrf"] = "token"
                eod = self.client.post("/api/eod-report", json={"client_id": "vitalia"},
                                       headers={**AUTH, "X-CSRF-Token": "token"})
            self.assertEqual(eod.status_code, 409)
            self.assertIn("Vitalia inventory did not load", eod.get_json()["error"])


if __name__ == "__main__":
    unittest.main()
