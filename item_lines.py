"""One item from Shopify or ShipSidekick, written as one line of a Daily Sales Items cell (Issue #123).

A client's rules identify an item from that text, so the text must be the source's own name and code. An item
that can't be written whole and read back unchanged is written with quantity 0, which every client's rules
report as an unknown item. It is never cleaned, cut or split into something the rules would accept.
"""
from __future__ import annotations

import re

import eod

LONGEST = 255  # for a name and for a code; anything longer is unknown, never cut
SHOWN = 120


def exact(name, code) -> str | None:
    """'name (code)', or None when that text would not be exactly this item."""
    if not isinstance(name, str) or not (code is None or isinstance(code, str)):
        return None
    name, code = name.strip(), (code or "").strip()
    if not name or max(len(name), len(code)) > LONGEST or re.search(r"[()]", code):
        return None
    text = f"{name} ({code})" if code else name
    return text if eod.parse_items(f"1x {text}") == [(1, text)] else None


def line(quantity: int, name, code) -> str:
    text = exact(name, code)
    if text:
        return f"{quantity}x {text}"
    shown = " ".join(f"{name or ''} {code or ''}".replace(";", " ").split())[:SHOWN]
    return f"0x Item that can't be read exactly: {shown or 'no name'}"
