"""Read-only ShipSidekick daily usage (Issue #100): replaces a pasted Daily Sales tab.

Off by default. INVENTORY_SALES_SOURCE_JSON ({"client-id": "ssk"}) switches a client from its
Sheet's Daily Sales to ShipSidekick shipments; every other client keeps the Sheet.

Only GET /shipments is sent (through ssk_source._get, which refuses anything else). Each shipment
is reduced right away to the Daily Sales columns eod.build_eod needs; names and addresses are never
copied into a row, so they cannot be cached, logged or returned.

Coverage is proven, never assumed. The store is read one date window at a time
(`from`=W 00:00 UTC, `to`=W+1 00:00 UTC, the documented GET /shipments filters; not yet confirmed
against a live store). Windows W=E and W=E+1 together contain the whole Eastern day E, so an ET day counts as covered only when both of its windows were read in
full. A window that is cut off, short of ShipSidekick's own total, refused, or returns any row outside its dates fails the whole
read: the ledger then withholds the number instead of undercounting usage.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import ssk_source
from ssk_shipments import LIVE_VOIDS
from ssk_source import SourceError
from tracking import parse_date

log = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")
DEFAULT_DAYS = 30           # usage shown when no count or estimate asks for an earlier start
MAX_DAYS_DEFAULT = 90       # never read further back than this (SSK_SALES_MAX_DAYS)
RECENT_SECONDS = 600        # windows of the last few days: voids and late labels still change them
OLD_SECONDS = 6 * 3600
RECENT_DAYS = 3

ERRORS = {
    "loading": "Daily usage is still loading from ShipSidekick; numbers appear when the read finishes.",
    "window_refused": "ShipSidekick did not accept a date window for shipments, so daily usage was not read.",
    "window_ignored": "ShipSidekick returned shipments outside the requested dates, so daily usage was not read "
                      "(it could be incomplete).",
    "window_truncated": "ShipSidekick returned fewer shipments for a day than it says exist, so daily usage was "
                        "not read (it would be incomplete).",
    "missing_id": "ShipSidekick sent a shipment without an ID, so repeats can't be told apart and daily usage "
                  "was not read.",
    "too_old": "The count or estimate date is older than the ShipSidekick usage read allows, so usage since "
               "then can't be proven.",
}
SOURCES = ("sheet", "ssk")

_lock = threading.Lock()
_windows = {}        # (client_id, window day) -> (monotonic time, {shipment id: row})
_snapshots = {}      # (client_id, start) -> (monotonic time, result or SourceError)
_refreshing = set()


def sales_source(client_id: str) -> str:
    """'sheet' unless INVENTORY_SALES_SOURCE_JSON switches this client to 'ssk'. Unreadable -> 'sheet'."""
    raw = os.getenv("INVENTORY_SALES_SOURCE_JSON", "").strip()
    if not raw:
        return "sheet"
    try:
        value = json.loads(raw).get(client_id, "sheet")
    except (ValueError, AttributeError):
        log.warning("INVENTORY_SALES_SOURCE_JSON is not a JSON object; every client uses its Sheet")
        return "sheet"
    return value if value in SOURCES else "sheet"


def max_days() -> int:
    try:
        return max(1, min(365, int(os.getenv("SSK_SALES_MAX_DAYS", MAX_DAYS_DEFAULT))))
    except ValueError:
        return MAX_DAYS_DEFAULT


def _dict(value):
    return value if isinstance(value, dict) else {}


def items_text(shipment: dict) -> str:
    """'{qty}x {name} ({sku})' per package line, joined with '; ' (the Daily Sales Items format)."""
    parts = []
    for package in shipment.get("packages") or []:
        for line in _dict(package).get("lineItems") or []:
            line = _dict(line)
            variant = _dict(line.get("productVariant"))
            qty = line.get("quantity")
            sku = str(variant.get("sku") or "").strip()[:60]
            name = str(_dict(variant.get("product")).get("name") or variant.get("title") or "").strip()[:120]
            name = name.replace(";", ",") or "Unnamed item"
            if not isinstance(qty, int) or isinstance(qty, bool):
                parts.append(f"0x {name} ({sku})")  # 0 makes it an unknown item: reviewed, never guessed
                continue
            parts.append(f"{qty}x {name} ({sku})" if sku else f"{qty}x {name}")
    return "; ".join(parts)


def created_at(shipment: dict):
    try:
        return parse_date(shipment.get("createdAt"))
    except (TypeError, ValueError):
        return None


def to_sales_row(shipment, organization: str) -> dict | None:
    """One Daily Sales row, with only the columns eod.build_eod reads. None if it has no created time."""
    if not isinstance(shipment, dict):
        return None
    stamp = created_at(shipment)
    if stamp is None:
        return None
    tracker = _dict(shipment.get("tracker"))
    return {
        "Tracking Code": str(shipment.get("trackingCode") or tracker.get("trackingCode") or "")[:120],
        "Created Date": stamp.astimezone(ET).date().isoformat(),
        "Organization": organization,
        "Order Name": str(_dict(shipment.get("order")).get("name") or "")[:100],
        "Tracking Status": str(tracker.get("status") or "")[:40],
        "Voided": "" if str(shipment.get("voidStatus") or "").strip().lower() in LIVE_VOIDS else "yes",
        "Mission Num": "",
        "Items": items_text(shipment),
        # The origin field is not read (no verified field name); every row reports one origin.
        "Origin Address": "",
    }


def read_window(key: str, day: date, organization: str) -> dict:
    """All shipments ShipSidekick returns for window `day`, as {shipment id: row}. GET only."""
    try:
        raw, truncated = ssk_source.get_all(key, "/shipments", {
            "from": f"{day.isoformat()}T00:00:00Z", "to": f"{(day + timedelta(days=1)).isoformat()}T00:00:00Z"})
    except SourceError as error:
        if error.status == 400:
            raise SourceError("window_refused", 400)
        raise
    if truncated:
        raise SourceError("window_truncated")
    rows = {}
    # Exactly the requested window, both ends included as documented. Even one nearby row outside it means the
    # filter works differently than assumed (#107), and then a missing row would prove nothing.
    low = datetime.combine(day, datetime.min.time(), timezone.utc)
    high = low + timedelta(days=1)
    for shipment in raw:
        stamp = created_at(shipment) if isinstance(shipment, dict) else None
        if stamp is not None and not (low <= stamp <= high):
            raise SourceError("window_ignored")  # the date window was not applied: refuse, never guess
        row = to_sales_row(shipment, organization)
        if row is None:
            raise SourceError("read_failed")     # a shipment without a created time can't be placed on a day
        if not shipment.get("id"):
            raise SourceError("missing_id")      # windows overlap: without an ID it would be counted twice
        rows[str(shipment["id"])] = row
    return rows


def _window(client_id, key, day, organization, today_utc):
    ttl = RECENT_SECONDS if (today_utc - day).days <= RECENT_DAYS else OLD_SECONDS
    with _lock:
        cached = _windows.get((client_id, day))
        if cached and time.monotonic() - cached[0] < ttl:
            return cached[1]
    rows = read_window(key, day, organization)
    with _lock:
        _windows[(client_id, day)] = (time.monotonic(), rows)
    return rows


def read_sales(client_id: str, start: date, organization: str, now: datetime | None = None) -> dict:
    """Daily Sales rows for ET days start..yesterday, and the days proven covered. Raises SourceError."""
    key = ssk_source.api_key(client_id)
    if not key:
        raise SourceError("not_configured")
    now = now or datetime.now(timezone.utc)
    yesterday = now.astimezone(ET).date() - timedelta(days=1)
    today_utc = now.date()
    if start > yesterday:
        return {"rows": [], "covered": [], "read_at": now.isoformat()}
    found = {}
    day = start
    last_window = max(yesterday + timedelta(days=1), today_utc)
    while day <= last_window:
        found.update(_window(client_id, key, day, organization, today_utc))
        day += timedelta(days=1)
    covered = [start + timedelta(days=i) for i in range((yesterday - start).days + 1)]
    wanted = {d.isoformat() for d in covered}
    rows = [row for row in found.values() if row["Created Date"] in wanted]
    rows.sort(key=lambda r: (r["Created Date"], r["Order Name"], r["Tracking Code"]))
    return {"rows": rows, "covered": covered, "read_at": now.isoformat()}


def _refresh(client_id, start, organization):
    try:
        result = read_sales(client_id, start, organization)
    except SourceError as error:
        log.warning("ssk sales failed client=%s code=%s status=%s", client_id, error.code, error.status)
        result = error
    except Exception as error:  # noqa: BLE001 - one store's failure must never break the page
        log.warning("ssk sales failed client=%s type=%s", client_id, type(error).__name__)
        result = SourceError("read_failed")
    with _lock:
        _snapshots[(client_id, start)] = (time.monotonic(), result)
        _refreshing.discard((client_id, start))


def _spawn(target, args):
    threading.Thread(target=target, args=args, daemon=True).start()


def snapshot(client_id: str, start: date, organization: str):
    """Latest finished read, never blocking: a result dict, or raises SourceError ('loading' until the
    first read finishes). A read older than RECENT_SECONDS is refreshed in the background."""
    with _lock:
        snap = _snapshots.get((client_id, start))
        stale = snap is None or time.monotonic() - snap[0] >= RECENT_SECONDS
        start_now = stale and (client_id, start) not in _refreshing
        if start_now:
            _refreshing.add((client_id, start))
    if start_now:
        _spawn(_refresh, (client_id, start, organization))
    if snap is None:
        raise SourceError("loading")
    if isinstance(snap[1], SourceError):
        raise snap[1]
    return snap[1]


def message(code: str) -> str:
    return ERRORS.get(code) or ssk_source.ERRORS.get(code) or ssk_source.ERRORS["read_failed"]


def parity(sheet_reports: dict, ssk_reports: dict, covered: list, skus) -> dict:
    """Per-day, per-SKU usage from the Sheet's Daily Sales vs. ShipSidekick, for days both cover.
    Read-only comparison; it changes nothing. A day the Sheet lacks is listed, never treated as zero."""
    covered_set = set(covered)
    sheet_days = set(sheet_reports)
    both = sorted(d for d in covered_set if d in sheet_days)
    differences = []
    for day in both:
        for sku in skus:
            a = sheet_reports[day].usage.get(sku, 0)
            b = ssk_reports[day].usage.get(sku, 0) if day in ssk_reports else 0
            if a != b:
                differences.append({"date": day.isoformat(), "sku": sku, "sheet": a, "shipsidekick": b,
                                    "difference": b - a})
    return {"days_compared": [d.isoformat() for d in both],
            "days_missing_from_sheet": [d.isoformat() for d in sorted(covered_set - sheet_days)],
            "differences": differences, "writes": "disabled"}
