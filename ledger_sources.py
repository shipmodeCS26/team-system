"""Read-only inputs for the calculated inventory view.

Reads, per client workbook:
  - Daily Sales (the ShipSidekick export): only eod.REQUIRED_COLUMNS. Customer
    names and addresses are never requested from Google.
  - Manual Counts, Receipts, Adjustments & Reships: approved rows only.
Private approved baselines can also come from INVENTORY_BASELINES_JSON. Entries there with
"basis": "ESTIMATE" are labelled starting estimates (issue #86 slice E), used only while
INVENTORY_ESTIMATES_ENABLED=true and never for a SKU that has an approved count.
INVENTORY_ZERO_DAYS_JSON names days confirmed to have no activity for a client.
A row that can't be read is named by tab and row and withholds the balance; it is never a zero (issue #111).
Nothing is ever written back to a Sheet.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

import client_rules
import eod
import ledger
import ssk_sales
import ssk_source
from inventory import ERRORS as SHEET_ERRORS, SCOPES, SHEET_ID, SourceError, source_config

log = logging.getLogger(__name__)
CACHE_SECONDS = 120
_cache = {}
ERRORS = {**SHEET_ERRORS,
          "sales_layout": "The Daily Sales tab is missing a required ShipSidekick column, or has one more than once; nothing was calculated.",
          "sales_unreadable": "The Daily Sales rows could not be worked out; nothing was calculated."}
_lock = threading.Lock()
WORKBOOK = "https://sheets.googleapis.com/v4/spreadsheets/{}"
API = WORKBOOK + "/values:batchGet"


def column_letter(index: int) -> str:
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def parse_int(value) -> int | None:
    text = ("" if value is None else str(value)).replace(",", "").strip()
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    try:
        return int(float(text))
    except (ValueError, OverflowError):
        return None


def parse_day(value) -> date | None:
    text = str(value or "").strip()
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def count_timing(count_type: str) -> str:
    text = (count_type or "").upper()
    after = "CLOSING" in text or "AFTER" in text
    before = "OPENING" in text or "BEFORE" in text
    if after == before:  # neither, or both: never guessed
        return f"unclear: {count_type}"
    return ledger.AFTER if after else ledger.BEFORE


def _is_approved(record: dict) -> bool:
    return (record.get("Approval Status", "").strip().upper() == "APPROVED"
            and bool(record.get("Approved By", "").strip()))


def _approval_gap(record: dict) -> str:
    """Why a row that presents itself as approved can't be trusted as such, or "". A draft, pending or
    rejected row is not a claim of approval: it is left out, as before."""
    status, approver = record.get("Approval Status", "").strip().upper(), record.get("Approved By", "").strip()
    where = f"row {record.get('_row', '?')}"
    if status.startswith("APPROVED") and not approver:
        return f"{where}: marked approved, but Approved By is blank."
    if status.startswith("APPROVED") and status != "APPROVED":
        return f"{where}: Approval Status is not exactly APPROVED, so the approval is unclear."
    if not status and approver:
        return f"{where}: Approved By is filled in, but Approval Status is blank."
    return ""


def _records(values: list[list]) -> list[dict]:
    if not values:
        return []
    header = [str(h).strip() for h in values[0]]
    # "_row" keeps each record's physical Sheet row so a problem can name it (issue #73).
    return [{**{header[i]: str(row[i]).strip() for i in range(min(len(header), len(row)))}, "_row": number}
            for number, row in enumerate(values[1:], start=2) if any(str(c).strip() for c in row)]


# Each ledger tab, its range and every column the ledger reads from it (issue #75).
APPROVAL_COLUMNS = ("Approval Status", "Approved By")
LEDGER_TABS = (
    ("Manual Counts", "A1:J", ("Count Date", "SKU", "Count Quantity", "Count Type", *APPROVAL_COLUMNS)),
    ("Receipts", "A1:J", ("Receipt Date", "SKU", "Quantity", *APPROVAL_COLUMNS)),
    ("Adjustments & Reships", "A1:K", ("Effective Date", "SKU", "Quantity Delta", *APPROVAL_COLUMNS)),
)
# Read when present, so their absence is not a layout problem, but a second one is.
USED_WHEN_PRESENT = ("Record ID", "PO / Tracking", "Related Order / Tracking")


def _headings(rows: list, width: int | None = None) -> list[str]:
    """The heading row's cells (the first `width` of them), without the blank ones at the end, which Google
    may leave out."""
    names = [str(name).strip() for name in (rows[0] if rows else [])[:width]]
    while names and not names[-1]:
        names.pop()
    return names


def _repeated(header: list, used) -> str:
    """Names each used heading that appears more than once and where, or "". Spacing and capitals don't make
    two headings different. Which column is right can't be known, so neither is chosen."""
    def plain(name):
        return " ".join(str(name).split()).casefold()
    where: dict[str, list[str]] = {}
    for index, name in enumerate(header):
        where.setdefault(plain(name), []).append(column_letter(index))
    return "; ".join(f"the heading {name!r} more than once (columns {', '.join(where[plain(name)])})"
                     for name in used if len(where.get(plain(name), ())) > 1)


CELL = re.compile(r"([A-Z]*)(\d*)")


def _cells(text: str) -> tuple[str, int, int, float, float]:
    """An A1 range as (tab, first column, first row, last column, last row). An open end is infinite."""
    tab, _, cells = text.rpartition("!")
    if tab.startswith("'") and tab.endswith("'"):
        tab = tab[1:-1].replace("''", "'")
    start, _, end = cells.partition(":")
    (col, row), (last_col, last_row) = CELL.fullmatch(start).groups(), CELL.fullmatch(end or start).groups()

    def number(letters):
        total = 0
        for letter in letters:
            total = total * 26 + ord(letter) - 64
        return total
    return (tab.casefold(), number(col) or 1, int(row or 1), number(last_col) or float("inf"),
            int(last_row) if last_row else float("inf"))


def _answers(asked: str, block: dict, sizes: dict[str, tuple[int, int]]) -> bool:
    """Whether a returned block is all of the range that was asked for. Google may write the end back as it was
    asked, or as the tab's real last row and column (from `sizes`). Any other end is a cut-off answer."""
    tab, col, row, last_col, last_row = _cells(asked)
    got_tab, got_col, got_row, got_last_col, got_last_row = _cells(block["range"])
    rows, columns = sizes[tab]
    real_col, real_row = min(last_col, columns), min(last_row, rows)
    values = block.get("values", [])
    return ((got_tab, got_col, got_row) == (tab, col, row)
            and got_last_col in (last_col, real_col) and got_last_row in (last_row, real_row)
            and block.get("majorDimension", "ROWS") == "ROWS"
            and isinstance(values, list) and len(values) <= real_row - row + 1
            and all(isinstance(line, list) and len(line) <= real_col - col + 1 for line in values))


class SheetReader:
    def __init__(self, sheet_id: str, credentials: dict):
        creds = service_account.Credentials.from_service_account_info(credentials, scopes=SCOPES)
        self.session = AuthorizedSession(creds)
        self.sheet_id = sheet_id

    def _get(self, url: str, params: list[tuple]):
        """One read-only request, answered with JSON or a named failure."""
        try:
            response = self.session.get(url.format(self.sheet_id), timeout=30, params=params)
        except requests.RequestException:
            raise SourceError("unavailable")
        if response.status_code != 200:
            code = {401: "access_denied", 403: "access_denied", 404: "not_found"}.get(
                response.status_code,
                "unavailable" if response.status_code in (429, 500, 502, 503, 504) else "read_failed")
            raise SourceError(code, response.status_code)
        try:
            return response.json()
        except ValueError:
            raise SourceError("read_failed", response.status_code)

    def _tab_sizes(self) -> dict[str, tuple[int, int] | None]:
        """Every tab the workbook lists, with its real rows and columns, or None for a chart or other tab
        without ordinary cells. Read once per reader. A values answer can't show on its own whether a tab ends
        there or the answer was cut off (issue #111). A tab that is listed but not described is a failure of
        the read, never a missing tab."""
        if getattr(self, "_sizes", None) is None:
            body = self._get(WORKBOOK, [("fields", "spreadsheetId,sheets.properties"
                                                   "(title,sheetType,gridProperties(rowCount,columnCount))")])
            sizes: dict[str, tuple[int, int] | None] = {}
            try:
                if body["spreadsheetId"] != self.sheet_id or not body["sheets"]:
                    raise ValueError("another or an empty workbook")
                for tab in (sheet["properties"] for sheet in body["sheets"]):
                    title, kind = tab["title"].casefold(), tab["sheetType"]
                    if not title or title in sizes or kind not in ("GRID", "OBJECT", "DATA_SOURCE"):
                        raise ValueError("unclear tab")
                    sizes[title] = None
                    if kind == "GRID":
                        size = tab["gridProperties"]["rowCount"], tab["gridProperties"]["columnCount"]
                        if not all(type(length) is int and length > 0 for length in size):
                            raise ValueError("unclear size")
                        sizes[title] = size
            except (ValueError, KeyError, TypeError, AttributeError):
                raise SourceError("read_failed")
            self._sizes = sizes
        return self._sizes

    def batch(self, ranges: list[str], optional: bool = False) -> list[list[list]]:
        sizes = self._tab_sizes()
        tabs = {_cells(asked)[0] for asked in ranges}
        if not tabs <= set(sizes):
            if optional:
                # Missing (None, never "empty") only when Google also refuses to read it. If it answers,
                # the list was incomplete.
                try:
                    self._get(API, [("ranges", r) for r in ranges])
                except SourceError as error:
                    if error.status == 400:
                        return [None for _ in ranges]
                    raise
            raise SourceError("read_failed")
        if any(sizes[tab] is None for tab in tabs):
            raise SourceError("read_failed")  # the tab is there, but has no cells to read
        body = self._get(API, [("ranges", r) for r in ranges] + [("valueRenderOption", "FORMATTED_VALUE")])
        try:
            blocks = body["valueRanges"]
            # Every range must be answered in full, in order, from this workbook. Google leaves "values" out
            # only when a range is truly empty.
            complete = (body["spreadsheetId"] == self.sheet_id and len(blocks) == len(ranges)
                        and all(_answers(asked, block, sizes) for asked, block in zip(ranges, blocks)))
        except (ValueError, KeyError, TypeError, AttributeError):
            complete = False
        if not complete:
            raise SourceError("read_failed")
        return [block.get("values", []) for block in blocks]

    def daily_sales(self, numbered: bool = False):
        """Non-blank Daily Sales rows. With `numbered`, also each row's physical Sheet row number."""
        header = (self.batch(["'Daily Sales'!1:1"])[0] or [[]])[0]
        positions = {str(name).strip(): i for i, name in enumerate(header)}
        missing = [c for c in eod.REQUIRED_COLUMNS if c not in positions]
        if missing:
            raise SourceError("sales_layout")
        repeated = _repeated(header, eod.REQUIRED_COLUMNS)
        if repeated:
            error = SourceError("sales_layout")
            error.detail = f"The Daily Sales tab has {repeated}; nothing was calculated."
            raise error
        ranges = [f"'Daily Sales'!{column_letter(positions[c])}2:{column_letter(positions[c])}"
                  for c in eod.REQUIRED_COLUMNS]
        # The headings again, in the same answer as the columns: if they moved in between, the columns are wrong.
        *columns, again = self.batch([*ranges, "'Daily Sales'!1:1"])
        if _headings(again) != _headings([header]):
            error = SourceError("sales_layout")
            error.detail = "The Daily Sales headings changed while it was being read; nothing was calculated."
            raise error
        length = max((len(col) for col in columns), default=0)
        rows, numbers = [], []
        for i in range(length):
            row = {name: (columns[j][i][0] if i < len(columns[j]) and columns[j][i] else "")
                   for j, name in enumerate(eod.REQUIRED_COLUMNS)}
            if any(row.values()):
                rows.append(row)
                numbers.append(i + 2)  # the range starts at Sheet row 2
        return (rows, numbers) if numbered else rows

    def approved_records(self, private_counts: bool = False):
        """Approved rows of the three ledger tabs, plus a problem for each tab or column that is missing
        (issue #75). Each tab is read on its own, so one missing tab never blanks the others. A missing
        Manual Counts tab is fine only when the client's counts come from private baselines."""
        records, problems = [], []
        for tab, cells, columns in LEDGER_TABS:
            # The whole heading row too: a repeat can sit past the columns that are read.
            values, *headings = self.batch([f"'{tab}'!{cells}", f"'{tab}'!1:1"], optional=True)
            if values is None:
                if not (tab == "Manual Counts" and private_counts):
                    problems.append(f"{tab} tab not found; its rows are not counted, so balances can't be verified.")
                records.append([])
                continue
            # Both answers contain the same heading cells, so they must agree before either is used.
            if _headings(values) != _headings(headings[0], _cells(f"{tab}!{cells}")[3]):
                problems.append(f"{tab} tab's headings were read two different ways; "
                                "its rows are not counted, so balances can't be verified.")
                records.append([])
                continue
            header = {str(name).strip() for name in (values[0] if values else [])}
            absent = [name for name in columns if name not in header]
            if absent:
                problems.append(f"{tab} tab is missing column(s): {', '.join(absent)}; "
                                "its rows are not counted, so balances can't be verified.")
                records.append([])
                continue
            repeated = _repeated((headings[0] or [[]])[0], (*columns, *USED_WHEN_PRESENT))
            if repeated:
                problems.append(f"{tab} tab has {repeated}; its rows are not counted, so balances can't be verified.")
                records.append([])
                continue
            rows = _records(values)
            problems += [f"{tab} {gap}" for gap in map(_approval_gap, rows) if gap]
            records.append([r for r in rows if _is_approved(r)])
        return (*records, problems)


def _private_entries(client_id: str) -> dict:
    raw = os.getenv("INVENTORY_BASELINES_JSON")
    if not raw:
        return {}
    return json.loads(raw).get(client_id) or {}


def _private_counts(client_id: str) -> tuple[dict[str, ledger.Baseline], list[str]]:
    result, problems = {}, []
    for sku, item in _private_entries(client_id).items():
        if isinstance(item, dict) and str(item.get("basis", "APPROVED")).strip().upper() != "APPROVED":
            continue  # estimates have their own checks
        item = item if isinstance(item, dict) else {}
        day, qty, approver = parse_day(item.get("date")), whole_number(item.get("quantity")), _text(item.get("approved_by"))
        bad = [name for name, ok in (("date", day), ("quantity", qty is not None and qty >= 0), ("approved_by", approver)) if not ok]
        if bad:
            problems.append(f"The private count for {sku} has no usable {', '.join(bad)}.")
            continue
        result[sku] = ledger.Baseline(sku, qty, day, _text(item.get("timing")), approver, "Private approved baseline")
    return result, problems


def private_baselines(client_id: str) -> dict[str, ledger.Baseline]:
    """Approved counts entered in private Render settings (never in Git). Estimate entries are not counts."""
    return _private_counts(client_id)[0]


def estimates_enabled() -> bool:
    return os.getenv("INVENTORY_ESTIMATES_ENABLED", "false").strip().lower() == "true"


ESTIMATE_FIELDS = ("quantity", "cutoff_day", "timing", "aligned", "aligned_checked_by", "source", "set_by",
                   "included_receipts", "receipts_reviewed_by")


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def private_estimates(client_id: str) -> dict[str, ledger.Estimate]:
    """Estimate entries, each either usable or carrying the reason it was rejected (never dropped)."""
    result = {}
    for sku, item in _private_entries(client_id).items():
        if not isinstance(item, dict):
            continue
        basis = str(item.get("basis", "APPROVED")).strip().upper()
        if basis == "APPROVED":
            continue
        problems = []
        if basis != "ESTIMATE":
            problems.append(f"unknown basis {item.get('basis')!r}")
        missing = [f for f in ESTIMATE_FIELDS if f not in item or (item[f] in (None, "") and f != "included_receipts")]
        if missing:
            problems.append("missing " + ", ".join(missing))
        qty = whole_number(item.get("quantity"))
        if "quantity" not in missing and (qty is None or qty < 0):
            problems.append("quantity is not a whole number of zero or more")
        day = parse_day(item.get("cutoff_day"))
        if "cutoff_day" not in missing and day is None:
            problems.append("cutoff_day can't be read")
        timing = _text(item.get("timing"))
        aligned = _text(item.get("aligned")).lower()
        if "timing" not in missing and timing not in (ledger.AFTER, ledger.BEFORE):
            problems.append(f"timing must be {ledger.BEFORE} or {ledger.AFTER}")
        if "aligned" not in missing and aligned not in ("opening", "closing"):
            problems.append("aligned must be opening or closing (a mid-day snapshot is never used)")
        if (aligned, timing) in (("opening", ledger.AFTER), ("closing", ledger.BEFORE)):
            problems.append("aligned and timing disagree")
        for name in ("aligned_checked_by", "source", "set_by", "receipts_reviewed_by"):
            if name not in missing and not _text(item.get(name)):
                problems.append(f"{name} is empty")
        included = item.get("included_receipts", [])
        if not isinstance(included, list) or not all(isinstance(x, str) and ":" in x.strip(":") for x in included):
            problems.append("included_receipts must be a list (empty allowed) of '<tab>:<Record ID>' entries")
            included = []
        result[sku] = ledger.Estimate(
            sku=sku, quantity=qty, day=day, timing=timing, aligned=aligned,
            aligned_checked_by=_text(item.get("aligned_checked_by")), source=_text(item.get("source")),
            set_by=_text(item.get("set_by")),
            included_receipts=frozenset(x.strip() for x in included),
            receipts_reviewed_by=_text(item.get("receipts_reviewed_by")), problem="; ".join(problems))
    return result


def zero_days(client_id: str) -> tuple[dict[date, str], list[str]]:
    """Days a named person confirmed had no activity. An unnamed or unreadable entry is a problem."""
    raw = os.getenv("INVENTORY_ZERO_DAYS_JSON")
    if not raw:
        return {}, []
    days, problems = {}, []
    try:
        entries = json.loads(raw).get(client_id) or {}
        entries = entries.items()
    except (ValueError, AttributeError):
        return {}, ["The zero-activity day list can't be read; no day in it is used."]
    for text, who in entries:
        day = parse_day(text)
        if day is None or not _text(who):
            problems.append(f"Zero-activity entry {text!r} is unreadable or names no confirmer; not used.")
            continue
        days[day] = _text(who)
    return days, problems


WHOLE_NUMBER = re.compile(r"[-+]?(\d{1,3}(,\d{3})+|\d+)(\.0+)?", re.ASCII)


def whole_number(value) -> int | None:
    """A whole quantity (negative allowed for adjustments), or None. '12.7' is never cut to 12 and
    '1,2' is never read as 12. A real 0 is 0."""
    text = "" if value is None else str(value).strip()
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    return int(text.replace(",", "").split(".")[0]) if WHOLE_NUMBER.fullmatch(text) else None


def _problem(tab, record, day_field, qty_field, skus) -> str:
    """Why an approved row can't be used, or "" when it can (issue #73)."""
    where = f"{tab} row {record.get('_row', '?')}"
    sku = record.get("SKU", "").strip()
    if not parse_day(record.get(day_field)):
        return f"{where}: {day_field} {record.get(day_field, '')!r} is blank or can't be read."
    if whole_number(record.get(qty_field)) is None:
        return f"{where}: {qty_field} {record.get(qty_field, '')!r} is not a whole number."
    if tab != "Adjustments & Reships" and whole_number(record.get(qty_field)) < 0:
        return f"{where}: {qty_field} {record.get(qty_field, '')!r} is below zero; only an adjustment can be."
    if not sku:
        return f"{where}: SKU is blank."
    if skus is not None and sku not in skus:
        return f"{where}: SKU {sku} is not in this client's rules."
    return ""


def _latest_count(counts: list[ledger.Baseline]) -> ledger.Baseline:
    """The newest count. On one day a closing count is later than an opening one; a count whose timing is
    unclear can't be placed, so it is used (and withholds). Counts that disagree are never chosen between."""
    def moment(count):
        return count.day, {ledger.BEFORE: 0, ledger.AFTER: 1}.get(count.timing, 2)
    latest = max(reversed(counts), key=moment)  # of equal moments, the last one listed
    if any(moment(c) == moment(latest) and c.quantity != latest.quantity for c in counts):
        latest.conflict = f"Two approved counts for {latest.day} show different quantities."
    elif latest.source not in ("Manual Counts", "Private approved baseline") and any(
            c.source == latest.source and (moment(c), c.quantity) != (moment(latest), latest.quantity) for c in counts):
        latest.conflict = f"Count {latest.source} appears twice with different values."
    return latest


def build_inputs(client_id: str, counts, receipts, adjustments, skus=None):
    """Approved rows become baselines and movements. An approved row that can't be read is never
    dropped silently: it is returned as a problem that holds the client's balances (issue #73)."""
    private, problems = _private_counts(client_id)
    found = {sku: [count] for sku, count in private.items()}
    for record in counts:
        problem = _problem("Manual Counts", record, "Count Date", "Count Quantity", skus)
        if problem:
            problems.append(problem)
            continue
        sku = record.get("SKU", "").strip()
        found.setdefault(sku, []).append(ledger.Baseline(
            sku, whole_number(record.get("Count Quantity")), parse_day(record.get("Count Date")),
            count_timing(record.get("Count Type", "")), record["Approved By"],
            record.get("Record ID") or "Manual Counts"))
    baselines = {sku: _latest_count(options) for sku, options in found.items()}
    movements = []
    for kind, tab, records, qty_field, day_field, ref_field in (
            ("RECEIPT", "Receipts", receipts, "Quantity", "Receipt Date", "PO / Tracking"),
            ("ADJUSTMENT", "Adjustments & Reships", adjustments, "Quantity Delta", "Effective Date",
             "Related Order / Tracking")):
        for record in records:
            problem = _problem(tab, record, day_field, qty_field, skus)
            if problem:
                problems.append(problem)
                continue
            movements.append(ledger.Movement(record["SKU"].strip(), whole_number(record.get(qty_field)),
                                             parse_day(record.get(day_field)), kind,
                                             record["Approved By"], record.get(ref_field, ""),
                                             record.get("Record ID", "").strip(), tab, record.get("_row")))
    return baselines, movements, problems


VOID_ANSWERS = eod.VOID_VALUES | {"no", "false", "0"}


def check_sales(rows: list[dict], numbers: list[int], rules) -> tuple[list[dict], list[int], set, dict, list[str]]:
    """Which Daily Sales rows can be relied on. Returns the dated rows and their Sheet row numbers (what the
    EOD engine can read), the days that have a row of this client's own, the problems per day, and the
    problems that can't be tied to a day. Only row numbers are named, never what a row contains.

    Quantities and rules stay the EOD engine's. This only asks whether what it says about a row leaves the
    quantity in doubt. Its other notes (another origin, an exact repeat counted once) change no quantity."""
    dated, dated_numbers, covered, undated = [], [], set(), []
    found: dict[tuple, list[int]] = {}
    shipments: dict[str, list[tuple]] = {}
    orders: dict[tuple, dict] = {}
    for number, row in zip(numbers, rows):
        text = {name: str(row.get(name) or "").strip() for name in eod.REQUIRED_COLUMNS}
        if not any(text.values()):
            continue
        try:
            day = eod.parse_created_date(text["Created Date"])
        except ValueError:
            undated.append(number)
            continue
        dated.append(row)
        dated_numbers.append(number)
        store, void = text["Organization"].lower(), text["Voided"].lower()
        if not store:
            found.setdefault((day, "Organization is blank"), []).append(number)
            continue
        if store != rules.organization.lower():
            # Never counted, and no proof of this client's day: the export may be the wrong one.
            found.setdefault((day, "belongs to another store"), []).append(number)
            continue
        covered.add(day)
        if void not in VOID_ANSWERS:
            found.setdefault((day, "Voided is not Yes or No"), []).append(number)
        elif not eod.is_voided(void):
            try:
                items, result = eod.parse_items(text["Items"]), rules.order_usage(text["Items"])
                readable = bool(items) and all(quantity > 0 for quantity, _ in items) and not result.unknown_items
                unsure = bool(result.flags)
            except Exception:
                readable, unsure = False, False
            if not readable:
                found.setdefault((day, "an item or its quantity can't be read or matched"), []).append(number)
            if unsure:
                found.setdefault((day, "the client's rules can't tell what this order used (see the EOD findings)"),
                                 []).append(number)
            # One entry per shipment: a repeated tracking code is compared below instead.
            shipment = text["Tracking Code"] or f"row {number}"
            contents: dict[str, int] = {}
            for quantity, item in eod.parse_items(text["Items"]):
                name = " ".join(item.lower().split())
                contents[name] = contents.get(name, 0) + quantity
            orders.setdefault((day, text["Order Name"]), {}).setdefault(shipment, (number, tuple(sorted(contents.items()))))
        if text["Tracking Code"]:
            shipments.setdefault(text["Tracking Code"], []).append(
                (number, day, (day, eod.is_voided(void), text["Order Name"], text["Items"])))
    problems: dict[date, list[str]] = {}

    def named(numbers):
        return f"Daily Sales row{'s' if len(numbers) > 1 else ''} {', '.join(map(str, numbers))}"
    for (day, what), where in found.items():
        problems.setdefault(day, []).append(f"{named(where)} ({day:%m/%d}): {what}.")
    for (day, _), sent in orders.items():
        alike: dict[tuple, list[int]] = {}
        for number, contents in sent.values():
            alike.setdefault(contents, []).append(number)
        for same in alike.values():
            if len(same) > 1:
                problems.setdefault(day, []).append(f"{named(same)} ({day:%m/%d}): one order with identical shipments; "
                                                    "confirm a split shipment or a duplicate.")
    for same in shipments.values():
        if len({content for *_, content in same}) > 1:
            for day in sorted({day for _, day, _ in same}):
                problems.setdefault(day, []).append(f"{named([number for number, *_ in same])}: one tracking code with "
                                                    "different details, so what shipped is unclear.")
    return (dated, dated_numbers, covered, problems,
            [f"{named(undated)}: Created Date is blank or can't be read."] if undated else [])


def _estimate_view(row) -> dict | None:
    est = row.estimate
    if est is None:
        return None
    state = ("SUPERSEDED" if row.estimate_superseded else "REJECTED" if est.problem
             else "IN_USE" if row.basis == "ESTIMATE" else "INACTIVE")
    return {"state": state, "quantity": est.quantity, "cutoff_day": est.day.isoformat() if est.day else None,
            "timing": est.timing, "source": est.source, "set_by": est.set_by, "problem": est.problem or None}


def serialize(result: dict, reports: dict, rules) -> dict:
    latest = max(reports) if reports else None
    report = reports.get(latest)
    return {
        **{k: v for k, v in result.items() if k != "skus"},
        "skus": [{
            "sku": row.sku, "label": row.label, "status": row.status, "reasons": row.reasons,
            "calculated": row.calculated, "usage": row.usage, "receipts": row.receipts,
            "adjustments": row.adjustments, "notes": row.notes, "basis": row.basis,
            "calculated_through": row.calculated_through,
            "required_through": row.required_through, "proven_through": row.proven_through,
            "baseline": None if row.baseline is None or row.basis == "ESTIMATE" else {
                "quantity": row.baseline.quantity, "date": row.baseline.day.isoformat(),
                "timing": row.baseline.timing, "approved_by": row.baseline.approved_by,
                "source": row.baseline.source},
            "estimate": _estimate_view(row),
        } for row in result["skus"]],
        "latest_eod": None if report is None else {
            "date": latest.isoformat(), "orders": report.orders, "missions": report.missions,
            "usage": report.usage, "total_units": report.total_units, "held": bool(report.held),
            "needs_review": report.needs_review, "audit": eod.audit_statement(report),
            "findings": list(dict.fromkeys(report.held + report.flags + report.unknown_items
                                           + report.duplicate_tracking_excluded))[:20],
        },
        "rules_source": rules.source,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }


def calculate_client(client_id: str, sheet_id: str, credentials: dict) -> dict:
    now = datetime.now(timezone.utc)  # taken before the read, so "read at" is never later than the data
    today = now.astimezone(ZoneInfo("America/New_York")).date()
    with _lock:
        cached = _cache.get((client_id, sheet_id))
        # A result is only good for the New York day it was made on: its cutoff moves at midnight.
        if cached and cached[2] == today and time.monotonic() - cached[0] < CACHE_SECONDS:
            return cached[1]
    rules = client_rules.package(client_id)
    if rules is None:
        return {"client_id": client_id, "error_code": "no_rules",
                "error": "No inventory rules are defined for this client yet."}
    reader = SheetReader(sheet_id, credentials)
    enabled = estimates_enabled()
    estimates = private_estimates(client_id)
    zeros, zero_problems = zero_days(client_id)
    counts, receipts, adjustments, tab_problems = reader.approved_records(
        bool(private_baselines(client_id)) or (enabled and bool(estimates)))
    baselines, movements, problems = build_inputs(client_id, counts, receipts, adjustments, skus=set(rules.skus))
    covered, sales_problems, undated = None, {}, []
    source = ssk_sales.sales_source(client_id)
    if source == "ssk":
        # Issue #100: usage read-only from ShipSidekick, from the earliest count or estimate it must cover.
        firsts = [b.day for b in baselines.values()] + ([e.day for e in estimates.values()] if enabled else [])
        start = min(firsts, default=today - timedelta(days=ssk_sales.DEFAULT_DAYS))
        try:
            if not ssk_source.enabled():
                raise ssk_source.SourceError("not_configured")
            if start < today - timedelta(days=ssk_sales.max_days()):
                raise ssk_source.SourceError("too_old")
            sales = ssk_sales.snapshot(client_id, start, rules.organization)
        except ssk_source.SourceError as error:
            # No number without proven usage: the client shows a named source problem instead.
            return {"client_id": client_id, "error_code": "sales_" + error.code, "sales_source": "ssk",
                    "error": ssk_sales.message(error.code)}
        reports = eod.build_eod(sales["rows"], rules) if sales["rows"] else {}
        for day in sales["covered"]:
            if day not in reports:
                zeros.setdefault(day, "ShipSidekick (no shipments that day)")
        sales_info = {"source": "ssk", "read_at": sales["read_at"],
                      "covered_from": sales["covered"][0].isoformat() if sales["covered"] else None,
                      "covered_through": sales["covered"][-1].isoformat() if sales["covered"] else None}
    else:
        rows, numbers = reader.daily_sales(numbered=True)
        rows, numbers, covered, sales_problems, undated = check_sales(rows, numbers, rules)
        try:
            reports = eod.build_eod(rows, rules, numbers)
        except Exception as error:
            log.warning("daily sales unreadable client=%s type=%s", client_id, type(error).__name__)
            raise SourceError("sales_unreadable")
        sales_info = {"source": "sheet"}
    result = serialize(ledger.calculate(client_id, rules, reports, baselines, movements,
                                        tab_problems + problems + zero_problems + undated, estimates=estimates,
                                        estimates_enabled=enabled, zero_days=zeros, today=today,
                                        covered=covered, sales_problems=sales_problems),
                       reports, rules)
    result["fetched_at"] = now.isoformat()
    if result["latest_eod"]:
        unread = undated + sales_problems.get(max(reports), [])
        if unread:
            result["latest_eod"]["needs_review"] = True
            result["latest_eod"]["audit"] = (
                "Provisional, not final: rows named below can't be relied on. "
                + ("" if result["latest_eod"]["held"] else
                   "A row with no readable date is not in these totals; the others are counted as far as the EOD rules "
                   "can read them. ")
                + result["latest_eod"]["audit"])
            result["latest_eod"]["findings"] = unread + result["latest_eod"]["findings"]
    result["estimates_enabled"] = enabled
    result["sales_source"] = sales_info
    with _lock:
        _cache[(client_id, sheet_id)] = (time.monotonic(), result, today)
    return result


def _failed(result: dict) -> dict:
    """A client whose sources could not be read has no balance, and nothing about it is proven."""
    yesterday = datetime.now(ZoneInfo("America/New_York")).date() - timedelta(days=1)
    return {**result, "status": "INCOMPLETE", "required_through": ledger.end_of_day(yesterday), "proven_through": None}


def calculate_clients(client_ids: list[str]) -> list[dict]:
    """Each client is read and calculated separately; one failure never affects another."""
    sources, credentials = source_config()
    out = []
    with ThreadPoolExecutor(max_workers=max(1, min(4, len(client_ids)))) as pool:
        futures = {cid: pool.submit(calculate_client, cid, sources[cid], credentials)
                   for cid in client_ids
                   if isinstance(sources.get(cid), str) and SHEET_ID.fullmatch(sources[cid])}
        for cid in client_ids:
            if cid not in futures:
                out.append(_failed({"client_id": cid, "error_code": "not_configured",
                                    "error": ERRORS["not_configured"]}))
                continue
            try:
                result = futures[cid].result()
                out.append(_failed(result) if result.get("error_code") else result)
            except SourceError as error:
                log.warning("ledger source failed client=%s code=%s status=%s", cid, error.code, error.status)
                out.append(_failed({"client_id": cid, "error_code": error.code,
                                    "error": getattr(error, "detail", None)
                                    or ERRORS.get(error.code, ERRORS["read_failed"])}))
            except Exception as error:
                log.warning("ledger failed client=%s type=%s", cid, type(error).__name__)
                out.append(_failed({"client_id": cid, "error_code": "read_failed", "error": ERRORS["read_failed"]}))
    return out
