"""Issue #85 A0: the inbound check queue, proposed from the current Incoming Stocks read.

Pure functions, no I/O, nothing stored. The queue only surfaces items for a person to review on the
cadence Gly selected (two business days before ETA, on ETA, then daily). It sends nothing, requests
nothing, records no acknowledgement and closes nothing. Rows without a tracking number are never
merged, a missing PO is never made up, and a Sheet note that says "received" is shown as an
unverified claim, never as receipt evidence.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import inbound_policy
import receipt_evidence
from incoming import _says_received
from ledger_sources import parse_day

UPCOMING, REVIEW_DUE, PAST_ETA = "UPCOMING", "REVIEW_DUE", "PAST_ETA"
BLOCKED, COLLISION_REVIEW, SOURCE_GAP, READ_OLD = "BLOCKED", "COLLISION_REVIEW", "SOURCE_GAP", "READ_OLD"
NOT_RECORDED = "not recorded in this version"
UNCHECKED_DATES = "Holiday calendar not set: weekday-only date, provisional"


def _workday(day: date, calendar: dict) -> bool:
    return day.weekday() < 5 and not (calendar["state"] == inbound_policy.SET and day in calendar["dates"])


def business_days_before(day: date, count: int, calendar: dict) -> date:
    while count:
        day -= timedelta(days=1)
        if _workday(day, calendar):
            count -= 1
    return day


def business_days_between(start: date, end: date, calendar: dict) -> int:
    """Workdays in (start, end]."""
    count, day = 0, start
    while day < end:
        day += timedelta(days=1)
        count += _workday(day, calendar)
    return count


def schedule(eta: date | None, today: date, policy: dict) -> dict:
    """When an item surfaces for review and its state. Never computes a date it cannot stand behind."""
    calendar, escalation = policy["holidays"], policy["escalation"]
    if eta is None:
        return {"state": BLOCKED, "reasons": ["Expected date (ETA) is missing or unreadable."]}
    if calendar["state"] == inbound_policy.ERROR:
        return {"state": BLOCKED, "reasons": [calendar["error"]]}
    if calendar["state"] == inbound_policy.SET and max(eta, today) > calendar["through"]:
        return {"state": BLOCKED, "reasons": ["CALENDAR_MISSING: the holiday calendar does not cover these dates."]}
    first = business_days_before(eta, 2, calendar)
    state = UPCOMING if today < first else REVIEW_DUE if today <= eta else PAST_ETA
    result = {"state": state, "reasons": [], "first_review_on": first.isoformat(),
              "review_on": (first if today < first else today).isoformat(),
              "dates_note": None if calendar["state"] == inbound_policy.SET else UNCHECKED_DATES}
    if escalation["state"] != inbound_policy.SET:
        result["escalation"] = "BLOCKED: escalation policy not set" if escalation["state"] == inbound_policy.UNSET \
            else "BLOCKED: " + escalation["error"]
    elif today < eta:
        result["escalation"] = 0
    else:
        late = business_days_between(eta, today, calendar)
        result["escalation"] = sum(late >= threshold for threshold in escalation["days"])
    return result


def _claims(lines: list[dict]) -> list[str]:
    if any(_says_received(line.get("status", "").lower()) or line.get("received_date") for line in lines):
        return ["The Sheet says this was received. That is not verified receipt evidence; the item stays open."]
    return []


def _eta(line: dict, today: date) -> date | None:
    """A readable expected date within two years of today; anything else is unreadable, never used."""
    day = parse_day(line.get("expected_date", ""))
    return day if day and abs((day - today).days) <= 730 else None


def _item(cid: str, name: str, key: str, po: str, tracking: str, lines: list[dict], provisional: bool,
          today: date, policy: dict, blocked: str | None = None, collision: str | None = None) -> dict:
    etas = [_eta(line, today) for line in lines]
    days = [day for day in etas if day]
    unreadable = [str(line.get("_row")) for line, day in zip(lines, etas) if day is None]
    item = {"client_id": cid, "client_name": name, "key": key, "provisional": provisional, "po": po,
            "tracking": tracking, "rows": [line.get("_row") for line in lines],
            "products": sorted({line.get("product", "") for line in lines if line.get("product")}),
            "eta": min(days).isoformat() if days else None,
            "owner": inbound_policy.owner_for(policy["owner"], cid),
            "confirmation_request": NOT_RECORDED, "acknowledgement": NOT_RECORDED,
            "receipt_evidence": receipt_evidence.summarize(lines),  # #85 B0: Sheet facts only, never closes
            "sheet_claims": _claims(lines)}
    item.update(schedule(min(days) if days else None, today, policy))
    if days and unreadable:
        item["reasons"] = item["reasons"] + ["No readable expected date on Sheet row " + ", ".join(unreadable) + "."]
    if len(set(days)) > 1:
        item["reasons"] = item["reasons"] + ["Rows have different expected dates; the earliest is used."]
    item["past_eta"] = bool(days) and min(days) < today
    if blocked:
        item.update(state=BLOCKED, reasons=[blocked] + item["reasons"])
    elif collision:
        item.update(state=COLLISION_REVIEW, reasons=[collision] + item["reasons"])
    return item


def items_for(cid: str, name: str, shipments: list[dict], today: date, policy: dict) -> list[dict]:
    out = []
    for shipment in shipments:
        lines = shipment.get("lines", [])
        po = "" if all(not line.get("po") for line in lines) else shipment.get("po", "")
        tracking = shipment.get("tracking", "")
        if not po:
            # No PO: one BLOCKED item per Sheet row; no PO is made up.
            for line in lines:
                out.append(_item(cid, name, f"{cid}|row:{line.get('_row')}", "", tracking, [line], True, today, policy,
                                 blocked="PO missing on the Sheet row."))
        elif not tracking:
            # No tracking: each row is its own provisional item, so boxes are never collapsed into one.
            for line in lines:
                out.append(_item(cid, name, f"{cid}|{po}|row:{line.get('_row')}", po, "", [line], True, today, policy))
        else:
            seen = {}
            for line in lines:
                seen.setdefault((line.get("product", "").casefold(), line.get("sku", "").casefold()), []).append(line)
            duplicates = [rows for rows in seen.values() if len(rows) > 1]
            if duplicates:
                # Same PO, tracking and product on several rows: shown separately for review, never merged.
                note = "Same PO, tracking number and product on more than one Sheet row; check for a duplicate."
                for line in lines:
                    out.append(_item(cid, name, f"{cid}|{po}|{tracking}|row:{line.get('_row')}", po, tracking, [line],
                                     True, today, policy, collision=note))
            else:
                out.append(_item(cid, name, f"{cid}|{po}|{tracking}", po, tracking, lines, False, today, policy))
    return out


def source_status(source: dict, now: datetime, policy: dict) -> dict:
    """What is known about one client's read. The Sheet's own change time is never known here."""
    status = {"client_id": source.get("id"), "source_changed_at": "UNKNOWN", "source_read_at": source.get("read_at")}
    if "error_code" in source:
        return {**status, "state": SOURCE_GAP, "reason": source.get("error") or "The source could not be read."}
    if not source.get("available"):
        return {**status, "state": SOURCE_GAP, "reason": "This client's workbook has no Incoming Stocks tab."}
    if source.get("truncated"):
        return {**status, "state": SOURCE_GAP, "reason": "The tab has more rows than were read; the list is incomplete."}
    age = None
    if source.get("read_at"):
        age = int((now - datetime.fromisoformat(source["read_at"])).total_seconds() // 60)
    status["read_age_minutes"] = age
    limit = policy["max_age"]
    if limit["state"] == inbound_policy.SET and (age is None or age > limit["minutes"]):
        return {**status, "state": READ_OLD, "reason": f"Last read is older than {limit['minutes']} minutes."}
    return {**status, "state": "READ", "reason": None}


def build_queue(sources: list[dict], names: dict, today: date, policy: dict,
                now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    items, statuses = [], []
    for source in sources:
        cid = source.get("id")
        status = source_status(source, now, policy)
        # Rows the Sheet marks as included in the latest count are not listed; the count says so.
        status["counted_rows_not_listed"] = sum(len(group.get("lines", [])) for group in source.get("history", []))
        statuses.append(status)
        if "error_code" not in source and source.get("available"):
            items += items_for(cid, names.get(cid, cid), source.get("shipments", []), today, policy)
    order = {UPCOMING: 4, REVIEW_DUE: 2, PAST_ETA: 1, BLOCKED: 0, COLLISION_REVIEW: 3}
    # A blocked or possible-duplicate item that is already late sorts with the late items.
    items.sort(key=lambda it: (min(order.get(it["state"], 5), 1 if it.get("past_eta") else 5),
                               it.get("eta") or "", it["client_id"], it["key"]))
    return {"items": items, "sources": statuses,
            "policies": {name: {"state": value["state"], "error": value.get("error")} for name, value in policy.items()}}
