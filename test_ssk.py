import base64
import json
import unittest
import threading
import time
from unittest.mock import patch

import requests
from werkzeug.security import generate_password_hash

from app import app
import registry
import ssk_check
import ssk_source

KEYS = {"SSK_API_KEY_ALL": "ssk_secret_main"}


# Onset stands in for a store that is not enabled for the main key.
ONSET_OFF = patch.dict(registry._BY_ID, {"onset": registry.Client("onset", "Onset", "ON", shared_ssk=False)})


def level(sku, title, available, committed=0, variant_id=None, aliases=(), **extra):
    return {"id": f"lvl-{sku}-{available}", "availableQuantity": available, "committedQuantity": committed,
            "incomingQuantity": extra.get("incoming", 0), "reservedQuantity": 0,
            "damagedQuantity": extra.get("damaged", 0), "safetyStockQuantity": 0, "qualityControlQuantity": 0,
            "productVariant": {"id": variant_id or f"pv-{sku}", "sku": sku, "title": title,
                               "skuAliases": list(aliases), "price": 10}}


class FakeResponse:
    def __init__(self, status, body=None, headers=None):
        self.status_code = status
        self.headers = headers or {}
        self._body = body if body is not None else {}

    def json(self):
        return self._body


class FakeSsk:
    """Answers per store slug; records every request so tests can prove only GETs are sent."""

    def __init__(self, by_store):
        self.by_store = by_store
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers})
        answer = self.by_store[headers["X-SSK-Client"]]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            return FakeResponse(answer)
        page = params["page"]
        rows = answer[page - 1] if page <= len(answer) else []
        return FakeResponse(200, {"object": "list", "data": rows})


class SskTestCase(unittest.TestCase):
    def setUp(self):
        ssk_source._cache.clear()
        self.addCleanup(ssk_source._cache.clear)

    def read(self, fake, client_ids, env=None):
        with patch.dict("os.environ", env if env is not None else KEYS, clear=True), \
                patch("ssk_source.requests.get", fake.get), \
                patch("ssk_source.requests.post", side_effect=AssertionError("POST sent")), \
                patch("ssk_source.requests.request", side_effect=AssertionError("non-GET sent")):
            with self.assertLogs("ssk_source", "WARNING") as logs:
                ssk_source.log.warning("test marker")
                result = {r["id"]: r for r in ssk_source.read_stores(client_ids)}
        for text in logs.output + [json.dumps(result)]:
            for key in KEYS.values():
                self.assertNotIn(key, text)
        for call in fake.calls:
            self.assertTrue(call["url"].startswith(ssk_source.PRODUCTION) or call["url"].startswith(ssk_source.TEST))
            self.assertIn(call["url"].split("/api/v1")[1], ssk_source.READ_PATHS)
        return result


class ReadOnlyGuardTests(SskTestCase):
    def test_non_get_and_unlisted_paths_refused_before_sending(self):
        with patch("ssk_source.requests.get") as get:
            for method, path in (("POST", "/orders"), ("DELETE", "/products"), ("GET", "/inventory/move"),
                                 ("GET", "/shipping-quotes"), ("PUT", "/inventory/levels")):
                with self.assertRaises(ssk_source.ReadOnlyViolation):
                    ssk_source._get("k", path, method=method)
            get.assert_not_called()

    def test_base_url_cannot_point_elsewhere(self):
        with patch.dict("os.environ", {"SSK_API_BASE": "https://evil.example.com/api/v1"}):
            self.assertEqual(ssk_source.base_url(), ssk_source.PRODUCTION)
        with patch.dict("os.environ", {"SSK_API_BASE": ssk_source.TEST + "/"}):
            self.assertEqual(ssk_source.base_url(), ssk_source.TEST)


class SourceTests(SskTestCase):
    def test_warm_start_is_opt_in_and_reads_every_store_in_the_background(self):
        import app as app_module
        with patch("ssk_source.queue_snapshot") as snapshot, \
                patch.dict("os.environ", {"SSK_API_ENABLED": "true"}, clear=False):
            app_module.warm_shipsidekick()
            snapshot.assert_not_called()  # off unless SSK_WARM_ON_START=true
            with patch.dict("os.environ", {"SSK_WARM_ON_START": "true"}):
                app_module.warm_shipsidekick()
        snapshot.assert_called_once()
        self.assertEqual(snapshot.call_args[0][0], [client["id"] for client in app_module.CLIENTS])

    def test_password_hash_with_stray_spaces_or_quotes_still_signs_in(self):
        import app as app_module
        good = generate_password_hash("pw")
        for stored, expected in ((" " + good + "\n", True), ('"' + good + '"', True), ("scrypt", False), ("", False)):
            with patch.dict("os.environ", {"WORKSPACE_PASSWORD_HASH": stored}, clear=True):
                self.assertEqual(app_module.password_ok("pw"), expected, repr(stored[:8]))
                self.assertFalse(app_module.password_ok("wrong"))
        with patch.dict("os.environ", {"WORKSPACE_PASSWORD_HASH": "bad:1$x$y"}, clear=True):
            self.assertFalse(app_module.password_ok("pw"))  # malformed hash: refused, not a crash

    def test_shared_key_covers_every_store_with_its_slug(self):
        with patch.dict("os.environ", {"SSK_API_KEY_ALL": "org-key"}, clear=True):
            for cid, slug in (("muravai", "muravai"), ("fascial-labs", "fascial-labs"),
                              ("nuerosmile", "neurosmile"), ("onset", "onset")):
                key = ssk_source.api_key(cid)
                self.assertEqual(key, "org-key")
                self.assertEqual(ssk_source._headers(key)["X-SSK-Client"], slug)

    def test_per_store_keys_are_never_used(self):
        old = {"SSK_API_KEY_MURAVAI": "own", "SSK_API_KEY_NEUROSMILE": "own"}
        with patch.dict("os.environ", old, clear=True):
            for cid in ("muravai", "nuerosmile"):
                self.assertEqual(ssk_source.api_key(cid), "")
        with patch.dict("os.environ", {**old, "SSK_API_KEY_ALL": "org-key"}, clear=True):
            self.assertEqual(ssk_source.api_key("muravai"), "org-key")
            self.assertEqual(ssk_source._headers(ssk_source.api_key("muravai"))["X-SSK-Client"], "muravai")

    def test_shared_key_reads_each_store_separately(self):
        seen = []

        def get(url, params=None, headers=None, timeout=None):
            seen.append(headers.get("X-SSK-Client"))
            self.assertEqual(headers["Authorization"], "Bearer org-key")
            stock = {"muravai": 5, "onset": 9}[headers["X-SSK-Client"]]
            return FakeResponse(200, {"object": "list", "data": [level("SKU", "Item", stock)], "hasMore": False})

        with patch.dict("os.environ", {"SSK_API_KEY_ALL": "org-key"}, clear=True), \
                patch("ssk_source.requests.get", side_effect=get):
            stores = {s["id"]: s for s in ssk_source.read_stores(["muravai", "onset"])}
        self.assertEqual(sorted(seen), ["muravai", "onset"])
        self.assertEqual(stores["muravai"]["levels"][0]["available"], 5)
        self.assertEqual(stores["onset"]["levels"][0]["available"], 9)
        self.assertNotIn("org-key", json.dumps(stores))

    @ONSET_OFF
    def test_each_store_is_asked_for_by_name_and_fails_alone(self):
        fake = FakeSsk({"muravai": [[level("MV-SH", "Filtered Showerhead", 5)]],
                        "fascial-labs": 401, "puravita": requests.Timeout("slow"),
                        "neurosmile": 503})
        result = self.read(fake, ["muravai", "fascial-labs", "puravita", "nuerosmile", "onset"])
        self.assertEqual(result["muravai"]["levels"][0]["available"], 5)
        self.assertEqual(result["fascial-labs"]["error_code"], "access_denied")
        self.assertEqual(result["puravita"]["error_code"], "unavailable")
        self.assertEqual(result["nuerosmile"]["error_code"], "unavailable")
        self.assertEqual(result["onset"]["error_code"], "not_configured")
        # Every request used the main key and named its store; onset (not enabled for it) was never contacted.
        self.assertEqual({c["headers"]["Authorization"] for c in fake.calls}, {"Bearer ssk_secret_main"})
        self.assertEqual({c["headers"]["X-SSK-Client"] for c in fake.calls},
                         {"muravai", "fascial-labs", "puravita", "neurosmile"})

    def test_bundle_flag_is_read_from_the_api(self):
        row = level("SET", "Premium Shower Hose", 5)
        row["productVariant"]["product"] = {"name": "Premium Shower Hose", "isBundle": True}
        result = self.read(FakeSsk({"muravai": [[row, level("H", "Shower Hose", 3)]]}), ["muravai"])
        flags = {v["sku"]: v["bundle"] for v in result["muravai"]["levels"]}
        self.assertEqual(flags, {"SET": True, "H": False})

    def test_warehouses_summed_per_variant_and_shared_skus_kept_apart(self):
        rows = [level("A1", "Thing", 3, 1, variant_id="v1"), level("A1", "Thing", 4, 0, variant_id="v1"),
                level("A1", "Other thing", 2, 0, variant_id="v2")]
        result = self.read(FakeSsk({"muravai": [rows]}), ["muravai"])
        levels = sorted(result["muravai"]["levels"], key=lambda v: v["title"])
        self.assertEqual([(v["title"], v["available"], v["committed"], v["locations"]) for v in levels],
                         [("Other thing", 2, 0, 1), ("Thing", 7, 1, 2)])

    def test_pagination_and_truncation(self):
        pages = [[level(f"S{p}-{i}", "x", 1) for i in range(ssk_source.PAGE_SIZE)] for p in range(3)]
        with patch("ssk_source.MAX_PAGES", 2):
            result = self.read(FakeSsk({"muravai": pages}), ["muravai"])
        self.assertEqual(len(result["muravai"]["levels"]), 2 * ssk_source.PAGE_SIZE)
        self.assertTrue(result["muravai"]["truncated"])

    def test_has_more_decides_truncation(self):
        full = [[level(f"S{p}-{i}", "x", 1) for i in range(ssk_source.PAGE_SIZE)] for p in range(2)]

        class Paged(FakeSsk):
            def __init__(self, pages, last_has_more):
                super().__init__({"muravai": pages})
                self.last_has_more = last_has_more

            def get(self, url, params=None, headers=None, timeout=None):
                response = super().get(url, params, headers, timeout)
                response._body["hasMore"] = params["page"] < 2 or self.last_has_more
                return response

        with patch("ssk_source.MAX_PAGES", 2):
            exact = self.read(Paged(full, False), ["muravai"])["muravai"]
            ssk_source._cache.clear()
            more = self.read(Paged(full, True), ["muravai"])["muravai"]
        self.assertEqual(len(exact["levels"]), 2 * ssk_source.PAGE_SIZE)
        self.assertFalse(exact["truncated"])
        self.assertTrue(more["truncated"])

    def test_unexpected_body_is_read_failed_and_not_cached(self):
        answers = {"muravai": 500}
        fake = FakeSsk(answers)
        self.assertEqual(self.read(fake, ["muravai"])["muravai"]["error_code"], "unavailable")
        answers["muravai"] = [[level("MV-SH", "Filtered Showerhead", 9)]]
        self.assertEqual(self.read(fake, ["muravai"])["muravai"]["levels"][0]["available"], 9)


def sheet(*rows, as_of="05 Oct 2026"):
    return {"id": "x", "as_of": as_of, "rows": [{"product": p, "remaining": r} for p, r in rows]}


def levels(*items):
    out = []
    for sku, title, available, committed in items:
        out.append({"sku": sku, "title": title, "product": "", "aliases": [], "available": available,
                    "committed": committed, "incoming": 0, "reserved": 0, "damaged": 0,
                    "quality_control": 0, "safety_stock": 0, "locations": 1})
    return out


class CompareTests(unittest.TestCase):
    def by_sku(self, result):
        return {r["sku"]: r for r in result["skus"]}

    def test_alias_client_matches_by_code_and_reports_both_differences(self):
        result = ssk_check.compare("fascial-labs", levels(("FASCSUPP-1", "Support", 100, 10)),
                                   sheet(("TrueForm Fascial Release Support", "110")))
        row = self.by_sku(result)["FAS001"]
        self.assertEqual((row["sheet_remaining"], row["vs_available"], row["vs_available_committed"]), (110, -10, 0))
        # Only one of the two undecided bases agrees, so it is not reconciled.
        self.assertEqual(row["status"], "REVIEW")
        self.assertIn("Matches on one basis only (available vs on hand is undecided)", row["notes"])
        both = ssk_check.compare("fascial-labs", levels(("FASCSUPP-1", "Support", 110, 0)),
                                 sheet(("TrueForm Fascial Release Support", "110")))
        self.assertEqual(self.by_sku(both)["FAS001"]["status"], "MATCH")

    def test_different_and_unmatched(self):
        result = ssk_check.compare("puravita", levels(("CAP-MAGNESIUM-360", "Magnesium", 50, 0),
                                                       ("GIFT", "Gift card", 0, 0)),
                                   sheet(("Magnesium Performance Capsules", "1,000"), ("Mystery row", "3")))
        row = self.by_sku(result)["PVT001"]
        self.assertEqual((row["vs_available"], row["status"]), (-950, "DIFFERENT"))
        self.assertEqual([v["sku"] for v in result["unmatched_ssk"]], ["GIFT"])
        self.assertEqual(result["unmatched_sheet"], ["Mystery row"])

    def test_muravai_name_matching_and_kit_component(self):
        result = ssk_check.compare("muravai", levels(("MV-F3", "Replacement Filters 3-Pack", 8491, 0),
                                                      ("MV-TEF", "Teflon Tape", 40, 0)),
                                   sheet(("Replacement Filters, 3-Pack", "8,491")))
        rows = self.by_sku(result)
        self.assertEqual(rows["MUR001"]["status"], "MATCH")
        self.assertEqual([c["sku"] for c in result["components"]], ["MV-TEF"])
        self.assertIn("Not found in ShipSidekick", rows["MUR002"]["notes"])
        self.assertIn("No Sheet row matches this SKU", rows["MUR002"]["notes"])

    def test_muravai_real_catalog_kits_are_never_counted_as_single_items(self):
        # ShipSidekick Muravai inventory as seen on 2026-10-06 (Doral warehouse).
        result = ssk_check.compare("muravai", levels(
            ("3 filters", "Replacement Filters (3 Pack)", 7843, 300),
            ("showerhead", "THE FILTERED SHOWERHEAD\u2122", 3543, 121),
            ("shower connector", "Shower connector", 1003, 78),
            ("shower hose", "Shower Hose", 993, 77),
            ("Teflon Tape-360-USA", "1x Teflon Tape", 975, 77),
            ("1x hose and connector", "SHOWER ENHANCEMENT KIT", 2586, 0),
            ("hose and connector set", "Shower Hose & Connector Set", 976, 0),
            ("showerhead + hose and connector", "Complete Shower Set", 976, 0)),
            sheet(("Replacement Filters, 3-Pack", "384"), ("Filtered Showerhead", "1,745"),
                  ("Connector Kit Box", "1,291"), ("Shower Hose*", "0"), ("Bracket / Connector*", "561")))
        rows = self.by_sku(result)
        self.assertEqual(rows["MUR001"]["ssk_skus"], ["3 filters"])
        self.assertEqual(rows["MUR002"]["ssk_skus"], ["showerhead"])
        self.assertEqual(rows["MUR001"]["vs_available_committed"], 8143 - 384)
        not_compared = {c["sku"] for c in result["components"]} | {v["sku"] for v in result["unmatched_ssk"]}
        self.assertEqual(not_compared, {"Teflon Tape-360-USA", "1x hose and connector",
                                        "hose and connector set", "showerhead + hose and connector"})
        # Kit parts split per RULES.md: kits = tape, standalone hose/connector = parts − tape.
        self.assertEqual(rows["MUR003"]["ssk_skus"], ["Teflon Tape-360-USA"])
        self.assertEqual(rows["MUR003"]["ssk"]["available"], 975)
        self.assertEqual(rows["MUR004"]["ssk_skus"], ["shower hose", "Teflon Tape-360-USA"])
        self.assertEqual((rows["MUR004"]["ssk"]["available"], rows["MUR004"]["ssk"]["committed"]), (18, 0))
        self.assertEqual(rows["MUR005"]["ssk"]["available"], 1003 - 975)
        self.assertIn("RULES.md", rows["MUR004"]["basis"])
        self.assertEqual(rows["MUR003"]["sheet_remaining"], 1291)
        self.assertEqual(rows["MUR003"]["vs_available_committed"], 975 + 77 - 1291)
        self.assertEqual((rows["MUR004"]["sheet_remaining"], rows["MUR005"]["sheet_remaining"]), (0, 561))
        self.assertEqual(result["unmatched_sheet"], [])

    def test_bundle_flag_wins_over_name(self):
        items = levels(("PSH", "Premium Shower Hose", 50, 0), ("H", "Shower Hose", 20, 0))
        items[0]["bundle"] = True
        result = ssk_check.compare("muravai", items, sheet(("Shower Hose", "20")))
        self.assertEqual(self.by_sku(result)["MUR004"]["ssk_skus"], ["H"])
        self.assertIn("isBundle", {c["sku"]: c["note"] for c in result["components"]}["PSH"])

    def test_filter_packs_other_than_three_are_not_mur001(self):
        result = ssk_check.compare("muravai", levels(("F6", "Replacement Filters 6 Pack", 10, 0),
                                                      ("F3", "Replacement Filters (3 Pack)", 10, 0)),
                                   sheet(("Replacement Filters, 3-Pack", "10")))
        row = self.by_sku(result)["MUR001"]
        self.assertEqual((row["ssk_skus"], row["status"]), (["F3"], "MATCH"))
        self.assertIn("3-pack", {c["sku"]: c["note"] for c in result["components"]}["F6"])

    def test_kit_split_needs_exactly_one_of_each_part(self):
        result = ssk_check.compare("muravai", levels(("T1", "Teflon Tape", 10, 0), ("T2", "Teflon Tape 2", 5, 0),
                                                      ("H", "Shower Hose", 20, 0), ("C", "Shower Connector", 20, 0)),
                                   sheet(("Shower Hose", "10")))
        rows = self.by_sku(result)
        for sku in ("MUR003", "MUR004", "MUR005"):
            self.assertIsNone(rows[sku]["ssk"])
            self.assertEqual(rows[sku]["status"], "REVIEW")
            self.assertTrue(any("could not be split" in n for n in rows[sku]["notes"]))

    def test_negative_split_is_kept_and_flagged(self):
        result = ssk_check.compare("muravai", levels(("T", "Teflon Tape", 30, 0), ("H", "Shower Hose", 20, 0),
                                                      ("C", "Shower Connector", 40, 0)), sheet(("Shower Hose", "0")))
        row = self.by_sku(result)["MUR004"]
        self.assertEqual(row["ssk"]["available"], -10)
        self.assertEqual(row["status"], "REVIEW")

    def test_negative_incoming_after_split_is_reviewed(self):
        items = levels(("T", "Teflon Tape", 10, 0), ("H", "Shower Hose", 20, 0), ("C", "Shower Connector", 20, 0))
        items[0]["incoming"] = 5
        result = ssk_check.compare("muravai", items, sheet(("Shower Hose", "10")))
        row = self.by_sku(result)["MUR004"]
        self.assertEqual((row["ssk"]["available"], row["ssk"]["incoming"]), (10, -5))
        self.assertEqual(row["status"], "REVIEW")
        self.assertTrue(any("incoming" in n for n in row["notes"]))

    def test_truncated_inventory_is_never_reconciled(self):
        items = levels(("H", "Shower Hose", 20, 0))
        full = ssk_check.compare("muravai", items, sheet(("Shower Hose", "20")))
        self.assertEqual({r["sku"]: r for r in full["skus"]}["MUR004"]["status"], "MATCH")
        cut = ssk_check.compare("muravai", items, sheet(("Shower Hose", "20")), truncated=True)
        for row in cut["skus"]:
            self.assertEqual(row["status"], "REVIEW")
            self.assertIn("ShipSidekick inventory list was cut off; not reconciled", row["notes"])

    def test_sheet_that_may_continue_is_never_reconciled(self):
        partial = dict(sheet(("Shower Hose", "20")), may_continue=True)
        result = ssk_check.compare("muravai", levels(("H", "Shower Hose", 20, 0)), partial)
        row = {r["sku"]: r for r in result["skus"]}["MUR004"]
        self.assertEqual(row["status"], "REVIEW")
        self.assertIn("Sheet may list more products past its last read row; not reconciled", row["notes"])

    def test_negative_unsplit_quantity_is_reviewed(self):
        items = levels(("FASCSUPP-1", "Support", 110, 0))
        items[0]["damaged"] = -3
        result = ssk_check.compare("fascial-labs", items, sheet(("TrueForm Fascial Release Support", "110")))
        row = self.by_sku(result)["FAS001"]
        self.assertEqual(row["status"], "REVIEW")
        self.assertIn("Negative ShipSidekick quantity (damaged)", row["notes"])

    def test_alias_with_pack_size_is_used_after_inconclusive_sku(self):
        items = levels(("FILTERS", "Replacement Filters", 10, 0))
        items[0]["aliases"] = ["3 filters"]
        result = ssk_check.compare("muravai", items, sheet(("Replacement Filters, 3-Pack", "10")))
        self.assertEqual(self.by_sku(result)["MUR001"]["ssk_skus"], ["FILTERS"])
        no_alias = ssk_check.compare("muravai", levels(("FILTERS", "Replacement Filters", 10, 0)), None)
        self.assertIn("3-pack", {c["sku"]: c["note"] for c in no_alias["components"]}["FILTERS"])

    def test_compound_connector_kit_is_not_mur003(self):
        result = ssk_check.compare("muravai", levels(("CK", "Connector Kit Box", 5, 0),
                                                      ("CKS", "Connector Kit + Showerhead", 9, 0)), None)
        self.assertEqual(self.by_sku(result)["MUR003"]["ssk_skus"], ["CK"])
        self.assertIn("CKS", {c["sku"] for c in result["components"]})

    def test_sheet_error_as_of_is_not_reconciled(self):
        for bad in ("#REF!", "not a date"):
            row = next(r for r in ssk_check.compare("muravai", levels(("H-1", "Shower Hose", 20, 0)),
                                                    sheet(("Shower Hose", "20"), as_of=bad))["skus"] if r["sku"] == "MUR004")
            self.assertNotEqual(row["status"], "MATCH")

    def test_punctuated_bundle_names_are_not_mapped(self):
        import muravai_rules
        for name in ("Shower Hose Kit: Chrome", "Bundle: Shower Hose", "Connector Kit Bundle/Set"):
            self.assertIsNone(muravai_rules.shopify_match({"product": name, "variant": "", "sku": ""})["sku"], name)

    def test_sheet_without_as_of_is_not_reconciled(self):
        undated = sheet(("Shower Hose", "20"), as_of="")
        row = self.by_sku(ssk_check.compare("muravai", levels(("H", "Shower Hose", 20, 0)), undated))["MUR004"]
        self.assertEqual(row["status"], "REVIEW")
        self.assertIn("Sheet has no usable as-of date; not reconciled", row["notes"])

    def test_duplicate_skus_listed_once(self):
        items = levels(("A1", "Thing", 1, 0), ("a1", "Other", 1, 0), ("B", "Third", 1, 0))
        self.assertEqual(ssk_check.compare("onset", items, None)["duplicate_skus"], ["A1", "a1"])

    def test_no_tape_means_no_split(self):
        result = ssk_check.compare("muravai", levels(("H", "Shower Hose", 20, 0)), sheet(("Shower Hose", "20")))
        row = self.by_sku(result)["MUR004"]
        self.assertEqual((row["ssk"]["available"], row["basis"], row["status"]), (20, "", "MATCH"))

    def test_fractional_sheet_value_is_not_truncated(self):
        result = ssk_check.compare("fascial-labs", levels(("FASCSUPP-1", "Support", 12, 0)),
                                   sheet(("TrueForm Fascial Release Support", "12.5")))
        row = self.by_sku(result)["FAS001"]
        self.assertIsNone(row["sheet_remaining"])
        self.assertEqual(row["status"], "REVIEW")
        self.assertIn("Sheet value is not a whole number: 12.5", row["notes"])
        whole = ssk_check.compare("fascial-labs", levels(("FASCSUPP-1", "Support", 12, 0)),
                                  sheet(("TrueForm Fascial Release Support", "12.0")))
        self.assertEqual(self.by_sku(whole)["FAS001"]["status"], "MATCH")

    def test_several_ssk_variants_for_one_sku_are_not_added(self):
        result = ssk_check.compare("muravai", levels(("MV-SH1", "Filtered Showerhead", 5, 0),
                                                      ("MV-SH2", "Filtered Showerhead Chrome", 7, 0)),
                                   sheet(("Filtered Showerhead", "12")))
        row = self.by_sku(result)["MUR002"]
        self.assertIsNone(row["ssk"])
        self.assertIsNone(row["vs_available"])
        self.assertEqual(row["status"], "REVIEW")

    def test_sheet_missing_or_non_numeric(self):
        missing = ssk_check.compare("fascial-labs", levels(("FASCSUPP-1", "Support", 1, 0)), None)
        self.assertIn("Sheet not loaded", self.by_sku(missing)["FAS001"]["notes"])
        self.assertTrue(missing["sheet_error"])
        pending = ssk_check.compare("fascial-labs", levels(("FASCSUPP-1", "Support", 1, 0)),
                                    sheet(("TrueForm Fascial Release Support", "PENDING")))
        self.assertEqual(self.by_sku(pending)["FAS001"]["status"], "REVIEW")

    def test_store_without_rules_maps_nothing(self):
        result = ssk_check.compare("onset", levels(("ON-1", "Gel", 3, 0)), None)
        self.assertEqual(result["skus"], [])
        self.assertEqual(len(result["unmatched_ssk"]), 1)

    def test_rules_never_cross_clients(self):
        result = ssk_check.compare("fascial-labs", levels(("CAP-MAGNESIUM-360", "Magnesium", 5, 0)), None)
        self.assertEqual([v["sku"] for v in result["unmatched_ssk"]], ["CAP-MAGNESIUM-360"])


FIELDS = {"available": "availableQuantity", "committed": "committedQuantity", "incoming": "incomingQuantity",
          "reserved": "reservedQuantity", "damaged": "damagedQuantity", "quality_control": "qualityControlQuantity",
          "safety_stock": "safetyStockQuantity"}
COMPARED = [name for name in FIELDS if name != "safety_stock"]
GONE = object()
NOT_NUMBERS = (GONE, None, "12", "", True, False, 3.5, 3.0, [], {})


def given(row, **quantities):
    """A raw ShipSidekick row with some quantities replaced; GONE leaves the field out."""
    row = {**row, **{FIELDS[name]: value for name, value in quantities.items()}}
    return {name: value for name, value in row.items() if value is not GONE}


class UnknownQuantityTests(SskTestCase):
    """#16: a quantity ShipSidekick did not give is unknown. It is never 0 and never a match."""
    CODE, LABEL = "CAP-MAGNESIUM-360", "Magnesium Performance Capsules"

    def levels(self, *rows, client="puravita"):
        ssk_source._cache.clear()
        return self.read(FakeSsk({client: [list(rows)]}), [client])[client]["levels"]

    def row(self, remaining, available=0, **quantities):
        items = self.levels(given(level(self.CODE, "Magnesium", available), **quantities))
        return ssk_check.compare("puravita", items, sheet((self.LABEL, remaining)))["skus"][0]

    def test_each_quantity_is_a_whole_number_or_unknown(self):
        for name in FIELDS:
            for value in NOT_NUMBERS:
                item = self.levels(given(level("A", "Thing", 5), **{name: value}))[0]
                self.assertIsNone(item[name], (name, value))
                self.assertTrue(all(item[other] is not None for other in FIELDS if other != name), (name, value))
            for value in (0, 7, -4):
                item = self.levels(given(level("A", "Thing", 5), **{name: value}))[0]
                self.assertEqual((type(item[name]), item[name]), (int, value))

    def test_one_unknown_warehouse_makes_only_that_total_unknown(self):
        known, unknown = level("A", "Thing", 10, 2), given(level("A", "Thing", 0, 3), available=None)
        for rows in ((known, unknown), (unknown, known), (known, unknown, known)):
            item = self.levels(*rows)[0]
            self.assertEqual((item["available"], item["committed"], item["locations"]),
                             (None, sum(r["committedQuantity"] for r in rows), len(rows)))
        self.assertEqual(self.levels(known, known)[0]["available"], 20)

    def test_a_missing_number_never_matches_a_sheet_zero(self):
        for value in NOT_NUMBERS:
            row = self.row("0", available=value)
            self.assertEqual((row["status"], row["ssk"]["available"], row["vs_available"], row["vs_available_committed"]),
                             ("REVIEW", None, None, None), value)
            self.assertIn("ShipSidekick gave no usable number for: available", row["notes"])
        real = self.row("0")
        self.assertEqual((real["status"], real["ssk"]["available"], real["vs_available"], real["notes"]), ("MATCH", 0, 0, []))

    def test_each_difference_needs_only_its_own_numbers(self):
        row = self.row("8", available=5, committed=None)
        self.assertEqual((row["vs_available"], row["vs_available_committed"], row["status"]), (-3, None, "REVIEW"))
        row = self.row("8", available=None, committed=5)
        self.assertEqual((row["vs_available"], row["vs_available_committed"], row["ssk"]["committed"]), (None, None, 5))

    def test_any_unknown_compared_quantity_prevents_a_match(self):
        self.assertEqual(self.row("6", available=6)["status"], "MATCH")
        for name in COMPARED:
            row = self.row("6", **{"available": 6, name: None})
            self.assertEqual(row["status"], "REVIEW", name)
            self.assertIn("ShipSidekick gave no usable number for: " + name.replace("_", " "), row["notes"])
        self.assertEqual(self.row("6", available=6, safety_stock=None)["status"], "MATCH")  # never compared

    def test_an_unknown_and_a_negative_are_both_named(self):
        notes = self.row("6", available=6, incoming=None, damaged=-1)["notes"]
        self.assertIn("Negative ShipSidekick quantity (damaged)", notes)
        self.assertIn("ShipSidekick gave no usable number for: incoming", notes)

    def kit(self, tape=10, hose=25, connector=30, name="available"):
        items = levels(("T", "Teflon Tape", 1, 1), ("H", "Shower Hose", 2, 2), ("C", "Shower Connector", 3, 3))
        for item, value in zip(items, (tape, hose, connector)):
            item[name] = value
        result = ssk_check.compare("muravai", items, None)
        json.dumps(result, allow_nan=False)
        rows = {r["sku"]: r for r in result["skus"]}
        return [rows[sku] for sku in ("MUR003", "MUR004", "MUR005")]

    def test_an_unknown_kit_part_affects_only_what_is_calculated_from_it(self):
        for name in COMPARED:
            for parts, expected in (({}, [10, 15, 20]), ({"tape": None}, [None, None, None]),
                                    ({"hose": None}, [10, None, 20]), ({"connector": None}, [10, 15, None])):
                rows = self.kit(name=name, **parts)
                self.assertEqual([r["ssk"][name] for r in rows], expected, (name, parts))
                for row, value in zip(rows, expected):
                    note = "ShipSidekick gave no usable number for: " + name.replace("_", " ")
                    self.assertEqual(note in row["notes"], value is None)
                    self.assertTrue(all(v is None or type(v) is int for v in row["ssk"].values()))

    def test_the_client_rules_never_see_a_changed_input(self):
        items = levels(("T", "Teflon Tape", 10, 0), ("H", "Shower Hose", 20, 0), ("C", "Shower Connector", 20, 0))
        items[0]["available"] = None
        before = json.dumps(items)
        ssk_check.compare("muravai", items, None)
        self.assertEqual(json.dumps(items), before)

    def test_unknowns_are_kept_and_replaced_in_the_cache_like_any_value(self):
        clock, seen = [1000.0], []
        with patch("ssk_source.time.monotonic", lambda: clock[0]):
            for value in (9, None, 4):
                fake = FakeSsk({"puravita": [[given(level(self.CODE, "Magnesium", 0), available=value)]]})
                for _ in range(2):                                   # the second read comes from the cache
                    seen.append(self.read(fake, ["puravita"])["puravita"]["levels"][0]["available"])
                self.assertEqual(len(fake.calls), 1)
                clock[0] += ssk_source.CACHE_SECONDS
        self.assertEqual(seen, [9, 9, None, None, 4, 4])

    def test_the_route_returns_null_with_its_reason_and_other_clients_are_unchanged(self):
        raw = {"puravita": [[given(level(self.CODE, "Magnesium", 0), available=None),
                             given(level("GIFT", "Gift card", 0), available=GONE)]],
               "fascial-labs": [[level("FASCSUPP-1", "Support", 110)]]}
        env = {**KEYS, "SSK_API_ENABLED": "true", "WORKSPACE_USER": "owner", "WORKSPACE_PASSWORD": "pw", "SECRET_KEY": "s"}
        auth = {"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()}

        def ask(stores):
            ssk_source._cache.clear()
            with patch.dict("os.environ", env, clear=True), patch("ssk_source.requests.get", FakeSsk(stores).get), \
                    patch("app.CLIENTS", [{"id": c, "name": c} for c in raw]):
                return {c["client_id"]: c for c in app.test_client().get("/api/ssk/inventory", headers=auth).get_json()["clients"]}
        out = ask(raw)
        row = out["puravita"]["skus"][0]
        self.assertEqual((row["ssk"]["available"], row["ssk"]["committed"], row["status"]), (None, 0, "REVIEW"))
        self.assertIn("ShipSidekick gave no usable number for: available", row["notes"])
        self.assertEqual([(v["sku"], v["available"], v["committed"]) for v in out["puravita"]["unmatched_ssk"]], [("GIFT", None, 0)])
        good = ask({**raw, "puravita": [[level(self.CODE, "Magnesium", 5)]]})
        self.assertEqual(out["fascial-labs"]["skus"], good["fascial-labs"]["skus"])


class SskApiTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.auth = {"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()}
        self.env = {"SSK_API_ENABLED": "true", "WORKSPACE_USER": "owner", "SECRET_KEY": "s",
                    "WORKSPACE_PASSWORD_HASH": generate_password_hash("pw", method="pbkdf2:sha256")}

    def test_disabled_does_not_expose_data(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(self.client.get("/api/ssk/inventory").status_code, 503)

    def test_enabled_without_sign_in_settings_fails_closed(self):
        with patch.dict("os.environ", {"SSK_API_ENABLED": "true"}, clear=True):
            self.assertEqual(self.client.get("/").status_code, 503)

    def test_requires_sign_in_and_is_client_scoped(self):
        store = {"id": "muravai", "levels": levels(("MV-SH", "Filtered Showerhead", 5, 0)), "truncated": False,
                 "environment": "production", "fetched_at": "2026-10-06T00:00:00+00:00"}
        with patch.dict("os.environ", self.env, clear=True):
            self.assertEqual(self.client.get("/api/ssk/inventory").status_code, 401)
            self.assertEqual(self.client.get("/api/workspace").status_code, 401)
            with patch("app.ssk_source.read_stores", return_value=[store]) as reader:
                body = self.client.get("/api/ssk/inventory?client_id=muravai", headers=self.auth).get_json()
            reader.assert_called_once_with(["muravai"])
            self.assertEqual(body["writes"], "disabled")
            self.assertEqual([c["client_id"] for c in body["clients"]], ["muravai"])
            self.assertIn("Sheet not loaded", {r["sku"]: r for r in body["clients"][0]["skus"]}["MUR002"]["notes"])
            self.assertEqual(self.client.get("/api/ssk/inventory?client_id=nope", headers=self.auth).status_code, 400)

    def test_sheet_and_ssk_are_read_together(self):
        import threading
        both = threading.Barrier(2, timeout=5)

        def slow_sheets(ids):
            both.wait()   # only returns if ShipSidekick is being read at the same time
            return [{"id": "muravai", "as_of": "05 Oct 2026", "rows": [{"product": "Shower Hose", "remaining": "20"}]}]

        def stores(ids):
            both.wait()
            return [{"id": "muravai", "levels": levels(("H", "Shower Hose", 20, 0)), "truncated": False,
                     "environment": "production", "fetched_at": "x"}]
        env = dict(self.env, INVENTORY_SHEETS_ENABLED="true", INVENTORY_SHEETS_JSON="{}",
                   INVENTORY_SERVICE_ACCOUNT_JSON="{}")
        with patch.dict("os.environ", env, clear=True), patch("app.read_dashboards", slow_sheets), \
                patch("app.ssk_source.read_stores", stores):
            body = self.client.get("/api/ssk/inventory?client_id=muravai", headers=self.auth).get_json()
        self.assertEqual({r["sku"]: r for r in body["clients"][0]["skus"]}["MUR004"]["status"], "MATCH")

    def test_failed_store_returns_error_only(self):
        with patch.dict("os.environ", self.env, clear=True), \
                patch("app.ssk_source.read_stores",
                      return_value=[{"id": "muravai", "error_code": "access_denied", "error": "x"}]):
            body = self.client.get("/api/ssk/inventory?client_id=muravai", headers=self.auth).get_json()
        self.assertEqual(body["clients"], [{"client_id": "muravai", "error_code": "access_denied", "error": "x"}])


if __name__ == "__main__":
    unittest.main()


class ShipmentFieldsTests(unittest.TestCase):
    SHIPMENT = {"id": "8f1d6c9a-0000-4000-8000-000000000001", "trackingCode": "1Z999AA10123456784",
                "trackingStatus": "in_transit", "createdAt": "2026-10-01T15:00:00Z",
                "shipToAddress": {"name": "Jane Doe", "street1": "1 Main St", "city": "Miami", "state": "FL"},
                "carrierAccount": {"carrierCode": "ups", "description": "ShipMode UPS account"},
                "trackingEvents": [{"status": "in_transit", "occurredAt": "2026-10-02T08:00:00Z",
                                    "description": "Arrived at facility in Miami, FL"}],
                "order": {"id": "o1", "orderNumber": "#1001", "customerName": "Jane Doe"}}

    def test_reports_names_and_status_words_but_no_private_values(self):
        key = ssk_source.StoreKey("k")
        key.store = "muravai"
        fake = FakeSsk({"muravai": [[self.SHIPMENT]]})
        with patch("ssk_source.requests.get", fake.get), \
                patch("ssk_source.requests.post", side_effect=AssertionError("POST sent")):
            result = ssk_source.shipment_fields(key)
        self.assertEqual(fake.calls[0]["url"], ssk_source.PRODUCTION + "/shipments")
        self.assertEqual(result["sampled"], 1)
        self.assertEqual(result["fields"]["createdAt"], ["date"])
        self.assertEqual(result["fields"]["trackingEvents[].occurredAt"], ["date"])
        self.assertIn("shipToAddress", result["fields"])
        self.assertNotIn("shipToAddress.city", result["fields"])
        self.assertEqual(result["values"]["trackingStatus"], ["in_transit"])
        self.assertEqual(result["values"]["carrierAccount.carrierCode"], ["ups"])
        text = json.dumps(result)
        for private in ("Jane", "Main St", "Miami", "1Z999", "8f1d6c9a", "#1001", "ShipMode UPS", "Arrived"):
            self.assertNotIn(private, text)

    def test_endpoint_requires_sign_in_one_client_and_hides_key(self):
        client = app.test_client()
        auth = {"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()}
        env = {"SSK_API_ENABLED": "true", "WORKSPACE_USER": "owner", "SECRET_KEY": "s",
               "WORKSPACE_PASSWORD_HASH": generate_password_hash("pw", method="pbkdf2:sha256"), **KEYS}
        fake = FakeSsk({"muravai": [[self.SHIPMENT]]})
        with patch.dict("os.environ", env, clear=True), patch("ssk_source.requests.get", fake.get):
            self.assertEqual(client.get("/api/ssk/shipment-fields?client_id=muravai").status_code, 401)
            self.assertEqual(client.get("/api/ssk/shipment-fields?client_id=all", headers=auth).status_code, 400)
            with self.assertLogs(app.logger, "WARNING") as logs:
                response = client.get("/api/ssk/shipment-fields?client_id=muravai", headers=auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["writes"], "disabled")
        self.assertEqual(len(fake.calls), 1)
        for text in logs.output + [response.get_data(as_text=True)]:
            self.assertNotIn("ssk_secret", text)
            self.assertNotIn("Jane", text)


def shipment(sid, status="in-transit", details=(), label="2026-09-20T10:00:00Z", **extra):
    return {"id": sid, "trackingCode": f"TRK{sid}", "createdAt": label, "updatedAt": "2026-10-06T01:00:00Z",
            "order": {"id": "o" + sid, "name": "#" + sid},
            "returnAddress": {"name": "ShipMode Warehouse", "street1": "9 Dock Rd"},
            "shippingRate": {"shipToAddress": {"name": "Jane Customer", "street1": "1 Main St", "city": "Miami"}},
            "carrierAccount": {"carrierCode": "cirro-ecommerce"},
            "packages": [{"shippingLabel": {"createdAt": label, "pdfUrl": "https://labels.example/x.pdf"},
                          "lineItems": [{"price": 30, "productVariant": {"sku": "MUR002"}}]}],
            "tracker": {"status": status, "carrierCode": "cirro-ecommerce",
                        "trackingUrl": "https://track.example/" + sid,
                        "trackingDetails": [{"status": s, "createdAt": at, "message": m, "source": "carrier",
                                             "trackingLocation": {"city": "Doral"}} for s, at, m in details]},
            "voidStatus": None, **extra}


class ShipmentMappingTests(unittest.TestCase):
    NOW = ssk_source.datetime(2026, 10, 6, 12, tzinfo=ssk_source.timezone.utc)

    def classify(self, raw):
        from tracking import classify
        import ssk_shipments
        return classify(dict(ssk_shipments.to_row(raw, "muravai", self.NOW), id=1), self.NOW)

    def test_stalled_after_physical_scan_uses_scan_time(self):
        row = self.classify(shipment("1", "in-transit", [
            ("pre-transit", "2026-09-20T10:00:00Z", "Shipping label created"),
            ("in-transit", "2026-09-25T10:00:00Z", "Arrived at carrier facility")]))
        self.assertEqual(row["carrier_status"], "in_transit")
        self.assertEqual(row["last_movement_at"], "2026-09-25T10:00:00+00:00")
        self.assertEqual((row["tier"], row["days"]), ("critical", 11))
        self.assertEqual(row["anchor_source"], "Last carrier movement")

    def test_label_only_falls_back_to_label_date(self):
        row = self.classify(shipment("2", "pre-transit", [("pre-transit", "2026-09-30T10:00:00Z", "Label created")],
                                     label="2026-09-30T09:00:00Z"))
        self.assertEqual(row["carrier_status"], "pre_transit")
        self.assertIsNone(row["last_movement_at"])
        self.assertTrue(row["never_scanned"])
        self.assertEqual((row["tier"], row["anchor_source"]), ("watch", "Label created"))

    def test_electronic_in_transit_event_is_not_movement(self):
        row = self.classify(shipment("3", "in-transit", [("in-transit", "2026-10-05T10:00:00Z",
                                                           "Shipment information sent to carrier")]))
        self.assertIsNone(row["last_movement_at"])
        self.assertEqual(row["tier"], "data_gap")

    def test_unknown_status_and_void_labels(self):
        self.assertEqual(self.classify(shipment("4", "weird"))["carrier_status"], "unknown")
        self.assertEqual(self.classify(shipment("5", voidStatus="voided"))["tier"], "cancelled")

    def test_no_addresses_prices_or_label_files_in_row(self):
        import ssk_shipments
        row = ssk_shipments.to_row(shipment("6", "in-transit", [
            ("in-transit", "2026-10-01T10:00:00Z", "Arrived at carrier facility")]), "muravai", self.NOW)
        text = json.dumps(row)
        for private in ("Jane", "Main St", "Dock Rd", "Warehouse", "Doral", "labels.example", "price", "Miami"):
            self.assertNotIn(private, text)
        # An item keeps only its code, name and quantity (#13); this one has no quantity, so it shows none (#127).
        self.assertEqual(row["items"], [{"sku": "MUR002", "name": "", "qty": None}])
        self.assertIn("https://track.example/6", text)


def run_now(target, args):
    target(*args)


class ShipmentReaderTests(unittest.TestCase):
    def setUp(self):
        for store in (ssk_source._shipment_cache, ssk_source._snapshots, ssk_source._refreshing,
                      ssk_source._order_dates):
            store.clear()
            self.addCleanup(store.clear)

    def fake(self, by_status, reject=()):
        calls = []

        def get(url, params=None, headers=None, timeout=None):
            calls.append(params)
            state = params["trackingStatus"]
            if state in reject:
                return FakeResponse(400)
            return FakeResponse(200, {"data": by_status.get(state, []) if params["page"] == 1 else [], "hasMore": False})
        return get, calls

    @ONSET_OFF
    def test_reads_only_open_statuses_get_only(self):
        get, calls = self.fake({"in-transit": [shipment("1", "in-transit")], "pre-transit": [shipment("2", "pre-transit")]},
                               reject=("error",))
        with patch.dict("os.environ", KEYS, clear=True), patch("ssk_source.requests.get", get), \
                patch("ssk_source.requests.post", side_effect=AssertionError("POST sent")):
            result = ssk_source.read_shipment_stores(["muravai", "onset"])
        self.assertEqual(sorted(r["tracking_number"] for r in result[0]["rows"]), ["TRK1", "TRK2"])
        self.assertEqual(result[1]["error_code"], "not_configured")
        self.assertNotIn("delivered", {c["trackingStatus"] for c in calls})
        self.assertEqual(result[0]["skipped_statuses"], ["error"])
        self.assertEqual(result[0]["environment"], "production")
        # ShipSidekick ignores a date filter here, so none is sent; oldest first keeps stalled shipments if cut off.
        self.assertTrue(all(c["sortOrder"] == "asc" and "dateRange[from]" not in c for c in calls))

    def queue(self, shipments, orders):
        """The tracking numbers kept, the number left out, and the order names looked up."""
        looked_up = []

        def get(url, params=None, headers=None, timeout=None):
            if url.endswith("/orders"):
                looked_up.append(params["search"])
                answer = orders.get(params["search"], [])
                return FakeResponse(answer) if isinstance(answer, int) else FakeResponse(200, {"data": answer})
            return FakeResponse(200, {"data": shipments if params["trackingStatus"] == "in-transit" else [], "hasMore": False})
        ssk_source._shipment_cache.clear()
        with patch.dict("os.environ", KEYS, clear=True), patch("ssk_source.requests.get", get):
            store = ssk_source.read_shipments("muravai")
        self.unknown = store["order_date_unknown"]
        return [r["tracking_number"] for r in store["rows"]], store["left_out"], looked_up

    def test_orders_from_before_2026_are_left_out(self):
        kept, left_out, looked_up = self.queue([
            shipment("1", label="2025-12-16T15:00:00Z"),
            shipment("2", label="2026-01-01T04:30:00Z"),   # still Dec 31 in Eastern time
            shipment("3", label="2026-01-03T15:00:00Z"),   # shipped in 2026, ordered in 2025
            shipment("4", label="2026-01-03T15:00:00Z"),   # shipped and ordered in 2026
            shipment("5", label="2026-09-04T15:00:00Z")],  # old, but this year: still flagged
            {"#3": [{"name": "#3", "orderDate": "2025-12-27T15:00:00Z"}],
             "#4": [{"name": "#4", "orderDate": "2026-01-02T15:00:00Z"}]})
        self.assertEqual((kept, left_out), (["TRK4", "TRK5"], 3))
        self.assertEqual(self.unknown, 0)
        self.assertEqual(looked_up, ["#3", "#4"])  # only labels made just after New Year

    def test_an_uncertain_order_date_keeps_the_shipment(self):
        early = [shipment(sid, label="2026-01-03T15:00:00Z") for sid in ("1", "2", "3")]
        old = {"orderDate": "2025-12-27T15:00:00Z"}
        orders = {"#1": 503, "#2": [{"name": "#22", **old}], "#3": [{"name": "#3", **old}, {"name": "#3", **old}]}
        kept, left_out, _ = self.queue(early, orders)  # lookup failed, only a similar name, two matches
        self.assertEqual((kept, left_out), (["TRK1", "TRK2", "TRK3"], 0))
        self.assertEqual(self.unknown, 3)  # kept, and counted for the banner
        kept, left_out, looked_up = self.queue(early, {**orders, "#1": [{"name": "#1", **old}]})
        self.assertEqual((kept, left_out), (["TRK2", "TRK3"], 1))
        self.assertEqual(self.unknown, 2)
        self.assertEqual(looked_up, ["#1"])  # a failed lookup is retried; settled ones are remembered

    def test_the_eastern_cutoff_and_the_end_of_the_order_check(self):
        old = "2025-12-27T15:00:00Z"
        kept, left_out, looked_up = self.queue([
            shipment("1", label="2026-01-01T04:59:59Z"), shipment("2", label="2026-01-01T05:00:00Z"),
            shipment("3", label="2026-03-01T15:00:00Z"), shipment("4", label="2026-03-02T15:00:00Z")],
            {n: [{"name": n, "orderDate": old}] for n in ("#2", "#3", "#4")})
        # A 2025 order shipped after the check window is judged like any other shipment.
        self.assertEqual((kept, left_out, looked_up), (["TRK4"], 3, ["#2", "#3"]))

    def test_a_shipment_without_any_date_stays(self):
        kept, left_out, _ = self.queue([shipment("1", label=None)], {})
        self.assertEqual((kept, left_out), (["TRK1"], 0))

    def test_a_throttled_read_is_retried_once_then_that_store_fails_alone(self):
        calls = []

        def get(url, params=None, headers=None, timeout=None):
            store = headers["X-SSK-Client"]
            calls.append((store, params["trackingStatus"]))
            once = store == "onset" and calls.count((store, params["trackingStatus"])) == 1
            if store == "muravai" or once:
                return FakeResponse(429, headers={"Retry-After": "2"})
            return FakeResponse(200, {"data": [], "hasMore": False})
        with patch.dict("os.environ", KEYS, clear=True), patch("ssk_source.requests.get", get), \
                patch("ssk_source.time.sleep") as sleep:
            muravai, onset, puravita = ssk_source.read_shipment_stores(["muravai", "onset", "puravita"])
        self.assertEqual(muravai["error_code"], "unavailable")
        self.assertEqual((onset["rows"], puravita["rows"]), ([], []))
        self.assertLessEqual(max(calls.count(c) for c in calls), 2)
        self.assertEqual({c.args for c in sleep.call_args_list}, {(2,)})
        self.assertEqual([ssk_source._retry_wait(v) for v in (None, "", "soon", "-3", "0", "3", "600")],
                         [1, 1, 1, 1, 0, 3, ssk_source.RETRY_WAIT_MAX])

    def test_a_full_refresh_never_exceeds_the_request_ceiling(self):
        lock, running, peak = threading.Lock(), 0, 0

        def get(url, params=None, headers=None, timeout=None):
            nonlocal running, peak
            with lock:
                running += 1
                peak = max(peak, running)
            time.sleep(0.01)
            with lock:
                running -= 1
            return FakeResponse(200, {"data": [], "hasMore": False})
        with patch.dict("os.environ", KEYS, clear=True), patch("ssk_source.requests.get", get):
            ssk_source._refresh(registry.ids())
        self.assertEqual(set(ssk_source._snapshots), set(registry.ids()))
        self.assertLessEqual(peak, 6 * ssk_source.STATUS_WORKERS)  # 6 stores at once, 4 reads each

    def test_a_refresh_reuses_unchanged_rows_and_replaces_changed_ones(self):
        same, moved = shipment("1"), shipment("2")
        with patch.dict("os.environ", KEYS, clear=True), patch("ssk_source.SHIPMENT_CACHE_SECONDS", 0):
            with patch("ssk_source.requests.get", self.fake({"in-transit": [same, moved]})[0]):
                first = ssk_source.read_shipments("muravai")["rows"]
            moved = shipment("2", details=[("in-transit", "2026-10-05T10:00:00Z", "Arrived at carrier facility")])
            with patch("ssk_source.requests.get", self.fake({"in-transit": [same, moved]})[0]):
                second = ssk_source.read_shipments("muravai")["rows"]
        self.assertIs(second[0], first[0])
        self.assertIsNone(first[1]["last_movement_at"])
        self.assertEqual(second[1]["last_movement_at"], "2026-10-05T10:00:00+00:00")

    def test_a_cut_off_list_is_marked_and_repeated_rows_count_once(self):
        def get(url, params=None, headers=None, timeout=None):
            if params["trackingStatus"] != "in-transit":
                return FakeResponse(200, {"data": [], "hasMore": False})
            page = params["page"]  # each page repeats the last shipment of the page before
            return FakeResponse(200, {"data": [shipment(str(page)), shipment(str(page + 1))], "hasMore": True})
        with patch.dict("os.environ", KEYS, clear=True), patch("ssk_source.requests.get", get):
            store = ssk_source.read_shipments("muravai")
        self.assertTrue(store["truncated"])
        self.assertEqual(len(store["rows"]), ssk_source.MAX_PAGES + 1)

    def test_ignored_filter_refuses_partial_queue(self):
        get, _ = self.fake({"in-transit": [shipment("1", "delivered")]})
        with patch.dict("os.environ", KEYS, clear=True), patch("ssk_source.requests.get", get):
            result = ssk_source.read_shipment_stores(["muravai"])
        self.assertEqual(result[0]["error_code"], "filter_ignored")

    @ONSET_OFF
    def test_workspace_uses_ssk_when_enabled(self):
        client = app.test_client()
        auth = {"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()}
        env = {"SSK_API_ENABLED": "true", "WORKSPACE_USER": "owner", "SECRET_KEY": "s",
               "WORKSPACE_PASSWORD_HASH": generate_password_hash("pw", method="pbkdf2:sha256"), **KEYS}
        get, _ = self.fake({"in-transit": [shipment("1", "in-transit")]})
        with patch.dict("os.environ", env, clear=True), patch("ssk_source.requests.get", get), \
                patch("ssk_source._spawn", run_now):
            self.assertEqual(client.get("/api/workspace").status_code, 401)
            body = client.get("/api/workspace", headers=auth).get_json()
        self.assertEqual(body["mode"], "ssk")
        sources = {src["client_id"]: src for src in body["sources"]}
        self.assertEqual(sources["onset"]["error_code"], "not_configured")
        self.assertEqual((sources["muravai"]["skipped_statuses"], sources["muravai"]["environment"]), ([], "production"))
        self.assertEqual(body["writes"], "disabled")
        muravai = [r for r in body["shipments"] if r["client_id"] == "muravai"]
        self.assertEqual([r["tracking_number"] for r in muravai], ["TRK1"])
        self.assertNotIn("Jane", json.dumps(body))
        self.assertNotIn("DEMO-", json.dumps(body))


class BackgroundQueueTests(unittest.TestCase):
    """The No Movement page never waits on ShipSidekick (a slow read once killed the web worker)."""

    def setUp(self):
        for store in (ssk_source._shipment_cache, ssk_source._snapshots, ssk_source._refreshing,
                      ssk_source._order_dates):
            store.clear()
            self.addCleanup(store.clear)

    @ONSET_OFF
    def test_first_request_returns_loading_and_starts_one_refresh(self):
        started = []
        with patch.dict("os.environ", KEYS, clear=True), \
                patch("ssk_source._spawn", lambda target, args: started.append(args)):
            first = ssk_source.queue_snapshot(["muravai", "onset"])
            again = ssk_source.queue_snapshot(["muravai", "onset"])
        self.assertEqual(first[0], {"id": "muravai", "loading": True})
        self.assertEqual(first[1]["error_code"], "not_configured")
        self.assertEqual(again[0], {"id": "muravai", "loading": True})
        self.assertEqual(started, [(["muravai"],)])  # a refresh already running is not started twice

    def test_finished_read_is_served_and_refreshed_only_when_stale(self):
        store = {"id": "muravai", "rows": [], "truncated": False, "skipped_statuses": [],
                 "environment": "production", "fetched_at": "x"}
        started = []
        with patch.dict("os.environ", KEYS, clear=True), \
                patch("ssk_source.read_shipment_stores", return_value=[store]), \
                patch("ssk_source._spawn", lambda target, args: (started.append(args), target(*args))):
            self.assertEqual(ssk_source.queue_snapshot(["muravai"]), [store])
            self.assertEqual(ssk_source.queue_snapshot(["muravai"]), [store])
            self.assertEqual(len(started), 1)
            stale = ssk_source.time.monotonic() - ssk_source.REFRESH_SECONDS - 1  # not 0: monotonic can be small
            ssk_source._snapshots["muravai"] = (stale, store)
            ssk_source.queue_snapshot(["muravai"])
        self.assertEqual(len(started), 2)
        self.assertEqual(ssk_source._refreshing, set())

    def test_failed_refresh_clears_the_running_marker(self):
        with patch.dict("os.environ", KEYS, clear=True), \
                patch("ssk_source.read_shipment_stores", side_effect=RuntimeError("boom")), \
                patch("ssk_source._spawn", lambda target, args: self.assertRaises(RuntimeError, target, *args)):
            self.assertEqual(ssk_source.queue_snapshot(["muravai"]), [{"id": "muravai", "loading": True}])
        self.assertEqual(ssk_source._refreshing, set())

    def test_each_store_is_served_as_soon_as_its_own_read_finishes(self):
        fast = {"id": "muravai", "rows": [], "truncated": False, "skipped_statuses": [],
                "environment": "production", "fetched_at": "x"}
        slow_started, release = threading.Event(), threading.Event()

        def read(client_ids):
            if client_ids == ["claritymd"]:
                slow_started.set()
                release.wait(5)
                return [{**fast, "id": "claritymd"}]
            return [fast]

        with patch.dict("os.environ", KEYS, clear=True), \
                patch("ssk_source.read_shipment_stores", side_effect=read):
            worker = threading.Thread(target=ssk_source._refresh, args=(["claritymd", "muravai"],))
            ssk_source._refreshing.update({"claritymd", "muravai"})
            worker.start()
            slow_started.wait(5)
            for _ in range(100):
                if "muravai" in ssk_source._snapshots:
                    break
                time.sleep(0.01)
            with patch("ssk_source._spawn", lambda target, args: None):
                during = ssk_source.queue_snapshot(["claritymd", "muravai"])
            release.set()
            worker.join(5)
        self.assertEqual(during, [{"id": "claritymd", "loading": True}, fast])
        self.assertEqual(ssk_source._refreshing, set())

    def test_health_ping_refreshes_stores_only_when_warming_is_on(self):
        calls = []
        with patch("app.ssk_source.queue_snapshot", side_effect=lambda ids: calls.append(ids) or []):
            with patch.dict("os.environ", {**KEYS, "SSK_API_ENABLED": "true"}, clear=True):
                self.assertEqual(app.test_client().get("/api/health").status_code, 200)
            self.assertEqual(calls, [])
            with patch.dict("os.environ", {**KEYS, "SSK_API_ENABLED": "true", "SSK_WARM_ON_START": "true"}, clear=True):
                body = app.test_client().get("/api/health").get_json()
        self.assertEqual(len(calls), 1)
        self.assertNotIn("ssk", json.dumps(body).lower())  # the public ping reveals nothing about stores

    def test_workspace_as_of_is_the_oldest_store_read(self):
        auth = {"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()}
        env = {"SSK_API_ENABLED": "true", "WORKSPACE_USER": "owner", "SECRET_KEY": "s",
               "WORKSPACE_PASSWORD_HASH": generate_password_hash("pw", method="pbkdf2:sha256")}
        base = {"rows": [], "truncated": False, "skipped_statuses": [], "environment": "production"}
        stores = [{**base, "id": "muravai", "fetched_at": "2026-12-21T14:00:00+00:00"},
                  {**base, "id": "puravita", "fetched_at": "2026-12-21T13:50:00+00:00"},
                  {"id": "onset", "loading": True}]
        with patch.dict("os.environ", env, clear=True), patch("app.ssk_source.queue_snapshot", return_value=stores):
            body = app.test_client().get("/api/workspace", headers=auth).get_json()
        self.assertEqual(body["as_of"], "2026-12-21T13:50:00+00:00")

    def test_workspace_reports_loading_stores(self):
        auth = {"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()}
        env = {"SSK_API_ENABLED": "true", "WORKSPACE_USER": "owner", "SECRET_KEY": "s",
               "WORKSPACE_PASSWORD_HASH": generate_password_hash("pw", method="pbkdf2:sha256")}
        with patch.dict("os.environ", env, clear=True), \
                patch("app.ssk_source.queue_snapshot", return_value=[{"id": "muravai", "loading": True}]):
            body = app.test_client().get("/api/workspace", headers=auth).get_json()
        self.assertTrue(body["loading"])
        self.assertEqual(body["sources"], [{"client_id": "muravai", "loading": True}])
        self.assertEqual(body["shipments"], [])


class ResponseSizeTests(unittest.TestCase):
    def test_large_json_is_gzipped_only_when_accepted(self):
        import gzip as gz
        client = app.test_client()
        auth = {"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()}
        env = {"SSK_API_ENABLED": "true", "WORKSPACE_USER": "owner", "SECRET_KEY": "s",
               "WORKSPACE_PASSWORD_HASH": generate_password_hash("pw", method="pbkdf2:sha256")}
        rows = [dict(ssk_shipments_row(i)) for i in range(300)]
        store = {"id": "muravai", "rows": rows, "truncated": False, "skipped_statuses": [],
                 "environment": "production", "fetched_at": "2026-10-06T00:00:00+00:00"}
        with patch.dict("os.environ", env, clear=True), \
                patch("app.ssk_source.queue_snapshot", return_value=[store]):
            zipped = client.get("/api/workspace", headers={**auth, "Accept-Encoding": "gzip"})
            plain = client.get("/api/workspace", headers=auth)
            refused = client.get("/api/workspace", headers={**auth, "Accept-Encoding": "gzip;q=0, identity"})
        self.assertIsNone(refused.headers.get("Content-Encoding"))
        self.assertEqual(zipped.headers.get("Content-Encoding"), "gzip")
        self.assertEqual(json.loads(gz.decompress(zipped.get_data()))["mode"], "ssk")
        self.assertIsNone(plain.headers.get("Content-Encoding"))
        self.assertEqual(plain.get_json()["mode"], "ssk")

    def test_only_recent_scans_are_kept(self):
        import ssk_shipments
        details = [("in-transit", f"2026-09-{d:02d}T10:00:00Z", "Arrived at facility") for d in range(1, 29)]
        row = ssk_shipments.to_row(shipment("9", "in-transit", details), "muravai",
                                   ssk_source.datetime(2026, 10, 6, tzinfo=ssk_source.timezone.utc))
        self.assertEqual(len(row["events"]), ssk_shipments.EVENTS_KEPT)
        self.assertEqual(row["last_movement_at"], "2026-09-28T10:00:00+00:00")  # computed from all scans


def ssk_shipments_row(i):
    import ssk_shipments
    return ssk_shipments.to_row(shipment(str(i), "in-transit", [("in-transit", "2026-10-01T10:00:00Z",
                                                                  "Arrived at carrier facility " * 3)]),
                                "muravai", ssk_source.datetime(2026, 10, 6, tzinfo=ssk_source.timezone.utc))
