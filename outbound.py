"""The one place app code may change data in an outside system (Issue #77).

`write()` checks APP_EXTERNAL_WRITES_ENABLED at the moment of every call and refuses unless it is
exactly "true". There are no callers today. Any future writer (Sheets, Slack, email, ShipSidekick,
Shopify changes) must call `write()` instead of using an HTTP client directly; test_safety.py's
scanner flags direct writes, but only this runtime check is the guarantee.
"""
from __future__ import annotations

import requests

import safety


class ExternalWritesDisabled(RuntimeError):
    """Raised instead of sending when external writes are not switched on."""


def write(method: str, url: str, **kwargs) -> requests.Response:
    if not safety.external_writes_enabled():
        raise ExternalWritesDisabled(f"{method.upper()} to an outside system refused: "
                                     "APP_EXTERNAL_WRITES_ENABLED is not exactly 'true'.")
    return requests.request(method, url, **kwargs)
