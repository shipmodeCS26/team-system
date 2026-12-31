"""Read-only ShipSidekick daily usage (Issue #100): replaces a pasted Daily Sales tab.

Off by default. INVENTORY_SALES_SOURCE_JSON ({"client-id": "ssk"}) switches a client from its
Sheet's Daily Sales to ShipSidekick shipments; every other client keeps the Sheet.

Only GET /shipments is sent (through ssk_source._get, which refuses anything else). Each shipment
is reduced right away to the Daily Sales columns eod.build_eod needs; names and addresses are never
copied into a row, so they cannot be cached, logged or returned.

Coverage is proven, never assumed. The store is read one date window at a time
(dateRange[from]=W, dateRange[to]=W+1). Whether ShipSidekick reads those dates in UTC or in the
store's own time zone, and whether `to` is inclusive, windows W=E and W=E+1 together contain the
whole Eastern day E, so an ET day counts as covered only when both of its windows were read in
full. A window that is cut off, refused or returns rows far outside its dates fails the whole
read: the ledger then withholds the number instead of undercounting usage.

So does a shipment whose ID, order, tracking or void is not in its expected form (#132): voids, repeats and
overlapping windows could not be told apart. An item that can't be read holds its day instead (#123).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import item_lines
import ssk_source
from source_values import BAD, ambiguous, field, first, identity, number, obj, stamp, text
from ssk_shipments import ORDER_LONGEST, TRACKING_LONGEST, void_state
from ssk_source import SourceError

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
    "window_truncated": "One day had more shipments than a single read returns, so daily usage was not read "
                        "(it would be incomplete).",
    "shipment_unreadable": "ShipSidekick sent a shipment whose ID, order, tracking or void could not be read, or was sent two "
                           "different ways, so daily usage was not read (it could be wrong).",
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


CONTENTS_UNREADABLE = item_lines.UNREADABLE + "contents are not in the expected form"
QUANTITY_UNREADABLE = item_lines.UNREADABLE + "quantity is not a whole number"
CONTENTS_DIFFER = item_lines.UNREADABLE + "two different contents were sent for one shipment"


def _line_text(line) -> str:
    variant = field(obj(line), "productVariant") if line is not None else BAD
    product = obj(field(obj(variant), "product"))
    if obj(variant) is BAD or product is BAD:
        return CONTENTS_UNREADABLE
    qty, name = line.get("quantity"), field(product, "name")
    if name is None or name == "":  # not {} or 0: a malformed name is never replaced by the title (#132)
        name = field(variant, "title")
    if name is None or name == "":
        name = "Unnamed item"
    if qty is not None and type(qty) is not int:
        return QUANTITY_UNREADABLE
    return item_lines.line(qty or 0, name, field(variant, "sku"))  # 0 makes it an unknown item: reviewed, never guessed


def items_text(shipment: dict) -> str:
    """'{qty}x {name} ({sku})' per package line, joined with '; ' (the Daily Sales Items format)."""
    packages = shipment.get("packages")
    if packages is None:
        return ""
    if not isinstance(packages, list):
        return CONTENTS_UNREADABLE
    parts = []
    for package in packages:
        lines = field(obj(package), "lineItems") if package is not None else BAD
        if lines is None or lines == []:
            parts.append("0x Package with no items listed")  # never hidden behind another package's items (#123)
        elif not isinstance(lines, list):
            parts.append(CONTENTS_UNREADABLE)
        else:
            parts.extend(_line_text(line) for line in lines)
    return "; ".join(parts)


def created_at(shipment: dict):
    when = stamp(shipment.get("createdAt"))
    return None if when is BAD else when


def to_sales_row(shipment, organization: str) -> dict | None:
    """One Daily Sales row, with only the columns eod.build_eod reads. None if it has no created time.
    Raises SourceError when voids or repeats could not be told from it (#132)."""
    if not isinstance(shipment, dict):
        return None
    created = created_at(shipment)
    if created is None:
        return None
    tracker = obj(shipment.get("tracker"))
    order = number(field(obj(shipment.get("order")), "name"), ORDER_LONGEST)
    code = first(number(shipment.get("trackingCode"), TRACKING_LONGEST), number(field(tracker, "trackingCode"), TRACKING_LONGEST))
    state, void = text(field(tracker, "status")), void_state(shipment.get("voidStatus"))
    if any(value is BAD for value in (order, code, state, void)):  # an unreadable tracker makes `state` BAD
        raise SourceError("shipment_unreadable")
    return {
        "Tracking Code": code or "",
        "Created Date": created.astimezone(ET).date().isoformat(),
        "Organization": organization,
        "Order Name": order or "",
        "Tracking Status": (state or "")[:40],
        "Voided": "yes" if void else "",
        "Mission Num": "",
        "Items": items_text(shipment),
        # The origin field is not read (no verified field name); every row reports one origin.
        "Origin Address": "",
    }


def _add(found: dict, sid, row: dict, fixed: tuple) -> None:
    """Add one copy of a shipment. A later copy is not proof that an earlier one was corrected (#132): contents that
    differ hold the day, and a difference in a `fixed` column refuses the read."""
    earlier = found.get(sid, row)
    if any(earlier[column] != row[column] for column in fixed):
        raise SourceError("shipment_unreadable")
    if sorted(earlier["Items"].split("; ")) != sorted(row["Items"].split("; ")):
        row = {**row, "Items": CONTENTS_DIFFER}  # a new row: the window it came from may be cached
    found[sid] = row


def read_window(key: str, day: date, organization: str) -> dict:
    """All shipments ShipSidekick returns for window `day`, as {shipment id exactly as sent: row}. GET only."""
    try:
        raw, truncated = ssk_source.get_all(key, "/shipments", {
            "dateRange[from]": day.isoformat(), "dateRange[to]": (day + timedelta(days=1)).isoformat()})
    except SourceError as error:
        if error.status == 400:
            raise SourceError("window_refused", 400)
        raise
    if truncated:
        raise SourceError("window_truncated")
    rows = {}
    low = datetime.combine(day - timedelta(days=1), datetime.min.time(), timezone.utc)
    high = datetime.combine(day + timedelta(days=3), datetime.min.time(), timezone.utc)
    for shipment in raw:
        created = created_at(shipment) if isinstance(shipment, dict) else None
        if created is not None and not (low <= created < high):
            raise SourceError("window_ignored")  # the date window was not applied: refuse, never guess
        row = to_sales_row(shipment, organization)
        if row is None:
            raise SourceError("read_failed")     # a shipment without a created time can't be placed on a day
        if identity(shipment.get("id")) in (None, BAD):
            raise SourceError("shipment_unreadable")      # it could be a repeat from an overlapping window (#132)
        _add(rows, shipment["id"], row, ("Created Date", "Order Name", "Tracking Code", "Voided"))
    return rows


def _window(client_id, key, day, organization, today_utc):
    """(when it was read, its rows)"""
    ttl = RECENT_SECONDS if (today_utc - day).days <= RECENT_DAYS else OLD_SECONDS
    with _lock:
        cached = _windows.get((client_id, day))
        if cached and time.monotonic() - cached[0] < ttl:
            return cached
    read = (time.monotonic(), read_window(key, day, organization))
    with _lock:
        _windows[(client_id, day)] = read
    return read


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
    windows, found = [], {}
    day = start
    last_window = max(yesterday + timedelta(days=1), today_utc)
    while day <= last_window:
        windows.append(_window(client_id, key, day, organization, today_utc))
        day += timedelta(days=1)
    # Oldest read first: a label voided between two reads takes the newer one, whichever day's window that is.
    for _, rows in sorted(windows, key=lambda window: window[0]):
        for sid, row in rows.items():
            _add(found, sid, row, ("Created Date",))
    if ambiguous(found):
        raise SourceError("shipment_unreadable")  # 7 and "7" in one read: one shipment or two (#132)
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
    Read-only comparison; it changes nothing. A day the Sheet lacks is listed, never treated as zero.
    A day held on either side (#123) is listed as held and not compared."""
    covered_set = set(covered)
    sheet_days = set(sheet_reports)
    held = {d for d in covered_set for side in (sheet_reports, ssk_reports) if d in side and side[d].held}
    both = sorted(d for d in covered_set if d in sheet_days and d not in held)
    differences = []
    for day in both:
        for sku in skus:
            a = sheet_reports[day].usage.get(sku, 0)
            b = ssk_reports[day].usage.get(sku, 0) if day in ssk_reports else 0
            if a != b:
                differences.append({"date": day.isoformat(), "sku": sku, "sheet": a, "shipsidekick": b,
                                    "difference": b - a})
    return {"days_compared": [d.isoformat() for d in both],
            "days_held": [d.isoformat() for d in sorted(held)],
            "days_missing_from_sheet": [d.isoformat() for d in sorted(covered_set - sheet_days)],
            "differences": differences, "writes": "disabled"}
