"""One list of what needs a person, worst first."""
from __future__ import annotations

import registry
from agents import orders, schedule

JOB_NAMES = {"shipments": "Late shipments", "stock_check": "Stock vs. Sheet", "ledger": "Stock calculation",
             "receiving": "Receiving", "reships": "Reships"}


def build(store, now) -> dict:
    names = {client.id: client.name for client in registry.ROSTER}
    tasks = [{**task, "client": names.get(task["client_id"], task["client_id"])} for task in store.open_tasks()]
    health = schedule.health(store, now)
    for entry in health["jobs"].values():
        entry["last_run_text"] = orders.eastern(entry["last_run"]) if entry["last_run"] else None
    behind = [JOB_NAMES[job] for job, entry in health["jobs"].items() if entry["state"] != "OK"]
    if behind:
        summary = f"{len(tasks)} open. This list is not complete: {', '.join(behind)} did not finish fully."
    else:
        summary = f"{len(tasks)} open. Every check ran." if tasks else "Nothing needs you. Every check ran."
    return {"summary": summary, "tasks": tasks, "health": health}
