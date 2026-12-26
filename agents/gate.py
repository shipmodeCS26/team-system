"""The gate between a draft and a client.

A draft may say what the facts say only through a slot, {{fact:12}}. This code writes the fact's own
sentence into the slot. Anything typed outside a slot that looks like a number, date, promise or
status blocks the draft. The check is strict on purpose: a blocked harmless sentence costs a rewording,
a wrong number costs a client. It judges only the text; whether the thread has a newer message is
still for the person sending it to check.
"""
from __future__ import annotations

import re

from agents.store import stamp

HOLDING_REPLY = ("Thanks for checking. I'm confirming this with our warehouse so I can give you an accurate answer, "
                 "and I'll update you as soon as it's verified.")
SLOT = re.compile(r"\{\{fact:([0-9]{1,12})\}\}")
WORDS = {
    "a number": r"zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|twenty|thirty|forty|"
                r"fifty|sixty|seventy|eighty|ninety|hundreds?|thousands?|millions?|dozens?|half|couple|pair|several|"
                r"none|all of (?:them|it)",
    "a date or time": r"today|tonight|tomorrow|yesterday|(?:mon|tues|wednes|thurs|fri|satur|sun)days?|january|"
                      r"february|march|april|june|july|august|september|october|november|december|this week|"
                      r"next week|weekend|end of (?:the )?(?:day|week|month)|(?<!as )soon|shortly|asap|right away",
    "a promise": r"guarantee\w*|promise\w*|definitely|refund\w*|credit(?:ed)?|"
                 r"(?:will|'ll|going to) (?:be )?(?:ship|send|arrive|deliver|reship|replace|go out|receive)\w*",
    "a status claim": r"in stock|out of stock|sold out|available|shipped|delivered|received|arrived|lost|sent|"
                      r"on (?:its|the) way|in transit|moving|returned|reship\w*|replacement",
}
PATTERNS = {name: re.compile(rf"(?<!\w)(?:{words})(?!\w)", re.I) for name, words in WORDS.items()}


def check(store, client_id: str, template: str, now) -> dict:
    problems, used = [], []

    def fill(match):
        fact = store.fact(int(match.group(1)))
        name = f"Fact {match.group(1)}"
        if fact is None:
            problems.append(f"{name} does not exist.")
        elif fact["client_id"] != client_id:
            problems.append(f"{name} belongs to another client.")
        elif fact["status"] != "VERIFIED":
            problems.append(f"{name} is {fact['status']}, not VERIFIED.")
        elif fact["expires_at"] <= stamp(now):
            problems.append(f"{name} has expired; look it up again.")
        else:
            used.append(fact["id"])
            return fact["statement"]
        return ""

    text = SLOT.sub(fill, template)
    typed = SLOT.sub(" ", template).replace("\u2019", "'")
    if not template.strip():
        problems.append("The draft is empty.")
    if "{" in typed or "}" in typed:
        problems.append("A fact slot is not written as {{fact:NUMBER}}.")
    if any(char.isnumeric() for char in typed):
        problems.append("A number is typed outside a fact slot.")
    for name, pattern in PATTERNS.items():
        found = sorted({match.lower() for match in pattern.findall(typed)})
        if found:
            problems.append(f"Reads as {name} outside a fact slot: {', '.join(found)}.")
    return {"ok": not problems, "text": None if problems else text, "problems": problems, "facts": used}


def draft(store, client_id: str, template: str, now) -> dict:
    """Check a draft and keep it with its result. Nothing is sent."""
    result = check(store, client_id, template, now)
    result["draft"] = store.add_draft(client_id, template, result["text"], result["ok"], result["problems"], now)
    return result
