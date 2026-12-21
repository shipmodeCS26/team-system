"""Issue #85 B0: which receiving facts an Incoming Stocks row already shows, and which are missing.

Read-only and evidence only. Nothing here closes an inbound item, adds to on-hand or incoming totals,
or calls anything verified: SHEET_COMPLETE means complete on the Sheet, not checked. Verified
receiving evidence (photos, damaged units, who counted) is slice B and still blocked.
"""
from __future__ import annotations

from incoming import whole_units
from ledger_sources import parse_day

NONE, PARTIAL, BOX_SHORT, SHEET_COMPLETE = "NONE", "PARTIAL", "BOX_SHORT", "SHEET_COMPLETE"
NOT_VERIFIED = "Complete on the Sheet, not verified."
FIELDS = (("received_date", "received date"), ("boxes_received", "boxes received"),
          ("units_received", "units received"), ("where", "location"))


def assess(line: dict) -> dict:
    """{state, have, missing} for one Sheet row. A status word alone is never evidence."""
    have, missing = [], []
    values = {key: ("" if line.get(key) is None else str(line.get(key))).strip() for key in
              ("received_date", "boxes_received", "units_received", "where", "boxes_expected")}
    if not any(values[key] for key, _ in FIELDS):
        return {"state": NONE, "have": [], "missing": [label for _, label in FIELDS]}
    numbers = {}
    for key, label in FIELDS:
        value = values[key]
        if not value:
            missing.append(label)
        elif key == "received_date" and not parse_day(value):
            missing.append(label + " (unreadable)")
        elif key in ("boxes_received", "units_received"):
            number = whole_units(value)
            if number is None:
                missing.append(label + " (not a whole number)")
            else:
                numbers[key] = number
                have.append(label)
        else:
            have.append(label)
    expected = whole_units(values["boxes_expected"]) if values["boxes_expected"] else None
    if "boxes_received" in numbers and expected is not None and numbers["boxes_received"] < expected:
        return {"state": BOX_SHORT, "have": have, "missing": missing + [
            f"{expected - numbers['boxes_received']} of {expected} expected boxes not received"]}
    if "boxes_received" in numbers and expected is not None and numbers["boxes_received"] > expected:
        missing.append(f"{numbers['boxes_received']} boxes received but {expected} expected")
    if expected is None:
        missing.append("boxes expected" + (" (not a whole number)" if values["boxes_expected"] else ""))
    if missing:
        return {"state": PARTIAL, "have": have, "missing": missing}
    return {"state": SHEET_COMPLETE, "have": have, "missing": [], "note": NOT_VERIFIED}


def summarize(lines: list[dict]) -> dict:
    """One item's evidence: the weakest row decides, and each row's gaps are named by Sheet row."""
    rank = {NONE: 0, BOX_SHORT: 1, PARTIAL: 2, SHEET_COMPLETE: 3}
    rows = [(line.get("_row"), assess(line)) for line in lines]
    state = min((result["state"] for _, result in rows), key=rank.get, default=NONE)
    missing = [f"Row {row}: {', '.join(result['missing'])}" for row, result in rows if result["missing"]]
    summary = {"state": state, "missing": missing}
    if state == SHEET_COMPLETE:
        summary["note"] = NOT_VERIFIED
    return summary
