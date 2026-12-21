"""Issue #81: optional EOD diagnostic export and comparison.

What this is: a local export of the bounded inputs one EOD report was built from, so the same
calculation can be re-run later and compared. What it is NOT: proof that a report was sent, a saved
record (nothing is stored here), or tamper-proof evidence. The checksum is unkeyed and lives in the
user-held file, so it only catches accidental changes; anyone can rewrite payload and checksum
together. The durable, sent-report guarantee is Issue #82.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from datetime import datetime, timezone

import client_rules
import eod
from eod_check import check as eod_check
from eod_report import build_report

SCHEMA = "shipmode.eod-diagnostic/1"
# The verify request limit, kept under the app's 5 MiB request cap. freeze() refuses to offer a package
# that could not be sent back within it (Codex review on #87).
MAX_BYTES = 4 * 1024 * 1024
REQUEST_OVERHEAD = 1024  # the {"client_id": ..., "package": ...} wrapper
LABEL = ("Optional diagnostic export. Not an official or sent record; its checksum only catches "
         "accidental changes and does not prove who made the file or what was sent.")
# Only the Dashboard fields build_report and eod_check read. The Sheet link (it holds the private
# spreadsheet ID) and anything else the reader adds are left out.
SOURCE_KEYS = ("as_of", "report_status", "summary", "summary_labels", "action_list", "rows",
               "issue_rows", "may_continue", "warnings")
INCOMING_KEYS = ("available", "truncated", "shipments", "incoming_by_sku", "unverified_lines")
INPUT_KEYS = ("client_id", "client_name", "source", "shipments", "csv_name", "row_numbers", "columns",
              "missing_reason", "no_shipments_confirmed", "extra_reasons", "incoming", "incoming_error",
              "incoming_backdated")
PACKAGE_KEYS = ("schema", "label", "inputs", "rule_version", "rule_status", "code_version", "generated_at",
                "report_sha256", "checksum")
MATCH, CHANGED, CANNOT_REPRODUCE = "MATCH", "CHANGED", "CANNOT_REPRODUCE"


class PackageError(ValueError):
    """The package is missing, malformed or for another client. Never treated as a report."""


def code_version() -> str:
    return os.environ.get("RENDER_GIT_COMMIT", "").strip() or "unknown"


def _canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _checksum(package: dict) -> str:
    return hashlib.sha256(_canonical({k: v for k, v in package.items() if k != "checksum"})).hexdigest()


def _bounded_rows(rows):
    # The audit columns only, as the report itself reads them: never names or addresses.
    return None if rows is None else [{name: str(row.get(name) or "") for name in eod.REQUIRED_COLUMNS}
                                      for row in rows]


def _build(inputs: dict) -> dict:
    result = eod_check(inputs["client_id"], copy.deepcopy(inputs["source"]), copy.deepcopy(inputs["shipments"]),
                       csv_name=inputs["csv_name"], missing_reason=inputs["missing_reason"],
                       row_numbers=inputs["row_numbers"], columns=inputs["columns"],
                       no_shipments_confirmed=inputs["no_shipments_confirmed"])
    result["reasons"] += inputs["extra_reasons"]
    return build_report(inputs["client_id"], inputs["client_name"], copy.deepcopy(inputs["source"]), result,
                        copy.deepcopy(inputs["incoming"]), inputs["incoming_error"],
                        incoming_backdated=inputs["incoming_backdated"])


def freeze(client_id, client_name, source, shipments, *, csv_name="", row_numbers=None, columns=None,
           missing_reason="", no_shipments_confirmed=False, extra_reasons=(), incoming=None,
           incoming_error=None, incoming_backdated=False, report_text=None) -> dict:
    """The diagnostic package for one report, built from exactly the inputs given."""
    inputs = {
        "client_id": client_id, "client_name": client_name,
        "source": {key: copy.deepcopy(source.get(key)) for key in SOURCE_KEYS if key in source},
        "shipments": _bounded_rows(shipments), "csv_name": csv_name,
        "row_numbers": list(row_numbers) if row_numbers is not None else None,
        "columns": list(columns) if columns is not None else None,
        "missing_reason": missing_reason, "no_shipments_confirmed": bool(no_shipments_confirmed),
        "extra_reasons": list(extra_reasons),
        "incoming": None if incoming is None else {k: copy.deepcopy(incoming[k]) for k in INCOMING_KEYS if k in incoming},
        "incoming_error": incoming_error, "incoming_backdated": bool(incoming_backdated),
    }
    inputs = json.loads(_canonical(inputs))  # exactly what a downloaded file will hold
    text = _build(inputs)["text"]
    if report_text is not None and text != report_text:
        raise PackageError("The bounded inputs do not rebuild the report that was shown; no package was made.")
    rules = client_rules.package(client_id)
    package = {"schema": SCHEMA, "label": LABEL, "inputs": inputs,
               "rule_version": getattr(rules, "version", None) or "none",
               "rule_status": client_rules.approval_status(rules), "code_version": code_version(),
               "generated_at": datetime.now(timezone.utc).isoformat(), "report_sha256": _sha(text)}
    package["checksum"] = _checksum(package)
    if len(json.dumps({"client_id": client_id, "package": package}).encode()) + REQUEST_OVERHEAD > MAX_BYTES:
        raise PackageError("This report's inputs are too large to compare later, so no diagnostic package is offered.")
    return package


def _validate(package, client_id: str) -> dict:
    if not isinstance(package, dict):
        raise PackageError("No diagnostic package was provided.")
    if package.get("schema") != SCHEMA or set(package) != set(PACKAGE_KEYS):
        raise PackageError("This is not a ShipMode EOD diagnostic package.")
    inputs = package["inputs"]
    if not isinstance(inputs, dict) or set(inputs) != set(INPUT_KEYS):
        raise PackageError("The package inputs are malformed.")
    if inputs["client_id"] != client_id:
        raise PackageError("This package is for a different client.")
    shapes = (("source", dict), ("client_name", str), ("csv_name", str), ("missing_reason", str),
              ("extra_reasons", list), ("no_shipments_confirmed", bool), ("incoming_backdated", bool))
    if any(not isinstance(inputs[key], kind) for key, kind in shapes) or \
            not isinstance(inputs["shipments"], (list, type(None))) or \
            not isinstance(inputs["incoming"], (dict, type(None))) or \
            any(not isinstance(package[key], str) for key in PACKAGE_KEYS if key != "inputs"):
        raise PackageError("The package inputs are malformed.")
    if any(not isinstance(row, dict) or set(row) - set(eod.REQUIRED_COLUMNS) for row in inputs["shipments"] or []):
        raise PackageError("The package carries shipment columns it should not have.")
    return inputs


def verify(package, client_id: str) -> dict:
    """Compare a package with a re-run under the current code and rules. Reads nothing live."""
    inputs = _validate(package, client_id)
    result = {"label": LABEL, "authenticity": "not verified (an unkeyed checksum in a user-held file)",
              "reasons": []}
    if _checksum(package) != package["checksum"]:
        result["reasons"].append("The package was changed after export (its checksum no longer matches).")
        result["state"] = CHANGED
        return result
    rules = client_rules.package(client_id)
    now_rules, now_code = getattr(rules, "version", None) or "none", code_version()
    if package["rule_version"] != now_rules:
        result["reasons"].append(f"Client rules changed since export ({package['rule_version']} → {now_rules}).")
    if "unknown" in (package["code_version"], now_code):
        result["reasons"].append("The app version at export or now is unknown, so a same-code rerun can't be confirmed.")
    elif package["code_version"] != now_code:
        result["reasons"].append(f"App code changed since export ({package['code_version'][:12]} → {now_code[:12]}).")
    try:
        rerun = _sha(_build(inputs)["text"])
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise PackageError("The package inputs can't be re-run.") from error
    if result["reasons"]:
        result["state"] = CANNOT_REPRODUCE  # never MATCH without the original rules and code
        result["rerun_matches_text"] = rerun == package["report_sha256"]
        return result
    if rerun != package["report_sha256"]:
        result["reasons"].append("Re-running the same inputs with the same rules and code gives different text.")
        result["state"] = CHANGED
        return result
    result["state"] = MATCH
    return result
