#!/usr/bin/env python3
"""Context gate for client-facing Slack messages.

record  (PostToolUse): logs which Slack threads/channels were read, Slack searches,
        and memory-file reads, with timestamps.
check   (PreToolUse on slack_send_message_draft / slack_send_message): refuses unless,
        for that exact channel/thread, all of these happened recently:
          1. the full thread (or channel, if no thread) was read      (<= 30 min)
          2. a Slack search for related threads was run               (<= 30 min)
          3. the project memory file was read                         (<= 3 h)
          4. a context note exists for this target                    (<= 30 min)
             with ALREADY ANSWERED / STILL OPEN / SOURCES sections.
"""
import json, os, sys, time

BASE = os.path.expanduser("~/.claude/context-gate")
STATE = os.path.join(BASE, "state.json")
NOTES = os.path.join(BASE, "notes")
MEMORY_HINT = "memory/shipmode-inventory.md"
READ_WIN, SEARCH_WIN, NOTE_WIN, MEM_WIN = 1800, 1800, 1800, 10800
SECTIONS = ("ALREADY ANSWERED", "STILL OPEN", "SOURCES")


def load():
    try:
        with open(STATE) as f:
            return json.load(f)
    except Exception:
        return {}


def save(s):
    os.makedirs(BASE, exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f)
    os.replace(tmp, STATE)


def note_path(ch, ts):
    return os.path.join(NOTES, f"{ch}__{ts or 'main'}.md")


def record(d):
    tool, inp, now, s = d.get("tool_name", ""), d.get("tool_input") or {}, time.time(), load()
    ch = inp.get("channel_id") or inp.get("channel") or ""
    if tool.endswith("slack_read_thread"):
        s[f"thread:{ch}:{inp.get('message_ts') or inp.get('thread_ts')}"] = now
        s[f"channel:{ch}"] = now
    elif tool.endswith("slack_read_channel"):
        s[f"channel:{ch}"] = now
    elif "slack_search" in tool:
        s["search"] = now
    elif tool in ("Read", "Bash"):
        blob = inp.get("file_path", "") + " " + inp.get("command", "")
        if MEMORY_HINT in blob:
            s["memory"] = now
    save(s)


def deny(msg):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": msg}}))
    sys.exit(0)


def check(d):
    inp, now, s = d.get("tool_input") or {}, time.time(), load()
    ch, ts = inp.get("channel_id", ""), inp.get("thread_ts") or ""
    fresh = lambda k, w: now - s.get(k, 0) <= w
    missing = []
    if ts:
        if not fresh(f"thread:{ch}:{ts}", READ_WIN):
            missing.append(f"read the FULL thread now: slack_read_thread(channel_id={ch}, message_ts={ts})")
    elif ch.startswith("U"):  # DM addressed by user id: require some DM/channel read
        if not any(k.startswith("channel:D") and fresh(k, READ_WIN) for k in s):
            missing.append("read the DM history with this person first (slack_read_channel on the D... channel)")
    elif not fresh(f"channel:{ch}", READ_WIN):
        missing.append(f"read the channel now: slack_read_channel(channel_id={ch})")
    if not fresh("search", SEARCH_WIN):
        missing.append("search Slack for related threads/answers on this topic (slack_search_public_and_private)")
    if not fresh("memory", MEM_WIN):
        missing.append("read project memory (memory/shipmode-inventory.md in the project memory folder)")
    p = note_path(ch, ts)
    if not os.path.exists(p) or now - os.path.getmtime(p) > NOTE_WIN:
        missing.append(f"write the context note {p} with sections: " + ", ".join(SECTIONS))
    else:
        txt = open(p).read().upper()
        gone = [x for x in SECTIONS if x not in txt]
        if gone:
            missing.append(f"context note {p} is missing sections: {', '.join(gone)}")
    if missing:
        deny("CONTEXT GATE: draft blocked. Before drafting to a client you must:\n- "
             + "\n- ".join(missing)
             + "\nIn ALREADY ANSWERED list every question/item already answered (who, date, "
               "quote). Never ask for or re-state anything listed there as open. "
               "STILL OPEN = only what is truly unanswered. SOURCES = threads/SSK/memory used.")


if __name__ == "__main__":
    data = json.load(sys.stdin)
    (record if sys.argv[1:] == ["record"] else check)(data)
