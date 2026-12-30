"""One-day comparison of ShipSidekick shipments with the Sheet's Daily Sales (Issue #100, plan 2).

A read-only diagnostic for one client and one finished Eastern day. It changes no balance, report or usage
source, stores nothing on disk, and never returns a private field: only statuses, reasons, counts and internal
SKUs. Anything unproven withholds every ShipSidekick number.

Off unless SSK_COMPARE_ENABLED, SSK_COMPARE_KEY and SSK_COMPARE_SCOPE ("<client id> <YYYY-MM-DD>") are all set.
No other flow reads those settings, so they start no other ShipSidekick read.

Counting a shipment with no void and leaving out an approved void is a convention of this comparison, not a
decision about what reduces stock.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import client_rules
import eod
import inventory
import item_lines
import ledger_sources
import registry
import ssk_reader
import ssk_source
from ssk_reader import COOLDOWN, PAUSE, POSSIBLE_CAP, RESULT_SECONDS, Held, identifier as _id  # noqa: F401

log = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")

# The API documentation describes the date filter, totals and order-to-store link; nobody has observed them on
# live data yet. Until that is reviewed (#107, #111 step 2) a run reports which checks passed and nothing else.
# Turning the comparison on is not that review, so this is not a setting.
API_BEHAVIOUR_REVIEWED = False

MAX_REQUESTS = 60        # HTTP requests per run, order lookups included

INCOMPLETE, UNKNOWN, NO_OVERLAP = "INCOMPLETE", "UNKNOWN", "NO_OVERLAP"
REVIEW, DIFFERENT, EQUAL = "REVIEW", "DIFFERENT", "EQUAL_ON_THIS_DAY"

REASONS = {
    "sheet_failed": "The Daily Sales tab could not be read.",
    "no_sheet_rows": "Daily Sales has no row for this day, so there is nothing to compare. ShipSidekick was not read.",
    "budget": f"The run reached its limit of {MAX_REQUESTS} requests before everything was read.",
    "throttled": "ShipSidekick asked for fewer requests, so the run stopped.",
    "refused": "ShipSidekick refused the key for this store.",
    "rejected": "ShipSidekick did not accept the request.",
    "unavailable": "ShipSidekick did not answer.",
    "unreadable": "ShipSidekick sent an answer that could not be read.",
    "window_ignored": "ShipSidekick returned records from outside the requested day.",
    "timestamp": "A record has no clear created time, so it can't be placed on a day.",
    "paging": "The pages, totals and records do not agree, so the list can't be shown to be complete.",
    "capped": f"The total is exactly {POSSIBLE_CAP:,}, which may be a limit and not the real total.",
    "bad_id": "A record has no usable ID.",
    "id_conflict": "The same record came back with different details.",
    "malformed": "A record is missing a field the comparison needs.",
    "wrong_store": "An order belongs to another store, or does not say which store it belongs to.",
    "store_unproven": "A shipment has no order, so its store can't be proven.",
    "empty": "ShipSidekick returned no shipment for this day. That does not prove there were none.",
    "not_reviewed": "Every check passed, but ShipSidekick's live behaviour has not been reviewed yet, so no numbers are shown.",
    "failed": "The comparison stopped unexpectedly.",
    "sheet_undated": "Daily Sales rows have no readable date and could belong to this day.",
    "sheet_total": "Daily Sales rows look like a typed total, not a shipment.",
    "sheet_tracking": "Daily Sales rows have no usable tracking code.",
    "sheet_duplicate": "Daily Sales tracking codes appear more than once.",
    "sheet_row": "Daily Sales problems: a store, void or item that can't be relied on.",
    "ssk_tracking": "ShipSidekick shipments have no usable tracking code.",
    "ssk_duplicate": "ShipSidekick tracking codes appear more than once.",
    "ssk_void": "ShipSidekick shipments have a void that is pending, denied or unclear.",
    "ssk_item": "ShipSidekick shipments have an item or quantity the client's rules can't settle.",
}
# Which check a problem disproves. Any other problem leaves the unfinished checks UNKNOWN.
DISPROVES = {"window_ignored": "dates", "timestamp": "dates", "paging": "paging", "capped": "paging",
             "bad_id": "identity", "id_conflict": "identity", "wrong_store": "store", "store_unproven": "store"}

REFUSALS = {
    "off": (503, "The one-day comparison is switched off."),
    "client": (400, "Choose one client."),
    "day": (400, "Choose one finished day (YYYY-MM-DD)."),
    "not_allowed": (403, "The private settings do not allow this client and day."),
    "test_store": (503, "ShipSidekick is set to its test environment, so nothing was compared."),
    "no_store": (409, "This client's ShipSidekick store name has not been checked."),
    "no_key": (503, "The comparison key is not set."),
    "no_rules": (409, "No SKU rules are defined for this client yet."),
    "no_sheet": (503, "This client's workbook is not connected."),
    "busy": (409, "Another ShipSidekick check is still running."),
    "wait": (429, "Wait ten minutes between two ShipSidekick checks."),
    "not_started": (503, "The comparison could not be started."),
}


class Refused(Exception):
    """The run was not started, and neither source was read."""

    def __init__(self, code):
        super().__init__(REFUSALS[code][1])
        self.code, self.status = code, REFUSALS[code][0]


# --- What may run ---------------------------------------------------------------------------------------------

_SALT = secrets.token_bytes(32)


@dataclass(frozen=True)
class Job:
    client_id: str
    day: date
    slug: str
    rules: object = field(repr=False)
    key: str = field(repr=False)
    basis: str = field(repr=False)  # opaque: changes when the client, day, workbook, key or rules change


def prepare(client_id, day_text, today: date) -> Job:
    """Checks a request against the private settings, or raises Refused. Reads neither source."""
    if os.getenv("SSK_COMPARE_ENABLED", "").strip().lower() != "true":
        raise Refused("off")
    client = registry.get(client_id)
    if client is None:
        raise Refused("client")
    try:
        day = date.fromisoformat(day_text)
    except (TypeError, ValueError):
        raise Refused("day") from None
    if day.isoformat() != day_text or day >= today:
        raise Refused("day")
    if os.getenv("SSK_COMPARE_SCOPE", "").split() != [client_id, day_text]:
        raise Refused("not_allowed")
    if ssk_source.base_url() != ssk_source.PRODUCTION:
        raise Refused("test_store")
    slug = ssk_source.store_slug(client_id)
    if not client.shared_ssk or not slug:  # the registry says whether the store name was checked; never a guess
        raise Refused("no_store")
    key = ssk_source.StoreKey(os.getenv("SSK_COMPARE_KEY", "").strip())
    if not key:
        raise Refused("no_key")
    key.store = slug
    rules = client_rules.package(client_id)
    if rules is None:
        raise Refused("no_rules")
    try:
        sheet_id = inventory.source_config()[0].get(client_id)
    except (KeyError, ValueError):
        sheet_id = None
    if (os.getenv("INVENTORY_SHEETS_ENABLED", "").lower() != "true" or not isinstance(sheet_id, str)
            or not inventory.SHEET_ID.fullmatch(sheet_id)):
        raise Refused("no_sheet")
    parts = (client_id, day_text, slug, sheet_id, str(key), client_rules.approval_status(rules), _version(rules))
    return Job(client_id, day, slug, rules, key, hmac.new(_SALT, "\0".join(parts).encode(), hashlib.sha256).hexdigest())


def _version(rules) -> str:
    return str(getattr(rules, "version", None) or "not recorded")


# --- Reading ShipSidekick -------------------------------------------------------------------------------------

def _time(value) -> datetime:
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        raise Held("timestamp") from None
    if moment.tzinfo is None or "T" not in value:
        raise Held("timestamp")
    return moment


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=ET).astimezone(timezone.utc)


def _between(day: date) -> dict:
    """The documented filter for one Eastern day. Both ends are inclusive."""
    return {name: _midnight(d).strftime("%Y-%m-%dT%H:%M:%SZ") for name, d in (("from", day), ("to", day + timedelta(days=1)))}


def _placed(raw: dict, day: date) -> bool:
    """True inside the day, False at exactly the closing midnight, which belongs to the next day."""
    moment, end = _time(raw.get("createdAt")), _midnight(day + timedelta(days=1))
    if not _midnight(day) <= moment <= end:
        raise Held("window_ignored")
    return moment < end


class Reader(ssk_reader.Reader):
    """`times` holds when each source was read, so a run that breaks can still say what it finished."""

    def __init__(self, key):
        super().__init__(key, MAX_REQUESTS)
        self.times = {"sheet_read": None, "shipsidekick_read": None}


@dataclass(frozen=True)
class Shipment:
    inside: bool
    order_id: str
    counted: bool
    tracking: str | None
    usage: tuple | None
    reasons: tuple
    contents: str  # digest of the source fields used, so a repeat with other details is a conflict


def _items_text(packages) -> str | None:
    """The Daily Sales Items format, or None when any line is unclear. Nothing is guessed or left out."""
    parts = []
    try:
        for package in packages:
            if not package["lineItems"]:
                return None
            for line in package["lineItems"]:
                quantity, variant = line["quantity"], line["productVariant"]
                sku, name = variant["sku"].strip(), variant["product"]["name"].strip()
                if type(quantity) is not int or quantity <= 0 or not sku or not name:
                    return None
                text = item_lines.exact(name, sku)
                if text is None:
                    return None
                parts.append(f"{quantity}x {text}")
    except (TypeError, KeyError, AttributeError):
        return None
    return "; ".join(parts) or None


def _usage(rules, items: str | None) -> tuple | None:
    """Units per internal SKU, or None when the client's rules leave any doubt."""
    if not items:
        return None
    try:
        result = rules.order_usage(items)
    except Exception:  # noqa: BLE001 - a row the rules can't read is reviewed, never counted
        return None
    return None if result.unknown_items or result.flags else tuple(result.usage.get(sku, 0) for sku in rules.skus)


TRACKING = re.compile(r"(?=[^0-9]*[0-9])[A-Za-z0-9][A-Za-z0-9-]{4,59}")
TOTAL = re.compile(r"total|summary", re.IGNORECASE)
TOTAL_NAME = re.compile(r"\b(?:sub)?(?:totals?|summary)\b", re.IGNORECASE)


def _tracking(value) -> str | None:
    return value if isinstance(value, str) and TRACKING.fullmatch(value) and not TOTAL.search(value) else None


def _shipment(raw: dict, day: date, rules) -> Shipment:
    inside = _placed(raw, day)
    order = raw.get("order")
    order_id = _id(order.get("id")) if isinstance(order, dict) else None
    if order_id is None:
        raise Held("store_unproven")
    if "voidStatus" not in raw:
        raise Held("malformed")
    void, items, tracking = raw["voidStatus"], _items_text(raw.get("packages")), _tracking(raw.get("trackingCode"))
    reasons, usage = [], None
    if void is not None and void != "approved":
        reasons.append("ssk_void")
    elif void is None:
        usage = _usage(rules, items)
        reasons += ["ssk_item"] * (usage is None) + ["ssk_tracking"] * (tracking is None)
    source = repr((raw["createdAt"], order_id, void, raw.get("trackingCode"), raw.get("packages") if items is None else items))
    return Shipment(inside, order_id, void is None, tracking, usage, tuple(reasons), hashlib.sha256(source.encode()).hexdigest())


def _prove_store(reader: Reader, job: Job, wanted: set):
    """Every shipment's order must be found, and every order read must name this one store. Raises Held."""
    organisations = set()

    def keep(raw):
        _placed(raw, day)
        organisation = _id(raw.get("organizationId"))
        if raw.get("organizationSlug") != job.slug or organisation is None:
            raise Held("wrong_store")
        organisations.add(organisation)
        if len(organisations) > 1:
            raise Held("wrong_store")
        return organisation
    day = job.day
    while wanted:  # orders are older than their shipments; the request limit ends the search
        wanted = wanted - set(reader.all("/orders", {**_between(day), "includeChildOrgs": "false", "includeArchived": "true"}, keep))
        day -= timedelta(days=1)


# --- Reading the Sheet ----------------------------------------------------------------------------------------

def _sheet_day(rows, numbers, job: Job) -> tuple[dict, Counter]:
    """The day's countable Daily Sales rows as {tracking code: units per SKU}, and why others can't be compared."""
    filled = [any(str(row.get(name) or "").strip() for name in eod.REQUIRED_COLUMNS) for row in rows]
    dated, _, _, problems, _ = ledger_sources.check_sales(rows, numbers, job.rules)
    reasons, found, any_row = Counter(), {}, False
    if sum(filled) > len(dated):
        reasons["sheet_undated"] = sum(filled) - len(dated)
    if problems.get(job.day):
        reasons["sheet_row"] = len(problems[job.day])
    for row in dated:
        if eod.parse_created_date(row["Created Date"]) != job.day:
            continue
        any_row = True
        text = {name: str(row.get(name) or "").strip() for name in eod.REQUIRED_COLUMNS}
        if text["Organization"].lower() != job.rules.organization.lower() or eod.is_voided(text["Voided"]):
            continue
        tracking = _tracking(text["Tracking Code"])
        if TOTAL.search(text["Tracking Code"]) or TOTAL_NAME.search(text["Order Name"]):
            reasons["sheet_total"] += 1
        elif tracking is None:
            reasons["sheet_tracking"] += 1
        elif tracking in found:
            reasons["sheet_duplicate"] += 1
        else:
            found[tracking] = _usage(job.rules, text["Items"])
            if found[tracking] is None and not problems.get(job.day):
                reasons["sheet_row"] += 1
    if not any_row and not reasons:
        raise Held("no_sheet_rows")
    return found, reasons


# --- Comparing ------------------------------------------------------------------------------------------------

CHECKS = ("dates", "paging", "identity", "store")


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _result(job: Job, status: str, reasons, **more) -> dict:
    return {"client_id": job.client_id, "date": job.day.isoformat(), "status": status, "provisional": True,
            "reasons": [{"code": code, "count": count, "text": REASONS[code]} for code, count in sorted(dict(reasons).items())],
            "rules_status": client_rules.approval_status(job.rules), "rules_version": _version(job.rules),
            "checks": dict.fromkeys(CHECKS, UNKNOWN), **more}


def compare(job: Job, read_sheet, reader: Reader) -> dict:
    """One run. `read_sheet` returns ((rows, Sheet row numbers), None) or (None, reason)."""
    checks, times = dict.fromkeys(CHECKS, UNKNOWN), reader.times

    def answer(status, reasons, **more):
        return _result(job, status, reasons, checks=checks, requests=reader.sent, **times, **more)
    try:
        begun = _stamp()
        try:
            loaded = read_sheet()[0]
        except Exception as error:  # noqa: BLE001 - named, and only its type is logged
            log.warning("comparison sheet read failed type=%s", type(error).__name__)
            loaded = None
        if loaded is None:
            raise Held("sheet_failed")
        times["sheet_read"] = {"from": begun, "to": _stamp()}
        sheet, reasons = _sheet_day(*loaded, job)

        begun = _stamp()
        shipments = reader.all("/shipments", _between(job.day), lambda raw: _shipment(raw, job.day, job.rules)).values()
        checks.update(dates="PASS", paging="PASS", identity="PASS")
        inside = [s for s in shipments if s.inside]
        if not inside:
            raise Held("empty")
        _prove_store(reader, job, {s.order_id for s in shipments})
        checks["store"] = "PASS"
        times["shipsidekick_read"] = {"from": begun, "to": _stamp()}
    except Held as held:
        if held.code in DISPROVES:
            checks[DISPROVES[held.code]] = "FAIL"
        return answer({"empty": UNKNOWN, "no_sheet_rows": NO_OVERLAP}.get(held.code, INCOMPLETE), {held.code: 1})
    if not API_BEHAVIOUR_REVIEWED:
        return answer(UNKNOWN, {"not_reviewed": 1})

    for shipment in inside:
        reasons.update(shipment.reasons)
    used = Counter(s.tracking for s in inside if s.tracking)
    reasons["ssk_duplicate"] = sum(n > 1 for n in used.values())
    reasons = +reasons
    if reasons:
        return answer(REVIEW, reasons)
    shipped = {s.tracking: s.usage for s in inside if s.counted}
    units = [{"sku": sku, "sheet": sum(u[i] for u in sheet.values()), "shipsidekick": sum(u[i] for u in shipped.values())}
             for i, sku in enumerate(job.rules.skus)]
    for row in units:
        row["difference"] = row["shipsidekick"] - row["sheet"]
    rows = {"sheet": len(sheet), "shipsidekick": len(shipped), "only_in_sheet": len(sheet.keys() - shipped.keys()),
            "only_in_shipsidekick": len(shipped.keys() - sheet.keys()),
            "different_items": sum(sheet[t] != shipped[t] for t in sheet.keys() & shipped.keys())}
    return answer(EQUAL if sheet == shipped else DIFFERENT, {}, units=units, rows=rows)


# --- One run at a time, shared with the stock snapshot (ssk_reader.py) -----------------------------------------

_runs = ssk_reader.Runs("comparison")
kept = _runs.kept


def reset():
    """For tests: forget the kept result and the last start."""
    ssk_reader.reset()
    _runs.forget()


def start(job: Job, read_sheet):
    """Starts a run in the background, or raises Refused. The previous result is forgotten first."""
    reader = Reader(job.key)
    try:
        _runs.start(job.basis, lambda: compare(job, read_sheet, reader),
                    lambda: _result(job, INCOMPLETE, {"failed": 1}, requests=reader.sent, **reader.times))
    except ssk_reader.NotStarted as error:
        raise Refused(error.code) from None


def view(job: Job) -> dict:
    """What is known about exactly this client, day, workbook and rule version. Reads neither source."""
    state = kept()
    about = {"client_id": job.client_id, "date": job.day.isoformat()}
    if state is None or state["job"] != job.basis:
        return {"state": "none", **about}
    if state["result"] is None:
        return {"state": "running", **about}
    return {"state": "done", **about, "result": state["result"], "expires_in": state["expires_in"]}
