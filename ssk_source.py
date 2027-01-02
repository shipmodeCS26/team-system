"""Read-only ShipSidekick API adapter (Issue #16).

ShipSidekick's API can also create orders, move inventory, create shipments
and archive products. ShipMode never does any of that: `_get` is the only path
to the API, it only issues GET requests, only to the fixed `READ_PATHS`, and
only to ShipSidekick's own production or test host. Anything else raises
`ReadOnlyViolation` before a request is sent.

Every store is read with the one main organisation key, `SSK_API_KEY_ALL` (Issue #56);
per-store keys are not used. Each request carries an `X-SSK-Client: <store slug>` header,
which decides whose data comes back (ShipSidekick refuses an unknown slug with 401).
Keys never appear in logs or responses.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

import registry
from source_values import BAD, ambiguous, field, first, identity, number, obj, text
from ssk_shipments import ORDER_LONGEST, UNREAD, combine, to_row

PRODUCTION = "https://www.shipsidekick.com/api/v1"
TEST = "https://test.shipsidekick.com/api/v1"
READ_PATHS = frozenset({"/clients", "/inventory/levels", "/products", "/orders", "/shipments"})
PAGE_SIZE = 100
RETRY_WAIT_MAX = 5  # seconds; the longest one refused read waits before its single retry
MAX_PAGES = 50  # 5,000 rows per store; more is reported as a warning, never silently dropped.
CACHE_SECONDS = 55  # stock moves all day; the Inventory tab refreshes every minute
SHIPMENT_CACHE_SECONDS = 150  # the No Movement queue is refreshed in the background every 2 minutes
REFRESH_SECONDS = 120
STATUS_WORKERS = 4

log = logging.getLogger(__name__)
_cache = {}
_lock = threading.Lock()

# Shown to signed-in staff. Messages never include keys.
ERRORS = {
    "not_configured": "The main ShipSidekick key (SSK_API_KEY_ALL) is not set in the private deployment settings, or this store is not enabled for it.",
    "access_denied": "ShipSidekick refused the API key for this store. Check the key is current.",
    "unavailable": "ShipSidekick did not respond. Try again shortly.",
    "read_failed": "The ShipSidekick data could not be read.",
    "unreadable": "ShipSidekick sent stock without a usable product ID or code, with two different descriptions, or with a value that could not be read exactly, so this store's stock is not shown (it could be wrong).",
    "filter_ignored": "ShipSidekick did not apply the tracking-status filter, so the queue was not loaded (it would be incomplete).",
}
QUANTITIES = {"available": "availableQuantity", "committed": "committedQuantity", "incoming": "incomingQuantity",
              "reserved": "reservedQuantity", "damaged": "damagedQuantity",
              "quality_control": "qualityControlQuantity", "safety_stock": "safetyStockQuantity"}


class SourceError(ValueError):
    def __init__(self, code, status=None):
        super().__init__(code)
        self.code = code
        self.status = status


class ReadOnlyViolation(RuntimeError):
    """Raised before sending any ShipSidekick request that is not an allowlisted GET."""


def enabled():
    return os.getenv("SSK_API_ENABLED", "false").lower() == "true"


def base_url():
    # Only ShipSidekick's own hosts, so a misconfigured setting can never send a key elsewhere.
    return TEST if os.getenv("SSK_API_BASE", "").rstrip("/") == TEST else PRODUCTION


# ShipSidekick store slugs; every other store's slug is its app ID ("nuerosmile" is a historical typo).
STORE_SLUGS = {"nuerosmile": "neurosmile"}


class StoreKey(str):
    """The main organisation key, remembering which store it is being used for."""
    store = ""


def store_slug(client_id):
    return STORE_SLUGS.get(client_id, client_id)


def api_key(client_id):
    """The main key tagged with the store's slug, else "". Per-store keys are never read."""
    shared = os.getenv("SSK_API_KEY_ALL", "").strip()
    client = registry.get(client_id)
    if not shared or client is None or not client.shared_ssk:  # never a guessed store slug (#88)
        return ""
    key = StoreKey(shared)
    key.store = store_slug(client_id)
    return key


def _headers(key):
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    store = getattr(key, "store", "")
    if store:
        headers["X-SSK-Client"] = store
    return headers


def _status_error(status):
    if status in (401, 403):
        return "access_denied"
    if status in (429, 500, 502, 503, 504):
        return "unavailable"
    return "read_failed"


def _retry_wait(value):
    """Seconds to wait after a 429: ShipSidekick's Retry-After when it is a number, else 1; never above the maximum."""
    text = str(value or "").strip()
    return min(int(text), RETRY_WAIT_MAX) if text.isdecimal() else 1


def _get(key, path, params=None, method="GET", once=False):
    """The single path to the ShipSidekick API. Reads only. `once` sends exactly one HTTP request: no retry
    after a 429 and no redirect followed."""
    if method != "GET" or path not in READ_PATHS:
        raise ReadOnlyViolation("Only allowlisted ShipSidekick GET requests may be sent.")
    options = {"allow_redirects": False} if once else {}
    for attempt in (1, 2):
        try:
            response = requests.get(base_url() + path, params=params or {}, timeout=20,
                                    headers=_headers(key), **options)
        except requests.RequestException:
            raise SourceError("unavailable")
        if response.status_code != 429 or attempt == 2 or once:
            break
        time.sleep(_retry_wait(response.headers.get("Retry-After")))  # throttled: one retry, then the store fails alone
    if response.status_code != 200:
        raise SourceError(_status_error(response.status_code), response.status_code)
    body = response.json()
    if not isinstance(body, dict) or not isinstance(body.get("data"), list):
        raise SourceError("read_failed")
    return body


def get_all(key, path, params=None, each=None):
    """All pages. `each` turns one page's raw rows into the ones to keep, so full pages never pile up in memory."""
    rows, truncated = [], False
    for page in range(1, MAX_PAGES + 1):
        body = _get(key, path, {**(params or {}), "limit": PAGE_SIZE, "page": page})
        rows.extend(each(body["data"]) if each else body["data"])
        # Prefer ShipSidekick's own hasMore; fall back to "short page = last page" if it is absent.
        more = body["hasMore"] if isinstance(body.get("hasMore"), bool) else len(body["data"]) == PAGE_SIZE
        if not more:
            break
        if page == MAX_PAGES:
            truncated = True
    return rows, truncated


def _qty(value):
    """A whole number, or None when ShipSidekick did not give one. Never a made-up zero."""
    return value if type(value) is int else None


def _stock_row(row):
    """(variant ID, SKU, title, product name, aliases) of one stock row. A value that isn't in its expected form refuses
    the store: it could belong to, or be added to, another product (#132)."""
    variant = field(obj(row), "productVariant") if row is not None else BAD
    product, aliases = obj(field(obj(variant), "product")), field(obj(variant), "skuAliases")
    found = (identity(field(obj(variant), "id")), text(field(obj(variant), "sku")), text(field(obj(variant), "title")),
             text(field(product, "name")), text(field(product, "title")))
    aliases = [] if aliases is None else [text(alias) for alias in aliases] if isinstance(aliases, list) else [BAD]
    if BAD in found or BAD in aliases:
        raise SourceError("unreadable")
    vid, sku, title, name, other = found
    return (vid, *((words or "").strip() for words in (sku, title, name or other)), sorted({alias.strip() for alias in aliases if alias}))


def inventory_levels(key):
    """Levels summed per variant SKU across warehouses. Only SKU, title and quantities are kept."""
    rows, truncated = get_all(key, "/inventory/levels")
    known = [_stock_row(row) for row in rows]  # every row is checked before any is added up
    if ambiguous(field(row.get("productVariant"), "id") for row in rows):
        raise SourceError("unreadable")  # 7 and "7": one variant or two
    variants, described = {}, {}
    for row, (vid, sku, title, name, aliases) in zip(rows, known):
        variant = row.get("productVariant") or {}
        # One variant can sit in several warehouses (summed); two variants sharing a SKU stay separate.
        key_ = ("id", vid) if vid else ("sku", sku.upper())
        bundle = any(isinstance(d, dict) and d.get("isBundle") is True for d in (variant.get("product"), variant, row))
        # Rows are added together only when they all describe one product, in any order. Otherwise the stock of one
        # product could be given to another. A row with neither an ID nor a code can't be given to any product.
        about = (sku.upper(), title, name, aliases, bundle)
        if (not vid and not sku) or described.setdefault(key_, about) != about:
            raise SourceError("unreadable")
        item = variants.setdefault(key_, {
            "sku": sku, "title": title, "product": name, "bundle": bundle, "aliases": aliases,
            **{q: 0 for q in QUANTITIES}, "locations": 0})
        for name, source in QUANTITIES.items():  # one unknown warehouse makes that total unknown
            value = _qty(row.get(source))
            item[name] = None if value is None or item[name] is None else item[name] + value
        item["locations"] += 1
    return list(variants.values()), truncated


# Shipment field discovery (Issue #17). The public docs truncate the Shipment type, so staging reports
# the field names it actually receives. Only names, value types and short status/carrier words leave
# this function: no addresses, names, tracking numbers, IDs or free text.
ENUM_KEY = re.compile(r"(?:status|carriercode|eventtype|source|service)$", re.I)
PRIVATE_KEY = re.compile(r"address|name|company|street|city|postal|zip|phone|email|tracking(?:code|number|url)|"
                         r"description|message|note|label(?:url|data)|url|id$", re.I)
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2})?")
SAFE_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_ -]{0,39}")


def _kind(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "date" if ISO_DATE.match(value) else "string"
    return "object" if isinstance(value, dict) else "list"


def _walk(value, path, fields, values):
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            kinds = fields.setdefault(child_path, set())
            kinds.add(_kind(child))
            if re.search(r"address", str(key), re.I):
                continue  # never descend into an address
            if isinstance(child, str) and ENUM_KEY.search(str(key)) and not PRIVATE_KEY.search(str(key)) \
                    and SAFE_WORD.fullmatch(child):
                values.setdefault(child_path, set()).add(child)
            _walk(child, child_path, fields, values)
    elif isinstance(value, list):
        for item in value[:20]:
            _walk(item, path + "[]", fields, values)


def shipment_fields(key, sample=25):
    """Field names and status words from the most recent shipments. Read-only, nothing kept."""
    body = _get(key, "/shipments", {"limit": sample, "page": 1, "sortOrder": "desc"})
    fields, values = {}, {}
    for shipment in body["data"]:
        _walk(shipment, "", fields, values)
    return {"sampled": len(body["data"]),
            "fields": {path: sorted(kinds) for path, kinds in sorted(fields.items())},
            "values": {path: sorted(words)[:30] for path, words in sorted(values.items())}}


# Every tracking status except delivered/cancelled, spelled the way ShipSidekick returns them ("pre-transit").
# Reading only these keeps the request count small: delivered shipments are most of a store's volume.
QUEUE_STATUSES = ("pre-transit", "in-transit", "out-for-delivery", "available-for-pickup",
                  "return-to-sender", "failure", "unknown", "error")
_shipment_cache = {}
_last_counts = {}


# Orders from before this day are left out of No Movement: carriers no longer show their tracking, so
# "no movement" cannot be checked (owner decision, 2026-12-22). A fixed date, not "last calendar year": on Jan 1
# a rolling rule would drop December's orders while they can still be tracked.
QUEUE_START = date(2026, 1, 1)
# An order can ship after New Year, and a shipment carries no order date. For labels made this soon
# after QUEUE_START the order itself is looked up. An older order shipped later than that stays in the
# queue: its label is recent enough to be judged like any other.
ORDER_CHECK_DAYS = 60
_order_dates = {}  # (client_id, order name) -> date placed; it never changes


def _tracking_status(raw):
    """A shipment's tracking status spelled like QUEUE_STATUSES, "unknown" when it has none, or None when the
    shipment, its tracker or its status isn't in the expected form (#132)."""
    value = text(field(obj(raw.get("tracker")), "status")) if isinstance(raw, dict) else BAD
    return None if value is BAD else (value or "unknown").strip().lower().replace("_", "-")


def _eastern_day(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(ZoneInfo("America/New_York")).date()
    except (ValueError, OverflowError):
        return None


def order_day(key, client_id, name):
    """The day an order was placed, or None when it can't be told for certain. GET only."""
    if (client_id, name) not in _order_dates:
        try:
            orders = _get(key, "/orders", {"search": name, "limit": 20, "page": 1})["data"]
        except SourceError:
            return None  # not remembered: tried again on the next refresh
        names = [number(field(obj(o), "name"), ORDER_LONGEST) if o is not None else BAD for o in orders]
        found = [o for o, theirs in zip(orders, names) if theirs == name]
        placed = first(text(found[0].get("orderDate")), text(found[0].get("createdAt"))) if len(found) == 1 else None
        if BAD in names or placed is BAD:
            return None  # an unreadable order could be a second match, and an unreadable date is not replaced (#132)
        day = _eastern_day(placed) if placed else None
        _order_dates[(client_id, name)] = day
    return _order_dates[(client_id, name)]


def before_queue_start(key, client_id, row):
    """True when the shipment or its order is known to be from before QUEUE_START, None when the order
    date is needed but can't be confirmed, else False. Only True leaves the queue."""
    label = _eastern_day(row["label_created_at"]) if row["label_created_at"] else None
    if label is None or label >= QUEUE_START + timedelta(days=ORDER_CHECK_DAYS):
        return False
    if label < QUEUE_START:
        return True
    # Never looked up for a shipment without a usable ID, or with an order number that can't be read (#132).
    placed = order_day(key, client_id, row["order_number"]) if row["order_number"] and row["ssk_id"] else None
    return None if placed is None else placed < QUEUE_START


def open_shipments(key, client_id, last_rows=()):
    """Queue rows for every shipment that is not delivered, oldest first. GET only.

    ShipSidekick ignores a date filter here (checked 2026-12-22: same rows and total with and without
    one), so none is sent. Oldest first is asked for so that a list cut off at MAX_PAGES should lose its
    newest shipments, not the longest-stalled ones. The order is not verified, so the page only says
    that some shipments are missing (#107).

    A shipment without a usable ID is kept as it came: never merged with another, reused or dropped, so the same one
    may be listed twice (#132). Copies with the same ID become one row that keeps the doubt of every copy.

    A row that is unchanged since `last_rows` is reused, so a refresh doesn't hold every row twice
    (staging has 512 MB)."""
    found, read, truncated, counts, rejected = {}, [], False, {}, []
    known = {row["ssk_id"]: row for row in last_rows if row["ssk_id"]}

    def reuse(row):
        old = known.get(row["ssk_id"])  # never an earlier row without an ID
        return old if old == row else row

    def fetch(state):
        def keep(page):
            # If ShipSidekick ignored the filter, other statuses would come back; refuse rather than show a partial queue.
            if any(_tracking_status(raw) != state for raw in page):
                raise SourceError("filter_ignored")
            return [(raw.get("id"), reuse(to_row(raw, client_id))) for raw in page]
        try:
            return get_all(key, "/shipments", {"trackingStatus": state, "sortOrder": "asc"}, keep)
        except SourceError as error:
            if error.status != 400:
                raise
            return None  # ShipSidekick does not accept this status word

    # The statuses are independent reads, so they run side by side: a busy store loads in seconds,
    # not one status after another. Any other failure still fails the whole store.
    with ThreadPoolExecutor(max_workers=STATUS_WORKERS) as pool:
        results = list(pool.map(fetch, QUEUE_STATUSES))
    for state, result in zip(QUEUE_STATUSES, results):
        if result is None:
            # The others still load, and the store is reported as incomplete (never as full coverage).
            counts[state] = "rejected"
            rejected.append(state)
            continue
        rows, cut = result
        counts[state] = len(rows)
        truncated = truncated or cut
        read.extend(rows)
    if all(value == "rejected" for value in counts.values()):
        raise SourceError("filter_ignored")
    unclear = ambiguous(sent for sent, row in read if row["ssk_id"])
    for position, (_, row) in enumerate(read):
        if row["ssk_id"] in unclear:  # a new row: the old one may still be in use from an earlier read
            row = {**row, "ssk_id": None, "unread": ("id", *row["unread"])}
        found.setdefault(row["ssk_id"] or position, []).append(row)  # a position is a number, so it never equals an ID
    return [combine(copies) for copies in found.values()], truncated, counts, rejected


def unread_summary(rows):
    """How many of a store's shipments could not be fully read, and what in them. No source text."""
    kinds = {kind for row in rows for kind in row["unread"]}
    return {"rows": sum(bool(row["unread"]) for row in rows), "kinds": [kind for kind in UNREAD if kind in kinds]}


def contents_proven(store):
    """False while an unreadable shipment could be another parcel of any order (#132)."""
    return not {"id", "order", "void"} & set((store.get("unread") or {}).get("kinds", ()))


def read_shipments(client_id):
    key = api_key(client_id)
    if not key:
        raise SourceError("not_configured")
    cache_key = (client_id, hashlib.sha256(key.encode()).hexdigest())
    with _lock:
        cached = _shipment_cache.get(cache_key)
        if cached and time.monotonic() - cached[0] < SHIPMENT_CACHE_SECONDS:
            return cached[1]
    everything, truncated, counts, rejected = open_shipments(key, client_id, cached[1]["rows"] if cached else ())
    checked = [(row, before_queue_start(key, client_id, row)) for row in everything]
    rows = [row for row, before in checked if not before]
    # Counts only (no shipment data), logged when they change so staging shows what each status filter returned.
    if _last_counts.get(client_id) != counts:
        _last_counts[client_id] = counts
        log.warning("ssk shipments client=%s counts=%s", client_id, counts)
    result = {"id": client_id, "rows": rows, "truncated": truncated, "skipped_statuses": rejected,
              "unread": unread_summary(everything),
              "left_out": len(everything) - len(rows), "order_date_unknown": sum(before is None for _, before in checked),
              "environment": "test" if base_url() == TEST else "production",
              "fetched_at": datetime.now(timezone.utc).isoformat()}
    with _lock:
        _shipment_cache[cache_key] = (time.monotonic(), result)
    return result


def read_shipment_stores(client_ids):
    """Each store separately; one failure never hides another store. Missing keys are not logged."""
    with ThreadPoolExecutor(max_workers=max(1, min(6, len(client_ids)))) as pool:
        futures = {cid: pool.submit(read_shipments, cid) for cid in client_ids}
        out = []
        for cid in client_ids:
            try:
                out.append(futures[cid].result())
            except SourceError as error:
                if error.code == "not_configured":
                    out.append({"id": cid, "error_code": "not_configured", "error": ERRORS["not_configured"]})
                else:
                    out.append(failure(cid, error.code, error.status))
            except Exception as error:
                log.warning("ssk shipments failed client=%s type=%s", cid, type(error).__name__)
                out.append({"id": cid, "error_code": "read_failed", "error": ERRORS["read_failed"]})
        return out


# ---- Background queue -------------------------------------------------------------------------
# The No Movement page never waits on ShipSidekick: stores are read in a background thread and the
# page gets the latest finished read of each store (or "loading" until the first one finishes).
# A request that waited for six stores could pass the web server's time limit and be killed.

_snapshots = {}   # client_id -> (finished monotonic time, store result or error dict)
_refreshing = set()


def _spawn(target, args):
    threading.Thread(target=target, args=args, daemon=True).start()


def _refresh_one(client_id):
    try:
        for store in read_shipment_stores([client_id]):
            with _lock:
                _snapshots[store["id"]] = (time.monotonic(), store)
    finally:
        with _lock:
            _refreshing.discard(client_id)


def _refresh(client_ids):
    """Publish each store as soon as its own read finishes, so a large store never holds back
    the others (after a restart every store is read again)."""
    with ThreadPoolExecutor(max_workers=max(1, min(6, len(client_ids)))) as pool:
        futures = [pool.submit(_refresh_one, cid) for cid in client_ids]
    for future in futures:
        future.result()  # an unexpected error still surfaces (the running marker is already cleared)


def queue_snapshot(client_ids):
    """Latest read of each store, never blocking. Stale or missing stores are refreshed in the
    background; a store with no finished read yet is returned as {"id", "loading": True}."""
    todo = []
    with _lock:
        for cid in client_ids:
            if not api_key(cid):
                continue
            snap = _snapshots.get(cid)
            if (snap is None or time.monotonic() - snap[0] >= REFRESH_SECONDS) and cid not in _refreshing:
                todo.append(cid)
        _refreshing.update(todo)
    if todo:
        _spawn(_refresh, (todo,))
    out = []
    with _lock:
        for cid in client_ids:
            if not api_key(cid):
                out.append({"id": cid, "error_code": "not_configured", "error": ERRORS["not_configured"]})
                continue
            snap = _snapshots.get(cid)
            out.append(snap[1] if snap else {"id": cid, "loading": True})
    return out


def read_store(client_id):
    key = api_key(client_id)
    if not key:
        raise SourceError("not_configured")
    cache_key = (client_id, hashlib.sha256(key.encode()).hexdigest())
    with _lock:
        cached = _cache.get(cache_key)
        if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
            return cached[1]
    levels, truncated = inventory_levels(key)
    result = {"id": client_id, "levels": levels, "truncated": truncated,
              "environment": "test" if base_url() == TEST else "production",
              "fetched_at": datetime.now(timezone.utc).isoformat()}
    with _lock:
        _cache[cache_key] = (time.monotonic(), result)
    return result


def failure(client_id, code, status=None):
    log.warning("ssk source failed client=%s code=%s status=%s", client_id, code, status)
    return {"id": client_id, "error_code": code, "error": ERRORS[code]}


def read_stores(client_ids):
    """Each store is read separately; one failure never hides another store."""
    with ThreadPoolExecutor(max_workers=max(1, min(6, len(client_ids)))) as pool:
        futures = {cid: pool.submit(read_store, cid) for cid in client_ids}
        out = []
        for cid in client_ids:
            try:
                out.append(futures[cid].result())
            except SourceError as error:
                out.append(failure(cid, error.code, error.status))
            except Exception as error:
                log.warning("ssk source failed client=%s type=%s", cid, type(error).__name__)
                out.append({"id": cid, "error_code": "read_failed", "error": ERRORS["read_failed"]})
        return out
