"""Simultaneous follow-up saves on a real PostgreSQL (#119), through the app's own protected endpoints.

Only for a throwaway database holding invented rows: the address below is fixed and local, and no other can be
given. FOLLOW_UP_DB_TEST=1 turns it on (the "Follow-up save test" workflow does); then a missing database is a
failure. Anywhere else the tests are skipped, which proves nothing about locking."""
import hashlib
import hmac
import json
import os
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import app as workspace

DSN = "postgresql://shipmode_test:shipmode_test@127.0.0.1:5432/shipmode_test"
ENV = {"APP_MODE": "live", "DATABASE_URL": DSN, "WORKSPACE_USER": "owner", "WORKSPACE_PASSWORD": "test-only",
       "SECRET_KEY": "test-key", "SSK_WEBHOOK_SECRET_CLARITYMD": "test-webhook", "FOLLOW_UP_HISTORY_DAYS": "30"}
ROW = {"client_id": "claritymd", "carrier": "usps", "tracking_number": "T-1", "carrier_status": "in_transit", "order_number": "#1",
       "case_status": "open", "notes": "first", "last_movement_at": "2026-08-01T12:00:00+00:00", "events": []}


@unittest.skipUnless(os.getenv("FOLLOW_UP_DB_TEST") == "1", "needs the throwaway PostgreSQL; see the Follow-up save test workflow")
class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, ENV, clear=False))
        result = workspace.app.test_cli_runner().invoke(args=["init-db"])
        self.assertEqual(result.exit_code, 0, result.output)
        with workspace.db() as conn:
            self.assertEqual(conn.execute("SELECT current_database()").fetchone()[0], "shipmode_test")
            conn.execute("DELETE FROM follow_up_history")  # first: a shipment with history cannot be deleted
            conn.execute("DELETE FROM shipments")
            conn.execute("DELETE FROM tracking_events")

    def add(self, **extra):
        from psycopg.types.json import Jsonb
        with workspace.db() as conn:
            conn.execute("DELETE FROM follow_up_history")
            conn.execute("DELETE FROM shipments")
            return conn.execute("INSERT INTO shipments(client_id,carrier,tracking_number,record) VALUES('claritymd','usps','T-1',%s) RETURNING id",
                                (Jsonb({**ROW, **({"reviewed_at": "2026-08-01T12:00:00+00:00"} if extra.get("case_revision") else {}), **extra}),)).fetchone()[0]

    def stored(self):
        with workspace.db() as conn:
            return conn.execute("SELECT record FROM shipments").fetchone()[0]

    def kept(self, identity=None):
        with workspace.db() as conn:
            return conn.execute("SELECT case_revision,case_status,notes FROM follow_up_history WHERE shipment_id=coalesce(%s,shipment_id) ORDER BY shipment_id,case_revision", (identity,)).fetchall()

    def read(self, identity, query=""):
        return workspace.app.test_client().get(f"/api/shipments/{identity}/follow-up-history{query}", auth=("owner", "test-only"))

    def past(self, identity, revision, age=timedelta(0), notes="old", status="open", written="2026-08-01T12:00:00+00:00"):
        with workspace.db() as conn:
            conn.execute("INSERT INTO follow_up_history VALUES(%s,%s,%s,%s,%s,%s)", (identity, revision, status, notes, written, datetime.now(timezone.utc) - age))

    def command(self, *args):
        result = workspace.app.test_cli_runner().invoke(args=[str(a) for a in args])
        return result.exit_code, result.output

    def second(self):
        """Another shipment, with one replaced version of its own."""
        from psycopg.types.json import Jsonb
        with workspace.db() as conn:
            other = conn.execute("INSERT INTO shipments(client_id,carrier,tracking_number,record) VALUES('claritymd','usps','T-2',%s) RETURNING id",
                                 (Jsonb({**ROW, "tracking_number": "T-2", "case_revision": 1, "reviewed_at": "2026-08-01T12:00:00+00:00"}),)).fetchone()[0]
        self.past(other, 0, notes="theirs")
        return other

    def save(self, identity, notes, revision=0, status="investigating"):
        client = workspace.app.test_client()
        with client.session_transaction() as session:
            session["csrf"] = "token"
        return client.patch(f"/api/shipments/{identity}", auth=("owner", "test-only"), headers={"X-CSRF-Token": "token"},
                            json={"case_status": status, "notes": notes, "case_revision": revision})

    def carrier_update(self):
        data = json.dumps({"id": "e1", "description": "tracker.updated", "mode": "production", "created_at": "2026-08-10T12:00:00Z", "result": {
            "tracking_code": "T-1", "carrier": "USPS", "status": "in_transit", "tracking_details": [
                {"status": "in_transit", "description": "Arrived at carrier facility", "datetime": "2026-08-09T12:00:00Z"}]}}).encode()
        return workspace.app.test_client().post("/api/shipsidekick/claritymd", data=data, content_type="application/json",
                                                headers={"X-SSK-Signature": hmac.new(b"test-webhook", data, hashlib.sha256).hexdigest()})

    def import_sheet(self):
        client = workspace.app.test_client()
        with client.session_transaction() as session:
            session["csrf"] = "token"
        return client.post("/api/import", auth=("owner", "test-only"), headers={"X-CSRF-Token": "token"}, json={
            "client_id": "claritymd", "csv": "tracking_number,carrier,order_number,carrier_status\nT-1,usps,#55,in_transit\n"})

    def together(self, identity, *calls):
        """Runs the calls at the same time. This test holds the row until the database itself reports every one
        of them waiting for it, so they really do meet on that row; then it lets go."""
        replies, barrier = [None] * len(calls), threading.Barrier(len(calls))

        def run(index, call):
            barrier.wait(10)
            replies[index] = call()
        threads = [threading.Thread(target=run, args=(i, c), daemon=True) for i, c in enumerate(calls)]
        with workspace.db() as holder, workspace.db() as watcher:
            watcher.autocommit = True
            holder.execute("SELECT 1 FROM shipments WHERE id=%s FOR UPDATE", (identity,))
            for thread in threads:
                thread.start()
            deadline = time.monotonic() + 15
            waiting = 0
            while waiting < len(calls) and time.monotonic() < deadline:
                waiting = watcher.execute("SELECT count(DISTINCT pid) FROM pg_stat_activity WHERE datname='shipmode_test' AND wait_event_type='Lock'").fetchone()[0]
                time.sleep(0.02)
            holder.rollback()
        for thread in threads:
            thread.join(15)
            self.assertFalse(thread.is_alive())
        self.assertEqual(waiting, len(calls), "the calls did not meet on the row")
        return replies


class SimultaneousSaveTests(DatabaseTests):
    def test_two_different_saves_from_one_version_keep_exactly_one(self):
        for turn in range(10):
            identity = self.add()
            replies = self.together(identity, lambda: self.save(identity, "from A"), lambda: self.save(identity, "from B"))
            self.assertEqual(sorted(r.status_code for r in replies), [200, 409], turn)
            won = next(r for r in replies if r.status_code == 200).json
            lost = next(r for r in replies if r.status_code == 409).json
            self.assertEqual((won["notes"], won["case_revision"]), ("from A" if replies[0].status_code == 200 else "from B", 1))
            self.assertEqual(lost["conflict"], {k: v for k, v in won.items() if k not in ("saved", "changed")})
            self.assertEqual({k: self.stored()[k] for k in ("notes", "case_revision", "case_status", "reviewed_at")},
                             {k: won[k] for k in ("notes", "case_revision", "case_status", "reviewed_at")})
            self.assertEqual(self.kept(), [(0, "open", "first")], "one row: the version both people opened")

    def test_the_same_save_twice_at_once_counts_once(self):
        identity = self.add(case_revision=4)
        replies = self.together(identity, *[lambda: self.save(identity, "same", 4)] * 2)
        self.assertEqual([(r.status_code, r.json["case_revision"]) for r in replies], [(200, 5), (200, 5)])
        self.assertEqual(sorted(r.json["changed"] for r in replies), [False, True], "only the one that wrote says so")
        self.assertEqual(replies[0].json["reviewed_at"], replies[1].json["reviewed_at"])
        self.assertEqual(self.stored()["case_revision"], 5)
        self.assertEqual(self.kept(), [(4, "open", "first")])

    def test_a_save_with_a_carrier_update_or_an_import_keeps_both(self):
        for other, changed in ((self.carrier_update, lambda r: r["last_movement_at"].startswith("2026-08-09")), (self.import_sheet, lambda r: r["order_number"] == "#55")):
            for turn in range(5):
                identity = self.add(case_revision=2)
                with workspace.db() as conn:
                    conn.execute("DELETE FROM tracking_events")
                replies = self.together(identity, lambda: self.save(identity, "mine", 2), other)
                self.assertEqual([r.status_code for r in replies], [200, 200])
                record = self.stored()
                self.assertEqual((record["notes"], record["case_status"], record["case_revision"], changed(record)), ("mine", "investigating", 3, True))
                self.assertEqual(self.kept(), [(2, "open", "first")])

    def test_this_proof_would_notice_a_missing_row_lock(self):
        real = workspace.db

        class Unlocked:
            def __init__(self):
                self.conn = real()

            def __enter__(self):
                self.conn.__enter__()
                return self

            def __exit__(self, *error):
                return self.conn.__exit__(*error)

            def execute(self, sql, values=()):
                return self.conn.execute(sql.replace(" FOR UPDATE", ""), values)
        identity = self.add()

        def unlocked(notes):
            return self.save(identity, notes)
        holder_and_watcher = iter([real(), real()])
        with patch("app.db", side_effect=lambda: next(holder_and_watcher, None) or Unlocked()):
            with self.assertLogs("app", "WARNING"):
                replies = self.together(identity, lambda: unlocked("from A"), lambda: unlocked("from B"))
        # Both believed they were first, so nobody was shown the conflict. Only the history's own key stopped the second.
        self.assertEqual(sorted(r.status_code for r in replies), [200, 503], "with the lock this is 200 and 409")
        self.assertEqual((self.stored()["case_revision"], self.kept()), (1, [(0, "open", "first")]))


class HistoryTests(DatabaseTests):
    """What was replaced can be found again, and is removed when it should be."""

    def test_every_replaced_version_comes_back_exactly(self):
        identity, texts = self.add(notes="one\r\n two \U0001f600"), ["", " <b>three</b>\n", "four"]
        for revision, text in enumerate(texts):
            self.assertEqual(self.save(identity, text, revision).status_code, 200)
        with workspace.db() as conn:
            conn.execute("ALTER DATABASE shipmode_test SET timezone TO 'Asia/Manila'")
        self.addCleanup(self.reset_zone)
        answer = self.read(identity)
        self.assertEqual((answer.status_code, answer.headers["Cache-Control"]), (200, "no-store"))
        body = answer.json
        self.assertEqual([(v["case_revision"], v["case_status"], v["notes"]) for v in body["versions"]],
                         [(2, "investigating", " <b>three</b>\n"), (1, "investigating", ""), (0, "open", "one\r\n two \U0001f600")])
        self.assertEqual({k: body[k] for k in ("id", "client_id", "case_revision", "kept", "unavailable", "next")},
                         {"id": identity, "client_id": "claritymd", "case_revision": 3, "kept": 3, "unavailable": 0, "next": None})
        self.assertIsNone(body["versions"][2]["written_at"])
        self.assertEqual(body["versions"][0]["replaced_at"], self.stored()["reviewed_at"])
        self.assertEqual(body["versions"][1]["replaced_at"], body["versions"][0]["written_at"])
        for version in body["versions"]:
            for key in ("replaced_at", "expires_at"):
                self.assertRegex(version[key], "^" + workspace.REVIEW_TIME + "$")
            self.assertEqual(datetime.fromisoformat(version["expires_at"]) - datetime.fromisoformat(version["replaced_at"]), timedelta(days=30))
        self.assertNotIn("three", workspace.app.test_client().get("/api/workspace", auth=("owner", "test-only")).text)

    def reset_zone(self):
        with workspace.db() as conn:
            conn.execute("ALTER DATABASE shipmode_test RESET timezone")

    def test_what_was_never_recorded_is_not_shown_as_blank(self):
        from psycopg.types.json import Jsonb
        identity = self.add()
        with workspace.db() as conn:
            conn.execute("UPDATE shipments SET record=%s WHERE id=%s", (Jsonb({k: v for k, v in ROW.items() if k not in ("notes", "case_status")}), identity))
        self.assertEqual(self.save(identity, "new").status_code, 200)
        self.assertEqual(self.kept(), [(0, None, None)])
        self.assertEqual([(v["case_status"], v["notes"], v["written_at"]) for v in self.read(identity).json["versions"]], [(None, None, None)])

    def test_more_than_one_page_and_gaps_are_counted_truthfully(self):
        identity = self.add(case_revision=130)
        for revision in range(130):
            if revision not in (5, 77):
                self.past(identity, revision, notes=f"n{revision}")
        seen, query, pages = [], "", 0
        while query is not None:
            body = self.read(identity, query).json
            self.assertEqual((body["kept"], body["unavailable"]), (128, 2))
            seen += [v["case_revision"] for v in body["versions"]]
            query, pages = f"?before={body['next']}" if body["next"] is not None else None, pages + 1
        self.assertEqual((seen, pages), ([r for r in range(129, -1, -1) if r not in (5, 77)], 3))
        exact = self.add(case_revision=50)
        for revision in range(50):
            self.past(exact, revision)
        self.assertEqual((len(self.read(exact).json["versions"]), self.read(exact).json["next"]), (50, None))

    def test_no_history_and_no_shipment(self):
        fresh = self.read(self.add()).json
        self.assertEqual((fresh["versions"], fresh["kept"], fresh["unavailable"]), ([], 0, 0))
        gone = self.read(self.add(case_revision=4)).json
        self.assertEqual((gone["versions"], gone["kept"], gone["unavailable"]), ([], 0, 4))
        self.assertEqual(self.read(10 ** 15).status_code, 404)
        self.assertEqual(self.read(10 ** 30).status_code, 404)

    def test_contradictory_history_or_shipment_is_an_error_not_an_empty_list(self):
        for damage in ({"case_status": "odd"}, {"client_id": "other"}, {"tracking_number": "T-9"}, {"carrier": "ups"}):
            identity = self.add(case_revision=2, **damage)
            self.past(identity, 0)
            self.assertEqual(self.read(identity).status_code, 503, repr(damage))
        for revision, fields in ((2, {}), (3, {}), (1, {"status": "odd"})):
            identity = self.add(case_revision=2)
            self.past(identity, revision, **fields)
            self.assertEqual(self.read(identity).status_code, 503, repr((revision, fields)))

    def test_a_follow_up_that_names_another_shipment_is_not_saved_or_kept(self):
        for damage in ({"client_id": "muravai"}, {"client_id": "other"}, {"carrier": "ups"}, {"tracking_number": "T-9"}):
            identity = self.add(case_revision=1, **damage)
            before = self.stored()
            for notes, status, revision in (("new", "investigating", 1), ("first", "open", 1), ("new", "investigating", 0)):
                reply = self.save(identity, notes, revision, status)
                self.assertEqual((reply.status_code, reply.json.get("saved"), "first" in reply.text), (503, False, False), repr(damage))
            self.assertEqual((self.stored(), self.kept()), (before, []))

    def test_a_damaged_version_on_a_later_page_is_never_counted_as_kept(self):
        now = datetime.now(timezone.utc)
        good = {"written": now - timedelta(days=2), "age": timedelta(days=1)}
        for damage in ({"status": "odd"}, {"written": now}, {"age": -timedelta(hours=1)}, {"written": "-infinity"}, {"written": "1999-12-31T23:59:59+00:00"}, {}):
            identity = self.add(case_revision=53)
            for revision in range(52):
                self.past(identity, revision, **{**good, **(damage if revision == 0 else {})})
            for query in ("", "?before=2"):
                reply = self.read(identity, query)
                self.assertEqual((reply.status_code, "old" in reply.text), (503, False) if damage else (200, True), repr((damage, query)))
        self.assertEqual((reply.json["kept"], reply.json["unavailable"]), (52, 1))

    def test_history_times_must_be_in_order(self):
        now = datetime.now(timezone.utc)
        for written, age, status in ((now, timedelta(days=1), 503), (now + timedelta(days=2), -timedelta(days=3), 503), (now - timedelta(days=2), -timedelta(hours=1), 503),
                                     (now - timedelta(days=2), timedelta(days=1), 200), (None, timedelta(days=1), 200), (now, timedelta(days=40), 200)):  # the last has expired
            identity = self.add(case_revision=1)
            self.past(identity, 0, age, written=written)
            self.assertEqual(self.read(identity).status_code, status, repr((written, age)))
        identity = self.add(case_revision=1, reviewed_at=(now + timedelta(days=1)).isoformat())
        before, reply = self.stored(), self.save(identity, "new", 1)
        self.assertEqual((reply.status_code, reply.json["saved"], self.stored(), self.kept()), (503, False, before, []))

    def test_the_database_itself_refuses_an_impossible_version(self):
        import psycopg
        identity = self.add(case_revision=2)
        self.past(identity, 1)
        for revision, fields in ((1, {}), (-1, {}), (2 ** 53, {}), (0, {"notes": None, "status": "open", "shipment": 10 ** 9}), (3, {"notes": None}), (3, {"status": None}), (3, {"written": None})):
            with self.assertRaises(psycopg.errors.IntegrityError, msg=repr((revision, fields))):
                self.past(fields.pop("shipment", identity), revision, **fields)
        with self.assertRaises(psycopg.errors.ForeignKeyViolation), workspace.db() as conn:
            conn.execute("DELETE FROM shipments WHERE id=%s", (identity,))
        self.assertEqual((len(self.kept()), self.stored()["notes"]), (1, "first"))

    def test_a_failure_between_or_after_the_two_writes_undoes_both(self):
        real = workspace.db

        class Failing:
            def __init__(self, at):
                self.conn, self.at = real(), at

            def __enter__(self):
                self.conn.__enter__()
                return self

            def __exit__(self, *error):
                return self.conn.__exit__(*error)

            def execute(self, sql, values=()):
                if self.at == "between" and sql.startswith("UPDATE shipments"):
                    raise RuntimeError("forced")
                done = self.conn.execute(sql, values)
                if self.at == "after" and sql.startswith("UPDATE shipments"):
                    raise RuntimeError("forced")
                if self.at == "database" and sql.startswith("INSERT INTO follow_up_history"):
                    self.conn.execute("SELECT 1/0")
                return done
        for at in ("between", "after", "database"):
            identity = self.add(case_revision=1)
            before = self.stored()
            with patch("app.db", side_effect=lambda: Failing(at)), self.assertLogs("app", "WARNING"):
                self.assertEqual(self.save(identity, "lost", 1).status_code, 503)
            self.assertEqual((self.stored(), self.kept()), (before, []), at)
            self.assertEqual(self.save(identity, "lost", 1).status_code, 200)

    def test_a_version_already_kept_or_a_missing_table_stops_the_save(self):
        identity = self.add(case_revision=1)
        self.past(identity, 1, notes="kept before")
        before = self.stored()
        with self.assertLogs("app", "WARNING") as logs:
            reply = self.save(identity, "MARKER", 1)
        self.assertEqual((reply.status_code, reply.json["saved"], self.stored(), self.kept()), (503, False, before, [(1, "open", "kept before")]))
        with workspace.db() as conn:
            conn.execute("ALTER TABLE follow_up_history RENAME TO away")
        try:
            with self.assertLogs("app", "WARNING") as more:
                reply = self.save(identity, "MARKER", 1)
                self.assertEqual(self.read(identity).status_code, 503)
            self.assertEqual((reply.status_code, reply.json["saved"], self.stored()), (503, False, before))
        finally:
            with workspace.db() as conn:
                conn.execute("ALTER TABLE away RENAME TO follow_up_history")
        self.assertNotIn("MARKER", str(logs.output + more.output))

    def test_setting_up_the_tables_again_changes_nothing(self):
        identity = self.add(case_revision=1)
        self.save(identity, "second", 1)
        before = self.stored(), self.kept()
        for _ in range(2):
            self.assertEqual(self.command("init-db")[0], 0)
        self.assertEqual((self.stored(), self.kept()), before)
        with workspace.db() as conn:  # a database from before this table existed
            conn.execute("DROP TABLE follow_up_history")
        self.assertEqual(self.command("init-db")[0], 0)
        self.assertEqual((self.stored(), self.kept()), (before[0], []))

    def test_expired_versions_are_hidden_then_deleted(self):
        identity, day = self.add(case_revision=4), timedelta(days=1)
        other = self.second()
        for revision, age in ((0, 31 * day), (1, 30 * day), (2, 30 * day - timedelta(minutes=5)), (3, 0 * day)):
            self.past(identity, revision, age)
        self.past(other, 5, 400 * day)
        body = self.read(identity).json
        self.assertEqual(([v["case_revision"] for v in body["versions"]], body["kept"], body["unavailable"]), ([3, 2], 2, 2))
        everything = self.kept()
        code, text = self.command("prune-follow-up-history")
        self.assertEqual((code, "3" in text, self.kept()), (0, True, everything))
        with patch.dict(os.environ, {"FOLLOW_UP_HISTORY_DAYS": "x"}):
            self.assertNotEqual(self.command("prune-follow-up-history", "--confirm")[0], 0)
        self.assertEqual(self.kept(), everything)
        self.assertEqual(self.command("prune-follow-up-history", "--confirm")[0], 0)
        self.assertEqual(([r[0] for r in self.kept(identity)], [r[0] for r in self.kept(other)]), ([2, 3], [0]))
        self.assertEqual(self.stored_of(identity)["case_revision"], 4)

    def test_the_period_ends_exactly_on_time(self):
        now = datetime(2026, 12, 29, 10, tzinfo=timezone.utc)
        identity = self.add(case_revision=1)
        with workspace.db() as conn:
            conn.execute("INSERT INTO follow_up_history VALUES(%s,0,'open','old',NULL,%s)", (identity, now - timedelta(days=30)))
        for at, shown in ((now - timedelta(microseconds=1), 1), (now, 0)):
            with patch("app.utcnow", return_value=at):
                self.assertEqual(len(self.read(identity).json["versions"]), shown)
                self.command("prune-follow-up-history", "--confirm")
                self.assertEqual(len(self.kept()), shown)

    def stored_of(self, identity):
        with workspace.db() as conn:
            return conn.execute("SELECT record FROM shipments WHERE id=%s", (identity,)).fetchone()[0]

    def test_one_shipments_history_can_be_deleted_and_nothing_else(self):
        identity = self.add()
        other = self.second()
        self.save(identity, "MARKER one")
        self.save(identity, "MARKER two", 1)
        before = self.stored_of(identity), self.kept()
        code, text = self.command("delete-follow-up-history", identity)
        self.assertEqual((code, "2" in text, (self.stored_of(identity), self.kept())), (0, True, before))
        code, more = self.command("delete-follow-up-history", identity, "--confirm")
        self.assertEqual((code, self.kept(identity), self.stored_of(identity), len(self.kept(other))), (0, [], before[0], 1))
        self.assertNotEqual(self.command("delete-follow-up-history", 10 ** 15, "--confirm")[0], 0)
        self.assertNotIn("MARKER", text + more)
        self.assertEqual(self.read(identity).json["unavailable"], 2)
        self.assertEqual(self.save(identity, "three", 2).status_code, 200)
        self.assertEqual(self.kept(identity), [(2, "investigating", "MARKER two")])

    def test_deleting_or_pruning_while_someone_saves(self):
        for turn in range(5):
            identity = self.add(case_revision=2)
            self.past(identity, 0, timedelta(days=60))
            self.past(identity, 1)
            replies = self.together(identity, lambda: self.save(identity, "mine", 2), lambda: self.command("delete-follow-up-history", identity, "--confirm"))
            self.assertEqual((replies[0].status_code, replies[1][0]), (200, 0))
            self.assertIn(self.kept(), ([], [(2, "open", "first")]), "the save came wholly before or wholly after the deletion")
            self.assertEqual((self.stored()["notes"], self.stored()["case_revision"]), ("mine", 3))
        identity = self.add(case_revision=2)
        self.past(identity, 0, timedelta(days=60))
        self.past(identity, 1)
        replies, start = [None, None], threading.Barrier(2)

        def run(index, call):
            start.wait(10)
            replies[index] = call()
        threads = [threading.Thread(target=run, args=(0, lambda: self.save(identity, "mine", 2))), threading.Thread(target=run, args=(1, lambda: self.command("prune-follow-up-history", "--confirm")))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        self.assertEqual((replies[0].status_code, replies[1][0], [r[0] for r in self.kept()]), (200, 0, [1, 2]))

    def test_one_read_is_one_moment(self):
        """A save that lands between the two questions of a read must not make its counts contradict each other."""
        identity, real, test = self.add(case_revision=1), workspace.db, self
        self.past(identity, 0)

        class Between:
            def __init__(self):
                self.conn = real()

            def __enter__(self):
                self.conn.__enter__()
                return self

            def __exit__(self, *error):
                return self.conn.__exit__(*error)

            def execute(self, sql, values=()):
                done = self.conn.execute(sql, values)
                if "FROM shipments" in sql:
                    with patch("app.db", real):
                        test.assertEqual(test.save(identity, "meanwhile", 1).status_code, 200)
                return done
        with patch("app.db", side_effect=Between):
            body = self.read(identity).json
        self.assertEqual((body["case_revision"], body["kept"], body["unavailable"]), (1, 1, 0))
        self.assertEqual(self.read(identity).json["kept"], 2)


if __name__ == "__main__":
    unittest.main()
