"""Client rule packages. One package per client; packages never share state.

Rule resolution order (blueprint section 7): global rules (eod.py, ledger.py)
→ client package (here) → SKU mapping. A package marked PROPOSED can produce
numbers, but the ledger never marks them VERIFIED until the package is
APPROVED by ShipMode.
"""
from __future__ import annotations

import re

import eod
import muravai_rules
import rule_approvals
import rule_version
from eod import OrderResult, parse_items

CODE_IN_PARENS = re.compile(r"\(([^()]+)\)\s*$")


class AliasRules:
    """Single-product clients: each ShipSidekick product code maps to one internal SKU,
    and the CSV quantity is counted directly (1x = 1 unit)."""

    def __init__(self, client_id, organization, aliases, labels, status, source, pending=None):
        self.client_id = client_id
        self.organization = organization
        self.aliases = {code.upper(): sku for code, sku in aliases.items()}
        # Codes seen in exports whose unit count is an open business rule. They are named, never counted.
        self.pending = {code.upper(): reason for code, reason in (pending or {}).items()}
        self.skus = tuple(dict.fromkeys(aliases.values()))
        self.labels = labels
        self.status = status
        self.source = source
        self._settings = [client_id, organization, sorted(self.aliases.items()), sorted(self.pending.items()),
                          sorted(labels.items()), CODE_IN_PARENS.pattern]

    @property
    def version(self) -> str:
        """Settings plus the code that applies them (this class and eod.py), so an approval names the
        exact rules that run (Issue #77, see rule_version.py)."""
        return rule_version.digest(self._settings, [AliasRules, eod])

    def order_usage(self, items: str) -> OrderResult:
        usage = {sku: 0 for sku in self.skus}
        unknown = []
        for qty, desc in parse_items(items):
            match = CODE_IN_PARENS.search(desc)
            code = match.group(1).strip().upper() if match else ""
            if code in self.pending:
                unknown.append(f"{desc}: {self.pending[code]}")
                continue
            sku = self.aliases.get(code)
            if not sku or qty == 0:
                unknown.append(desc)
                continue
            usage[sku] += qty
        return OrderResult(usage=usage, raw=dict(usage), unknown_items=unknown)

    def shopify_match(self, variant: dict) -> dict | None:
        """A Shopify variant maps when its SKU is a ShipSidekick product code in this package."""
        sku = self.aliases.get(variant.get("sku", "").strip().upper())
        return {"sku": sku, "how": "Shopify SKU = ShipSidekick code"} if sku else None


APPROVAL_FIELDS = ("approver_role", "date", "version", "evidence_ref")


def approval_status(rules) -> str:
    """The one definition of whether a rule package is approved (Issue #70).

    APPROVED only when the package says so AND `rule_approvals.APPROVALS` holds a complete,
    public-safe record for this client (approver role, date, version, evidence reference)
    whose version equals the package's current `version`. A changed package, a missing or
    partial record, or empty values all give APPROVAL_RECORD_MISSING.
    """
    if rules is None or getattr(rules, "status", None) != "APPROVED":
        return getattr(rules, "status", None) or "NONE"
    record = rule_approvals.APPROVALS.get(getattr(rules, "client_id", None)) or {}
    complete = all(record.get(field) is not None and str(record[field]).strip() for field in APPROVAL_FIELDS)
    current = getattr(rules, "version", None)
    if complete and current and str(record["version"]).strip() == current:
        return "APPROVED"
    return "APPROVAL_RECORD_MISSING"


PROPOSED = "PROPOSED — mapping taken from ShipSidekick exports and the client Sheet; needs ShipMode approval"

PACKAGES = {
    "muravai": muravai_rules.RULES,
    "fascial-labs": AliasRules(
        "fascial-labs", "Fascial Labs", {"FASCSUPP-1": "FAS001"},
        {"FAS001": "TrueForm Fascial Release Support"}, "PROPOSED", PROPOSED,
        pending={
            # Issue #9, open rule 1: units per line not approved; held, never guessed.
            "FASCSUPPx2": "units per line not approved yet (Issue #9, open rule 1)",
            "FAC3XBDL": "bundle contents not approved yet (Issue #9, open rule 1)",
        }),
    "puravita": AliasRules(
        "puravita", "PuraVita", {"CAP-MAGNESIUM-360": "PVT001"},
        {"PVT001": "Magnesium Performance Capsules"}, "PROPOSED", PROPOSED),
    # Each item line is counted from its own quantity, so a two-product order counts 1 per item,
    # never the order's total item count (Sep 21–25 overstatement).
    "nuerosmile": AliasRules(
        "nuerosmile", "NeuroSmile", {"NEURO-120": "NEU001", "MAG-SPRAY-360": "NEU002"},
        {"NEU001": "Nerve Support", "NEU002": "Magnesium Spray"}, "PROPOSED", PROPOSED,
        pending={
            # Issue #9, open rule 2: is the Pill Carrier tracked inventory?
            "PILL-CARRIER-360": "not decided whether this item is tracked (Issue #9, open rule 2)",
        }),
}


def package(client_id: str):
    """Load exactly one client's rules. Unknown clients get no rules, never a default."""
    return PACKAGES.get(client_id)
