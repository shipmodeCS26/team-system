"""One value from an outside source is missing (None), usable, or BAD (Issue #132).

A badly formed value (an object where text belongs, say) can hold an address or a note, so it is never turned into
text. Decide with these before any fallback, `or`, cut, grouping or request. A fallback is for a missing value only.
"""
from __future__ import annotations

import unicodedata

from tracking import parse_date

BAD = type("Bad", (), {"__repr__": lambda self: "BAD"})()
ID_LONGEST = 64


def _whole(value) -> bool:
    return type(value) is int and value >= 0  # not True or 1.0


def text(value):
    """Free text, unchanged."""
    if value is None or isinstance(value, str) and not value.strip():
        return None
    return value if isinstance(value, str) else BAD


def number(value, longest: int):
    """An order or tracking number as text, without its outer spaces. Never cut."""
    if _whole(value) and value < 10 ** longest:
        return str(value)
    value = text(value)
    if value is None or value is BAD:
        return value
    if any(unicodedata.category(c) in ("Cc", "Cs") for c in value) or len(value.strip()) > longest:
        return BAD
    return value.strip()


def identity(value):
    """A shipment ID as text, exactly as sent."""
    if value is None or isinstance(value, str) and not value:
        return None
    if _whole(value) and value < 10 ** ID_LONGEST:
        return str(value)
    if isinstance(value, str) and len(value) <= ID_LONGEST and value.isprintable() and " " not in value:
        return value
    return BAD


def token(value, longest: int):
    """An ID or page marker that is sent back to its source, unchanged. No other format is assumed."""
    if value is None or isinstance(value, str) and not value:
        return None
    ok = isinstance(value, str) and len(value) <= longest and value.isprintable() and " " not in value
    return value if ok else BAD


def flag(value):
    return value if value is None or isinstance(value, bool) else BAD


def obj(value):
    return value if value is None or isinstance(value, dict) else BAD


def field(container, name):
    """`name` from obj()'s answer: missing from a missing object, BAD from a bad one."""
    return container.get(name) if isinstance(container, dict) else container


def stamp(value):
    """A date and time, in UTC."""
    value = text(value)
    if value is None or value is BAD:
        return value
    try:
        return parse_date(value)
    except (TypeError, ValueError, OverflowError):
        return BAD


def first(value, fallback):
    return fallback if value is None else value


def ambiguous(ids) -> set:
    """IDs that came both as a number and as the same text: which shipment is meant can't be told."""
    ids = set(ids)
    return {str(i) for i in ids if type(i) is int} & {i for i in ids if isinstance(i, str)}
