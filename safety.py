"""Safety switches for anything that leaves the app (Issue #70, FACTORY_WORKFLOW.md s.8).

External writes (client Sheets, Slack, client email, ShipSidekick, Shopify changes) and real
report sends stay OFF unless the switch is set to exactly "true". Any other value, including a
typo, extra spaces or a different case, keeps them off. There are no external write paths today;
any new one must go through `outbound.write()`, which checks `external_writes_enabled()` on every call
(Issue #77). `test_safety.py` also scans for direct writes, as supplementary detection, not a proof.
"""
from __future__ import annotations

import os

OPT_IN = "true"


def _exactly_on(name: str) -> bool:
    return os.environ.get(name) == OPT_IN


def external_writes_enabled() -> bool:
    """APP_EXTERNAL_WRITES_ENABLED: on only when set to exactly "true"."""
    return _exactly_on("APP_EXTERNAL_WRITES_ENABLED")


def send_simulation_only() -> bool:
    """REPORT_SEND_SIMULATION_ONLY: simulation stays ON unless set to exactly "false"."""
    return os.environ.get("REPORT_SEND_SIMULATION_ONLY") != "false"
