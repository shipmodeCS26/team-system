"""#132 part A: a badly formed ShipSidekick value is never stored, shown, logged or sent as text, and never makes
a number or a match that looks complete.

Made-up answers go through the real adapters, caches and signed-in pages; only the network calls are replaced."""
import json
import logging
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from werkzeug.security import generate_password_hash

import client_rules
import eod
import item_lines
import ledger_sources
import order_check
import ssk_sales
import ssk_shipments
import ssk_source
import test_order_check as shopify
from app import app
from test_order_contents import SCOPES, listed, order_node, ordered, parcel, sent
from test_ssk import KEYS, FakeResponse, run_now

MARK = "SYNTHETIC_PRIVATE_SENTINEL"
AUTH = shopify.OrderEndpointTests.AUTH
ENV = {**shopify.OrderEndpointTests.ENV, **KEYS,  # a one-round password hash: these tests sign in thousands of times
       "WORKSPACE_PASSWORD_HASH": generate_password_hash("pw", method="pbkdf2:sha256:1")}
LABEL = "2026-10-01T10:00:00Z"
SCAN = {"createdAt": "2026-10-02T10:00:00Z", "status": "in-transit", "message": "Arrived at carrier facility"}
WRAPPED = ({"private_address": MARK}, {MARK: 1}, [MARK], [[{"a": {MARK: [MARK]}}]])
NOT_TEXT = (*WRAPPED, {}, [], False, True, 1.5, 0.0)     # never text, wherever text is expected
BAD_TEXT = (*NOT_TEXT, 0, 7)                               # free text also never comes as a number
BAD_ID = (*NOT_TEXT, -1, " s1", "s1 ", "s 1", "s1\n", "s\x001", "x" * 65, 10 ** 64, " ", MARK + "\u00a0")
BAD_NUMBER = (*NOT_TEXT, -1, "#1\n2", "a\x00", "\ud800")
BAD_ORDER, BAD_TRACKING = (*BAD_NUMBER, "x" * 101), (*BAD_NUMBER, "x" * 121)
BAD_VOID = (*NOT_TEXT, 0, 7)
BAD_LIST = ({MARK: 1}, {}, MARK, "", 0, 5, False, True)
BAD_DATE = (*NOT_TEXT, 0, 20261002, "soon", MARK, "2026-99-99")
FIXED_SCAN = "Scan text could not be read"


def raw(sid="s1", **extra):
    return {"id": sid, "order": {"name": "#1001"}, "trackingCode": "T1", "createdAt": LABEL, "voidStatus": None,
            "packages": [parcel(sent("muravai"))],
            "tracker": {"status": "in-transit", "carrierCode": "usps", "trackingDetails": [SCAN]}, **extra}


def tracker(**extra):
    return raw(tracker={**raw()["tracker"], **extra})


def row_of(shipment):
    row = ssk_shipments.to_row(shipment, "muravai", datetime(2026, 10, 6, tzinfo=timezone.utc))
    return {**row, "unread": list(row["unread"])}


class Whole(unittest.TestCase):
    """The real app, signed in, with a fake network that records everything sent."""

    def setUp(self):
        for store in (ssk_source._shipment_cache, ssk_source._snapshots, ssk_source._refreshing, ssk_source._order_dates,
                      ssk_source._last_counts, ssk_sales._windows, ssk_sales._snapshots, ssk_sales._refreshing):
            store.clear()
            self.addCleanup(store.clear)

    def network(self, shipments, orders=None, store="muravai"):
        """`shipments`: {status: [page, page]} for one store; every other store and status is empty."""
        requests = []

        def get(url, params=None, headers=None, timeout=None):
            requests.append((url, dict(params), dict(headers)))
            if url.endswith("/orders"):
                return FakeResponse(200, {"data": (orders or {}).get(params["search"], [])})
            pages = shipments.get(params["trackingStatus"], [[]]) if headers["X-SSK-Client"] == store else [[]]
            return FakeResponse(200, {"data": pages[params["page"] - 1], "hasMore": params["page"] < len(pages)})
        return get, requests

    def visit(self, path, shipments, orders=None, nodes=(), headers=AUTH, fresh=True):
        """(answer, everything a marker could leak into)."""
        if fresh:
            for cache in (ssk_source._shipment_cache, ssk_source._snapshots, ssk_source._order_dates):
                cache.clear()
        get, requests = self.network(shipments, orders)
        fake = shopify.FakeShopify(SCOPES, list(nodes))
        with patch.dict("os.environ", ENV, clear=True), patch("ssk_source.requests.get", get), \
                patch("ssk_source.requests.post", fake.post), patch("ssk_source._spawn", run_now), \
                self.assertLogs(level="DEBUG") as logs:
            logging.getLogger("test").debug("so that there is always one line")
            answer = app.test_client().get(path, headers=headers)
        self.sent, self.shopify_calls = requests, fake.calls
        kept = repr((ssk_source._shipment_cache, ssk_source._snapshots, ssk_source._order_dates))
        return answer, "\n".join([answer.get_data(as_text=True), kept, repr(requests), repr(fake.calls), *logs.output])

    def workspace(self, *shipments, **kw):
        answer, everywhere = self.visit("/api/workspace", {"in-transit": [list(shipments)]}, **kw)
        body = answer.get_json()
        source = next(s for s in body["sources"] if s["client_id"] == "muravai")
        return [r for r in body["shipments"] if r["client_id"] == "muravai"], source, everywhere

    def order(self, shipment, *shipments, nodes=None, **kw):
        nodes = [order_node(listed(ordered("muravai")))] if nodes is None else nodes
        return self.visit(f"/api/shopify/order?client_id=muravai&shipment={shipment}",
                          {"in-transit": [list(shipments)]}, nodes=nodes, **kw)


class PrivacyTests(Whole):
    def places(self):
        for bad in WRAPPED:
            yield from {"id": raw(bad), "order": raw(order=bad), "order name": raw(order={"name": bad}), "void": raw(voidStatus=bad),
                        "tracking": raw(trackingCode=bad), "second tracking": {**tracker(trackingCode=bad), "trackingCode": None},
                        "carrier": tracker(carrierCode=bad), "carrier account": {**tracker(carrierCode=None), "carrierAccount": bad},
                        "second carrier": {**tracker(carrierCode=None), "carrierAccount": {"carrierCode": bad}},
                        "tracking link": tracker(trackingUrl=bad), "scans": tracker(trackingDetails=bad), "scan": tracker(trackingDetails=[bad]),
                        "scan message": tracker(trackingDetails=[{**SCAN, "message": bad}]),
                        "scan detail": tracker(trackingDetails=[{**SCAN, "message": None, "statusDetail": bad}]),
                        "scan status": tracker(trackingDetails=[{**SCAN, "status": bad, "message": None}]),
                        "scan date": tracker(trackingDetails=[{**SCAN, "createdAt": bad}]), "created": raw(createdAt=bad),
                        "updated": raw(updatedAt=bad), "label": raw(packages=[{**parcel(sent("muravai")), "shippingLabel": bad}]),
                        "label date": raw(packages=[{**parcel(sent("muravai")), "shippingLabel": {"createdAt": bad}}]),
                        "packages": raw(packages=bad), "tracker": raw(tracker=bad), "tracker status": tracker(status=bad)}.items()

    def test_a_badly_formed_value_leaks_nowhere(self):
        for place, shipment in self.places():
            with self.subTest(place=place, value=shipment.get(place)):
                rows, source, everywhere = self.workspace(shipment, raw("s2", order={"name": "#1002"}, trackingCode="T2"))
                self.assertNotIn(MARK, everywhere)
                self.assertNotIn("private_address", everywhere)
                self.assertNotIn("{'a'", everywhere)
                if "error_code" not in source:
                    self.assertEqual(len(rows), 2, "never dropped")
                answer, everywhere = self.order("s1", shipment)
                self.assertNotIn(MARK, everywhere)
                self.assertIn(answer.status_code, (200, 404, 422, 502))

    def test_signed_out_visits_read_nothing(self):
        for path in ("/api/workspace", "/api/shopify/order?client_id=muravai&shipment=s1"):
            answer, _ = self.visit(path, {"in-transit": [[raw()]]}, headers={})
            self.assertEqual((answer.status_code, self.sent, self.shopify_calls), (401, [], []))


class IdentityTests(Whole):
    def test_ordinary_ids_are_kept_exactly(self):
        for sid, shown in (("s1", "s1"), ("007", "007"), (7, "7"), (0, "0"), ("x" * 64, "x" * 64), ("a-b_c:d/é", "a-b_c:d/é")):
            with self.subTest(sid=sid):
                rows, source, _ = self.workspace(raw(sid))
                self.assertEqual((rows[0]["ssk_id"], rows[0]["unread"], source["unread"]), (shown, [], {"rows": 0, "kinds": []}))

    def test_a_shipment_without_a_usable_id_is_never_merged_dropped_or_given_an_id(self):
        for bad in (None, "", *BAD_ID):
            with self.subTest(bad=bad):
                rows, source, _ = self.workspace(raw(bad), raw("s2"), raw(bad))
                self.assertEqual([r["ssk_id"] for r in rows], [None, "s2", None])
                self.assertEqual([r["unread"] for r in rows], [["id"], [], ["id"]])
                self.assertEqual((source["shipments"], source["unread"]), (3, {"rows": 2, "kinds": ["id"]}))
                self.assertEqual(len({r["id"] for r in rows}), 3)

    def test_a_number_and_the_same_text_are_two_unidentified_shipments_anywhere_in_one_read(self):
        one, two = raw(7, trackingCode="TA"), raw("7", trackingCode="TB")
        for first, second in ((one, two), (two, one)):
            for name, pages in {"one page": {"in-transit": [[first, second]]}, "two pages": {"in-transit": [[first, raw("s5")], [second]]},
                                "two statuses": {"in-transit": [[first]], "failure": [[{**second, "tracker": {"status": "failure"}}]]}}.items():
                with self.subTest(case=name, first=first["id"]):
                    answer, _ = self.visit("/api/workspace", pages)
                    rows = {r["tracking_number"]: r for r in answer.get_json()["shipments"]}
                    for number in ("TA", "TB"):
                        self.assertEqual((rows[number]["ssk_id"], rows[number]["unread"]), (None, ["id"]))
                    if name == "two pages":
                        self.assertEqual(rows["T1"]["ssk_id"], "s5")
        answer, _ = self.order("7", one, two)
        self.assertEqual((answer.status_code, self.shopify_calls), (404, []))

    def test_a_proven_repeat_still_counts_once(self):
        for sid in (7, "s1"):
            answer, _ = self.visit("/api/workspace", {"in-transit": [[raw(sid)], [raw(sid)]], "failure": [[raw(sid, tracker={"status": "failure"})]]})
            self.assertEqual([r["carrier_status"] for r in answer.get_json()["shipments"]], ["failure"])

    def test_a_refresh_reuses_only_identified_rows_and_forgets_old_doubt(self):
        first = {"in-transit": [[raw(None, trackingCode="TA"), raw("s2", trackingCode="TB"), raw(7, trackingCode="TC"), raw("7", trackingCode="TD")]]}
        later = {"in-transit": [[raw("7", trackingCode="TD"), raw(None, trackingCode="TE"), raw("s2", trackingCode="TB")]]}
        with patch("ssk_source.SHIPMENT_CACHE_SECONDS", 0), patch("ssk_source.REFRESH_SECONDS", 0):
            self.visit("/api/workspace", first)
            old = ssk_source._snapshots["muravai"][1]["rows"]
            answer, _ = self.visit("/api/workspace", later, fresh=False)
            new = ssk_source._snapshots["muravai"][1]["rows"]
        self.assertEqual([(r["tracking_number"], r["ssk_id"]) for r in old], [("TA", None), ("TB", "s2"), ("TC", None), ("TD", None)])
        self.assertEqual([(r["tracking_number"], r["ssk_id"]) for r in new], [("TD", "7"), ("TE", None), ("TB", "s2")])
        self.assertIs(new[2], old[1])
        with patch("ssk_source.SHIPMENT_CACHE_SECONDS", 0), patch("ssk_source.REFRESH_SECONDS", 0):
            answer, _ = self.visit("/api/workspace", later, fresh=False)
        same = ssk_source._snapshots["muravai"][1]["rows"]
        self.assertEqual(same, new)
        self.assertEqual([a is b for a, b in zip(same, new)], [True, False, True], "an unidentified row is always the newest one")
        source = next(s for s in answer.get_json()["sources"] if s["client_id"] == "muravai")
        self.assertEqual(source["unread"], {"rows": 1, "kinds": ["id"]})

    def test_another_client_is_not_affected(self):
        answer, _ = self.visit("/api/workspace", {"in-transit": [[raw(None)]]})
        others = [s for s in answer.get_json()["sources"] if s["client_id"] != "muravai" and "error_code" not in s]
        self.assertTrue(others)
        self.assertEqual({json.dumps(s["unread"]) for s in others}, {json.dumps({"kinds": [], "rows": 0})})

    def test_a_shipment_that_is_not_an_object_refuses_the_store(self):
        for state in ("unknown", "in-transit"):
            for bad in (None, 5, "x", []):
                with self.subTest(state=state, bad=bad):
                    answer, _ = self.visit("/api/workspace", {state: [[bad]]})
                    source = next(s for s in answer.get_json()["sources"] if s["client_id"] == "muravai")
                    self.assertEqual(source["error_code"], "filter_ignored")


class FieldTests(Whole):
    def test_order_numbers(self):
        for value, shown in (("#1", "#1"), (" #1 ", "#1"), (0, "0"), (7, "7"), ("007", "007"), ("x" * 100, "x" * 100), ("Ä 1", "Ä 1")):
            self.assertEqual((row_of(raw(order={"name": value}))["order_number"], row_of(raw(order={"name": value}))["unread"]), (shown, []), value)
        for order in (None, {}, {"name": None}, {"name": ""}, {"name": "  "}):
            self.assertEqual((row_of(raw(order=order))["order_number"], row_of(raw(order=order))["unread"]), (None, []), order)
        for bad in [*({"name": bad} for bad in BAD_ORDER), [], [MARK], "", MARK, 0, 5, False, True]:
            with self.subTest(bad=bad):
                row = row_of(raw(order=bad))
                self.assertEqual((row["order_number"], row["unread"]), (None, ["order"]))

    def test_tracking_numbers_and_carriers_use_the_second_place_only_when_the_first_is_missing(self):
        for first, second, shown in (("T1", "T2", "T1"), (None, "T2", "T2"), ("", 12, "12"), (" ", "T2", "T2"), (0, "T2", "0"), (" T1 ", None, "T1"), (None, None, ""),
                                     *((bad, "T2", "") for bad in BAD_TRACKING), *((None, bad, "") for bad in BAD_TRACKING)):
            with self.subTest(first=first, second=second):
                row = row_of({**tracker(trackingCode=second), "trackingCode": first})
                self.assertEqual((row["tracking_number"], row["ssk_id"], row["unread"]), (shown, "s1", []))
        for first, second, shown in (("USPS", "ups", "usps"), (None, "UPS", "ups"), ("", "UPS", "ups"), (None, None, "unknown"),
                                     *((bad, "ups", "unknown") for bad in BAD_TEXT), *((None, bad, "unknown") for bad in BAD_TEXT)):
            with self.subTest(carrier=first, account=second):
                self.assertEqual(row_of({**tracker(carrierCode=first), "carrierAccount": {"carrierCode": second}})["carrier"], shown)
        for account in BAD_LIST:
            self.assertEqual(row_of({**tracker(carrierCode=None), "carrierAccount": account})["carrier"], "unknown")

    def test_a_void_that_cannot_be_read_is_neither_cancelled_nor_active(self):
        for value, state in ((None, "in_transit"), ("", "in_transit"), ("voided", "cancelled"), ("pending", "cancelled")):
            row = row_of(raw(voidStatus=value))
            self.assertEqual((row["carrier_status"], row["unread"]), (state, []), value)
        for bad in BAD_VOID:
            with self.subTest(bad=bad):
                rows, source, _ = self.workspace(raw(voidStatus=bad))
                self.assertEqual((rows[0]["carrier_status"], rows[0]["unread"], source["unread"]), ("unknown", ["void"], {"rows": 1, "kinds": ["void"]}))

    def test_a_tracker_or_status_that_cannot_be_read_refuses_the_store(self):
        for shipment in (*(raw(tracker=bad) for bad in ([], [MARK], "", MARK, 0, 5, False)), *(tracker(status=bad) for bad in BAD_TEXT)):
            for state in ("unknown", "in-transit"):
                with self.subTest(state=state, tracker=shipment["tracker"]):
                    answer, _ = self.visit("/api/workspace", {state: [[raw("s0", tracker={"status": state}), shipment]]})
                    body = answer.get_json()
                    self.assertEqual(next(s for s in body["sources"] if s["client_id"] == "muravai")["error_code"], "filter_ignored")
                    self.assertEqual(body["shipments"], [], "no part of the page is kept")
        answer, everywhere = self.visit("/api/workspace", {"in-transit": [[raw("s0")], [tracker(status={"a": MARK})]]})  # after a good page
        self.assertEqual(([r for r in answer.get_json()["shipments"]], MARK in everywhere), ([], False))
        for missing in (None, {}, {"status": None}, {"status": ""}):
            answer, _ = self.visit("/api/workspace", {"unknown": [[raw(tracker=missing)]]})
            self.assertEqual([r["carrier_status"] for r in answer.get_json()["shipments"]], ["unknown"])

    def test_scans_that_cannot_be_read_never_count_as_movement(self):
        for bad in BAD_TEXT:
            for name, extra in (("message", {"message": bad}), ("detail", {"message": None, "statusDetail": bad}), ("blank message", {"message": "", "statusDetail": bad})):
                with self.subTest(field=name, bad=bad):
                    row = row_of(tracker(trackingDetails=[{**SCAN, **extra}]))
                    self.assertEqual(row["events"], [{"at": "2026-10-02T10:00:00+00:00", "status": "in_transit", "description": FIXED_SCAN, "movement": False}])
                    self.assertEqual((row["last_movement_at"], row["fulfillment_status"], row["unread"]), (None, "Label created", ["scans"]))
            with self.subTest(field="status", bad=bad):
                row = row_of(tracker(trackingDetails=[{**SCAN, "status": bad}]))
                self.assertEqual((row["last_movement_at"], row["events"][0]["status"], row["unread"]), (None, "unknown", ["scans"]))
        good = {**SCAN, "createdAt": "2026-10-01T10:00:00Z"}
        for details in (*([good, bad] for bad in (None, 5, "x", [], [MARK])), *([{**SCAN, "createdAt": bad}, good] for bad in BAD_DATE)):
            with self.subTest(details=details):
                row = row_of(tracker(trackingDetails=details))
                self.assertEqual((row["last_movement_at"], len(row["events"]), row["unread"]), ("2026-10-01T10:00:00+00:00", 1, ["scans"]))
        for bad in BAD_LIST:
            with self.subTest(list=bad):
                row = row_of(tracker(trackingDetails=bad))
                self.assertEqual((row["events"], row["last_movement_at"], row["unread"]), ([], None, ["scans"]))
        for missing in (tracker(trackingDetails=None), tracker(trackingDetails=[]), tracker(trackingDetails=[{**SCAN, "createdAt": None}])):
            self.assertEqual((row_of(missing)["events"], row_of(missing)["unread"]), ([], []))

    def test_the_words_of_a_scan_are_used_as_before(self):
        for extra, words, moved in (({}, "Arrived at carrier facility", True), ({"message": None, "statusDetail": "Departed"}, "Departed", True),
                                    ({"message": ""}, "in_transit", True), ({"message": "Shipping label created"}, "Shipping label created", False)):
            event = row_of(tracker(trackingDetails=[{**SCAN, **extra}]))["events"][0]
            self.assertEqual((event["description"], event["movement"]), (words, moved))

    def test_the_latest_unreadable_scan_makes_the_row_say_so(self):
        rows, source, _ = self.workspace(tracker(trackingDetails=[SCAN, {**SCAN, "createdAt": "2026-10-04T10:00:00Z", "message": {"a": MARK}}]))
        self.assertEqual((rows[0]["last_movement_at"], rows[0]["unread"], source["unread"]),
                         ("2026-10-02T10:00:00+00:00", ["scans"], {"rows": 1, "kinds": ["scans"]}))

    def test_a_label_date_that_cannot_be_read_is_not_replaced(self):
        before = "2025-12-16T15:00:00Z"
        for bad in (*({"createdAt": bad} for bad in BAD_DATE), *BAD_LIST[2:], [MARK]):
            with self.subTest(label=bad):
                shipment = raw(createdAt=before, packages=[{**parcel(sent("muravai")), "shippingLabel": bad}])
                rows, source, _ = self.workspace(shipment)
                self.assertEqual([(r["label_created_at"], r["unread"]) for r in rows], [(None, ["dates"])], "not left out as an old order")
                self.assertEqual(source["left_out"], 0)
        for bad in BAD_DATE:
            row = row_of(raw(createdAt=bad, packages=[parcel(sent("muravai")) | {"shippingLabel": None}]))
            self.assertEqual((row["label_created_at"], row["unread"]), (None, ["dates"]), bad)
        kept = row_of(raw(packages=[parcel(sent("muravai")) | {"shippingLabel": None}]))
        self.assertEqual((kept["label_created_at"], kept["unread"]), ("2026-10-01T10:00:00+00:00", []))

    def test_a_last_received_date_that_cannot_be_read_is_never_a_complete_read(self):
        good, future = "2026-10-03T10:00:00Z", "2999-01-01T00:00:00Z"
        for value, shown, marks in ((good, "2026-10-03T10:00:00+00:00", []), (None, None, []), ("", None, []), (future, None, []),
                                    *((bad, None, ["dates"]) for bad in BAD_DATE)):
            with self.subTest(updated=value):
                rows, source, everywhere = self.workspace(raw(updatedAt=value))
                self.assertEqual((rows[0]["last_received_at"], rows[0]["unread"], source["unread"]),
                                 (shown, marks, {"rows": len(marks), "kinds": marks}))
                self.assertEqual(ssk_source._snapshots["muravai"][1]["unread"], source["unread"])
                self.assertEqual(rows[0]["label_created_at"], "2026-10-01T10:00:00+00:00", "the other dates stay")
                self.assertNotIn(MARK, everywhere)
        self.assertEqual(self.workspace(raw())[0][0]["unread"], [], "missing altogether")


class RepeatTests(Whole):
    """One shipment sent more than once in a read: what any copy leaves in doubt stays in doubt, whichever came last."""
    OTHER = {"name": "#2002"}

    def reads(self, one, two):
        """Every way the two copies can arrive."""
        for name, (a, b) in {"in order": (one, two), "reversed": (two, one)}.items():
            yield f"one page, {name}", {"in-transit": [[a, b]]}
            yield f"two pages, {name}", {"in-transit": [[a], [b]]}
            yield f"three copies, {name}", {"in-transit": [[a, b], [a]]}
            yield f"two statuses, {name}", {"in-transit": [[a]], "failure": [[{**b, "tracker": {**b["tracker"], "status": "failure"}}]]}

    def one(self, pages, **kw):
        """The combined row, without the tracking status (which may move on between two reads), and the store."""
        answer, everywhere = self.visit("/api/workspace", pages, **kw)
        self.assertNotIn(MARK, everywhere)
        body = answer.get_json()
        rows, source = body["shipments"], next(s for s in body["sources"] if s["client_id"] == "muravai")
        self.assertEqual((len(rows), source["shipments"]), (1, 1), "one shipment, never a split")
        self.assertEqual(ssk_source._snapshots["muravai"][1]["unread"], source["unread"])
        return rows[0], source

    def test_a_value_unreadable_in_one_copy_stays_unreadable(self):
        for kind, bad in {"order": raw(order={"name": {"a": MARK}}), "void": raw(voidStatus=[MARK]), "scans": tracker(trackingDetails=[MARK]),
                          "dates": raw(updatedAt=MARK)}.items():
            for name, pages in self.reads(raw(), bad):
                with self.subTest(kind=kind, read=name):
                    row, source = self.one(pages)
                    self.assertEqual((row["ssk_id"], row["unread"], source["unread"]), ("s1", [kind], {"rows": 1, "kinds": [kind]}))
                    if kind == "order":
                        self.assertIsNone(row["order_number"])
                    if kind == "void":
                        self.assertEqual(row["carrier_status"], "unknown")

    def test_two_different_readable_answers_are_in_doubt_too(self):
        for kind, other in {"order": raw(order=self.OTHER), "no order": raw(order=None), "void": raw(voidStatus="voided"),
                            "dates": raw(packages=[{**parcel(sent("muravai")), "shippingLabel": {"createdAt": "2025-12-01T10:00:00Z"}}])}.items():
            for name, pages in self.reads(raw(), other):
                with self.subTest(kind=kind, read=name):
                    row, source = self.one(pages)
                    self.assertEqual((row["unread"], source["left_out"]), ([kind.split()[-1]], 0))
                    self.assertEqual({"order": row["order_number"], "void": row["carrier_status"], "dates": row["label_created_at"]}[kind.split()[-1]],
                                     "unknown" if kind == "void" else None)

    def test_the_combined_row_does_not_depend_on_which_copy_came_first(self):
        for other in (raw(order=[1], voidStatus=[1], updatedAt=5), raw(packages=[]), raw(packages=[parcel(sent("muravai", 2))]),
                      raw(updatedAt="2026-10-05T10:00:00Z")):
            one, two = (self.one({"in-transit": [list(page)]})[0] for page in ((raw(), other), (other, raw())))
            self.assertEqual(one, two)

    def test_the_last_received_date_is_the_latest_one_and_only_if_every_copy_has_it(self):
        early, late = raw(updatedAt="2026-10-03T10:00:00Z"), raw(updatedAt="2026-10-05T10:00:00Z")
        for one, two, shown in ((early, late, "2026-10-05T10:00:00+00:00"), (early, raw(), None), (early, raw(updatedAt=5), None)):
            for name, pages in self.reads(one, two):
                self.assertEqual(self.one(pages)[0]["last_received_at"], shown, name)

    def test_a_package_that_only_one_copy_could_not_list_is_not_forgotten(self):
        for name, pages in self.reads(raw(), raw(packages=[parcel(sent("muravai")), {"lineItems": []}])):
            row, _ = self.one(pages)
            self.assertEqual((row["items_truncated"], [i["qty"] for i in row["items"]]), (True, [1]), name)

    def test_contents_unreadable_or_different_in_one_copy_have_no_number(self):
        self.assertEqual([i["qty"] for i in self.one({"in-transit": [[raw(), raw()]]})[0]["items"]], [1])
        for other in ([parcel({**sent("muravai"), "quantity": {"a": MARK}})], [parcel(sent("muravai", 2))], [parcel({**sent("muravai"), "quantity": -1})], [], {"a": MARK}):
            for name, pages in self.reads(raw(), raw(packages=other)):
                with self.subTest(other=other, read=name):
                    row, source = self.one(pages)
                    self.assertEqual((row["items_truncated"], [i["qty"] for i in row["items"]], row["unread"]), (True, [None], []))

    def test_an_order_check_never_depends_on_which_copy_came_first(self):
        node = order_node(listed(ordered("muravai")))
        second = lambda **extra: raw("s2", **{"order": self.OTHER, **extra})
        cases = {"another shipment's order": (second(), second(order={"name": {"a": MARK}})), "another shipment's two orders": (second(), second(order={"name": "#1001"})),
                 "another shipment's void": (second(), second(voidStatus={"a": MARK})), "its own contents": (raw(), raw(packages=[])),
                 "its own quantity": (raw(), raw(packages=[parcel(sent("muravai", 2))])), "its own void": (raw(), raw(voidStatus={"a": MARK}))}
        for case, (one, two) in cases.items():
            for name, pages in self.reads(one, two):
                with self.subTest(case=case, read=name):
                    pages = {**pages, "pre-transit": [[{**raw(), "tracker": {"status": "pre-transit"}}]]} if one["id"] == "s2" else pages
                    answer, everywhere = self.visit("/api/shopify/order?client_id=muravai&shipment=s1", pages, nodes=[node])
                    self.assertEqual((answer.status_code, answer.get_json().get("flags")), (200, ["items_unverified"]))
                    self.assertNotIn(MARK, everywhere)
        for name, pages in self.reads(raw(), raw(order={"name": [MARK]})):
            answer, _ = self.visit("/api/shopify/order?client_id=muravai&shipment=s1", pages, nodes=[node])
            self.assertEqual((answer.status_code, self.shopify_calls), (422, []), name)
        answer, _ = self.visit("/api/shopify/order?client_id=muravai&shipment=s1", {"in-transit": [[raw(), second()], [second(), raw()]]}, nodes=[node])
        self.assertEqual(answer.get_json()["flags"], [], "ordinary repeats are still compared")

    def test_an_order_in_doubt_is_never_looked_up(self):
        early = OrderLookupTests.EARLY
        mine = lambda **extra: raw(createdAt=early, packages=[{**parcel(sent("muravai")), "shippingLabel": {"createdAt": early}}], **extra)
        old = {name: [{"name": name, "orderDate": "2025-12-27T15:00:00Z"}] for name in ("#1001", "#2002")}
        for other in (mine(order={"name": [MARK]}), mine(order=self.OTHER)):
            for name, pages in self.reads(mine(), other):
                with self.subTest(read=name):
                    _, source = self.one(pages, orders=old)
                    self.assertEqual(([u for u, _, _ in self.sent if u.endswith("/orders")], source["left_out"], source["order_date_unknown"]), ([], 0, 1))

    def test_a_clean_read_clears_it_and_other_clients_are_not_affected(self):
        with patch("ssk_source.SHIPMENT_CACHE_SECONDS", 0), patch("ssk_source.REFRESH_SECONDS", 0):
            row, _ = self.one({"in-transit": [[raw(voidStatus=[1]), raw()]]})
            self.assertEqual(row["unread"], ["void"])
            answer, _ = self.visit("/api/workspace", {"in-transit": [[raw(), raw()]]}, fresh=False)
        self.assertEqual(answer.get_json()["shipments"][0]["unread"], [])
        answer, _ = self.visit("/api/workspace", {"in-transit": [[raw(voidStatus=[1]), raw()]]})
        self.assertEqual({s["unread"]["rows"] for s in answer.get_json()["sources"] if s["client_id"] != "muravai" and "unread" in s}, {0})


class OrderLookupTests(Whole):
    EARLY = "2026-01-03T15:00:00Z"

    def early(self, sid="s1", **extra):
        return raw(sid, createdAt=self.EARLY, packages=[{**parcel(sent("muravai")), "shippingLabel": {"createdAt": self.EARLY}}], **extra)

    def looked_up(self):
        return [params["search"] for url, params, _ in self.sent if url.endswith("/orders")]

    def test_no_lookup_without_a_shipment_id_or_a_readable_order_number(self):
        old = [{"name": "#1001", "orderDate": "2025-12-27T15:00:00Z"}]
        self.workspace(self.early(), orders={"#1001": old})
        self.assertEqual(self.looked_up(), ["#1001"])
        for shipment in (*(self.early(bad) for bad in (None, *BAD_ID)), *(self.early(order={"name": bad}) for bad in BAD_ORDER)):
            with self.subTest(sid=shipment["id"], order=shipment["order"]):
                rows, source, _ = self.workspace(shipment, orders={"#1001": old})
                self.assertEqual((self.looked_up(), len(rows), source["left_out"], source["order_date_unknown"]), ([], 1, 0, 1))
        rows, _, _ = self.workspace(self.early(7), self.early("7"), orders={"#1001": old})
        self.assertEqual((self.looked_up(), len(rows)), ([], 2))

    def test_an_order_date_that_cannot_be_read_never_leaves_a_shipment_out(self):
        old = "2025-12-27T15:00:00Z"
        for order in ({"orderDate": old}, {"orderDate": None, "createdAt": old}, {"orderDate": "", "createdAt": old}, {"createdAt": old}):
            rows, source, _ = self.workspace(self.early(), orders={"#1001": [{"name": "#1001", **order}]})
            self.assertEqual((rows, source["left_out"]), ([], 1), order)
        for order in (*({"orderDate": bad, "createdAt": old} for bad in BAD_DATE), *({"createdAt": bad} for bad in BAD_DATE), {}):
            with self.subTest(order=order):
                rows, source, everywhere = self.workspace(self.early(), orders={"#1001": [{"name": "#1001", **order}]})
                self.assertEqual((len(rows), source["left_out"], source["order_date_unknown"]), (1, 0, 1))
                self.assertNotIn(MARK, everywhere)

    def test_an_order_that_cannot_be_read_could_be_a_second_match(self):
        good = {"name": "#1001", "orderDate": "2025-12-27T15:00:00Z"}
        for bad in (*({"name": bad} for bad in BAD_ORDER), None, 5, [], "x"):
            for found in ([good, bad], [bad, good]):
                with self.subTest(found=found):
                    rows, source, _ = self.workspace(self.early(), orders={"#1001": found})
                    self.assertEqual((len(rows), source["order_date_unknown"]), (1, 1))
        rows, _, _ = self.workspace(self.early(), orders={"#1001": [good, {"name": "#10011"}, {"name": None}]})
        self.assertEqual(rows, [])

    def test_a_label_from_before_the_queue_start_is_still_left_out(self):
        for sid in ("s1", None):
            shipment = raw(sid, packages=[{**parcel(sent("muravai")), "shippingLabel": {"createdAt": "2025-12-16T15:00:00Z"}}])
            rows, source, _ = self.workspace(shipment)
            self.assertEqual((rows, source["left_out"]), ([], 1))

    def test_a_hand_made_order_check_is_refused_without_asking_shopify(self):
        for bad in BAD_ORDER:
            with self.subTest(order=bad):
                answer, _ = self.order("s1", raw(order={"name": bad}))
                self.assertEqual((answer.status_code, self.shopify_calls), (422, []))
                self.assertIn("could not be read", answer.get_json()["error"])
        for bad in (None, *BAD_ID):
            for asked in ("None", "null", "", "id", "0", "s1", "%00"):
                with self.subTest(sid=bad, asked=asked):
                    answer, _ = self.order(asked, raw(bad))
                    self.assertIn(answer.status_code, (400, 404))
                    self.assertEqual(self.shopify_calls, [])
        answer, _ = self.order("s1", raw(order=None))
        self.assertEqual((answer.status_code, answer.get_json()["flags"], self.shopify_calls), (200, ["unlinked"], []))


class OrderCheckTests(Whole):
    OTHER = {"name": "#2002"}

    def flags(self, *shipments, **order):
        node = {**order_node(listed(ordered("muravai"))), **order}
        answer, _ = self.order("s1", *shipments, nodes=[node])
        self.assertEqual(answer.status_code, 200, answer.get_json())
        return answer.get_json()["flags"]

    def test_one_unreadable_shipment_makes_that_clients_items_unverified(self):
        self.assertEqual(self.flags(raw(), raw("s2", order=self.OTHER)), [])
        for name, other in {"no id": raw(None, order=self.OTHER), "bad id": raw([1], order=self.OTHER), "bad order": raw("s2", order={"name": [1]}),
                            "bad void": raw("s2", order=self.OTHER, voidStatus={"a": 1})}.items():
            with self.subTest(case=name):
                self.assertEqual(self.flags(raw(), other), ["items_unverified"])
                self.assertEqual(self.flags(other, raw(), displayFinancialStatus="REFUNDED"), ["refunded", "items_unverified"])
        self.assertEqual(self.flags(raw(voidStatus=[1])), ["items_unverified"])

    def test_scans_and_dates_do_not_change_the_item_check(self):
        self.assertEqual(self.flags(raw(), raw("s2", order=self.OTHER, tracker={"status": "in-transit", "trackingDetails": 5})), [])

    def test_no_split_shipment_is_invented(self):
        for other in (raw(None), raw("s2", voidStatus=[1])):  # the same parcel twice, or a label that may be void
            self.assertEqual(self.flags(raw(), other), ["items_unverified"])
        self.assertEqual(self.flags(raw(voidStatus=[1]), raw("s2")), ["items_unverified"])
        self.assertEqual(self.flags(raw(), raw("s2")), ["items_unverified", "several_shipments"])

    def test_the_next_clean_read_clears_it(self):
        self.assertEqual(self.flags(raw(), raw(None)), ["items_unverified"])
        self.assertEqual(self.flags(raw(), raw("s2", order=self.OTHER)), [])

    def test_the_reason_names_it(self):
        self.assertIn("could not be read", order_check.FLAG_TEXT["items_unverified"])


NOW = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)
D18 = date(2026, 12, 18)
PV = ("Capsules", "CAP-MAGNESIUM-360")
UNSET = object()


def sold(sid=1, **extra):
    return {"id": sid, "createdAt": "2026-12-18T15:00:00Z", "trackingCode": f"TRK{sid}", "voidStatus": None, "order": {"name": f"#{sid}"},
            "tracker": {"status": "in_transit"}, "packages": [{"lineItems": [line()]}], **extra}


def line(quantity=1, name=PV[0], sku=PV[1], title=UNSET):
    return {"quantity": quantity, "productVariant": {"sku": sku, "product": {"name": name}, **({} if title is UNSET else {"title": title})}}


class UsageTests(Whole):
    RULES = client_rules.package("puravita")

    def read(self, windows, fresh=True):
        """(result or error code, everything a marker could leak into). `windows`: {day: [shipments]}."""
        if fresh:
            ssk_sales._windows.clear()
        ssk_sales._snapshots.clear()

        def get(url, params=None, headers=None, timeout=None):
            return FakeResponse(200, {"data": windows.get(date.fromisoformat(params["dateRange[from]"]), []), "hasMore": False})
        with patch.dict("os.environ", KEYS, clear=True), patch("ssk_source.requests.get", get), self.assertLogs(level="DEBUG") as logs, \
                patch("ssk_sales._spawn", run_now), patch("ssk_sales.datetime", wraps=datetime) as clock:
            clock.now.return_value, clock.combine = NOW, datetime.combine
            logging.getLogger("test").debug("so that there is always one line")
            ssk_sales._refresh("puravita", date(2026, 12, 17), self.RULES.organization)
            try:
                out = ssk_sales.snapshot("puravita", date(2026, 12, 17), self.RULES.organization)
            except ssk_source.SourceError as error:
                out = error.code
                self.assertTrue(ssk_sales.message(out))
        return out, repr((ssk_sales._windows, ssk_sales._snapshots, logs.output, out))

    def test_ordinary_usage(self):
        out, _ = self.read({D18: [sold(1), sold(2, voidStatus="voided"), sold("a3", order=None, trackingCode=None, tracker=None)]})
        day = eod.build_eod(out["rows"], self.RULES)[D18]
        self.assertEqual((len(out["covered"]), day.usage["PVT001"], day.voided_excluded, day.held), (4, 2, 1, []))

    def bad_shipments(self):
        for bad in (None, "", *BAD_ID):
            yield "id", sold(bad)
        for bad in (*({"name": bad} for bad in BAD_ORDER), [], [MARK], "", MARK, 0, 5, False):
            yield "order", sold(order=bad)
        for bad in BAD_TRACKING:
            yield "tracking", sold(trackingCode=bad)
            yield "second tracking", sold(trackingCode=None, tracker={"trackingCode": bad})
        for bad in ([], [MARK], "", MARK, 0, 5, False):
            yield "tracker", sold(tracker=bad)
        for bad in BAD_TEXT:
            yield "status", sold(tracker={"status": bad})
        for bad in BAD_VOID:
            yield "void", sold(voidStatus=bad)
        for bad in (*BAD_DATE, None):
            yield "created", sold(createdAt=bad)

    def test_a_shipment_that_cannot_be_placed_refuses_the_whole_read(self):
        for place, bad in self.bad_shipments():
            for day in ([sold(9), bad], [bad, sold(9)]):
                with self.subTest(place=place, bad=bad):
                    out, everywhere = self.read({D18: day})
                    self.assertEqual(out, "read_failed" if place == "created" else "shipment_unreadable")
                    self.assertNotIn(MARK, everywhere)

    def test_a_number_and_the_same_text_in_any_two_windows_refuse_the_read(self):
        for first, second in ((7, "7"), ("7", 7)):
            for later in (D18, D18 + timedelta(days=1), D18 + timedelta(days=2)):
                with self.subTest(first=first, later=later):
                    windows = {D18: [sold(first)]}
                    windows[later] = [*windows.get(later, []), sold(second, createdAt=f"{later}T15:00:00Z", trackingCode="OTHER")]
                    self.assertEqual(self.read(windows)[0], "shipment_unreadable")
        self.assertEqual(self.read({D18: [sold(7)]})[0]["rows"][0]["Tracking Code"], "TRK7")
        self.assertEqual(self.read({D18: [sold(7)], D18 + timedelta(days=1): [sold("7")]}, fresh=False)[0]["rows"][0]["Tracking Code"], "TRK7",
                         "windows already read stay as they were")

    def test_a_cached_window_is_checked_against_a_new_one(self):
        self.read({D18: [sold(7)]})
        del ssk_sales._windows[("puravita", D18 + timedelta(days=1))]
        self.assertEqual(self.read({D18 + timedelta(days=1): [sold("7")]}, fresh=False)[0], "shipment_unreadable")

    def test_a_proven_repeat_counts_once(self):
        for sid in (7, "s1"):
            out, _ = self.read({D18: [sold(sid), sold(sid)], D18 + timedelta(days=1): [sold(sid)]})
            self.assertEqual(len(out["rows"]), 1)

    def held_day(self, out):
        day = eod.build_eod(out["rows"], self.RULES)[D18]
        return bool(day.held), day.usage, day.total_units

    def repeats(self, one, two):
        """Every way two copies of one shipment can arrive: in one window, or in two that overlap."""
        for a, b in ((one, two), (two, one)):
            yield True, {D18: [a, b]}
            yield True, {D18: [a, b, a]}
            yield False, {D18: [a], D18 + timedelta(days=1): [b]}

    def test_contents_that_differ_between_two_copies_hold_the_day(self):
        others = [{"lineItems": [line({"a": MARK})]}], [{"lineItems": [line(2)]}], [{"lineItems": [line(-1)]}], [{"lineItems": [line(name=[MARK])]}], [], None, {"a": MARK}
        for packages in others:
            for _, windows in self.repeats(sold(1), sold(1, packages=packages)):
                with self.subTest(packages=packages, windows=windows):
                    out, everywhere = self.read(windows)
                    self.assertEqual((len(out["rows"]), *self.held_day(out)), (1, True, None, None))
                    self.assertNotIn(MARK, everywhere)
        two = [{"lineItems": [line(), line(2, "Other", "X-1")]}], [{"lineItems": [line(2, "Other", "X-1"), line()]}]
        out, _ = self.read({D18: [sold(1, packages=two[0]), sold(1, packages=two[1])]})
        self.assertNotIn("two different", out["rows"][0]["Items"], "the same items in another order are the same contents")

    def test_a_cached_window_keeps_its_doubt_until_it_is_read_again(self):
        bad, after = sold(1, packages=[{"lineItems": [line({"a": MARK})]}]), D18 + timedelta(days=1)
        for first, second in ((D18, after), (after, D18)):
            self.read({first: [bad], second: [sold(1)]})
            del ssk_sales._windows[("puravita", second)]
            self.assertTrue(self.held_day(self.read({second: [sold(1)]}, fresh=False)[0])[0])
            del ssk_sales._windows[("puravita", first)]
            out, _ = self.read({first: [sold(1)]}, fresh=False)
            self.assertEqual((self.held_day(out)[0], self.held_day(out)[1]["PVT001"]), (False, 1), "a new clean read clears it")

    def test_one_answer_that_contradicts_itself_refuses_the_read(self):
        for other in (sold(1, voidStatus="voided"), sold(1, order={"name": "#2"}), sold(1, trackingCode="T2"), sold(1, createdAt="2026-12-19T15:00:00Z")):
            for one_window, windows in self.repeats(sold(1), other):
                if one_window or other["createdAt"] != sold()["createdAt"]:
                    with self.subTest(other=other, windows=windows):
                        self.assertEqual(self.read(windows)[0], "shipment_unreadable")

    def test_a_label_voided_between_two_reads_follows_the_newer_read(self):
        void, after = sold(1, voidStatus="voided"), D18 + timedelta(days=1)
        for older, newer in ((D18, after), (after, D18)):
            for first, last, voided in ((sold(1), void, 1), (void, sold(1), 0)):
                with self.subTest(older=older, voided=voided):
                    self.read({older: [first], newer: [first]})
                    del ssk_sales._windows[("puravita", newer)]
                    out, _ = self.read({newer: [last]}, fresh=False)
                    self.assertEqual(eod.build_eod(out["rows"], self.RULES)[D18].voided_excluded, voided)

    def balances(self, *pages, headers=AUTH):
        """The signed-in balances answer, with ShipSidekick as the usage source and an empty Sheet; and the requests sent."""
        ledger_sources._cache.clear()
        self.addCleanup(ledger_sources._cache.clear)
        reader, requests = ledger_sources.SheetReader.__new__(ledger_sources.SheetReader), []
        reader.approved_records = lambda wanted: ([], [], [], [])
        reader.daily_sales = lambda numbered=False: ([], [])
        at = datetime.now(timezone.utc) - timedelta(days=2)

        def get(url, params=None, headers=None, timeout=None):
            requests.append(params)
            first_day = date.fromisoformat(params["dateRange[from]"])
            mine = pages if first_day == at.date() else [[]]
            return FakeResponse(200, {"data": [{**s, "createdAt": at.isoformat()} for s in mine[params["page"] - 1]], "hasMore": params["page"] < len(mine)})
        ssk_sales._windows.clear()
        ssk_sales._snapshots.clear()
        env = {**ENV, "INVENTORY_LEDGER_ENABLED": "true", "INVENTORY_SALES_SOURCE_JSON": '{"puravita": "ssk"}'}
        with patch.dict("os.environ", env, clear=True), patch("ssk_source.requests.get", get), patch("ssk_sales._spawn", run_now), \
                patch("app.ledger_enabled", return_value=True), patch("ledger_sources.SheetReader", return_value=reader), \
                patch("app.calculate_clients", lambda ids: [ledger_sources.calculate_client(i, "sheet", {}) for i in ids]), \
                self.assertLogs(level="DEBUG") as logs:
            logging.getLogger("test").debug("so that there is always one line")
            for _ in range(2):  # the first answer only says that usage is loading
                answer = app.test_client().get("/api/inventory/calculated?client_id=puravita", headers=headers)
        self.assertNotIn(MARK, answer.get_data(as_text=True) + repr((logs.output, requests, ssk_sales._windows, ssk_sales._snapshots, ledger_sources._cache)))
        return answer, requests

    def test_the_signed_in_balances_show_no_number_after_a_refusal_or_a_held_day(self):
        good = self.balances([sold(1)])[0].get_json()["clients"][0]
        self.assertEqual((good["latest_eod"]["total_units"], good["latest_eod"]["held"]), (1, False))
        for bad in (sold({"a": MARK}), sold(2, order=[MARK]), sold(2, voidStatus={MARK: 1}), sold(2, trackingCode=[MARK]), sold("1")):
            for pages in ([[sold(1), bad]], [[sold(1)], [bad]]):
                with self.subTest(bad=bad, pages=len(pages)):
                    client = self.balances(*pages)[0].get_json()["clients"][0]
                    self.assertEqual((client["error_code"], set(client)), ("sales_shipment_unreadable", {"client_id", "error_code", "sales_source", "error"}))
                    self.assertIn("could not be read", client["error"])
        for packages in ([MARK], {MARK: 1}, [{"lineItems": [line(name={"a": MARK})]}], [{"lineItems": [line(MARK)]}]):
            with self.subTest(packages=packages):
                latest = self.balances([sold(1), sold(2, packages=packages)])[0].get_json()["clients"][0]["latest_eod"]
                self.assertEqual((latest["held"], latest["total_units"], latest["usage"]), (True, None, None))
        unsure = sold(1, packages=[{"lineItems": [line({"a": MARK})]}])
        for pages in ([[sold(1), unsure]], [[unsure, sold(1)]], [[sold(1)], [unsure]], [[unsure], [sold(1)]]):
            with self.subTest(pages=pages):
                latest = self.balances(*pages)[0].get_json()["clients"][0]["latest_eod"]
                self.assertEqual((latest["held"], latest["total_units"], latest["usage"]), (True, None, None))
        answer, requests = self.balances([sold(1)], headers={})
        self.assertEqual((answer.status_code, requests), (401, []))

    def test_a_refusal_replaces_an_earlier_good_answer(self):
        self.assertEqual(len(self.read({D18: [sold(1)]})[0]["rows"]), 1)
        self.assertEqual(self.read({D18: [sold(1), sold([1])]})[0], "shipment_unreadable")

    def held(self, packages, client="puravita"):
        rules = client_rules.package(client)
        rows = [ssk_sales.to_sales_row(s, rules.organization) for s in (sold(1), sold(2, packages=packages))]
        self.assertNotIn(MARK, repr(rows))
        day = eod.build_eod(rows, rules)[D18]
        self.assertEqual((day.usage, day.usage_by_origin, day.total_units), (None, None, None))
        self.assertTrue(day.held)
        self.assertNotIn(MARK, repr(day) + eod.eod_message(day) + eod.audit_statement(day))
        return rows[1]["Items"]

    def test_an_item_that_is_not_text_holds_the_day_with_fixed_words(self):
        words = "0x Item that can't be read exactly: name or code is not text"
        for bad in BAD_TEXT:
            for name, item in {"name": line(name=bad), "name over a title": line(name=bad, title="Capsules"), "code": line(sku=bad),
                               "title": line(name=None, title=bad), "title after a blank name": line(name="", title=bad)}.items():
                with self.subTest(place=name, bad=bad):
                    self.assertEqual(self.held([{"lineItems": [item]}]), words)
                    self.assertEqual(self.held([{"lineItems": [line(), item]}]).count("0x "), 1)

    def test_a_quantity_that_is_not_a_whole_number_holds_the_day_with_fixed_words(self):
        for bad in (*NOT_TEXT, "2", MARK):
            with self.subTest(bad=bad):
                self.assertEqual(self.held([{"lineItems": [line(bad)]}]), "0x Item that can't be read exactly: quantity is not a whole number")
        for unusual in (None, 0, -1):
            self.assertTrue(self.held([{"lineItems": [line(unusual)]}]))

    def test_contents_of_the_wrong_kind_hold_the_day(self):
        words = "0x Item that can't be read exactly: contents are not in the expected form"
        good, item = {"lineItems": [line()]}, {"quantity": 1}
        cases = {**{f"packages {bad!r}": bad for bad in BAD_LIST}, **{f"package {bad!r}": [good, bad] for bad in (None, 5, "", "x", [], [MARK])},
                 **{f"lines {bad!r}": [good, {"lineItems": bad}] for bad in BAD_LIST},
                 **{f"line {bad!r}": [good, {"lineItems": [line(), bad]}] for bad in (None, 5, "", "x", [], [MARK])},
                 **{f"variant {bad!r}": [good, {"lineItems": [{**item, "productVariant": bad}]}] for bad in ([], [MARK], "", MARK, 0, False)},
                 **{f"product {bad!r}": [good, {"lineItems": [{**item, "productVariant": {"sku": PV[1], "title": "Capsules", "product": bad}}]}]
                    for bad in ([], [MARK], "", MARK, 0, False)}}
        for name, packages in cases.items():
            for client in ("puravita", "muravai"):
                with self.subTest(case=name, client=client):
                    self.assertIn(words, self.held(packages, client))

    def test_missing_contents_are_as_before(self):
        for packages in (None, []):
            self.assertEqual(self.held(packages), "")
        for lines in (None, []):
            self.assertEqual(self.held([{"lineItems": lines}]), "0x Package with no items listed")
        row = ssk_sales.to_sales_row(sold(packages=[{"lineItems": [line(2, name=None, title="Capsules"), line(1, name=None)]}]), "PuraVita")
        self.assertEqual(row["Items"], f"2x Capsules ({PV[1]}); 1x Unnamed item ({PV[1]})")

    def test_a_shared_item_line_never_writes_what_is_not_text(self):
        for bad in BAD_TEXT:
            for pair in ((bad, "x"), ("x", bad), (bad, bad)):
                self.assertEqual(item_lines.line(1, *pair), "0x Item that can't be read exactly: name or code is not text")
        self.assertEqual(item_lines.line(1, "A;B", "x"), "0x Item that can't be read exactly: A B x")


if __name__ == "__main__":
    unittest.main()
