"""Read-only Shopify Admin API adapter (Issue #12).

ShipMode never changes anything in a client's Shopify store. This is enforced
three ways:

1. Every GraphQL request goes through `_graphql`, which only sends documents
   from the fixed `READ_QUERIES` allowlist and refuses any document that
   contains a mutation or subscription, before anything leaves the server.
2. Before any data is read, the token's granted scopes are checked. A token
   holding any write scope is refused (`write_scope_granted`), so a store can
   only be connected with a read-only app.
3. The ShipMode app itself is created with read scopes only (docs/SHOPIFY_SETUP.md);
   Shopify rejects anything the token is not allowed to do.

The only other request is the OAuth client-credentials exchange, which
fetches a short-lived read token and changes nothing in the store.
Logs and responses never contain shop domains or credentials.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import requests

from source_values import BAD, field, flag, number, obj, stamp, text, token
from ssk_shipments import ORDER_LONGEST, TRACKING_LONGEST

API_VERSION = "2026-07"
SHOP_DOMAIN = re.compile(r"[a-z0-9][a-z0-9-]{0,98}\.myshopify\.com")
WRITE_OPERATION = re.compile(r"\b(mutation|subscription)\b", re.I)
PAGE_SIZE = 100
MAX_PAGES = 50  # 5,000 variants per store; more is reported as a warning, never silently dropped.
CURSOR_LONGEST, ORDER_ID_LONGEST = 4000, 200
CACHE_SECONDS = 300  # catalogs change rarely; the Inventory tab refreshes every minute
REQUIRED_SCOPES = ("read_products",)
# Needed by the next Shopify Issues (#13, #14). Missing ones are warnings here, not failures.
PLANNED_SCOPES = ("read_products", "read_inventory", "read_orders", "read_customers")

log = logging.getLogger(__name__)
_cache = {}
_tokens = {}
_lock = threading.Lock()

SCOPES_QUERY = "query ShipModeScopes { currentAppInstallation { accessScopes { handle } } }"
VARIANTS_QUERY = """query ShipModeVariants($after: String) {
  productVariants(first: %d, after: $after) {
    nodes { title sku requiresComponents product { title status } inventoryItem { tracked } }
    pageInfo { hasNextPage endCursor }
  }
}""" % PAGE_SIZE
ORDER_QUERY = """query ShipModeOrder($q: String!, $after: String) {
  orders(first: 25, query: $q, after: $after) {
    nodes {
      id name createdAt cancelledAt test displayFinancialStatus displayFulfillmentStatus
      lineItems(first: 30) { nodes { name sku quantity currentQuantity requiresShipping } pageInfo { hasNextPage } }
    }
    pageInfo { hasNextPage endCursor }
  }
}"""
# Shopify refuses a query whose requested cost is over 1,000 points: 25 orders x 30 lines is about 850.
# 25 x 100 lines (about 2,600) was refused outright. Longer orders are marked items_truncated.
ORDER_SEARCH_PAGES = 4  # 100 fuzzy candidates; more is reported as an incomplete search, never a unique match
# Separate reads: protected customer fields and fulfillment data need extra access. If either is
# refused, the order itself still shows ("address unavailable" / shipment count unknown).
ORDER_ADDRESS_QUERY = """query ShipModeOrderAddress($id: ID!) {
  order(id: $id) { shippingAddress { name address1 address2 city provinceCode zip countryCodeV2 } }
}"""
ORDER_FULFILLMENTS_QUERY = """query ShipModeOrderFulfillments($id: ID!) {
  order(id: $id) { fulfillments { status requiresShipping trackingInfo(first: 10) { number } } }
}"""
# #14: one client's orders created in a time window, newest first. Order names, dates, statuses and
# line items only: no customer, address, price or note fields are requested.
DAY_ORDERS_QUERY = """query ShipModeDayOrders($q: String!, $after: String) {
  orders(first: 25, query: $q, after: $after, sortKey: CREATED_AT, reverse: true) {
    nodes {
      name createdAt cancelledAt test displayFinancialStatus displayFulfillmentStatus
      lineItems(first: 30) { nodes { name sku quantity currentQuantity requiresShipping } pageInfo { hasNextPage } }
    }
    pageInfo { hasNextPage endCursor }
  }
}"""
DAY_ORDER_PAGES = 80  # 2,000 orders across the window; the chosen day is read first (newest first)
READ_QUERIES = frozenset({SCOPES_QUERY, VARIANTS_QUERY, ORDER_QUERY, ORDER_ADDRESS_QUERY, ORDER_FULFILLMENTS_QUERY,
                          DAY_ORDERS_QUERY})
# Merchants can customise order prefixes/suffixes, so any printable name is allowed; it is escaped
# inside the quoted search term. Control characters are refused.
ORDER_NAME = re.compile(r"[^\x00-\x1f\x7f]{1,100}")

# Shown to signed-in staff. Messages never include shop domains or credentials.
ERRORS = {
    "not_configured": "No Shopify store is mapped for this client in the private deployment settings.",
    "access_denied": "Shopify refused the credentials. Check the client's ShipMode app is installed and the token is current.",
    "missing_scope": "The ShipMode app is missing read access it needs (read_products). Ask the client to add it.",
    "write_scope_granted": "Refused: this Shopify token can make changes. ShipMode only connects with a read-only app.",
    "not_found": "Shopify store not found. Check the store domain in the private deployment settings.",
    "unavailable": "Shopify did not respond. Try again shortly.",
    "read_failed": "The Shopify store could not be read.",
    "unreadable": "Shopify sent something that could not be read exactly, so nothing from this read is shown (it could be wrong).",
    "throttled": "Shopify asked us to slow down. Try again shortly.",
    "order_scope": "The ShipMode app cannot read orders yet (needs read_orders; addresses also need Shopify protected customer data access).",
}


class SourceError(ValueError):
    def __init__(self, code, status=None):
        super().__init__(code)
        self.code = code
        self.status = status


class InvalidOrderName(Exception):
    """The order name cannot be searched safely; nothing is sent to Shopify."""


class ReadOnlyViolation(RuntimeError):
    """Raised before sending any Shopify request that is not an allowlisted read."""


def enabled():
    return os.getenv("SHOPIFY_ENABLED", "false").lower() == "true"


def store_config():
    """Private store domains and credentials come from the environment, never Git."""
    stores = json.loads(os.environ["SHOPIFY_STORES_JSON"])
    if not isinstance(stores, dict):
        raise ValueError("SHOPIFY_STORES_JSON must be an object.")
    return stores


def _valid_store(store):
    if not isinstance(store, dict) or not isinstance(store.get("shop"), str):
        return False
    if not SHOP_DOMAIN.fullmatch(store["shop"]):
        return False
    token = isinstance(store.get("token"), str) and store["token"]
    client = all(isinstance(store.get(k), str) and store[k] for k in ("client_id", "client_secret"))
    return bool(token or client)


def _store_key(client_id, store):
    raw = json.dumps([client_id, store.get("shop"), store.get("token"), store.get("client_id")])
    return hashlib.sha256(raw.encode()).hexdigest()


def _status_error(status):
    if status in (401, 423):
        return "access_denied"
    if status == 403:
        return "missing_scope"
    if status == 404:
        return "not_found"
    if status in (402, 429, 500, 502, 503, 504):
        return "unavailable"
    return "read_failed"


def _access_token(store):
    """A fixed admin token, or a short-lived token from the client-credentials grant."""
    if store.get("token"):
        return store["token"]
    key = (store["shop"], store["client_id"])
    with _lock:
        cached = _tokens.get(key)
        if cached and time.monotonic() < cached[0]:
            return cached[1]
    try:
        response = requests.post(f"https://{store['shop']}/admin/oauth/access_token",
                                 data={"grant_type": "client_credentials", "client_id": store["client_id"],
                                       "client_secret": store["client_secret"]}, timeout=15)
    except requests.RequestException:
        raise SourceError("unavailable")
    if response.status_code != 200:
        raise SourceError("access_denied" if response.status_code in (400, 401, 403) else _status_error(response.status_code),
                          response.status_code)
    body = response.json()
    token = body.get("access_token")
    if not isinstance(token, str) or not token:
        raise SourceError("access_denied")
    lifetime = body.get("expires_in") if isinstance(body.get("expires_in"), int) else 3600
    with _lock:
        _tokens[key] = (time.monotonic() + max(lifetime - 300, 60), token)
    return token


def _graphql(store, document, variables=None, retry=True):
    """The single path to the Shopify Admin API. Reads only."""
    if document not in READ_QUERIES or WRITE_OPERATION.search(document):
        raise ReadOnlyViolation("Only allowlisted Shopify read queries may be sent.")
    try:
        return _graphql_once(store, document, variables)
    except SourceError as error:
        # A client-credentials token can be revoked before it expires (e.g. after the client fixes
        # scopes and reinstalls). Drop the cached token and exchange again, once.
        if retry and error.code in ("access_denied", "missing_scope") and not store.get("token"):
            # Retry even if a concurrent request already evicted it: the next call exchanges or
            # reuses the fresh token.
            with _lock:
                _tokens.pop((store["shop"], store["client_id"]), None)
            return _graphql(store, document, variables, retry=False)
        raise


def _graphql_once(store, document, variables):
    if document not in READ_QUERIES or WRITE_OPERATION.search(document):
        raise ReadOnlyViolation("Only allowlisted Shopify read queries may be sent.")
    try:
        response = requests.post(f"https://{store['shop']}/admin/api/{API_VERSION}/graphql.json",
                                 json={"query": document, "variables": variables or {}},
                                 headers={"X-Shopify-Access-Token": _access_token(store)}, timeout=15)
    except requests.RequestException:
        raise SourceError("unavailable")
    if response.status_code != 200:
        raise SourceError(_status_error(response.status_code), response.status_code)
    try:
        body = response.json()
    except ValueError:
        body = None
    errors = _required(obj(body)).get("errors")
    if errors is not None and _rows(errors):
        # A malformed error is not a refusal of access, which would only hide the optional parts of an order.
        codes = {(_readable(text(field(obj(e.get("extensions")), "code"))) or "").upper() for e in errors}
        if "ACCESS_DENIED" in codes:
            raise SourceError("missing_scope")
        if "THROTTLED" in codes:
            raise SourceError("throttled")
        if "MAX_COST_EXCEEDED" in codes:
            raise SourceError("unavailable")
        raise SourceError("read_failed")
    return _required(obj(body.get("data")))


# One malformed value refuses the read: never "not found", "no access", an empty list or a complete answer (#132).
def _readable(value):
    if value is BAD:
        raise SourceError("unreadable")
    return value


def _required(value):
    if value is None:
        raise SourceError("unreadable")
    return _readable(value)


def _rows(value):
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise SourceError("unreadable")
    return value


def _page(data, name, used):
    """(one page's rows, the marker of the next page or None). `used` collects this read's markers."""
    connection = _required(obj(data.get(name)))
    rows, info = _rows(connection.get("nodes")), _required(obj(connection.get("pageInfo")))
    if not _required(flag(info.get("hasNextPage"))):
        return rows, None
    after = _required(token(info.get("endCursor"), CURSOR_LONGEST))
    if after in used:
        raise SourceError("unreadable")
    used.add(after)
    return rows, after


def granted_scopes(store):
    app = _readable(obj(_graphql(store, SCOPES_QUERY).get("currentAppInstallation")))
    if app is None:
        return []
    return sorted({_required(text(scope.get("handle"))) for scope in _rows(app.get("accessScopes"))})


def check_scopes(scopes):
    """Refuse write access outright; report missing read access."""
    if any("write" in scope for scope in scopes):
        raise SourceError("write_scope_granted")
    if any(scope not in scopes for scope in REQUIRED_SCOPES):
        raise SourceError("missing_scope")
    return [scope for scope in PLANNED_SCOPES if scope not in scopes]


def read_variants(store):
    variants, after, used = [], None, set()
    words = lambda value: (_readable(text(value)) or "").strip()
    for _ in range(MAX_PAGES):
        nodes, after = _page(_graphql(store, VARIANTS_QUERY, {"after": after}), "productVariants", used)
        for node in nodes:
            product = _readable(obj(node.get("product")))
            variants.append({
                "product": words(field(product, "title")),
                "variant": words(node.get("title")),
                "sku": words(node.get("sku")),
                "product_status": words(field(product, "status")).upper(),
                "tracked": bool(_readable(flag(field(obj(node.get("inventoryItem")), "tracked")))),
                "bundle": bool(_readable(flag(node.get("requiresComponents")))),
            })
        if after is None:
            return variants, False
    return variants, True


def read_catalog(client_id, store):
    """One client's catalog. Cached briefly; failures are never cached."""
    key = _store_key(client_id, store)
    with _lock:
        cached = _cache.get(key)
        if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
            return cached[1]
    missing = check_scopes(granted_scopes(store))
    variants, truncated = read_variants(store)
    result = {"id": client_id, "variants": variants, "truncated": truncated, "missing_scopes": missing,
              "fetched_at": datetime.now(timezone.utc).isoformat()}
    with _lock:
        _cache[key] = (time.monotonic(), result)
    return result


def failure(client_id, code, status=None):
    # Category and HTTP status only: URLs and headers carry the private shop domain and token.
    log.warning("shopify source failed client=%s code=%s status=%s", client_id, code, status)
    return {"id": client_id, "error_code": code, "error": ERRORS[code]}


def read_catalogs(client_ids):
    """Read each client's store independently so one failure never hides another client."""
    stores = store_config()
    with ThreadPoolExecutor(max_workers=max(1, min(6, len(client_ids)))) as pool:
        futures = {client_id: pool.submit(read_catalog, client_id, stores[client_id])
                   for client_id in client_ids if _valid_store(stores.get(client_id))}
        result = []
        for client_id in client_ids:
            if client_id not in futures:
                result.append(failure(client_id, "not_configured"))
                continue
            try:
                result.append(futures[client_id].result())
            except SourceError as error:
                result.append(failure(client_id, error.code, error.status))
            except Exception as error:
                log.warning("shopify source failed client=%s type=%s", client_id, type(error).__name__)
                result.append({"id": client_id, "error_code": "read_failed", "error": ERRORS["read_failed"]})
        return result


def _search_term(order_name):
    return 'name:"' + order_name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _optional(store, document, variables):
    """A read that may be refused for lack of extra access; the caller shows 'not available'."""
    try:
        return _graphql(store, document, variables, retry=False), None
    except SourceError as error:
        if error.code in ("missing_scope", "read_failed"):
            return None, error.code
        raise


def _whole(value):
    return type(value) is int and value >= 0  # not True, 1.0 or "1"


def _order_lines(connection):
    """(an order's shipping lines, whether any of its contents are not known). Checked before anything is left
    out or replaced, so a line that can't be read never disappears into a valid match (#127)."""
    connection = connection if isinstance(connection, dict) else {}
    nodes, page = connection.get("nodes"), connection.get("pageInfo")
    nodes = nodes if isinstance(nodes, list) else []
    items, incomplete = [], not nodes or not isinstance(page, dict) or page.get("hasNextPage") is not False
    for line in nodes:
        if not isinstance(line, dict):
            incomplete = True
            continue
        ships = flag(line.get("requiresShipping"))
        if ships is None or ships is BAD:
            incomplete = True  # it may or may not have been in the parcel: nothing of it is shown as known
            continue
        if not ships:
            continue  # gift cards, digital goods and tips never ship, so they can't be in a parcel
        name, sku, original, current = (line.get(key) for key in ("name", "sku", "quantity", "currentQuantity"))
        known = _whole(original) and _whole(current)
        if not known or not all(text is None or isinstance(text, str) for text in (name, sku)):
            incomplete = True
        # currentQuantity drops refunded/removed units; a line where it differs from the original
        # quantity can't tell us what physically shipped, so it is marked "changed" (comparison unverified).
        items.append({"name": name.strip() if isinstance(name, str) else "", "sku": sku.strip() if isinstance(sku, str) else "",
                      "qty": current if known else None, "changed": not known or current != original})
    return items, incomplete


# Every value Shopify documents for displayFulfillmentStatus in API_VERSION.
FULFILLMENT_STATUSES = frozenset({"FULFILLED", "IN_PROGRESS", "ON_HOLD", "OPEN", "PARTIALLY_FULFILLED", "PENDING_FULFILLMENT",
                                  "REQUEST_DECLINED", "RESTOCKED", "SCHEDULED", "UNFULFILLED"})


def _checked(node, with_id=True, counted=False):
    """An order's own fields, checked whether or not it is the one searched for (#132). `counted`: it goes into daily
    numbers, which need to know whether it is a test order and whether it was fulfilled."""
    if with_id:
        _required(token(node.get("id"), ORDER_ID_LONGEST))
    _required(number(node.get("name"), ORDER_LONGEST))
    for when in (_required(text(node.get("createdAt"))), _readable(text(node.get("cancelledAt")))):
        _readable(stamp(when))
        if when is not None and datetime.fromisoformat(when.strip().replace("Z", "+00:00")).tzinfo is None:
            raise SourceError("unreadable")  # without a zone it has no certain day
    test, state = _readable(flag(node.get("test"))), _readable(text(node.get("displayFulfillmentStatus"))) or ""
    if counted and (test is None or state not in FULFILLMENT_STATUSES):
        raise SourceError("unreadable")  # not known is never "a real order" or "not shipped yet"
    return {"name": number(node.get("name"), ORDER_LONGEST), "created_at": node.get("createdAt"),
            "cancelled_at": text(node.get("cancelledAt")),
            "financial": _readable(text(node.get("displayFinancialStatus"))) or "",
            "fulfillment": state}


def _search(store, order_name, sleep=None, counted=False):
    """([(order fields, lines as sent)] for one exact name, whether every candidate was read)."""
    found, after, used = [], None, set()
    for _ in range(ORDER_SEARCH_PAGES):
        nodes, after = _page(_paced(store, ORDER_QUERY, {"q": _search_term(order_name), "after": after}, sleep), "orders", used)
        found += [(_checked(node, counted=counted), node) for node in nodes]
        if after is None:
            break
    return [(order, node) for order, node in found if _name_key(order["name"]) == _name_key(order_name)], after is None


def _parcels(answer):
    """(how many fulfillments are parcels, their tracking numbers)."""
    count, numbers = 0, set()
    for row in _rows(_required(obj(answer.get("order"))).get("fulfillments")):
        state, ships = _required(text(row.get("status"))), _required(flag(row.get("requiresShipping")))
        tracking = {_readable(number(info.get("number"), TRACKING_LONGEST)) for info in _rows(row.get("trackingInfo"))} - {None}
        # Cancelled or failed attempts are not parcels; a replacement after one is still one shipment.
        # Digital-only fulfillments (requiresShipping false) are not parcels either.
        if state.upper() not in ("CANCELLED", "ERROR", "FAILURE") and ships:
            count, numbers = count + 1, numbers | tracking
    return count, sorted(numbers)


def _address(answer):
    address = _readable(obj(_required(obj(answer.get("order"))).get("shippingAddress")))
    if address is None:
        return None
    parts = {key: address.get(key) for key in ("name", "address1", "address2", "city", "provinceCode", "zip", "countryCodeV2")}
    for part in parts.values():
        _readable(text(part))
    return parts


def read_order(client_id, order_name):
    """One client's Shopify order by its exact name, read on demand (#13). Never cached: it carries
    the shipping address, which is returned to the signed-in browser and never stored or logged."""
    store = store_config().get(client_id)
    if not _valid_store(store):
        raise SourceError("not_configured")
    if not isinstance(order_name, str) or not ORDER_NAME.fullmatch(order_name.strip()):
        raise InvalidOrderName(order_name)
    order_name = order_name.strip()
    scopes = granted_scopes(store)
    check_scopes(scopes)  # refuses a token with write access before any order is read
    if "read_orders" not in scopes:
        raise SourceError("order_scope")
    matches, search_complete = _search(store, order_name)
    # Without read_all_orders Shopify only searches the last 60 days: an older order with the same
    # (customised) name could be the real one, so the address is shown only after a full search.
    complete = search_complete and "read_all_orders" in scopes
    orders = []
    for order, node in matches:
        items, incomplete = _order_lines(node.get("lineItems"))
        orders.append({
            **order, "items": items, "items_truncated": incomplete,
            "address": None, "address_visible": False, "address_withheld": False,
            "tracking_numbers": None, "fulfillment_count": None, "fulfillments_truncated": False,
        })
    # Extra reads only for a single confirmed match: never fan out over duplicate names.
    if len(orders) == 1 and search_complete:
        order, variables = orders[0], {"id": matches[0][1]["id"]}
        found, _ = _optional(store, ORDER_FULFILLMENTS_QUERY, variables)
        if found is not None:
            # Fulfillments without tracking still mean separate parcels.
            # Order.fulfillments takes no page argument in this API version, so the list is complete.
            order["fulfillment_count"], order["tracking_numbers"] = _parcels(found)
        if complete:
            # Address access is approved per field by Shopify (protected customer data), so ask;
            # a refusal simply leaves the address unavailable.
            found, _ = _optional(store, ORDER_ADDRESS_QUERY, variables)
            if found is not None:
                order["address"], order["address_visible"] = _address(found), True
        else:
            order["address_withheld"] = True
    return {"orders": orders, "complete": complete, "search_complete": search_complete}


def _window_term(start, end):
    """Shopify search for orders created in [start, end); both are timezone-aware datetimes."""
    fmt = lambda moment: moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"created_at:>='{fmt(start)}' created_at:<'{fmt(end)}'"


# Stands in for a line that can't be read exactly: every client's rules report it as an unknown item, so each
# number that depends on the order is withheld (#132). It never carries what Shopify sent.
UNREADABLE_LINE = {"name": "Item that can't be read exactly", "sku": "", "qty": None, "changed": False}


def _day_line(line):
    """One line for the daily comparison, or None for one that certainly never ships."""
    ships = flag(field(obj(line), "requiresShipping"))
    name, sku = (text(field(obj(line), key)) for key in ("name", "sku"))
    quantity, current = (field(obj(line), key) for key in ("quantity", "currentQuantity"))
    if ships is None or ships is BAD or name is BAD or sku is BAD or not _whole(quantity) or not (current is None or _whole(current)):
        return dict(UNREADABLE_LINE)
    if not ships:
        return None
    return {"name": (name or "").strip(), "sku": (sku or "").strip(), "qty": quantity,
            "changed": current is not None and current != quantity}


def _day_order(order, node):
    """An order for the daily comparison: no customer fields. The ordered quantity is kept; a
    refund or edit (currentQuantity differs) is flagged, never subtracted (#14)."""
    connection = obj(node.get("lineItems"))
    listed, more = field(connection, "nodes"), flag(field(obj(field(connection, "pageInfo")), "hasNextPage"))
    readable = isinstance(listed, list) and isinstance(more, bool)
    lines = [_day_line(line) for line in listed] if isinstance(listed, list) else []
    shipping = [line for line in lines if line is not None] + ([] if readable else [dict(UNREADABLE_LINE)])
    return {**order, "test": node.get("test") is True, "items": shipping,
            "items_truncated": not readable or more,
            # Gift cards and other digital-only orders never get a shipping label.
            "digital_only": bool(lines) and not shipping and not more}


THROTTLE_WAITS = (2, 4, 8, 16)


def _paced(store, document, variables, sleep=None):
    """Long reads pause and retry when Shopify's rate limit is reached, instead of failing."""
    sleep = sleep or time.sleep
    for wait in THROTTLE_WAITS:
        try:
            return _graphql(store, document, variables)
        except SourceError as error:
            if error.code != "throttled":
                raise
            sleep(wait)
    return _graphql(store, document, variables)


def read_day_orders(client_id, start, end, progress=None, sleep=None):
    """#14: one client's orders created in [start, end), read-only and without customer fields.
    Returns orders newest first, `complete` (the whole window was read) and `oldest_read`."""
    store = store_config().get(client_id)
    if not _valid_store(store):
        raise SourceError("not_configured")
    scopes = granted_scopes(store)
    check_scopes(scopes)  # refuses a token with write access before any order is read
    if "read_orders" not in scopes:
        raise SourceError("order_scope")
    orders, after, used, complete = [], None, set(), False
    for _ in range(DAY_ORDER_PAGES):
        nodes, after = _page(_paced(store, DAY_ORDERS_QUERY, {"q": _window_term(start, end), "after": after}, sleep), "orders", used)
        orders += [_day_order(_checked(node, with_id=False, counted=True), node) for node in nodes]
        if progress:
            progress(len(orders))
        if after is None:
            complete = True
            break
    return {"orders": orders, "complete": complete, "all_orders": "read_all_orders" in scopes,
            "oldest_read": orders[-1]["created_at"] if orders else None,
            "fetched_at": datetime.now(timezone.utc).isoformat()}


def _name_key(name):
    """'#1001' and '1001' are the same order name; internal spaces are kept (same as daily_orders)."""
    return str(name or "").strip().removeprefix("#").strip().lower()


def find_orders(client_id, names, sleep=None):
    """#14: look up shipped orders that were not in the day window, by exact name (no customer
    fields). Returns {name: {"orders": [...], "search_complete": bool}} and whether Shopify searched
    all orders (read_all_orders) or only its last 60 days."""
    store = store_config().get(client_id)
    if not _valid_store(store):
        raise SourceError("not_configured")
    scopes = granted_scopes(store)
    check_scopes(scopes)
    if "read_orders" not in scopes:
        raise SourceError("order_scope")
    found = {}
    for name in names:
        if not isinstance(name, str) or not ORDER_NAME.fullmatch(name.strip()):
            continue  # cannot be searched safely; left unchecked
        matches, search_complete = _search(store, name.strip(), sleep, counted=True)
        found[name] = {"orders": [_day_order(order, node) for order, node in matches], "search_complete": search_complete}
    return {"found": found, "all_orders": "read_all_orders" in scopes}
