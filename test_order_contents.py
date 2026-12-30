"""#127: an order or a parcel whose contents aren't fully known never looks compared.

Raw made-up Shopify and ShipSidekick answers go through the real `read_order`, `to_row` and `check`; only the
network is replaced."""
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import client_rules
import order_check
import ssk_shipments
import ssk_source
import test_order_check as shopify
from app import app
from test_ssk import KEYS, FakeResponse

UNVERIFIED = ["items_unverified"]
SCOPES = ["read_orders", "read_all_orders", "read_products"]
PRODUCTS = {"muravai": ("Filtered Showerhead", ""),
            **{client: ("Item", next(iter(client_rules.package(client).aliases))) for client in ("fascial-labs", "puravita", "nuerosmile")}}
MISSING = "(missing)"  # leave the field out
NOT_COUNTS = (MISSING, None, -1, 1.0, 0.0, "1", True, False)  # for a Shopify quantity
LAST_PAGE = {"hasNextPage": False}
LABEL = "2026-10-01T10:00:00Z"


def fields(**values):
    return {key: value for key, value in values.items() if not (isinstance(value, str) and value == MISSING)}


def ordered(client, quantity=1, current="same", **extra):
    name, sku = PRODUCTS[client]
    return fields(**{"name": name, "sku": sku, "quantity": quantity, "requiresShipping": True,
                     "currentQuantity": quantity if isinstance(current, str) and current == "same" else current, **extra})


def listed(*lines, info=LAST_PAGE):
    return fields(nodes=list(lines), pageInfo=info)


def sent(client, quantity=1):
    name, sku = PRODUCTS[client]
    return fields(quantity=quantity, productVariant={"sku": sku, "product": {"name": name}})


def parcel(*lines):
    return {"lineItems": list(lines), "shippingLabel": {"createdAt": LABEL}}


def order_node(lines):
    node = shopify.order_node()
    del node["lineItems"]
    return {**node, **fields(lineItems=lines)}


def raw_shipment(packages):
    return fields(id="s1", order={"name": "#1001"}, trackingCode="T1", createdAt=LABEL, packages=packages,
                  tracker={"status": "in-transit", "trackingDetails": [
                      {"createdAt": "2026-10-02T10:00:00Z", "status": "in-transit", "message": "Arrived at carrier facility"}]})


def flags(client, lines, packages):
    order = shopify.read(SCOPES, [order_node(lines)])[0]
    return order_check.check(client, ssk_shipments.to_row(raw_shipment(packages), client), order)["flags"]


def bad_orders(client):
    good = ordered(client)
    yield from {"no lineItems": MISSING, "null lineItems": None, "text lineItems": "x", "list lineItems": [good],
                "no nodes": {"pageInfo": LAST_PAGE}, "null nodes": {"nodes": None, "pageInfo": LAST_PAGE},
                "dict nodes": {"nodes": {"a": 1}, "pageInfo": LAST_PAGE}, "number nodes": {"nodes": 5, "pageInfo": LAST_PAGE},
                "text nodes": {"nodes": "x", "pageInfo": LAST_PAGE}, "empty nodes": listed()}.items()
    for info in (MISSING, None, "x", [], {}, *({"hasNextPage": value} for value in (None, 0, "false", True))):
        yield f"pageInfo {info!r}", listed(good, info=info)
    for bad in (None, 5, "x", [], True):
        yield f"line {bad!r} after", listed(good, bad)
        yield f"line {bad!r} before", listed(bad, good)
    for bad in NOT_COUNTS:
        yield f"original {bad!r}", listed(ordered(client, bad, 1))
        yield f"current {bad!r}", listed(ordered(client, 1, bad))
        yield f"both {bad!r} after", listed(good, ordered(client, bad, bad))
        yield f"both {bad!r} before", listed(ordered(client, bad, bad), good)
    yield "current bad on an unordered line", listed(good, ordered(client, 0, None))
    for field in ("name", "sku"):
        for bad in (5, ["x"], {"a": 1}, False):
            yield f"{field} {bad!r}", listed(good, ordered(client, **{field: bad}))


def bad_parcels(client):
    good = parcel(sent(client))
    for packages in (MISSING, None, [], {}, {"a": good}, "x", 5, 0, True):
        yield f"packages {packages!r}", packages
    lines = [parcel(line) for line in (None, 5, "x", [])]
    for bad in (None, 5, "x", [], {}, {"lineItems": None}, {"lineItems": []}, {"lineItems": {}}, {"lineItems": {"a": 1}},
                {"lineItems": 5}, {"lineItems": "x"}, *lines):
        yield f"package {bad!r} after", [good, bad]
        yield f"package {bad!r} before", [bad, good]
    for bad in (*NOT_COUNTS, 0):
        yield f"quantity {bad!r} after", [parcel(sent(client), sent(client, bad))]
        yield f"quantity {bad!r} before", [parcel(sent(client, bad), sent(client))]
        yield f"quantity {bad!r} in another package", [good, parcel(sent(client, bad))]
    yield "2 and -1", [parcel(sent(client, 2), sent(client, -1))]
    yield "-1 and 2 in another package", [parcel(sent(client, -1)), parcel(sent(client, 2))]


class ContentsTests(unittest.TestCase):
    def test_a_bad_shopify_answer_is_unverified(self):
        for client in PRODUCTS:
            for name, lines in bad_orders(client):
                with self.subTest(client=client, case=name):
                    self.assertEqual(flags(client, lines, [parcel(sent(client))]), UNVERIFIED)

    def test_a_bad_shipsidekick_answer_is_unverified(self):
        for client in PRODUCTS:
            for name, packages in bad_parcels(client):
                with self.subTest(client=client, case=name):
                    self.assertEqual(flags(client, listed(ordered(client)), packages), UNVERIFIED)
                    self.assertTrue(ssk_shipments.to_row(raw_shipment(packages), client)["items_truncated"])  # the page's warning

    def test_a_difference_is_not_claimed_from_unknown_contents(self):
        for client in PRODUCTS:
            with self.subTest(client=client):
                self.assertEqual(flags(client, listed(ordered(client, 3), None), [parcel(sent(client))]), UNVERIFIED)
                self.assertEqual(flags(client, listed(ordered(client, 3)), [parcel(sent(client)), parcel()]), UNVERIFIED)

    def test_known_contents_are_compared_as_before(self):
        for client in PRODUCTS:
            one, digital = [parcel(sent(client))], ordered(client, 1, requiresShipping=False)
            for name, lines, packages, expected in (
                    ("match", [ordered(client)], one, []),
                    ("match over two packages", [ordered(client, 2)], one * 2, []),
                    ("unchanged zero", [ordered(client), ordered(client, 0)], one, []),
                    ("edited zero", [ordered(client), ordered(client, 1, 0)], one, UNVERIFIED),
                    ("edited line", [ordered(client, 2, 1)], one, UNVERIFIED),
                    ("digital goods", [ordered(client), digital], one, []),
                    ("only digital goods", [digital], one, ["items_differ"]),
                    ("digital goods with an unreadable quantity", [ordered(client), {**digital, "quantity": None}], one, []),
                    ("null SKU next to a match", [ordered(client), ordered(client, 0, sku=None)], one, []),
                    ("different", [ordered(client, 2)], one, ["items_differ"])):
                with self.subTest(client=client, case=name):
                    self.assertEqual(flags(client, listed(*lines), packages), expected)

    def test_an_unclear_kit_stays_unverified(self):
        kit = lambda tape: [parcel(*({"quantity": n, "productVariant": {"sku": "", "product": {"name": name}}}
                                     for name, n in (("Teflon Tape", tape), ("Shower Hose", 1), ("Shower connector", 1))))]
        lines = listed(*(ordered("muravai", 1, name=name) for name in ("Teflon Tape", "Shower Hose", "Shower connector")))
        self.assertEqual(flags("muravai", lines, kit(1)), [])
        self.assertEqual(flags("muravai", lines, kit(2)), UNVERIFIED)

    def test_an_unusable_quantity_is_shown_as_no_number(self):
        for bad in NOT_COUNTS:
            for line in (ordered("muravai", 4, bad), ordered("muravai", bad, 4)):
                with self.subTest(bad=bad, line=line):
                    order = shopify.read(SCOPES, [order_node(listed(line))])[0][0]
                    self.assertEqual((order["items"][0]["qty"], order["items"][0]["name"], order["items_truncated"]),
                                     (None, "Filtered Showerhead", True))
        order = shopify.read(SCOPES, [order_node(listed(ordered("muravai", 4, 3)))])[0][0]
        self.assertEqual(order["items"], [{"name": "Filtered Showerhead", "sku": "", "qty": 3, "changed": True}])
        self.assertFalse(order["items_truncated"])

    def test_a_bad_parcel_keeps_its_readable_details(self):
        clean, now = [parcel(sent("muravai", 2))], datetime(2026, 10, 10, tzinfo=timezone.utc)
        good = ssk_shipments.to_row(raw_shipment(clean), "muravai", now)
        self.assertEqual((good["items"], good["items_truncated"], good["label_created_at"]),
                         ([{"sku": "", "name": "Filtered Showerhead", "qty": 2}], False, "2026-10-01T10:00:00+00:00"))
        for bad in (None, 5, {"lineItems": 5}, {"lineItems": []}):
            with self.subTest(bad=bad):
                self.assertEqual(ssk_shipments.to_row(raw_shipment([bad] + clean), "muravai", now), {**good, "items_truncated": True})
        self.assertEqual(ssk_shipments.to_row(raw_shipment(5), "muravai", now), {**good, "items": [], "items_truncated": True})


class ShownQuantityTests(unittest.TestCase):
    """What the page shows for a parcel: a real total, or no number. Never a net or partial amount."""

    def shown(self, client, packages):
        row = ssk_shipments.to_row(raw_shipment(packages), client)
        return {item["name"]: item["qty"] for item in row["items"]}, row["items_truncated"]

    def test_one_unusable_quantity_leaves_the_item_without_a_number(self):
        for client, (name, _) in PRODUCTS.items():
            other = {"quantity": 4, "productVariant": {"sku": "OTHER", "product": {"name": "Other"}}}
            for bad in (*NOT_COUNTS, 0, "2", [2], {"a": 1}):
                for lines in ([sent(client, bad)], [sent(client, 2), sent(client, bad)], [sent(client, bad), sent(client, 2)],
                              [sent(client, 2), sent(client, bad), sent(client, 3)]):
                    with self.subTest(client=client, bad=bad, lines=len(lines)):
                        for packages in ([parcel(*lines, other)], [parcel(other, *lines)], [parcel(line) for line in (*lines, other)]):
                            self.assertEqual(self.shown(client, packages), ({name: None, "Other": 4}, True))
                            self.assertEqual(flags(client, listed(ordered(client, 2)), packages), UNVERIFIED)

    def test_real_totals_are_still_added_up(self):
        for client, (name, _) in PRODUCTS.items():
            with self.subTest(client=client):
                self.assertEqual(self.shown(client, [parcel(sent(client, 2), sent(client)), parcel(sent(client, 3))]), ({name: 6}, False))
                spaced = sent(client, 3)
                spaced["productVariant"]["product"] = {"name": f" {name} "}
                self.assertEqual(self.shown(client, [parcel(sent(client, 2), spaced)]), ({name: 5}, False))
                self.assertEqual(len(ssk_shipments.to_row(raw_shipment([parcel(sent(client, 2), spaced)]), client)["items"]), 1)
                for bad in (None, {"lineItems": []}, parcel(None), parcel(5)):  # nothing says it was this item
                    self.assertEqual(self.shown(client, [bad, parcel(sent(client, 2))]), ({name: 2}, True))

    def test_items_that_only_look_alike_when_shortened_are_not_added_up(self):
        line = lambda name, sku, n: {"quantity": n, "productVariant": {"sku": sku, "product": {"name": name}}}
        for one, two in ((line("N" * 255 + "a", "S", 2), line("N" * 255 + "b", "S", 3)), (line("N", "5", 2), line("N", 5, 3)),
                         (line("N", ["x"], 2), line("N", "['x']", 3))):
            for lines in ([one, two], [two, one]):
                row = ssk_shipments.to_row(raw_shipment([parcel(*lines)]), "muravai")
                self.assertEqual((sorted(item["qty"] for item in row["items"]), row["items_truncated"]), ([2, 3], True))


PRIVATE = "SYNTHETIC_PRIVATE_SENTINEL"
NOT_TEXT = ({"private_address": PRIVATE}, [PRIVATE], [{"deep": [PRIVATE]}], {PRIVATE: 1}, 5, 1.5, True, False, 0, {}, [])


class ShownIdentityTests(unittest.TestCase):
    """Only a source's own text is kept as a name or code. Anything else may hold private data, so it is
    never turned into text; the line stays, unnamed, and the parcel is not known."""

    def bad_lines(self, client):
        """(case, line, the name and code that may be kept)."""
        name, sku = PRODUCTS[client]
        for bad in NOT_TEXT:
            for case, variant, kept in (
                    ("sku", {"sku": bad, "product": {"name": name}}, (name, "")),
                    ("name", {"sku": sku, "product": {"name": bad}}, ("", sku)),
                    ("name with a title", {"sku": sku, "title": name, "product": {"name": bad}}, ("", sku)),
                    ("title", {"sku": sku, "title": bad}, ("", sku)),
                    ("all", {"sku": bad, "title": bad, "product": {"name": bad}}, ("", ""))):
                yield f"{case} {bad!r}", variant, kept
        for bad in (PRIVATE, [PRIVATE], 5, 0, False, "", []):
            yield f"product {bad!r}", {"sku": sku, "product": bad}, ("", sku)
            yield f"variant {bad!r}", bad, ("", "")

    def test_malformed_names_and_codes_are_never_shown_or_compared(self):
        for client, (name, sku) in PRODUCTS.items():
            for case, variant, kept in self.bad_lines(client):
                for quantity in (MISSING, None, -1, "1", {"note": PRIVATE}, 1):
                    line, shown = fields(quantity=quantity, productVariant=variant), 1 if quantity == 1 else None
                    for lines in ([line], [sent(client), line], [line, sent(client)]):
                        with self.subTest(client=client, case=case, quantity=quantity, lines=len(lines)):
                            row = ssk_shipments.to_row(raw_shipment([parcel(*lines)]), client)
                            self.assertNotIn(PRIVATE, json.dumps(row))
                            expected = [{"sku": kept[1], "name": kept[0], "qty": shown}]
                            if len(lines) == 2:  # the known item keeps its own total
                                expected.insert(0 if lines[1] is line else 1, {"sku": sku, "name": name, "qty": 1})
                            self.assertEqual((row["items"], row["items_truncated"]), (expected, True))
                            self.assertEqual(flags(client, listed(ordered(client, len(lines))), [parcel(*lines)]), UNVERIFIED)

    def test_a_malformed_line_never_joins_an_item_shown_the_same_way(self):
        line = lambda name, sku, n: {"quantity": n, "productVariant": {"sku": sku, "product": {"name": name}}}
        for known, bad in ((line(None, "S", 2), line({"a": 1}, "S", 3)), (line("N", None, 2), line("N", ["x"], 3)),
                           (line(None, None, 2), line({"a": 1}, {"a": 1}, 3)), (line(None, None, 2), line(0, None, 3)),
                           (line({"a": 1}, "S", 2), line({"a": 2}, "S", 3))):
            for lines in ([known, bad], [bad, known]):
                with self.subTest(lines=lines):
                    row = ssk_shipments.to_row(raw_shipment([parcel(*lines)]), "muravai")
                    self.assertEqual(sorted(item["qty"] for item in row["items"]), [2, 3])

    def test_ordinary_names_are_kept_as_before(self):
        for variant, kept in (({"sku": " S ", "product": {"name": " N "}}, ("N", "S")), ({"sku": None, "title": "T"}, ("T", "")),
                              ({"sku": "S", "title": "T", "product": {"name": ""}}, ("T", "S")),
                              ({"sku": "S", "title": "T", "product": {"name": None}}, ("T", "S")),
                              ({"sku": "S", "title": "T", "product": None}, ("T", "S")), ({"sku": "S"}, ("", "S")),
                              ({"sku": "S", "title": "", "product": {"name": ""}}, ("", "S")), (None, ("", ""))):
            with self.subTest(variant=variant):
                row = ssk_shipments.to_row(raw_shipment([parcel({"quantity": 2, "productVariant": variant})]), "muravai")
                self.assertEqual((row["items"], row["items_truncated"]), ([{"sku": kept[1], "name": kept[0], "qty": 2}], False))

    def test_a_malformed_shopify_name_or_code_is_never_shown(self):
        for bad in NOT_TEXT:
            for quantity in (1, None):
                with self.subTest(bad=bad, quantity=quantity):
                    order = shopify.read(SCOPES, [order_node(listed(ordered("muravai", quantity, name=bad, sku=bad)))])[0][0]
                    self.assertEqual((order["items"], order["items_truncated"]),
                                     ([{"name": "", "sku": "", "qty": quantity, "changed": quantity is None}], True))


class CheckTests(unittest.TestCase):
    """The comparison checks both lists itself, whatever a source adapter lets through."""
    ITEM = {"name": "Filtered Showerhead", "sku": "", "qty": 1}

    def check(self, order_items, parcel_items, **order):
        return order_check.check("muravai", {"items": parcel_items}, [
            {"name": "#1", "financial": "PAID", "tracking_numbers": ["T1"], "fulfillment_count": 1, "items": order_items, **order}])["flags"]

    def test_bad_lists_and_members(self):
        self.assertEqual(self.check([self.ITEM], [self.ITEM]), [])
        for bad in (None, 5, "x", {}, {"a": 1}):
            with self.subTest(bad=bad):
                self.assertEqual(self.check(bad, [self.ITEM]), UNVERIFIED)
                self.assertEqual(self.check([self.ITEM], bad), UNVERIFIED)
        without = {"name": "Filtered Showerhead", "sku": ""}
        for bad in (None, 5, "x", without, *({**self.ITEM, "qty": q} for q in NOT_COUNTS)):
            for items in ([self.ITEM, bad], [bad, self.ITEM]):
                with self.subTest(items=items):
                    self.assertEqual(self.check(items, [self.ITEM]), UNVERIFIED)
                    self.assertEqual(self.check([self.ITEM], items), UNVERIFIED)

    def test_only_a_shopify_zero_is_ignored(self):
        zero = {**self.ITEM, "qty": 0}
        self.assertEqual(self.check([self.ITEM, zero], [self.ITEM]), [])
        self.assertEqual(self.check([self.ITEM, {**zero, "changed": True}], [self.ITEM]), UNVERIFIED)
        self.assertEqual(self.check([self.ITEM], [self.ITEM, zero]), UNVERIFIED)

    def test_the_list_check_does_not_rely_on_the_client_rules(self):
        for least, bad in ((0, -1), (1, 0), (1, -1)):
            with self.subTest(least=least, bad=bad):
                self.assertEqual(order_check._known([self.ITEM, {**self.ITEM, "qty": bad}], least), ([self.ITEM], True))
        self.assertEqual(self.sent_least(), 1)

    def sent_least(self):
        """The lowest quantity `check` accepts in a parcel."""
        with patch("order_check._known", wraps=order_check._known) as known:
            self.check([self.ITEM], [self.ITEM])
        return known.call_args_list[1].args[1]

    def test_other_flags_stay_independent(self):
        self.assertEqual(self.check([None], [self.ITEM], financial="REFUNDED", cancelled_at="2026-10-01", fulfillment_count=2),
                         ["cancelled", "refunded", "items_unverified", "several_shipments"])

    def test_the_reason_covers_incomplete_contents(self):
        self.assertIn("incomplete contents", order_check.FLAG_TEXT["items_unverified"])


class EndpointTests(unittest.TestCase):
    """Signed in, through both real adapters, with only the two network calls replaced."""
    ENV = {**shopify.OrderEndpointTests.ENV, **KEYS}

    def setUp(self):
        for store in (ssk_source._shipment_cache, ssk_source._snapshots, ssk_source._order_dates):
            store.clear()
            self.addCleanup(store.clear)

    def ask(self, lines, packages, headers=shopify.OrderEndpointTests.AUTH):
        reads = []

        def get(url, params=None, headers=None, timeout=None):
            reads.append((url.rsplit("/", 1)[1], headers["X-SSK-Client"]))
            found = [raw_shipment(packages)] if params.get("trackingStatus") == "in-transit" else []
            return FakeResponse(200, {"data": found, "hasMore": False})
        fake = shopify.FakeShopify(SCOPES, [order_node(lines)])
        ssk_source._shipment_cache.clear()
        with patch.dict("os.environ", self.ENV, clear=True), patch("ssk_source.requests.get", get), \
                patch("ssk_source.requests.post", fake.post):
            answer = app.test_client().get("/api/shopify/order?client_id=muravai&shipment=s1", headers=headers)
        return answer, reads, fake.calls

    def test_bad_answers_are_unverified_without_another_read(self):
        good, one = listed(ordered("muravai")), [parcel(sent("muravai"))]
        clean, reads, calls = self.ask(good, one)
        self.assertEqual((clean.status_code, clean.get_json()["flags"]), (200, []), clean.get_json())
        self.assertEqual({client for _, client in reads}, {ssk_source.store_slug("muravai")})
        for name, lines, packages in (("Shopify line", listed(ordered("muravai"), None), one),
                                      ("Shopify quantity", listed(ordered("muravai", 1, MISSING)), one),
                                      ("empty package", good, one + [parcel()]), ("number packages", good, 5)):
            with self.subTest(case=name):
                answer, bad_reads, bad_calls = self.ask(lines, packages)
                self.assertEqual((answer.status_code, answer.get_json()["flags"], answer.get_json()["writes"]), (200, UNVERIFIED, "disabled"))
                self.assertEqual(answer.get_json()["order"]["items_truncated"], name.startswith("Shopify"))
                self.assertEqual((sorted(bad_reads), [c["query"] for c in bad_calls]), (sorted(reads), [c["query"] for c in calls]))

    def test_malformed_names_reach_neither_the_answer_nor_the_stored_rows(self):
        bad = {"sku": {"private_address": PRIVATE}, "product": {"name": {"customer_note": PRIVATE}}}
        answer, _, _ = self.ask(listed(ordered("muravai", name=[PRIVATE], sku={"a": PRIVATE})), [parcel({"productVariant": bad})])
        self.assertEqual((answer.status_code, answer.get_json()["flags"]), (200, UNVERIFIED))
        self.assertTrue(ssk_source._shipment_cache)
        self.assertNotIn(PRIVATE, answer.get_data(as_text=True) + repr(ssk_source._shipment_cache))

    def test_signed_out_reads_nothing(self):
        answer, reads, calls = self.ask(listed(None), 5, headers={})
        self.assertEqual((answer.status_code, reads, calls), (401, [], []))


if __name__ == "__main__":
    unittest.main()
