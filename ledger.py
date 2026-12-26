"""Deterministic inventory calculation (blueprint sections 5, 6, 16, 36).

Calculated on hand = approved physical baseline
                     + approved receipts after the baseline
                     - EOD usage after the baseline
                     ± approved adjustments after the baseline

Every day from the count through yesterday must have Daily Sales rows or a named zero-activity
confirmation; otherwise the number is withheld. No balance is VERIFIED yet: that also needs a
comparison with ShipSidekick at the same cutoff, which is not built (NOT_RECONCILED).

Nothing here is written anywhere. Missing inputs produce INCOMPLETE, never a
guessed number. Negative results are kept and flagged, never raised to zero.

Issue #86 slice E: a SKU with no approved count may start from a private ESTIMATE
(off unless enabled). An estimate row returns a number only when every receipt and
adjustment after it is tied to a source event that cannot already be in the estimate,
and every day from the snapshot through yesterday has Daily Sales rows or a named
zero-activity confirmation. It is never VERIFIED. An approved count always replaces it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from client_rules import approval_status

AFTER = "after_processing"    # e.g. a closing count: that day's orders are already reflected
BEFORE = "before_processing"  # e.g. an opening count: that day's orders still need subtracting
NOT_RECONCILED = ("Not yet compared with ShipSidekick stock at the same cutoff, so this balance is calculated, "
                  "not verified.")


@dataclass
class Baseline:
    sku: str
    quantity: int
    day: date
    timing: str
    approved_by: str
    source: str


@dataclass
class Estimate:
    """A private, labelled starting balance for a SKU with no approved count (slice E)."""
    sku: str
    quantity: int | None
    day: date | None
    timing: str
    aligned: str
    aligned_checked_by: str
    source: str
    set_by: str
    included_receipts: frozenset = frozenset()   # "<source tab>:<event id>"
    receipts_reviewed_by: str = ""
    problem: str = ""                             # why the entry was rejected; "" when usable


@dataclass
class Movement:
    sku: str
    quantity: int          # signed: receipts positive, adjustments either way
    day: date
    kind: str              # RECEIPT or ADJUSTMENT
    approved_by: str
    reference: str = ""    # PO / tracking text: never used as an identity
    event_id: str = ""     # the source row's Record ID
    source_tab: str = ""

    @property
    def identity(self) -> str | None:
        return f"{self.source_tab}:{self.event_id}" if self.event_id else None


@dataclass
class SkuBalance:
    sku: str
    label: str
    baseline: Baseline | None
    usage: int = 0
    receipts: int = 0
    adjustments: int = 0
    calculated: int | None = None
    status: str = "INCOMPLETE"
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)   # informational; never change the status
    basis: str = "APPROVED"                          # APPROVED or ESTIMATE
    estimate: Estimate | None = None                 # the estimate used, or the one an approved count superseded
    estimate_superseded: bool = False
    calculated_through: dict | None = None           # {"date", "moment"} the number actually covers


def applies_after(baseline: Baseline, day: date) -> bool:
    """Only activity after the baseline moment changes the balance."""
    return day > baseline.day if baseline.timing == AFTER else day >= baseline.day


def _rule_reasons(rule_status: str) -> list[str]:
    if rule_status == "APPROVAL_RECORD_MISSING":
        return ["Client rules are marked approved, but no approval record "
                "(approver, date, version) is on file."]
    if rule_status != "APPROVED":
        return ["Client rules are proposed, not yet approved by ShipMode."]
    return []


def dedupe(client_id: str, movements: list[Movement]) -> tuple[list[Movement], dict[str, list[str]], dict[str, list[str]]]:
    """Scoped event identity (client, SKU, kind, source tab, Record ID). An exact duplicate counts once;
    the same identity with a different quantity or date is a collision: both rows are kept and listed,
    and that SKU is held. A shared PO/tracking reference is never an identity. Returns the movements to
    use, duplicate notes per SKU and collision reasons per SKU."""
    seen: dict[tuple, Movement] = {}
    kept, duplicates, collisions = [], {}, {}
    for move in movements:
        if not move.event_id:
            kept.append(move)
            continue
        key = (client_id, move.sku, move.kind, move.source_tab, move.event_id)
        first = seen.get(key)
        if first is None:
            seen[key] = move
            kept.append(move)
        elif (first.quantity, first.day) == (move.quantity, move.day):
            duplicates.setdefault(move.sku, []).append(
                f"{move.identity} appears more than once with the same quantity and date; counted once.")
        else:
            kept.append(move)
            collisions.setdefault(move.sku, []).append(
                f"{move.identity} appears twice with different values ({first.quantity} on {first.day}, "
                f"{move.quantity} on {move.day}); both rows are kept and the balance is held until it is resolved.")
    return kept, duplicates, collisions


def _snapshot_label(day: date, timing: str) -> dict:
    return {"date": day.isoformat(), "moment": "start of day" if timing == BEFORE else "end of day"}


def _coverage(day: date, timing: str, eod_reports: dict, zero_days: dict, today: date | None,
              data_through: date | None) -> tuple[date | None, list[date]]:
    """The last full day a balance starting here can cover (None: only the start itself), and every
    day on the way with neither Daily Sales rows nor a zero-activity confirmation."""
    first = day if timing == BEFORE else day + timedelta(days=1)
    last = (today - timedelta(days=1)) if today else data_through
    if last is None or last < first:
        return None, []
    days = (first + timedelta(days=i) for i in range((last - first).days + 1))
    return last, [d for d in days if d not in eod_reports and d not in zero_days]


def _missing_reason(missing: list[date]) -> str:
    return ("No Daily Sales rows and no zero-activity confirmation for " +
            ", ".join(d.strftime("%m/%d") for d in missing[:10]) +
            (f" and {len(missing) - 10} more day(s)" if len(missing) > 10 else "") +
            " (zero orders or missing data: never assumed zero).")


def _estimate_row(row: SkuBalance, est: Estimate, eod_reports: dict, movements: list[Movement],
                  zero_days: dict, today: date | None, data_through: date | None) -> None:
    """Fills an estimate-based row. Any unresolved input withholds the number (INCOMPLETE)."""
    row.basis, row.estimate = "ESTIMATE", est
    if est.problem:
        row.reasons.append(f"Estimate entry rejected: {est.problem}")
        return
    base = Baseline(est.sku, est.quantity, est.day, est.timing, "", est.source)
    row.baseline = base
    held = []
    if today and est.day > today:
        held.append("The estimate's cutoff day is in the future.")
    if data_through is None or data_through < est.day:
        held.append("Daily Sales has no rows on or after the estimate's cutoff day, so nothing can be rolled forward.")
    through, missing = _coverage(est.day, est.timing, eod_reports, zero_days, today, data_through)
    if missing:
        held.append(_missing_reason(missing))
    row.calculated_through = ({"date": through.isoformat(), "moment": "end of day"} if through
                              else _snapshot_label(est.day, est.timing))
    review_days = []
    for day, report in sorted(eod_reports.items()):
        if through is not None and applies_after(base, day) and day <= through:
            row.usage += report.usage.get(row.sku, 0)
            if report.needs_review:
                review_days.append(day)
    for move in movements:
        if move.sku != row.sku:
            continue
        identity = move.identity
        if move.kind == "RECEIPT" and identity and identity in est.included_receipts:
            row.notes.append(f"{identity} is listed as already included in the estimate; not added again.")
            continue
        if not move.approved_by:
            row.notes.append(f"{identity or move.kind.lower()} has no approver; left out.")
            continue
        if not identity:
            held.append(f"A {move.kind.lower()} dated {move.day} has no Record ID, so it can't be shown "
                        "that the estimate doesn't already include it.")
            continue
        if not applies_after(base, move.day):
            held.append(f"{identity} ({move.day}) is on or before the estimate snapshot and is not listed as "
                        "included: it may already be in the estimate.")
            continue
        if through is None or move.day > through:
            row.notes.append(f"{identity} ({move.day}) is after the calculation through-date; not included yet.")
            continue
        if move.kind == "RECEIPT":
            row.receipts += move.quantity
        else:
            row.adjustments += move.quantity
    if review_days:
        row.reasons.append("EOD audit needs review on " +
                           ", ".join(d.strftime("%m/%d") for d in review_days[-5:]) + ".")
    if held:
        row.reasons += held
        row.usage = row.receipts = row.adjustments = 0
        return
    row.calculated = est.quantity + row.receipts - row.usage + row.adjustments
    row.notes.append(f"Starting balance is an estimate ({est.source}, set by {est.set_by}), "
                     "not an approved count.")
    if row.calculated < 0:
        row.reasons.append(f"Calculated balance is {row.calculated}: a discrepancy to verify, "
                           "not a physical count.")


def calculate(client_id: str, rules, eod_reports: dict, baselines: dict[str, Baseline],
              movements: list[Movement], source_errors: list[str] | None = None,
              estimates: dict[str, Estimate] | None = None, estimates_enabled: bool = False,
              zero_days: dict | None = None, today: date | None = None) -> dict:
    """Per-SKU balances for ONE client. Every input must already belong to this client.
    `today` (ET) bounds every calculation at the end of yesterday."""
    source_errors = source_errors or []
    estimates = estimates or {}
    zero_days = zero_days or {}
    rule_status = approval_status(rules)
    movements, duplicates, collisions = dedupe(client_id, movements)
    days = sorted(eod_reports)
    data_through = days[-1] if days else None
    skus = list(dict.fromkeys([*rules.skus, *baselines]))
    results = []
    for sku in skus:
        base = baselines.get(sku)
        est = estimates.get(sku)
        row = SkuBalance(sku=sku, label=rules.labels.get(sku, sku), baseline=base)
        row.notes += duplicates.get(sku, [])
        if duplicates.get(sku):
            row.reasons.append("A duplicated source row was counted once; check the ledger tab.")
        if sku not in rules.skus:
            row.reasons.append("No ShipSidekick product mapping for this SKU; its sales cannot be counted.")
        if base is None and est is not None and estimates_enabled:
            _estimate_row(row, est, eod_reports, movements, zero_days, today, data_through)
            row.reasons += collisions.get(sku, [])
            if source_errors:
                row.reasons.append("Ledger sources have problems (missing or unreadable tabs or rows), so "
                                   "receipts and adjustments after the estimate can't be classified.")
            if collisions.get(sku) or source_errors:
                row.calculated = None
                row.usage = row.receipts = row.adjustments = 0
            row.reasons += _rule_reasons(rule_status)
            if row.calculated is None:
                row.status = "INCOMPLETE"
            else:
                row.status = "REVIEW" if (row.reasons or source_errors) else "ESTIMATE"
            results.append(row)
            continue
        if est is not None:
            row.estimate = est
            if base is not None:
                row.estimate_superseded = True
                row.notes.append("An approved count is on file, so the estimate is not used.")
            else:
                row.notes.append("An estimate entry exists but estimates are turned off; it is not used.")
        if base is None:
            row.reasons.append("No approved physical count. Balance is not calculated.")
            results.append(row)
            continue
        if base.timing not in (AFTER, BEFORE):
            row.reasons.append(f"Count timing {base.timing!r} is unclear (before or after processing?).")
            results.append(row)
            continue

        through, missing = _coverage(base.day, base.timing, eod_reports, zero_days, today, data_through)
        held = []
        if today and base.day > today:
            held.append("The count's date is in the future.")
        if today is None and (data_through is None or data_through < base.day):
            held.append("Daily Sales has no rows on or after the count, so nothing can be rolled forward.")
        if missing:
            held.append(_missing_reason(missing))
        if held:
            row.reasons += held + collisions.get(sku, [])
            results.append(row)
            continue
        row.calculated_through = ({"date": through.isoformat(), "moment": "end of day"} if through
                                  else _snapshot_label(base.day, base.timing))

        review_days = []
        for day, report in sorted(eod_reports.items()):
            if through is not None and applies_after(base, day) and day <= through:
                row.usage += report.usage.get(sku, 0)
                if report.needs_review:
                    review_days.append(day)
        no_id = 0
        for move in movements:
            if move.sku != sku or not applies_after(base, move.day):
                continue
            if through is None or move.day > through:
                row.notes.append(f"{move.identity or move.kind.lower()} ({move.day}) is after the calculation "
                                 "through-date; not included yet.")
                continue
            if not move.event_id:
                no_id += 1
            if move.kind == "RECEIPT":
                row.receipts += move.quantity
            else:
                row.adjustments += move.quantity

        if collisions.get(sku):
            row.reasons += collisions[sku]
            row.usage = row.receipts = row.adjustments = 0
            results.append(row)
            continue
        row.calculated = base.quantity + row.receipts - row.usage + row.adjustments
        if no_id:
            row.reasons.append(f"{no_id} receipt/adjustment row(s) after the count have no Record ID, so a "
                               "repeated row can't be detected.")
        if row.calculated < 0:
            row.reasons.append(f"Calculated balance is {row.calculated}: a discrepancy to verify, "
                               "not a physical count.")
        if review_days:
            row.reasons.append("EOD audit needs review on " +
                               ", ".join(d.strftime("%m/%d") for d in review_days[-5:]) + ".")
        row.reasons += _rule_reasons(rule_status)
        row.reasons.append(NOT_RECONCILED)
        row.status = "REVIEW"
        results.append(row)

    return {
        "client_id": client_id,
        "rules_status": rule_status,
        "data_through": data_through.isoformat() if data_through else None,
        "source_errors": source_errors,
        "skus": results,
    }
