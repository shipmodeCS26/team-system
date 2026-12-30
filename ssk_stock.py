"""Proven stock snapshot from ShipSidekick for one client (Issue #16, Slice 1).

Shows ShipSidekick's own quantities per internal SKU, or no numbers and the reason. It is ShipSidekick's record,
never a physical count: every result is provisional and never VERIFIED. It changes no balance, report, Sheet or
usage source and stores nothing on disk.

Off unless SSK_STOCK_ENABLED, SSK_STOCK_KEY and SSK_STOCK_SCOPE (one client id) are all set. It never uses the
main key or any setting, gate or result of the one-day comparison (ssk_compare.py), and the reverse.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone

import client_rules
import registry
import ssk_check
import ssk_reader
import ssk_source
from ssk_reader import POSSIBLE_CAP, Held, identifier

# The clients whose live lists were read once and reviewed (Issue #16). For any other client a run reports which
# checks and fields passed and no number. Every later run must still pass every check itself. This is code, not a
# setting, and it is not the comparison's gate.
REVIEWED_CLIENTS = frozenset({"muravai"})

MAX_REQUESTS = 20  # per run, all three lists together

# Each quantity is independent: none is calculated from, renamed as or added to another.
QUANTITIES = {"on_hand": "onHandQuantity", "available": "availableQuantity", "committed": "committedQuantity",
              "reserved": "reservedQuantity", "damaged": "damagedQuantity", "safety_stock": "safetyStockQuantity",
              "quality_control": "qualityControlQuantity", "incoming": "incomingQuantity"}
CHECKS = ("store", "complete", "identity", "links", "kit_labels")

INCOMPLETE, UNKNOWN, REVIEW, READ = "INCOMPLETE", "UNKNOWN", "REVIEW", "READ"

REASONS = {
    "budget": f"The run reached its limit of {MAX_REQUESTS} requests before everything was read.",
    "throttled": "ShipSidekick asked for fewer requests, so the run stopped.",
    "refused": "ShipSidekick refused the key for this store.",
    "rejected": "ShipSidekick did not accept the request.",
    "unavailable": "ShipSidekick did not answer.",
    "unreadable": "ShipSidekick sent an answer that could not be read.",
    "paging": "The pages, totals and records do not agree, so a list can't be shown to be complete.",
    "capped": f"A total is exactly {POSSIBLE_CAP:,}, which may be a limit and not the real total.",
    "bad_id": "A record has no usable ID.",
    "id_conflict": "The same record came back with different details.",
    "malformed": "A record is missing a part this check needs.",
    "no_store": "ShipSidekick's client list does not name this store exactly once.",
    "wrong_store": "A record belongs to another store, or does not say which store it belongs to.",
    "link": "Stock, items and products do not point to each other correctly.",
    "empty_products": "ShipSidekick returned no products, so stock can't be checked.",
    "empty_stock": "ShipSidekick returned no stock rows. That does not prove there is no stock.",
    "not_reviewed": "ShipSidekick's live behaviour has not been reviewed for this client yet, so no numbers are shown.",
    "failed": "The check stopped unexpectedly.",
    "not_approved": "SKU mapping not approved.",
    "unmatched": "ShipSidekick items do not match one SKU in this client's rules. Their stock is not shown.",
    "absent": "No ShipSidekick item matches this SKU. That does not prove there is no stock.",
    "several": "Several ShipSidekick items match this SKU, so they are not added together.",
    "ambiguous": "An item's codes point to more than one SKU.",
    "pending": "An item has a code with an open question in this client's rules, so it and any SKU it points to are held.",
    "unreadable_item": "An item's codes or name could not be read, so it and any SKU it may belong to are held.",
    "kit_part": "This SKU depends on kit parts in the client's rules, which this check does not work out.",
    "not_listed": "The item is not in ShipSidekick's product list, so it can't be checked.",
    "kit_unknown": "ShipSidekick does not say whether this item is a kit.",
    "kit": "ShipSidekick marks this item as a kit. It is not added to any other item.",
    "negative": "ShipSidekick shows a negative quantity.",
    "quantity": "ShipSidekick gave no usable number for at least one quantity.",
}
# Which check a problem disproves. Any other problem leaves the unfinished checks UNKNOWN.
DISPROVES = {"no_store": "store", "wrong_store": "store", "paging": "complete", "capped": "complete",
             "bad_id": "identity", "id_conflict": "identity", "link": "links"}
# Counted once per ShipSidekick item or stock row. Every other note is counted once per internal SKU.
PER_ITEM = {"not_listed", "kit_unknown", "quantity", "pending", "unreadable_item", "ambiguous"}

REFUSALS = {
    "off": (503, "The ShipSidekick stock check is switched off."),
    "client": (400, "Choose one client."),
    "not_allowed": (403, "The private settings do not allow this client."),
    "test_store": (503, "ShipSidekick is set to its test environment, so nothing was read."),
    "no_store": (409, "This client's ShipSidekick store name has not been checked."),
    "no_key": (503, "The stock check key is not set."),
    "no_rules": (409, "No SKU rules are defined for this client yet."),
    "busy": (409, "Another ShipSidekick check is still running."),
    "wait": (429, "Wait ten minutes between two ShipSidekick checks."),
    "not_started": (503, "The stock check could not be started."),
}


class Refused(Exception):
    """The run was not started, and ShipSidekick was not read."""

    def __init__(self, code):
        super().__init__(REFUSALS[code][1])
        self.code, self.status = code, REFUSALS[code][0]


# --- What may run ---------------------------------------------------------------------------------------------

_SALT = secrets.token_bytes(32)


@dataclass(frozen=True)
class Job:
    client_id: str
    slug: str
    rules: object = field(repr=False)
    rules_status: str
    rules_version: str
    key: str = field(repr=False)
    basis: str = field(repr=False)  # opaque: changes when the client, key, rules or their approval change


def prepare(client_id) -> Job:
    """Checks a request against the private settings, or raises Refused. Reads nothing."""
    if os.getenv("SSK_STOCK_ENABLED", "").strip().lower() != "true":
        raise Refused("off")
    client = registry.get(client_id)
    if client is None:
        raise Refused("client")
    if os.getenv("SSK_STOCK_SCOPE", "").split() != [client_id]:
        raise Refused("not_allowed")
    if ssk_source.base_url() != ssk_source.PRODUCTION:
        raise Refused("test_store")
    slug = ssk_source.store_slug(client_id)
    if not client.shared_ssk or not slug:  # the registry says whether the store name was checked; never a guess
        raise Refused("no_store")
    key = ssk_source.StoreKey(os.getenv("SSK_STOCK_KEY", "").strip())
    if not key:
        raise Refused("no_key")
    key.store = slug
    rules = client_rules.package(client_id)
    if rules is None:
        raise Refused("no_rules")
    status, version = client_rules.approval_status(rules), str(getattr(rules, "version", None) or "not recorded")
    basis = hmac.new(_SALT, "\0".join((client_id, slug, str(key), status, version)).encode(), hashlib.sha256).hexdigest()
    return Job(client_id, slug, rules, status, version, key, basis)


# --- Reading ShipSidekick -------------------------------------------------------------------------------------

def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Reader(ssk_reader.Reader):
    """`window` runs from the first request really sent to the end of the last one, also when the run stops."""

    def __init__(self, key):
        super().__init__(key, MAX_REQUESTS)
        self.window = None

    def get(self, path, params, key=None) -> dict:
        sent, begun = self.sent, _stamp()
        try:
            return super().get(path, params, key)
        finally:
            if self.sent > sent:
                self.window = {"from": self.window["from"] if self.window else begun, "to": _stamp()}


def reader(job: Job) -> Reader:
    return Reader(job.key)


def _needed(value) -> str:
    found = identifier(value)
    if found is None:
        raise Held("bad_id")
    return found


def _own_id(read, job: Job) -> str:
    """The organisation ID of the one client entry with this store's slug. Asked without a store header, and only
    whether an entry is this store's is kept from it."""
    entries = read.all("/clients", {}, lambda raw: raw.get("slug") == job.slug, key=ssk_source.StoreKey(job.key))
    mine = [identity for identity, ours in entries.items() if ours]
    if len(mine) != 1:
        raise Held("no_store")
    return mine[0]


def _product(raw: dict, organisation: str, job: Job) -> tuple:
    """(kit label: True, False or None when ShipSidekick gave neither, the label as sent, its variant IDs)."""
    if raw.get("organizationId") != organisation or raw.get("organizationSlug") != job.slug:
        raise Held("wrong_store")
    variants = raw.get("productVariants")
    if not isinstance(variants, list) or not all(isinstance(v, dict) for v in variants):
        raise Held("malformed")
    if any(_needed(v.get("productId")) != raw["id"] for v in variants):
        raise Held("link")
    kit = raw.get("isBundle")
    return (kit if type(kit) is bool else None, repr(kit), frozenset(_needed(v.get("id")) for v in variants))


@dataclass(frozen=True)
class Level:
    variant: str
    product: str
    warehouse: str
    codes: tuple         # (SKU, aliases, title, product name), with only the parts that can be read
    readable: bool       # False when any of those has the wrong type
    amounts: tuple       # one per QUANTITIES; None is unknown
    source: str = field(repr=False)  # digests of the source fields used, so a repeat with other details is a conflict
    label: str = field(repr=False)


def _digest(*values) -> str:
    return hashlib.sha256(repr(values).encode()).hexdigest()


def _codes(variant: dict) -> tuple[tuple, bool]:
    """((SKU, aliases, title, product name), whether every one of them could be read). Absent text is empty."""
    aliases, product = variant.get("skuAliases"), variant.get("product")
    aliases, product = [] if aliases is None else aliases, {} if product is None else product
    readable = isinstance(aliases, list) and isinstance(product, dict)
    aliases, product = aliases if isinstance(aliases, list) else [], product if isinstance(product, dict) else {}
    texts = ["" if v is None else v for v in (variant.get("sku"), variant.get("title"), product.get("name"))]
    readable = readable and all(isinstance(v, str) for v in (*texts, *aliases))
    sku, title, name = (v.strip() if isinstance(v, str) else "" for v in texts)
    return (sku, tuple(sorted({a.strip() for a in aliases if isinstance(a, str) and a.strip()})), title, name), readable


def _level(raw: dict, organisation: str) -> Level:
    if raw.get("organizationId") != organisation:
        raise Held("wrong_store")
    variant = raw.get("productVariant")
    if not isinstance(variant, dict):
        raise Held("malformed")
    ids = _needed(variant.get("id")), _needed(variant.get("productId")), _needed(raw.get("warehouseId"))
    amounts = [raw.get(name) for name in QUANTITIES.values()]
    product = variant.get("product")
    label = _digest(variant.get("sku"), variant.get("skuAliases"), variant.get("title"),
                    product.get("name") if isinstance(product, dict) else product)
    return Level(*ids, *_codes(variant), tuple(a if type(a) is int else None for a in amounts), _digest(ids, label, amounts), label)


def _link(products: dict, levels: dict) -> list[tuple]:
    """Joins stock to products by ID only: [(why it is held or None, its levels)], one per ShipSidekick item."""
    owner, items, places = {}, {}, set()
    for product, (_, _, variants) in products.items():
        for variant in variants:
            if owner.setdefault(variant, product) != product:
                raise Held("link")
    for level in levels.values():
        found = items.setdefault(level.variant, [])
        if found and found[0].label != level.label:
            raise Held("id_conflict")
        if (owner.get(level.variant, level.product) != level.product or (found and found[0].product != level.product)
                or (level.variant, level.warehouse) in places):
            raise Held("link")
        places.add((level.variant, level.warehouse))
        found.append(level)

    def why(variant):
        if variant not in owner:
            return "not_listed"
        return {None: "kit_unknown", True: "kit", False: None}[products[owner[variant]][0]]
    return [(why(variant), found) for variant, found in items.items()]


def _proof(items, levels) -> tuple[dict, Counter]:
    """What the finished lists prove, and safe counts of what they do not. A check is PASS only when every stock
    item passed it; an item outside the product list leaves its kit label unknown."""
    why = Counter(held for held, _ in items)
    counts = Counter({code: why[code] for code in ("not_listed", "kit_unknown") if why[code]})
    missing = sum(None in level.amounts for level in levels.values())
    if missing:
        counts["quantity"] = missing
    return {**dict.fromkeys(CHECKS, "PASS"), "links": "FAIL" if why["not_listed"] else "PASS",
            "kit_labels": "FAIL" if why["kit_unknown"] else UNKNOWN if why["not_listed"] else "PASS"}, counts


# --- From ShipSidekick items to internal SKUs -------------------------------------------------------------------

def _meaning(rules, level: Level) -> tuple[set, set]:
    """(the internal SKUs an item's codes and name point to, why it may not be used), by the client's rules only.
    A held item still names its SKUs, so they are held with it."""
    sku, aliases, title, name = level.codes
    codes, item = [code for code in (sku, *aliases) if code], {"sku": sku, "aliases": list(aliases), "title": title, "product": name}
    found = [ssk_check.match_level(rules, item)]
    found += [ssk_check.match_level(rules, {**item, "sku": code, "aliases": []}) for code in codes]
    skus = {match["sku"] for match in found if match and match.get("sku")}
    # A code the rules list as an open question is never settled by another code of the same item.
    pending = any(code.upper() in getattr(rules, "pending", {}) for code in codes)
    return skus, {why for why, true in (("pending", pending), ("unreadable_item", not level.readable),
                                        ("ambiguous", len(skus) > 1)) if true}


def _kit_skus(rules) -> set:
    """Every SKU the client's rules work out from kit parts, whatever this run returned: a part that is absent or
    can't be recognised is not a proven zero. Only the SKU names are asked for; the split is never used."""
    if not hasattr(rules, "decompose_stock"):
        return set()
    return set(rules.decompose_stock({}, [{"covers": sku} for sku in rules.skus]))


def _rows(rules, items) -> tuple[list, Counter]:
    """One row per internal SKU with ShipSidekick's quantities, or None and the reason, and every reason counted."""
    matched, holds, reasons = defaultdict(list), defaultdict(set), Counter()
    for held, levels in items:
        skus, why = _meaning(rules, levels[0])
        reasons.update(why or ([] if skus else ["unmatched"]))
        for sku in skus:
            holds[sku] |= why
            matched[sku].append((held, levels))
    kits, rows = _kit_skus(rules), []
    for sku in rules.skus:
        found, amounts = matched[sku], None
        if sku in kits:
            notes = ["kit_part"]
        elif holds[sku]:
            notes = sorted(holds[sku])
        elif not found:
            notes = ["absent"]
        elif len(found) > 1:
            notes = ["several"]
        elif found[0][0] in ("not_listed", "kit_unknown"):
            notes = [found[0][0]]
        else:
            held, levels = found[0]
            columns = list(zip(*(level.amounts for level in levels)))
            amounts = {name: None if None in column else sum(column) for name, column in zip(QUANTITIES, columns)}
            values = [a for column in columns for a in column]
            notes = [code for code, true in (("kit", held == "kit"), ("quantity", None in values),
                                             ("negative", any(a is not None and a < 0 for a in values))) if true]
        reasons.update(code for code in notes if code not in PER_ITEM)
        rows.append({"sku": sku, "label": rules.labels.get(sku, ""), "quantities": amounts, "notes": notes})
    return rows, reasons


# --- One run --------------------------------------------------------------------------------------------------

def _result(job: Job, status: str, reasons, read: Reader, checks=None, fields=None, **more) -> dict:
    return {"client_id": job.client_id, "status": status, "provisional": True,
            "reasons": [{"code": code, "count": count, "text": REASONS[code]} for code, count in sorted(dict(reasons).items())],
            "rules_status": job.rules_status, "rules_version": job.rules_version, "requests": read.sent, "read": read.window,
            "checks": checks or dict.fromkeys(CHECKS, UNKNOWN), "fields": fields or dict.fromkeys(QUANTITIES, UNKNOWN), **more}


def snapshot(job: Job, read: Reader) -> dict:
    """One run. Numbers are returned only when the store, the lists and the item's links are proven."""
    try:
        organisation = _own_id(read, job)
        products = read.all("/products", {"includeChildOrgs": "false", "includeArchived": "true"},
                            lambda raw: _product(raw, organisation, job))
        if not products:
            raise Held("empty_products")
        levels = read.all("/inventory/levels", {"childInventory": "false"}, lambda raw: _level(raw, organisation))
        if not levels:
            raise Held("empty_stock")
        items = _link(products, levels)
    except Held as held:
        checks = dict.fromkeys(CHECKS, UNKNOWN)
        if held.code in DISPROVES:
            checks[DISPROVES[held.code]] = "FAIL"
        return _result(job, UNKNOWN if held.code.startswith("empty_") else INCOMPLETE, {held.code: 1}, read, checks)
    checks, reasons = _proof(items, levels)
    fields = {name: "FAIL" if any(level.amounts[i] is None for level in levels.values()) else "PASS" for i, name in enumerate(QUANTITIES)}
    if job.client_id not in REVIEWED_CLIENTS:
        return _result(job, UNKNOWN, {**reasons, "not_reviewed": 1}, read, checks, fields)
    rows, found = _rows(job.rules, items)
    reasons.update(found)
    if job.rules_status != "APPROVED":
        reasons["not_approved"] = 1
    return _result(job, REVIEW if reasons else READ, reasons, read, checks, fields, skus=rows)


runs = ssk_reader.Runs("stock check")


def reset():
    """For tests: forget the kept result and the last start."""
    ssk_reader.reset()
    runs.forget()


def start(job: Job):
    """Starts a run in the background, or raises Refused. The previous result is forgotten first."""
    read = reader(job)
    try:
        runs.start(job.basis, lambda: snapshot(job, read), lambda: _result(job, INCOMPLETE, {"failed": 1}, read))
    except ssk_reader.NotStarted as error:
        raise Refused(error.code) from None


def view(job: Job) -> dict:
    """What is known about exactly this client, key and rule version. Never reads ShipSidekick."""
    state = runs.kept()
    if state is None or state["job"] != job.basis:
        return {"state": "none", "client_id": job.client_id}
    if state["result"] is None:
        return {"state": "running", "client_id": job.client_id}
    return {"state": "done", "client_id": job.client_id, "result": state["result"], "expires_in": state["expires_in"]}
