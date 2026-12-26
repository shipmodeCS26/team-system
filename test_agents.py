"""The agent jobs: what they must do, and what they must never do. Synthetic data only; no network."""
import base64
import contextlib
import json
import os
import pathlib
import re
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from agents import gate, jobs, my_day, orders, reship, schedule
from agents.demo import DemoSources
from agents.store import Store

NOW = datetime(2026, 12, 21, 18, 30, tzinfo=timezone.utc)     # Monday 1:30 PM Eastern
CLIENT = "puravita"
CODE = "CAP-MAGNESIUM-360"


def row(ssk_id="S1", order="#1001", status="in_transit", moved=9, label=12, qty=2, sku=CODE):
    ago = lambda days: None if days is None else (NOW - timedelta(days=days)).isoformat()
    return {"client_id": CLIENT, "ssk_id": ssk_id, "order_number": order, "tracking_number": f"TRK{ssk_id}",
            "carrier": "usps", "carrier_status": status, "label_created_at": ago(label), "shipped_at": None,
            "last_movement_at": ago(moved), "items_truncated": False,
            "items": [{"sku": sku, "name": "Magnesium", "qty": qty}]}


class FakeSources:
    """Prepared answers in the same shape as the real readers."""

    def __init__(self):
        self.shipment_rows, self.order_rows, self.available = [row()], [row()], 50
        self.truncated = self.order_truncated = False
        self.order_count, self.shipment_error, self.stock_error = 1, None, None
        self.ledger_rows = [{"sku": "PVT001", "label": "Magnesium", "calculated": None, "status": "INCOMPLETE",
                             "reasons": ["No approved physical count. Balance is not calculated."],
                             "calculated_through": None}]

    def shipments(self, ids):
        if self.shipment_error:
            return [{"id": CLIENT, "error_code": self.shipment_error, "error": "Could not be read."}]
        return [{"id": CLIENT, "rows": self.shipment_rows, "truncated": self.truncated, "skipped_statuses": [],
                 "fetched_at": NOW.isoformat()}]

    def stock(self, ids):
        if self.stock_error:
            return [{"id": CLIENT, "error_code": self.stock_error, "error": "Could not be read."}]
        level = {"sku": CODE, "title": "Magnesium", "product": "", "aliases": [], "bundle": False,
                 "available": self.available, "committed": 0, "incoming": 0, "reserved": 0, "damaged": 0,
                 "quality_control": 0, "safety_stock": 0, "locations": 1}
        return [{"id": CLIENT, "levels": [level], "truncated": False, "fetched_at": NOW.isoformat()}]

    def sheets(self, ids):
        return [{"id": CLIENT, "as_of": "20 Dec 2026", "rows": [
            {"product": "Magnesium Performance Capsules", "remaining": "50"}]}]

    def ledger(self, ids):
        return [{"client_id": CLIENT, "skus": self.ledger_rows, "source_errors": [],
                 "fetched_at": NOW.isoformat()}]

    def incoming(self, ids, today):
        return [{"id": CLIENT, "available": True, "truncated": False, "shipments": []}]

    def order(self, client_id, name):
        return {"orders": self.order_count, "rows": self.order_rows, "truncated": self.order_truncated}


class AgentCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "agents.db")
        self.store, self.sources = Store(self.path), FakeSources()

    def run_job(self, name, now=NOW):
        return jobs.run(self.store, name, self.sources, now)

    def fact(self, status="VERIFIED", client=CLIENT, hours=1, statement="Magnesium: 980 units on hand"):
        return self.store.add_fact(client, "stock", "PVT001", statement, status, "test", NOW,
                                   NOW + timedelta(hours=hours))


class JobTests(AgentCase):
    def test_late_shipments_become_one_task_per_label_day(self):
        self.sources.shipment_rows = [row(f"S{i}", f"#{i}", "pre_transit", None, 11) for i in range(6)]
        self.assertEqual(self.run_job("shipments")["status"], "OK")
        tasks = self.store.open_tasks()
        self.assertEqual(len(tasks), 1)
        self.assertIn("6 shipments", tasks[0]["title"])
        self.assertIn("batch", tasks[0]["reason"])

    def test_a_task_closes_only_with_a_complete_read_that_no_longer_shows_it(self):
        self.run_job("shipments")
        self.assertEqual(len(self.store.open_tasks()), 1)
        self.sources.shipment_rows, self.sources.truncated = [], True
        self.assertEqual(self.run_job("shipments", NOW + timedelta(hours=1))["status"], "PARTIAL")
        self.assertTrue([t for t in self.store.open_tasks() if t["kind"] == "late_shipments"])
        self.sources.shipment_error = "unavailable"
        self.run_job("shipments", NOW + timedelta(hours=2))
        self.assertTrue([t for t in self.store.open_tasks() if t["kind"] == "late_shipments"])
        self.sources.shipment_error, self.sources.truncated = None, False
        self.run_job("shipments", NOW + timedelta(hours=3))
        self.assertEqual(self.store.open_tasks(), [])

    def test_a_failed_source_is_failed_and_becomes_a_task(self):
        self.sources.shipment_error = "unavailable"
        self.assertEqual(self.run_job("shipments")["status"], "FAILED")
        self.assertEqual([t["kind"] for t in self.store.open_tasks()], ["source"])

    def test_nothing_connected_is_never_ok(self):
        self.sources.shipment_error = "not_configured"
        self.assertEqual(self.run_job("shipments")["status"], "NOT_CONNECTED")

    def test_a_crash_is_recorded_as_failed(self):
        self.sources.shipments = lambda ids: 1 / 0
        self.assertEqual(self.run_job("shipments")["status"], "FAILED")
        self.assertNotIn("division", json.dumps(self.store.last_run("shipments")))

    def test_an_unproven_balance_is_a_task_and_has_no_quotable_fact(self):
        self.run_job("ledger")
        self.assertEqual(self.store.facts(CLIENT), [])
        self.assertIn("No approved physical count", self.store.open_tasks()[0]["reason"])

    def test_a_review_balance_is_stored_as_review(self):
        self.sources.ledger_rows = [{"sku": "PVT001", "label": "Magnesium", "calculated": 980, "status": "REVIEW",
                                     "reasons": ["Not yet compared"],
                                     "calculated_through": {"date": "2026-12-20", "moment": "end of day"}}]
        self.run_job("ledger")
        fact = self.store.facts(CLIENT)[0]
        self.assertEqual(fact["status"], "REVIEW")
        self.assertIn("980", fact["statement"])
        self.assertIn("Dec 20, 2026", fact["statement"])

    def test_stock_difference_is_a_task(self):
        self.sources.available = 41
        self.run_job("stock_check")
        task = next(t for t in self.store.open_tasks() if t["kind"] == "stock_difference")
        self.assertIn("50", task["reason"])
        self.assertIn("41", task["reason"])


class ScheduleTests(AgentCase):
    def test_a_slot_runs_once(self):
        first = schedule.tick(self.store, self.sources, NOW)
        self.assertIn("shipments", [r["job"] for r in first])
        self.assertEqual(schedule.tick(self.store, self.sources, NOW + timedelta(minutes=5)), [])

    def test_two_workers_cannot_take_the_same_slot(self):
        slot = schedule.latest_slot("shipments", NOW)
        self.assertTrue(self.store.claim("shipments", slot, NOW))
        self.assertFalse(Store(self.path).claim("shipments", slot, NOW))

    def test_a_failed_slot_is_retried_three_times_at_most(self):
        self.sources.shipment_error = "unavailable"
        attempts = 0
        for minutes in range(0, 25 * 2 + 1, 5):
            now = NOW + timedelta(minutes=minutes)
            attempts += sum(r["job"] == "shipments" for r in schedule.tick(self.store, self.sources, now))
        self.assertEqual(attempts, 3)

    def test_a_slot_left_running_by_a_crash_is_taken_again(self):
        slot = schedule.latest_slot("shipments", NOW)
        self.store.claim("shipments", slot, NOW)
        self.assertFalse(self.store.claim("shipments", slot, NOW + timedelta(minutes=5)))
        self.assertTrue(self.store.claim("shipments", slot, NOW + timedelta(minutes=31)))

    def test_slots_follow_eastern_time_across_the_clock_change(self):
        winter = schedule.latest_slot("shipments", datetime(2026, 12, 21, 11, 30, tzinfo=timezone.utc))
        summer = schedule.latest_slot("shipments", datetime(2026, 7, 6, 10, 30, tzinfo=timezone.utc))
        self.assertEqual((winter[-15:], summer[-15:]), ("T06:00:00-05:00", "T06:00:00-04:00"))

    def test_health_is_bad_until_every_job_ran_and_names_a_missed_one(self):
        self.assertFalse(schedule.health(self.store, NOW)["ok"])
        schedule.tick(self.store, self.sources, NOW)
        self.assertTrue(schedule.health(self.store, NOW)["ok"], schedule.health(self.store, NOW))
        late = schedule.health(self.store, NOW + timedelta(days=1))
        self.assertFalse(late["ok"])
        self.assertEqual(late["jobs"]["shipments"]["state"], "MISSED")


class GateTests(AgentCase):
    def check(self, text, client=CLIENT, now=NOW):
        return gate.check(self.store, client, text, now)

    def test_code_writes_the_number_from_the_fact(self):
        result = self.check(f"Hi! {{{{fact:{self.fact()}}}}}. Thanks!")
        self.assertEqual((result["ok"], result["problems"]), (True, []))
        self.assertEqual(result["text"], "Hi! Magnesium: 980 units on hand. Thanks!")

    def test_typed_numbers_dates_promises_and_claims_are_blocked(self):
        for text in ("You have 980 units.", "You have ٩ units.", "You have two hundred units.", "A dozen are left.",
                     "It goes out tomorrow.", "Expect it Friday.", "It will ship soon.", "We guarantee it.",
                     "It is in stock.", "Your order was delivered.", "The parcel is lost.", "It is on its way."):
            result = self.check(text)
            self.assertFalse(result["ok"], text)
            self.assertIsNone(result["text"], text)

    def test_unproven_foreign_expired_and_missing_facts_are_blocked(self):
        cases = {"REVIEW": self.fact("REVIEW"), "another client": self.fact(client="muravai"),
                 "expired": self.fact(hours=-1), "does not exist": 999}
        for reason, fact in cases.items():
            result = self.check(f"Hello. {{{{fact:{fact}}}}}")
            self.assertFalse(result["ok"], reason)
            self.assertIn(reason, " ".join(result["problems"]))

    def test_a_malformed_slot_is_blocked(self):
        self.assertFalse(self.check("Hello {{fact:abc}}")["ok"])
        self.assertFalse(self.check("")["ok"])

    def test_the_holding_reply_passes(self):
        self.assertTrue(self.check(gate.HOLDING_REPLY)["ok"])

    def test_every_draft_is_recorded_with_its_result(self):
        gate.draft(self.store, CLIENT, "You have 5 units.", NOW)
        self.assertEqual([d["ok"] for d in self.store.drafts()], [0])


class OrderFactTests(AgentCase):
    def look(self):
        return orders.lookup(self.store, self.sources, CLIENT, "#1001", NOW)

    def test_a_complete_read_gives_a_quotable_fact(self):
        found = self.look()
        self.assertEqual([f["status"] for f in found["facts"]], ["VERIFIED"])
        self.assertIn("Dec 12, 2026", found["facts"][0]["statement"])
        self.assertTrue(gate.check(self.store, CLIENT, f"{{{{fact:{found['facts'][0]['id']}}}}}", NOW)["ok"])

    def test_split_orders_say_so(self):
        self.sources.order_rows = [row("S1"), row("S2")]
        self.assertIn("shipment 1 of 2", self.look()["facts"][0]["statement"])

    def test_an_incomplete_or_unknown_read_is_not_quotable(self):
        self.sources.order_truncated = True
        self.assertEqual(self.look()["facts"][0]["status"], "REVIEW")
        self.sources.order_truncated, self.sources.order_rows = False, [row(status="unknown", moved=None)]
        self.assertEqual(self.look()["facts"][0]["status"], "REVIEW")

    def test_nothing_found_is_not_reported_as_not_shipped(self):
        self.sources.order_rows = []
        found = self.look()
        self.assertEqual(found["facts"], [])
        self.assertIn("not proof", found["note"])

    def test_another_order_with_a_longer_number_is_ignored(self):
        self.sources.order_rows = [row("S1"), row("S9", "#10012")]
        self.assertEqual(len(self.look()["facts"]), 1)


class ReshipTests(AgentCase):
    def open(self, **changes):
        args = {"client_id": CLIENT, "order": "#1001", "shipment_id": "S1", "sku": CODE, "quantity": 1,
                "reason": "lost", **changes}
        return reship.open_case(self.store, now=NOW, **args)

    def confirm(self, case, *kinds):
        for kind in kinds:
            reship.confirm(self.store, case, kind, "Gly", "seen", NOW)

    def ready(self):
        case = self.open()
        self.confirm(case, "address", "activity_log")
        self.assertEqual(reship.check(self.store, self.sources, case, NOW)["state"], "READY_FOR_APPROVAL")
        return case

    def test_one_open_case_per_shipment_and_item(self):
        self.open()
        with self.assertRaises(reship.Refused):
            self.open()

    def test_bad_requests_are_refused(self):
        for changes in ({"quantity": 0}, {"quantity": True}, {"reason": "because"}, {"client_id": "zzz"},
                        {"shipment_id": ""}):
            with self.assertRaises(reship.Refused):
                self.open(**changes)

    def test_human_checks_are_asked_for_first(self):
        result = reship.check(self.store, self.sources, self.open(), NOW)
        self.assertEqual(result["state"], "NEEDS_INFO")
        self.assertEqual({c["name"] for c in result["checks"] if c["state"] == "ASK"}, {"address", "activity_log"})

    def test_a_second_shipment_must_be_explained(self):
        case = self.open()
        self.confirm(case, "address", "activity_log")
        self.sources.order_rows = [row("S1"), row("S2", "#1001-R", "pre_transit", None, 1)]
        self.assertEqual(reship.check(self.store, self.sources, case, NOW)["state"], "NEEDS_INFO")
        self.confirm(case, "other_shipments")
        self.assertEqual(reship.check(self.store, self.sources, case, NOW)["state"], "READY_FOR_APPROVAL")

    def test_a_new_second_shipment_needs_a_new_explanation(self):
        case = self.open()
        self.confirm(case, "address", "activity_log")
        self.sources.order_rows = [row("S1"), row("S2")]
        reship.check(self.store, self.sources, case, NOW)
        self.confirm(case, "other_shipments")
        self.sources.order_rows.append(row("S3"))
        self.assertEqual(reship.check(self.store, self.sources, case, NOW)["state"], "NEEDS_INFO")

    def test_a_parcel_still_moving_is_not_reshipped_as_lost(self):
        self.sources.order_rows = [row(moved=1)]
        self.assertEqual(reship.check(self.store, self.sources, self.open(), NOW)["state"], "NOT_NEEDED")

    def test_blockers(self):
        def stock(value): self.sources.available = value
        def set_(name, value): setattr(self.sources, name, value)
        cases = {
            "not enough stock": lambda: stock(0),
            "stock unreadable": lambda: set_("stock_error", "quantity_unreadable"),
            "original not found": lambda: set_("order_rows", [row("OTHER")]),
            "incomplete list": lambda: set_("order_truncated", True),
            "two orders with this name": lambda: set_("order_count", 2),
            "item not on the shipment": lambda: set_("order_rows", [row(sku="ELSE")]),
            "more than was shipped": lambda: set_("order_rows", [row(qty=0)]),
        }
        for number, (name, break_it) in enumerate(cases.items()):
            self.sources = FakeSources()
            self.store = Store(self.path + str(number))
            case = self.open()
            self.confirm(case, "address", "activity_log")
            break_it()
            self.assertEqual(reship.check(self.store, self.sources, case, NOW)["state"], "NEEDS_INFO", name)

    def test_approval_checks_again_and_needs_a_name(self):
        case = self.ready()
        with self.assertRaises(reship.Refused):
            reship.approve(self.store, self.sources, case, " ", NOW)
        self.sources.available = 0
        with self.assertRaises(reship.Refused):
            reship.approve(self.store, self.sources, case, "Gly", NOW)
        self.sources.available = 50
        reship.check(self.store, self.sources, case, NOW)
        self.assertEqual(reship.approve(self.store, self.sources, case, "Gly", NOW)["state"], "APPROVED")

    def test_an_approved_case_follows_the_real_shipment(self):
        case = self.ready()
        reship.approve(self.store, self.sources, case, "Gly", NOW)
        self.run_job("reships")
        self.assertEqual(self.store.case(case)["state"], "APPROVED")
        for status, moved, expected in (("pre_transit", None, "CREATED"), ("in_transit", 0, "SHIPPED"),
                                        ("delivered", 0, "CLOSED")):
            self.sources.order_rows = [row("S1"), row("S2", "#1001-R", status, moved, 0)]
            self.run_job("reships")
            self.assertEqual(self.store.case(case)["state"], expected)

    def test_two_new_shipments_are_flagged_as_a_possible_duplicate(self):
        case = self.ready()
        reship.approve(self.store, self.sources, case, "Gly", NOW)
        self.sources.order_rows = [row("S1"), row("S2"), row("S3")]
        self.run_job("reships")
        self.assertEqual(self.store.case(case)["state"], "APPROVED")
        self.assertTrue(any("duplicate" in t["title"].lower() for t in self.store.open_tasks()))

    def test_history_and_facts_cannot_be_rewritten(self):
        self.open()
        self.fact()
        with contextlib.closing(sqlite3.connect(self.path)) as conn:
            for sql in ("UPDATE case_events SET detail='x'", "DELETE FROM case_events",
                        "UPDATE facts SET status='VERIFIED'", "DELETE FROM facts"):
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(sql)


class MyDayTests(AgentCase):
    def test_worst_first_and_unproven_coverage_is_said(self):
        self.sources.available = 41
        self.sources.shipment_rows = [row(moved=12)]
        for name in ("shipments", "stock_check"):
            self.run_job(name)
        day = my_day.build(self.store, NOW)
        self.assertEqual(day["tasks"][0]["kind"], "late_shipments")
        self.assertFalse(day["health"]["ok"])
        self.assertIn("not complete", day["summary"])

    def test_run_times_are_shown_in_eastern_time(self):
        self.run_job("shipments")
        entry = my_day.build(self.store, NOW)["health"]["jobs"]["shipments"]
        self.assertEqual(entry["last_run_text"], "Dec 21, 2026 at 1:30 PM ET")

    def test_an_empty_list_never_says_nothing_needs_you(self):
        self.assertIn("not complete", my_day.build(self.store, NOW)["summary"])
        for name in jobs.JOBS:
            self.run_job(name)
        with patch.object(self.store, "open_tasks", return_value=[]), \
                patch("agents.my_day.schedule.health", return_value={"ok": True, "complete": True, "jobs": {}}):
            day = my_day.build(self.store, NOW)
        self.assertEqual(day["summary"], "No tasks found. Every connected check ran.")
        self.assertIn("WhatsApp not covered", day["not_covered"])


class CommandLineTests(AgentCase):
    def run_cli(self, *args):
        import io
        from agents import __main__ as cli
        out = io.StringIO()
        with patch.dict("os.environ", {"AGENTS_DB_PATH": self.path}, clear=True), \
                patch("agents.__main__.make_sources", return_value=self.sources), contextlib.redirect_stdout(out):
            code = cli.main(list(args))
        return code, out.getvalue()

    def test_a_blocked_draft_exits_with_an_error_and_offers_the_holding_reply(self):
        code, out = self.run_cli("draft", "--client", CLIENT, "--text", "You have 5 units.")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["holding_reply"], gate.HOLDING_REPLY)

    def test_my_day_says_which_channels_are_not_read(self):
        day = json.loads(self.run_cli("my-day")[1])
        self.assertIn("WhatsApp not covered", day["not_covered"])
        self.assertIn("Slack", day["not_covered"])

    def test_the_command_line_cannot_confirm_or_approve(self):
        for action in ("approve", "confirm", "reject"):
            with self.assertRaises(SystemExit), patch("sys.stderr"):
                self.run_cli("reship", action, "1")

    def test_times_are_printed_in_eastern_time_so_nobody_converts_them(self):
        self.store.add_fact(CLIENT, "order", "#1", "Order #1", "VERIFIED", "test", NOW, NOW + timedelta(hours=2))
        self.assertEqual(json.loads(self.run_cli("facts", "--client", CLIENT)[1])[0]["expires_at"],
                         "Dec 21, 2026 at 3:30 PM ET")
        self.run_job("shipments")
        self.assertRegex(json.loads(self.run_cli("health")[1])["jobs"]["shipments"]["last_run"], r" ET$")

    def test_the_demo_never_shows_one_clients_order_to_another(self):
        self.assertEqual(DemoSources(NOW).order("onset", "#DEMO1001"), {"orders": 0, "rows": [], "truncated": False})

    def test_demo_runs_every_job(self):
        sources = DemoSources(NOW)
        for name in jobs.JOBS:
            self.assertIn(jobs.run(self.store, name, sources, NOW)["status"], ("OK", "PARTIAL"), name)
        self.assertTrue(self.store.open_tasks())


class WebTests(AgentCase):
    def setUp(self):
        super().setUp()
        import app as app_module
        self.web = app_module.app.test_client()
        env = {"AGENTS_ENABLED": "true", "AGENTS_DB_PATH": self.path, "WORKSPACE_USER": "owner",
               "WORKSPACE_PASSWORD": "test-only", "SECRET_KEY": "test-only"}
        patcher = patch.dict("os.environ", env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.auth = {"Authorization": "Basic " + base64.b64encode(b"owner:test-only").decode()}
        sources = patch("agents.web.make_sources", return_value=self.sources)
        sources.start()
        self.addCleanup(sources.stop)

    def ready_case(self):
        now = datetime.now(timezone.utc)
        case = reship.open_case(self.store, client_id=CLIENT, order="#1001", shipment_id="S1", sku=CODE,
                                quantity=1, reason="lost", now=now)
        for kind in ("address", "activity_log"):
            reship.confirm(self.store, case, kind, "Gly", "seen", now)
        reship.check(self.store, self.sources, case, now)
        return case

    def token(self):
        page = self.web.get("/my-day", headers=self.auth, base_url="https://localhost").get_data(as_text=True)
        return re.search(r'name="csrf" value="([0-9a-f]+)"', page).group(1)

    def post(self, case, action, **form):
        return self.web.post(f"/my-day/reship/{case}/{action}", data=form, headers=self.auth,
                             base_url="https://localhost")

    def test_every_page_needs_sign_in(self):
        self.assertEqual(self.web.get("/my-day").status_code, 401)
        self.assertEqual(self.web.post("/my-day/reship/1/approve").status_code, 401)

    def test_off_unless_switched_on(self):
        with patch.dict("os.environ", {"AGENTS_ENABLED": "false"}):
            self.assertEqual(self.web.get("/my-day", headers=self.auth).status_code, 503)

    def test_approval_needs_the_page_token_and_a_name(self):
        case, token = self.ready_case(), None
        self.assertEqual(self.post(case, "approve", by="Gly").status_code, 403)
        token = self.token()
        self.assertEqual(self.post(case, "approve", by="", csrf=token).status_code, 409)
        self.assertEqual(self.store.case(case)["state"], "READY_FOR_APPROVAL")
        self.assertEqual(self.post(case, "approve", by="Gly", csrf=token).status_code, 303)
        self.assertEqual((self.store.case(case)["state"], self.store.case(case)["approved_by"]), ("APPROVED", "Gly"))

    def test_the_list_is_current_right_after_an_approval(self):
        case = self.ready_case()
        self.run_job("reships")
        self.post(case, "approve", by="Gly", csrf=self.token())
        self.assertEqual([t["title"].split(": ")[1] for t in self.store.open_tasks()], ["approved, not created yet"])

    def test_the_menu_link_shows_only_when_my_day_is_on(self):
        self.assertIn('href="/my-day"', self.web.get("/", headers=self.auth).get_data(as_text=True))
        with patch.dict("os.environ", {"AGENTS_ENABLED": "false"}):
            self.assertNotIn('href="/my-day"', self.web.get("/", headers=self.auth).get_data(as_text=True))

    def test_the_page_always_shows_that_whatsapp_is_not_covered(self):
        page = self.web.get("/my-day", headers=self.auth).get_data(as_text=True)
        self.assertIn("WhatsApp not covered", page)
        self.assertLess(page.index("WhatsApp not covered"), page.index("md-summary"))

    def test_health_shows_no_client_data_and_fails_when_a_job_is_missed(self):
        response = self.web.get("/api/agents/health")
        self.assertEqual((response.status_code, response.get_json()), (503, {"ok": False}))

    def test_text_from_sources_is_escaped(self):
        self.store.add_draft(CLIENT, "<script>x</script>", "<script>x</script>", True, [], NOW)
        page = self.web.get("/my-day", headers=self.auth).get_data(as_text=True)
        self.assertNotIn("<script>x", page)


class NoSendTests(unittest.TestCase):
    def test_no_agent_code_can_reach_the_outside_directly(self):
        for path in (pathlib.Path(__file__).parent / "agents").glob("*.py"):
            text = path.read_text()
            for word in ("import requests", "urllib", "httpx", "outbound", "subprocess", "smtplib"):
                self.assertNotIn(word, text, path.name)


if __name__ == "__main__":
    unittest.main()
