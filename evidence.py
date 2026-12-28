"""Issue #86 slice A: one client's per-SKU evidence, each source kept separate and labelled.

Read-only. Nothing is stored, written or sent, and no number is changed or combined.
- SOURCE_OBSERVED: what a source shows (Sheet Dashboard, ShipSidekick).
- PROVISIONAL_CALCULATION: the ledger's calculated balance, never verified physical stock here.
- Physical on-hand stays UNKNOWN in this slice: verifying it needs an independent reconciliation
  that is not built yet. Incoming units are listed, never added. Unknown is never zero.
"""
from __future__ import annotations

from ssk_check import unknown_note

OBSERVED, PROVISIONAL, UNAVAILABLE, UNKNOWN = "SOURCE_OBSERVED", "PROVISIONAL_CALCULATION", "UNAVAILABLE", "UNKNOWN"


def _unavailable(reason: str) -> dict:
    return {"state": UNAVAILABLE, "reason": reason}


def _source_error(result, name: str) -> str | None:
    if result is None:
        return f"{name} is not connected."
    if isinstance(result, dict) and (result.get("error") or result.get("error_code")):
        return f"{name} did not load: {result.get('error') or result.get('error_code')}"
    return None


MAPPING_NOTES = {
    "APPROVED": None,
    "PROPOSED": "SKU mapping is proposed, not approved by ShipMode; treat every match here as provisional.",
    "APPROVAL_RECORD_MISSING": "SKU mapping is marked approved, but no approval record is on file; treat it as provisional.",
}


def _when(value) -> str:
    return value or "unknown"


def combine(client_id: str, skus: list[str], labels: dict, compare: dict | None, sheet: dict | None,
            ssk_error: str | None, ledger: dict | None, incoming: dict | None, rule_status: str = "NONE") -> dict:
    """`compare` is ssk_check.compare() output (Sheet and ShipSidekick side by side per SKU).
    `ssk_error` names why ShipSidekick is unavailable (then `compare` holds Sheet values only)."""
    sheet_error = _source_error(sheet, "The Sheet Dashboard")
    ledger_error = _source_error(ledger, "The calculated balance")
    incoming_error = _source_error(incoming, "Incoming Stocks")
    if incoming is not None and not incoming_error and not incoming.get("available"):
        incoming_error = "This client's workbook has no Incoming Stocks tab."
    incoming_gap = None
    if not incoming_error:
        gaps = []
        if incoming.get("truncated"):
            gaps.append("the tab has more rows than were read")
        if incoming.get("unverified_lines"):
            gaps.append(f"{incoming['unverified_lines']} line(s) left out (no verified SKU or whole quantity)")
        if gaps:
            incoming_gap = "Incoming Stocks is incomplete: " + "; ".join(gaps) + "."
    mapping_note = MAPPING_NOTES.get(rule_status, f"SKU mapping status is {rule_status}; treat it as provisional.")
    mapping = {"status": rule_status, "provisional": rule_status != "APPROVED", "note": mapping_note}
    by_compare = {row["sku"]: row for row in (compare or {}).get("skus", [])}
    by_ledger = {row["sku"]: row for row in (ledger or {}).get("skus", [])} if not ledger_error else {}
    by_incoming = {row["sku"]: row["units"] for row in (incoming or {}).get("incoming_by_sku", [])} \
        if not incoming_error else {}
    report_status = (sheet or {}).get("report_status") if not sheet_error else None
    rows = []
    for sku in skus:
        row = by_compare.get(sku, {})
        issues = []
        if sheet_error:
            sheet_view = _unavailable(sheet_error)
        elif row.get("sheet_remaining") is None:
            sheet_view = _unavailable("No Sheet row is matched to this SKU.")
        else:
            sheet_view = {"state": OBSERVED, "remaining": row["sheet_remaining"], "as_of": _when(sheet.get("as_of")),
                          "read_at": _when(sheet.get("fetched_at")), "report_status": report_status}
            if str(report_status or "").upper() == "REVIEW":
                issues.append("The Sheet Dashboard is marked REVIEW; its values are not settled.")
        if ssk_error:
            ssk_view = _unavailable(ssk_error)
        elif not row.get("ssk"):
            ssk_view = _unavailable("Not found in ShipSidekick.")
        else:
            ssk_view = {"state": OBSERVED, **row["ssk"], "read_at": _when((compare or {}).get("fetched_at"))}
        if not sheet_error and not ssk_error:
            issues += [f"Sheet vs ShipSidekick: {note}" for note in row.get("notes", [])]
            if row.get("status") == "DIFFERENT":
                issues.append("The Sheet and ShipSidekick disagree; neither is treated as physical stock.")
        elif not ssk_error and (unknown := unknown_note(row.get("ssk"))):
            issues.append(unknown)  # true of ShipSidekick alone, so a failed Sheet must not hide it
        balance = by_ledger.get(sku)
        if ledger_error:
            calc_view, last_count = {**_unavailable(ledger_error), "value": None, "ledger_status": "INCOMPLETE",
                                     "required_through": (ledger or {}).get("required_through"),
                                     "proven_through": None}, None
        elif balance is None:
            calc_view, last_count = _unavailable("No calculated balance for this SKU."), None
        else:
            calc_view = {"state": PROVISIONAL, "value": balance.get("calculated"), "ledger_status": balance.get("status"),
                         "reasons": balance.get("reasons", []), "data_through": _when(ledger.get("data_through")),
                         "basis": balance.get("basis", "APPROVED"),
                         "calculated_through": balance.get("calculated_through"),
                         "required_through": balance.get("required_through"),
                         "proven_through": balance.get("proven_through"),
                         "read_at": _when(ledger.get("fetched_at"))}
            last_count = balance.get("baseline")
            issues += balance.get("reasons", [])
        if ledger is None:
            count_note = "Count records are not connected on this site"
        elif ledger_error and ledger.get("error_code") == "not_configured":
            count_note = "No count Sheet is set up for this store"
        elif ledger_error:
            count_note = "Count records could not be read"
        else:
            count_note = "No count record for this SKU" if balance is None else None
        estimate = (balance or {}).get("estimate") if not ledger_error else None
        if estimate and estimate.get("state") != "IN_USE":
            estimate = None
        if ledger_error:
            on_hand_reason = "Count records could not be read, so whether an approved count exists is unknown."
        elif estimate:
            on_hand_reason = "Only an estimate is on file (not an approved physical count)."
        elif balance is None:
            on_hand_reason = "No count record was returned for this SKU."
        elif last_count is None:
            on_hand_reason = "No approved physical count is on file."
        else:
            on_hand_reason = ("A count is on file, but verifying today's balance needs an independent "
                              "reconciliation that is not built yet.")
        if incoming_gap:
            issues.append(incoming_gap)
        if mapping_note:
            issues.insert(0, mapping_note)
        rows.append({"sku": sku, "mapping": mapping, "label": labels.get(sku, ""), "sheet": sheet_view, "ssk": ssk_view,
                     "last_count": last_count, "count_known": not ledger_error and balance is not None,
                     "count_note": count_note, "estimate": estimate,
                     "calculated": calc_view,
                     "incoming_verified_units": by_incoming.get(sku) if not incoming_error else None,
                     "incoming_note": incoming_error or ("Not added to on-hand. " + (incoming_gap or "")).strip(),
                     "incoming_read_at": None if incoming_error else _when(incoming.get("read_at")),
                     "physical_on_hand": {"state": UNKNOWN, "reason": on_hand_reason},
                     "issues": list(dict.fromkeys(issues))})
    return {"client_id": client_id, "skus": rows, "mapping": mapping,
            "sources": {"sheet": sheet_error or "loaded", "shipsidekick": ssk_error or "loaded",
                        "calculated": ledger_error or "loaded", "incoming": incoming_error or incoming_gap or "loaded"}}
