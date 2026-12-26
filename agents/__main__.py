"""Command line for the agents. Every command prints JSON.

  python -m agents my-day                              what needs a person, worst first
  python -m agents health                              exits 1 when a job was missed or failed
  python -m agents tick | worker | run <job>           run what is due | keep running | run one job now
  python -m agents facts  --client puravita            facts on file and whether they can be quoted
  python -m agents order  --client puravita --order "#1001"
  python -m agents compare --client puravita           each balance next to ShipSidekick at midnight, per day
  python -m agents live-check [--client puravita]      read-only: does each connection behave as expected
  python -m agents draft  --client puravita --file draft.txt
  python -m agents reship open --client puravita --order "#1001" --shipment ID --sku CODE --quantity 1 --reason lost
  python -m agents reship check|show 3                 (confirm, approve and reject are only on the My Day page)
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
from datetime import datetime, timezone

import registry
from agents import gate, jobs, live_check, my_day, orders, reship, schedule
from agents.store import Store


def make_sources(now):
    if os.getenv("AGENTS_DEMO", "").lower() == "true":
        from agents.demo import DemoSources
        return DemoSources(now)
    from agents.sources import LiveSources
    return LiveSources()


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="python -m agents", description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = top.add_subparsers(dest="command", required=True)
    for name in ("my-day", "health", "tick", "worker"):
        commands.add_parser(name)
    commands.add_parser("run").add_argument("job", choices=list(jobs.JOBS))
    commands.add_parser("live-check").add_argument("--client", choices=registry.ids())
    for name in ("facts", "order", "draft", "compare"):
        command = commands.add_parser(name)
        command.add_argument("--client", required=True, choices=registry.ids())
        if name == "order":
            command.add_argument("--order", required=True)
        if name == "draft":
            text = command.add_mutually_exclusive_group(required=True)
            text.add_argument("--text")
            text.add_argument("--file")
    actions = commands.add_parser("reship").add_subparsers(dest="action", required=True)
    opening = actions.add_parser("open")
    opening.add_argument("--client", required=True, choices=registry.ids())
    for name in ("--order", "--shipment", "--sku"):
        opening.add_argument(name, required=True)
    opening.add_argument("--quantity", required=True, type=int)
    opening.add_argument("--reason", required=True, choices=list(reship.REASONS))
    for name in ("check", "show"):
        actions.add_parser(name).add_argument("case", type=int)
    return top


def main(argv=None) -> int:
    args, now = parser().parse_args(argv), datetime.now(timezone.utc)
    store, sources, code = Store(), make_sources(now), 0
    if args.command == "worker":
        schedule.worker(store, sources)
    try:
        if args.command == "my-day":
            day = my_day.build(store, now)
            out = {"summary": day["summary"], "not_covered": day["not_covered"], "not_checked": day["unchecked"], "tasks": [
                {name: task[name] for name in ("client", "title", "reason", "next_step")} for task in day["tasks"]]}
        elif args.command == "health":
            out = schedule.health(store, now)
            code = 0 if out["ok"] else 1
            for entry in out["jobs"].values():
                entry.pop("clients")
                entry["last_run"] = orders.eastern(entry["last_run"]) if entry["last_run"] else None
        elif args.command == "tick":
            out = schedule.tick(store, sources, now)
        elif args.command == "run":
            out = jobs.run(store, args.job, sources, now)
            code = 1 if out["status"] == "FAILED" else 0
        elif args.command == "facts":
            out = [{"id": fact["id"], "status": fact["status"], "statement": fact["statement"],
                    "expires_at": orders.eastern(fact["expires_at"])}
                   for fact in store.facts(args.client)]
        elif args.command == "compare":
            out = [{**found, "matches": [basis for basis, value in (
                ("available", found["available"]), ("available + committed", found["available"] + found["committed"]))
                if value == found["calculated"]]} for found in store.comparisons(args.client)]
        elif args.command == "live-check":
            out = live_check.run([args.client] if args.client else registry.ids(), now)
            code = 1 if any(c["result"] == "FAIL" for checks in out.values() for c in checks) else 0
        elif args.command == "order":
            out = orders.lookup(store, sources, args.client, args.order, now)
        elif args.command == "draft":
            text = args.text if args.text is not None else pathlib.Path(args.file).read_text()
            out = gate.draft(store, args.client, text, now)
            if not out["ok"]:
                out["holding_reply"], code = gate.HOLDING_REPLY, 1
        elif args.action == "open":
            case = reship.open_case(store, args.client, args.order, args.shipment, args.sku, args.quantity,
                                    args.reason, now)
            out = reship.check(store, sources, case, now)
            jobs.run(store, "reships", sources, now)
        elif args.action == "check":
            out = reship.check(store, sources, args.case, now)
            jobs.run(store, "reships", sources, now)
        else:
            out = store.case(args.case) or {"error": "That reship case does not exist."}
            out["history"] = store.events(args.case)
    except reship.Refused as refused:
        out, code = {"error": str(refused)}, 1
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
