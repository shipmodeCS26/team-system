"""The gate between a draft and a client.

A draft may say what the facts say only through a slot, {{fact:12}}. This code writes the fact's own
sentence into the slot. Anything typed outside a slot that looks like a number, date, promise or
status blocks the draft. The check is strict on purpose: a blocked harmless sentence costs a rewording,
a wrong number costs a client. It judges only the text; whether the thread has a newer message is
still for the person sending it to check.
"""
from __future__ import annotations

import re
import unicodedata

from agents.store import stamp

HOLDING_REPLY = ("Thanks for checking. I'm confirming this with our warehouse so I can give you an accurate answer, "
                 "and I'll update you as soon as it's verified.")
SLOT = re.compile(r"\{\{fact:([0-9]{1,12})\}\}")
_VERBS = (r"ship|send|arriv|deliver|reship|replac|dispatch|go out|going out|leav|receiv|reach|process|refund|credit|fix|"
          r"resolv|have (?:it|them|your|the|this|that)|get (?:it|them|your|the|this|that)|be there|be with you")
WORDS = {
    "a number": r"zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|twenty|thirty|forty|"
                r"fifty|sixty|seventy|eighty|ninety|hundreds?|thousands?|millions?|dozens?|half|couple|pair|several|"
                r"a few|plenty|enough|none|all of (?:them|it)|both",
    "a date or time": r"today|tonight|tomorrow|yesterday|(?:mon|tues|wednes|thurs|fri|satur|sun)days?|"
                      r"mon|tues?|wed|thur?s?|fri|sat|sun|january|"
                      r"february|march|april|june|july|august|september|october|november|december|"
                      r"(?:in|by|on|until|of|this|next) may|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec|"
                      r"(?:minute|hour|day|week|month)s?|weekend|overnight|(?<!as )soon|shortly|asap|right away|"
                      r"immediately",
    "a promise": r"guarantee\w*|promise\w*|definitely|refund\w*|credit(?:ed)?|"
                 rf"(?:(?:\w+')?ll|will|shall|going to|should) (?:\w+ ){{0,2}}(?:{_VERBS})\w*",
    "a status claim": r"(?:in|out of|low) stock|sold out|(?:un)?available|shipped|delivered|received|arrived|lost|sent|"
                      r"on (?:its|the|their) way|in transit|moving|return(?:ed|ing)|reship\w*|replacement|"
                      r"dispatched|out for delivery|on hand|(?:has|have|had) left|left (?:our|the)|"
                      r"(?:gone|went|goes|going) out|ran out|run out|running (?:low|out)|stuck|delayed|coming|counted|"
                      r"picked up|packed|processed|fulfilled|restocked|back ?ordered|scanned|"
                      r"with the (?:carrier|courier)|in (?:our|the) warehouse",
}
PATTERNS = {name: re.compile(rf"(?<!\w)(?:{words})(?!\w)", re.I) for name, words in WORDS.items()}
SPACES = re.compile(r"[\s\-\u2010-\u2015_]+")


def _plain(text: str) -> str:
    """One space between words and no invisible characters, so a line break or hyphen hides nothing."""
    text = unicodedata.normalize("NFKC", text).replace("\u2019", "'")
    return SPACES.sub(" ", "".join(char for char in text if unicodedata.category(char) != "Cf"))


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
        elif store.overtaken(fact):
            problems.append(f"{name} was replaced by a newer check; use the newest one.")
        else:
            used.append(fact["id"])
            return fact["statement"]
        return ""

    text = SLOT.sub(fill, template)
    typed = _plain(SLOT.sub(" ", template))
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
