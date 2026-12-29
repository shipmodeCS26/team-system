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
        limits = [(name, float(most.replace("Infinity", "inf")))
                  for name, most in re.findall(r"(\w+):(\d+|Infinity)", re.search(r"const tierDays = \{(.*?)\}", JS).group(1))]
        now = datetime(2026, 12, 29, tzinfo=timezone.utc)
        for days in range(40):
            row = classify({"carrier_status": "in_transit", "last_movement_at": (now - timedelta(days=days)).isoformat()}, now)
            self.assertEqual(row["tier"], next(name for name, most in limits if row["days"] <= most))
            self.assertIs(row["never_scanned"], False)

    def test_the_page_accepts_exactly_what_the_server_sends(self):
        # Every status, date and age through the real tracking.classify, then the page's own row check (#117):
        # all the server's rows must be accepted, and refused once their tier is changed to any other one.
        import itertools, json, shutil, subprocess
        from datetime import datetime, timedelta, timezone
        from tracking import STATUS, classify
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        now, rows = datetime(2026, 12, 29, 10, tzinfo=timezone.utc), []
        ago = lambda n: None if n is None else (now - timedelta(days=n, hours=1)).isoformat()
        for status, scan, shipped, label in itertools.product(sorted(STATUS), (None, 0, 4, 5, 6, 7, 9, 10, 40), (None, 12), (None, 2, 12)):
            rows.append(dict(classify({"carrier_status": status, "last_movement_at": ago(scan), "shipped_at": ago(shipped), "label_created_at": ago(label)}, now),
                             id=len(rows) + 1, client_id="a", carrier="usps"))
        names = re.search(r"^const tierNames = .*$", JS, re.M).group(0)
        checks = JS[JS.index("const wholeNumber"):JS.index("// Sorts an answer's rows once.")]
        script = names + checks + """
const {rows,now}=JSON.parse(require("fs").readFileSync(0,"utf8")), at=Date.parse(now);
const refused=rows.filter(r=>!usableRow(r,at)), wrong=rows.flatMap(r=>Object.keys(tierNames).filter(t=>t!==r.tier&&usableRow({...r,tier:t},at)).map(t=>[t,r]));
console.log(JSON.stringify([rows.length,refused.slice(0,3),wrong.slice(0,3)]));"""
        done = subprocess.run(["node", "-e", script], input=json.dumps({"rows": rows, "now": now.isoformat()}), capture_output=True, text=True, timeout=30)
        self.assertEqual(done.stderr, "")
        self.assertEqual(json.loads(done.stdout), [len(rows), [], []])
        self.assertEqual({row["tier"] for row in rows}, {"critical", "urgent", "watch", "monitoring", "delivered", "cancelled", "data_gap"})

    def test_sample_shipments_never_share_an_id(self):
        # The page leaves out rows that share an ID (#117), so the sample rows must each have their own.
        from tracking import sample_shipments
        ids = [row["id"] for row in sample_shipments()]
        self.assertEqual(len(set(ids)), len(ids))


if __name__ == "__main__":
    unittest.main()
