"""Regression checks for the staging hotfix: mode banner text and inventory problem kinds."""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).parent
JS = (ROOT / "static" / "workspace.js").read_text()
CSS = (ROOT / "static" / "workspace.css").read_text()
HTML = (ROOT / "templates" / "workspace.html").read_text()


class ModeNoticeTests(unittest.TestCase):
    def test_status_text_never_goes_into_the_icon_span(self):
        # #mode-notice is itself a div, so "div span" matched the .notice-icon span and the
        # long status text was written into the small "i" icon, overlapping the heading.
        self.assertNotIn('querySelector("div span")', JS)
        self.assertEqual(JS.count('querySelector(":scope > div > span")'), 1)  # one place writes it, for every mode

    def test_template_keeps_icon_outside_the_message_div(self):
        block = re.search(r'id="mode-notice".*?</div>\s*</div>', HTML, re.S)
        self.assertIsNotNone(block)
        self.assertIn("notice-icon", block.group(0))


class InventoryProblemKindTests(unittest.TestCase):
    def test_unmapped_failed_and_review_are_labelled_separately(self):
        self.assertIn('error_code==="not_configured"?["unmapped"', JS)
        self.assertIn('["failed"', JS)
        self.assertIn('["review"', JS)
        self.assertIn("no Sheet connected", JS)

    def test_read_error_tile_excludes_unmapped_sheets(self):
        self.assertIn('s.error&&s.error_code!=="not_configured"', JS)
        self.assertIn("Read errors", HTML)
        self.assertNotIn("Source errors", HTML)

    def test_each_kind_has_its_own_style(self):
        self.assertIn(".source-problem.review strong", CSS)
        self.assertIn(".source-problem.unmapped strong", CSS)


class LoadingStateTests(unittest.TestCase):
    def test_stores_still_loading_never_show_zero(self):
        # After a restart every store is re-read in the background; until then the page
        # must say it is loading, not show 0 shipments as if nothing were stalled.
        # Every count goes through amount(); test_panels.js (#117) checks what the page then shows.
        self.assertIn('kind==="loading"?"…"', JS)
        self.assertIn("Loading shipments from ShipSidekick", JS)

    def test_the_page_checks_ages_with_the_same_limits_as_the_server(self):
        # The page refuses a row whose tier and days disagree (#117), so both sides must share their limits.
        from datetime import datetime, timedelta, timezone
        from tracking import classify
        limits = {name: (int(low), int(high) if high != "Infinity" else 10 ** 6)
                  for name, low, high in re.findall(r"(\w+):\[(\d+),(\d+|Infinity)\]", re.search(r"const tierDays = (.*)", JS).group(1))}
        now = datetime(2026, 12, 29, tzinfo=timezone.utc)
        for days in range(40):
            row = classify({"carrier_status": "in_transit", "last_movement_at": (now - timedelta(days=days)).isoformat()}, now)
            low, high = limits[row["tier"]]
            self.assertTrue(low <= row["days"] <= high, row)
            self.assertIs(row["never_scanned"], False)

    def test_sample_shipments_never_share_an_id(self):
        # The page leaves out rows that share an ID (#117), so the sample rows must each have their own.
        from tracking import sample_shipments
        ids = [row["id"] for row in sample_shipments()]
        self.assertEqual(len(set(ids)), len(ids))


if __name__ == "__main__":
    unittest.main()
