"""#132 part B: a badly formed Shopify or ShipSidekick stock value is never stored, shown, logged or sent back, and never
makes an order "not found", a total or a stock number that looks complete.

Made-up answers go through the real adapters, caches and signed-in pages; only the network calls are replaced."""
import json
import logging
import time
import unittest
from datetime import datetime
from unittest.mock import patch

import client_rules
import daily_orders
import registry
import source_values
import shopify_source
import ssk_source
import test_daily_orders as daily
import test_order_check as shopify
import test_shipment_values as part_a
from app import app
from test_order_contents import SCOPES, listed, ordered
from test_shopify import node as variant_node

MARK, WRAPPED, NOT_TEXT, BAD_TEXT, BAD_NUMBER, AUTH = (getattr(part_a, n) for n in ("MARK", "WRAPPED", "NOT_TEXT", "BAD_TEXT", "BAD_NUMBER", "AUTH"))
ENV = {**part_a.ENV, **{k: v for k, v in daily.EndpointTests.ENV.items() if k.startswith(("INVENTORY", "SHOPIFY"))}}
LAST = {"hasNextPage": False, "endCursor": None}
CURSOR = "eyJsYXN0X2lkIjoxfQ=="
NEXT = {"hasNextPage": True, "endCursor": CURSOR}
BAD_CURSOR = (*NOT_TEXT, None, "", 0, 7, "a b", " a", "a\n", "x" * 4001)
BAD_ID = (*NOT_TEXT, None, "", 0, 7, "gid 1", "gid\n", "x" * 201)
BAD_OBJECT = ([], [MARK], "", MARK, 0, 5, False, True)
BAD_LIST = ({}, {MARK: 1}, "", MARK, 0, 5, False, True)
BAD_DATE = (*part_a.BAD_DATE, "2026-10-01T10:00:00")  # a time without a zone has no certain day
BAD_FLAG = (*WRAPPED, {}, [], 0, 1, "", "true", MARK)
DAY = daily.DAY
SEP1 = daily.SEP1
UNREADABLE, STOCK_UNREADABLE = (source.ERRORS.get("unreadable", "(no such error yet)") for source in (shopify_source, ssk_source))


def order(name="#1001", **extra):
    return {"id": "gid://shopify/Order/1", "name": name, "createdAt": SEP1, "cancelledAt": None, "test": False,
            "displayFinancialStatus": "PAID", "displayFulfillmentStatus": "FULFILLED", "lineItems": listed(ordered("muravai")), **extra}


def page(*nodes, info=LAST):
    return {"nodes": list(nodes), "pageInfo": info}


def refused_pages(good, **unused):
    """Every badly formed connection, alone and after a good page."""
    for bad in (None, *BAD_OBJECT):
        yield "connection", bad
    for bad in (None, *BAD_LIST, *([good, row] for row in (None, *BAD_OBJECT))):
        yield "rows", {"nodes": bad, "pageInfo": LAST}
    for bad in (None, *BAD_OBJECT, {}, *({"hasNextPage": flag, "endCursor": CURSOR} for flag in (None, *BAD_FLAG))):
        yield "pageInfo", {"nodes": [good], "pageInfo": bad}
    for bad in BAD_CURSOR:
        yield "cursor", {"nodes": [good], "pageInfo": {"hasNextPage": True, "endCursor": bad}}


class Fake:
    """Shopify and ShipSidekick stock. `pages` answers the paged query; `extra` the two optional order reads."""

    def __init__(self, pages=(), scopes=SCOPES, extra=None, levels=()):
        self.pages, self.scopes, self.extra, self.levels, self.calls, self.next = list(pages), scopes, extra or {}, levels, [], 0

    def post(self, url, json=None, headers=None, timeout=None, data=None):
        self.calls.append(json)
        query = json["query"]
        if query == shopify_source.SCOPES_QUERY:
            handles = self.scopes if not isinstance(self.scopes, (list, tuple)) else [{"handle": s} for s in self.scopes]
            return shopify.Resp({"data": {"currentAppInstallation": {"accessScopes": handles}}})
        if query in (shopify_source.ORDER_FULFILLMENTS_QUERY, shopify_source.ORDER_ADDRESS_QUERY):
            default = {"fulfillments": [{"status": "SUCCESS", "requiresShipping": True, "trackingInfo": [{"number": "T1"}]}]} \
                if query == shopify_source.ORDER_FULFILLMENTS_QUERY else {"shippingAddress": shopify.ADDRESS}
            answer = self.extra.get(query, {"data": {"order": default}})
            return shopify.Resp(answer)
        self.next = 0 if json["variables"]["after"] is None else self.next + 1
        name = "productVariants" if query == shopify_source.VARIANTS_QUERY else "orders"
        return shopify.Resp({"data": {name: self.pages[self.next]}})

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(params)
        if url.endswith("/inventory/levels"):
            rows = self.levels[params["page"] - 1] if headers["X-SSK-Client"] == "muravai" else []
            return part_a.FakeResponse(200, {"data": rows, "hasMore": params["page"] < len(self.levels)})
        rows = [part_a.raw()] if params["trackingStatus"] == "in-transit" and headers["X-SSK-Client"] == "muravai" else []
        return part_a.FakeResponse(200, {"data": rows, "hasMore": False})

    def asked(self, query):
        return [c for c in self.calls if (c or {}).get("query") == query]


class Site(unittest.TestCase):
    CACHES = (shopify_source._cache, ssk_source._cache, ssk_source._shipment_cache, ssk_source._snapshots, ssk_source._order_dates, daily_orders._jobs)

    def setUp(self):
        for cache in self.CACHES:
            cache.clear()
            self.addCleanup(cache.clear)

    def visit(self, path, fake, headers=AUTH, labels=(), fresh=True):
        """(answer, body). A marker may be in none of: the answer, the caches, the requests and the logs."""
        if fresh:
            for cache in self.CACHES:
                cache.clear()
        reader = type("Reader", (), {"__init__": lambda *a: None, "daily_sales": lambda self: list(labels)})
        with patch.dict("os.environ", ENV, clear=True), patch("shopify_source.requests.post", fake.post), patch("ssk_source.requests.get", fake.get), \
                patch("ledger_sources.SheetReader", reader), patch("inventory.read_dashboards", return_value=[{"error": "not read"}]), \
                patch("inventory.source_config", return_value=({"muravai": "m" * 30}, {})), patch("app.datetime", wraps=datetime) as clock, \
                self.assertLogs(level="DEBUG") as logs:
            clock.now.side_effect = lambda zone=None: datetime(2026, 9, 5, 12, tzinfo=zone)  # the page only opens the last year
            logging.getLogger("test").debug("so that there is always one line")
            answer = app.test_client().get(path, headers=headers)
            while any(job["status"] == "running" for job in daily_orders._jobs.values()):
                time.sleep(0.0005)
            if answer.status_code == 202:
                answer = app.test_client().get(path, headers=headers)
        text = answer.get_data(as_text=True)
        everywhere = text + repr((self.CACHES, fake.calls, logs.output))
        self.assertNotIn(MARK, everywhere)
        self.assertNotIn("private_address", everywhere)
        return answer, answer.get_json(silent=True)

    def order(self, *pages, **kw):
        fake = Fake(pages, **kw)
        answer, body = self.visit("/api/shopify/order?client_id=muravai&shipment=s1", fake)
        return answer.status_code, body, fake

    def day(self, *pages, labels=(), **kw):
        fake = Fake(pages, **kw)
        _, body = self.visit(f"/api/shopify/daily-orders?client_id=muravai&date={DAY}", fake, labels=labels)
        return body.get("result"), body, fake

    def lookup(self, *pages, **kw):
        """find_orders, through the adapter with the same fake network."""
        fake = Fake(pages, **kw)
        with patch.dict("os.environ", ENV, clear=True), patch("shopify_source.requests.post", fake.post):
            try:
                return shopify_source.find_orders("muravai", ["#1001"], sleep=lambda s: None)["found"]["#1001"], fake
            except shopify_source.SourceError as error:
                return error.code, fake

    def catalog(self, *pages, **kw):
        fake = Fake(pages, **kw)
        _, body = self.visit("/api/shopify/sku-check?client_id=muravai", fake)
        return body["clients"][0], fake

    def stock(self, *pages):
        fake = Fake(levels=pages)
        _, body = self.visit("/api/ssk/inventory?client_id=muravai", fake)
        return body["clients"][0], fake

    def assert_order_refused(self, *pages, reads=None, **kw):
        status, body, fake = self.order(*pages, **kw)
        self.assertEqual((status, body), (502, {"error": UNREADABLE}))
        if reads is not None:
            self.assertEqual([len(fake.asked(q)) for q in (shopify_source.ORDER_QUERY, shopify_source.ORDER_FULFILLMENTS_QUERY, shopify_source.ORDER_ADDRESS_QUERY)], reads)

    def assert_day_refused(self, *pages, reads, labels=(), **kw):
        result, body, fake = self.day(*pages, labels=labels, **kw)
        self.assertEqual((result, body.get("status"), body.get("error")), (None, "failed", UNREADABLE))
        self.assertEqual(len(fake.asked(shopify_source.DAY_ORDERS_QUERY)), reads)

    def assert_lookup_refused(self, *pages, reads, **kw):
        result, fake = self.lookup(*pages, **kw)
        self.assertEqual((result, len(fake.asked(shopify_source.ORDER_QUERY))), ("unreadable", reads))
        self.assertNotIn(MARK, repr(fake.calls))


class PageTests(Site):
    def test_an_ordinary_read_still_works(self):
        status, body, fake = self.order(page(order("#10010"), info=NEXT), page(order()))
        self.assertEqual((status, body["order"]["name"], body["flags"], body["order"]["address"]["city"]), (200, "#1001", [], "Miami"))
        self.assertEqual([c["variables"]["after"] for c in fake.asked(shopify_source.ORDER_QUERY)], [None, CURSOR])
        self.assertEqual(fake.asked(shopify_source.ORDER_ADDRESS_QUERY)[0]["variables"], {"id": "gid://shopify/Order/1"})
        result, _, _ = self.day(page(order(), info=NEXT), page(order("#1002")))
        self.assertEqual((result["counts"]["orders"], result["totals"]["shopify_ordered"]), (2, 2))
        self.assertEqual([o["name"] for o in self.lookup(page(order("#7"), info=NEXT), page(order()))[0]["orders"]], ["#1001"])
        client, _ = self.catalog(page(variant_node("Filtered Showerhead", "SH"), info=NEXT), page(variant_node("Shower Hose", "H")))
        self.assertNotIn("error_code", client)
        self.assertEqual(len(shopify_source._cache), 1)

    def test_a_badly_formed_page_refuses_the_read_first_or_later(self):
        for place, bad in refused_pages(order()):
            with self.subTest(place=place, bad=bad):
                self.assert_order_refused(bad, reads=[1, 0, 0])
                self.assert_order_refused(page(order(), info=NEXT), bad, reads=[2, 0, 0])
                self.assert_day_refused(bad, reads=1)
                self.assert_day_refused(page(order(), info=NEXT), bad, reads=2)
                self.assert_lookup_refused(bad, reads=1)
                self.assert_lookup_refused(page(order(), info=NEXT), bad, reads=2)
        good = variant_node("Filtered Showerhead", "SH")
        for place, bad in refused_pages(good):
            for pages in ((bad,), (page(good, info=NEXT), bad)):
                with self.subTest(place=place, bad=bad, catalog=len(pages)):
                    client, fake = self.catalog(*pages)
                    self.assertEqual((client, len(fake.asked(shopify_source.VARIANTS_QUERY)), shopify_source._cache),
                                     ({"client_id": "muravai", "error_code": "unreadable", "error": UNREADABLE}, len(pages), {}))

    def test_a_cursor_used_before_refuses_the_read(self):
        again = [page(order(str(n)), info={"hasNextPage": True, "endCursor": c}) for n, c in enumerate(("a", "b", "a"))]
        self.assert_order_refused(*again, page(order()), reads=[3, 0, 0])
        self.assert_day_refused(*again, page(order()), reads=3)
        self.assert_lookup_refused(*again, page(order()), reads=3)
        self.assertEqual(self.catalog(*[page(info=p["pageInfo"]) for p in again], page())[0]["error_code"], "unreadable")

    def test_a_cursor_is_sent_back_exactly(self):
        for cursor in ("7", "007", "x" * 4000, "a/b+c==é"):
            _, _, fake = self.order(page(info={"hasNextPage": True, "endCursor": cursor}), page(order()))
            self.assertEqual(fake.asked(shopify_source.ORDER_QUERY)[1]["variables"]["after"], cursor)

    def test_too_many_pages_is_still_an_incomplete_read_not_a_refusal(self):
        many = [page(order(f"#{n}"), info={"hasNextPage": True, "endCursor": str(n)}) for n in range(90)]
        status, body, _ = self.order(page(order(), info={"hasNextPage": True, "endCursor": "x"}), *many)
        self.assertEqual((status, body["flags"], body["order"]), (200, ["search_incomplete"], None))
        self.assertFalse(self.lookup(*many)[0]["search_complete"])
        result, _, fake = self.day(*many)
        self.assertEqual((result["totals"]["shopify_ordered"], len(fake.asked(shopify_source.DAY_ORDERS_QUERY))), (None, shopify_source.DAY_ORDER_PAGES))

    def test_a_whole_answer_of_the_wrong_form_is_refused(self):
        for body in (None, [], [MARK], MARK, 5, {}, {"data": None}, {"data": [MARK]}, {"data": MARK}, {"data": {}, "errors": {}}, {"data": {}, "errors": ""}, {"data": {}, "errors": 0}):
            for query, call in ((shopify_source.ORDER_QUERY, self.order), (shopify_source.DAY_ORDERS_QUERY, self.day), (shopify_source.VARIANTS_QUERY, self.catalog)):
                with self.subTest(body=body, call=call.__name__), patch.object(Fake, "post", self.answering(query, body)):
                    out = call(page())
                    self.assertIn(UNREADABLE, repr(out[:2]))

    @staticmethod
    def answering(query, body):
        real = Fake.post
        return lambda self, url, json=None, **kw: (self.calls.append(json) or shopify.Resp(body)) if json["query"] == query else real(self, url, json=json, **kw)

    def test_an_answer_that_is_not_json_is_refused(self):
        class Page(shopify.Resp):
            def json(self):
                raise ValueError(MARK)
        real = Fake.post
        for query in (shopify_source.ORDER_QUERY, shopify_source.ORDER_ADDRESS_QUERY):
            with patch.object(Fake, "post", lambda self, url, json=None, **kw: Page({}) if json["query"] == query else real(self, url, json=json, **kw)):
                self.assert_order_refused(page(order()))

    def test_only_null_and_empty_text_are_a_missing_id_or_cursor(self):
        self.assertEqual([source_values.token(v, 5) for v in (None, "", "a", "abcde", "007")], [None, None, "a", "abcde", "007"])
        for bad in (0, False, [], {}, 0.0, " ", "abcdef"):
            self.assertIs(source_values.token(bad, 5), source_values.BAD, repr(bad))

    def test_errors_of_the_wrong_form_never_reach_anyone(self):
        for errors in ([MARK], [{"extensions": [MARK]}], [{"extensions": {"code": {"a": MARK}}}], {MARK: 1}, MARK, [None]):
            with self.subTest(errors=errors), patch.object(Fake, "post", self.answering(shopify_source.ORDER_QUERY, {"errors": errors})):
                self.assertEqual(self.order(page())[0], 502)

    def test_a_badly_formed_refusal_is_not_a_refusal(self):
        denied = {"message": "denied", "extensions": {"code": "ACCESS_DENIED"}}
        for errors in ([None], [MARK], [{"extensions": [MARK]}], [{"extensions": {"code": {"a": MARK}}}], [{"extensions": {"code": 5}}], [denied, None], [denied, {"extensions": {"code": [MARK]}}]):
            for query in (shopify_source.ORDER_FULFILLMENTS_QUERY, shopify_source.ORDER_ADDRESS_QUERY):
                with self.subTest(errors=errors, query=query[:30]):
                    status, body, _ = self.order(page(order()), extra={query: {"errors": errors}})
                    self.assertEqual((status, body), (502, {"error": UNREADABLE}))
        for errors in ([denied], [{"message": "no code"}], [{"extensions": {}}]):
            self.assertEqual(self.order(page(order()), extra={shopify_source.ORDER_ADDRESS_QUERY: {"errors": errors}})[1]["order"]["address_visible"], False)

    def test_access_words_of_the_wrong_form_are_refused_before_anything_is_read(self):
        for handle in (None, *BAD_TEXT):
            with self.subTest(handle=handle):
                scopes = Fake.post, {"data": {"currentAppInstallation": {"accessScopes": [{"handle": s} for s in SCOPES] + [{"handle": handle}]}}}
                with patch.object(Fake, "post", self.answering(shopify_source.SCOPES_QUERY, scopes[1])):
                    self.assert_order_refused(page(order()), reads=[0, 0, 0])
        for bad in (*BAD_LIST, [MARK], [None]):
            with patch.object(Fake, "post", self.answering(shopify_source.SCOPES_QUERY, {"data": {"currentAppInstallation": {"accessScopes": bad}}})):
                self.assert_order_refused(page(order()), reads=[0, 0, 0])
        self.assertEqual(self.order(page(order()), scopes=(*SCOPES, "write_orders"))[1]["error"], shopify_source.ERRORS["write_scope_granted"])

    def test_signed_out_visits_read_nothing(self):
        for path in ("order?client_id=muravai&shipment=s1", f"daily-orders?client_id=muravai&date={DAY}", "sku-check?client_id=muravai"):
            fake = Fake([page(order())])
            self.assertEqual((self.visit("/api/shopify/" + path, fake, headers={})[0].status_code, fake.calls), (401, []))
        fake = Fake(levels=[[level()]])
        self.assertEqual((self.visit("/api/ssk/inventory?client_id=muravai", fake, headers={})[0].status_code, fake.calls), (401, []))


class OrderTests(Site):
    def bad_fields(self):
        for bad in (None, "", " ", *BAD_NUMBER, "x" * 101):
            yield "name", bad
        for bad in (None, *BAD_DATE):
            yield "createdAt", bad
        for bad in BAD_DATE:
            yield "cancelledAt", bad
        for bad in BAD_TEXT:
            yield "displayFinancialStatus", bad
            yield "displayFulfillmentStatus", bad
        for bad in BAD_FLAG:
            yield "test", bad

    def test_a_badly_formed_order_refuses_the_read_matching_or_not(self):
        for field, bad in self.bad_fields():
            for name in ("#1001", "#2002"):
                broken = order(**{"name": name, field: bad})
                for pages in ((page(order(), broken),), (page(order(), info=NEXT), page(broken))):
                    with self.subTest(field=field, bad=bad, name=name, pages=len(pages)):
                        self.assert_order_refused(*pages, reads=[len(pages), 0, 0])
                        self.assert_day_refused(*pages, reads=len(pages))
                        self.assert_lookup_refused(*pages, reads=len(pages))

    def test_an_order_id_is_checked_before_it_is_sent(self):
        for bad in BAD_ID:
            for name in ("#1001", "#2002"):
                with self.subTest(bad=bad, name=name):
                    self.assert_order_refused(page(order(), order(name, id=bad)), reads=[1, 0, 0])
                    self.assert_lookup_refused(page(order(name, id=bad)), reads=1)
        no_id = order()
        del no_id["id"]
        self.assertEqual(self.day(page(no_id))[0]["counts"]["orders"], 1, "the daily read never asks for an ID")

    def test_an_unreadable_shipping_flag_is_never_shown_as_a_known_item(self):
        good = ordered("muravai")
        for bad in (shopify.__name__, None, *BAD_FLAG):
            line = {**good, "name": "Shower Hose", "sku": "shower hose", "quantity": 7, "currentQuantity": 7, "requiresShipping": bad}
            if bad == shopify.__name__:
                del line["requiresShipping"]
            for lines in ([line], [good, line], [line, good]):
                with self.subTest(bad=bad, lines=len(lines)):
                    status, body, _ = self.order(page(order(lineItems=listed(*lines))))
                    self.assertEqual((status, body["order"]["items_truncated"], body["flags"]), (200, True, ["items_unverified"]))
                    self.assertEqual([i["name"] for i in body["order"]["items"]], [good["name"]] * (len(lines) - 1))
                    self.assertNotIn("Shower Hose", json.dumps(body))
        _, body, _ = self.order(page(order(lineItems=listed(good, {**good, "name": "Gift card", "requiresShipping": False}))))
        self.assertEqual((len(body["order"]["items"]), body["order"]["items_truncated"]), (1, False), "a real digital line is still left out")

    def test_a_missing_fulfillment_status_never_makes_contents_look_different(self):
        two = order(lineItems=listed(ordered("muravai", 2)))
        self.assertEqual(self.order(page(two))[1]["flags"], ["items_differ"])
        for status in (None, "", "PARTIALLY_FULFILLED"):
            self.assertEqual(self.order(page({**two, "displayFulfillmentStatus": status}))[1]["flags"], ["items_unverified"], status)

    def test_missing_optional_values_behave_as_before(self):
        _, body, _ = self.order(page(order(displayFinancialStatus=None, displayFulfillmentStatus=None)))
        self.assertEqual((body["order"]["financial"], body["order"]["fulfillment"], body["order"]["cancelled_at"]), ("", "", None))
        self.assertEqual(self.order(page(order("1001")))[1]["order"]["name"], "1001")
        self.assertEqual(self.order(page(order("#2")))[1]["flags"], ["not_found"])

    def optional(self, query, answer):
        return self.order(page(order()), extra={query: answer})

    def test_badly_formed_fulfillments_refuse_the_read(self):
        good = {"status": "SUCCESS", "requiresShipping": True, "trackingInfo": [{"number": "T1"}]}
        lists = (None, *BAD_LIST, *([good, bad] for bad in (None, *BAD_OBJECT)), *([good, {**good, "status": bad}] for bad in (None, "", *BAD_TEXT)), [{"private_address": MARK}],
                 *([{**good, "requiresShipping": bad}] for bad in (None, *BAD_FLAG)), *([{**good, "trackingInfo": bad}] for bad in (None, *BAD_LIST)),
                 *([{**good, "trackingInfo": [bad]}] for bad in (None, *BAD_OBJECT)), *([{**good, "trackingInfo": [{"number": bad}]}] for bad in (*BAD_NUMBER, "x" * 121)),
                 [{**good, "status": "CANCELLED", "trackingInfo": [{"number": {"a": MARK}}]}])
        answers = [{"data": {"order": bad}} for bad in (None, *BAD_OBJECT)] + [{"data": bad} for bad in (None, [MARK], MARK)] + [{"data": {"order": {"fulfillments": x}}} for x in lists]
        for answer in answers:
            with self.subTest(answer=answer):
                status, body, fake = self.optional(shopify_source.ORDER_FULFILLMENTS_QUERY, answer)
                self.assertEqual((status, body, fake.asked(shopify_source.ORDER_ADDRESS_QUERY)), (502, {"error": UNREADABLE}, []))

    def test_a_badly_formed_address_refuses_the_read(self):
        answers = [{"data": {"order": bad}} for bad in (None, *BAD_OBJECT)] + [{"data": bad} for bad in (None, [MARK], MARK)]
        answers += [{"data": {"order": {"shippingAddress": bad}}} for bad in BAD_OBJECT]
        answers += [{"data": {"order": {"shippingAddress": {**shopify.ADDRESS, key: bad}}}} for key in shopify.ADDRESS for bad in BAD_TEXT]
        for answer in answers:
            with self.subTest(answer=answer):
                status, body, _ = self.optional(shopify_source.ORDER_ADDRESS_QUERY, answer)
                self.assertEqual((status, body), (502, {"error": UNREADABLE}))

    def test_a_real_refusal_or_no_address_still_shows_the_order(self):
        denied = {"errors": [{"message": "denied", "extensions": {"code": "ACCESS_DENIED"}}]}
        _, body, _ = self.optional(shopify_source.ORDER_ADDRESS_QUERY, denied)
        self.assertEqual((body["order"]["address"], body["order"]["address_visible"], body["flags"]), (None, False, []))
        _, body, _ = self.optional(shopify_source.ORDER_FULFILLMENTS_QUERY, denied)
        self.assertEqual((body["order"]["fulfillment_count"], body["flags"]), (None, ["items_unverified"]))
        _, body, _ = self.optional(shopify_source.ORDER_ADDRESS_QUERY, {"data": {"order": {"shippingAddress": None}}})
        self.assertEqual((body["order"]["address"], body["order"]["address_visible"]), (None, True))
        _, body, _ = self.optional(shopify_source.ORDER_ADDRESS_QUERY, {"data": {"order": {"shippingAddress": {**shopify.ADDRESS, "note": {"a": MARK}}}}})
        self.assertEqual(body["order"]["address"], shopify.ADDRESS, "a field that was not asked for is never kept")
        none = {"data": {"order": {"fulfillments": [{"status": "SUCCESS", "requiresShipping": True, "trackingInfo": [{"number": None}, {"number": 7}]}]}}}
        self.assertEqual(self.optional(shopify_source.ORDER_FULFILLMENTS_QUERY, none)[1]["order"]["tracking_numbers"], ["7"])


class DailyLineTests(Site):
    HOSE = {"name": "Shower Hose", "sku": "shower hose", "quantity": 1, "currentQuantity": 1, "requiresShipping": True}
    CARD = {"name": "Gift card", "sku": "G", "quantity": 1, "currentQuantity": 1, "requiresShipping": False}

    def unreadable(self):
        """(lines, whether it is the list itself) that can't be read exactly."""
        yield from ((lines, True) for lines in (None, *BAD_OBJECT, {}, *({"nodes": bad, "pageInfo": LAST} for bad in (None, *BAD_LIST)),
                                                *({"nodes": [self.HOSE], "pageInfo": bad} for bad in (None, *BAD_OBJECT, {}, *({"hasNextPage": f} for f in (None, *BAD_FLAG))))))
        for bad in (None, *BAD_OBJECT):
            yield listed(self.HOSE, bad), False
        for bad in BAD_TEXT:
            yield listed(self.HOSE, {**self.HOSE, "name": bad}), False
            yield listed(self.HOSE, {**self.HOSE, "sku": bad}), False
        for bad in (*WRAPPED, {}, [], None, -1, 1.0, "1", MARK, True, False):
            yield listed(self.HOSE, {**self.HOSE, "quantity": bad}), False
            if bad is not None:
                yield listed(self.HOSE, {**self.HOSE, "currentQuantity": bad}), False
        for bad in (None, *BAD_FLAG):
            yield listed(self.HOSE, {**self.HOSE, "requiresShipping": bad}), False
            yield listed({**self.CARD, "requiresShipping": bad}), False
        for bad in BAD_OBJECT:
            yield listed(self.CARD, bad), False
        for key, values in (("name", BAD_TEXT), ("sku", BAD_TEXT), ("quantity", (None, -1, "1", {"a": MARK})), ("currentQuantity", (-1, "1", {"a": MARK}))):
            for bad in values:
                yield listed({**self.CARD, key: bad}), False

    def units(self, result):
        return [o["units"] for group in result["exceptions"] + result["timing_orders"] for o in group["orders"] if o["order"] == "#1001"]

    def test_an_order_that_cannot_be_read_exactly_has_no_units_anywhere(self):
        shipped = [daily.row(1, "1x Shower Hose (shower hose)", order="#1001")]
        for lines, whole_list in self.unreadable():
            for status, labels in (("UNFULFILLED", []), ("FULFILLED", []), ("FULFILLED", shipped)):
                with self.subTest(lines=lines, status=status, shipped=bool(labels)):
                    result, _, _ = self.day(page(order(lineItems=lines, displayFulfillmentStatus=status), order("#1002", lineItems=listed(self.HOSE), displayFulfillmentStatus="UNFULFILLED")), labels=labels)
                    self.assertEqual({k: result["totals"][k] for k in ("shopify_ordered", "eod_minus_shopify", "timing", "unexplained")},
                                     dict.fromkeys(("shopify_ordered", "eod_minus_shopify", "timing", "unexplained")))
                    self.assertEqual((result["counts"]["digital_orders"], result["counts"]["orders"]), (0, 2))
                    self.assertTrue(self.units(result))
                    self.assertFalse(any(self.units(result)), "no partial amount for this order")
                    other = [o["units"] for g in result["exceptions"] for o in g["orders"] if o["order"] == "#1002"]
                    self.assertEqual(other, [{"MUR004": 1}], "another order keeps its own")
                    self.assertEqual(result["totals"]["eod_shipped"], 1 if labels else None)
                    if whole_list:
                        self.assertEqual(result["counts"]["items_truncated"], 1)

    def test_an_order_placed_earlier_that_cannot_be_read_explains_nothing(self):
        for lines, _ in self.unreadable():
            with self.subTest(lines=lines):
                result, _, _ = self.day(page(order(createdAt="2026-08-31T15:00:00Z", lineItems=lines)), labels=[daily.row(1, "1x Shower Hose (shower hose)", order="#1001")])
                self.assertEqual((result["totals"]["timing"], result["totals"]["unexplained"], result["counts"]["ordered_earlier"]), (None, None, 0))
                self.assertFalse(any(self.units(result)))

    def test_a_missing_test_flag_or_fulfillment_status_refuses_the_day(self):
        shipped = [daily.row(1, "1x Shower Hose (shower hose)", order="#1001")]
        for field, values in (("test", (None,)), ("displayFulfillmentStatus", (None, "", " ", "SHIPPED", "NOT_FULFILLED"))):
            for value in ("(missing)", *values):
                for created in (SEP1, "2026-08-31T15:00:00Z"):
                    broken = order(createdAt=created, lineItems=listed(self.HOSE), **{field: value})
                    if value == "(missing)":
                        del broken[field]
                    for labels in ([], shipped):
                        for pages in ((page(broken),), (page(order("#1002"), info=NEXT), page(broken))):
                            with self.subTest(field=field, value=value, created=created, labels=len(labels), pages=len(pages)):
                                self.assert_day_refused(*pages, labels=labels, reads=len(pages))
                    self.assert_lookup_refused(page(broken), reads=1)
                    self.assert_lookup_refused(page(order(), {**broken, "name": "#2002"}), reads=1)

    def test_a_related_order_looked_up_by_name_without_them_also_refuses_the_day(self):
        real = Fake.post
        for field in ("test", "displayFulfillmentStatus"):
            old = order(createdAt="2026-08-01T15:00:00Z", lineItems=listed(self.HOSE), **{field: None})
            post = lambda fake, url, json=None, **kw: real(fake, url, json=json, **kw) if json["query"] != shopify_source.ORDER_QUERY \
                else (fake.calls.append(json) or shopify.Resp({"data": {"orders": page(old)}}))
            with patch.object(Fake, "post", post):
                result, body, fake = self.day(page(order("#1002", createdAt="2026-08-31T15:00:00Z")), labels=[daily.row(1, "1x Shower Hose (shower hose)", order="#1001")])
            self.assertEqual(len(fake.asked(shopify_source.ORDER_QUERY)), 1)
            self.assertEqual((result, body["error"]), (None, UNREADABLE))

    def test_known_flags_and_statuses_still_count_as_before(self):
        for status in sorted(daily_orders.SHIPPED_STATUSES) + ["UNFULFILLED", "IN_PROGRESS", "ON_HOLD", "OPEN", "PENDING_FULFILLMENT", "REQUEST_DECLINED", "RESTOCKED", "SCHEDULED"]:
            result, _, _ = self.day(page(order(lineItems=listed(self.HOSE), displayFulfillmentStatus=status)))
            shipped = status in daily_orders.SHIPPED_STATUSES
            self.assertEqual((result["totals"]["timing"], [e["type"] for e in result["exceptions"]]), (0, ["fulfilled_not_in_ssk"]) if shipped else (-1, ["not_in_ssk"]), status)
        result, _, _ = self.day(page(order(lineItems=listed(self.HOSE), test=True)))
        self.assertEqual((result["counts"]["test_orders"], result["counts"]["orders"], result["totals"]["shopify_ordered"]), (1, 0, 0))

    def test_a_missing_payment_status_is_said_and_never_read_as_not_refunded(self):
        shipped = [daily.row(1, "1x Shower Hose (shower hose)", order="#1001")]
        for created in (SEP1, "2026-08-31T15:00:00Z"):
            for paid, said in (("PAID", False), (None, True)):
                result, _, _ = self.day(page(order(createdAt=created, lineItems=listed(self.HOSE), displayFinancialStatus=paid)), labels=shipped)
                self.assertEqual(any("whether they were refunded is unknown" in note for note in result["notes"]), said)

    def test_a_genuinely_longer_order_also_shows_no_partial_units(self):
        for status in ("UNFULFILLED", "FULFILLED"):
            result, _, _ = self.day(page(order(lineItems=listed(self.HOSE, info={"hasNextPage": True}), displayFulfillmentStatus=status)))
            self.assertEqual((result["totals"]["shopify_ordered"], any(self.units(result))), (None, False))

    def test_every_clients_rules_see_an_unreadable_line_as_unknown(self):
        checked = 0
        for client in (c["id"] for c in registry.as_dicts()):
            if client_rules.package(client):
                checked += 1
                usage = daily_orders.shopify_usage(client_rules.package(client), {"items": [dict(shopify_source.UNREADABLE_LINE)]})
                self.assertTrue(usage.unknown_items, client)
                self.assertFalse(any(usage.usage.values()), client)
        self.assertEqual(checked, 4)
        self.assertIsNone(shopify_source.UNREADABLE_LINE["qty"], "never a made-up quantity")

    def test_ordinary_lines_behave_as_before(self):
        def items(*lines):
            return self.lookup(page(order(lineItems=listed(*lines))))[0]["orders"][0]
        self.assertEqual(items({**self.HOSE, "quantity": 2})["items"], [{"name": "Shower Hose", "sku": "shower hose", "qty": 2, "changed": True}])
        self.assertEqual(items({**self.HOSE, "currentQuantity": 0})["items"][0]["changed"], True, "a refund is flagged, not subtracted")
        self.assertEqual(items({**self.HOSE, "currentQuantity": None})["items"][0]["changed"], False)
        self.assertEqual(items({**self.HOSE, "quantity": 0, "currentQuantity": 0})["items"][0]["qty"], 0)
        self.assertEqual(items({**self.HOSE, "sku": None, "name": " Shower Hose "})["items"][0], {"name": "Shower Hose", "sku": "", "qty": 1, "changed": False})
        gift = items(self.CARD)
        self.assertEqual((gift["digital_only"], gift["items"], gift["items_truncated"]), (True, [], False))
        self.assertEqual(items(self.HOSE, self.CARD)["digital_only"], False)
        cut = self.lookup(page(order(lineItems=listed(self.CARD, info={"hasNextPage": True}))))[0]["orders"][0]
        self.assertEqual((cut["digital_only"], cut["items_truncated"]), (False, True), "the lines not read may ship")
        self.assertEqual((items()["digital_only"], items()["items_truncated"]), (False, False))
        result, _, _ = self.day(page(order(lineItems=listed(self.CARD))))
        self.assertEqual((result["counts"]["digital_orders"], result["totals"]["shopify_ordered"]), (1, 0))


class CatalogTests(Site):
    GOOD = {**variant_node("Filtered Showerhead", "SH"), "requiresComponents": False}

    def test_a_badly_formed_product_refuses_the_catalog(self):
        product = self.GOOD["product"]
        broken = [{**self.GOOD, key: bad} for key in ("title", "sku") for bad in BAD_TEXT] + [{**self.GOOD, "product": bad} for bad in BAD_OBJECT]
        broken += [{**self.GOOD, "product": {**product, key: bad}} for key in ("title", "status") for bad in BAD_TEXT]
        broken += [{**self.GOOD, "inventoryItem": bad} for bad in BAD_OBJECT] + [{**self.GOOD, "inventoryItem": {"tracked": bad}} for bad in BAD_FLAG]
        broken += [{**self.GOOD, "requiresComponents": bad} for bad in BAD_FLAG]
        for bad in broken:
            for pages in ((page(self.GOOD, bad),), (page(self.GOOD, info=NEXT), page(bad))):
                with self.subTest(bad=bad, pages=len(pages)):
                    client, _ = self.catalog(*pages)
                    self.assertEqual((client.get("error_code"), set(client), shopify_source._cache), ("unreadable", {"client_id", "error_code", "error"}, {}))

    def test_missing_values_behave_as_before(self):
        fake = Fake([page({"title": None, "sku": None, "product": None, "inventoryItem": None}, {**self.GOOD, "sku": " SH "})])
        with patch("shopify_source.requests.post", fake.post):
            rows, cut = shopify_source.read_variants(shopify.STORES["muravai"])
        self.assertEqual(rows, [{"product": "", "variant": "", "sku": "", "product_status": "", "tracked": False, "bundle": False},
                                {"product": "Filtered Showerhead", "variant": "Default Title", "sku": "SH", "product_status": "ACTIVE", "tracked": True, "bundle": False}])
        self.assertFalse(cut)


def level(vid="v1", sku="SH", quantity=5, row=None, **extra):
    return {"productVariant": {"id": vid, "sku": sku, "title": "Default", "product": {"name": "Filtered Showerhead"}, "skuAliases": ["A1"], **extra},
            "availableQuantity": quantity, **(row or {})}


class StockTests(Site):
    def test_one_badly_formed_value_refuses_that_stores_stock(self):
        bad_ids = (*NOT_TEXT, -1, " v1", "v 1", "v\n", "x" * 65)
        broken = [None, *BAD_OBJECT, *({"productVariant": bad, "availableQuantity": 1} for bad in BAD_OBJECT), *(level(bad) for bad in bad_ids),
                  *(level(**{key: bad}) for key in ("sku", "title") for bad in BAD_TEXT), *(level(product=bad) for bad in BAD_OBJECT),
                  *(level(product={"name": bad, "title": "Filtered Showerhead"}) for bad in BAD_TEXT), *(level(product={"title": bad}) for bad in BAD_TEXT), *(level(product={"name": "Filtered Showerhead", "title": bad}) for bad in BAD_TEXT),
                  *(level(skuAliases=bad) for bad in BAD_LIST), *(level(skuAliases=["A1", bad]) for bad in BAD_TEXT)]
        for bad in broken:
            for pages in ([[level("v2"), bad]], [[level("v2")], [bad]]):
                with self.subTest(bad=bad, pages=len(pages)):
                    client, _ = self.stock(*pages)
                    self.assertEqual((client.get("error_code"), "rows" in client, ssk_source._cache), ("unreadable", False, {}))
                    self.assertEqual(client["error"], STOCK_UNREADABLE)

    def test_one_stores_refusal_never_touches_another_store_or_the_next_read(self):
        bad, good = Fake(levels=[[level(sku={"a": MARK})]]), Fake(levels=[[level()]])
        path = "/api/ssk/inventory?client_id=all"
        clients = {c["client_id"]: c for c in self.visit(path, bad)[1]["clients"]}
        self.assertEqual({c for c, store in clients.items() if store.get("error_code") == "unreadable"}, {"muravai"})
        self.assertGreater(len([c for c in clients.values() if "error_code" not in c]), 0)
        again = {c["client_id"]: c for c in self.visit(path, good, fresh=False)[1]["clients"]}
        self.assertNotIn("error_code", again["muravai"], "a refusal is never kept: the next good read is shown")

    def levels(self, *rows):
        with patch.dict("os.environ", ENV, clear=True), patch("ssk_source.requests.get", Fake(levels=[list(rows)]).get):
            return ssk_source.inventory_levels(ssk_source.api_key("muravai"))[0]

    def test_a_number_and_the_same_text_are_never_added_together(self):
        for one, two in ((7, "7"), ("7", 7)):
            for pages in ([[level(one), level(two)]], [[level(one)], [level(two)]]):
                self.assertEqual(self.stock(*pages)[0]["error_code"], "unreadable")
        self.assertEqual([r["available"] for r in self.levels(level(7), level(7))], [10])
        self.assertEqual([r["available"] for r in self.levels(level(0, quantity=2), level(None, quantity=3))], [2, 3], "0 is an ID")

    def test_an_id_never_equals_another_rows_code(self):
        for vid in ("SH", "sku:SH"):
            self.assertEqual([r["available"] for r in self.levels(level(vid), level(None, quantity=3))], [5, 3])

    def test_a_row_that_proves_no_identity_is_never_added_to_a_named_product(self):
        none = {"id": None, "sku": None, "title": None, "skuAliases": None}
        zero = dict.fromkeys(ssk_source.QUANTITIES.values(), 0)
        unnamed = {"truly anonymous": {**none, "product": None}, "no variant": None, "name only": {**none, "product": {"name": " ", "title": "Filtered Showerhead"}},
                   "title only": {**none, "title": "Default Title", "product": None}, "alias only": {**none, "product": None, "skuAliases": ["MUR002"]}, "blank code": {**none, "sku": " ", "product": {"name": "Filtered Showerhead"}}}
        row = lambda variant, n: {"productVariant": variant, **zero, "availableQuantity": n}
        named = level("v9", "", 2, row={**zero, "availableQuantity": 2})
        for name, variant in unnamed.items():
            for other in (named, row(unnamed["name only"], 2), row(unnamed["truly anonymous"], 90)):
                for pair in ([other, row(variant, 90)], [row(variant, 90), other]):
                    for pages in ([pair], [[pair[0]], [pair[1]]]):
                        with self.subTest(name=name, pages=len(pages)):
                            client, _ = self.stock(*pages)
                            self.assertEqual((client.get("error_code"), client.get("skus")), ("unreadable", None))
        self.assertEqual(self.stock([named])[0].get("error_code"), None)

    def test_one_id_with_two_descriptions_is_never_given_to_either_product(self):
        zero = dict.fromkeys(ssk_source.QUANTITIES.values(), 0)
        def row(n, **variant):
            return {"productVariant": {"id": "same-id", "sku": None, "title": None, "skuAliases": None, **variant}, **zero, "availableQuantity": n}
        head, hose = {"name": " ", "title": "Filtered Showerhead"}, {"name": "Shower Hose"}
        named = {"sku": "K1", "title": "Default", "product": {"name": "Filtered Showerhead"}, "skuAliases": ["A1"]}
        different = [({"product": head}, {"product": hose}), ({"product": {"name": "Filtered Showerhead"}}, {"product": hose}),
                     *((named, {**named, key: other}) for key, other in (("sku", "K2"), ("title", "Large"), ("product", hose), ("skuAliases", ["MUR004"]),
                                                                         ("product", {"name": "Filtered Showerhead", "isBundle": True}))),
                     # one row says what the product is and the other doesn't: also not proven, in either order
                     ({"product": head}, {"product": None}), *((named, {**named, key: None}) for key in named)]
        for one, two in different:
            for pair in ([row(2, **one), row(90, **two)], [row(90, **two), row(2, **one)]):
                for pages in ([pair], [[pair[0]], [pair[1]]]):
                    with self.subTest(one=one, two=two, pages=len(pages)):
                        client, _ = self.stock(*pages)
                        self.assertEqual((client.get("error_code"), client.get("skus")), ("unreadable", None))
        for same, again in (({"product": head}, {"product": head}), ({"product": head}, {"product": {"name": "Filtered Showerhead"}}), (named, named),
                            (named, {**named, "sku": " k1 ", "skuAliases": [" A1", "A1"]})):
            for pages in ([[row(2, **same), row(90, **again)]], [[row(90, **again)], [row(2, **same)]]):
                client, _ = self.stock(*pages)
                self.assertEqual([r["ssk"]["available"] for r in client["skus"] if r["sku"] == "MUR002"], [92], "one product in two warehouses")

    def test_rows_with_only_a_code_are_added_together_only_when_they_describe_one_product(self):
        self.assertEqual([r["available"] for r in self.levels(level(None), level(None, " sh ", 7))], [12])
        for other in ({"product": {"name": "Shower Hose"}}, {"product": None}, {"title": "Large"}, {"skuAliases": ["MUR004"]}, {"product": {"name": "Filtered Showerhead", "isBundle": True}}):
            for pair in ([level(None), level(None, **other)], [level(None, **other), level(None)]):
                for pages in ([pair], [[pair[0]], [pair[1]]]):
                    self.assertEqual(self.stock(*pages)[0].get("error_code"), "unreadable", other)

    def test_ordinary_stock_is_unchanged(self):
        self.assertEqual([r["product"] for r in self.levels(level(product={"title": "Hose"}), level("v2", product={"name": " ", "title": "Hose"}), level("v3", product=None))], ["Hose", "Hose", ""])
        rows = self.levels(level(), level(quantity=7), level("v2", "SH", None, isBundle=True), level(None, " H ", 1), level(None, "h", 2))
        self.assertEqual([(r["sku"], r["available"], r["locations"], r["bundle"], r["aliases"], r["product"]) for r in rows],
                         [("SH", 12, 2, False, ["A1"], "Filtered Showerhead"), ("SH", None, 1, True, ["A1"], "Filtered Showerhead"), ("H", 3, 2, False, ["A1"], "Filtered Showerhead")])


if __name__ == "__main__":
    unittest.main()
