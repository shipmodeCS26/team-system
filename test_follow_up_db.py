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
from unittest.mock import patch

import app as workspace

DSN = "postgresql://shipmode_test:shipmode_test@127.0.0.1:5432/shipmode_test"
ENV = {"APP_MODE": "live", "DATABASE_URL": DSN, "WORKSPACE_USER": "owner", "WORKSPACE_PASSWORD": "test-only",
       "SECRET_KEY": "test-key", "SSK_WEBHOOK_SECRET_CLARITYMD": "test-webhook"}
ROW = {"client_id": "claritymd", "carrier": "usps", "tracking_number": "T-1", "carrier_status": "in_transit", "order_number": "#1",
       "case_status": "open", "notes": "first", "last_movement_at": "2026-08-01T12:00:00+00:00", "events": []}


@unittest.skipUnless(os.getenv("FOLLOW_UP_DB_TEST") == "1", "needs the throwaway PostgreSQL; see the Follow-up save test workflow")
class SimultaneousSaveTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, ENV, clear=False))
        result = workspace.app.test_cli_runner().invoke(args=["init-db"])
        self.assertEqual(result.exit_code, 0, result.output)
        with workspace.db() as conn:
            self.assertEqual(conn.execute("SELECT current_database()").fetchone()[0], "shipmode_test")
            conn.execute("DELETE FROM shipments")
            conn.execute("DELETE FROM tracking_events")

    def add(self, **extra):
        from psycopg.types.json import Jsonb
        with workspace.db() as conn:
            conn.execute("DELETE FROM shipments")
            return conn.execute("INSERT INTO shipments(client_id,carrier,tracking_number,record) VALUES('claritymd','usps','T-1',%s) RETURNING id",
                                (Jsonb({**ROW, **({"reviewed_at": "2026-08-01T12:00:00+00:00"} if extra.get("case_revision") else {}), **extra}),)).fetchone()[0]

    def stored(self):
        with workspace.db() as conn:
            return conn.execute("SELECT record FROM shipments").fetchone()[0]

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

    def test_the_same_save_twice_at_once_counts_once(self):
        identity = self.add(case_revision=4)
        replies = self.together(identity, *[lambda: self.save(identity, "same", 4)] * 2)
        self.assertEqual([(r.status_code, r.json["case_revision"]) for r in replies], [(200, 5), (200, 5)])
        self.assertEqual(sorted(r.json["changed"] for r in replies), [False, True], "only the one that wrote says so")
        self.assertEqual(replies[0].json["reviewed_at"], replies[1].json["reviewed_at"])
        self.assertEqual(self.stored()["case_revision"], 5)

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
            replies = self.together(identity, lambda: unlocked("from A"), lambda: unlocked("from B"))
        self.assertEqual([r.status_code for r in replies], [200, 200], "without the lock both saves are accepted, and one is lost")


if __name__ == "__main__":
    unittest.main()
