"""One list of what needs a person, worst first."""
from __future__ import annotations

import registry
from agents import orders, schedule

JOB_NAMES = {"shipments": "Late shipments", "stock_check": "Stock vs. Sheet", "ledger": "Stock calculation",
             "receiving": "Receiving", "reships": "Reships"}
NOT_COVERED = ("WhatsApp not covered. Slack isn't read either. Requests and promises made there are not in this list, "
               "so check both yourself.")


def _unchecked(health, names) -> list[str]:
    """For each job that ran: the clients it could not check, by name. Not connected is not "all clear"."""
    lines = []
    for job, entry in health["jobs"].items():
        if entry["state"] in ("MISSED", "FAILED") or job == "reships":
            continue
        states = entry.get("clients", {})
        missing = [name for cid, name in names.items()
                   if states.get(cid, {}).get("state", "NOT_CONNECTED") in ("NOT_CONNECTED", "FAILED")]
        if missing:
            lines.append(f"{JOB_NAMES[job]}: {', '.join(missing)}")
    return lines


def build(store, now) -> dict:
    names = {client.id: client.name for client in registry.ROSTER}
    tasks = [{**task, "client": names.get(task["client_id"], task["client_id"])} for task in store.open_tasks()]
    health = schedule.health(store, now)
    for entry in health["jobs"].values():
        entry["last_run_text"] = orders.eastern(entry["last_run"]) if entry["last_run"] else None
    behind = [JOB_NAMES[job] for job, entry in health["jobs"].items() if entry["state"] != "OK"]
    unchecked = _unchecked(health, names)
    if behind:
        summary = f"{len(tasks)} open. This list is not complete: {', '.join(behind)} did not finish fully."
    else:
        summary = (f"{len(tasks)} open." if tasks else "No tasks found.") + (
            " Every connected check ran." + (" Some clients were not checked; see below." if unchecked else ""))
    return {"summary": summary, "not_covered": NOT_COVERED, "unchecked": unchecked, "tasks": tasks, "health": health}
