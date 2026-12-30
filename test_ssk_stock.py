"""Issue #16, Slice 1: the proven ShipSidekick stock snapshot. Synthetic data only; no network."""
import base64
import json
import logging
import unittest
from unittest.mock import patch

from werkzeug.security import generate_password_hash

import client_rules
import registry
import rule_approvals
import ssk_compare
import ssk_reader
import ssk_source
import ssk_stock as s
import test_ssk_compare as sales
from app import app

CODE, ORG = "CAP-MAGNESIUM-360", "org_secret"
FIELDS = {"on_hand": "onHandQuantity", "available": "availableQuantity", "committed": "committedQuantity",
          "reserved": "reservedQuantity", "damaged": "damagedQuantity", "safety_stock": "safetyStockQuantity",
          "quality_control": "qualityControlQuantity", "incoming": "incomingQuantity"}
AMOUNTS = dict(zip(FIELDS, (70, 50, 11, 5, 3, 2, 1, 400)))
PRIVATE = ("org_", "prod_", "var_", "lvl_", "wh_", "stk_secret_key", "cmp_secret_key", "other-store", "Secret name", "MYSTERY")
ENV = {"SSK_STOCK_ENABLED": "true", "SSK_STOCK_KEY": "stk_secret_key", "SSK_STOCK_SCOPE": "puravita",
       "WORKSPACE_USER": "owner", "WORKSPACE_PASSWORD_HASH": generate_password_hash("pw"), "SECRET_KEY": "k"}
GONE = object()
CLIENTS, PRODUCTS, LEVELS = "/clients", "/products", "/inventory/levels"


def trim(row):
    return {k: v for k, v in row.items() if v is not GONE}


def client(slug="puravita", id=ORG):
    return trim({"id": id, "slug": slug, "name": "Secret name"})


def product(n, bundle=False, variants=None, **change):
    pid = f"prod_{n}"
    return trim({"id": pid, "organizationId": ORG, "organizationSlug": "puravita", "isBundle": bundle, "name": "Secret name",
                 "productVariants": [{"id": f"var_{n}", "productId": pid}] if variants is None else variants, **change})


def level(n, warehouse=1, sku=CODE, variant=None, amounts=None, **change):
    inner = {"id": f"var_{n}", "productId": f"prod_{n}", "sku": sku, "skuAliases": [], "title": "Secret name",
             "product": {"name": "Secret name"}, **(variant or {})}
    row = {"id": f"lvl_{n}_{warehouse}", "organizationId": ORG, "warehouseId": f"wh_{warehouse}", "productVariant": trim(inner),
           "reservedForOrdersQuantity": 987654, **{FIELDS[k]: v for k, v in {**AMOUNTS, **(amounts or {})}.items()}}
    return trim({**row, **change})


class Api:
    """A pretend ShipSidekick with the documented cursor pages. `change` may replace one answer."""

    def __init__(self, levels, products=None, clients=None, size=100, change=None):
        names = dict.fromkeys(r["productVariant"]["id"][4:] for r in levels
                              if isinstance(r, dict) and isinstance(r.get("productVariant"), dict) and isinstance(r["productVariant"].get("id"), str))
        self.rows = {LEVELS: list(levels), PRODUCTS: [product(n) for n in names] if products is None else list(products),
                     CLIENTS: [client("other-store", "org_other"), client()] if clients is None else list(clients)}
        self.size, self.change, self.sent = size, change or (lambda n, path, body: body), []

    def __call__(self, url, params=None, timeout=None, headers=None, **options):
        path = url.split("/api/v1")[1]
        self.sent.append((path, dict(params), dict(headers), options))
        rows, at = self.rows[path], int(params.get("cursor") or 0)
        more = at + self.size < len(rows)
        body = {"object": "list", "data": rows[at:at + self.size], "hasMore": more, "totalCount": len(rows)}
        if more:
            body["nextCursor"] = str(at + self.size)
        body = self.change(len(self.sent), path, body)
        if isinstance(body, Exception):
            raise body
        return body if isinstance(body, sales.Reply) else sales.Reply(body)


def approve(test, client_id="puravita", **change):
    """Approves one client's rules for this test only, the way a real record would."""
    rules = client_rules.package(client_id)
    record = {"approver_role": "test", "date": "2026-12-28", "version": rules.version, "evidence_ref": "test", **change}
    targets = [patch.dict(rule_approvals.APPROVALS, {client_id: record})]
    if rules.status != "APPROVED":
        targets.append(patch.object(rules, "status", "APPROVED"))
    for target in targets:
        target.start()
        test.addCleanup(target.stop)


class Base(unittest.TestCase):
    def setUp(self):
        self.pauses, self.clock = [], [1000.0]
        s.reset()
        self.addCleanup(s.reset)
        for target in (patch.dict("os.environ", ENV, clear=True), patch.object(ssk_reader, "pause", self.pauses.append),
                       patch.object(ssk_reader, "now", lambda: self.clock[0]), patch.object(s, "REVIEWED_CLIENTS", frozenset(client_rules.PACKAGES))):
            target.start()
            self.addCleanup(target.stop)

    def run_one(self, api, client_id="puravita"):
        self.api, job = api, s.prepare(client_id)
        with patch("ssk_source.requests.get", api):
            return s.snapshot(job, s.reader(job))

    def codes(self, out):
        return {r["code"] for r in out["reasons"]}

    def held(self, out, code, status="INCOMPLETE"):
        self.assertEqual((out["status"], self.codes(out)), (status, {code}))
        self.assertNotIn("skus", out)
        self.assertNotIn(": 50", json.dumps(out))

    def row(self, out, sku="PVT001"):
        return next(r for r in out["skus"] if r["sku"] == sku)


class FieldTests(Base):
    def test_every_quantity_is_shown_as_returned(self):
        approve(self)
        out = self.run_one(Api([level(1)]))
        self.assertEqual((out["status"], out["reasons"], self.row(out)["quantities"]), ("READ", [], AMOUNTS))
        self.assertEqual((set(out["fields"].values()), set(out["checks"].values()), out["provisional"]), ({"PASS"}, {"PASS"}, True))
        self.assertNotIn("VERIFIED", json.dumps(out))

    def test_the_dropped_field_and_any_sum_never_appear(self):
        text = json.dumps(self.run_one(Api([level(1)])))
        for absent in ("987654", "reservedForOrders", "reserved_for_orders", ": 61"):   # 61 = available + committed
            self.assertNotIn(absent, text)

    def test_each_unusable_value_is_unknown_for_that_quantity_only(self):
        approve(self)
        for name in FIELDS:
            for value in (GONE, None, 1.5, 3.0, "12", "", True, False, [], {}):
                out = self.run_one(Api([level(1, amounts={name: value})]))
                self.assertEqual(self.row(out)["quantities"], {**AMOUNTS, name: None}, (name, value))
                self.assertEqual((out["status"], self.codes(out), self.row(out)["notes"]), ("REVIEW", {"quantity"}, ["quantity"]))
                self.assertEqual(out["fields"], {f: "FAIL" if f == name else "PASS" for f in FIELDS})

    def test_zero_is_real_and_a_negative_is_kept_for_review(self):
        approve(self)
        for name in FIELDS:
            zero = self.run_one(Api([level(1, amounts={name: 0})]))
            self.assertEqual((zero["status"], self.row(zero)["quantities"][name]), ("READ", 0))
            minus = self.run_one(Api([level(1, amounts={name: -4})]))
            self.assertEqual((minus["status"], self.codes(minus), self.row(minus)["quantities"][name]), ("REVIEW", {"negative"}, -4))

    def test_warehouses_are_added_only_when_every_value_is_known(self):
        approve(self)
        out = self.run_one(Api([level(1), level(1, 2)]))
        self.assertEqual((out["status"], self.row(out)["quantities"]), ("READ", {k: 2 * v for k, v in AMOUNTS.items()}))
        for rows in ([level(1), level(1, 2, amounts={"available": None})], [level(1, amounts={"available": None}), level(1, 2)]):
            out = self.run_one(Api(rows))
            self.assertEqual(self.row(out)["quantities"], {**{k: 2 * v for k, v in AMOUNTS.items()}, "available": None})
            self.assertEqual(out["status"], "REVIEW")
        # A negative in one warehouse is not hidden by the other.
        out = self.run_one(Api([level(1), level(1, 2, amounts={"available": -1})]))
        self.assertEqual((out["status"], self.codes(out)), ("REVIEW", {"negative"}))


class StoreTests(Base):
    def test_requests_name_the_store_except_the_client_list(self):
        self.run_one(Api([level(1)]))
        paths = [p for p, *_ in self.api.sent]
        self.assertEqual(paths, [CLIENTS, PRODUCTS, LEVELS])
        self.assertEqual([h.get("X-SSK-Client") for _, _, h, _ in self.api.sent], [None, "puravita", "puravita"])
        self.assertEqual([{k: v for k, v in p.items() if k != "limit"} for _, p, _, _ in self.api.sent],
                         [{}, {"includeChildOrgs": "false", "includeArchived": "true"}, {"childInventory": "false"}])
        for _, _, headers, options in self.api.sent:
            self.assertEqual((headers["Authorization"], options), ("Bearer stk_secret_key", {"allow_redirects": False}))

    def test_exactly_one_entry_must_name_the_store(self):
        for clients in ([], [client("other-store", "org_other")], [client("PuraVita")], [client(GONE)], [client(None)],
                        [client(), client(id="org_two")]):
            out = self.run_one(Api([level(1)], clients=clients))
            self.held(out, "no_store")
            self.assertEqual((out["checks"]["store"], len(self.api.sent)), ("FAIL", 1))
        for bad in (GONE, None, "", 7):
            self.held(self.run_one(Api([level(1)], clients=[client(id=bad)])), "bad_id")

    def test_every_product_and_level_must_carry_the_organisation(self):
        for size in (100, 1):                                       # on the first page and on a later one
            for change in ({"organizationId": GONE}, {"organizationId": None}, {"organizationId": "org_other"},
                           {"organizationSlug": GONE}, {"organizationSlug": "other-store"}):
                out = self.run_one(Api([level(1)], products=[product(1), product(2, **change)], size=size))
                self.held(out, "wrong_store")
                self.assertEqual((out["checks"]["store"], LEVELS in [p for p, *_ in self.api.sent]), ("FAIL", False))
            for org in (GONE, None, "org_other"):
                out = self.run_one(Api([level(1), level(2, sku="MYSTERY", organizationId=org)], size=size))
                self.held(out, "wrong_store")


class LinkTests(Base):
    def test_missing_or_malformed_ids_stop_the_run(self):
        for bad in (GONE, None, "", 5, "a b", ["x"]):
            for levels, products in (([level(1, id=bad)], None), ([level(1, warehouseId=bad)], None),
                                     ([level(1, variant={"id": bad})], [product(1)]), ([level(1, variant={"productId": bad})], None),
                                     ([level(1)], [product(1, id=bad)]),
                                     ([level(1)], [product(1, variants=[trim({"id": bad, "productId": "prod_1"})])]),
                                     ([level(1)], [product(1, variants=[trim({"id": "var_1", "productId": bad})])])):
                self.held(self.run_one(Api(levels, products)), "bad_id")
        for levels, products in (([level(1, productVariant=None)], [product(1)]), ([level(1)], [product(1, productVariants=GONE)]),
                                 ([level(1)], [product(1, variants=["var_1"])]), (["row"], [product(1)])):
            self.held(self.run_one(Api(levels, products)), "malformed")

    def test_the_same_id_with_other_details_stops_and_an_exact_repeat_counts_once(self):
        for levels, products in (([level(1), level(1, amounts={"available": 1})], None), ([level(1), level(1, amounts={"available": "50"})], None),
                                 ([level(1), level(1, 2, sku="MYSTERY")], None), ([level(1)], [product(1), product(1, bundle=True)])):
            self.held(self.run_one(Api(levels, products)), "id_conflict")
        approve(self)

        def once(n, path, body):
            return {**body, "totalCount": 1} if path != CLIENTS else body
        out = self.run_one(Api([level(1), level(1)], [product(1), product(1)], change=once))
        self.assertEqual((out["status"], self.row(out)["quantities"]), ("READ", AMOUNTS))

    def test_links_that_disagree_stop_the_run(self):
        shared = [{"id": "var_1", "productId": "prod_2"}]
        for levels, products in (([level(1)], [product(1), product(2, variants=shared)]),
                                 ([level(1)], [product(1, variants=[{"id": "var_1", "productId": "prod_9"}])]),
                                 ([level(1, variant={"productId": "prod_2"})], [product(1), product(2)]),
                                 ([level(1), level(1, id="lvl_x")], None)):
            out = self.run_one(Api(levels, products))
            self.held(out, "link")
            self.assertEqual(out["checks"]["links"], "FAIL")

    def test_stock_outside_the_product_list_or_without_a_kit_label_shows_no_numbers(self):
        approve(self)
        cases = [([product(2)], "not_listed"), ([product(1, variants=[])], "not_listed")]
        cases += [([product(1, bundle=value)], "kit_unknown") for value in (GONE, None, "false", 0, 1)]
        for products, code in cases:
            out = self.run_one(Api([level(1)], products))
            self.assertEqual((out["status"], self.codes(out)), ("REVIEW", {code}))
            self.assertEqual((self.row(out)["quantities"], self.row(out)["notes"]), (None, [code]))

    def test_a_kit_is_named_by_its_label_only_and_never_added(self):
        approve(self)
        out = self.run_one(Api([level(1)], [product(1, bundle=True)]))       # ordinary name and SKU
        self.assertEqual((out["status"], self.codes(out), self.row(out)["quantities"]), ("REVIEW", {"kit"}, AMOUNTS))
        both = self.run_one(Api([level(1), level(2)], [product(1), product(2, bundle=True)]))
        self.assertEqual((both["status"], self.row(both)["quantities"]), ("REVIEW", None))
        self.assertIn("several", self.row(both)["notes"])
        plain = self.run_one(Api([level(1, variant={"title": "Bundle kit set"})]))  # a kit-like name is not a label
        self.assertEqual(plain["status"], "READ")


class RuleTests(Base):
    def test_only_a_current_approval_can_give_read(self):
        rules = client_rules.package("puravita")
        out = self.run_one(Api([level(1)]))
        self.assertEqual((out["status"], self.codes(out), out["rules_status"]), ("REVIEW", {"not_approved"}, "PROPOSED"))
        self.assertEqual(self.row(out)["quantities"], AMOUNTS)
        with patch.object(rules, "status", "APPROVED"):
            old = {"approver_role": "t", "date": "2026-12-28", "version": "older", "evidence_ref": "t"}
            for records in ({}, {"puravita": old}, {"muravai": {**old, "version": rules.version}}, {"puravita": {**old, "version": rules.version, "date": ""}}):
                with patch.dict(rule_approvals.APPROVALS, records, clear=True):
                    out = self.run_one(Api([level(1)]))
                    self.assertEqual((out["status"], self.codes(out)), ("REVIEW", {"not_approved"}))
        approve(self)
        self.assertEqual(self.run_one(Api([level(1)]))["status"], "READ")

    def test_today_no_client_can_reach_read(self):
        for rules in client_rules.PACKAGES.values():
            self.assertNotEqual(client_rules.approval_status(rules), "APPROVED")

    def test_unmatched_ambiguous_and_absent_items_are_review(self):
        approve(self)
        out = self.run_one(Api([level(1), level(2, sku="MYSTERY"), level(3, sku=None)]))
        self.assertEqual((out["status"], out["reasons"][0]["code"], out["reasons"][0]["count"]), ("REVIEW", "unmatched", 2))
        self.assertEqual(self.row(out)["quantities"], AMOUNTS)
        out = self.run_one(Api([level(2, sku="MYSTERY")]))
        self.assertEqual((self.row(out)["quantities"], self.row(out)["notes"]), (None, ["absent"]))
        alias = self.run_one(Api([level(1, sku="x", variant={"skuAliases": [CODE]})]))
        self.assertEqual(alias["status"], "READ")

    def test_one_item_whose_codes_mean_two_skus_belongs_to_neither(self):
        approve(self, "nuerosmile")
        with patch.dict("os.environ", {"SSK_STOCK_SCOPE": "nuerosmile"}):
            fix = {"organizationSlug": "neurosmile"}
            rows = [level(1, sku="NEURO-120", variant={"skuAliases": ["MAG-SPRAY-360"]})]
            out = self.run_one(Api(rows, [product(1, **fix)], [client("neurosmile")]), "nuerosmile")
            self.assertEqual({r["sku"]: (r["quantities"], r["notes"]) for r in out["skus"]},
                             {"NEU001": (None, ["ambiguous"]), "NEU002": (None, ["ambiguous"])})

    KIT_SKUS = ("MUR003", "MUR004", "MUR005")

    def muravai(self, items, products=None):
        """One run for Muravai's real rules. `items` is [(name, changes to the item)]; the approval is invented."""
        approve(self, "muravai")
        rows = [level(n, sku=f"c{n}", variant={"title": name, "product": {"name": name}, **change}) for n, (name, change) in enumerate(items, 1)]
        products = [product(n, organizationSlug="muravai", **(products or {}).get(n, {})) for n in range(1, len(items) + 1) if (products or {}).get(n, {}) != GONE]
        with patch.dict("os.environ", {"SSK_STOCK_SCOPE": "muravai"}):
            return self.run_one(Api(rows, products, [client("muravai")]), "muravai")

    TAPE, HOSE, BRACKET, HEAD = (("Teflon Tape", {}), ("Shower Hose", {}), ("Shower Connector", {}), ("Filtered Showerhead", {}))
    FILTERS = ("Replacement Filters, 3-Pack", {})

    def test_kit_dependent_skus_are_held_whatever_is_known_about_the_tape(self):
        loose = [self.HEAD, self.FILTERS, self.HOSE, self.BRACKET]
        cases = {"tape present": (loose + [self.TAPE], {}), "no tape row": (loose, {}), "tape with a broken code": (loose + [("Teflon Tape", {"sku": 5})], {}),
                 "tape with broken aliases": (loose + [("Teflon Tape", {"skuAliases": "x"})], {}), "tape with a broken name": (loose + [("Teflon Tape", {"title": 5, "product": None})], {}),
                 "tape under another name": (loose + [("Thread seal", {})], {}), "tape not in the product list": (loose + [self.TAPE], {5: GONE}),
                 "tape without a kit label": (loose + [self.TAPE], {5: {"isBundle": None}}), "hose not in the product list": (loose, {3: GONE}),
                 "two tapes": (loose + [self.TAPE, self.TAPE], {}), "explicit kit and loose parts": (loose + [("Connector Kit", {})], {}),
                 "explicit kit marked as a kit": (loose + [("Connector Kit", {})], {5: {"isBundle": True}}), "explicit kit only": ([self.HEAD, self.FILTERS, ("Connector Kit", {})], {})}
        for name, (items, products) in cases.items():
            with self.subTest(name):
                out = self.muravai(items, products)
                self.assertEqual(out["status"], "REVIEW")
                for sku in self.KIT_SKUS:
                    self.assertEqual((self.row(out, sku)["quantities"], self.row(out, sku)["notes"]), (None, ["kit_part"]))
                for sku in ("MUR001", "MUR002"):                       # these do not depend on the tape
                    self.assertEqual((self.row(out, sku)["quantities"], self.row(out, sku)["notes"]), (AMOUNTS, []))

    def fascial(self, *items):
        approve(self, "fascial-labs")
        rows = [level(n, sku=sku, variant={"skuAliases": aliases}) for n, (sku, aliases) in enumerate(items, 1)]
        with patch.dict("os.environ", {"SSK_STOCK_SCOPE": "fascial-labs"}):
            slug = ssk_source.store_slug("fascial-labs")
            return self.run_one(Api(rows, [product(n, organizationSlug=slug) for n in range(1, len(items) + 1)], [client(slug)]), "fascial-labs")

    def test_a_code_with_an_open_question_is_never_settled_by_another_code(self):
        self.assertEqual(self.fascial(("FASCSUPP-1", []))["status"], "READ")
        for item in (("FASCSUPPx2", ["FASCSUPP-1"]), ("FASCSUPP-1", ["FASCSUPPx2"]), ("other", ["FASCSUPP-1", " fascsuppX2 "]), ("FAC3XBDL", ["FASCSUPP-1"])):
            for others in ([], [("FASCSUPP-1", [])]):                  # also when a second item maps cleanly
                out = self.fascial(item, *others)
                self.assertEqual((out["status"], self.codes(out)), ("REVIEW", {"pending"}), item)
                self.assertEqual((self.row(out, "FAS001")["quantities"], self.row(out, "FAS001")["notes"]), (None, ["pending"]))
                self.assertEqual(out["reasons"][0]["count"], 1)
                for private in ("fascsupp", "fac3xbdl", "issue #"):
                    self.assertNotIn(private, json.dumps(out).lower())
        only = self.fascial(("FASCSUPPx2", []), ("FASCSUPP-1", []))      # points to no SKU: the item is held, the run is REVIEW
        self.assertEqual((only["status"], self.codes(only), self.row(only, "FAS001")["quantities"]), ("REVIEW", {"pending"}, AMOUNTS))

    def test_an_unreadable_item_holds_the_sku_it_may_belong_to(self):
        approve(self)
        for broken in ({"skuAliases": [5]}, {"sku": 5, "skuAliases": [CODE]}, {"title": 5}, {"product": "x"}):
            for rows in ([level(1, variant=broken)], [level(1, variant=broken), level(2)]):
                out = self.run_one(Api(rows))
                self.assertEqual((out["status"], self.codes(out)), ("REVIEW", {"unreadable_item"}), broken)
                self.assertEqual((self.row(out)["quantities"], self.row(out)["notes"]), (None, ["unreadable_item"]))
        both = self.fascial(("FASCSUPP-1", ["FASCSUPPx2", 5]), ("FASCSUPP-1", []))
        self.assertEqual((self.codes(both), self.row(both, "FAS001")["quantities"]), ({"pending", "unreadable_item"}, None))


class CompleteTests(Base):
    def many(self, size=1, change=None):
        return Api([level(n, sku="MYSTERY") for n in (1, 2, 3)], clients=[client(), client("b", "org_b"), client("c", "org_c")],
                   size=size, change=change)

    def test_all_pages_of_all_lists_are_read(self):
        self.assertEqual(self.run_one(self.many())["checks"]["complete"], "PASS")
        self.assertEqual([p for p, *_ in self.api.sent], [CLIENTS] * 3 + [PRODUCTS] * 3 + [LEVELS] * 3)
        self.assertEqual(self.pauses, [1.0] * 8)

    def test_each_list_must_prove_it_is_complete(self):
        broken = {"no hasMore": lambda b: {**b, "hasMore": None}, "no total": lambda b: {**b, "totalCount": None},
                  "text total": lambda b: {**b, "totalCount": "3"}, "true total": lambda b: {**b, "totalCount": True},
                  "no cursor": lambda b: {**b, "hasMore": True, "nextCursor": None}, "repeated cursor": lambda b: {**b, "hasMore": True, "nextCursor": "1"},
                  "cursor after the end": lambda b: {**b, "hasMore": False, "nextCursor": "9"}, "cut short": lambda b: {**b, "hasMore": False, "nextCursor": None},
                  "total too high": lambda b: {**b, "totalCount": 4}, "empty page": lambda b: {**b, "data": []}}
        for path in (CLIENTS, PRODUCTS, LEVELS):
            for name, edit in broken.items():
                seen = []

                def change(n, at, body):
                    seen.append(at)
                    return edit(body) if at == path and seen.count(path) == 2 else body
                with self.subTest(path=path, name=name):
                    out = self.run_one(self.many(change=change))
                    self.held(out, "paging")
                    self.assertEqual(out["checks"]["complete"], "FAIL")
            with self.subTest(path=path, name="exactly 1,000"):
                self.held(self.run_one(self.many(change=lambda n, at, b: {**b, "totalCount": 1000} if at == path else b)), "capped")

    def test_an_empty_list_is_unknown_never_zero_stock(self):
        self.held(self.run_one(Api([], [product(1)])), "empty_stock", "UNKNOWN")
        self.held(self.run_one(Api([level(1)], [])), "empty_products", "UNKNOWN")


class LimitTests(Base):
    def test_request_21_is_never_sent(self):
        out = self.run_one(Api([level(n, sku="MYSTERY") for n in range(40)], [product(n) for n in range(40)], size=5))
        self.assertEqual((out["requests"], len(self.api.sent)), (17, 17))     # 1 + 8 + 8 fits
        out = self.run_one(Api([level(n, sku="MYSTERY") for n in range(60)], [product(n) for n in range(60)], size=5))
        self.held(out, "budget")
        self.assertEqual((out["requests"], len(self.api.sent)), (20, 20))

    def test_a_failed_read_stops_at_once(self):
        import requests
        page = sales.Reply(ValueError("<html>"))
        cases = ((sales.Reply({}, 401), "refused"), (sales.Reply({}, 403), "refused"), (sales.Reply({}, 429), "throttled"), (sales.Reply({}, 302), "unreadable"),
                 (sales.Reply({}, 500), "unavailable"), (page, "unreadable"), (requests.Timeout("stk_secret_key"), "unavailable"))
        for at in (1, 2, 3):
            for reply, code in cases:
                out = self.run_one(Api([level(1)], change=lambda n, path, body: reply if n == at else body))
                self.held(out, code)
                self.assertEqual((len(self.api.sent), out["requests"]), (at, at))
                self.assertEqual(set(out["fields"].values()), {"UNKNOWN"})


class WindowTests(Base):
    """`read` covers the requests that were really sent, also when the run stops."""

    def setUp(self):
        super().setUp()
        self.tick = 0

        def stamp():
            self.tick += 1
            return self.tick
        target = patch.object(s, "_stamp", stamp)
        target.start()
        self.addCleanup(target.stop)

    def test_every_run_that_sent_a_request_has_its_window(self):
        def stop(at, reply):
            return lambda n, path, body: reply if n == at else body
        cases = [(Api([level(1)]), 3), (Api([], [product(1)]), 3), (Api([level(1)], []), 2), (Api([level(1)], clients=[]), 1), (Api([level(1), level(1, id="lvl_x")]), 3)]
        cases += [(Api([level(1)], change=stop(at, sales.Reply({}, 429))), at) for at in (1, 2, 3)]
        for api, sent in cases:
            self.tick = 0
            out = self.run_one(api)
            self.assertEqual((out["requests"], out["read"]), (sent, {"from": 1, "to": 2 * sent}))

    def test_a_request_that_was_not_sent_does_not_move_it(self):
        out = self.run_one(Api([level(n, sku="MYSTERY") for n in range(60)], [product(n) for n in range(60)], size=5))
        self.assertEqual((self.codes(out), out["requests"], out["read"]["from"], out["read"]["to"]), ({"budget"}, 20, 1, 40))


class GateTests(Base):
    SHIPPED = frozenset({"muravai"})  # the one client whose live run was reviewed; another needs its own

    def test_the_shipped_gate_is_open_for_the_reviewed_client_only(self):
        with open(s.__file__) as source:
            self.assertIn('\nREVIEWED_CLIENTS = frozenset({"muravai"})\n', source.read())

    def test_every_other_client_still_shows_no_number(self):
        others = [c for c in client_rules.PACKAGES if c not in self.SHIPPED]
        self.assertGreater(len(others), 1)
        for name in others:
            slug = ssk_source.store_slug(name)
            if not (registry.get(name).shared_ssk and slug):
                continue
            with self.subTest(name), patch.object(s, "REVIEWED_CLIENTS", self.SHIPPED), patch.dict("os.environ", {"SSK_STOCK_SCOPE": name}):
                self.held(self.run_one(Api([level(1)], [product(1, organizationSlug=slug)], [client(slug)]), name), "not_reviewed", "UNKNOWN")

    def test_the_reviewed_client_shows_numbers_that_still_need_review(self):
        names = ("Filtered Showerhead", "Replacement Filters, 3-Pack", "Shower Hose")
        rows = [level(n, sku=f"c{n}", variant={"title": name, "product": {"name": name}}) for n, name in enumerate(names, 1)]
        api = Api(rows, [product(n, organizationSlug="muravai") for n in (1, 2, 3)], [client("muravai")])
        with patch.object(s, "REVIEWED_CLIENTS", self.SHIPPED), patch.dict("os.environ", {"SSK_STOCK_SCOPE": "muravai"}):
            out = self.run_one(api, "muravai")
        self.assertEqual((out["status"], out["provisional"], out["rules_status"] == "APPROVED"), ("REVIEW", True, False))
        self.assertIn("not_approved", self.codes(out))
        self.assertNotIn("not_reviewed", self.codes(out))
        self.assertEqual({r["sku"]: r["quantities"] for r in out["skus"]},
                         {**dict.fromkeys(client_rules.package("muravai").skus), "MUR001": AMOUNTS, "MUR002": AMOUNTS})

    def test_the_reviewed_client_shows_no_number_when_a_later_run_is_not_proven(self):
        def run(**kind):
            return self.run_one(Api([level(1)], kind.get("products", [product(1, organizationSlug="muravai")]),
                                    [client("muravai")], change=kind.get("change")), "muravai")
        with patch.object(s, "REVIEWED_CLIENTS", self.SHIPPED), patch.dict("os.environ", {"SSK_STOCK_SCOPE": "muravai"}):
            self.held(run(products=[product(1)]), "wrong_store")
            self.held(run(change=lambda n, path, body: {**body, "totalCount": 9} if path == LEVELS else body), "paging")
            self.held(run(change=lambda n, path, body: sales.Reply({}, 500) if path == LEVELS else body), "unavailable")

    def closed(self, levels, products=None, change=None):
        approve(self)
        with patch.object(s, "REVIEWED_CLIENTS", frozenset()):
            out = self.run_one(Api(levels, products, change=change))
        self.assertNotIn("skus", out)
        for private in (*PRIVATE, CODE, ": 50", ": 70"):
            self.assertNotIn(private, json.dumps(out))
        self.assertNotRegex(json.dumps(out), r"(?i)every check|all checks")
        return out

    def test_a_closed_gate_passes_only_what_is_proven(self):
        every = dict.fromkeys(("store", "complete", "identity", "links", "kit_labels"), "PASS")
        cases = [("all proven", [level(1), level(2, sku="MYSTERY")], None, {}, {}),
                 ("item not listed", [level(1), level(2)], [product(1)], {"links": "FAIL", "kit_labels": "UNKNOWN"}, {"not_listed": 1})]
        cases += [(f"kit label {value!r}", [level(1), level(2)], [product(1), product(2, bundle=value)], {"kit_labels": "FAIL"}, {"kit_unknown": 1})
                  for value in (GONE, None, "false", 0)]
        cases += [("both", [level(1), level(2), level(3)], [product(1), product(2, bundle=None)], {"links": "FAIL", "kit_labels": "FAIL"}, {"not_listed": 1, "kit_unknown": 1})]
        for name, levels, products, checks, reasons in cases:
            with self.subTest(name):
                out = self.closed(levels, products)
                self.assertEqual((out["status"], out["checks"]), ("UNKNOWN", {**every, **checks}))
                self.assertEqual({r["code"]: r["count"] for r in out["reasons"]}, {"not_reviewed": 1, **reasons})
                self.assertEqual(set(out["fields"].values()), {"PASS"})

    def test_a_closed_gate_still_names_a_missing_quantity(self):
        out = self.closed([level(1, amounts={"available": None}), level(2, sku="MYSTERY", amounts={"available": "5", "damaged": 1.5})])
        self.assertEqual({r["code"]: r["count"] for r in out["reasons"]}, {"not_reviewed": 1, "quantity": 2})
        self.assertEqual({k for k, v in out["fields"].items() if v == "FAIL"}, {"available", "damaged"})

    def test_a_closed_gate_and_a_partial_read_prove_nothing(self):
        out = self.closed([level(1)], change=lambda n, path, body: sales.Reply({}, 500) if path == LEVELS else body)
        self.assertEqual((out["status"], self.codes(out), set(out["checks"].values()), set(out["fields"].values())), ("INCOMPLETE", {"unavailable"}, {"UNKNOWN"}, {"UNKNOWN"}))
        self.assertIsNotNone(out["read"])

    def test_an_open_gate_shows_the_same_failed_proof(self):
        approve(self)
        out = self.run_one(Api([level(1), level(2, sku="MYSTERY"), level(3, sku="MYSTERY")], [product(1), product(2, bundle=None)]))
        self.assertEqual((out["checks"]["links"], out["checks"]["kit_labels"], self.codes(out)), ("FAIL", "FAIL", {"unmatched", "not_listed", "kit_unknown"}))

    def test_each_gate_opens_only_its_own_check(self):
        with patch.object(ssk_compare, "API_BEHAVIOUR_REVIEWED", True), patch.object(s, "REVIEWED_CLIENTS", frozenset()):
            self.held(self.run_one(Api([level(1)])), "not_reviewed", "UNKNOWN")
        with patch.object(ssk_compare, "API_BEHAVIOUR_REVIEWED", False), patch.dict("os.environ", sales.ENV):
            job = ssk_compare.prepare("puravita", "2026-10-08", sales.TODAY)
            with patch("ssk_source.requests.get", sales.Store([sales.ship(1)])):
                out = ssk_compare.compare(job, lambda: (([sales.sale(1)], [2]), None), ssk_compare.Reader(job.key))
        self.assertEqual((out["status"], "units" in out), ("UNKNOWN", False))

    def test_each_check_needs_its_own_settings(self):
        with patch.dict("os.environ", {**ENV, "SSK_API_KEY_ALL": "shared"}, clear=True):
            for name in ("SSK_STOCK_ENABLED", "SSK_STOCK_KEY", "SSK_STOCK_SCOPE"):
                other = name.replace("STOCK", "COMPARE")
                with self.subTest(name), patch.dict("os.environ", {name: "", other: ENV[name]}), self.assertRaises(s.Refused):
                    s.prepare("puravita")
        both = {**ENV, **sales.ENV, "SSK_API_KEY_ALL": "shared"}
        with patch.dict("os.environ", both, clear=True):
            self.assertEqual((s.prepare("puravita").key, ssk_compare.prepare("puravita", "2026-10-08", sales.TODAY).key), ("stk_secret_key", "cmp_secret_key"))
            for name in ("SSK_COMPARE_ENABLED", "SSK_COMPARE_KEY", "SSK_COMPARE_SCOPE"):
                with self.subTest(name), patch.dict("os.environ", {name: ""}), self.assertRaises(ssk_compare.Refused):
                    ssk_compare.prepare("puravita", "2026-10-08", sales.TODAY)

    def test_the_shared_reader_holds_no_gate_or_setting(self):
        with open(ssk_reader.__file__) as source:
            text = source.read()
        for word in ("REVIEWED =", "getenv", "environ"):
            self.assertNotIn(word, text)


class RouteTests(Base):
    AUTH, URL = {"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()}, "/api/inventory/ssk-stock"

    def setUp(self):
        super().setUp()
        self.jobs, self.api = [], Api([level(1)])
        for target in (patch.object(ssk_reader, "spawn", self.jobs.append), patch("ssk_source.requests.get", lambda *a, **k: self.api(*a, **k))):
            target.start()
            self.addCleanup(target.stop)
        self.web = app.test_client()
        with self.web.session_transaction() as session:
            session["csrf"] = "token"

    def post(self, client_id="puravita", headers=None):
        return self.web.post(self.URL, json={"client_id": client_id}, headers={**self.AUTH, "X-CSRF-Token": "token"} if headers is None else headers)

    def get(self, client_id="puravita", headers=None):
        return self.web.get(f"{self.URL}?client_id={client_id}", headers=self.AUTH if headers is None else headers)

    def finish(self):
        self.jobs.pop(0)()

    def untouched(self):
        self.assertEqual((self.jobs, self.api.sent), ([], []))

    def test_start_poll_and_result(self):
        self.assertEqual(self.get().json, {"state": "none", "client_id": "puravita"})
        started = self.post()
        self.assertEqual((started.status_code, started.json), (202, {"state": "running", "client_id": "puravita"}))
        self.assertEqual((self.get().json["state"], self.api.sent), ("running", []))
        self.finish()
        done = self.get()
        self.assertEqual((done.json["state"], done.json["result"]["status"], len(self.api.sent)), ("done", "REVIEW", 3))
        self.assertEqual(done.headers["Cache-Control"], "no-store")

    def test_sign_in_and_page_token_are_always_needed(self):
        for change in ({}, {"SSK_STOCK_ENABLED": "false"}):
            with patch.dict("os.environ", change):
                self.assertEqual((self.get(headers={}).status_code, self.post(headers={"X-CSRF-Token": "token"}).status_code), (401, 401))
        self.assertEqual(self.post(headers=self.AUTH).status_code, 403)
        with patch.dict("os.environ", {"WORKSPACE_USER": ""}):
            self.assertEqual((self.get().status_code, self.post().status_code), (503, 503))
        self.untouched()

    def test_off_or_incomplete_settings_read_nothing(self):
        for name, value, code in (("SSK_STOCK_ENABLED", "", "off"), ("SSK_STOCK_ENABLED", "false", "off"), ("SSK_STOCK_KEY", " ", "no_key"),
                                  ("SSK_STOCK_SCOPE", "", "not_allowed"), ("SSK_STOCK_SCOPE", "all", "not_allowed"), ("SSK_STOCK_SCOPE", "muravai", "not_allowed"),
                                  ("SSK_STOCK_SCOPE", "puravita muravai", "not_allowed"), ("SSK_API_BASE", ssk_source.TEST, "test_store")):
            with self.subTest(name=name, value=value), patch.dict("os.environ", {name: value}):
                for answer in (self.post(), self.get()):
                    self.assertEqual((answer.status_code >= 400, answer.json["code"]), (True, code))
        for client_id in ("all", "", "nope", "PURAVITA", None, ["puravita"], {"a": 1}):
            self.assertEqual((self.post(client_id).status_code, self.post(client_id).json["code"]), (400, "client"))
        for body in ([], "x", None):
            self.assertEqual(self.web.post(self.URL, json=body, headers={**self.AUTH, "X-CSRF-Token": "token"}).status_code, 400)
        with patch.dict(registry._BY_ID, {"puravita": registry.Client("puravita", "PuraVita", "PV", shared_ssk=False)}):
            self.assertEqual(self.post().json["code"], "no_store")
        with patch.dict("os.environ", {"SSK_STOCK_SCOPE": "vitalia"}):
            self.assertEqual(self.post("vitalia").json["code"], "no_rules")
        self.untouched()

    def test_the_two_checks_share_one_turn_and_ten_minutes(self):
        with patch.dict("os.environ", sales.ENV), patch("app.warehouse_today", lambda: sales.TODAY), patch("app.daily_sales_rows", lambda c: (([], []), None)):
            compare = {"json": {"client_id": "puravita", "date": "2026-10-08"}, "headers": {**self.AUTH, "X-CSRF-Token": "token"}}

            def other():
                return self.web.post("/api/inventory/sales-parity", **compare)
            for first, second in ((self.post, other), (other, self.post)):
                self.assertEqual(first().status_code, 202)
                self.clock[0] += 5000                                    # still running
                busy = second()
                self.assertEqual((busy.status_code, busy.json["code"]), (409, "busy"))
                self.assertNotIn("puravita", busy.json["error"].lower())
                self.finish()
                started = self.clock[0] - 5000
                self.clock[0] = started + ssk_reader.COOLDOWN - 1
                self.assertEqual((second().status_code, second().json["code"]), (429, "wait"))
                self.clock[0] += 1
            self.assertEqual(self.jobs, [])

    def test_neither_check_shows_the_others_result(self):
        with patch.dict("os.environ", sales.ENV), patch("app.warehouse_today", lambda: sales.TODAY):
            self.post()
            self.finish()
            parity = self.web.get("/api/inventory/sales-parity?client_id=puravita&date=2026-10-08", headers=self.AUTH).json
            self.assertEqual((parity["state"], self.get().json["state"]), ("none", "done"))

    def test_a_result_belongs_to_one_client_key_and_rule_version_and_expires(self):
        self.post()
        self.finish()
        rules = client_rules.package("puravita")
        with patch.dict("os.environ", {"SSK_STOCK_KEY": "another"}):
            self.assertEqual(self.get().json["state"], "none")
        with patch.dict("os.environ", {"SSK_STOCK_SCOPE": "muravai"}):
            self.assertEqual((self.get("muravai").json["state"], self.get().json["code"]), ("none", "not_allowed"))
        with patch.object(client_rules.AliasRules, "version", "changed"):
            self.assertEqual(self.get().json["state"], "none")
        with patch.object(rules, "status", "APPROVED"):                    # the same version, another approval status
            self.assertEqual(self.get().json["state"], "none")
        self.assertEqual(self.get().json["state"], "done")
        self.clock[0] += ssk_reader.RESULT_SECONDS
        self.assertEqual(self.get().json["state"], "none")

    def test_a_finished_result_says_how_long_it_may_still_be_shown(self):
        begun = self.clock[0]
        self.assertNotIn("expires_in", self.get().json)
        self.assertNotIn("expires_in", self.post().json)
        self.assertNotIn("expires_in", self.get().json)
        self.finish()
        for passed, left in ((0, 1800), (0.5, 1799), (900, 900), (1798.2, 1), (1799, 1)):
            self.clock[0] = begun + passed
            self.assertEqual((self.get().json["state"], self.get().json["expires_in"]), ("done", left), passed)
        self.assertIs(type(self.get().json["expires_in"]), int)
        with patch.dict("os.environ", {"SSK_STOCK_KEY": "another"}):
            self.assertEqual(self.get().json, {"state": "none", "client_id": "puravita"})
        self.clock[0] = begun + 1799.01                                    # less than one whole second left
        self.assertEqual(self.get().json, {"state": "none", "client_id": "puravita"})

    def test_a_run_that_ends_while_it_is_being_shown_stays_running_in_that_answer(self):
        self.post()
        real = ssk_reader.Runs.kept

        def then_finish(runs):
            seen = real(runs)
            self.finish()
            return seen
        with patch.object(ssk_reader.Runs, "kept", then_finish):
            self.assertEqual(self.get().json, {"state": "running", "client_id": "puravita"})
        self.assertEqual((self.get().json["state"], self.get().json["expires_in"]), ("done", 1800))

    def test_a_start_that_ends_at_once_also_says_how_long(self):
        with patch.object(ssk_reader, "spawn", lambda work: work()):
            started = self.post()
        self.assertEqual((started.status_code, started.json["state"], started.json["expires_in"]), (202, "done", 1800))

    def test_a_new_run_clears_the_old_result_and_a_failure_is_shown(self):
        self.post()
        self.finish()
        self.clock[0] += ssk_reader.COOLDOWN
        self.post()
        self.assertEqual(self.get().json, {"state": "running", "client_id": "puravita"})
        self.api = Api([level(1)], change=lambda *a: sales.Reply({}, 429))
        self.finish()
        ordinary = self.get().json["result"]
        self.assertEqual(ordinary["status"], "INCOMPLETE")
        self.clock[0] += ssk_reader.COOLDOWN
        self.api = Api([level(1)])
        self.post()
        with patch.object(s, "_link", side_effect=RuntimeError("Secret name")), self.assertLogs(level="WARNING") as logs:
            self.finish()
        broke = self.get().json["result"]
        self.assertEqual((broke["status"], broke["reasons"][0]["code"], set(broke)), ("INCOMPLETE", "failed", set(ordinary)))
        self.assertEqual(broke["requests"], 3)
        self.assertEqual(set(broke["read"]), {"from", "to"})
        self.assertNotIn("Secret", json.dumps(broke) + str(logs.output))

    def test_a_thread_that_cannot_start_leaves_nothing_running(self):
        with patch.object(ssk_reader, "spawn", side_effect=RuntimeError("no threads")):
            self.assertEqual(self.post().json["code"], "not_started")
        self.assertEqual((self.get().json["state"], self.post().json["code"]), ("none", "wait"))
        self.clock[0] += ssk_reader.COOLDOWN
        self.assertEqual(self.post().status_code, 202)

    def test_nothing_private_leaves_or_stays(self):
        foreign = [product(1), product(2, organizationSlug="other-store")]
        for api in (Api([level(1), level(2, sku="MYSTERY")]), Api([level(1)], foreign), Api([level(1), level(1, id="lvl_x")])):
            s.reset()
            self.api = api
            with self.assertLogs(level="DEBUG") as logs:
                logging.getLogger("test").debug("start")
                self.post()
                self.finish()
                text = self.get().get_data(as_text=True)
            for word in PRIVATE:
                self.assertNotIn(word, text + str(logs.output) + repr(s.runs.kept()), word)
            self.assertNotIn("stk_secret_key", repr(s.prepare("puravita")))

    def test_its_settings_start_nothing_else(self):
        self.assertFalse(ssk_source.enabled())
        self.assertEqual(ssk_source.api_key("puravita"), "")
        self.assertEqual(self.web.get("/api/ssk/inventory", headers=self.AUTH).status_code, 503)
        self.untouched()


if __name__ == "__main__":
    unittest.main()
