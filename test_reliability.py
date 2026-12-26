"""Ways a wrong answer, a lost task or a duplicate reship could still get through (PR 110 review).
Synthetic data only; no network."""
import contextlib
import json
import os
import pathlib
import subprocess
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import ledger
import ssk_sales
import ssk_shipments
import ssk_source
import test_agents as base
import test_ledger
from agents import gate, jobs, my_day, orders, reship, schedule
from agents.sources import LiveSources
from agents.store import Store, default_path, stamp
from test_agents import CLIENT, CODE, NOW, AgentCase, row

HOUR = timedelta(hours=1)


class ReshipCase(AgentCase):
    def open(self, **changes):
        args = {"client_id": CLIENT, "order": "#1001", "shipment_id": "S1", "sku": CODE, "quantity": 1,
                "reason": "lost", **changes}
        return reship.open_case(self.store, now=NOW, **args)

    def confirm(self, case, *kinds, now=NOW):
        for kind in kinds:
            reship.confirm(self.store, case, kind, "Gly", "seen", now)

    def state(self, case, now=NOW):
        return reship.check(self.store, self.sources, case, now)["state"]

    def approved(self, **changes):
        case = self.open(**changes)
        self.confirm(case, "address", "activity_log")
        reship.approve(self.store, self.sources, case, "Gly", NOW)
        return case

    def titles(self):
        return " | ".join(t["title"] + " " + t["next_step"] for t in self.store.open_tasks())


class FollowTests(ReshipCase):
    def test_a_cut_off_list_never_says_create_it(self):
        self.approved()
        self.sources.order_truncated = True
        self.assertEqual(self.run_job("reships")["clients"][CLIENT]["state"], "FAILED")
        self.assertNotIn("not created yet", self.titles())
        self.assertIn("Do not create", self.titles())

    def test_a_failed_read_never_says_create_it(self):
        self.approved()
        with patch.object(self.sources, "order", side_effect=ssk_source.SourceError("unavailable")):
            self.run_job("reships")
        self.assertNotIn("not created yet", self.titles())
        self.assertIn("Do not create", self.titles())

    def test_one_broken_case_does_not_stop_the_others(self):
        self.approved()
        self.sources.order_rows.append(row("T1", "#2002"))
        self.approved(order="#2002", shipment_id="T1")
        real = self.sources.order

        def order(client_id, name):
            if name == "#1001":
                raise ValueError("not JSON")
            return real(client_id, name)
        with patch.object(self.sources, "order", side_effect=order):
            self.run_job("reships")
        self.assertIn("#2002: approved, not created yet", self.titles())
        self.assertIn("#1001: could not check", self.titles())

    def test_another_item_is_not_taken_as_the_reship(self):
        self.sources.order_rows = [{**row(), "items": [{"sku": CODE, "name": "M", "qty": 1},
                                                       {"sku": "ZINC", "name": "Z", "qty": 1}]}]
        self.sources.stock = self.two_products
        magnesium, zinc = self.approved(), self.approved(sku="ZINC")
        self.sources.order_rows.append(row("S2", "#1001-R", "delivered", 0, 1, qty=1))
        self.run_job("reships")
        self.assertEqual(self.store.case(magnesium)["state"], "CLOSED")
        self.assertEqual(self.store.case(zinc)["state"], "APPROVED")

    def two_products(self, ids):
        source = base.FakeSources().stock(ids)[0]
        return [{**source, "levels": [{**source["levels"][0], "sku": sku} for sku in (CODE, "ZINC")]}]

    def test_a_shipment_with_other_items_is_shown_to_a_person(self):
        self.approved()
        self.sources.order_rows.append(row("S2", "#1001-R", sku="ELSE"))
        self.run_job("reships")
        self.assertIn("check a new shipment", self.titles())
        self.assertNotIn("not created yet", self.titles())

    def test_a_return_label_is_not_the_reship(self):
        case = self.approved()
        self.sources.order_rows.append({**row("S2", "#1001", "delivered", 0), "is_return": True})
        self.run_job("reships")
        self.assertEqual(self.store.case(case)["state"], "APPROVED")

    def test_one_shipment_is_not_counted_for_two_cases(self):
        self.sources.order_rows = [row("S1"), row("S3")]
        first = self.open()
        second = self.open(shipment_id="S3")
        for case in (first, second):
            reship.check(self.store, self.sources, case, NOW)
            self.confirm(case, "address", "activity_log", "other_shipments")
            reship.approve(self.store, self.sources, case, "Gly", NOW)
        self.sources.order_rows.append(row("S2", "#1001-R", "delivered", 0, qty=1))
        self.run_job("reships")
        self.assertEqual([self.store.case(c)["state"] for c in (first, second)], ["CLOSED", "APPROVED"])

    def test_a_voided_reship_comes_back_to_a_person(self):
        case = self.approved()
        self.sources.order_rows.append(row("S2", "#1001-R", "pre_transit", None, 0))
        self.run_job("reships")
        self.sources.order_rows[-1]["carrier_status"] = "cancelled"
        self.run_job("reships", NOW + HOUR)
        again = self.store.case(case)
        self.assertEqual((again["state"], again["approved_by"], again["confirmations"]), ("NEEDS_INFO", None, {}))
        self.assertIn("voided", " ".join(t["reason"] for t in self.store.open_tasks()))

    def test_a_reship_that_vanishes_is_shown(self):
        self.approved()
        self.sources.order_rows.append(row("S2", "#1001-R", "pre_transit", None, 0))
        self.run_job("reships")
        self.sources.order_rows.pop()
        self.run_job("reships", NOW + HOUR)
        self.assertIn("no longer shows", self.titles())

    def test_an_approved_case_is_read_again_before_it_can_be_rejected(self):
        case = self.approved()
        self.sources.order_rows.append(row("S2", "#1001-R", "pre_transit", None, 0))
        with self.assertRaises(reship.Refused):
            reship.reject(self.store, self.sources, case, "Gly", "not needed", NOW)
        self.assertEqual(self.store.case(case)["state"], "CREATED")

    def test_it_can_be_rejected_when_nothing_was_created(self):
        case = self.approved()
        self.assertEqual(reship.reject(self.store, self.sources, case, "Gly", "no", NOW)["state"], "REJECTED")


class EvidenceTests(ReshipCase):
    def test_a_reship_under_another_name_must_be_explained(self):
        for name in ("RESHIP #1001", "R-1001", None):
            self.store = Store(self.path + str(name)[:3])
            self.sources.order_rows = [row("S1"), row("S2", name)]
            case = self.open()
            self.confirm(case, "address", "activity_log")
            self.assertEqual(self.state(case), "NEEDS_INFO", name)
            self.assertIn("other_shipments", [c["name"] for c in self.store.case(case)["checks"]])

    def test_a_reason_the_carrier_contradicts_is_blocked(self):
        for reason, status, moved in (("never_shipped", "in_transit", 0), ("never_shipped", "delivered", 1),
                                      ("lost", "unknown", None), ("lost", "cancelled", None),
                                      ("lost", "return_to_sender", 9)):
            self.store = Store(self.path + reason + status)
            self.sources.order_rows = [row(status=status, moved=moved)]
            case = self.open(reason=reason)
            self.confirm(case, "address", "activity_log")
            self.assertEqual(self.state(case), "NEEDS_INFO", (reason, status))

    def test_a_label_never_scanned_can_be_never_shipped(self):
        self.sources.order_rows = [row(status="pre_transit", moved=None)]
        case = self.open(reason="never_shipped")
        self.confirm(case, "address", "activity_log")
        self.assertEqual(self.state(case), "READY_FOR_APPROVAL")

    def test_confirmations_expire_after_a_day(self):
        case = self.open()
        self.confirm(case, "address", "activity_log")
        self.assertEqual(self.state(case, NOW + 23 * HOUR), "READY_FOR_APPROVAL")
        with self.assertRaises(reship.Refused):
            reship.approve(self.store, self.sources, case, "Gly", NOW + 25 * HOUR)

    def test_a_confirmation_covers_only_the_shipments_that_were_shown(self):
        case = self.open()
        self.sources.order_rows = [row("S1"), row("S2"), row("S3")]
        self.state(case)
        with self.assertRaises(reship.Refused):
            reship.confirm(self.store, case, "other_shipments", "Gly", "S2 is a split", NOW, covers=["S2"])
        reship.confirm(self.store, case, "other_shipments", "Gly", "both split", NOW, covers=["S3", "S2"])

    def test_the_other_shipments_are_named(self):
        case = self.open()
        self.sources.order_rows = [row("S1"), row("S2", "#1001-R")]
        self.state(case)
        self.assertIn("#1001-R", next(c["detail"] for c in self.store.case(case)["checks"]
                                      if c["name"] == "other_shipments"))


class VoidTests(unittest.TestCase):
    def status(self, void):
        raw = {"id": "1", "voidStatus": void, "tracker": {"status": "in-transit"}, "createdAt": "2026-12-01T00:00:00Z"}
        return ssk_shipments.to_row(raw, CLIENT)

    def test_only_a_real_void_cancels_a_label(self):
        self.assertEqual([self.status(v)["carrier_status"] for v in ("denied", "pending", "approved", None)],
                         ["in_transit", "in_transit", "cancelled", "in_transit"])
        self.assertTrue(self.status("pending")["void_pending"])

    def test_a_denied_void_still_counts_as_used_stock(self):
        rows = [ssk_sales.to_sales_row({"createdAt": "2026-12-01T00:00:00Z", "voidStatus": v}, "o")["Voided"]
                for v in ("denied", "pending", "approved")]
        self.assertEqual(rows, ["", "", "yes"])

    def test_labels_and_returns_are_counted(self):
        raw = {"id": "1", "returnOrder": {"id": "r"}, "packages": [
            {"shippingLabel": {"trackingCode": "A"}}, {"shippingLabel": {"trackingCode": "B"}}]}
        made = ssk_shipments.to_row(raw, CLIENT)
        self.assertEqual((made["label_count"], made["is_return"]), (2, True))


class OrderFactTests(AgentCase):
    def look(self, now=NOW):
        return orders.lookup(self.store, self.sources, CLIENT, "#1001", now)

    def test_doubtful_records_are_not_quotable(self):
        for change in ({"label_count": 2}, {"tracking_number": ""}, {"carrier_status": "pre_transit"},
                       {"is_return": True}, {"void_pending": True}, {"order_number": None}):
            self.sources.order_rows = [{**row(), **change}]
            self.assertEqual([f["status"] for f in self.look()["facts"]], ["REVIEW"], change)

    def test_two_boxes_are_said(self):
        self.sources.order_rows = [{**row(), "label_count": 2}]
        self.assertIn("2 boxes", self.look()["facts"][0]["statement"])

    def test_a_newer_lookup_replaces_the_old_fact(self):
        slot = "{{fact:%d}}" % self.look()["facts"][0]["id"]
        self.assertTrue(gate.check(self.store, CLIENT, slot, NOW)["ok"])
        self.sources.order_rows = [row(status="return_to_sender", moved=0)]
        self.look(NOW + HOUR)
        result = gate.check(self.store, CLIENT, slot, NOW + HOUR)
        self.assertIn("newer", " ".join(result["problems"]))

    def test_a_lookup_that_finds_nothing_or_another_shipment_also_replaces_it(self):
        for rows in ([], [row("S7")]):
            self.sources.order_rows = [row()]
            slot = "{{fact:%d}}" % self.look()["facts"][0]["id"]
            self.sources.order_rows = rows
            self.look(NOW + HOUR)
            self.assertFalse(gate.check(self.store, CLIENT, slot, NOW + HOUR)["ok"], rows)

    def test_facts_of_one_split_order_can_be_used_together(self):
        self.sources.order_rows = [row("S1"), row("S2")]
        text = " ".join("{{fact:%d}}" % f["id"] for f in self.look()["facts"])
        self.assertTrue(gate.check(self.store, CLIENT, text, NOW)["ok"])

    def test_an_unreadable_answer_is_a_source_error(self):
        class Answer:
            status_code, headers = 200, {}

            def json(self):
                raise ValueError("html")
        with patch("ssk_source.requests.get", return_value=Answer()), \
                self.assertRaises(ssk_source.SourceError) as caught:
            ssk_source._get("k", "/orders")
        self.assertEqual(caught.exception.code, "read_failed")


class GateWordTests(AgentCase):
    def test_claims_and_promises_are_blocked_however_they_are_typed(self):
        for text in ("It is in\nstock.", "It is in-stock.", "It is on its\nway.", "We'll ship it.", "We\u2019ll replace it.",
                     "It will now ship.", "Your order has left our warehouse.", "We dispatched it.",
                     "It is out for delivery.", "We have plenty on hand.", "We ran out of it.", "Expect it in a few days.",
                     "It should reach you by Mon.", "It is stuck.", "It has gone out.", "It's coming.",
                     "We counted them.", "You will have it.", "in st\u200bock"):
            self.assertFalse(gate.check(self.store, CLIENT, text, NOW)["ok"], text)

    def test_ordinary_replies_still_pass(self):
        fact = "{{fact:%d}}" % self.fact()
        for text in (gate.HOLDING_REPLY, gate.HOLDING_REPLY + " Could you double-check the order number for me?",
                     f"Hi! Thanks for your patience. Here is the latest: {fact}. Let me know if you have questions."):
            self.assertEqual(gate.check(self.store, CLIENT, text, NOW)["problems"], [], text)


class StoreTests(AgentCase):
    def test_demo_never_uses_the_live_file(self):
        with patch.dict("os.environ", {"AGENTS_DB_PATH": "/data/agents.db", "AGENTS_DEMO": "true"}):
            self.assertNotEqual(default_path(), "/data/agents.db")
        with patch.dict("os.environ", {"AGENTS_DB_PATH": "/data/agents.db", "AGENTS_DEMO": "false"}):
            self.assertEqual(default_path(), "/data/agents.db")

    def test_an_older_run_cannot_close_or_overwrite_newer_work(self):
        task = {"client_id": CLIENT, "kind": "k", "priority": 1, "key": "a", "title": "new", "reason": "", "next_step": ""}
        ok = {CLIENT: {"state": "OK", "detail": ""}}
        self.store.claim("reships", "old", NOW)
        self.store.claim("reships", "new", NOW + HOUR)
        self.store.finish("reships", "new", "OK", ok, [task], [], NOW + HOUR)
        self.store.finish("reships", "old", "OK", ok, [], [], NOW)
        self.assertEqual(len(self.store.open_tasks()), 1)
        self.store.finish("reships", "old", "OK", ok, [{**task, "title": "old"}], [], NOW)
        self.assertEqual(self.store.open_tasks()[0]["title"], "new")
        self.store.finish("reships", "newest", "OK", ok, [], [], NOW + 2 * HOUR)
        self.store.finish("reships", "old", "OK", ok, [task], [], NOW)
        self.assertEqual(self.store.open_tasks(), [])

    def test_one_failed_client_is_tried_again(self):
        real, tries = self.sources.shipments, []

        def shipments(ids):
            tries.append(1)
            return real(ids) + [{"id": "muravai", "error_code": "unavailable", "error": "x"}]
        self.sources.shipments = shipments
        for minutes in range(0, 60, 5):
            schedule.tick(self.store, self.sources, NOW + timedelta(minutes=minutes))
        self.assertEqual(len(tries), 3)

    def test_a_daily_backup_can_be_opened_and_is_kept_two_weeks(self):
        self.fact()
        for day in range(20):
            self.store.backup(NOW + timedelta(days=day))
        files = sorted(pathlib.Path(self.path).parent.glob("backups/*.db"))
        self.assertEqual(len(files), 14)
        self.assertEqual(len(Store(str(files[-1])).facts(CLIENT)), 1)

    def test_a_backup_is_made_by_the_schedule_once_a_day(self):
        schedule.tick(self.store, self.sources, NOW)
        self.assertIsNone(self.store.backup(NOW + HOUR))


class JobTests(AgentCase):
    def test_returned_and_failed_parcels_are_listed_at_once(self):
        self.sources.shipment_rows = [row(status="return_to_sender", moved=0), row("S2", "#1002", "failure", 0)]
        self.run_job("shipments")
        text = " ".join(t["title"] + t["reason"] for t in self.store.open_tasks())
        for wanted in ("returned to sender", "delivery problem", "#1001", "#1002"):
            self.assertIn(wanted, text)

    def test_a_difference_stays_open_until_it_matches(self):
        self.sources.available = 41
        self.run_job("stock_check")
        real = self.sources.sheets
        self.sources.sheets = lambda ids: [{**real(ids)[0], "may_continue": True}]
        result = self.run_job("stock_check", NOW + HOUR)
        self.assertEqual(result["clients"][CLIENT]["state"], "PARTIAL")
        self.sources.sheets = lambda ids: [{**real(ids)[0], "as_of": ""}]
        self.run_job("stock_check", NOW + 2 * HOUR)
        self.assertIn("stock_difference", [t["kind"] for t in self.store.open_tasks()])
        self.sources.sheets, self.sources.available = real, 50
        self.run_job("stock_check", NOW + 3 * HOUR)
        self.assertNotIn("stock_difference", [t["kind"] for t in self.store.open_tasks()])

    def test_clients_that_were_not_checked_are_named(self):
        for name in jobs.JOBS:
            self.run_job(name)
        day = my_day.build(self.store, NOW)
        line = next(text for text in day["unchecked"] if text.startswith("Receiving"))
        self.assertIn("Muravai", line)
        self.assertNotIn("PuraVita", line)

    def test_a_source_that_disappears_closes_nothing(self):
        self.sources.shipment_rows = [row(moved=12)]
        self.run_job("shipments")
        self.sources.shipment_error = "not_configured"
        self.run_job("shipments", NOW + HOUR)
        self.assertEqual({t["kind"] for t in self.store.open_tasks()}, {"late_shipments", "source_lost"})

    def test_a_source_that_disappears_becomes_a_task(self):
        self.run_job("receiving")
        self.sources.incoming = lambda ids, today: [{"id": CLIENT, "available": False}]
        self.run_job("receiving", NOW + HOUR)
        self.assertIn("source_lost", [t["kind"] for t in self.store.open_tasks()])
        self.run_job("receiving", NOW + timedelta(days=9))
        self.assertEqual(self.store.open_tasks(), [])


class SwitchTests(unittest.TestCase):
    def test_a_source_that_is_switched_off_is_not_read(self):
        with patch.dict("os.environ", {"SSK_API_KEY_ALL": "k", "INVENTORY_SHEETS_JSON": "{}"}, clear=True), \
                patch("ssk_source._get", side_effect=AssertionError("read")), \
                patch("agents.sources.read_incoming", side_effect=AssertionError("read")), \
                patch("agents.sources.calculate_clients", side_effect=AssertionError("read")):
            live = LiveSources()
            for source in (live.shipments([CLIENT]), live.stock([CLIENT]), live.sheets([CLIENT]),
                           live.ledger([CLIENT]), live.incoming([CLIENT], NOW.date())):
                self.assertEqual(source[0]["error_code"], "not_configured")
            with self.assertRaises(ssk_source.SourceError):
                live.order(CLIENT, "#1")

    def test_a_broken_setting_is_a_failure_not_a_missing_source(self):
        env = {"INVENTORY_SHEETS_ENABLED": "true", "INVENTORY_LEDGER_ENABLED": "true"}
        with patch.dict("os.environ", env, clear=True), \
                patch("agents.sources.read_incoming", side_effect=ValueError("bad JSON")):
            self.assertEqual(LiveSources().incoming([CLIENT], NOW.date())[0]["error_code"], "settings_invalid")

    def test_agents_wait_for_shipsidekick_usage(self):
        import ledger_sources
        done = {"rows": [], "covered": [date(2026, 12, 20)], "read_at": NOW.isoformat()}

        class Reader:
            def __init__(self, *args): pass
            def approved_records(self, needed): return [], [], [], []
        with patch("ledger_sources.SheetReader", Reader), patch("ssk_sales.sales_source", return_value="ssk"), \
                patch("ssk_source.enabled", return_value=True), \
                patch("ssk_sales.read_sales", return_value=done) as read, \
                patch("ssk_sales.snapshot", side_effect=AssertionError("does not wait")):
            ledger_sources._cache.clear()
            result = ledger_sources.calculate_client("muravai", "x", {}, wait=True)
            ledger_sources._cache.clear()
        self.assertEqual(read.call_count, 1)
        self.assertNotIn("error_code", result)


class PageTests(base.WebTests):
    """Runs the page's own tests again with these added."""

    def test_the_client_is_named_on_drafts_and_cards(self):
        now = datetime.now(timezone.utc)
        self.store.add_draft("muravai", "Hello.", "Hello.", True, [], now)
        self.ready_case()
        page = self.web.get("/my-day", headers=self.auth).get_data(as_text=True)
        self.assertIn("For Muravai", page)
        self.assertIn("PuraVita · Order #1001", page)

    def test_unchecked_clients_are_on_the_page(self):
        now = datetime.now(timezone.utc)
        jobs.run(self.store, "receiving", self.sources, now)
        self.assertIn("Not checked", self.web.get("/my-day", headers=self.auth).get_data(as_text=True))

    def test_an_old_page_cannot_confirm_a_shipment_it_did_not_show(self):
        now = datetime.now(timezone.utc)
        case = reship.open_case(self.store, CLIENT, "#1001", "S1", CODE, 1, "lost", now)
        self.sources.order_rows = [row("S1"), row("S2")]
        reship.check(self.store, self.sources, case, now)
        page = self.web.get("/my-day", headers=self.auth, base_url="https://localhost").get_data(as_text=True)
        self.assertIn('name="covers" value="S2"', page)
        token = base.re.search(r'name="csrf" value="([0-9a-f]+)"', page).group(1)
        self.sources.order_rows.append(row("S3"))
        reship.check(self.store, self.sources, case, now)
        sent = self.post(case, "confirm", kind="other_shipments", by="Gly", note="split", covers="S2", csrf=token)
        self.assertEqual(sent.status_code, 409)


class BalanceDisplayTests(unittest.TestCase):
    def render(self, sku):
        source = pathlib.Path("static/workspace.js").read_text()
        body = source[source.index("function renderCalculated(){"):]
        body = body[:body.index("\n}\n") + 3]
        script = ("const els={};const $=id=>els[id]=els[id]||{};const esc=x=>String(x??'');const clientName=x=>x;"
                  "const usageSource=()=>'';const state={calculated:[{client_id:'c',skus:[" + json.dumps(sku) + "]}]};"
                  + body + "renderCalculated();console.log(els['calculated-rows'].innerHTML)")
        return subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout

    SKU = {"sku": "A1", "label": "A", "usage": 0, "receipts": 0, "adjustments": 0, "calculated": None, "basis": "APPROVED",
           "status": "INCOMPLETE", "reasons": [], "notes": [],
           "baseline": {"quantity": 100, "date": "2026-12-18", "timing": "after_processing", "approved_by": "C"}}

    def test_a_withheld_balance_shows_no_zero(self):
        self.assertNotIn("<td>0</td>", self.render(self.SKU))

    def test_a_balance_says_the_day_it_covers(self):
        shown = self.render({**self.SKU, "calculated": 95, "usage": 5,
                             "calculated_through": {"date": "2026-12-20", "moment": "end of day"}})
        self.assertIn("through 2026-12-20", shown)

    def test_the_evidence_table_uses_the_covered_day_for_every_balance(self):
        line = next(l for l in pathlib.Path("static/workspace.js").read_text().splitlines() if "Provisional ·" in l)
        self.assertNotIn('basis==="ESTIMATE"&&x.calculated.calculated_through', line)


class MidnightTests(AgentCase):
    MIDNIGHT = datetime(2026, 12, 21, 5, 10, tzinfo=timezone.utc)      # Dec 21, 12:10 AM Eastern

    def setUp(self):
        super().setUp()
        self.sources.ledger_rows = [{"sku": "PVT001", "label": "Magnesium", "calculated": 50, "status": "REVIEW",
                                     "reasons": [ledger.NOT_RECONCILED],
                                     "calculated_through": {"date": "2026-12-20", "moment": "end of day"}}]

    def reasons(self):
        return " ".join(t["reason"] for t in self.store.open_tasks() if t["kind"].startswith("stock"))

    def test_stock_read_at_midnight_is_compared_with_the_same_day(self):
        schedule.tick(self.store, self.sources, self.MIDNIGHT)
        self.sources.available = 12        # later in the day: must not be used
        self.run_job("ledger")
        self.assertIn("50 available", self.reasons())
        found = self.store.comparisons(CLIENT)
        self.assertEqual([(c["day"], c["calculated"], c["available"]) for c in found], [("2026-12-20", 50, 50)])

    def test_a_reading_taken_later_in_the_day_is_not_used(self):
        schedule.tick(self.store, self.sources, NOW)
        self.run_job("ledger", NOW + HOUR)
        self.assertEqual(self.store.comparisons(CLIENT), [])
        self.assertIn("No midnight", self.reasons())

    def test_an_incomplete_reading_is_not_kept(self):
        real = self.sources.stock
        self.sources.stock = lambda ids: [{**real(ids)[0], "truncated": True}]
        schedule.tick(self.store, self.sources, self.MIDNIGHT)
        self.assertIsNone(self.store.stock_at(CLIENT, "2026-12-20"))

    def test_a_difference_becomes_a_task_and_nothing_becomes_verified(self):
        self.sources.available = 41
        schedule.tick(self.store, self.sources, self.MIDNIGHT)
        self.run_job("ledger")
        self.assertIn("stock_midnight", [t["kind"] for t in self.store.open_tasks()])
        self.assertEqual([f["status"] for f in self.store.facts(CLIENT) if f["topic"] == "stock"], ["REVIEW"])


class LiveCheckTests(unittest.TestCase):
    """The connection check must notice each way a store could mislead the agents."""

    def answers(self, client="puravita", **change):
        slug = ssk_source.store_slug(client)
        orders_ = [{"id": f"{client}-o", "name": "#1", "organizationSlug": slug, "shipments": [{"id": f"{client}-s"}]}]
        data = {"/orders": orders_, "/shipments": [{"id": f"{client}-s", "createdAt": (NOW - timedelta(days=1)).isoformat(),
                "order": {"id": f"{client}-o", "name": "#1"}, "tracker": {"status": "delivered"}, "voidStatus": None}],
                "/inventory/levels": [], **change}

        def get(key, path, params=None, method="GET"):
            rows = data[path]
            if "from" in (params or {}) and path not in change:      # a store that obeys the date filter
                rows = [r for r in rows if params["from"][:10] <= r["createdAt"][:10] <= params["to"][:10]]
            return {"data": rows, "hasMore": False, "totalCount": len(rows)}
        return get

    def run_check(self, **change):
        from agents import live_check
        with patch("ssk_source.enabled", return_value=True), patch("ssk_source.api_key", return_value="k"), \
                patch("ssk_source._get", side_effect=self.answers(**change)):
            return {c["check"]: c["result"] for c in live_check.store("puravita", NOW)}

    def test_a_good_store_passes(self):
        self.assertEqual(set(self.run_check().values()), {"PASS"})

    def test_another_stores_order_fails(self):
        other = [{"id": "x", "name": "#1", "organizationSlug": "someone-else", "shipments": [{"id": "s"}]}]
        self.assertEqual(self.run_check(**{"/orders": other})["Only this store's orders come back"], "FAIL")

    def test_a_missing_shipment_in_the_search_fails(self):
        self.assertEqual(self.run_check(**{"/shipments": []})["Order search finds its shipments"], "FAIL")

    def test_an_ignored_date_filter_fails(self):
        old = [{"id": "puravita-s", "createdAt": "2026-01-01T00:00:00Z", "order": {"name": "#1"}, "tracker": {},
                "voidStatus": None}]
        self.assertEqual(self.run_check(**{"/shipments": old})["Date filter works"], "FAIL")

    def test_no_orders_is_unknown_not_a_pass(self):
        self.assertEqual(self.run_check(**{"/orders": []})["Only this store's orders come back"], "UNKNOWN")


class StoreIdentityTests(unittest.TestCase):
    """One main key opens every store, so each read must prove whose data came back."""

    def setUp(self):
        for patcher in (patch.dict("os.environ", {"SSK_API_ENABLED": "true"}), patch("ssk_source.api_key", return_value="k")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def orders(self, *slugs):
        rows = [{"id": str(n), "name": "#1", "organizationSlug": slug} for n, slug in enumerate(slugs)]
        return patch("ssk_source._get", return_value={"data": rows, "hasMore": False})

    def test_an_order_from_another_store_is_refused(self):
        from agents.sources import LiveSources
        for slugs in (("muravai",), ("puravita", "muravai"), (None,), ()):
            with self.subTest(slugs), self.orders(*slugs), self.assertRaises(ssk_source.SourceError) as caught:
                LiveSources().order("puravita", "#1")
            self.assertEqual(caught.exception.code, "wrong_store")

    def test_a_search_that_strays_into_another_store_is_refused(self):
        from agents.sources import LiveSources

        def get(key, path, params=None, method="GET"):
            slug = "muravai" if "search" in (params or {}) else "puravita"
            return {"data": [{"id": "1", "name": "#1", "organizationSlug": slug}] if path == "/orders" else [], "hasMore": False}
        with patch("ssk_source._get", side_effect=get), self.assertRaises(ssk_source.SourceError) as caught:
            LiveSources().order("puravita", "#1")
        self.assertEqual(caught.exception.code, "wrong_store")

    def test_the_right_store_is_read(self):
        from agents.sources import LiveSources
        with self.orders("puravita"):
            self.assertEqual(LiveSources().order("puravita", "#1")["orders"], 1)

    def test_a_store_that_is_not_proven_is_left_out_of_the_lists(self):
        from agents.sources import LiveSources
        for name, reader in (("shipments", "read_shipment_stores"), ("stock", "read_stores")):
            with self.subTest(name), self.orders("muravai"), \
                    patch(f"ssk_source.{reader}", side_effect=lambda ids: [{"id": i, "rows": []} for i in ids]):
                found = {s["id"]: s for s in getattr(LiveSources(), name)(["puravita", "muravai"])}
                self.assertEqual(found["puravita"]["error_code"], "wrong_store")
                self.assertNotIn("error_code", found["muravai"])


class ApproverTests(base.WebTests):
    """Who decided comes from the sign-in, and deciding is off until ShipMode says who may."""

    ON = {"RESHIP_APPROVERS": "owner", "AGENTS_DB_IS_PERSISTENT": "true"}

    def test_every_decision_is_off_by_default(self):
        with patch.dict("os.environ", {name: "" for name in self.ON}):
            case, token = self.ready_case(), self.token()
            for action in ("confirm", "approve", "reject"):
                sent = self.post(case, action, by="Gly", note="x", kind="address", csrf=token)
                self.assertEqual(sent.status_code, 403, action)
            self.assertEqual(self.store.case(case)["state"], "READY_FOR_APPROVAL")
            page = self.web.get("/my-day", headers=self.auth).get_data(as_text=True)
            self.assertNotIn("Approve reship</button>", page)

    def test_a_person_not_on_the_list_or_storage_that_can_be_wiped_blocks_it(self):
        for change in ({"RESHIP_APPROVERS": "someone-else"}, {"AGENTS_DB_IS_PERSISTENT": "false"}, {"AGENTS_DB_PATH": ""}):
            with self.subTest(change), patch.dict("os.environ", {**self.ON, **change}), \
                    patch("agents.web.Store", return_value=self.store):
                case = self.store.cases()[0]["id"] if self.store.cases() else self.ready_case()
                self.assertEqual(self.post(case, "approve", csrf=self.token()).status_code, 403)

    def test_the_sign_in_is_recorded_not_a_typed_name(self):
        with patch.dict("os.environ", self.ON):
            case = self.ready_case()
            self.assertEqual(self.post(case, "approve", by="Carlos", csrf=self.token()).status_code, 303)
            self.assertEqual(self.store.case(case)["approved_by"], "owner")
            self.assertNotIn('name="by"', self.web.get("/my-day", headers=self.auth).get_data(as_text=True))


class RestoreTests(base.AgentCase):
    def test_a_backup_brings_back_open_work_and_approvals(self):
        import pathlib
        import shutil
        from agents.store import Store
        self.sources.shipment_rows = [row(moved=12)]
        self.run_job("shipments")
        case = reship.open_case(self.store, client_id=CLIENT, order="#1001", shipment_id="S1", sku=CODE,
                                quantity=1, reason="lost", now=NOW)
        self.store.update_case(self.store.case(case), "owner", "APPROVED", "", NOW, state="APPROVED", approved_by="owner")
        copy = self.store.backup(NOW)
        pathlib.Path(self.path).write_bytes(b"damaged")
        shutil.copy(copy, self.path)
        after = Store(self.path)
        self.assertEqual([t["kind"] for t in after.open_tasks()], ["late_shipments"])
        self.assertEqual((after.case(case)["state"], after.case(case)["approved_by"]), ("APPROVED", "owner"))


if __name__ == "__main__":
    unittest.main()
