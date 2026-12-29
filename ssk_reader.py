"""Strict, read-only ShipSidekick reading shared by the one-day comparison (ssk_compare.py) and the stock
snapshot (ssk_stock.py).

It decides nothing about what may run or be shown: each check has its own switch, key, scope, code gate and
result. Shared on purpose is one turn, so the two checks never run together and start at least ten minutes apart.
"""
from __future__ import annotations

import logging
import re
import threading
import time

import ssk_source

log = logging.getLogger(__name__)

PAUSE = 1.0              # seconds between two requests
COOLDOWN = 600           # seconds between two starts, of either check
RESULT_SECONDS = 1800    # how long a finished result can be shown
PAGE_SIZE = 100
POSSIBLE_CAP = 1000      # lists were seen to stop here (#111), so this exact total proves nothing


class Held(Exception):
    """The run stopped, and no ShipSidekick number may be shown."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class NotStarted(Exception):
    """Another run has the turn ("busy"), the last start was too recent ("wait"), or no thread ("not_started")."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def pause(seconds):
    time.sleep(seconds)


ID = re.compile(r"[!-~]{1,200}")
CURSOR = re.compile(r"[!-~]{1,4000}")


def identifier(value) -> str | None:
    return value if isinstance(value, str) and ID.fullmatch(value) else None


class Reader:
    """One run's requests: one at a time, never repeated, and never more than `limit`."""

    def __init__(self, key, limit):
        self.key, self.limit, self.sent = key, limit, 0

    def get(self, path, params, key=None) -> dict:
        if self.sent >= self.limit:
            raise Held("budget")
        if self.sent:
            pause(PAUSE)
        self.sent += 1
        try:
            return ssk_source._get(key or self.key, path, params, once=True)
        except ssk_source.SourceError as error:
            code = {429: "throttled", 401: "refused", 403: "refused", 400: "rejected"}.get(error.status)
            raise Held(code or ("unavailable" if error.code == "unavailable" else "unreadable")) from None
        except ValueError:
            raise Held("unreadable") from None  # a security page, not data

    def all(self, path, params, keep, key=None) -> dict:
        """Every record of one list as {ID: keep(record)}, only when the list proves it is complete."""
        found, cursors, cursor, total = {}, set(), None, None
        while True:
            body = self.get(path, {**params, "limit": PAGE_SIZE, **({"cursor": cursor} if cursor else {})}, key)
            more, following, count = body.get("hasMore"), body.get("nextCursor"), body.get("totalCount")
            if (type(more) is not bool or type(count) is not int or count < 0 or len(body["data"]) > PAGE_SIZE
                    or (total is not None and count != total)
                    or (not (isinstance(following, str) and CURSOR.fullmatch(following)) if more else following is not None)):
                raise Held("paging")
            if count == POSSIBLE_CAP:
                raise Held("capped")
            total, before = count, len(found)
            for raw in body["data"]:
                if not isinstance(raw, dict):
                    raise Held("malformed")
                identity = identifier(raw.get("id"))
                if identity is None:
                    raise Held("bad_id")
                record = keep(raw)
                if found.setdefault(identity, record) != record:
                    raise Held("id_conflict")
            if (cursor or more) and len(found) == before:
                raise Held("paging")  # a repeated or empty page
            if not more:
                break
            if following in cursors:
                raise Held("paging")
            cursors.add(following)
            cursor = following
        if len(found) != total:
            raise Held("paging")
        return found


# --- One run at a time ----------------------------------------------------------------------------------------
# This holds for one server process only. Several workers or instances would need shared storage.

_lock = threading.Lock()
_running = False
_last_start = None


def now() -> float:
    return time.monotonic()


def spawn(work):
    threading.Thread(target=work, daemon=True).start()


def reset():
    """For tests: free the turn and forget the last start."""
    global _running, _last_start
    with _lock:
        _running, _last_start = False, None


class Runs:
    """One check's latest run. Results are never shared between checks; only the turn is."""

    def __init__(self, name):
        self.name, self._state = name, None  # {"job": basis, "result": dict or None while running, "at": when it finished}

    def forget(self):
        with _lock:
            self._state = None

    def kept(self) -> dict | None:
        """The running or finished run, as a copy that a run ending later cannot change. `expires_in` is the whole
        seconds a result may still be shown; with less than one left, the result is forgotten."""
        with _lock:
            if self._state is None or self._state["result"] is None:
                return self._state and {"job": self._state["job"], "result": None, "expires_in": None}
            left = int(RESULT_SECONDS - (now() - self._state["at"]))
            if left < 1:
                self._state = None
                return None
            return {"job": self._state["job"], "result": self._state["result"], "expires_in": left}

    def start(self, basis, work, failed):
        """Runs `work()` in the background and keeps its result, or raises NotStarted. The previous result is
        forgotten first. If `work` breaks, `failed()` gives the result and only the error's type is logged."""
        global _running, _last_start
        with _lock:
            if _running:
                raise NotStarted("busy")
            if _last_start is not None and now() - _last_start < COOLDOWN:
                raise NotStarted("wait")
            _running, _last_start, mine = True, now(), {"job": basis, "result": None, "at": None}
            self._state = mine

        def run():
            global _running
            result = None
            try:
                try:
                    result = work()
                except Exception as error:  # noqa: BLE001 - a run always ends
                    log.warning("%s failed type=%s", self.name, type(error).__name__)
                    result = failed()
            finally:
                with _lock:
                    _running = False
                    mine.update(result=result, at=now())
                    if result is None and self._state is mine:
                        self._state = None
        try:
            spawn(run)
        except RuntimeError:
            with _lock:
                _running, self._state = False, None
            raise NotStarted("not_started") from None
