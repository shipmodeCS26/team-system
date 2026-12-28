"""ShipSidekick stock vs. client Sheet, per internal SKU (Issue #16).

Pure functions: uses only the client's own rule package to match SKUs and
never changes the ledger, the Sheet, or the rules. Which ShipSidekick number
should equal the Sheet's "Remaining" is an open business rule, so both
"available" and "available + committed" differences are reported.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict

import client_rules
from inventory import ERROR_VALUE
from ssk_source import QUANTITIES


def _int(value):
    """Whole-number Sheet balances only; fractions and text return None (never truncated)."""
    text = str(value or "").replace(",", "").strip()
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    try:
        number = float(text)
    except ValueError:
        return None
    return int(number) if number.is_integer() else None


def _names(quantities, test):
    return ", ".join(k.replace("_", " ") for k, value in quantities.items() if test(value))


def unknown_note(quantities):
    """Names the quantities ShipSidekick did not give for a record it did return, or None."""
    names = _names(quantities or {}, lambda v: v is None)
    return f"ShipSidekick gave no usable number for: {names}" if names else None


KIT_USED = "Used to split kits (see MUR003–MUR005)"


def _match(rules, product, variant, sku):
    if rules is None:
        return None
    return rules.shopify_match({"product": product, "variant": variant, "sku": sku})


def _split_kits(rules, by_sku, components):
    """The client's own kit split. An unknown quantity goes in as NaN, which stays NaN through the rules'
    arithmetic, and comes out as None. The rule module itself is not changed: its version is a hash of its source."""
    if not hasattr(rules, "decompose_stock"):
        return {}
    def known(level):
        return {k: math.nan if k in QUANTITIES and v is None else v for k, v in level.items()}
    derived = rules.decompose_stock({sku: [known(v) for v in found] for sku, found in by_sku.items()},
                                    [known(v) for v in components])
    for item in derived.values():
        if item["quantities"]:
            item["quantities"] = {k: None if v != v else v for k, v in item["quantities"].items()}
    return derived


def match_level(rules, level):
    """Internal SKU for one ShipSidekick variant: its SKU, then its aliases, then its name."""
    if level.get("bundle"):
        return {"sku": None, "how": "Bundle in ShipSidekick (isBundle): not matched to one SKU"}
    inconclusive = None
    for code in [level["sku"], *level["aliases"]]:
        if code:
            found = _match(rules, level["product"] or level["title"], level["title"] if level["product"] else "", code)
            if found and (found.get("sku") or found.get("covers")):
                return found
            inconclusive = inconclusive or found
    by_name = _match(rules, level["product"] or level["title"], level["title"] if level["product"] else "", "")
    if by_name and (by_name.get("sku") or by_name.get("covers")):
        return by_name
    # A "needs review" answer from the rules is kept rather than dropping to "not in rules".
    return inconclusive or by_name


def match_sheet_row(rules, product):
    if rules is None:
        return None
    named = getattr(rules, "sheet_names", {}).get(product.replace("*", "").strip().lower())
    if named:
        return named
    found = _match(rules, product, "", "")
    if found and found.get("sku"):
        return found["sku"]
    if found:
        return None
    wanted = product.strip().lower()
    return next((sku for sku, label in rules.labels.items() if label.strip().lower() == wanted), None)


def _usable_as_of(value):
    """A Sheet date must be present, contain a digit, and not be a formula error or pending value."""
    text = str(value or "").strip()
    return bool(text) and any(c.isdigit() for c in text) and not ERROR_VALUE.search(text)


def compare(client_id, levels, sheet, truncated=False):
    """`sheet` is a Dashboard read result from inventory.read_dashboards, or None/an error dict."""
    rules = client_rules.package(client_id)
    by_sku, unmatched, components = defaultdict(list), [], []
    for level in levels:
        found = match_level(rules, level)
        if found and found.get("sku"):
            by_sku[found["sku"]].append(level)
        elif found:
            components.append({**level, "note": found["how"], "covers": found.get("covers")})
        else:
            unmatched.append(level)

    sheet_ok = isinstance(sheet, dict) and "rows" in sheet
    sheet_rows, sheet_unmatched = defaultdict(list), []
    for row in (sheet or {}).get("rows", []) if sheet_ok else []:
        sku = match_sheet_row(rules, row["product"])
        (sheet_rows[sku].append(row) if sku else sheet_unmatched.append(row["product"]))

    derived = _split_kits(rules, by_sku, components)

    out = []
    for sku in (rules.skus if rules else ()):
        ssk, rows = by_sku.get(sku, []), sheet_rows.get(sku, [])
        notes, basis = [], ""
        if truncated:
            notes.append("ShipSidekick inventory list was cut off; not reconciled")
        if sheet_ok and not _usable_as_of(sheet.get("as_of")):
            notes.append("Sheet has no usable as-of date; not reconciled")
        if sheet_ok and sheet.get("may_continue"):
            notes.append("Sheet may list more products past its last read row; not reconciled")
        sheet_value = None
        if not sheet_ok:
            notes.append("Sheet not loaded")
        elif len(rows) == 1:
            sheet_value = _int(rows[0]["remaining"])
            if sheet_value is None:
                notes.append(f"Sheet value is not a whole number: {rows[0]['remaining']}")
        elif len(rows) > 1:
            notes.append("Several Sheet rows match this SKU; not compared")
        else:
            notes.append("No Sheet row matches this SKU")
        quantities, ssk_skus = None, [v["sku"] for v in ssk]
        if sku in derived:
            item = derived[sku]
            quantities, ssk_skus, basis = item["quantities"], item["sources"], item["basis"]
            if item.get("review"):
                notes.append(item["review"])
            elif negative := _names(quantities, lambda v: v is not None and v < 0):
                notes.append(f"Negative after splitting kits ({negative}): fewer parts than Teflon tapes")
        elif len(ssk) == 1:
            quantities = {k: ssk[0][k] for k in ("available", "committed", "incoming", "damaged",
                                                  "reserved", "quality_control")}
            if negative := _names(quantities, lambda v: v is not None and v < 0):
                notes.append(f"Negative ShipSidekick quantity ({negative})")
        elif len(ssk) > 1:
            notes.append("Several ShipSidekick SKUs match (" + ", ".join(v["sku"] or v["title"] for v in ssk)
                         + "); not added together")
        else:
            notes.append("Not found in ShipSidekick")
        if unknown := unknown_note(quantities):
            notes.insert(0, unknown)  # first: the evidence page shows only the first few
        diffs = {"vs_available": None, "vs_available_committed": None}
        if quantities and sheet_value is not None:
            available, committed = quantities["available"], quantities["committed"]
            if available is not None:
                diffs["vs_available"] = available - sheet_value
                if committed is not None:
                    diffs["vs_available_committed"] = available + committed - sheet_value
        if not notes and list(diffs.values()).count(0) == 1:
            # Which ShipSidekick number the Sheet should equal is undecided (#16), so a match on one
            # basis only is not a reconciliation.
            notes.append("Matches on one basis only (available vs on hand is undecided)")
        status = ("REVIEW" if notes else
                  "MATCH" if all(d == 0 for d in diffs.values()) else "DIFFERENT")
        out.append({"sku": sku, "label": rules.labels.get(sku, ""), "ssk_skus": ssk_skus, "basis": basis,
                    "sheet_product": rows[0]["product"] if len(rows) == 1 else "",
                    "sheet_remaining": sheet_value, "ssk": quantities, **diffs,
                    "status": status, "notes": notes})

    sku_counts = Counter(v["sku"].upper() for v in levels if v["sku"])
    duplicates = sorted({v["sku"] for v in levels if v["sku"] and sku_counts[v["sku"].upper()] > 1})
    return {
        "client_id": client_id,
        "rule_status": client_rules.approval_status(rules),
        "skus": out,
        "unmatched_ssk": [{"sku": v["sku"], "title": v["title"], "product": v["product"],
                           "available": v["available"], "committed": v["committed"]} for v in unmatched],
        "components": [{"sku": v["sku"], "title": v["title"], "available": v["available"],
                        "note": KIT_USED if derived and v.get("covers") and not any(
                            d.get("review") for d in derived.values()) else v["note"]}
                       for v in components],
        "unmatched_sheet": sheet_unmatched,
        "blank_skus": sum(1 for v in levels if not v["sku"]),
        "duplicate_skus": duplicates,
        "sheet_as_of": sheet.get("as_of", "") if sheet_ok else "",
        "sheet_error": "" if sheet_ok else (sheet or {}).get("error", "Google Sheets is not connected."),
    }
