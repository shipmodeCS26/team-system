"""#123 part A: a Muravai shipped item counts only when its whole text is a documented name.

Everything else is unknown, so its day is withheld (part B, test_held_days.py). Made-up shipments only.
"""
import unittest
from datetime import date

import eod
import muravai_rules
import ssk_compare
import ssk_sales
from test_daily_orders import compare, item, order
from test_held_days import D1, D2, GOOD, SHEET, SHIPPED, SHOPIFY
from test_muravai_rules import FULL, row

RULES = muravai_rules.RULES
USAGE = ("MUR001", "MUR002", "MUR003", "MUR004", "MUR005")
WRONG_MARK = "\u201a\u00d1\u00a2"  # the trademark sign as one source wrongly encodes it, exactly
# Item text and what 2 of it use, as (3-packs, showerheads, kits, hoses, brackets).
KNOWN = {
    "Replacement Filters (3 Pack) (3 filters)": (2, 0, 0, 0, 0),
    "Replacement Filters (3 Pack)": (2, 0, 0, 0, 0),
    "Replacement Filters (3 filters)": (2, 0, 0, 0, 0),
    "Replacement Filters, 3-Pack": (2, 0, 0, 0, 0),
    "Replacement Filters, 3-Pack (3 filters)": (2, 0, 0, 0, 0),
    "THE FILTERED SHOWERHEAD\u2122\ufe0f (showerhead)": (0, 2, 0, 0, 0),
    "THE FILTERED SHOWERHEAD\u2122 (showerhead)": (0, 2, 0, 0, 0),
    "THE FILTERED SHOWERHEAD\u201a\u00d1\u00a2 (showerhead)": (0, 2, 0, 0, 0),    # the trademark sign, wrongly encoded
    "THE FILTERED SHOWERHEAD (showerhead)": (0, 2, 0, 0, 0),
    "THE FILTERED SHOWERHEAD\u2122\ufe0f": (0, 2, 0, 0, 0),
    "Filtered Showerhead": (0, 2, 0, 0, 0),
    "Connector Kit": (0, 0, 2, 0, 0),
    "Shower Hose (shower hose)": (0, 0, 0, 2, 0),
    "Shower Hose": (0, 0, 0, 2, 0),
    "Shower connector (shower connector)": (0, 0, 0, 0, 2),
    "Shower Connector": (0, 0, 0, 0, 2),
}
TAPE = ("Teflon Tape", "1x Teflon Tape", "Teflon Tape (Teflon Tape-360-USA)", "1x Teflon Tape (Teflon Tape-360-USA)")
SETS = ("Shower Hose & Connector Set (hose and connector set)", "Shower Hose & Connector Set", "hose and connector set",
        "THE FILTERED SHOWERHEAD (showerhead + hose and connector set)", "Shower Hose and Shower connector",
        "Shower Hose + Shower Connector", "Shower Hose, Shower Connector", "Shower Hose / Shower Connector",
        "Filtered Showerhead Replacement Filters (3 Pack)", "SHOWER ENHANCEMENT KIT (1x hose and connector)",
        "Complete Shower Set", "Connector Kit and Filtered Showerhead", "Shower Hose Connector Kit", "Connector Kit Box",
        "Connector Kit (Teflon Tape-360-USA)")
SINGLES = ("Replacement Filters (1filter)", "Replacement Filters (1 filter)", "Single Replacement Filters",
           "Replacement Filters (3 Pack) (1filter)", "Replacement Filters (3 Pack) (1 filter)",
           "Replacement Filters, 3-Pack (1filter)", "Replacement Filters (1 Pack) (3 filters)")
NO_PROOF = ("Replacement Filters", "Replacement Filters (6 Pack)", "Replacement Filters (6 Pack) (3 filters)",
            "Replacement Filters (33 Pack)", "Replacement Filters (3 Pack) (3 Pack)", "Replacement Filters (3 filters) (3 Pack)",
            "2x Replacement Filters (3 Pack)", "Replacement Filters (3 Pack) (MUR-F3)", "Muravai Replacement Filters (3 Pack)")
OTHER_CODES = ("Shower Hose (1filter)", "Shower Hose (shower connector)", "Shower connector (shower hose)", "Shower Hose (H)",
               "Shower Hose (shower hose) (showerhead)", "THE FILTERED SHOWERHEAD (3 filters)",
               "THE FILTERED SHOWERHEAD (shower hose)", "Teflon Tape (shower hose)", "2x Teflon Tape",
               "1x 1x Teflon Tape", "3x Shower Hose", "1x Shower Hose", "Connector Kit (1filter)")
TEXT_TRICKS = ("THE FILTERED SHOWERHEAD\u201a\u00d1\u00a2 and hose (showerhead)", "\u2122 THE FILTERED SHOWERHEAD",
               "THE FILTERED \u2122 SHOWERHEAD", "THE FILTERED SHOWERHEAD\u201a (showerhead)", "Shower Hose\u2122",
               "Shower Hose\u201a\u00d1\u00a2 (shower hose)", "THE FILTERED SHOWERHEAD\u2122\u2122 (showerhead)",
               "THE FILTERED SHOWERHEAD. (showerhead)", "Shower-Hose", "Shower Hose.", "Shower Hose ()", "Shower Hose*",
               "Shower Hose (shower hose", "ShowerHose", "Shower Hoses", "New Shower Hose", "Mystery Widget")
UNKNOWN = SETS + SINGLES + NO_PROOF + OTHER_CODES + TEXT_TRICKS


def used(items):
    return tuple(muravai_rules.order_usage(items).usage[sku] for sku in USAGE)


class ExactItemTests(unittest.TestCase):
    def test_every_documented_name_counts_as_before(self):
        for text, expected in KNOWN.items():
            with self.subTest(text):
                result = muravai_rules.order_usage(f"2x {text}")
                self.assertEqual((used(f"2x {text}"), result.unknown_items, result.flags), (expected, [], []))

    def test_case_and_spacing_do_not_matter(self):
        for text, expected in KNOWN.items():
            lower = WRONG_MARK.join(part.lower() for part in text.split(WRONG_MARK))  # that spelling has one form only
            for changed in (text.upper(), lower, text.replace(" ", "  "), text.replace(" ", "\u00a0")):
                with self.subTest(changed):
                    self.assertEqual(used(f"2x {changed}"), expected)

    def test_only_the_documented_wrong_encoding_is_accepted(self):
        for mark, expected in ((WRONG_MARK, 2), ("\u201a\u00f1\u00a2", 0), ("\u00e2\u201e\u00a2", 0)):
            for name in ("THE FILTERED SHOWERHEAD", "the filtered showerhead"):
                with self.subTest(mark=mark, name=name):
                    result = muravai_rules.order_usage(f"2x {name}{mark} (showerhead)")
                    self.assertEqual((result.usage["MUR002"], bool(result.unknown_items)), (expected, not expected))

    def test_every_tape_name_makes_a_kit_with_its_hose_and_connector(self):
        for tape in TAPE:
            with self.subTest(tape):
                result = muravai_rules.order_usage(f"2x {tape}; 3x Shower Hose; 2x Shower connector")
                self.assertEqual((tuple(result.usage.values()), result.unknown_items, result.flags), ((0, 0, 2, 1, 0), [], []))

    def test_every_other_text_is_unknown_and_named(self):
        for text in UNKNOWN:
            with self.subTest(text):
                result = muravai_rules.order_usage(f"1x {text}")
                self.assertEqual((sum(result.usage.values()), result.raw, result.unknown_items), (0, {}, [text]))

    def test_an_unknown_item_never_hides_or_changes_the_clear_lines(self):
        for text in UNKNOWN:
            for items in (f"1x {text}; {FULL}", f"{FULL}; 1x {text}"):
                with self.subTest(items):
                    result = muravai_rules.order_usage(items)
                    self.assertEqual((tuple(result.usage.values()), result.unknown_items), ((2, 2, 1, 0, 0), [text]))

    def test_a_quantity_of_zero_or_none_is_unknown_for_a_known_name(self):
        for items in ("0x Shower Hose", "Shower Hose"):
            with self.subTest(items):
                self.assertEqual(muravai_rules.order_usage(items).unknown_items, ["Shower Hose"])


class UnchangedTests(unittest.TestCase):
    """Stock cards and Shopify listings keep their own looser name match (`classify`)."""

    def test_the_catalogue_match_is_untouched(self):
        for text, kind in {"Replacement Filters": "filter", "Muravai Shower Hose (H)": "hose", "Connector Kit Box": "kit",
                           "Shower Hose & Connector Set": "hose", "Mystery": None}.items():
            self.assertEqual(muravai_rules.classify(text), kind)
        for product, variant, sku in (("Replacement Filters", "3 pack", "MUR001"), ("Replacement Filters", "6 pack", None),
                                      ("Muravai Shower Hose", "", "MUR004"), ("Shower Hose & Connector Set", "", None)):
            self.assertEqual(muravai_rules.shopify_match({"product": product, "variant": variant})["sku"], sku)


class HeldOutputTests(unittest.TestCase):
    """The wordings from the issue, through the outputs that used to show a wrong number."""
    ITEMS = (SETS[0], SETS[3], SINGLES[0], SINGLES[1], SINGLES[3], NO_PROOF[0])

    def test_the_day_is_withheld_named_and_recovers(self):
        for text in self.ITEMS:
            with self.subTest(text):
                days = eod.build_eod([row(1, GOOD), row(2, f"1x {text}"), row(3, GOOD, created="9/2/26")], RULES)
                report = days[D1]
                self.assertEqual((report.usage, report.usage_by_origin, report.total_units), (None, None, None))
                message = eod.eod_message(report, labels=RULES.labels)
                self.assertIn("INCOMPLETE", message)
                self.assertIn(text, message)
                self.assertEqual(days[D2].usage["MUR002"], 2)
                self.assertEqual(eod.build_eod([row(1, GOOD), row(2, f"1x {text}", voided="Yes")], RULES)[D1].total_units, 2)

    def test_shopify_and_shipped_columns_withhold_on_their_own_side(self):
        shop = [item("THE FILTERED SHOWERHEAD", 2, "showerhead")]
        shipped = compare([order("#1", shop)], [row(1, f"{GOOD}; 1x {SETS[0]}", order="#1")], SHEET)
        self.assertEqual((shipped["totals"][SHIPPED], shipped["totals"][SHOPIFY]), (None, 2))
        ordered = compare([order("#1", [*shop, item("Replacement Filters", 1, "1filter")])], [row(1, GOOD, order="#1")], SHEET)
        self.assertEqual((ordered["totals"][SHIPPED], ordered["totals"][SHOPIFY]), (2, None))

    def test_the_text_built_from_shipsidekick_is_read_by_the_same_rule(self):
        def text(name, sku):
            return ssk_sales.items_text({"packages": [{"lineItems": [
                {"quantity": 2, "productVariant": {"sku": sku, "product": {"name": name}}}]}]})
        self.assertEqual(ssk_compare._usage(RULES, text("Replacement Filters (3 Pack)", "3 filters")), (2, 0, 0, 0, 0))
        for name, sku in (("Replacement Filters", "1filter"), ("Shower Hose & Connector Set", "hose and connector set")):
            with self.subTest(sku):
                self.assertIsNone(ssk_compare._usage(RULES, text(name, sku)))


if __name__ == "__main__":
    unittest.main()
