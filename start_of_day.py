"""Start of day (Issue #46): what Orlando needs every morning, from ShipSidekick and confirmed counts.

Real units left = the last confirmed warehouse count
                + units received after that count
                - units on non-void ShipSidekick labels after that count.

Rules that keep the number honest:
- Only confirmed rows (a name in "Confirmed by") are used. A product with no confirmed count shows
  "waiting on count", never a number. ShipSidekick's own stock is shown next to it, never instead.
- Labels are counted in units: bundles are expanded by the unit map below. A shipped SKU that is not
  in the map is listed as "not mapped, not counted" so it can never silently drop out.
- A store that cannot be read is "could not check", never zero.
- Dates are Eastern. Read-only: ShipSidekick GET and Sheets read only. Nothing is sent anywhere.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

import ssk_source

log = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")
MAX_LOOKBACK_DAYS = 45  # a count older than this must be replaced by a new count
REFRESH_SECONDS = 600
AFTER, BEFORE = "after", "before"

# Brand order and product names follow Orlando's morning message. `units` maps each ShipSidekick SKU
# to the products and units one item of it uses. `check` is the single-unit SKU whose ShipSidekick
# on-hand is shown next to the real number. SKUs and unit counts are verified against shipments.
CATALOG = [
    {"store": "fascial-labs", "brand": "Fascial Lab", "products": [
        ("TF", "TrueForm", "FASCSUPP-1"), ("TS", "TrueSleep", "TrueSleep-gummies-shipmode"),
        ("D3K2", "D3+K2", "FASCIAL D3+K2 SM")],
     "units": {"FASCSUPP-1": {"TF": 1}, "FASCSUPPx2": {"TF": 2}, "FAC3XBDL": {"TF": 3},
               "TrueForm Bundle-3": {"TF": 2, "TS": 1}, "TrueSleep-gummies-shipmode": {"TS": 1},
               "TrueSleep-gummies-shipmodex3": {"TS": 3}, "FASCIAL D3+K2 SM": {"D3K2": 1}}},
    {"store": "nuerosmile", "brand": "NeuroSmile", "products": [
        ("NS", "Nerve Support", "NEURO-120"), ("MAG", "Magnesium Spray", "MAG-SPRAY-360"),
        ("PC", "Pill Carrier", "PILL-CARRIER-360")],
     "units": {"NEURO-120": {"NS": 1}, "MAG-SPRAY-360": {"MAG": 1}, "PILL-CARRIER-360": {"PC": 1}}},
    {"store": "vitalia", "brand": "Vitalia", "products": [("VIT", "Cayenne", "VITAL-A3X05906-1X")],
     "units": {"VITAL-A3X05906-1X": {"VIT": 1}, "VITAL-A3X05906-2X": {"VIT": 2},
               "VITAL-A3X05906-3X": {"VIT": 3}, "VITAL-A3X05906-5X": {"VIT": 5}}},
    {"store": "muravai", "brand": "Muravai", "products": [
        ("SH", "Showerheads", "showerhead"), ("K", "Kits", "Teflon Tape-360-USA"),
        ("F", "Filters", "3 filters"), ("HOSE", "Shower hoses", "shower hose"),
        ("CONN", "Shower connectors", "shower connector")],
     "units": {"3 filters": {"F": 1}, "1x hose and connector + 1x 3 pack filters": {"F": 1, "K": 1},
               "showerhead": {"SH": 1}, "showerhead + hose and connector set": {"SH": 1, "K": 1},
               "hose and connector set": {"K": 1}, "shower hose": {"HOSE": 1},
               "shower connector": {"CONN": 1}},
     # Kits are bought and received as parts (hose + connector + Teflon tape). Every kit has one tape and
     # tape is used nowhere else, so kits received = tape received, and ShipSidekick's tape on hand is the
     # kit check. Hoses and connectors on a PO also cover the kits, so they are not added on their own.
     "po_units": {"3 filters": {"F": 1}, "showerhead": {"SH": 1}, "Teflon Tape-360-USA": {"K": 1}}},
    {"store": "onset", "brand": "Onset", "products": [
        ("URO", "Urolithin A", "OS-FOU-30"), ("M30", "Max 30 Day", "OS-MAX-30"),
        ("MAX", "Max 7 Day", "OS-MAX-7D"), ("SHK", "Shaker", "OS-SHK-01"),
        ("NAD", "NAD+ Patches", "OS-NAD-30"), ("CAN", "Canister", "OS-CAN-01")],
     "units": {"OS-FOU-30": {"URO": 1}, "OS-FOU-30-2": {"URO": 2}, "OS-FOU-30-3": {"URO": 3},
               "OS-FOU-30-4": {"URO": 4}, "OS-FOU-30-5": {"URO": 5}, "OS-FOU-30-6": {"URO": 6},
               "OS-MAX-7D": {"MAX": 1}, "OS-MAX-30": {"M30": 1}, "OS-NAD-30": {"NAD": 1},
               "OS-SHK-01": {"SHK": 1}, "OS-CAN-01": {"CAN": 1}}},
    {"store": "puravita", "brand": "PuraVita", "products": [("PV", "Magnesium", "CAP-MAGNESIUM-360")],
     "units": {"CAP-MAGNESIUM-360": {"PV": 1}, "CAP-MAGNESIUM-360x3": {"PV": 3},
               "CAP-MAGNESIUM-360x5": {"PV": 5}}},
    {"store": "cedar-labs", "brand": "Cedar Labs", "products": [("NMN", "NMN", "NMN-ShipMode")],
     "units": {"NMN-ShipMode": {"NMN": 1}, "NMN-ShipModex2": {"NMN": 2}}},
]
STORES = [entry["store"] for entry in CATALOG]


# ---- Confirmed counts and receipts ------------------------------------------------------------

@dataclass
class Entry:
    store: str
    product: str      # product key, e.g. "TF"
    kind: str         # "count" or "received"
    units: int
    day: date
    timing: str       # AFTER / BEFORE (counts only)
    confirmed_by: str
    row: int          # sheet row, for tie-breaks and links


STORE_NAMES = {"fascial": "fascial-labs", "fascial lab": "fascial-labs", "fascial labs": "fascial-labs",
               "neurosmile": "nuerosmile", "neuro smile": "nuerosmile", "vitalia": "vitalia",
               "muravai": "muravai", "onset": "onset", "puravita": "puravita", "pura vita": "puravita",
               "cedar": "cedar-labs", "cedar labs": "cedar-labs"}


def _product_key(store, text):
    entry = next((e for e in CATALOG if e["store"] == store), None)
    wanted = str(text or "").strip().lower()
    for key, name, _ in (entry or {}).get("products", []):
        if wanted in (key.lower(), name.lower()):
            return key
    return None


def _day(text):
    text = str(text or "").strip()
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _int(text):
    raw = str(text or "").replace(",", "").strip()
    try:
        value = float(raw)
    except ValueError:
        return None
    return int(value) if value.is_integer() else None


def parse_entries(values):
    """Rows of the "Warehouse Counts" tab -> (entries, problems). Header row first:
    Store | Product | Type | Units | Date | Timing | Confirmed by | Note."""
    if not values:
        return [], []
    header = [str(h).strip().lower() for h in values[0]]
    need = ["store", "product", "type", "units", "date", "timing", "confirmed by"]
    if any(name not in header for name in need):
        return [], ["The Warehouse Counts tab needs the columns: " + ", ".join(n.title() for n in need)]
    col = {name: header.index(name) for name in need}
    entries, problems = [], []
    for number, row in enumerate(values[1:], start=2):
        cell = lambda name: str(row[col[name]]).strip() if col[name] < len(row) else ""
        if not any(str(c).strip() for c in row):
            continue
        store = STORE_NAMES.get(cell("store").lower())
        product = _product_key(store, cell("product")) if store else None
        kind = {"count": "count", "received": "received"}.get(cell("type").lower())
        units, day, who = _int(cell("units")), _day(cell("date")), cell("confirmed by")
        timing = {"after labels": AFTER, "after": AFTER, "before labels": BEFORE, "before": BEFORE}.get(
            cell("timing").lower())
        why = ("store not recognised" if not store else "product not recognised" if not product
               else "type must be Count or Received" if not kind else "units missing or not a whole number"
               if units is None else "date missing" if not day else "not confirmed (Confirmed by is empty)"
               if not who else "timing must be After labels or Before labels" if kind == "count" and not timing
               else None)
        if why:
            problems.append(f"Row {number}: {why}; not used.")
            continue
        entries.append(Entry(store, product, kind, units, day, timing or "", who, number))
    return entries, problems


def read_entries():
    """The Warehouse Counts tab of the sheet named in WAREHOUSE_COUNTS_SHEET_ID (read-only)."""
    sheet_id = os.getenv("WAREHOUSE_COUNTS_SHEET_ID", "").strip()
    if not sheet_id:
        return [], ["No Warehouse Counts sheet is set (WAREHOUSE_COUNTS_SHEET_ID), so every product "
                    "shows \"waiting on count\"."]
    from ledger_sources import SheetReader
    try:
        credentials = json.loads(os.environ["INVENTORY_SERVICE_ACCOUNT_JSON"])
        values = SheetReader(sheet_id, credentials).batch(["'Warehouse Counts'!A1:H"])[0]
    except Exception as error:  # never show the sheet ID or credentials
        log.warning("warehouse counts read failed type=%s", type(error).__name__)
        return [], ["The Warehouse Counts sheet could not be read (check it is shared with the service "
                    "account as Viewer and has a \"Warehouse Counts\" tab)."]
    return parse_entries(values)


# ---- Calculation --------------------------------------------------------------------------------

def et_day(moment):
    return moment.astimezone(ET).date()


def start_utc(day):
    return datetime.combine(day, dtime.min, tzinfo=ET).astimezone(timezone.utc)


def units_by_day(labels, units_map):
    """{ET day: {product key: units}} for non-void labels, plus {ET day: {unmapped sku: qty}}."""
    used, unmapped = {}, {}
    for created, voided, items in labels:
        if voided:
            continue
        day = et_day(created)
        for sku, qty in items:
            rule = units_map.get(sku)
            if rule is None:
                bucket = unmapped.setdefault(day, {})
                bucket[sku or "(blank SKU)"] = bucket.get(sku or "(blank SKU)", 0) + qty
                continue
            bucket = used.setdefault(day, {})
            for key, per in rule.items():
                bucket[key] = bucket.get(key, 0) + per * qty
    return used, unmapped


def _after(moment_day, count):
    return moment_day > count.day or (moment_day == count.day and count.timing == BEFORE)


def explain(row, count, pos, po_units, key, today_units):
    """Why ShipSidekick differs from the real number. A difference equal to the units of fully
    received POs received after the count is that arrival and is added to the real number (the
    count cannot include goods ShipSidekick received later and that it now holds on top of it).
    Anything else is flagged, never counted."""
    if row["real"] is None or row["ssk_on_hand"] is None:
        return
    expected_now = row["real"] - today_units  # ShipSidekick already deducts today's labels
    diff = row["ssk_on_hand"] - expected_now
    full = [po for po in pos if po["status"] == "received" and po["received_at"]
            and _after(et_day(po["received_at"]), count)]
    partial = [po for po in pos if po["status"] == "partially-received" and po["received_at"]
               and _after(et_day(po["received_at"]), count)]
    units = lambda po: sum(po_units.get(sku, {}).get(key, 0) * qty for sku, qty in po["lines"])
    full = [po for po in full if units(po)]
    partial = [po for po in partial if units(po)]
    full_units = sum(units(po) for po in full)
    if diff == 0:
        row["check"] = {"status": "match"}
    elif full and diff == full_units:
        row["real"] += diff
        row["received_since"] += diff
        row["check"] = {"status": "po_added", "units": diff, "pos": [po["name"] for po in full],
                        "text": f"Arrival added from {', '.join(po['name'] for po in full)} (received in ShipSidekick after the count)."}
        diff = 0
        row["status"] = "negative" if row["real"] < 0 else "ok"
    elif diff > 0 and partial:
        row["check"] = {"status": "po_partial", "units": diff, "pos": [po["name"] for po in partial],
                        "text": f"ShipSidekick is {diff:,} higher. {', '.join(po['name'] for po in partial)} is partly "
                                "received and ShipSidekick doesn't show how many: add the arrival to Warehouse Counts once confirmed."}
    elif diff > 0:
        row["check"] = {"status": "higher", "units": diff,
                        "text": f"ShipSidekick is {diff:,} higher with no received PO: an arrival added without a PO, "
                                "placeholder stock or an adjustment. If it's an arrival, add it to Warehouse Counts; "
                                "otherwise confirm with Orlando. Not counted until then."}
    else:
        row["check"] = {"status": "lower", "units": diff,
                        "text": f"ShipSidekick is {-diff:,} lower: an arrival may not be received in ShipSidekick yet, "
                                "or the count is off."}
    row["ssk_difference"] = diff
    row["today_labels"] = today_units


def product_rows(entry, entries, used, today, on_hand, pos=()):
    """One row per product. `used` = units_by_day output for the store."""
    yesterday = today - timedelta(days=1)
    po_units = entry.get("po_units", entry["units"])
    rows = []
    for key, name, check_sku in entry["products"]:
        mine = [e for e in entries if e.store == entry["store"] and e.product == key]
        counts = sorted((e for e in mine if e.kind == "count"), key=lambda e: (e.day, e.row))
        row = {"key": key, "product": name, "labels_yesterday": used.get(yesterday, {}).get(key, 0),
               "ssk_on_hand": on_hand.get(check_sku), "real": None, "status": "waiting_on_count"}
        if counts:
            count = counts[-1]
            first = count.day + timedelta(days=1) if count.timing == AFTER else count.day
            received = sum(e.units for e in mine if e.kind == "received" and
                           (e.day > count.day or (e.day == count.day and count.timing == BEFORE)))
            labels = sum(units.get(key, 0) for day, units in used.items() if first <= day < today)
            row.update(count={"units": count.units, "day": count.day.isoformat(), "timing": count.timing,
                              "confirmed_by": count.confirmed_by},
                       received_since=received, labels_since=labels)
            if (today - count.day).days > MAX_LOOKBACK_DAYS:
                row["status"] = "count_too_old"
            else:
                row["real"] = count.units + received - labels
                row["status"] = "negative" if row["real"] < 0 else "ok"
            explain(row, count, pos, po_units, key, used.get(today, {}).get(key, 0))
        rows.append(row)
    return rows


def earliest_day(entry, entries, today):
    """First ET day whose labels are needed: yesterday, or the day after (or of) the oldest count used."""
    days = [today - timedelta(days=1)]
    for key, _, _ in entry["products"]:
        counts = sorted((e for e in entries if e.store == entry["store"] and e.product == key and
                         e.kind == "count"), key=lambda e: (e.day, e.row))
        if counts and (today - counts[-1].day).days <= MAX_LOOKBACK_DAYS:
            c = counts[-1]
            days.append(c.day + timedelta(days=1) if c.timing == AFTER else c.day)
    return min(days)


def build_store(entry, entries, today, credential_for=ssk_source.api_key):
    store = entry["store"]
    key = credential_for(store)
    if not key:
        return {"store": store, "brand": entry["brand"], "error": "not_configured",
                "message": "No ShipSidekick key for this store, so it could not be checked."}
    try:
        levels, _ = ssk_source.inventory_levels(key)
        on_hand = {}
        for level in levels:
            on_hand[level["sku"]] = on_hand.get(level["sku"], 0) + level["on_hand"]
        labels, truncated = ssk_source.labels_since(key, start_utc(earliest_day(entry, entries, today)))
        pos = ssk_source.purchase_orders(key)
    except ssk_source.SourceError as error:
        return {"store": store, "brand": entry["brand"], "error": error.code,
                "message": ssk_source.ERRORS.get(error.code, "Could not check.")}
    used, unmapped = units_by_day(labels, entry["units"])
    yesterday = today - timedelta(days=1)
    return {"store": store, "brand": entry["brand"], "truncated": truncated,
            "products": product_rows(entry, entries, used, today, on_hand, pos),
            "labels_yesterday": sum(1 for created, voided, _ in labels
                                    if not voided and et_day(created) == yesterday),
            "unmapped_yesterday": unmapped.get(yesterday, {})}


def orlando_text(stores, today):
    """Orlando's morning message, in his format. Numbers only where a confirmed count exists."""
    lines = ["Hi Orlando,",
             f"Here's our inventory available for {today.strftime('%A, %b')} {today.day}, after yesterday's "
             "labels, organized by brand:"]
    for store in stores:
        lines += ["", store["brand"]]
        if store.get("error"):
            lines.append("• Could not check this morning")
            continue
        for row in store["products"]:
            if row["key"] == "CAN" and row["real"] in (0, None) and row["status"] != "negative":
                continue  # free gift: left out when there is none, as in the usual message
            if row["status"] == "ok":
                lines.append(f"• {row['product']}: {row['real']:,} units")
            elif row["status"] == "negative":
                lines.append(f"• {row['product']}: needs a recount")
            else:
                lines.append(f"• {row['product']}: waiting on count")
    lines += ["", "Please let us know if you have any questions or see any discrepancies."]
    return "\n".join(lines)


def build(today=None, credential_for=ssk_source.api_key):
    today = today or datetime.now(ET).date()
    entries, problems = read_entries()
    stores = []
    for entry in CATALOG:
        try:
            stores.append(build_store(entry, entries, today, credential_for))
        except Exception as error:
            log.warning("start of day failed store=%s type=%s", entry["store"], type(error).__name__)
            stores.append({"store": entry["store"], "brand": entry["brand"], "error": "read_failed",
                           "message": "Could not check."})
    return {"for_day": today.isoformat(), "labels_day": (today - timedelta(days=1)).isoformat(),
            "built_at": datetime.now(ET).isoformat(timespec="minutes"), "count_problems": problems,
            "stores": stores, "orlando_text": orlando_text(stores, today)}


# ---- Background snapshot (the page never waits on dozens of ShipSidekick pages) -----------------

_lock = threading.Lock()
_snapshot = {"at": None, "result": None, "running": False}


def _run():
    try:
        result = build()
        with _lock:
            _snapshot.update(at=time.monotonic(), result=result)
    except Exception as error:
        log.warning("start of day build failed type=%s", type(error).__name__)
    finally:
        with _lock:
            _snapshot["running"] = False


def snapshot(force=False):
    """Latest finished build, refreshed in the background when older than REFRESH_SECONDS or when
    the Eastern day has changed. Returns {"loading": True} until the first build finishes."""
    with _lock:
        result, at = _snapshot["result"], _snapshot["at"]
        stale = (result is None or force or time.monotonic() - at >= REFRESH_SECONDS
                 or result["for_day"] != datetime.now(ET).date().isoformat())
        if stale and not _snapshot["running"]:
            _snapshot["running"] = True
            threading.Thread(target=_run, daemon=True).start()
        refreshing = _snapshot["running"]
    if result is None:
        return {"loading": True}
    return dict(result, refreshing=refreshing)
