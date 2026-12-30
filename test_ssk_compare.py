"""Issue #100, plan 2: one-day ShipSidekick comparison. Synthetic data only; no network."""
import base64
import json
import logging
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from werkzeug.security import generate_password_hash

import client_rules
import ssk_compare as c
import ssk_reader
import ssk_source
from app import app

DAY, TODAY = date(2026, 10, 8), date(2026, 12, 28)
CODE = "CAP-MAGNESIUM-360"
ITEM = f"x Magnesium ({CODE})"
SHEET_ID = "s" * 44
PRIVATE = ("Jane Private", "1 Secret St", "TRK00", "#ORD", "org_secret", "ship_", "order_", "cmp_secret_key", SHEET_ID, "Mystery")
ENV = {"SSK_COMPARE_ENABLED": "true", "SSK_COMPARE_KEY": "cmp_secret_key", "SSK_COMPARE_SCOPE": "puravita 2026-10-08",
       "INVENTORY_SHEETS_ENABLED": "true", "INVENTORY_SHEETS_JSON": json.dumps({"puravita": SHEET_ID, "muravai": "m" * 44}),
       "INVENTORY_SERVICE_ACCOUNT_JSON": '{"type":"service_account"}', "WORKSPACE_USER": "owner",
       "WORKSPACE_PASSWORD_HASH": generate_password_hash("pw"), "SECRET_KEY": "k"}


def stamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def ship(n, qty=1, created="2026-10-08T15:00:00.000Z", sku=CODE, name="Magnesium", **change):
    row = {"id": f"ship_{n}", "createdAt": created, "trackingCode": f"TRK00{n}", "voidStatus": None,
           "order": {"id": f"order_{n}", "name": f"#ORD{n}"}, "returnAddress": {"name": "Jane Private", "street1": "1 Secret St"},
           "packages": [{"lineItems": [{"quantity": qty, "productVariant": {"sku": sku, "product": {"name": name}}}]}]}
    return {**row, **change}


def order(n, created="2026-10-08T14:00:00.000Z", slug="puravita", org="org_secret"):
    return {"id": f"order_{n}", "createdAt": created, "organizationSlug": slug, "organizationId": org, "name": f"#ORD{n}"}


def sale(n, qty=1, **change):
    row = {"Tracking Code": f"TRK00{n}", "Created Date": "10/8/26", "Organization": "PuraVita", "Order Name": f"#ORD{n}",
           "Tracking Status": "delivered", "Voided": "No", "Mission Num": "M1", "Items": f"{qty}{ITEM}",
           "Origin Address": "Miami, FL, 33166, US"}
    return {**row, **change}


class Reply:
    def __init__(self, body, status=200):
        self.body, self.status_code, self.headers = body, status, {}

    def json(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


class Store:
    """A pretend ShipSidekick that follows the documented `from`/`to` and cursor behaviour."""

    def __init__(self, shipments=(), orders=None, size=100, obey=True, change=None):
        self.shipments = list(shipments)
        self.orders = [order(s["id"][5:]) for s in self.shipments if isinstance(s.get("id"), str)] if orders is None else list(orders)
        self.size, self.obey, self.change, self.sent = size, obey, change or (lambda n, path, body: body), []

    def __call__(self, url, params=None, timeout=None, headers=None, **options):
        path = url.rsplit("/", 1)[1]
        self.sent.append((path, dict(params), dict(headers), options))
        rows = self.shipments if path == "shipments" else self.orders
        if self.obey and "from" in params and "to" in params:
            low, high = stamp(params["from"]), stamp(params["to"])
            rows = [r for r in rows if not isinstance(r, dict) or not _dated(r) or low <= stamp(r["createdAt"]) <= high]
        at = int(params.get("cursor") or 0)
        page, more = rows[at:at + self.size], at + self.size < len(rows)
        body = {"object": "list", "data": page, "hasMore": more, "totalCount": len(rows)}
        if more:
            body["nextCursor"] = str(at + self.size)
        body = self.change(len(self.sent), path, body)
        return body if isinstance(body, Reply) else Reply(body)


def _dated(row):
    try:
        return stamp(row["createdAt"]).tzinfo is not None
    except (KeyError, AttributeError, ValueError, TypeError):
        return False


class Base(unittest.TestCase):
    def setUp(self):
        c.reset()
        for target in (patch.dict("os.environ", ENV, clear=True), patch.object(ssk_reader, "pause", lambda seconds: self.pauses.append(seconds)),
                       patch.object(c, "API_BEHAVIOUR_REVIEWED", True)):
            target.start()
            self.addCleanup(target.stop)
        self.pauses = []
        self.addCleanup(c.reset)

    def run_one(self, store, sheet, client="puravita", day=DAY):
        job = c.prepare(client, day.isoformat(), TODAY)
        self.store = store
        rows = sheet if callable(sheet) else (lambda: ((list(sheet), list(range(2, len(sheet) + 2))), None))
        with patch("ssk_source.requests.get", store):
            return c.compare(job, rows, c.Reader(job.key))

    def reasons(self, out):
        return {r["code"] for r in out["reasons"]}

    def held(self, out, code, status="INCOMPLETE"):
        self.assertEqual((out["status"], self.reasons(out)), (status, {code}))
        self.assertNotIn("units", out)
        self.assertNotIn("rows", out)


class EqualityTests(Base):
    def test_equal_day(self):
        out = self.run_one(Store([ship(1, 2), ship(2)]), [sale(1, 2), sale(2)])
        self.assertEqual(out["status"], "EQUAL_ON_THIS_DAY")
        self.assertEqual(out["units"], [{"sku": "PVT001", "sheet": 3, "shipsidekick": 3, "difference": 0}])
        self.assertEqual(out["rows"], {"sheet": 2, "shipsidekick": 2, "only_in_sheet": 0, "only_in_shipsidekick": 0, "different_items": 0})
        self.assertEqual(set(out["checks"].values()), {"PASS"})

    def test_unapproved_rules_stay_provisional_and_never_verified(self):
        out = self.run_one(Store([ship(1)]), [sale(1)])
        self.assertTrue(out["provisional"])
        self.assertEqual(out["rules_status"], "PROPOSED")
        self.assertEqual(out["rules_version"], client_rules.package("puravita").version)
        self.assertNotIn("VERIFIED", json.dumps(out))

    def test_offsetting_differences_are_not_equal(self):
        out = self.run_one(Store([ship(1, 1), ship(2, 3)]), [sale(1, 3), sale(2, 1)])
        self.assertEqual((out["status"], out["units"][0]["difference"], out["rows"]["different_items"]), ("DIFFERENT", 0, 2))

    def test_same_units_with_different_rows(self):
        out = self.run_one(Store([ship(1, 2)]), [sale(1), sale(2)])
        self.assertEqual((out["status"], out["units"][0]["difference"]), ("DIFFERENT", 0))
        self.assertEqual((out["rows"]["only_in_sheet"], out["rows"]["different_items"]), (1, 1))

    def test_same_rows_with_different_units(self):
        out = self.run_one(Store([ship(1, 5)]), [sale(1, 2)])
        self.assertEqual((out["status"], out["units"][0]["difference"]), ("DIFFERENT", 3))

    def test_a_shipment_only_in_shipsidekick(self):
        out = self.run_one(Store([ship(1), ship(2)]), [sale(1)])
        self.assertEqual((out["status"], out["rows"]["only_in_shipsidekick"]), ("DIFFERENT", 1))

    def test_a_split_order_is_two_rows(self):
        both = [ship(1, 2), ship(2, 1, order={"id": "order_1", "name": "#ORD1"})]
        out = self.run_one(Store(both, [order(1)]), [sale(1, 2), sale(2, 1, **{"Order Name": "#ORD1"})])
        self.assertEqual((out["status"], out["rows"]["sheet"]), ("EQUAL_ON_THIS_DAY", 2))

    def test_no_row_for_the_day_is_no_overlap_and_reads_nothing_from_shipsidekick(self):
        out = self.run_one(Store([ship(1)]), [sale(1, **{"Created Date": "10/7/26"})])
        self.held(out, "no_sheet_rows", "NO_OVERLAP")
        self.assertEqual(self.store.sent, [])

    def test_undated_evidence_is_review_not_a_clean_no_overlap(self):
        for sheet in ([sale(1, **{"Created Date": ""})], [sale(1), sale(2, **{"Created Date": "soon"})]):
            out = self.run_one(Store([ship(1)]), sheet)
            self.held(out, "sheet_undated", "REVIEW")


class ReviewTests(Base):
    def test_sheet_rows_that_cannot_be_compared(self):
        cases = {"typed total": ({"Tracking Code": "", "Order Name": "DAILY TOTAL: 50 orders"}, "sheet_total"),
                 "typed total with tracking": ({"Order Name": "Daily total: 50 orders"}, "sheet_total"),
                 "total in tracking": ({"Tracking Code": "TOTAL1009"}, "sheet_total"),
                 "no tracking": ({"Tracking Code": ""}, "sheet_tracking"),
                 "words as tracking": ({"Tracking Code": "typed by hand"}, "sheet_tracking"),
                 "rounded tracking": ({"Tracking Code": "9.4001E+21"}, "sheet_tracking"),
                 "blank void": ({"Voided": ""}, "sheet_row"), "unclear void": ({"Voided": "maybe"}, "sheet_row"),
                 "unknown item": ({"Items": "1x Mystery (NOPE)"}, "sheet_row"), "no items": ({"Items": ""}, "sheet_row"),
                 "another store": ({"Organization": "Other"}, "sheet_row")}
        for name, (change, code) in cases.items():
            with self.subTest(name):
                out = self.run_one(Store([ship(1), ship(2)]), [sale(1), sale(2, **change)])
                self.assertEqual(out["status"], "REVIEW")
                self.assertIn(code, self.reasons(out))
                self.assertNotIn("units", out)

    def test_duplicate_sheet_tracking_is_review_even_when_identical(self):
        out = self.run_one(Store([ship(1)]), [sale(1), sale(1)])
        self.assertEqual((out["status"], "sheet_duplicate" in self.reasons(out)), ("REVIEW", True))

    def test_one_tracking_code_on_two_days_is_review(self):
        out = self.run_one(Store([ship(1)]), [sale(1), sale(1, **{"Created Date": "10/7/26"})])
        self.assertEqual(out["status"], "REVIEW")

    def test_shipsidekick_rows_that_cannot_be_compared(self):
        line = {"quantity": 1, "productVariant": {"sku": CODE, "product": {"name": "Magnesium"}}}
        cases = {"unknown sku": (ship(2, sku="NOPE", name="Mystery"), "ssk_item"), "pack sku": (ship(2, sku=CODE + "X3"), "ssk_item"),
                 "no sku": (ship(2, sku="", name=f"Magnesium ({CODE})"), "ssk_item"),
                 "no tracking": (ship(2, trackingCode=None), "ssk_tracking"), "pending": (ship(2, voidStatus="pending"), "ssk_void"),
                 "denied": (ship(2, voidStatus="denied"), "ssk_void"), "odd void": (ship(2, voidStatus=True), "ssk_void"),
                 "no packages": (ship(2, packages=[]), "ssk_item"), "bad packages": (ship(2, packages=None), "ssk_item"),
                 "empty package": (ship(2, packages=[{"lineItems": [line]}, {"lineItems": []}]), "ssk_item"),
                 "same tracking": (ship(2, trackingCode="TRK001"), "ssk_duplicate")}
        for amount in (0, -1, 1.5, True, "1", None):
            cases[f"quantity {amount!r}"] = (ship(2, amount), "ssk_item")
        for name, (row, code) in cases.items():
            with self.subTest(name):
                out = self.run_one(Store([ship(1), row]), [sale(1), sale(2)])
                self.assertEqual((out["status"], self.reasons(out)), ("REVIEW", {code}))
                self.assertNotIn("units", out)

    def test_an_ambiguous_kit_is_review(self):
        kit = [{"lineItems": [{"quantity": 1, "productVariant": {"sku": "Teflon Tape-360-USA", "product": {"name": "Teflon Tape"}}}]}]
        with patch.dict("os.environ", {"SSK_COMPARE_SCOPE": "muravai 2026-10-08"}):
            good = {"Organization": "Muravai", "Items": "1x Shower Hose (shower hose)"}
            out = self.run_one(Store([ship(1, packages=kit)], [order(1, slug="muravai")]), [sale(1, **good)], "muravai")
        self.assertEqual((out["status"], self.reasons(out)), ("REVIEW", {"ssk_item"}))

    def test_approved_void_is_left_out_like_a_voided_sheet_row(self):
        out = self.run_one(Store([ship(1), ship(2, voidStatus="approved")]), [sale(1), sale(2, Voided="Yes")])
        self.assertEqual((out["status"], out["rows"]["shipsidekick"]), ("EQUAL_ON_THIS_DAY", 1))

    def test_void_on_one_side_only_is_a_difference(self):
        out = self.run_one(Store([ship(1), ship(2, voidStatus="approved")]), [sale(1), sale(2)])
        self.assertEqual((out["status"], out["rows"]["only_in_sheet"]), ("DIFFERENT", 1))

    def test_a_missing_void_field_is_not_an_unvoided_shipment(self):
        row = ship(1)
        del row["voidStatus"]
        self.held(self.run_one(Store([row]), [sale(1)]), "malformed")


class StoreProofTests(Base):
    def test_wrong_mixed_or_missing_store(self):
        cases = {"wrong": [order(1, slug="onset"), order(2, slug="onset")], "mixed": [order(1), order(2, slug="onset")],
                 "two organisations": [order(1), order(2, org="org_other")], "no slug": [order(1), order(2, slug=None)],
                 "no organisation": [order(1), order(2, org="")],
                 "foreign order that was not needed": [order(1), order(2), order(3, slug="onset")]}
        for name, orders in cases.items():
            with self.subTest(name):
                out = self.run_one(Store([ship(1), ship(2)], orders), [sale(1), sale(2)])
                self.held(out, "wrong_store")
                self.assertEqual(out["checks"]["store"], "FAIL")

    def test_shipment_without_an_order_cannot_be_placed(self):
        for value in (None, {}, {"id": ""}, {"id": " order_1"}, "order_1"):
            with self.subTest(value):
                self.held(self.run_one(Store([ship(1), ship(2, order=value)]), [sale(1), sale(2)]), "store_unproven")

    def test_voided_and_boundary_rows_also_need_their_store(self):
        for row in (ship(2, voidStatus="approved"), ship(2, created="2026-10-09T04:00:00Z")):
            out = self.run_one(Store([ship(1), row], [order(1), order(2, slug="onset")]), [sale(1)])
            self.held(out, "wrong_store")

    def test_wrong_store_on_a_later_page(self):
        many = [ship(n) for n in range(5)]
        orders = [order(n) for n in range(4)] + [order(4, slug="onset")]
        self.held(self.run_one(Store(many, orders, size=2), [sale(n) for n in range(5)]), "wrong_store")

    def test_an_older_order_is_found_by_going_back(self):
        out = self.run_one(Store([ship(1)], [order(1, created="2026-10-05T14:00:00Z")]), [sale(1)])
        self.assertEqual(out["status"], "EQUAL_ON_THIS_DAY")
        self.assertEqual(sum(path == "orders" for path, *_ in self.store.sent), 4)

    def test_an_order_that_is_never_found_ends_at_the_budget(self):
        out = self.run_one(Store([ship(1)], []), [sale(1)])
        self.held(out, "budget")
        self.assertEqual(len(self.store.sent), 60)

    def test_an_empty_list_is_unknown_never_zero(self):
        for rows in ([], [ship(1, created="2026-10-09T04:00:00Z")]):
            self.held(self.run_one(Store(rows), [sale(1)]), "empty", "UNKNOWN")


class DateTests(Base):
    def test_documented_names_and_header_are_sent(self):
        self.run_one(Store([ship(1)]), [sale(1)])
        for path, params, headers, options in self.store.sent:
            self.assertEqual((params["from"], params["to"]), ("2026-10-08T04:00:00Z", "2026-10-09T04:00:00Z"))
            self.assertFalse([name for name in params if name.startswith("dateRange") or name == "page"])
            self.assertEqual((headers["X-SSK-Client"], headers["Authorization"]), ("puravita", "Bearer cmp_secret_key"))
            self.assertIs(options["allow_redirects"], False)
        params = self.store.sent[-1][1]
        self.assertEqual((params["includeChildOrgs"], params["includeArchived"]), ("false", "true"))

    def test_both_midnights(self):
        rows = [ship(1, created="2026-10-08T04:00:00Z"), ship(2, created="2026-10-09T03:59:59.999Z"), ship(3, created="2026-10-09T04:00:00Z")]
        out = self.run_one(Store(rows), [sale(1), sale(2)])
        self.assertEqual((out["status"], out["rows"]["shipsidekick"]), ("EQUAL_ON_THIS_DAY", 2))

    def test_days_when_the_clock_changes(self):
        for day, low, high in ((date(2026, 3, 8), "2026-03-08T05:00:00Z", "2026-03-09T04:00:00Z"),
                               (date(2026, 11, 1), "2026-11-01T04:00:00Z", "2026-11-02T05:00:00Z")):
            with self.subTest(day), patch.dict("os.environ", {"SSK_COMPARE_SCOPE": f"puravita {day}"}):
                last = (stamp(high) - timedelta(seconds=1)).isoformat()
                rows = [ship(1, created=low), ship(2, created=last)]
                orders = [order(1, created=low), order(2, created=last)]
                text = f"{day.month}/{day.day}/26"
                out = self.run_one(Store(rows, orders), [sale(1, **{"Created Date": text}), sale(2, **{"Created Date": text})], day=day)
                self.assertEqual(out["status"], "EQUAL_ON_THIS_DAY")
                self.assertEqual((self.store.sent[0][1]["from"], self.store.sent[0][1]["to"]), (low, high))

    def test_an_ignored_filter_is_refused(self):
        out = self.run_one(Store([ship(1), ship(2, created="2026-10-06T15:00:00Z")], obey=False), [sale(1)])
        self.held(out, "window_ignored")
        self.assertEqual(out["checks"]["dates"], "FAIL")
        out = self.run_one(Store([ship(1)], [order(1, created="2026-09-01T15:00:00Z")], obey=False), [sale(1)])
        self.held(out, "window_ignored")

    def test_missing_or_unclear_created_time(self):
        for value in (None, "", "yesterday", "2026-10-08", "2026-10-08T15:00:00", 1759935600):
            with self.subTest(value):
                self.held(self.run_one(Store([ship(1), ship(2, created=value)]), [sale(1)]), "timestamp")


class PagingTests(Base):
    MANY = [ship(n) for n in range(5)]
    SHEET = [sale(n) for n in range(5)]

    def shipments_page(self, page, **new):
        """Changes one field of the given shipments page (1 is the first)."""
        def change(n, path, body):
            return {k: v for k, v in {**body, **new}.items() if v != "REMOVE"} if path == "shipments" and n == page else body
        return Store(self.MANY, size=2, change=change)

    def test_every_page_is_read(self):
        out = self.run_one(Store(self.MANY, size=2), self.SHEET)
        self.assertEqual((out["status"], out["rows"]["shipsidekick"]), ("EQUAL_ON_THIS_DAY", 5))

    def test_completion_evidence_must_agree(self):
        cases = {"short page called last": self.shipments_page(1, hasMore=False, nextCursor="REMOVE"),
                 "more without a cursor": self.shipments_page(1, nextCursor="REMOVE"), "last with a cursor": self.shipments_page(1, hasMore=False),
                 "no hasMore": self.shipments_page(1, hasMore="REMOVE"), "hasMore as text": self.shipments_page(1, hasMore="true"),
                 "no total": self.shipments_page(3, totalCount="REMOVE"), "total as true": self.shipments_page(1, totalCount=True),
                 "total changes": self.shipments_page(2, totalCount=6), "same cursor again": self.shipments_page(2, nextCursor="2"),
                 "repeated page": self.shipments_page(2, data=self.MANY[:2]), "empty page": self.shipments_page(2, data=[]),
                 "too many rows": self.shipments_page(1, data=[ship(n) for n in range(101)])}
        for name, store in cases.items():
            with self.subTest(name):
                out = self.run_one(store, self.SHEET)
                self.held(out, "paging")
                self.assertEqual(out["checks"]["paging"], "FAIL")

    def test_a_total_that_is_too_high_or_exactly_one_thousand(self):
        def total(value):
            return Store([ship(1)], change=lambda n, path, body: {**body, "totalCount": value})
        self.held(self.run_one(total(2), [sale(1)]), "paging")
        self.held(self.run_one(total(1000), [sale(1)]), "capped")

    def test_identical_repeats_count_once_and_conflicts_stop(self):
        def repeat(row, page):
            def change(n, path, body):
                return {**body, "data": body["data"] + [row]} if path == "shipments" and n == page else body
            return Store(self.MANY, size=2, change=change)
        for page in (1, 2):
            self.assertEqual(self.run_one(repeat(ship(0), page), self.SHEET)["status"], "EQUAL_ON_THIS_DAY")
            for other in (ship(0, 9), ship(0, voidStatus="approved"), ship(0, trackingCode="TRK999"), ship(0, sku="NOPE"),
                          ship(0, created="2026-10-08T16:00:00Z"), ship(0, order={"id": "order_1"})):
                self.held(self.run_one(repeat(other, page), self.SHEET), "id_conflict")

    def test_a_shipment_needs_a_usable_id(self):
        for value in (None, "", " ", "ship 1", "ship_1\n", 7, True):
            with self.subTest(value):
                self.held(self.run_one(Store([{**ship(1), "id": value}], [order(1)]), [sale(1)]), "bad_id")

    def test_a_row_that_is_not_a_record(self):
        self.held(self.run_one(Store([ship(1), "x"], [order(1)]), [sale(1)]), "malformed")


class LimitTests(Base):
    def test_no_retry_and_a_pause_between_requests(self):
        for reply, code in ((Reply({}, 429), "throttled"), (Reply({}, 401), "refused"), (Reply({}, 403), "refused"),
                            (Reply({}, 302), "unreadable"), (Reply({}, 400), "rejected"), (Reply({}, 503), "unavailable"),
                            (Reply(ValueError("<html>")), "unreadable"), (Reply(["x"]), "unreadable"), (Reply({"data": None}), "unreadable")):
            with self.subTest(code=code, status=reply.status_code):
                out = self.run_one(Store([ship(1)], change=lambda n, path, body: reply), [sale(1)])
                self.held(out, code)
                self.assertEqual((len(self.store.sent), out["requests"]), (1, 1))
        self.pauses.clear()
        self.run_one(Store([ship(1)]), [sale(1)])
        self.assertEqual((len(self.store.sent), self.pauses), (2, [c.PAUSE]))

    def test_a_timeout_stops_at_once(self):
        calls = []

        def down(*args, **kwargs):
            calls.append(1)
            raise ssk_source.requests.Timeout("secret detail")
        self.held(self.run_one(down, [sale(1)]), "unavailable")
        self.assertEqual(len(calls), 1)

    def test_a_long_list_never_sends_request_61(self):
        out = self.run_one(Store([ship(n) for n in range(200)], size=2), [sale(1)])
        self.held(out, "budget")
        self.assertEqual((len(self.store.sent), out["requests"]), (60, 60))

    def test_other_readers_keep_their_retry_and_options(self):
        seen = []

        def get(url, **kwargs):
            seen.append(kwargs)
            return Reply({"data": []}, 429 if len(seen) == 1 else 200)
        with patch("ssk_source.requests.get", get), patch("ssk_source.time.sleep"):
            self.assertEqual(ssk_source._get("k", "/orders"), {"data": []})
        self.assertEqual([sorted(k) for k in seen], [["headers", "params", "timeout"]] * 2)

    def test_a_sheet_that_fails_stops_before_shipsidekick(self):
        def broken():
            raise RuntimeError("secret detail")
        for sheet in (lambda: (None, "secret detail"), broken):
            self.held(self.run_one(Store([ship(1)]), sheet), "sheet_failed")
            self.assertEqual(self.store.sent, [])

    def test_until_live_behaviour_is_reviewed_the_answer_is_unknown(self):
        with patch.object(c, "API_BEHAVIOUR_REVIEWED", False):
            for sheet in ([sale(1)], [sale(1, 5)], [sale(1, Voided="")]):
                out = self.run_one(Store([ship(1)]), sheet)
                self.held(out, "not_reviewed", "UNKNOWN")
                self.assertEqual(set(out["checks"].values()), {"PASS"})
        self.assertIs(c.__dict__["API_BEHAVIOUR_REVIEWED"], True)  # only the patch above; the shipped value is tested below

    def test_the_shipped_code_has_not_been_reviewed_against_live_data(self):
        with open(c.__file__) as source:
            self.assertIn("\nAPI_BEHAVIOUR_REVIEWED = False\n", source.read())


class RouteTests(Base):
    AUTH = {"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode()}
    URL = "/api/inventory/sales-parity"

    def setUp(self):
        super().setUp()
        self.jobs, self.reads = [], []
        self.fake = Store([ship(1)])
        self.sheet = lambda client: self.reads.append(client) or (([sale(1)], [2]), None)
        for target in (patch.object(ssk_reader, "spawn", lambda work: self.jobs.append(work)), patch("app.warehouse_today", lambda: TODAY),
                       patch("app.daily_sales_rows", lambda client: self.sheet(client)),
                       patch("ssk_source.requests.get", lambda *a, **k: self.fake(*a, **k))):
            target.start()
            self.addCleanup(target.stop)
        self.web = app.test_client()
        with self.web.session_transaction() as session:
            session["csrf"] = "token"

    def post(self, client="puravita", day="2026-10-08", headers=None, **body):
        return self.web.post(self.URL, json={"client_id": client, "date": day, **body},
                             headers={**self.AUTH, "X-CSRF-Token": "token"} if headers is None else headers)

    def get(self, client="puravita", day="2026-10-08", headers=None):
        return self.web.get(f"{self.URL}?client_id={client}&date={day}", headers=self.AUTH if headers is None else headers)

    def untouched(self):
        self.assertEqual((self.jobs, self.reads, self.fake.sent), ([], [], []))

    def finish(self):
        self.jobs.pop(0)()

    def test_start_poll_and_result(self):
        self.assertEqual(self.get().json["state"], "none")
        started = self.post()
        self.assertEqual((started.status_code, started.json["state"]), (202, "running"))
        for _ in range(3):
            self.assertEqual(self.get().json["state"], "running")
        self.assertEqual((self.reads, self.fake.sent), ([], []))
        self.finish()
        sent = len(self.fake.sent)
        done = self.get()
        self.assertEqual((done.json["state"], done.json["result"]["status"]), ("done", "EQUAL_ON_THIS_DAY"))
        self.assertEqual(done.headers["Cache-Control"], "no-store")
        self.assertEqual((len(self.fake.sent), self.reads), (sent, ["puravita"]))

    def test_sign_in_is_always_needed(self):
        for change in ({}, {"INVENTORY_SHEETS_ENABLED": "false"}, {"SSK_COMPARE_ENABLED": "false"}):
            with patch.dict("os.environ", change):
                self.assertEqual(self.get(headers={}).status_code, 401)
                self.assertEqual(self.post(headers={"X-CSRF-Token": "token"}).status_code, 401)
        with patch.dict("os.environ", {"WORKSPACE_USER": ""}):
            self.assertEqual(self.get().status_code, 503)
        self.untouched()

    def test_start_needs_the_page_token(self):
        self.assertEqual(self.post(headers=self.AUTH).status_code, 403)
        self.untouched()

    def test_off_or_incomplete_settings_read_nothing(self):
        for name, value, code in (("SSK_COMPARE_ENABLED", "false", "off"), ("SSK_COMPARE_ENABLED", "", "off"),
                                  ("SSK_COMPARE_KEY", " ", "no_key"), ("SSK_COMPARE_SCOPE", "", "not_allowed"),
                                  ("SSK_COMPARE_SCOPE", "puravita", "not_allowed"), ("SSK_COMPARE_SCOPE", "all 2026-10-08", "not_allowed"),
                                  ("SSK_COMPARE_SCOPE", "puravita 2026-10-08 muravai", "not_allowed"),
                                  ("SSK_COMPARE_SCOPE", "muravai 2026-10-08", "not_allowed"), ("SSK_COMPARE_SCOPE", "puravita 2026-10-09", "not_allowed"),
                                  ("SSK_API_BASE", ssk_source.TEST, "test_store"), ("INVENTORY_SHEETS_JSON", "{}", "no_sheet"),
                                  ("INVENTORY_SHEETS_JSON", "[", "no_sheet"), ("INVENTORY_SHEETS_ENABLED", "false", "no_sheet")):
            with self.subTest(name=name, value=value), patch.dict("os.environ", {name: value}):
                for answer in (self.post(), self.get()):
                    self.assertEqual((answer.status_code >= 400, answer.json["code"]), (True, code))
        self.untouched()

    def test_only_one_known_client_and_one_finished_day(self):
        for client in ("all", "", "nope", "PURAVITA", "puravita ", None, ["puravita"], {"a": 1}):
            self.assertEqual((self.post(client).status_code, self.post(client).json["code"]), (400, "client"))
        for day in ("", "today", "10/08/2026", "2026-10-8", "20261008", "2026-W41-4", "2026-10-08T00:00", " 2026-10-08", "2026-13-01",
                    "2026-12-28", "2026-12-29", None, 20261008, ["2026-10-08"]):
            with self.subTest(day):
                self.assertEqual((self.post(day=day).status_code, self.post(day=day).json["code"]), (400, "day"))
        for body in ([], "x", None):
            answer = self.web.post(self.URL, json=body, headers={**self.AUTH, "X-CSRF-Token": "token"})
            self.assertEqual(answer.status_code, 400)
        self.untouched()

    def test_a_client_without_a_checked_store_name_or_rules_is_refused(self):
        import registry
        with patch.dict(registry._BY_ID, {"puravita": registry.Client("puravita", "PuraVita", "PV", shared_ssk=False)}):
            self.assertEqual(self.post().json["code"], "no_store")
        with patch.dict("os.environ", {"SSK_COMPARE_SCOPE": "vitalia 2026-10-08"}):
            self.assertEqual(self.post("vitalia").json["code"], "no_rules")
        self.untouched()

    def test_one_run_at_a_time_then_a_ten_minute_gap(self):
        clock = [1000.0]
        with patch.object(ssk_reader, "now", lambda: clock[0]):
            self.assertEqual(self.post().status_code, 202)
            self.assertEqual((self.post().status_code, self.post().json["code"]), (409, "busy"))
            clock[0] += 5000                       # still running: time alone never allows a second one
            self.assertEqual(self.post().json["code"], "busy")
            self.finish()
            clock[0] = 1000 + c.COOLDOWN - 1
            self.assertEqual((self.post().status_code, self.post().json["code"]), (429, "wait"))
            clock[0] += 1
            self.assertEqual(self.post().status_code, 202)
        self.assertEqual(len(self.jobs), 1)

    def test_simultaneous_starts_begin_one_run(self):
        from concurrent.futures import ThreadPoolExecutor
        job = c.prepare("puravita", "2026-10-08", TODAY)

        def start(_):
            try:
                c.start(job, lambda: None)
                return 1
            except c.Refused:
                return 0
        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(sum(pool.map(start, range(40))), 1)
        self.assertEqual(len(self.jobs), 1)

    def test_failure_after_success_shows_the_failure(self):
        clock = [1000.0]
        with patch.object(ssk_reader, "now", lambda: clock[0]):
            self.post()
            self.finish()
            self.assertEqual(self.get().json["result"]["status"], "EQUAL_ON_THIS_DAY")
            clock[0] += c.COOLDOWN
            self.post()
            self.assertEqual(self.get().json, {"state": "running", "client_id": "puravita", "date": "2026-10-08"})
            self.fake = Store([ship(1)], change=lambda *a: Reply({}, 429))
            self.finish()
            self.assertEqual(self.get().json["result"]["status"], "INCOMPLETE")

    def test_an_unexpected_error_ends_the_run(self):
        with patch.object(c, "compare", side_effect=RuntimeError("Jane Private")), self.assertLogs(level="WARNING") as logs:
            self.post()
            self.finish()
        out = self.get().json
        self.assertEqual((out["state"], out["result"]["status"], out["result"]["reasons"][0]["code"]), ("done", "INCOMPLETE", "failed"))
        self.assertNotIn("Jane", json.dumps(out) + str(logs.output))

    def test_an_unexpected_error_answers_with_every_field_the_page_reads(self):
        clock = [1000.0]
        with patch.object(ssk_reader, "now", lambda: clock[0]):
            self.fake = Store([ship(1)], change=lambda *a: Reply({}, 429))
            self.post()
            self.finish()
            held = self.get().json["result"]                       # an ordinary INCOMPLETE result
            clock[0] += c.COOLDOWN
            self.fake = Store([ship(1)])
            self.post()
            with patch.object(c, "_prove_store", side_effect=RuntimeError("Jane Private")), self.assertLogs(level="WARNING"):
                self.finish()
            failed = self.get().json["result"]
        self.assertEqual((failed["status"], failed["reasons"][0]["code"]), ("INCOMPLETE", "failed"))
        self.assertEqual(set(failed), set(held))
        self.assertEqual(failed["checks"], dict.fromkeys(("dates", "paging", "identity", "store"), "UNKNOWN"))
        self.assertEqual((failed["requests"], failed["shipsidekick_read"]), (1, None))
        self.assertEqual(set(failed["sheet_read"]), {"from", "to"})   # that read did finish
        self.assertNotIn("Jane", json.dumps(failed))

    def test_a_thread_that_cannot_start_does_not_block_the_next_run(self):
        with patch.object(ssk_reader, "spawn", side_effect=RuntimeError("no threads")):
            self.assertEqual(self.post().json["code"], "not_started")
        self.assertEqual(self.get().json["state"], "none")
        self.assertEqual(self.post().json["code"], "wait")

    def test_a_result_expires_and_belongs_to_one_client_day_and_rule_version(self):
        clock = [1000.0]
        with patch.object(ssk_reader, "now", lambda: clock[0]):
            self.post()
            self.finish()
            other = json.dumps({"puravita": "z" * 44})
            for change in ({"INVENTORY_SHEETS_JSON": other}, {"SSK_COMPARE_KEY": "another"}):
                with patch.dict("os.environ", change):
                    self.assertEqual(self.get().json["state"], "none")
            with patch.dict("os.environ", {"SSK_COMPARE_SCOPE": "muravai 2026-10-08"}):
                self.assertEqual(self.get("muravai").json["state"], "none")
                self.assertEqual(self.get().json["code"], "not_allowed")
            with patch.dict("os.environ", {"SSK_COMPARE_SCOPE": "puravita 2026-10-07"}):
                self.assertEqual(self.get(day="2026-10-07").json["state"], "none")
            with patch.object(client_rules.AliasRules, "version", "changed"):
                self.assertEqual(self.get().json["state"], "none")
            self.assertEqual(self.get().json["state"], "done")
            clock[0] += c.RESULT_SECONDS
            self.assertEqual(self.get().json["state"], "none")
            self.assertIsNone(c.kept())

    def test_a_finished_result_says_how_long_it_may_still_be_shown(self):
        clock = [1000.0]
        with patch.object(ssk_reader, "now", lambda: clock[0]):
            self.assertNotIn("expires_in", self.get().json)
            self.assertNotIn("expires_in", self.post().json)
            seen = c.kept()
            self.finish()
            self.assertIsNone(seen["result"], "a copy, so it cannot become a result without its time")
            for passed, left in ((0, 1800), (0.5, 1799), (900, 900), (1799, 1)):
                clock[0] = 1000.0 + passed
                self.assertEqual((self.get().json["state"], self.get().json["expires_in"]), ("done", left), passed)
            with patch.dict("os.environ", {"SSK_COMPARE_KEY": "another"}):
                self.assertEqual(self.get().json, {"state": "none", "client_id": "puravita", "date": "2026-10-08"})
            clock[0] = 1000.0 + 1799.01
            self.assertEqual(self.get().json, {"state": "none", "client_id": "puravita", "date": "2026-10-08"})

    def test_a_start_that_ends_at_once_also_says_how_long(self):
        with patch.object(ssk_reader, "now", lambda: 1000.0), patch.object(ssk_reader, "spawn", lambda work: work()):
            started = self.post()
        self.assertEqual((started.status_code, started.json["state"], started.json["expires_in"]), (202, "done", 1800))

    def test_nothing_private_leaves_or_stays(self):
        cases = [(Store([ship(1), ship(2, sku="NOPE", name="Mystery")]), [sale(1), sale(2, Items="1x Mystery (NOPE)")]),
                 (Store([ship(1), ship(2)], [order(1), order(2, slug="onset")]), [sale(1)]), (Store([ship(1), ship(3)]), [sale(1), sale(2)])]
        for store, sheet in cases:
            c.reset()
            self.fake, self.sheet = store, lambda client, rows=sheet: ((rows, list(range(2, len(rows) + 2))), None)
            with self.assertLogs(level="DEBUG") as logs:
                logging.getLogger("test").debug("start")
                self.post()
                self.finish()
                text = self.get().get_data(as_text=True)
            for word in PRIVATE + ("onset",):
                self.assertNotIn(word, text)
                self.assertNotIn(word, str(logs.output))
                self.assertNotIn(word, repr(c.kept()))

    def test_comparison_settings_start_nothing_else(self):
        self.assertFalse(ssk_source.enabled())
        self.assertEqual(ssk_source.api_key("puravita"), "")
        import app as module
        with patch.dict("os.environ", {"SSK_WARM_ON_START": "true"}), patch("ssk_source.queue_snapshot") as warm:
            module.warm_shipsidekick()
        warm.assert_not_called()
        import ssk_sales
        self.assertEqual(ssk_sales.sales_source("puravita"), "sheet")
        self.untouched()

    def test_the_sales_source_and_its_cache_are_not_used(self):
        with patch("ssk_sales.snapshot", side_effect=AssertionError), patch("ssk_sales.read_sales", side_effect=AssertionError):
            self.post()
            self.finish()
            self.assertEqual(self.get().json["state"], "done")


if __name__ == "__main__":
    unittest.main()
