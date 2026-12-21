"""Issue #88: the one list of ShipMode clients.

Every other module reads clients from here (`tracking.CLIENTS` and the `clarifications` lists are
views of it). Rule status is never stored here: `rule_status()` asks `client_rules.approval_status()`,
the one approval rule. `config_report()` says which private sources each client has a well-formed setting for (not that a
read works), without ever
returning or logging a setting's value, an ID, a URL or a secret.
"""
import json
import logging
import os
from dataclasses import dataclass

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Client:
    id: str
    name: str
    initials: str
    # The shared ShipSidekick key may be used with this store's slug. Off for a store whose slug
    # has not been verified, so its data is never read under a guessed store name.
    shared_ssk: bool = True
    # Demo mode makes sample shipments for this client. Off for clients added after the demo set,
    # so no client is ever shown invented shipments.
    demo: bool = True


ROSTER = (
    Client("claritymd", "ClarityMD", "CM"),
    Client("fascial-labs", "Fascial. Labs", "FL"),
    Client("muravai", "Muravai", "MU"),
    Client("nuerosmile", "NeuroSmile", "NS"),
    Client("puravita", "PuraVita", "PV"),
    Client("onset", "Onset", "ON"),
    # Owner decision on #88 (2026-12-21): a current client. No rules and no sources yet, so every
    # panel shows it as not connected / REVIEW, never a zero or sample data.
    Client("vitalia", "Vitalia", "VI", shared_ssk=False, demo=False),
)

# The order the warehouse questions page lists clients in.
CLARIFICATIONS_ORDER = ("muravai", "onset", "vitalia", "fascial-labs", "puravita", "nuerosmile", "claritymd")

_BY_ID = {client.id: client for client in ROSTER}


def ids() -> list[str]:
    return [client.id for client in ROSTER]


def get(client_id) -> Client | None:
    return _BY_ID.get(client_id) if isinstance(client_id, str) else None


def as_dicts(demo_only: bool = False) -> list[dict]:
    """The shape the panels have always used: id, name, initials."""
    return [{"id": c.id, "name": c.name, "initials": c.initials} for c in ROSTER if c.demo or not demo_only]


def rule_status(client_id: str) -> str:
    """APPROVED, PROPOSED, APPROVAL_RECORD_MISSING, ... or NONE when the client has no rule package."""
    import client_rules
    return client_rules.approval_status(client_rules.package(client_id))


CONFIGURED, NOT_CONFIGURED, ERROR = "CONFIGURED", "NOT_CONFIGURED", "ERROR"
SOURCES = ("sheets", "shopify", "shipsidekick", "slack")
_SETTING = {"sheets": "INVENTORY_SHEETS_JSON", "shopify": "SHOPIFY_STORES_JSON", "slack": "CLIENT_CHANNELS_JSON"}


def _json_setting(name: str):
    """(mapping, error). Unset gives ({}, None). Invalid gives (None, an explicit message)."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return {}, None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return None, f"{name} is not valid JSON."
    if not isinstance(value, dict):
        return None, f"{name} must be a JSON object."
    return value, None


def _valid_entry(source: str, value) -> bool:
    if source == "sheets":
        from inventory import SHEET_ID
        return isinstance(value, str) and bool(SHEET_ID.fullmatch(value))
    if source == "shopify":
        import shopify_source
        return bool(shopify_source._valid_store(value))
    import slack_draft
    return isinstance(value, str) and bool(slack_draft.CHANNEL_ID.fullmatch(value))


def _ssk_unknown_keys() -> list[str]:
    import ssk_source
    known = {client.id.upper().replace("-", "_") for client in ROSTER}
    known |= {alias for aliases in ssk_source.KEY_ALIASES.values() for alias in aliases}
    return sorted(name for name in os.environ
                  if name.startswith("SSK_API_KEY_") and name != "SSK_API_KEY_ALL"
                  and os.environ[name].strip() and name[len("SSK_API_KEY_"):] not in known)


def config_report() -> dict:
    """Per client and source: CONFIGURED, NOT_CONFIGURED or ERROR. CONFIGURED means a well-formed
    setting exists; it does not prove the feed is enabled or that a read works. Each setting is parsed separately,
    so one broken setting marks only its own source ERROR. Findings name a setting and a key that
    is not a registered client; no value is ever included."""
    import ssk_source
    sources, findings = {}, []
    clients = {client.id: {} for client in ROSTER}
    for source, setting in _SETTING.items():
        mapping, error = _json_setting(setting)
        sources[source] = {"setting": setting, "error": error}
        if error:
            log.warning("registry config error setting=%s", setting)
        for client in ROSTER:
            if error:
                clients[client.id][source] = ERROR
            elif client.id not in mapping:
                clients[client.id][source] = NOT_CONFIGURED
            else:
                clients[client.id][source] = CONFIGURED if _valid_entry(source, mapping[client.id]) else ERROR
        for key in sorted(mapping or {}):
            if key not in clients:
                findings.append(f'{setting} has an entry for "{key}", which is not a registered client.')
    sources["shipsidekick"] = {"setting": "SSK_API_KEY_*", "error": None}
    for client in ROSTER:
        clients[client.id]["shipsidekick"] = CONFIGURED if ssk_source.api_key(client.id) else NOT_CONFIGURED
    for name in _ssk_unknown_keys():
        findings.append(f"{name} is set, but it does not name a registered client.")
    return {"sources": sources, "clients": clients, "findings": findings}


def snapshot() -> dict:
    """The roster with each client's rule status and sources: what `/api/registry` returns."""
    report = config_report()
    return {"clients": [{"id": c.id, "name": c.name, "initials": c.initials,
                         "rule_status": rule_status(c.id), "sources": report["clients"][c.id]}
                        for c in ROSTER],
            "sources": report["sources"], "findings": report["findings"]}
