"""Read-only ShipSidekick API adapter (Issue #16).

ShipSidekick's API can also create orders, move inventory, create shipments
and archive products. ShipMode never does any of that: `_get` is the only path
to the API, it only issues GET requests, only to the fixed `READ_PATHS`, and
only to ShipSidekick's own production or test host. Anything else raises
`ReadOnlyViolation` before a request is sent.

Keys come from private settings. The shared `SSK_API_KEY_ALL` is the standard: when it is set it
is used for every store, naming the store on each request with the `X-SSK-Client` header. A
store's own `SSK_API_KEY_<CLIENT>` is only a fallback when the shared key is not set. Keys never
appear in logs or responses.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests

PRODUCTION = "https://www.shipsidekick.com/api/v1"
TEST = "https://test.shipsidekick.com/api/v1"
READ_PATHS = frozenset({"/inventory/levels", "/products", "/orders", "/shipments", "/purchase-orders"})
PAGE_SIZE = 100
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
    "not_configured": "No ShipSidekick API key is set for this store in the private deployment settings.",
    "access_denied": "ShipSidekick refused the API key for this store. Check the key is current.",
    "unavailable": "ShipSidekick did not respond. Try again shortly.",
    "read_failed": "The ShipSidekick data could not be read.",
    "filter_ignored": "ShipSidekick did not apply the tracking-status filter, so the queue was not loaded (it would be incomplete).",
}
QUANTITIES = ("available", "committed", "incoming", "reserved", "damaged", "quality_control", "safety_stock", "on_hand")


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


# The internal ID "nuerosmile" is a historical typo; the store is NeuroSmile, so a key saved under
# the correct spelling is found too.
KEY_ALIASES = {"nuerosmile": ("NEUROSMILE",)}


# The store name ShipSidekick expects in X-SSK-Client when the shared key is used.
STORE_SLUGS = {"nuerosmile": "neurosmile"}
STORE_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


class Credential(str):
    """An API key plus the store it is for. `store` is set only for the shared key, which needs
    the X-SSK-Client header; a fallback per-store key is sent without it."""
    store = None

    def __new__(cls, value, store=None):
        item = super().__new__(cls, value)
        item.store = store
        return item

    def __repr__(self):
        return "Credential(<hidden>)"


def store_slug(client_id):
    return STORE_SLUGS.get(client_id, client_id)


def api_key(client_id):
    """The shared key first (the standard for every store); a per-store key only if it is not set."""
    shared = os.getenv("SSK_API_KEY_ALL", "").strip()
    slug = store_slug(client_id)
    if shared and STORE_SLUG.fullmatch(slug):
        return Credential(shared, slug)
    names = (client_id.upper().replace("-", "_"),) + KEY_ALIASES.get(client_id, ())
    own = next((value for name in names if (value := os.getenv("SSK_API_KEY_" + name, "").strip())), "")
    return Credential(own) if own else ""


def _status_error(status):
    if status in (401, 403):
        return "access_denied"
    if status in (429, 500, 502, 503, 504):
        return "unavailable"
    return "read_failed"


def _get(key, path, params=None, method="GET"):
    """The single path to the ShipSidekick API. Reads only."""
    if method != "GET" or path not in READ_PATHS:
        raise ReadOnlyViolation("Only allowlisted ShipSidekick GET requests may be sent.")
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    store = getattr(key, "store", None)
    if store:
        headers["X-SSK-Client"] = store
    try:
        response = requests.get(base_url() + path, params=params or {}, timeout=20, headers=headers)
    except requests.RequestException:
        raise SourceError("unavailable")
    if response.status_code != 200:
        raise SourceError(_status_error(response.status_code), response.status_code)
    body = response.json()
    if not isinstance(body, dict) or not isinstance(body.get("data"), list):
        raise SourceError("read_failed")
    return body


def get_all(key, path, params=None):
    rows, truncated = [], False
    for page in range(1, MAX_PAGES + 1):
        body = _get(key, path, {**(params or {}), "limit": PAGE_SIZE, "page": page})
        rows.extend(body["data"])
        # Prefer ShipSidekick's own hasMore; fall back to "short page = last page" if it is absent.
        more = body["hasMore"] if isinstance(body.get("hasMore"), bool) else len(body["data"]) == PAGE_SIZE
        if not more:
            break
        if page == MAX_PAGES:
            truncated = True
    return rows, truncated


def _qty(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def inventory_levels(key):
    """Levels summed per variant SKU across warehouses. Only SKU, title and quantities are kept."""
    rows, truncated = get_all(key, "/inventory/levels")
    variants = {}
    for row in rows:
        variant = row.get("productVariant") or {}
        sku = str(variant.get("sku") or "").strip()
        title = str(variant.get("title") or "").strip()
        product = variant.get("product") if isinstance(variant.get("product"), dict) else {}
        name = str(product.get("name") or product.get("title") or "").strip()
        # One variant can sit in several warehouses (summed); two variants sharing a SKU stay separate.
        key_ = str(variant.get("id") or "") or f"sku:{sku.upper() or title}"
        bundle = any(isinstance(d, dict) and d.get("isBundle") is True for d in (product, variant, row))
        item = variants.setdefault(key_, {
            "sku": sku, "title": title, "product": name, "bundle": bundle,
            "aliases": sorted({str(a).strip() for a in variant.get("skuAliases") or [] if str(a).strip()}),
            **{q: 0 for q in QUANTITIES}, "locations": 0})
        item["available"] += _qty(row.get("availableQuantity"))
        item["committed"] += _qty(row.get("committedQuantity"))
        item["incoming"] += _qty(row.get("incomingQuantity"))
        item["reserved"] += _qty(row.get("reservedQuantity"))
        item["damaged"] += _qty(row.get("damagedQuantity"))
        item["quality_control"] += _qty(row.get("qualityControlQuantity"))
        item["safety_stock"] += _qty(row.get("safetyStockQuantity"))
        item["on_hand"] += _qty(row.get("onHandQuantity"))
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


def lookback_days():
    value = os.getenv("SSK_SHIPMENT_DAYS", "30").strip()
    return min(max(int(value), 1), 90) if value.isdigit() else 30


def _norm(value):
    return str(value or "unknown").strip().lower().replace("_", "-")


def open_shipments(key, days):
    """Shipments created in the last `days` days that are not delivered. GET only."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).date().isoformat()
    found, truncated, counts, rejected = {}, False, {}, []

    def fetch(state):
        try:
            return get_all(key, "/shipments", {"trackingStatus": state, "dateRange[from]": since})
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
        # If ShipSidekick ignored the filter, other statuses would come back; refuse rather than show a partial queue.
        if any(_norm((row.get("tracker") or {}).get("status") if isinstance(row, dict) else None) != state
               for row in rows):
            raise SourceError("filter_ignored")
        counts[state] = len(rows)
        truncated = truncated or cut
        for row in rows:
            found[str(row.get("id") or len(found))] = row
    if all(value == "rejected" for value in counts.values()):
        raise SourceError("filter_ignored")
    return list(found.values()), truncated, counts, rejected


def read_shipments(client_id, days):
    from ssk_shipments import to_row
    key = api_key(client_id)
    if not key:
        raise SourceError("not_configured")
    cache_key = (client_id, days, getattr(key, "store", None), hashlib.sha256(key.encode()).hexdigest())
    with _lock:
        cached = _shipment_cache.get(cache_key)
        if cached and time.monotonic() - cached[0] < SHIPMENT_CACHE_SECONDS:
            return cached[1]
    raw, truncated, counts, rejected = open_shipments(key, days)
    rows = [row for row in (to_row(s, client_id) for s in raw) if row]
    # Counts only (no shipment data), logged when they change so staging shows what each status filter returned.
    if _last_counts.get(client_id) != counts:
        _last_counts[client_id] = counts
        log.warning("ssk shipments client=%s days=%s counts=%s", client_id, days, counts)
    result = {"id": client_id, "rows": rows, "truncated": truncated, "skipped_statuses": rejected,
              "environment": "test" if base_url() == TEST else "production",
              "fetched_at": datetime.now(timezone.utc).isoformat()}
    with _lock:
        _shipment_cache[cache_key] = (time.monotonic(), result)
    return result


def read_shipment_stores(client_ids, days):
    """Each store with its own key; one failure never hides another store. Missing keys are not logged."""
    with ThreadPoolExecutor(max_workers=max(1, min(8, len(client_ids)))) as pool:
        futures = {cid: pool.submit(read_shipments, cid, days) for cid in client_ids}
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

_snapshots = {}   # (client_id, days) -> (finished monotonic time, store result or error dict)
_refreshing = set()


def _spawn(target, args):
    threading.Thread(target=target, args=args, daemon=True).start()


def _refresh(client_ids, days):
    try:
        for store in read_shipment_stores(client_ids, days):
            with _lock:
                _snapshots[(store["id"], days)] = (time.monotonic(), store)
    finally:
        with _lock:
            _refreshing.difference_update((cid, days) for cid in client_ids)


def queue_snapshot(client_ids, days):
    """Latest read of each store, never blocking. Stale or missing stores are refreshed in the
    background; a store with no finished read yet is returned as {"id", "loading": True}."""
    todo = []
    with _lock:
        for cid in client_ids:
            if not api_key(cid):
                continue
            snap = _snapshots.get((cid, days))
            if (snap is None or time.monotonic() - snap[0] >= REFRESH_SECONDS) and (cid, days) not in _refreshing:
                todo.append(cid)
        _refreshing.update((cid, days) for cid in todo)
    if todo:
        _spawn(_refresh, (todo, days))
    out = []
    with _lock:
        for cid in client_ids:
            if not api_key(cid):
                out.append({"id": cid, "error_code": "not_configured", "error": ERRORS["not_configured"]})
                continue
            snap = _snapshots.get((cid, days))
            out.append(snap[1] if snap else {"id": cid, "loading": True})
    return out


LABEL_MAX_PAGES = 600  # 60,000 labels: weeks of Fascial volume. More is reported, never silently cut.


def labels_since(key, since_utc):
    """Every shipment created at or after `since_utc`, newest first, as (created_at, voided, items).
    `items` is [(sku, quantity)]. GET only; stops at the first older shipment."""
    out, truncated = [], False
    for page in range(1, LABEL_MAX_PAGES + 1):
        body = _get(key, "/shipments", {"limit": PAGE_SIZE, "page": page, "sortOrder": "desc"})
        older = False
        for row in body["data"]:
            created = _parse_time((row or {}).get("createdAt"))
            if created is None:
                continue
            if created < since_utc:
                older = True
                break
            items = []
            for package in row.get("packages") or []:
                for line in (package or {}).get("lineItems") or []:
                    variant = (line or {}).get("productVariant") or {}
                    sku = str(variant.get("sku") or line.get("sku") or "").strip()
                    items.append((sku, _qty(line.get("quantity"))))
            out.append((created, bool(row.get("voidStatus")), items))
        more = body["hasMore"] if isinstance(body.get("hasMore"), bool) else len(body["data"]) == PAGE_SIZE
        if older or not more:
            break
        if page == LABEL_MAX_PAGES:
            truncated = True
    return out, truncated


def purchase_orders(key, max_pages=5):
    """Recent purchase orders, newest first: name, status, the latest receipt time and the ordered
    quantity per SKU. ShipSidekick does not return received quantities per line, so a partially
    received PO's quantity is unknown. GET only."""
    out = []
    for page in range(1, max_pages + 1):
        body = _get(key, "/purchase-orders", {"limit": PAGE_SIZE, "page": page, "sortOrder": "desc"})
        for po in body["data"]:
            receipts = [_parse_time(r.get("receivedDate") or r.get("createdAt"))
                        for r in (po.get("purchaseOrderReceipts") or []) if isinstance(r, dict)]
            receipts = [r for r in receipts if r]
            received = max(receipts) if receipts else _parse_time(po.get("receivedDate"))
            lines = []
            for line in po.get("lineItems") or []:
                sku = str(((line or {}).get("productVariant") or {}).get("sku") or "").strip()
                lines.append((sku, _qty(line.get("requestedQuantity"))))
            out.append({"name": str(po.get("name") or ""), "status": str(po.get("status") or ""),
                        "received_at": received, "lines": lines})
        more = body["hasMore"] if isinstance(body.get("hasMore"), bool) else len(body["data"]) == PAGE_SIZE
        if not more:
            break
    return out


def _parse_time(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def read_store(client_id):
    key = api_key(client_id)
    if not key:
        raise SourceError("not_configured")
    cache_key = (client_id, getattr(key, "store", None), hashlib.sha256(key.encode()).hexdigest())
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
    """Each store is read with its own key; one failure never hides another store."""
    with ThreadPoolExecutor(max_workers=max(1, min(8, len(client_ids)))) as pool:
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
