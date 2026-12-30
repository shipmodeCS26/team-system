"""Deterministic inventory calculation (blueprint sections 5, 6, 16, 36).

Issue #111 step 1A: a balance from an approved count covers a fixed range, from the count to the end of
yesterday (New York). It is withheld (null, INCOMPLETE) unless every day in that range and every input was
read. A number that passes is REVIEW, never VERIFIED: nothing here reconciles it with a second source.

Calculated on hand = approved physical baseline
                     + approved receipts after the baseline
                     - EOD usage after the baseline
                     ± approved adjustments after the baseline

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


@dataclass
class Baseline:
    sku: str
    quantity: int
    day: date
    timing: str
    approved_by: str
    source: str
    conflict: str = ""     # why this count can't be relied on; "" when nothing contradicts it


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
    row: int | None = None  # the physical Sheet row

    @property
    def identity(self) -> str | None:
        return f"{self.source_tab}:{self.event_id}" if self.event_id else None


@dataclass
class SkuBalance:
    sku: str
    label: str
    baseline: Baseline | None
    usage: int | None = 0          # null whenever `calculated` is null
    receipts: int | None = 0
    adjustments: int | None = 0
    calculated: int | None = None
    status: str = "INCOMPLETE"
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)   # informational; never change the status
    basis: str = "APPROVED"                          # APPROVED or ESTIMATE
    estimate: Estimate | None = None                 # the estimate used, or the one an approved count superseded
    estimate_superseded: bool = False
    calculated_through: dict | None = None           # {"date", "moment"} the number actually covers
    required_through: dict | None = None             # the moment the balance has to reach
    proven_through: dict | None = None               # last day read without a gap; None = unknown


def applies_after(baseline: Baseline, day: date) -> bool:
    """Only activity after the baseline moment changes the balance."""
    return day > baseline.day if baseline.timing == AFTER else day >= baseline.day


NOT_RECONCILED = "Calculated from the Sheet only; not yet reconciled with a physical count or another source."


UNIDENTIFIED = ("Shipped items or quantities not identified on {} (see the EOD findings), so what this SKU used "
                "is unknown.")


def end_of_day(day: date) -> dict:
    return {"date": day.isoformat(), "moment": "end of day"}


def _dates(days: list[date]) -> str:
    return ", ".join(d.strftime("%m/%d") for d in days)


def _approved_row(row: SkuBalance, base: Baseline, eod_reports: dict, movements: list[Movement], zero_days: dict,
                  covered: set, sales_problems: dict, last: date | None, held: list[str]) -> None:
    """Fills a row that starts from an approved count. `last` is the last complete day. The number is
    withheld when `held` names a problem or when any day after the count can't be proven."""
    first = base.day if base.timing == BEFORE else base.day + timedelta(days=1)
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)] if last else []
    row.required_through = end_of_day(last) if days else {"date": base.day.isoformat(), "moment": "as counted"}

    missing, contradicted, unreadable, unidentified, review_days, proven = [], [], [], [], [], None
    for day in days:
        report = eod_reports.get(day)
        if sales_problems.get(day):
            unreadable += sales_problems[day]
        elif report and report.held:
            unidentified.append(day)
        elif report and day in zero_days and (report.orders or any(report.usage.values())):
            contradicted.append(day)
        elif day not in covered and day not in zero_days:
            missing.append(day)
        elif not (missing or contradicted or unreadable or unidentified):
            proven = day
        if report and not report.held:
            row.usage += report.usage.get(row.sku, 0)
            if report.needs_review:
                review_days.append(day)

    later, no_id = 0, []
    for move in movements:
        if move.sku != row.sku or not applies_after(base, move.day):
            continue
        if not days or move.day > last:
            later += 1
            continue
        if not move.event_id:
            no_id.append(f"{move.source_tab or move.kind.capitalize()} row {move.row or '?'} has no Record ID, so it "
                         "can't be shown that it is counted only once.")
        if move.kind == "RECEIPT":
            row.receipts += move.quantity
        else:
            row.adjustments += move.quantity
    if later:
        row.notes.append(f"{later} receipt/adjustment row(s) dated after the calculation's cutoff; not included yet.")

    held = held + no_id
    if not held:
        row.proven_through = (end_of_day(proven) if proven else None) if days else row.required_through
    if missing:
        held.append(f"No Daily Sales rows and no zero-activity confirmation for {_dates(missing)} "
                    "(zero orders or missing data: never assumed zero).")
    if contradicted:
        held.append(f"Confirmed as a zero-activity day, but Daily Sales has orders: {_dates(contradicted)}.")
    held += unreadable
    if unidentified:
        held.append(UNIDENTIFIED.format(_dates(unidentified)))
    if held:
        row.reasons += held
        return
    row.calculated = base.quantity + row.receipts - row.usage + row.adjustments
    row.calculated_through = row.required_through
    row.status = "REVIEW"
    row.reasons.append(NOT_RECONCILED)
    if row.calculated < 0:
        row.reasons.append(f"Calculated balance is {row.calculated}: a discrepancy to verify, "
                           "not a physical count.")
    if review_days:
        row.reasons.append(f"EOD audit needs review on {_dates(review_days[-5:])}.")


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
    first = est.day if est.timing == BEFORE else est.day + timedelta(days=1)
    last = (today - timedelta(days=1)) if today else data_through
    if today and est.day > today:
        held.append("The estimate's cutoff day is in the future.")
    if data_through is None or data_through < est.day:
        held.append("Daily Sales has no rows on or after the estimate's cutoff day, so nothing can be rolled forward.")
    missing = []
    if last is not None:
        day = first
        while day <= last:
            if day not in eod_reports and day not in zero_days:
                missing.append(day)
            day += timedelta(days=1)
    if missing:
        held.append("No Daily Sales rows and no zero-activity confirmation for " +
                    ", ".join(d.strftime("%m/%d") for d in missing[:10]) +
                    (f" and {len(missing) - 10} more day(s)" if len(missing) > 10 else "") +
                    " (zero orders or missing data: never assumed zero).")
    through = last if (last is not None and last >= first) else None
    row.calculated_through = ({"date": through.isoformat(), "moment": "end of day"} if through
                              else _snapshot_label(est.day, est.timing))
    review_days, unidentified = [], []
    for day, report in sorted(eod_reports.items()):
        if through is not None and applies_after(base, day) and day <= through:
            if report.held:
                unidentified.append(day)
                continue
            row.usage += report.usage.get(row.sku, 0)
            if report.needs_review:
                review_days.append(day)
    if unidentified:
        held.append(UNIDENTIFIED.format(_dates(unidentified)))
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
              zero_days: dict | None = None, today: date | None = None, covered: set | None = None,
              sales_problems: dict | None = None) -> dict:
    """Per-SKU balances for ONE client. Every input must already belong to this client.
    `today` (ET) bounds every calculation at the end of yesterday. `covered` holds the days with at least
    one of this client's own sales rows (default: every day reported); `sales_problems` names, per day,
    the sales rows that can't be read or matched."""
    source_errors = source_errors or []
    estimates = estimates or {}
    zero_days = zero_days or {}
    rule_status = approval_status(rules)
    movements, duplicates, collisions = dedupe(client_id, movements)
    days = sorted(eod_reports)
    data_through = days[-1] if days else None
    last = today - timedelta(days=1) if today else data_through
    covered = set(eod_reports) if covered is None else covered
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
        held = [*source_errors, *collisions.get(sku, [])]
        if base is None:
            row.reasons.append("No approved physical count. Balance is not calculated.")
        elif base.timing not in (AFTER, BEFORE):
            row.reasons.append(f"Count timing {base.timing!r} is unclear (before or after processing?).")
        else:
            if base.conflict:
                held.append(base.conflict)
            if sku not in rules.skus:
                held.append("Its sales can't be read, so the balance is withheld.")
            if last is None:
                held.append("There are no Daily Sales rows, so nothing can be calculated.")
            elif today and base.day > today:
                held.append(f"The count is dated in the future ({base.day}).")
            _approved_row(row, base, eod_reports, movements, zero_days, covered, sales_problems or {}, last, held)
            row.reasons += _rule_reasons(rule_status)
            results.append(row)
            continue
        row.reasons += held
        row.required_through = end_of_day(last) if last else None
        results.append(row)

    for row in results:
        if row.calculated is None:  # a withheld balance never leaves a partial total behind
            row.usage = row.receipts = row.adjustments = row.calculated_through = None

    return {
        "client_id": client_id,
        "rules_status": rule_status,
        "data_through": data_through.isoformat() if data_through else None,
        "source_errors": source_errors,
        "skus": results,
    }
