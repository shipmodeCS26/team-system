"""#123 part A: an item from Shopify or ShipSidekick reaches the client's rules whole, or as unknown.

Cleaning, cutting or splitting its name or code could turn it into another, accepted item. Made-up data only.
"""
import unittest

import client_rules
import daily_orders
import eod
import order_check
import ssk_compare
import ssk_sales
import ssk_shipments
from test_daily_orders import compare, item, order
from test_held_days import D1, DIFF, GOOD, REST, RULES, SHEET, SHEET_DIFF, SHIPPED, SHOPIFY, WAIT
from test_muravai_rules import row

HOSE, FILTERS, HEAD = ("Shower Hose", "shower hose"), ("Replacement Filters (3 Pack)", "3 filters"), ("THE FILTERED SHOWERHEAD", "showerhead")
SPACES = " " * 120
# (name, code) as the source holds them. Each one could pass for an accepted item after cleaning, cutting or splitting.
ALTERED_CODES = [("Shower Hose", "shower (hose)"), ("Shower Hose", "(shower hose)"), ("Shower Hose", "shower hose)"),
                 ("Shower Hose", "(shower hose"), ("Replacement Filters (3 Pack)", "3 (filters)"),
                 ("Replacement Filters", "3 pack) (3 filters"), ("Replacement Filters", "(3 filters)")]
SPLITS = [("Shower Hose", "shower hose); 2x Shower Connector (shower connector"), ("Shower Hose; 2x Shower Connector", "shower connector"),
          ("Shower Hose; 2x Shower Connector", ""), ("Shower Hose;", ""), ("; Shower Hose", "shower hose"),
          ("Replacement Filters; 3-Pack", "3 filters"), ("Replacement Filters\n 3-Pack", "3 filters"),
          ("Replacement Filters\r\n 3-Pack", ""), ("Shower Hose", ";"), ("Shower Hose", "shower hose;")]
LONG = [("Shower Hose" + SPACES + "and Shower Connector", "shower hose"), ("Shower Hose" + SPACES * 20 + "and Shower Connector", ""),
        ("Shower Hose", "shower hose" + SPACES + "and connector"), ("Shower Hose", "shower hose" + SPACES * 20 + "x")]
WRONG = ALTERED_CODES + SPLITS + LONG
NOT_TEXT = [("Shower Hose", 0), ("Shower Hose", False), ("Shower Hose", []), ("Shower Hose", 7), ("Shower Hose", {"a": 1}),
            (["Shower Hose"], "shower hose")]


def line(name, code, qty=1):
    return {"quantity": qty, "productVariant": {"sku": code, "product": {"name": name}}}


def shipment(*lines):
    return {"id": "1", "createdAt": "2026-09-01T15:00:00Z", "trackingCode": "TRK1", "voidStatus": None, "order": {"name": "#1"},
            "packages": [{"lineItems": [line(*entry) for entry in lines]}]}


def ssk_row(*lines, client="muravai"):
    return ssk_sales.to_sales_row(shipment(*lines), client_rules.package(client).organization)


class ShipSidekickLineTests(unittest.TestCase):
    def test_exact_lines_count_as_before(self):
        day = eod.build_eod([ssk_row((*HOSE, 1), (*FILTERS, 2), (*HEAD, 3), ("Shower connector", "", 4))], RULES)[D1]
        self.assertEqual((day.held, list(day.usage.values())), ([], [2, 3, 0, 1, 4]))

    def test_an_altered_line_holds_the_day_alone_or_beside_good_lines(self):
        for entry in WRONG + NOT_TEXT:
            for lines in ([entry], [HEAD, entry], [entry, HEAD]):
                with self.subTest(lines=lines):
                    day = eod.build_eod([ssk_row(*lines)], RULES)[D1]
                    self.assertTrue(day.held)
                    self.assertEqual((day.usage, day.usage_by_origin, day.total_units), (None, None, None))
                    self.assertEqual({k: v for k, v in day.recognized.items() if v}, {"MUR002": 1} if len(lines) > 1 else {})

    def test_one_source_line_is_never_two_items(self):
        for client in client_rules.PACKAGES:
            for entry in WRONG + NOT_TEXT + [HOSE, FILTERS]:
                with self.subTest(client=client, entry=entry):
                    self.assertEqual(len(eod.parse_items(ssk_row(entry, client=client)["Items"])), 1)

    def test_a_held_day_is_listed_and_not_compared(self):
        sheet, ssk = eod.build_eod([row(1, "1x Shower Hose")], RULES), eod.build_eod([ssk_row(SPLITS[0])], RULES)
        out = ssk_sales.parity(sheet, ssk, [D1], RULES.skus)
        self.assertEqual((out["days_held"], out["days_compared"], out["differences"]), (["2026-09-01"], [], []))

    def test_the_one_day_comparison_refuses_the_whole_shipment(self):
        def usage(*lines):
            return ssk_compare._usage(RULES, ssk_compare._items_text(shipment(*lines)["packages"]))
        self.assertEqual(usage(HOSE, FILTERS), (1, 0, 0, 1, 0))
        for entry in WRONG + NOT_TEXT:
            with self.subTest(entry):
                self.assertIsNone(usage(entry))
                self.assertIsNone(usage(HEAD, entry))

    def test_another_clients_code_cannot_be_forged_or_cut_into_shape(self):
        rules, code = client_rules.package("puravita"), "CAP-MAGNESIUM-360"
        def usage(*entry):
            return eod.build_eod([ssk_row(entry, client="puravita")], rules)[D1].usage
        self.assertEqual(usage("Capsules", code, 2)["PVT001"], 2)
        self.assertEqual(usage("Capsules, 360 count (bottle) " + "long title " * 15, code, 2)["PVT001"], 2)
        self.assertEqual(usage(None, code, 2)["PVT001"], 2)               # the code alone still identifies it
        for bad in (f"X); 2x Capsules ({code}", f"X) ({code}", code + " " * 300 + "x", code + ";", f"({code})"):
            with self.subTest(bad):
                self.assertIsNone(usage("Capsules", bad))


class ShopifyLineTests(unittest.TestCase):
    SHOP = [item(HEAD[0], 2, HEAD[1])]

    def test_an_altered_line_withholds_the_shopify_side(self):
        clear = compare([order("#1", [*self.SHOP, item("Shower Hose", 1, "shower hose")])],
                        [row(1, f"{GOOD}; 1x Shower Hose", order="#1")], SHEET)
        self.assertEqual((clear["withheld"], clear["totals"][SHOPIFY], clear["totals"][REST]), ([], 3, 0))
        for name, code in WRONG:
            with self.subTest(name=name, code=code):
                out = compare([order("#1", [*self.SHOP, item(name, 1, code)])], [row(1, GOOD, order="#1")], SHEET)
                self.assertEqual(set(out["withheld"]), {SHOPIFY, DIFF, WAIT, REST})
                for part in [*out["rows"], out["totals"]]:
                    self.assertEqual([part[k] for k in (SHOPIFY, DIFF, WAIT, REST)], [None] * 4)
                self.assertEqual((out["totals"][SHIPPED], out["totals"][SHEET_DIFF] is None), (2, False))

    def test_other_clients_shopify_lines_are_read_as_before(self):
        rules = client_rules.package("puravita")
        for name, code in (("Capsules", "CAP-MAGNESIUM-360"), ("Capsules; 360", "CAP-MAGNESIUM-360"), ("Capsules", "(CAP-MAGNESIUM-360)")):
            with self.subTest(name=name, code=code):
                out = daily_orders.shopify_usage(rules, {"items": [item(name, 2, code)]})
                self.assertEqual((out.usage["PVT001"], out.unknown_items), (2, []))


class OrderCheckTests(unittest.TestCase):
    def flags(self, shop, shipped, client="muravai"):
        parcel = ssk_shipments.to_row(shipment(*shipped), client)
        return order_check.check(client, parcel, [{**order("#1", shop), "fulfillment_count": 1}])["flags"]

    def test_exact_items_are_compared(self):
        self.assertEqual(self.flags([item(*HOSE[:1], 1, HOSE[1])], [HOSE]), [])
        self.assertEqual(self.flags([item(*HOSE[:1], 2, HOSE[1])], [HOSE]), ["items_differ"])

    def test_an_altered_line_on_either_side_is_unverified(self):
        for name, code in WRONG:
            with self.subTest(name=name, code=code):
                self.assertEqual(self.flags([item(name, 1, code)], [HOSE]), ["items_unverified"])
                self.assertEqual(self.flags([item(HOSE[0], 1, HOSE[1])], [(name, code)]), ["items_unverified"])
                self.assertEqual(self.flags([item(name, 1, code)], [(name, code)]), ["items_unverified"])
        for entry in NOT_TEXT:
            with self.subTest(entry):
                self.assertEqual(self.flags([item(HOSE[0], 1, HOSE[1])], [entry]), ["items_unverified"])

    def test_another_clients_long_name_is_still_compared_by_its_code(self):
        code, title = "CAP-MAGNESIUM-360", "Capsules " + "long title " * 15
        self.assertEqual(self.flags([item(title, 1, code)], [(title, code)], "puravita"), [])
        self.assertEqual(self.flags([item("Capsules", 1, code)], [("Capsules", f"X) ({code}")], "puravita"), ["items_unverified"])


if __name__ == "__main__":
    unittest.main()
