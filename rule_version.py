"""Issue #77: one version for everything that decides a client's rule results.

Approval boundary: an approval record (rule_approvals.py) names a package version. That version is a
hash of the package's settings plus the source of every piece of code that turns an order line into
per-SKU usage or a Shopify match for that client:

- the client package's own code (AliasRules for alias clients, the whole muravai_rules module for Muravai);
- the shared order parsing and EOD build in eod.py.

Changing any of them gives a new version, so the old approval no longer matches and every output that
depends on it goes back to APPROVAL_RECORD_MISSING (REVIEW) until the new version is approved.
Global inventory math (ledger.py) is not a client rule and is not part of the approval.
"""
from __future__ import annotations

import hashlib
import inspect
import json


def source(obj) -> str:
    """The exact source of a class or module. Tests replace this to prove a changed source matters."""
    return inspect.getsource(obj)


def digest(settings, behavior: list) -> str:
    payload = json.dumps([settings, [source(obj) for obj in behavior]])
    return hashlib.sha256(payload.encode()).hexdigest()[:12]
