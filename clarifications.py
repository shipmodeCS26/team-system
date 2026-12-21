"""Warehouse clarifications (Issue #54): one read-only list of what the office needs the warehouse to answer.

Items come from a private ShipMode-owned Google Sheet (tab "Clarifications", one row per question), read with
the same read-only service account as the inventory Sheets. Its spreadsheet ID lives only in the private
CLARIFICATIONS_SHEET_ID setting. Nothing here writes anywhere or changes any inventory number: the page shows
questions, not balances. Rows the parser cannot place are listed as row problems, never guessed into a client.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import date, timedelta

from inventory import ERRORS as SHEET_ERRORS, SHEET_ID, SourceError, source_config
from ledger_sources import SheetReader, column_letter, parse_day
from tracking import CLIENTS

log = logging.getLogger(__name__)
TAB = "'Clarifications'"
LAST_ROW = 1000
CACHE_SECONDS = 45

# Vitalia is served by the warehouse but is not one of the six workspace stores yet (Issues #44/#45);
# it is listed here only so its warehouse questions can be shown.
CLIENT_NAMES = {**{client["id"]: client["name"] for client in CLIENTS}, "vitalia": "Vitalia"}
CLIENT_ORDER = ["muravai", "onset", "vitalia", "fascial-labs", "puravita", "nuerosmile", "claritymd"]
ALIASES = {"fascial": "fascial-labs", "fascial labs": "fascial-labs", "fascial. labs": "fascial-labs",
           "neurosmile": "nuerosmile", "clarity md": "claritymd"}

COLUMNS = {
    "client": "Client", "group": "Group", "shipment": "PO / Shipment", "question": "Question",
    "need": "What we need", "tracking": "Tracking numbers", "carrier": "Carrier says",
    "carrier_date": "Carrier date", "opened": "Opened", "urgency": "Urgency", "status": "Status",
    "answer": "Answer", "answered_by": "Answered by", "answered_date": "Answered date",
}
REQUIRED = ("client", "group", "question", "status")
GROUPS = {"received": "Received", "needs_answer": "Needs your answer", "not_arrived": "Not arrived yet"}
GROUP_ALIASES = {"received": "received", "needs answer": "needs_answer", "needs your answer": "needs_answer",
                 "needs clarification": "needs_answer", "not arrived": "not_arrived", "not arrived yet": "not_arrived"}
STATUSES = {"open": "open", "answered": "answered", "closed": "closed", "done": "closed"}
NEEDS = ("Yes / no", "Count", "Units per box", "Label photo", "Receive + count")
ERRORS = {**SHEET_ERRORS,
          "not_configured": "The clarifications Sheet is not set up in the private deployment settings.",
          "no_tab": "The clarifications Sheet has no 'Clarifications' tab.",
          "clarifications_layout": "The Clarifications tab headers changed; questions were not loaded."}
_cache: dict = {}
_lock = threading.Lock()


def enabled() -> bool:
    return bool(os.getenv("CLARIFICATIONS_SHEET_ID"))


def _client_id(value: str) -> str | None:
    text = " ".join(str(value or "").strip().lower().split())
    text = ALIASES.get(text, text)
    if text in CLIENT_NAMES:
        return text
    by_name = {name.lower(): cid for cid, name in CLIENT_NAMES.items()}
    return by_name.get(text)


def _cell(row: list, index: int) -> str:
    return str(row[index]).strip() if index < len(row) and row[index] is not None else ""


def parse(values: list[list], today: date) -> dict:
    """Turn the tab's rows (header first) into per-client groups. Raises SourceError on a changed layout."""
    if not values or not values[0]:
        raise SourceError("clarifications_layout")
    positions = {str(name).strip().lower(): i for i, name in enumerate(values[0])}
    index = {key: positions.get(header.lower()) for key, header in COLUMNS.items()}
    if any(index[key] is None for key in REQUIRED):
        raise SourceError("clarifications_layout")
    items, problems = [], []
    for number, row in enumerate(values[1:LAST_ROW], start=2):
        item = {key: (_cell(row, i) if i is not None else "") for key, i in index.items()}
        if not any(item.values()):
            continue
        item["row"] = number
        cid = _client_id(item["client"])
        group = GROUP_ALIASES.get(item["group"].lower())
        status = STATUSES.get(item["status"].lower() or "open")
        reasons = []
        if not cid:
            reasons.append("unknown client")
        if not group:
            reasons.append("unknown group")
        if not status:
            reasons.append("unknown status")
        if not item["question"]:
            reasons.append("no question")
        if reasons:
            problems.append({"row": number, "reason": ", ".join(reasons), "question": item["question"][:120]})
            continue
        opened = parse_day(item["opened"])
        item.update(client_id=cid, client_name=CLIENT_NAMES[cid], group=group, status=status, auto=False,
                    tracking=[t for t in item["tracking"].replace(",", " ").split() if t],
                    urgent=item["urgency"].strip().lower() in ("today", "urgent", "urgent today"),
                    days_open=(today - opened).days if opened and opened <= today else None,
                    opened_ok=bool(opened) or not item["opened"])
        items.append(item)
    return aggregate(items, problems)


AUTO_FLAGS = {"missing_boxes": ("needs_answer", "Sheet shows fewer boxes received than expected.", "Count"),
              "receipt_not_recorded": ("needs_answer", "Sheet says it arrived, but no box count is recorded.", "Count"),
              "past_expected": ("not_arrived", "Past the expected date and nothing received yet.", "Receive + count")}


def _business_days_before(day: date, count: int) -> date:
    """Weekdays only. A warehouse holiday calendar is still an open integration."""
    while count:
        day -= timedelta(days=1)
        if day.weekday() < 5:
            count -= 1
    return day


def _receipt_followup(shipment: dict, today: date) -> tuple[str, str, str, bool] | None:
    """The selected cadence: two weekdays before ETA, on ETA, then daily if unresolved."""
    if not shipment.get("tracking"):
        return ("needs_answer", "Tracking number is missing for this incoming shipment.",
                "Confirm a tracking number for each box; confirm expected delivery date", False)
    dates = [parse_day(line.get("expected_date", "")) for line in shipment.get("lines", [])]
    dates = [day for day in dates if day]
    if not dates:
        return ("needs_answer", "Expected arrival date is missing or unreadable for this tracked shipment.",
                "Confirm expected delivery date; identify each box by tracking number", False)
    expected = min(dates)
    first = _business_days_before(expected, 2)
    if today < first:
        return None
    urgent = today == first or today >= expected
    if today < expected:
        question = f"Please confirm the plan to receive this tracked shipment by {expected.isoformat()}."
    else:
        question = f"Please confirm whether this tracked shipment was physically received (expected {expected.isoformat()})."
    need = "Box count; label and condition photos; counted usable units; counted damaged units; damaged-item photos if any"
    return ("needs_answer", question, need, urgent)


def auto_items(incoming_sources: list[dict], today: date) -> list[dict]:
    """Questions raised by the existing Incoming Stocks flags. They change no numbers; marked as automatic."""
    items = []
    for source in incoming_sources:
        cid = source.get("id")
        if cid not in CLIENT_NAMES or "error_code" in source or not source.get("available"):
            continue
        for shipment in source.get("shipments", []):
            flags = [(group, why, need, True) for flag, (group, why, need) in AUTO_FLAGS.items()
                     if flag in shipment.get("flags", [])]
            followup = _receipt_followup(shipment, today)
            if followup:
                flags.append(followup)
            if not flags:
                continue
            group = "needs_answer" if any(it[0] == "needs_answer" for it in flags) else "not_arrived"
            why = " ".join(dict.fromkeys(it[1] for it in flags))
            need = "; ".join(dict.fromkeys(part.strip() for it in flags for part in it[2].split(";") if part.strip()))
            products = sorted({line["product"] for line in shipment["lines"] if line.get("product")})
            items.append({"client": CLIENT_NAMES[cid], "client_id": cid, "client_name": CLIENT_NAMES[cid],
                          "group": group, "shipment": shipment["po"], "question": why, "need": need,
                          "tracking": [shipment["tracking"]] if shipment.get("tracking") else [],
                          "carrier": "", "carrier_date": "", "opened": "", "urgency": "", "status": "open",
                          "answer": "", "answered_by": "", "answered_date": "", "row": None, "auto": True,
                          "products": products, "urgent": any(it[3] for it in flags), "days_open": None,
                          "opened_ok": True})
    return items


def aggregate(items: list[dict], problems: list[dict]) -> dict:
    clients: dict[str, dict] = {}
    done = []
    for item in items:
        if item["status"] == "closed":
            done.append(item)
            continue
        client = clients.setdefault(item["client_id"], {"id": item["client_id"], "name": item["client_name"],
                                                        **{g: [] for g in GROUPS}})
        client[item["group"]].append(item)
    for client in clients.values():
        for group in GROUPS:
            # Urgent first, then oldest first, so the floor works top-down.
            client[group].sort(key=lambda it: (not it["urgent"], -(it["days_open"] or 0), it["row"] or 10**6))
        open_items = [it for g in ("needs_answer", "not_arrived") for it in client[g] if it["status"] == "open"]
        client.update(open=len(open_items), urgent=sum(it["urgent"] for it in open_items),
                      answered=sum(it["status"] == "answered" for g in GROUPS for it in client[g]),
                      oldest_days=max((it["days_open"] or 0 for it in open_items), default=0))
    ordered = sorted(clients.values(), key=lambda c: CLIENT_ORDER.index(c["id"]) if c["id"] in CLIENT_ORDER else 99)
    return {"clients": ordered, "done": done, "problems": problems, "items": items,
            "summary": {"open": sum(c["open"] for c in ordered), "urgent": sum(c["urgent"] for c in ordered),
                        "answered": sum(c["answered"] for c in ordered), "closed": len(done),
                        "oldest_days": max((c["oldest_days"] for c in ordered), default=0)}}


def _followup_key(item: dict, tracking: str) -> tuple[str, str, str]:
    """Match one client, PO and tracking; blank tracking is an explicit unknown key."""
    return (item["client_id"], item["shipment"].strip().casefold(), tracking.strip().casefold())


def with_auto(result: dict, incoming_sources: list[dict], today: date) -> dict:
    """The Sheet's questions plus automatic ones, skipping an automatic item the Sheet already covers."""
    # An answer is not a verified receipt. Only an open, matching manual question
    # stands in for an automatic one; answered/closed rows cannot silently stop checks.
    covered = {_followup_key(it, tracking)
               for it in result["items"] if it["status"] == "open" and it["shipment"]
               for tracking in (it["tracking"] or [""])}
    automatic = auto_items(incoming_sources, today)
    by_po: dict[tuple[str, str], list[dict]] = {}
    for item in automatic:
        key = _followup_key(item, "")[:2]
        by_po.setdefault(key, []).append(item)
    # A blank manual tracking cell can represent one tracked box under its PO, but it cannot
    # identify which box to cover when that PO has several. Keep all those automatic items.
    for item in result["items"]:
        if item["status"] != "open" or not item["shipment"] or item["tracking"]:
            continue
        matches = by_po.get(_followup_key(item, "")[:2], [])
        if len(matches) == 1:
            covered.add(_followup_key(matches[0], matches[0]["tracking"][0] if matches[0]["tracking"] else ""))
        elif len(matches) > 1 and "tracking needed" not in item["need"].casefold():
            item["need"] = (item["need"].rstrip("; ") + "; " if item["need"] else "") + "Tracking needed to identify each box"
    extra = [it for it in automatic
             if _followup_key(it, it["tracking"][0] if it["tracking"] else "") not in covered]
    return aggregate(result["items"] + extra, result["problems"])


def slack_text(result: dict, checked: str) -> str:
    """Open questions grouped by client, for staff to copy into Slack. Nothing is sent from the app."""
    lines = [f"Warehouse questions still open ({checked}):"]
    for client in result["clients"]:
        items = [it for g in ("needs_answer", "not_arrived") for it in client[g] if it["status"] == "open"]
        if not items:
            continue
        lines.append(f"\n*{client['name']}*")
        for n, it in enumerate(items, start=1):
            parts = [f"{n}. {'URGENT: ' if it['urgent'] else ''}{it['question']}"]
            if it["need"]:
                parts.append(f"Need: {it['need']}")
            if it["tracking"]:
                parts.append("Tracking: " + ", ".join(it["tracking"]))
            if it["days_open"]:
                parts.append(f"open {it['days_open']} day{'s' if it['days_open'] != 1 else ''}")
            lines.append(" · ".join(parts))
    if len(lines) == 1:
        lines.append("Nothing open. Thank you!")
    return "\n".join(lines)


def read(today: date, fresh: bool = False) -> dict:
    """Read the private clarifications Sheet. Any failure returns an error code, never sample items."""
    sheet_id = os.getenv("CLARIFICATIONS_SHEET_ID", "")
    if not SHEET_ID.fullmatch(sheet_id):
        return {"error_code": "not_configured", "error": ERRORS["not_configured"]}
    with _lock:
        cached = _cache.get((sheet_id, today))
        if cached and not fresh and time.monotonic() - cached[0] < CACHE_SECONDS:
            return cached[1]
    try:
        _, credentials = source_config()
        reader = SheetReader(sheet_id, credentials)
        header = (reader.batch([f"{TAB}!1:1"], optional=True)[0] or [[]])[0]
        if not header:
            raise SourceError("no_tab")
        last = column_letter(max(len(header) - 1, 0))
        values = reader.batch([f"{TAB}!A1:{last}{LAST_ROW}"])[0]
        result = parse(values, today)
    except SourceError as error:
        log.warning("clarifications source failed code=%s status=%s", error.code, error.status)
        return {"error_code": error.code, "error": ERRORS.get(error.code, ERRORS["read_failed"])}
    except (KeyError, ValueError) as error:
        log.warning("clarifications config failed type=%s", type(error).__name__)
        return {"error_code": "not_configured", "error": ERRORS["not_configured"]}
    except Exception as error:  # never leak details; the page shows the category only
        log.warning("clarifications source failed type=%s", type(error).__name__)
        return {"error_code": "read_failed", "error": ERRORS["read_failed"]}
    with _lock:
        _cache.clear()
        _cache[(sheet_id, today)] = (time.monotonic(), result)
    return result
