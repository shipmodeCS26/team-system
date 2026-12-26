"""My Day page: the list, drafts to copy, and the only place a reship can be confirmed or approved."""
from __future__ import annotations

import hmac
import os
import secrets
import threading
from datetime import datetime, timedelta, timezone

from flask import Blueprint, abort, jsonify, redirect, render_template, request, session

import registry
from agents import gate, jobs, my_day, reship, schedule
from agents.__main__ import make_sources
from agents.store import Store, stamp

pages = Blueprint("agents", __name__)


def enabled() -> bool:
    return os.getenv("AGENTS_ENABLED", "false").lower() == "true"


def _on(name) -> bool:
    return os.getenv(name, "").strip().lower() == "true"


def why_not_decide() -> str:
    """Empty when the signed-in account may confirm, approve and reject. Off until ShipMode records who may
    (RESHIP_APPROVERS, sign-in names) and where approvals are kept for good."""
    if _on("AGENTS_DEMO"):
        return ""
    allowed = {name.strip() for name in os.getenv("RESHIP_APPROVERS", "").split(",") if name.strip()}
    if not allowed:
        return "Reship decisions are off: ShipMode has not set who may approve."
    if not os.getenv("AGENTS_DB_PATH", "").strip() or not _on("AGENTS_DB_IS_PERSISTENT"):
        return "Reship decisions are off: this website's storage could be wiped by a restart."
    if actor() not in allowed:
        return "Your sign-in is not allowed to decide reships."
    return ""


def actor() -> str:
    """The account that signed in, never a name typed on the page."""
    return (request.authorization.username or "").strip() if request.authorization else ""


def _now():
    return datetime.now(timezone.utc)


def _view(message="", code=200):
    now, store = _now(), Store()
    session.setdefault("csrf", secrets.token_hex(24))
    drafts = []
    for draft in store.drafts():
        if draft["ok"] and draft["created_at"] > stamp(now - timedelta(days=1)):
            drafts.append({**draft, "current": gate.check(store, draft["client_id"], draft["template"], now)["ok"]})
    names = {client.id: client.name for client in registry.ROSTER}
    return render_template("my_day.html", names=names, locked=why_not_decide(), actor=actor(), day=my_day.build(store, now), job_names=my_day.JOB_NAMES, drafts=drafts,
                           cases=store.cases(), reasons=reship.REASONS, confirmations=reship.CONFIRMATIONS,
                           undecided=reship.UNDECIDED, message=message, csrf=session["csrf"],
                           demo=os.getenv("AGENTS_DEMO", "").lower() == "true"), code


def register(app, sign_in) -> None:
    """`sign_in` returns a refusal response, or None for a signed-in person."""

    @pages.before_request
    def guard():
        if request.endpoint == "agents.health":
            return None   # yes or no only, for an outside uptime monitor
        denied = sign_in()
        if denied:
            return denied
        if not enabled():
            return jsonify(error="My Day is not switched on (AGENTS_ENABLED)."), 503
        return None

    app.register_blueprint(pages)
    if enabled() and os.getenv("AGENTS_RUN_IN_WEB", "false").lower() == "true":
        threading.Thread(target=lambda: schedule.worker(Store(), make_sources(_now())), daemon=True).start()


@pages.get("/api/agents/health")
def health():
    ok = enabled() and schedule.health(Store(), _now())["ok"]
    return jsonify(ok=ok), 200 if ok else 503


@pages.get("/my-day")
def day():
    return _view()


@pages.post("/my-day/reship/<int:case_id>/<action>")
def act(case_id, action):
    expected = session.get("csrf", "")
    if not expected or not hmac.compare_digest(expected, request.form.get("csrf", "")):
        return jsonify(error="Refresh My Day and try again."), 403
    if action != "check" and why_not_decide():
        return _view(why_not_decide(), 403)
    now, store, form, by = _now(), Store(), request.form, actor()
    sources = make_sources(now)
    try:
        if action == "confirm":
            reship.confirm(store, case_id, form.get("kind"), by, form.get("note"), now,
                           covers=[value for value in form.get("covers", "").split(",") if value])
            reship.check(store, sources, case_id, now)
        elif action == "check":
            reship.check(store, sources, case_id, now)
        elif action == "approve":
            reship.approve(store, sources, case_id, by, now)
        elif action == "reject":
            reship.reject(store, sources, case_id, by, form.get("note"), now)
        else:
            abort(404)
    except (reship.Refused, RuntimeError) as refused:
        return _view(str(refused), 409)
    jobs.run(store, "reships", sources, now)   # so the list matches what was just decided
    return redirect("/my-day#reships", 303)
