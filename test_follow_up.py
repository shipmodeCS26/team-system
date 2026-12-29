"""Saving a follow-up never silently replaces another person's (#119). Invented rows and a stand-in database;
test_follow_up_db.py proves the row locking on a real PostgreSQL."""
import copy
import json
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from app import REVIEW_TIME, app, saved_follow_up

ENV = {"APP_MODE": "live", "DATABASE_URL": "unused", "WORKSPACE_USER": "owner", "WORKSPACE_PASSWORD": "test-only",
       "SECRET_KEY": "test-key", "SSK_WEBHOOK_SECRET_CLARITYMD": "test-webhook", "FOLLOW_UP_HISTORY_DAYS": "30"}
ROW = {"client_id": "claritymd", "carrier": "usps", "tracking_number": "T-1", "carrier_status": "in_transit",
       "case_status": "open", "notes": "first", "last_movement_at": "2026-08-01T12:00:00+00:00", "events": []}

READ = "2026-12-29T10:00:00+00:00"


class Store:
    """One shipment. Reads hand out a copy, so only an UPDATE can change what is stored."""
    def __init__(self, record):
        self.record, self.writes, self.reads, self.history, self.fail = record, 0, [], [], {}
        self.key = tuple(ROW[k] for k in ("client_id", "carrier", "tracking_number"))  # the row's own columns, beside its record

    def __enter__(self):
        self.before = copy.deepcopy(self.record), self.writes, list(self.history)
        return self

    def __exit__(self, *error):
        if error[0]:
            self.record, self.writes, self.history = self.before  # a failed transaction leaves nothing behind
        elif "commit" in self.fail:
            raise self.fail["commit"]
        return False

    def execute(self, sql, values=()):
        self.answer = None
        for words, error in self.fail.items():
            if sql.startswith(words):
                raise error
        if sql.startswith("SELECT client_id,carrier,tracking_number,record"):
            self.reads.append(sql)
            if self.record is not None:
                self.answer = (*self.key, copy.deepcopy(self.record))
        elif sql.startswith("SELECT record") or sql.startswith("SELECT id,record"):
            self.reads.append(sql)
            if self.record is not None:
                self.answer = (copy.deepcopy(self.record),) if sql.startswith("SELECT record") else (7, copy.deepcopy(self.record))
        elif sql.startswith("UPDATE shipments"):
            self.record, self.writes = copy.deepcopy(values[0].obj), self.writes + 1
        elif sql.startswith("INSERT INTO follow_up_history"):
            self.history.append(values)
        elif sql.startswith("INSERT INTO tracking_events"):
            self.answer = ("event",)
        elif not sql.startswith("SELECT pg_advisory"):
            raise AssertionError(sql)
        return self

    def fetchone(self):
        return self.answer


class FollowUpTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, ENV))
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session["csrf"] = "token"

    def save(self, store, body, headers=None, auth=("owner", "test-only")):
        with patch("app.db", return_value=store):
            return self.client.patch("/api/shipments/7", json=body, auth=auth, headers={"X-CSRF-Token": "token"} if headers is None else headers)

    def read(self, store, query="", auth=("owner", "test-only")):
        with patch("app.db", return_value=store):
            return self.client.get("/api/shipments/7/follow-up-history" + query, auth=auth)

    def store(self, **extra):
        """A changed follow-up always has a review time."""
        return Store({**copy.deepcopy(ROW), **({"reviewed_at": READ} if extra.get("case_revision") else {}), **extra})

    BODY = {"case_status": "investigating", "notes": "second", "case_revision": 0}

    def test_a_matching_revision_saves_once_and_returns_what_was_saved(self):
        for before, extra in ((0, {}), (4, {"case_revision": 4})):
            store = self.store(**extra)
            reply = self.save(store, {**self.BODY, "case_revision": before})
            self.assertEqual(reply.status_code, 200)
            self.assertEqual({k: reply.json[k] for k in ("saved", "id", "client_id", "case_status", "notes", "case_revision")},
                             {"saved": True, "id": 7, "client_id": "claritymd", "case_status": "investigating", "notes": "second", "case_revision": before + 1})
            self.assertEqual(reply.json["reviewed_at"], store.record["reviewed_at"])
            self.assertEqual(store.record, {**ROW, "case_status": "investigating", "notes": "second", "case_revision": before + 1, "reviewed_at": reply.json["reviewed_at"]})
            self.assertEqual(store.writes, 1)
            self.assertTrue(store.reads[0].endswith("FOR UPDATE"))

    def test_a_change_to_only_the_status_or_only_the_note_is_a_change(self):
        for status, notes in (("investigating", "first"), ("open", "second")):
            store = self.store()
            self.assertEqual(self.save(store, {"case_status": status, "notes": notes, "case_revision": 0}).json["case_revision"], 1)
            self.assertEqual((store.record["case_status"], store.record["notes"], store.writes), (status, notes, 1))
            newer = self.store(case_revision=1)
            self.assertEqual((self.save(newer, {"case_status": status, "notes": notes, "case_revision": 0}).status_code, newer.writes), (409, 0))

    def test_stored_windows_line_endings_are_the_same_text(self):
        store = self.store(notes="one\r\ntwo", case_revision=1)
        self.assertEqual((self.save(store, {"case_status": "open", "notes": "one\ntwo", "case_revision": 1}).json["case_revision"], store.writes), (1, 0))

    def test_an_older_revision_is_refused_and_shows_the_saved_one(self):
        store = self.store(case_revision=3, reviewed_at="2026-12-29T10:00:00+00:00")
        before = copy.deepcopy(store.record)
        for old in (0, 2):
            reply = self.save(store, {**self.BODY, "case_revision": old})
            self.assertEqual(reply.status_code, 409)
            self.assertEqual(reply.json["conflict"], {"id": 7, "client_id": "claritymd", "case_status": "open", "notes": "first",
                                                      "case_revision": 3, "reviewed_at": "2026-12-29T10:00:00+00:00"})
            self.assertTrue(reply.json["error"])
        self.assertEqual((store.record, store.writes), (before, 0))

    def test_the_same_follow_up_again_is_confirmed_without_a_write(self):
        for revision in (0, 2, 3):
            for notes in ("one\ntwo", "one\r\ntwo"):
                store = self.store(case_revision=3, notes="one\ntwo", reviewed_at="2026-12-29T10:00:00+00:00")
                reply = self.save(store, {"case_status": "open", "notes": notes, "case_revision": revision})
                self.assertEqual((reply.status_code, reply.json["saved"], reply.json["case_revision"], reply.json["reviewed_at"], store.writes),
                                 (200, True, 3, "2026-12-29T10:00:00+00:00", 0))

    def test_a_revision_the_server_never_gave_is_refused_even_for_the_same_text(self):
        for body in (self.BODY, {"case_status": "open", "notes": "first"}):
            store = self.store(case_revision=3)
            reply = self.save(store, {**body, "case_revision": 4})
            self.assertEqual((reply.status_code, "conflict" in reply.json, store.writes), (400, False, 0))

    def test_an_unusable_request_changes_nothing(self):
        missing = [{k: v for k, v in self.BODY.items() if k != gone} for gone in self.BODY]
        revisions = [{**self.BODY, "case_revision": v} for v in (None, True, False, 1.5, 0.0, "0", -1, 2 ** 53, 10 ** 30, [], {})]
        notes = [{**self.BODY, "notes": v} for v in (None, 5, [], "x" * 4001, "a\x00b", "a\ud800b")]
        statuses = [{**self.BODY, "case_status": v} for v in (None, "", "done", ["open"], {}, 5)]
        for body in [[], None, "x", 5, {}, *missing, *revisions, *notes, *statuses]:
            store = self.store()
            reply = self.save(store, body)
            self.assertEqual((reply.status_code, store.writes, store.record), (400, 0, ROW), repr(body)[:80])
            self.assertTrue(reply.json["error"])

    def test_a_damaged_stored_follow_up_is_never_reset(self):
        for extra in [{"case_revision": v} for v in (None, True, "0", -1, 1.5, 2 ** 53)] + [{"case_status": None}, {"notes": 5}, {"notes": None}]:
            for body in (self.BODY, {"case_status": "open", "notes": "first", "case_revision": 0}):
                store = self.store(**extra)
                before = copy.deepcopy(store.record)
                reply = self.save(store, body)
                self.assertEqual((reply.status_code, store.writes, store.record), (503, 0, before), repr(extra))
        full = self.store(case_revision=2 ** 53 - 1)
        self.assertEqual((self.save(full, {**self.BODY, "case_revision": 2 ** 53 - 1}).status_code, full.writes), (503, 0))

    def test_every_stored_shape_is_usable_or_refused_exactly_as_on_the_page(self):
        """The page tests read the same list, so the two rules cannot drift apart."""
        self.enterContext(patch("app.utcnow", return_value=datetime(2999, 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc)))  # later than every listed time
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_follow_up_shapes.json"), encoding="utf-8") as file:
            shapes = json.load(file)
        base = {k: v for k, v in ROW.items() if k not in ("case_status", "notes")}
        for fields in shapes["damaged"]:
            revision = fields.get("case_revision", 0)
            asked = revision if type(revision) is int and 0 <= revision < 2 ** 53 else 1
            same = {"case_status": fields.get("case_status", "open"), "notes": fields.get("notes", ""), "case_revision": asked}
            for body in ({"case_status": "investigating", "notes": "second", "case_revision": asked}, {"case_status": "open", "notes": "x", "case_revision": asked}, same):
                store = Store({**base, **copy.deepcopy(fields)})
                reply = self.save(store, body)
                self.assertIn(reply.status_code, (400, 503) if body is same else (503,), repr(fields))
                self.assertEqual((store.writes, store.record), (0, {**base, **fields}), repr(fields))
        for fields in shapes["usable"]:
            revision = int(fields.get("case_revision", 0))  # a page reads 1.0 as 1 and sends 1
            store = Store({**base, **copy.deepcopy(fields)})
            reply = self.save(store, {"case_status": fields.get("case_status", "open"), "notes": fields.get("notes", ""), "case_revision": revision})
            self.assertEqual((reply.status_code, reply.json["changed"], store.writes), (200, False, 0), repr(fields))
            if revision < 2 ** 53 - 1:
                reply = self.save(store, {"case_status": "open", "notes": "second", "case_revision": revision})
                self.assertEqual((reply.status_code, reply.json["changed"], reply.json["case_revision"], store.writes), (200, True, revision + 1, 1), repr(fields))

    def test_the_review_time_the_server_writes_is_one_the_shared_rule_accepts(self):
        """A whole second has no fraction when written, so both forms must pass, here and on the page."""
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "workspace.js"), encoding="utf-8") as file:
            self.assertEqual(file.read().count("/^" + REVIEW_TIME + "$/"), 1)  # the very same pattern
        for micro in (0, 1, 999999):
            store = self.store()
            with patch("app.utcnow", return_value=datetime(2026, 12, 29, 10, 0, 0, micro, timezone.utc)):
                self.assertEqual(self.save(store, self.BODY).status_code, 200)
            self.assertIsNotNone(saved_follow_up(store.record), store.record["reviewed_at"])
            self.assertEqual(self.save(store, {**self.BODY, "case_revision": 1}).json["changed"], False)

    def test_the_receipt_says_whether_this_request_wrote_it(self):
        store = self.store(case_revision=1)
        body = {**self.BODY, "case_revision": 1}
        first, second = self.save(store, body).json, self.save(store, body).json
        self.assertEqual((first.pop("changed"), second.pop("changed"), store.writes), (True, False, 1))
        self.assertEqual(first, second)

    # ---- The history of replaced follow-ups. The SQL itself is proven in test_follow_up_db.py.

    def test_the_replaced_version_is_kept_exactly_and_only_when_something_changes(self):
        for extra, old in (({}, (0, "open", "first", None)), ({"case_revision": 2, "notes": " a\r\nb \U0001f600 "}, (2, "open", " a\r\nb \U0001f600 ", READ)),
                           ({"notes": ""}, (0, "open", "", None))):
            store = self.store(**extra)
            reply = self.save(store, {**self.BODY, "case_revision": old[0]})
            self.assertEqual((reply.status_code, len(store.history)), (200, 1))
            self.assertEqual(store.history[0], (7, *old, datetime.fromisoformat(reply.json["reviewed_at"])))
            self.save(store, {**self.BODY, "case_revision": old[0] + 1})  # the same again
            self.save(store, {**self.BODY, "notes": "late", "case_revision": old[0]})  # a conflict
            self.save(store, {**self.BODY, "case_status": "odd"})
            self.assertEqual((len(store.history), store.writes), (1, 1))
        store = Store({k: v for k, v in ROW.items() if k not in ("case_status", "notes")})
        self.save(store, self.BODY)
        self.assertEqual(store.history[0][:5], (7, 0, None, None, None))  # never recorded is not the same as blank

    def test_no_valid_retention_period_means_no_changing_save(self):
        for days in (None, "", "0", "-1", "1.5", "3651", "99999", "030", "+30", " 30", "30 ", "30\n", "\u0663\u0660", "3\u0660", "thirty"):
            with patch.dict(os.environ, {} if days is None else {"FOLLOW_UP_HISTORY_DAYS": days}):
                if days is None:
                    del os.environ["FOLLOW_UP_HISTORY_DAYS"]
                store = self.store(case_revision=3)
                reply = self.save(store, {**self.BODY, "case_revision": 3})
                self.assertEqual((reply.status_code, reply.json["saved"], store.writes, store.history), (503, False, 0, []), repr(days))
                self.assertEqual(self.save(store, {"case_status": "open", "notes": "first", "case_revision": 3}).json["changed"], False)
                self.assertEqual(self.save(store, {**self.BODY, "case_revision": 2}).status_code, 409)
                asked = len(store.reads)
                with self.assertNoLogs("app", "WARNING"):
                    self.assertEqual((self.read(store).status_code, len(store.reads)), (503, asked))
        for days in ("1", "3650"):
            with patch.dict(os.environ, {"FOLLOW_UP_HISTORY_DAYS": days}):
                self.assertEqual(self.save(self.store(), self.BODY).status_code, 200)

    def test_a_failure_leaves_both_unchanged_and_never_repeats_the_note(self):
        class Broken(Exception):
            sqlstate = None
        class Refused(Broken):
            sqlstate = "23505"
        class Missing(Broken):
            sqlstate = "42P01"
        for where in ("SELECT client_id", "INSERT INTO follow_up_history", "UPDATE shipments", "commit"):
            for kind, definite in ((Broken, False), (Refused, True), (Missing, True)):
                store = self.store(case_revision=1)
                before, store.fail = copy.deepcopy(store.record), {where: kind("Failing row contains MARKER-second")}
                with self.assertLogs("app", "WARNING") as logs:
                    reply = self.save(store, {**self.BODY, "case_revision": 1})
                self.assertEqual((reply.status_code, reply.json.get("saved")), (503, False if definite else None), where)
                if where != "commit":
                    self.assertEqual((store.record, store.history), (before, []), where)
                self.assertNotIn("MARKER", str(logs.output) + reply.text)
                self.assertNotIn("second", str(logs.output) + reply.text)

    def test_a_follow_up_that_names_another_shipment_is_never_confirmed_shown_or_kept(self):
        wrong = [{"client_id": "muravai"}, {"client_id": "other"}, {"client_id": None}, {"carrier": "ups"}, {"tracking_number": "T-9"}]
        cases = [(self.store(case_revision=2, notes="MARKER", **extra), None) for extra in wrong]
        cases.append((self.store(case_revision=2, notes="MARKER", client_id="other"), ("other", "usps", "T-1")))  # they agree, but on no known client
        for store, key in cases:
            store.key, before = key or store.key, copy.deepcopy(store.record)
            for body in ({**self.BODY, "case_revision": 2}, {"case_status": "open", "notes": "MARKER", "case_revision": 2}, self.BODY, {**self.BODY, "case_revision": 3}):
                reply = self.save(store, body)  # a change, the same text again, a conflict, a number never given
                self.assertEqual((reply.status_code, reply.json.get("saved"), "conflict" in reply.json), (503, False, False), before)
                self.assertNotIn("MARKER", reply.text)
            self.assertEqual((store.record, store.writes, store.history), (before, 0, []))

    def test_a_version_dated_after_now_is_not_replaced(self):
        from datetime import timedelta
        now = datetime(2026, 12, 29, 10, tzinfo=timezone.utc)
        for ahead, status in ((timedelta(microseconds=1), 503), (timedelta(0), 200), (-timedelta(days=1), 200)):
            store = self.store(case_revision=1, reviewed_at=(now + ahead).isoformat())
            with patch("app.utcnow", return_value=now):
                reply = self.save(store, {**self.BODY, "case_revision": 1})
            self.assertEqual((reply.status_code, reply.json["saved"], store.writes, len(store.history)), (status, status == 200, int(status == 200), int(status == 200)))

    def test_reading_the_history_needs_live_mode_and_the_sign_in(self):
        store = self.store()
        self.assertEqual(self.read(store, auth=None).status_code, 401)
        with patch.dict(os.environ, {"APP_MODE": "demo"}):
            self.assertEqual(self.read(store).status_code, 409)
        for before in ("", "0", "-1", "x", "1.5", "\u0661", "9007199254740993", "1 "):
            self.assertEqual(self.read(store, "?before=" + before).status_code, 400, before)
        self.assertEqual((store.reads, store.writes), ([], 0))

    def test_the_history_commands_refuse_without_live_mode_and_repeat_nothing(self):
        def run(*args, **env):
            with patch.dict(os.environ, env), patch("app.db", side_effect=RuntimeError("password=MARKER")) as opened:
                result = app.test_cli_runner().invoke(args=list(args))
            self.assertNotIn("MARKER", result.output)
            self.assertNotEqual(result.exit_code, 0, result.output)
            return opened.called
        for confirm in ([], ["--confirm"]):
            for command in (["prune-follow-up-history"], ["delete-follow-up-history", "7"]):
                self.assertFalse(run(*command, *confirm, APP_MODE="demo"))
                self.assertFalse(run(*command, *confirm, DATABASE_URL=""))
                self.assertTrue(run(*command, *confirm))
            self.assertFalse(run("prune-follow-up-history", *confirm, FOLLOW_UP_HISTORY_DAYS="0"))
            for bad in ("0", "x", "7.0", "\u0667", "7\u0660", "07", "9223372036854775808"):
                self.assertFalse(run("delete-follow-up-history", bad, *confirm))

    def test_missing_shipment(self):
        self.assertEqual(self.save(Store(None), self.BODY).status_code, 404)

    def test_sign_in_token_and_live_mode_are_still_required(self):
        store = self.store()
        self.assertEqual(self.save(store, self.BODY, auth=None).status_code, 401)
        self.assertEqual(self.save(store, self.BODY, headers={}).status_code, 403)
        with patch.dict(os.environ, {"APP_MODE": "demo"}):
            reply = self.save(store, self.BODY)
        self.assertEqual((reply.status_code, "conflict" in reply.json), (409, False))
        self.assertEqual((store.reads, store.writes), ([], 0))

    def test_a_carrier_update_or_import_is_not_a_conflict(self):
        import hashlib, hmac
        store = self.store(case_revision=2)
        event = {"id": "e1", "description": "tracker.updated", "mode": "production", "created_at": "2026-08-10T12:00:00Z", "result": {
            "tracking_code": "T-1", "carrier": "USPS", "status": "in_transit", "tracking_details": [
                {"status": "in_transit", "description": "Arrived at carrier facility", "datetime": "2026-08-09T12:00:00Z"}]}}
        data = json.dumps(event).encode()
        with patch("app.db", return_value=store):
            hook = self.client.post("/api/shipsidekick/claritymd", data=data, content_type="application/json",
                                    headers={"X-SSK-Signature": hmac.new(b"test-webhook", data, hashlib.sha256).hexdigest()})
            sheet = self.client.post("/api/import", auth=("owner", "test-only"), headers={"X-CSRF-Token": "token"},
                                     json={"client_id": "claritymd", "csv": "tracking_number,carrier,order_number,carrier_status\nT-1,usps,#55,in_transit\n"})
        self.assertEqual((hook.status_code, sheet.status_code, sheet.json), (200, 200, {"inserted": 0, "updated": 1}))
        self.assertTrue(store.record["last_movement_at"].startswith("2026-08-09"))
        self.assertEqual([store.record[k] for k in ("order_number", "case_status", "notes", "case_revision")], ["#55", "open", "first", 2])
        self.assertEqual(self.save(store, {**self.BODY, "case_revision": 2}).status_code, 200)
        self.assertEqual((store.record["order_number"], store.record["last_movement_at"][:10], store.record["case_revision"]), ("#55", "2026-08-09", 3))


if __name__ == "__main__":
    unittest.main()
