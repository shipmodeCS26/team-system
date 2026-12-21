"""Issue #85 A0: the inbound-check policies that are Gly's decisions (D1 holiday calendar, D2 owner
and escalation) plus the source age limit. Each is UNSET until configured in private settings; none
is seeded with a proposed value. An invalid setting fails closed for that policy only."""
import json
import os
from datetime import date

UNSET, SET, ERROR = "UNSET", "SET", "ERROR"


def _raw_json(name: str):
    raw = os.getenv(name, "").strip()
    if not raw:
        return UNSET, None, None
    try:
        return SET, json.loads(raw), None
    except json.JSONDecodeError:
        return ERROR, None, f"{name} is not valid JSON."


def holidays() -> dict:
    """INBOUND_HOLIDAYS_JSON = {"through": "YYYY-MM-DD", "dates": ["YYYY-MM-DD", ...]}."""
    state, value, error = _raw_json("INBOUND_HOLIDAYS_JSON")
    if state != SET:
        return {"state": state, "error": error}
    try:
        through = date.fromisoformat(value["through"])
        dates = frozenset(date.fromisoformat(day) for day in value["dates"])
    except (TypeError, KeyError, ValueError, AttributeError):
        return {"state": ERROR, "error": 'INBOUND_HOLIDAYS_JSON must be {"through": date, "dates": [dates]}.'}
    return {"state": SET, "through": through, "dates": dates, "error": None}


def owners() -> dict:
    """INBOUND_OWNER_JSON = {"default": "<owner>", "<client_id>": "<owner>", ...}."""
    state, value, error = _raw_json("INBOUND_OWNER_JSON")
    if state == SET and not (isinstance(value, dict) and value
                             and all(isinstance(k, str) and isinstance(v, str) and v.strip() for k, v in value.items())):
        return {"state": ERROR, "error": "INBOUND_OWNER_JSON must map client IDs (or \"default\") to owner names."}
    return {"state": state, "map": value if state == SET else {}, "error": error}


def owner_for(policy: dict, client_id: str) -> str:
    if policy["state"] != SET:
        return policy["state"]
    return policy["map"].get(client_id) or policy["map"].get("default") or UNSET


def escalation() -> dict:
    """INBOUND_ESCALATION_JSON = {"business_days_after_eta": [0, 1, 3]}: level N starts at the Nth value."""
    state, value, error = _raw_json("INBOUND_ESCALATION_JSON")
    if state != SET:
        return {"state": state, "error": error}
    days = value.get("business_days_after_eta") if isinstance(value, dict) else None
    if not (isinstance(days, list) and days and all(type(d) is int and d >= 0 for d in days) and days == sorted(set(days))):
        return {"state": ERROR, "error": "INBOUND_ESCALATION_JSON must list increasing whole business days after ETA."}
    return {"state": SET, "days": tuple(days), "error": None}


def max_age_minutes() -> dict:
    """INBOUND_SOURCE_MAX_AGE_MINUTES: a read older than this is READ_OLD (the read is old, not the data)."""
    raw = os.getenv("INBOUND_SOURCE_MAX_AGE_MINUTES", "").strip()
    if not raw:
        return {"state": UNSET, "error": None}
    if not (raw.isascii() and raw.isdigit()) or int(raw) <= 0:
        return {"state": ERROR, "error": "INBOUND_SOURCE_MAX_AGE_MINUTES must be a whole number of minutes."}
    return {"state": SET, "minutes": int(raw), "error": None}


def load() -> dict:
    return {"holidays": holidays(), "owner": owners(), "escalation": escalation(), "max_age": max_age_minutes()}
