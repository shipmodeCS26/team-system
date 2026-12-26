"""When each job runs (Eastern time) and whether it really did."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

from agents import jobs
from agents.orders import ET

TIMES = {"shipments": ("06:00", "13:00"), "stock_check": ("06:05", "13:05"), "ledger": ("06:10",),
         "receiving": ("06:15", "13:15"), "reships": tuple(f"{hour:02}:20" for hour in range(7, 20))}
GRACE = timedelta(minutes=45)


def latest_slot(job: str, now: datetime) -> str:
    """The newest scheduled time at or before now, as an ISO time with its Eastern offset."""
    today = now.astimezone(ET).date()
    slots = []
    for day in (today, today - timedelta(days=1)):
        for text in TIMES[job]:
            hour, minute = map(int, text.split(":"))
            slots.append(datetime(day.year, day.month, day.day, hour, minute, tzinfo=ET))
    return max(slot for slot in slots if slot <= now).isoformat()


def tick(store, sources, now: datetime) -> list[dict]:
    """Run whatever is due. Safe to call as often as you like: each slot runs once."""
    done = []
    for extra in (lambda: store.backup(now), lambda: jobs.take_midnight_stock(store, sources, now)):
        try:
            extra()
        except Exception as error:  # noqa: BLE001 - never stops the jobs; both are tried again next time
            jobs.log.warning("agent upkeep failed type=%s", type(error).__name__)
    for job in jobs.JOBS:
        slot = latest_slot(job, now)
        if store.claim(job, slot, now):
            done.append(jobs.run(store, job, sources, now, slot))
    return done


def health(store, now: datetime) -> dict:
    """Judged from what is saved, so it also shows a worker that stopped. `ok`: nothing missed or failed.
    `complete`: every job also read every connected client in full."""
    result = {}
    for job in jobs.JOBS:
        expected = datetime.fromisoformat(latest_slot(job, now - GRACE)).astimezone(timezone.utc)
        run = store.last_run(job)
        at = datetime.fromisoformat(run["started_at"].replace("Z", "+00:00")) if run else None
        state = "MISSED" if at is None or at < expected else run["status"]
        result[job] = {"state": state, "last_run": run["started_at"] if run else None,
                       "clients": json.loads(run["clients"]) if run else {}}
    states = {entry["state"] for entry in result.values()}
    return {"ok": not states & {"MISSED", "FAILED"}, "complete": states == {"OK"}, "jobs": result}


def worker(store, sources, seconds: int = 60) -> None:
    while True:
        try:
            tick(store, sources, datetime.now(timezone.utc))
        except Exception as error:  # noqa: BLE001 - keep going; a job that did not run shows as MISSED
            jobs.log.warning("agent tick failed type=%s", type(error).__name__)
        time.sleep(seconds)
