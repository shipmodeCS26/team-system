"""Issue #86 slice A: one client's per-SKU evidence, each source kept separate and labelled.

Read-only. Nothing is stored, written or sent, and no number is changed or combined.
- SOURCE_OBSERVED: what a source shows (Sheet Dashboard, ShipSidekick).
- PROVISIONAL_CALCULATION: the ledger's calculated balance, never verified physical stock here.
- Physical on-hand stays UNKNOWN in this slice: verifying it needs an independent reconciliation
  that is not built yet. Incoming units are listed, never added. Unknown is never zero.
"""
from __future__ import annotations

OBSERVED, PROVISIONAL, UNAVAILABLE, UNKNOWN = "SOURCE_OBSERVED", "PROVISIONAL_CALCULATION", "UNAVAILABLE", "UNKNOWN"


def _unavailable(reason: str) -> dict:
    return {"state": UNAVAILABLE, "reason": reason}


def _source_error(result, name: str) -> str | None:
    if result is None:
        return f"{name} is not connected."
    if isinstance(result, dict) and (result.get("error") or result.get("error_code")):
        return f"{name} did not load: {result.get('error') or result.get('error_code')}"
    return None


def combine(client_id: str, skus: list[str], labels: dict, compare: dict | None, sheet: dict | None,
            ssk_error: str | None, ledger: dict | None, incoming: dict | None) -> dict:
    """`compare` is ssk_check.compare() output (Sheet and ShipSidekick side by side per SKU).
    `ssk_error` names why ShipSidekick is unavailable (then `compare` holds Sheet values only)."""
    sheet_error = _source_error(sheet, "The Sheet Dashboard")
    ledger_error = _source_error(ledger, "The calculated balance")
    incoming_error = _source_error(incoming, "Incoming Stocks")
    if incoming is not None and not incoming_error and not incoming.get("available"):
        incoming_error = "This client's workbook has no Incoming Stocks tab."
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
            sheet_view = {"state": OBSERVED, "remaining": row["sheet_remaining"], "as_of": sheet.get("as_of"),
                          "read_at": sheet.get("fetched_at"), "report_status": report_status}
            if str(report_status or "").upper() == "REVIEW":
                issues.append("The Sheet Dashboard is marked REVIEW; its values are not settled.")
        if ssk_error:
            ssk_view = _unavailable(ssk_error)
        elif not row.get("ssk"):
            ssk_view = _unavailable("Not found in ShipSidekick.")
        else:
            ssk_view = {"state": OBSERVED, **row["ssk"], "read_at": (compare or {}).get("fetched_at")}
        if not sheet_error and not ssk_error:
            issues += [f"Sheet vs ShipSidekick: {note}" for note in row.get("notes", [])]
            if row.get("status") == "DIFFERENT":
                issues.append("The Sheet and ShipSidekick disagree; neither is treated as physical stock.")
        balance = by_ledger.get(sku)
        if ledger_error:
            calc_view, last_count = _unavailable(ledger_error), None
        elif balance is None:
            calc_view, last_count = _unavailable("No calculated balance for this SKU."), None
        else:
            calc_view = {"state": PROVISIONAL, "value": balance.get("calculated"), "ledger_status": balance.get("status"),
                         "reasons": balance.get("reasons", [])}
            last_count = balance.get("baseline")
            issues += balance.get("reasons", [])
        if last_count is None:
            on_hand_reason = "No approved physical count is on file."
        else:
            on_hand_reason = ("A count is on file, but verifying today's balance needs an independent "
                              "reconciliation that is not built yet.")
        rows.append({"sku": sku, "label": labels.get(sku, ""), "sheet": sheet_view, "ssk": ssk_view,
                     "last_count": last_count, "calculated": calc_view,
                     "incoming_verified_units": by_incoming.get(sku) if not incoming_error else None,
                     "incoming_note": "Not added to on-hand." if not incoming_error else incoming_error,
                     "physical_on_hand": {"state": UNKNOWN, "reason": on_hand_reason},
                     "issues": list(dict.fromkeys(issues))})
    return {"client_id": client_id, "skus": rows,
            "sources": {"sheet": sheet_error or "loaded", "shipsidekick": ssk_error or "loaded",
                        "calculated": ledger_error or "loaded", "incoming": incoming_error or "loaded"}}
