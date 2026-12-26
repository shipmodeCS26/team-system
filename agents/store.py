"""The agents' memory: one SQLite file (AGENTS_DB_PATH). No customer names or addresses are stored."""
from __future__ import annotations

import json
import os
import pathlib
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

CLOSED_CASES = ("NOT_NEEDED", "REJECTED", "CLOSED", "CANCELLED")
STUCK = timedelta(minutes=30)   # a run still marked RUNNING after this was killed
RETRY = timedelta(minutes=10)
ATTEMPTS = 3

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, job TEXT NOT NULL, slot TEXT NOT NULL,
  started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 1,
  clients TEXT NOT NULL DEFAULT '{{}}', UNIQUE(job, slot));
CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, job TEXT NOT NULL,
  client_id TEXT NOT NULL, kind TEXT NOT NULL, priority INTEGER NOT NULL, title TEXT NOT NULL,
  reason TEXT NOT NULL, next_step TEXT NOT NULL, opened_at TEXT NOT NULL, seen_at TEXT NOT NULL,
  closed_at TEXT, proof TEXT);
CREATE TABLE IF NOT EXISTS facts(id INTEGER PRIMARY KEY, client_id TEXT NOT NULL, topic TEXT NOT NULL,
  subject TEXT NOT NULL, statement TEXT NOT NULL, status TEXT NOT NULL, source TEXT NOT NULL,
  created_at TEXT NOT NULL, expires_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cases(id INTEGER PRIMARY KEY, client_id TEXT NOT NULL, order_name TEXT NOT NULL,
  shipment_id TEXT NOT NULL, sku TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity > 0),
  reason TEXT NOT NULL, state TEXT NOT NULL, checks TEXT NOT NULL DEFAULT '[]',
  confirmations TEXT NOT NULL DEFAULT '{{}}', others TEXT NOT NULL DEFAULT '[]', known TEXT NOT NULL DEFAULT '[]',
  approved_by TEXT, new_shipment_id TEXT, opened_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_case ON cases(client_id, shipment_id, sku)
  WHERE state NOT IN {CLOSED_CASES};
CREATE TABLE IF NOT EXISTS case_events(id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL, at TEXT NOT NULL,
  who TEXT NOT NULL, event TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS midnight_stock(client_id TEXT NOT NULL, day TEXT NOT NULL, read_at TEXT NOT NULL,
  levels TEXT NOT NULL, PRIMARY KEY(client_id, day));
CREATE TABLE IF NOT EXISTS comparisons(client_id TEXT NOT NULL, day TEXT NOT NULL, sku TEXT NOT NULL,
  calculated INTEGER NOT NULL, available INTEGER NOT NULL, committed INTEGER NOT NULL, PRIMARY KEY(client_id, day, sku));
CREATE TABLE IF NOT EXISTS drafts(id INTEGER PRIMARY KEY, client_id TEXT NOT NULL, template TEXT NOT NULL,
  text TEXT, ok INTEGER NOT NULL, problems TEXT NOT NULL, created_at TEXT NOT NULL);
""" + "".join(
    f"CREATE TRIGGER IF NOT EXISTS {table}_{action.lower()} BEFORE {action} ON {table} "
    f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END;\n"
    for table in ("facts", "case_events") for action in ("UPDATE", "DELETE"))


def default_path() -> str:
    demo = os.getenv("AGENTS_DEMO", "").lower() == "true"
    live = os.getenv("AGENTS_DB_PATH") or "private/agents.db"
    return str(pathlib.Path(live).with_name("agents-demo.db")) if demo else live   # made-up data never meets real


def stamp(value: datetime) -> str:
    """UTC, always the same shape, so stored times sort and compare as text."""
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self, path: str | None = None):
        self.path = path or default_path()
        pathlib.Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._open() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _open(self):
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def write(self):
        """One transaction: all of it is saved, or none of it."""
        with self._open() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    def rows(self, sql: str, *args) -> list[dict]:
        with self._open() as db:
            return [dict(row) for row in db.execute(sql, args)]

    # Runs -------------------------------------------------------------------------------------
    def claim(self, job: str, slot: str, now: datetime) -> bool:
        """Take this slot, so it runs once even with two workers. A killed or failed run is retried."""
        with self.write() as db:
            row = db.execute("SELECT * FROM runs WHERE job=? AND slot=?", (job, slot)).fetchone()
            if row is None:
                db.execute("INSERT INTO runs(job,slot,started_at,status) VALUES(?,?,?,'RUNNING')",
                           (job, slot, stamp(now)))
                return True
            failed = row["status"] == "FAILED" or (row["status"] == "PARTIAL" and any(
                client["state"] == "FAILED" for client in json.loads(row["clients"]).values()))
            wait = STUCK if row["status"] == "RUNNING" else RETRY if failed else None
            if wait is None or row["attempts"] >= ATTEMPTS or row["started_at"] > stamp(now - wait):
                return False
            db.execute("UPDATE runs SET status='RUNNING', started_at=?, finished_at=NULL, attempts=attempts+1 "
                       "WHERE id=?", (stamp(now), row["id"]))
            return True

    def finish(self, job: str, slot: str, status: str, clients: dict, tasks: list[dict], facts: list[dict],
               now: datetime) -> None:
        """Save a run with its tasks and facts together. A task closes only when this run read that
        client completely (state OK) and no longer shows it. `now` is when the run started: anything saved
        by a run that started later is left alone."""
        seen = {task["key"] for task in tasks}
        with self.write() as db:
            db.execute("UPDATE runs SET status=?, finished_at=?, clients=? WHERE job=? AND slot=?",
                       (status, stamp(now), json.dumps(clients), job, slot))
            for task in tasks:
                db.execute(
                    "INSERT INTO tasks(key,job,client_id,kind,priority,title,reason,next_step,opened_at,seen_at) "
                    "VALUES(:key,:job,:client_id,:kind,:priority,:title,:reason,:next_step,:now,:now) "
                    "ON CONFLICT(key) DO UPDATE SET priority=excluded.priority, title=excluded.title, "
                    "reason=excluded.reason, next_step=excluded.next_step, seen_at=excluded.seen_at, "
                    "opened_at=CASE WHEN closed_at IS NULL THEN opened_at ELSE excluded.opened_at END, "
                    "closed_at=NULL, proof=NULL WHERE excluded.seen_at >= tasks.seen_at "
                    "AND excluded.seen_at >= COALESCE(tasks.closed_at, '')", {**task, "job": job, "now": stamp(now)})
            for client_id, result in clients.items():
                if result["state"] not in ("OK", "NOT_CONNECTED"):
                    continue
                for row in db.execute("SELECT id,key,kind FROM tasks WHERE job=? AND client_id=? AND closed_at IS NULL "
                                      "AND seen_at<=?", (job, client_id, stamp(now))).fetchall():
                    if row["key"] not in seen and (result["state"] == "OK" or row["kind"] == "source_lost"):
                        db.execute("UPDATE tasks SET closed_at=?, proof=? WHERE id=?",
                                   (stamp(now), f"No longer shown by the complete {job} read of {stamp(now)}",
                                    row["id"]))
            for fact in facts:
                self._insert_fact(db, now=now, **fact)

    def last_run(self, job: str) -> dict | None:
        found = self.rows("SELECT * FROM runs WHERE job=? AND finished_at IS NOT NULL "
                          "ORDER BY started_at DESC, id DESC LIMIT 1", job)
        return found[0] if found else None

    def last_ok(self, job: str, client_id: str, since: datetime) -> bool:
        """Whether this job read this client completely at any time since then."""
        return any((json.loads(run["clients"]).get(client_id) or {}).get("state") == "OK" for run in self.rows(
            "SELECT clients FROM runs WHERE job=? AND started_at>=? ORDER BY id DESC", job, stamp(since)))

    def backup(self, now: datetime, keep: int = 14) -> str | None:
        """One checked copy a day next to the database, the newest `keep` kept. None if today's exists."""
        folder = pathlib.Path(self.path).resolve().parent / "backups"
        name = pathlib.Path(self.path).stem
        target = folder / f"{name}-{stamp(now)[:10]}.db"
        if target.exists():
            return None
        folder.mkdir(exist_ok=True)
        part = target.with_suffix(".part")
        part.unlink(missing_ok=True)
        with self._open() as db:
            copy = sqlite3.connect(part)
            try:
                db.backup(copy)
                if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise RuntimeError("The database copy did not pass its check.")
            finally:
                copy.close()
        part.rename(target)
        for old in sorted(folder.glob(f"{name}-????-??-??.db"))[:-keep]:
            old.unlink()
        return str(target)

    # Midnight stock ------------------------------------------------------------------------------
    def save_stock(self, client_id, day, levels, now) -> None:
        with self.write() as db:
            db.execute("INSERT OR IGNORE INTO midnight_stock VALUES(?,?,?,?)",
                       (client_id, day, stamp(now), json.dumps(levels)))

    def stock_at(self, client_id, day) -> dict | None:
        """{sku: {"available", "committed"}} read just after this day ended, or None."""
        found = self.rows("SELECT levels FROM midnight_stock WHERE client_id=? AND day=?", client_id, day)
        return json.loads(found[0]["levels"]) if found else None

    def save_comparison(self, client_id, day, sku, calculated, available, committed) -> None:
        with self.write() as db:
            db.execute("INSERT OR REPLACE INTO comparisons VALUES(?,?,?,?,?,?)",
                       (client_id, day, sku, calculated, available, committed))

    def comparisons(self, client_id) -> list[dict]:
        return self.rows("SELECT * FROM comparisons WHERE client_id=? ORDER BY day, sku", client_id)

    def open_tasks(self) -> list[dict]:
        return self.rows("SELECT * FROM tasks WHERE closed_at IS NULL ORDER BY priority, opened_at, id")

    # Facts and drafts ---------------------------------------------------------------------------
    @staticmethod
    def _insert_fact(db, client_id, topic, subject, statement, status, source, now, expires_at) -> int:
        return db.execute("INSERT INTO facts(client_id,topic,subject,statement,status,source,created_at,expires_at) "
                          "VALUES(?,?,?,?,?,?,?,?)", (client_id, topic, subject, statement, status, source,
                                                      stamp(now), stamp(expires_at))).lastrowid

    def add_fact(self, client_id, topic, subject, statement, status, source, now, expires_at) -> int:
        with self.write() as db:
            return self._insert_fact(db, client_id, topic, subject, statement, status, source, now, expires_at)

    def fact(self, fact_id: int) -> dict | None:
        found = self.rows("SELECT * FROM facts WHERE id=?", fact_id)
        return found[0] if found else None

    def overtaken(self, fact: dict) -> bool:
        """True when a later check of the same thing is on file, whatever it said. A later look at an order
        replaces every fact from the earlier look, including shipments it no longer shows."""
        order, _, shipment = fact["subject"].rpartition("/")
        for newer in self.rows("SELECT subject,created_at FROM facts WHERE client_id=? AND topic=? AND id>?",
                               fact["client_id"], fact["topic"], fact["id"]):
            if newer["subject"] == fact["subject"]:
                return True
            if fact["topic"] == "order" and order:
                name, _, other = newer["subject"].rpartition("/")
                if other == shipment or (name == order and newer["created_at"] > fact["created_at"]):
                    return True
        return False

    def facts(self, client_id: str) -> list[dict]:
        """The newest fact per topic and subject."""
        return self.rows("SELECT * FROM facts WHERE id IN (SELECT MAX(id) FROM facts WHERE client_id=? "
                         "GROUP BY topic, subject) ORDER BY topic, subject", client_id)

    def add_draft(self, client_id, template, text, ok, problems, now) -> int:
        with self.write() as db:
            return db.execute("INSERT INTO drafts(client_id,template,text,ok,problems,created_at) VALUES(?,?,?,?,?,?)",
                              (client_id, template, text, int(ok), json.dumps(problems), stamp(now))).lastrowid

    def drafts(self, limit: int = 20) -> list[dict]:
        return self.rows("SELECT * FROM drafts ORDER BY id DESC LIMIT ?", limit)

    # Reship cases -------------------------------------------------------------------------------
    def case(self, case_id: int) -> dict | None:
        found = self.rows("SELECT * FROM cases WHERE id=?", case_id)
        return self._decode(found[0]) if found else None

    def cases(self) -> list[dict]:
        return [self._decode(row) for row in self.rows(f"SELECT * FROM cases WHERE state NOT IN {CLOSED_CASES} "
                                                       "ORDER BY id")]

    @staticmethod
    def _decode(row: dict) -> dict:
        return {**row, **{name: json.loads(row[name]) for name in ("checks", "confirmations", "others", "known")}}

    def claimed(self, case: dict) -> dict:
        """{shipment id: units of this case's SKU already counted as another case's reship}."""
        return {row["new_shipment_id"]: row["units"] for row in self.rows(
            "SELECT new_shipment_id, SUM(CASE WHEN sku=? THEN quantity ELSE 0 END) AS units FROM cases "
            "WHERE client_id=? AND id<>? AND new_shipment_id IS NOT NULL GROUP BY new_shipment_id",
            case["sku"], case["client_id"], case["id"])}

    def update_case(self, case: dict, who: str, event: str, detail: str, now: datetime, **changes) -> dict:
        """Change a case and record who did what. Refuses if the case changed since it was read."""
        values = {name: json.dumps(value) if isinstance(value, (list, dict)) else value
                  for name, value in changes.items()}
        columns = "".join(f", {name}=?" for name in values)
        with self.write() as db:
            done = db.execute(f"UPDATE cases SET updated_at=?{columns} WHERE id=? AND state=? AND confirmations=?",
                              (stamp(now), *values.values(), case["id"], case["state"],
                               json.dumps(case["confirmations"])))
            if done.rowcount != 1:
                raise RuntimeError("This case changed while it was being updated. Open it again.")
            self.event(db, case["id"], who, event, detail, now)
        return self.case(case["id"])

    @staticmethod
    def event(db, case_id, who, event, detail, now) -> None:
        db.execute("INSERT INTO case_events(case_id,at,who,event,detail) VALUES(?,?,?,?,?)",
                   (case_id, stamp(now), who, event, detail))

    def events(self, case_id: int) -> list[dict]:
        return self.rows("SELECT at,who,event,detail FROM case_events WHERE case_id=? ORDER BY id", case_id)
