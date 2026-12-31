import base64
from calendar import monthrange
import csv
import gzip
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import io
import json
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from functools import wraps
from zoneinfo import ZoneInfo

import click
from flask import Flask, Response, jsonify, render_template, request, session
from werkzeug.security import check_password_hash

import evidence
import inbound_policy
import inbound_queue
import registry
from tracking import CLIENTS, classify, parse_csv, parse_date, sample_shipments, tracker_update, utcnow
from daily_update import build_update
from dashboard_image import render_png
from eod_check import check as eod_check
from eod_report import build_report
import report_package
from slack_draft import draft as slack_draft
import eod
import ledger_sources
from incoming import read_incoming
# Aliased: the /api/inventory view function below is also named `inventory`.
import inventory as inventory_source
from inventory import SHEET_ID, read_dashboards
from ledger_sources import calculate_clients
import shopify_source
import sku_check
import client_rules
import clarifications
import daily_orders
import order_check
import ssk_check
import ssk_compare
import ssk_stock
import ssk_source

app = Flask(__name__)
app.config.update(SECRET_KEY=os.getenv("SECRET_KEY", secrets.token_hex(32)),
                  SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE="Strict", MAX_CONTENT_LENGTH=5 * 1024 * 1024)


def live():
    return os.getenv("APP_MODE", "demo") == "live"


def inventory_enabled():
    return os.getenv("INVENTORY_SHEETS_ENABLED", "false").lower() == "true"


def ledger_enabled():
    return inventory_enabled() and os.getenv("INVENTORY_LEDGER_ENABLED", "false").lower() == "true"


def ready():
    return (all(os.getenv(k) for k in ("DATABASE_URL",)) and signin_configured())


def inventory_ready():
    return (all(os.getenv(k) for k in ("INVENTORY_SHEETS_JSON", "INVENTORY_SERVICE_ACCOUNT_JSON",)) and signin_configured())


def shopify_order_clients():
    """Clients whose Shopify store is mapped, so the order lookup is only offered where it can work."""
    if not shopify_source.enabled():
        return []
    try:
        stores = shopify_source.store_config()
    except (ValueError, KeyError, json.JSONDecodeError):
        return []
    return [client["id"] for client in CLIENTS if shopify_source._valid_store(stores.get(client["id"]))]


def inventory_sheet_id(value):
    return bool(SHEET_ID.fullmatch(value))


def daily_order_clients():
    """Clients the daily Shopify comparison can run for: a mapped store, SKU rules and a mapped
    workbook (Daily Sales and Dashboard)."""
    if not inventory_enabled():
        return []
    try:
        sheets = json.loads(os.environ["INVENTORY_SHEETS_JSON"])
    except (KeyError, json.JSONDecodeError):
        return []
    if not isinstance(sheets, dict):
        return []
    return [client_id for client_id in shopify_order_clients() if client_rules.package(client_id)
            and isinstance(sheets.get(client_id), str) and inventory_sheet_id(sheets[client_id])]


def shopify_ready():
    return (all(os.getenv(k) for k in ("SHOPIFY_STORES_JSON",)) and signin_configured())


def ssk_ready():
    return signin_configured()


def db():
    import psycopg
    return psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=10)


@app.cli.command("init-db")
def init_db():
    """Run once against the configured persistent PostgreSQL database."""
    with db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS shipments (
            id BIGSERIAL PRIMARY KEY, client_id TEXT NOT NULL,
            carrier TEXT NOT NULL, tracking_number TEXT NOT NULL,
            record JSONB NOT NULL, UNIQUE(client_id, carrier, tracking_number))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS tracking_events (
            client_id TEXT NOT NULL, event_id TEXT NOT NULL,
            received_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY(client_id,event_id))""")
        # Follow-ups that were replaced (#119). An empty field was never recorded, which only the version from
        # before revisions existed may have. No cascade: deleting a shipment must not silently delete its history.
        conn.execute("""CREATE TABLE IF NOT EXISTS follow_up_history (
            shipment_id BIGINT NOT NULL REFERENCES shipments(id),
            case_revision BIGINT NOT NULL CHECK (case_revision BETWEEN 0 AND 9007199254740990),
            case_status TEXT, notes TEXT, written_at TIMESTAMPTZ, replaced_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY(shipment_id,case_revision),
            CHECK (case_revision = 0 OR (case_status IS NOT NULL AND notes IS NOT NULL AND written_at IS NOT NULL)))""")
    print("Workspace tables ready.")


def signin_configured():
    return bool(os.getenv("WORKSPACE_USER", "").strip() and os.getenv("SECRET_KEY")
                and (os.getenv("WORKSPACE_PASSWORD", "").strip() or os.getenv("WORKSPACE_PASSWORD_HASH", "").strip()))


def user_ok(username):
    expected = os.getenv("WORKSPACE_USER", "").strip()
    return bool(expected) and hmac.compare_digest(expected.encode(), (username or "").strip().encode())


def password_ok(password):
    """Check the sign-in password. A plain WORKSPACE_PASSWORD (private Render setting) is simplest;
    otherwise WORKSPACE_PASSWORD_HASH. A hash pasted with stray spaces or quotes still works, and a
    malformed hash refuses sign-in (401) instead of crashing every page with a 500."""
    plain = os.getenv("WORKSPACE_PASSWORD", "").strip()
    if plain:
        return hmac.compare_digest(plain.encode(), (password or "").encode())
    stored = os.getenv("WORKSPACE_PASSWORD_HASH", "").strip().strip("\"'").strip()
    try:
        return bool(stored) and check_password_hash(stored, password or "")
    except ValueError:
        app.logger.warning("WORKSPACE_PASSWORD_HASH is not a valid password hash")
        return False


def signed_in(auth):
    if not auth:
        return False
    good_user, good_password = user_ok(auth.username), password_ok(auth.password)
    if not (good_user and good_password):
        # Which part failed, never the values: shown in the Render logs to fix a setting.
        app.logger.warning("sign-in refused: username %s, password %s",
                           "ok" if good_user else "does not match WORKSPACE_USER",
                           "ok" if good_password else "does not match")
    return good_user and good_password


def signin_settings():
    """Which sign-in settings exist (yes/no only, never values), for fixing a deployment."""
    stored = os.getenv("WORKSPACE_PASSWORD_HASH", "").strip().strip("\"'").strip()
    try:
        check_password_hash(stored, "") if stored else None
        hash_valid = bool(stored) and stored.count("$") == 2
    except ValueError:
        hash_valid = False
    raw_user = os.getenv("WORKSPACE_USER", "")
    return {"username_set": bool(raw_user.strip()), "username_had_spaces": raw_user != raw_user.strip(),
            "plain_password_set": bool(os.getenv("WORKSPACE_PASSWORD", "").strip()),
            "password_hash_set": bool(stored), "password_hash_valid": hash_valid,
            "secret_key_set": bool(os.getenv("SECRET_KEY")), "signin_ready": signin_configured()}


def protected(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if live() or inventory_enabled() or shopify_source.enabled() or ssk_source.enabled():
            if live() and not ready():
                return jsonify(error="Live workspace is not configured. No shipment data is exposed."), 503
            if inventory_enabled() and not inventory_ready():
                return jsonify(error="Inventory access is not configured."), 503
            if shopify_source.enabled() and not shopify_ready():
                return jsonify(error="Shopify access is not configured."), 503
            if ssk_source.enabled() and not ssk_ready():
                return jsonify(error="ShipSidekick access is not configured."), 503
            auth = request.authorization
            if not signed_in(auth):
                return Response("Sign in to your Shipmode workspace.", 401, {"WWW-Authenticate": 'Basic realm="Shipmode workspace", charset="UTF-8"'})
        return fn(*args, **kwargs)
    return wrapper


def writable(fn):
    @wraps(fn)
    @protected
    def wrapper(*args, **kwargs):
        if not live():
            return jsonify(error="Sample workspace is read-only. Connect private storage and sign-in before adding real shipment data."), 409
        if not csrf_ok():
            return jsonify(error="Refresh the workspace and try again."), 403
        return fn(*args, **kwargs)
    return wrapper


def csrf_ok():
    """The page's CSRF token, checked the same way for every state-changing or POST endpoint."""
    expected = session.get("csrf", "")
    return bool(expected) and hmac.compare_digest(expected, request.headers.get("X-CSRF-Token", ""))


@app.after_request
def secure(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    return compress(response)


def compress(response):
    """Gzip large JSON responses (the ShipSidekick queue can be megabytes); the browser unpacks them."""
    if (response.mimetype != "application/json" or response.direct_passthrough
            or request.accept_encodings["gzip"] <= 0  # honours q-values, e.g. "gzip;q=0" means no
            or "Content-Encoding" in response.headers):
        return response
    body = response.get_data()
    if len(body) < 20_000:
        return response
    response.set_data(gzip.compress(body, compresslevel=5))
    response.headers["Content-Encoding"] = "gzip"
    response.headers["Vary"] = "Accept-Encoding"
    return response


@app.get("/signin-check")
def signin_check():
    """Public yes/no list of which sign-in settings are present. Contains no values."""
    return signin_settings()


@app.get("/")
@protected
def home():
    session.setdefault("csrf", secrets.token_hex(24))
    return render_template("workspace.html", csrf=session["csrf"])


def clarifications_signed_in():
    """The clarifications page always needs the workspace sign-in, even in sample mode: it shows real
    client questions. Fails closed when sign-in is not configured."""
    if not signin_configured():
        return jsonify(error="Sign-in is not configured. Clarifications are not shown."), 503
    auth = request.authorization
    if not signed_in(auth):
        return Response("Sign in to your Shipmode workspace.", 401,
                        {"WWW-Authenticate": 'Basic realm="Shipmode workspace", charset="UTF-8"'})
    return None


@app.get("/clarifications")
def clarifications_page():
    """Issue #54: the warehouse's list of open questions. Read-only."""
    denied = clarifications_signed_in()
    if denied:
        return denied
    return render_template("clarifications.html")


@app.get("/api/clarifications")
def clarifications_data():
    denied = clarifications_signed_in()
    if denied:
        return denied
    now = datetime.now(ZoneInfo("America/New_York"))
    result = clarifications.read(now.date(), fresh=request.args.get("fresh") == "1")
    if "error_code" in result:
        return jsonify(error_code=result["error_code"], error=result["error"]), 503
    auto_note = None
    if inventory_enabled():
        try:
            sources = read_incoming([client["id"] for client in CLIENTS], now.date())
            result = clarifications.with_auto(result, sources, now.date())
            failed = [s["id"] for s in sources if "error_code" in s]
            if failed:
                auto_note = "Automatic checks could not read: " + ", ".join(failed)
        except (ValueError, KeyError, json.JSONDecodeError):
            auto_note = "Automatic checks are not configured."
    else:
        auto_note = "Automatic checks from the Incoming Stocks tabs are off."
    checked = now.strftime("%a %b %-d, %-I:%M %p ET")
    payload = {key: value for key, value in result.items() if key != "items"}  # never mutate the cached read
    return {**payload, "checked": checked, "auto_note": auto_note,
            "slack_text": clarifications.slack_text(payload, checked), "writes": "disabled"}


KNOWLEDGEBASE = [
    {"id": "CS-014", "slug": "claude-slack-ssk", "url": "/knowledgebase/claude-slack-ssk",
     "title": "Answer client questions with Claude, Slack and ShipSidekick",
     "summary": "Connect Slack and Google Drive to your own Claude account, check stock against ShipSidekick in this workspace, and use the prompt library and EOD report format.",
     "keywords": "claude slack shipsidekick ssk inventory sheets client questions eod report setup orlando",
     "updated": "Oct 30, 2026"},
]


@app.get("/knowledgebase")
@protected
def knowledgebase():
    """Team guides. Static content only; reads no client data."""
    return render_template("knowledgebase.html", guides=KNOWLEDGEBASE)


@app.get("/knowledgebase/<slug>")
@protected
def knowledgebase_guide(slug):
    if slug not in {guide["slug"] for guide in KNOWLEDGEBASE}:
        return Response("Guide not found.", 404)
    return render_template(f"kb/{slug}.html")


@app.get("/api/health")
def health():
    # A scheduled keep-awake ping lands here; it also refreshes the ShipSidekick store reads in the
    # background (never blocking, same opt-in as SSK_WARM_ON_START), so No Movement opens with recent data.
    warm_shipsidekick()
    return {"message": "Success! Your application is online.", "version": "workspace-1"}


@app.get("/api/workspace")
@protected
def workspace():
    if live():
        with db() as conn:
            records = [dict(record, id=identity) for identity, record in conn.execute("SELECT id,record FROM shipments ORDER BY id").fetchall()]
    elif ssk_source.enabled():
        # Issue #17: real shipments pulled read-only from each store's ShipSidekick account; no database.
        stores = ssk_source.queue_snapshot([client["id"] for client in CLIENTS])
        records, sources = [], []
        for store in stores:
            if store.get("loading"):
                sources.append({"client_id": store["id"], "loading": True})
                continue
            if "error_code" in store:
                sources.append({"client_id": store["id"], "error_code": store["error_code"], "error": store["error"]})
                continue
            records.extend(store["rows"])
            sources.append({"client_id": store["id"], "shipments": len(store["rows"]),
                            "truncated": store["truncated"], "skipped_statuses": store["skipped_statuses"],
                            "unread": store.get("unread"),  # without it the page calls the client unclear
                            "left_out": store.get("left_out", 0), "order_date_unknown": store.get("order_date_unknown", 0),
                            "environment": store["environment"], "fetched_at": store["fetched_at"]})
        return {"mode": "ssk", "clients": CLIENTS, "sources": sources, "queue_start": ssk_source.QUEUE_START.isoformat(),
                "not_connected": [src["client_id"] for src in sources if src.get("error_code") == "not_configured"],
                "loading": any(src.get("loading") for src in sources),
                "shipments": [classify(dict(row, id=index + 1)) for index, row in enumerate(records)],
                # The age of the data, not of this request: the oldest finished store read (a page served
                # from the background cache must never look fresher than the ShipSidekick read behind it).
                "as_of": min((src["fetched_at"] for src in sources if src.get("fetched_at")), default=utcnow().isoformat()),
                "writes": "disabled", "shopify_orders": shopify_order_clients(),
                "daily_orders": daily_order_clients(),
                "integration": "ShipSidekick API (read-only)"}
    else:
        records = sample_shipments()
    # A client with no shipment source in this mode is "not connected", never an empty (zero) queue.
    # A client added after the original set stays "not connected" in every mode: a webhook secret
    # only permits future events, and nothing yet records that its feed was initialised (#88 review).
    not_connected = [client.id for client in registry.ROSTER if not client.demo]
    return {"mode": "live" if live() else "demo", "clients": CLIENTS, "not_connected": not_connected,
            "shipments": [classify(row) for row in records], "as_of": utcnow().isoformat(),
            "integration": "Awaiting verified ShipSidekick connection", "shopify_orders": shopify_order_clients(),
            "daily_orders": daily_order_clients()}


@app.get("/api/registry")
@protected
def client_registry():
    """#88: the client roster, each client's rule status, and which private sources are set up.
    Read-only. Never returns a setting's value, ID, URL or secret."""
    return {**registry.snapshot(), "as_of": utcnow().isoformat(), "writes": "disabled"}


@app.get("/api/inventory")
@protected
def inventory():
    if not inventory_enabled():
        return jsonify(error="Google Sheets inventory is not connected."), 503
    selected = request.args.get("client_id", "all")
    client_ids = [client["id"] for client in CLIENTS]
    if selected != "all" and selected not in client_ids:
        return jsonify(error="Unknown client."), 400
    try:
        return {"sources": read_dashboards(client_ids if selected == "all" else [selected]),
                "as_of": utcnow().isoformat()}
    except (ValueError, KeyError, json.JSONDecodeError):
        return jsonify(error="Inventory configuration is invalid or incomplete."), 503


@app.get("/api/incoming")
@protected
def incoming():
    """Read-only incoming shipments for one client. Incoming units are never added to on-hand."""
    if not inventory_enabled():
        return jsonify(error="Google Sheets inventory is not connected."), 503
    selected = request.args.get("client_id", "")
    if selected not in {client["id"] for client in CLIENTS}:
        return jsonify(error="Choose one client."), 400
    try:
        source = read_incoming([selected], datetime.now(ZoneInfo("America/New_York")).date())[0]
    except (ValueError, KeyError, json.JSONDecodeError):
        return jsonify(error="Inventory configuration is invalid or incomplete."), 503
    return {"source": source, "as_of": utcnow().isoformat()}


@app.get("/api/inbound/queue")
@protected
def inbound_queue_view():
    """#85 A0: inbound check queue proposed from the current Incoming Stocks reads. Read-only:
    nothing is stored, sent, requested or closed. One shared sign-in sees every client (owner-only
    view); `client_id` only filters what is shown and is not authorization."""
    if not inventory_enabled():
        return jsonify(error="Google Sheets inventory is not connected."), 503
    selected = request.args.get("client_id", "all")
    if selected != "all" and registry.get(selected) is None:
        return jsonify(error="Unknown client."), 400
    ids = registry.ids() if selected == "all" else [selected]
    today = datetime.now(ZoneInfo("America/New_York")).date()
    try:
        sources = read_incoming(ids, today)
    except (ValueError, KeyError, json.JSONDecodeError):
        return jsonify(error="Inventory configuration is invalid or incomplete."), 503
    names = {client.id: client.name for client in registry.ROSTER}
    queue = inbound_queue.build_queue(sources, names, today, inbound_policy.load())
    return {**queue, "as_of": utcnow().isoformat(), "writes": "disabled", "sends": "none",
            "access": "Owner-only view: one shared sign-in sees every client."}


@app.get("/api/inventory/evidence")
@protected
def inventory_evidence():
    """#86 slice A: one client's per-SKU evidence, each source separate and labelled. Read-only.
    Physical on-hand stays UNKNOWN; incoming is never added; a missing source is UNAVAILABLE."""
    client_id = request.args.get("client_id", "")
    if registry.get(client_id) is None:
        return jsonify(error="Choose one client."), 400
    rules = client_rules.package(client_id)
    if rules is None:
        return {"client_id": client_id, "skus": [], "rule_status": "NONE", "writes": "disabled",
                "note": "No SKU rules for this client yet, so no SKU can be matched. Nothing is shown as zero."}
    today = datetime.now(ZoneInfo("America/New_York")).date()
    sheet = ssk_error = ledger_result = incoming_result = compare = None
    try:
        if inventory_enabled():
            sheet = read_dashboards([client_id])[0]
            incoming_result = read_incoming([client_id], today)[0]
        if ledger_enabled():
            ledger_result = calculate_clients([client_id])[0]
    except (ValueError, KeyError, json.JSONDecodeError):
        return jsonify(error="Inventory configuration is invalid or incomplete."), 503
    store = ssk_source.read_stores([client_id])[0] if ssk_source.enabled() else None
    if store is None:
        ssk_error = "ShipSidekick is not connected."
    elif "error_code" in store:
        ssk_error = "ShipSidekick did not load: " + store["error"]
    usable_sheet = sheet if sheet and not sheet.get("error") else None
    compare = ssk_check.compare(client_id, [] if ssk_error else store["levels"], usable_sheet,
                                False if ssk_error else store["truncated"])
    if not ssk_error:
        compare["fetched_at"] = store.get("fetched_at")
    result = evidence.combine(client_id, list(rules.skus), getattr(rules, "labels", {}) or {}, compare, sheet,
                              ssk_error, ledger_result, incoming_result, registry.rule_status(client_id))
    return {**result, "rule_status": registry.rule_status(client_id), "as_of": utcnow().isoformat(),
            "writes": "disabled"}


@app.get("/api/daily-update")
@protected
def daily_update():
    """Draft text for one client's Slack update. Nothing is sent; staff review and copy it."""
    if not inventory_enabled():
        return jsonify(error="Google Sheets inventory is not connected."), 503
    selected = request.args.get("client_id", "")
    names = {client["id"]: client["name"] for client in CLIENTS}
    if selected not in names:
        return jsonify(error="Choose one client."), 400
    try:
        source = read_dashboards([selected])[0]
        if source.get("error"):
            return jsonify(error=f"{names[selected]} inventory did not load: {source['error']}"), 409
        extra = read_incoming([selected], datetime.now(ZoneInfo("America/New_York")).date())[0]
    except (ValueError, KeyError, json.JSONDecodeError):
        return jsonify(error="Inventory configuration is invalid or incomplete."), 503
    return {**build_update(names[selected], source, None if extra.get("error") else extra),
            "incoming_error": extra.get("error") or (None if extra.get("available") else
                                                      "This client's workbook has no Incoming Stocks tab."),
            "sheet_read_at": source.get("fetched_at")}


def csrf_checked(fn):
    """Signed-in POST that changes nothing stored, but still needs the page's CSRF token."""
    @wraps(fn)
    @protected
    def wrapper(*args, **kwargs):
        if not csrf_ok():
            return jsonify(error="Refresh the workspace and try again."), 403
        return fn(*args, **kwargs)
    return wrapper


def warehouse_today():
    return datetime.now(ZoneInfo("America/New_York")).date()


def daily_sales_rows(client_id):
    """The client's own Daily Sales tab (the ShipSidekick export already in its Sheet), read-only.
    Returns ((rows, sheet_row_numbers), None) or (None, reason)."""
    try:
        sources, credentials = inventory_source.source_config()
        sheet_id = sources.get(client_id)
        if not (isinstance(sheet_id, str) and SHEET_ID.fullmatch(sheet_id)):
            return None, "This client's workbook is not mapped in the private settings."
        return ledger_sources.SheetReader(sheet_id, credentials).daily_sales(numbered=True), None
    except inventory_source.SourceError as error:
        app.logger.warning("eod daily sales failed client=%s code=%s status=%s", client_id, error.code, error.status)
        return None, "The Daily Sales tab could not be read: " + ledger_sources.ERRORS.get(error.code, ledger_sources.ERRORS["read_failed"])


@app.post("/api/eod-report")
@csrf_checked
def eod_report():
    """#9: standard EOD report for one client: Sheet values, ShipSidekick cross-check, dashboard
    image, Slack draft. Reads only that client's Sheet. Nothing is stored or sent; the draft is for a
    person to review and post."""
    if not inventory_enabled():
        return jsonify(error="Google Sheets inventory is not connected."), 503
    body = request.get_json(silent=True)
    if body is None:
        body = {}
    if not isinstance(body, dict):
        return jsonify(error="Send the report request as a JSON object."), 400
    selected = body.get("client_id", "")
    names = {client["id"]: client["name"] for client in CLIENTS}
    if selected not in names:
        return jsonify(error="Choose one client."), 400
    if body.get("csv") is not None and not isinstance(body["csv"], str):
        return jsonify(error="Provide the CSV as text."), 400
    confirmed = body.get("no_shipments_confirmed") is True
    try:
        # A confirmation is checked against the Sheet as it is now, never the 45-second cache.
        source = read_dashboards([selected], fresh=confirmed)[0]
        if source.get("error"):
            return jsonify(error=f"{names[selected]} inventory did not load: {source['error']}"), 409
        # Incoming flags (e.g. past expected date) are judged on the report's own date, not today.
        today = warehouse_today()
        report_day = daily_orders.sheet_day(source.get("as_of")) or today
        extra = read_incoming([selected], report_day, fresh=confirmed)[0]
        if body.get("csv") is not None:  # an uploaded CSV is the override, even when it is empty
            reader = csv.DictReader(io.StringIO(body["csv"].lstrip("\ufeff")))
            # Only the audit columns are kept: customer names and addresses in an export are never loaded.
            rows = [{name: row.get(name) or "" for name in eod.REQUIRED_COLUMNS} for row in reader]
            missing, label = "", str(body.get("csv_name") or "uploaded CSV")[:120]
            numbers, columns = None, reader.fieldnames or []
        else:
            (sales, missing), label = daily_sales_rows(selected), "Daily Sales tab"
            rows, numbers = sales if sales is not None else (None, None)
            columns = None  # the reader already requires every audit column
    except csv.Error:
        return jsonify(error="The uploaded CSV can't be read. Export it again as a UTF-8 CSV."), 400
    except (ValueError, KeyError, json.JSONDecodeError):
        return jsonify(error="Inventory configuration is invalid or incomplete."), 503
    # The warehouse confirmation is for the date the person saw; a Sheet that moved on since needs a new one.
    stale_confirmation = confirmed and body.get("as_of") != source.get("as_of")
    result = eod_check(selected, source, rows, csv_name=label, missing_reason=missing or "",
                       row_numbers=numbers, columns=columns,
                       no_shipments_confirmed=confirmed and not stale_confirmation)
    extra_reasons = []
    if stale_confirmation:
        extra_reasons.append(f"'No shipments confirmed' was for {body.get('as_of') or 'another date'}; "
                             f"the Sheet is now as of {source.get('as_of') or 'an unknown date'}. Confirm again.")
    result["reasons"] += extra_reasons
    incoming = None if extra.get("error") else extra
    report = build_report(selected, names[selected], source, result, incoming, extra.get("error"),
                          incoming_backdated=report_day != today)
    image = base64.b64encode(render_png(names[selected], source, report["status"])).decode()
    try:
        # #81: optional diagnostic export of exactly these inputs. Never stored, never a sent record.
        package = report_package.freeze(
            selected, names[selected], source, rows, csv_name=label, row_numbers=numbers, columns=columns,
            missing_reason=missing or "", no_shipments_confirmed=confirmed and not stale_confirmation,
            extra_reasons=extra_reasons, incoming=incoming, incoming_error=extra.get("error"),
            incoming_backdated=report_day != today, report_text=report["text"])
        package_error = None
    except report_package.PackageError as error:
        package, package_error = None, str(error)
    return {"report": report, "draft": slack_draft(selected, report), "image": f"data:image/png;base64,{image}",
            "sheet_read_at": source.get("fetched_at"), "writes": "disabled",
            "diagnostic_package": package, "diagnostic_package_error": package_error}


@app.post("/api/eod-report/verify")
@csrf_checked
def eod_report_verify():
    """#81: compare an optional diagnostic package with a re-run under the current code and rules.
    Reads no Sheet, stores nothing, writes nothing, and never logs the package."""
    if request.content_length and request.content_length > report_package.MAX_BYTES:
        return jsonify(error="The diagnostic package is too large."), 400
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(error="Send the client and the diagnostic package as a JSON object."), 400
    names = {client["id"]: client["name"] for client in CLIENTS}
    if body.get("client_id") not in names:
        return jsonify(error="Choose one client."), 400
    try:
        return {"verification": report_package.verify(body.get("package"), body["client_id"]), "writes": "disabled"}
    except report_package.PackageError as error:
        return jsonify(error=str(error)), 400


@app.get("/api/inventory/calculated")
@protected
def calculated_inventory():
    """Read-only calculated balances (ledger shadow check). Never writes anywhere."""
    if not ledger_enabled():
        return jsonify(error="Calculated inventory is switched off."), 503
    selected = request.args.get("client_id", "all")
    client_ids = [client["id"] for client in CLIENTS]
    if selected != "all" and selected not in client_ids:
        return jsonify(error="Unknown client."), 400
    try:
        return {"clients": calculate_clients(client_ids if selected == "all" else [selected]),
                "as_of": utcnow().isoformat(), "writes": "disabled"}
    except (ValueError, KeyError, json.JSONDecodeError):
        return jsonify(error="Inventory configuration is invalid or incomplete."), 503


def always_signed_in(fn):
    """Sign-in even when every connection is off: a comparison is private in any mode."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not signin_configured():
            return jsonify(error="Sign-in is not configured. Nothing is compared."), 503
        if not signed_in(request.authorization):
            return Response("Sign in to your Shipmode workspace.", 401, {"WWW-Authenticate": 'Basic realm="Shipmode workspace", charset="UTF-8"'})
        return fn(*args, **kwargs)
    return wrapper


def refused(error):
    return jsonify(error=str(error), code=error.code), error.status


@app.get("/api/inventory/sales-parity")
@always_signed_in
def sales_parity():
    """#100: the state of the one-day ShipSidekick vs. Daily Sales comparison. Never reads either source."""
    try:
        return ssk_compare.view(ssk_compare.prepare(request.args.get("client_id"), request.args.get("date"), warehouse_today()))
    except ssk_compare.Refused as error:
        return refused(error)


@app.post("/api/inventory/sales-parity")
@always_signed_in
def start_sales_parity():
    """#100: starts that comparison for the one client and day the private settings allow. Read-only."""
    if not csrf_ok():
        return jsonify(error="Refresh the workspace and try again."), 403
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(error="Send the client and day as a JSON object."), 400
    try:
        job = ssk_compare.prepare(body.get("client_id"), body.get("date"), warehouse_today())
        ssk_compare.start(job, lambda: daily_sales_rows(job.client_id))
    except ssk_compare.Refused as error:
        return refused(error)
    return ssk_compare.view(job), 202


@app.get("/api/inventory/ssk-stock")
@always_signed_in
def stock_snapshot():
    """#16: the state of the one-client ShipSidekick stock check. Never reads ShipSidekick."""
    try:
        return ssk_stock.view(ssk_stock.prepare(request.args.get("client_id")))
    except ssk_stock.Refused as error:
        return refused(error)


@app.post("/api/inventory/ssk-stock")
@always_signed_in
def start_stock_snapshot():
    """#16: starts that check for the one client the private settings allow. Read-only."""
    if not csrf_ok():
        return jsonify(error="Refresh the workspace and try again."), 403
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(error="Send the client as a JSON object."), 400
    try:
        job = ssk_stock.prepare(body.get("client_id"))
        ssk_stock.start(job)
    except ssk_stock.Refused as error:
        return refused(error)
    return ssk_stock.view(job), 202


@app.get("/api/shopify/sku-check")
@protected
def shopify_sku_check():
    """Read-only Shopify catalog vs. each client's own SKU rules. Never writes to Shopify."""
    if not shopify_source.enabled():
        return jsonify(error="Shopify is not connected."), 503
    selected = request.args.get("client_id", "all")
    client_ids = [client["id"] for client in CLIENTS]
    if selected != "all" and selected not in client_ids:
        return jsonify(error="Unknown client."), 400
    try:
        catalogs = shopify_source.read_catalogs(client_ids if selected == "all" else [selected])
    except (ValueError, KeyError, json.JSONDecodeError):
        return jsonify(error="Shopify configuration is invalid or incomplete."), 503
    clients = []
    for catalog in catalogs:
        if "error_code" in catalog:
            clients.append({"client_id": catalog["id"], "error_code": catalog["error_code"], "error": catalog["error"]})
            continue
        result = sku_check.check(catalog["id"], catalog["variants"])
        warnings = []
        if catalog["truncated"]:
            warnings.append(f"Store has more than {shopify_source.PAGE_SIZE * shopify_source.MAX_PAGES:,} variants; the rest were not checked.")
        if catalog["missing_scopes"]:
            warnings.append("Not granted yet (needed for later order checks): " + ", ".join(catalog["missing_scopes"]))
        clients.append(dict(result, warnings=warnings, truncated=catalog["truncated"], fetched_at=catalog["fetched_at"]))
    return {"clients": clients, "as_of": utcnow().isoformat(), "writes": "disabled"}


@app.get("/api/shopify/order")
@protected
def shopify_order():
    """#13: the Shopify order behind one ShipSidekick shipment, read on demand. Read-only.
    The shipping address goes only to this signed-in response (no-store); it is never cached,
    logged or exported."""
    if not shopify_source.enabled():
        return jsonify(error="Shopify is not connected."), 503
    if not ssk_source.enabled():
        return jsonify(error="Needs the ShipSidekick shipment queue."), 503
    client_id, shipment_id = request.args.get("client_id", ""), request.args.get("shipment", "")
    if client_id not in [client["id"] for client in CLIENTS] or not shipment_id or len(shipment_id) > 64:
        return jsonify(error="Choose one shipment."), 400
    try:
        store = ssk_source.read_shipments(client_id)
    except ssk_source.SourceError as error:
        return jsonify(error=ssk_source.ERRORS.get(error.code, ssk_source.ERRORS["read_failed"])), 502
    # ShipSidekick's own shipment id: unique, unlike a tracking number reused across carriers.
    matches = [row for row in store["rows"] if row.get("ssk_id") == shipment_id]
    if len(matches) != 1:
        return jsonify(error="That shipment is not (uniquely) in this client's current queue."), 404
    shipment = matches[0]
    name = shipment.get("order_number")
    if "order" in shipment.get("unread", ()):
        return jsonify(error="This shipment's order number could not be read, so Shopify was not searched."), 422
    if not name:
        return {"order": None, **order_check.check(client_id, shipment, [], unlinked=True), "writes": "disabled"}
    # A voided label (shown as cancelled) is not a parcel: its replacement is the only shipment.
    key = shopify_source._name_key(name)
    # A shipment without a usable ID may be a repeat, and an unreadable void may be a void: neither proves a split (#132).
    same_order = sum(shopify_source._name_key(row.get("order_number")) == key and row.get("carrier_status") != "cancelled"
                     and not {"id", "void"} & set(row.get("unread", ())) for row in store["rows"])
    try:
        found = shopify_source.read_order(client_id, name)
    except shopify_source.SourceError as error:
        shopify_source.failure(client_id, error.code, error.status)
        return jsonify(error=shopify_source.ERRORS[error.code]), 502
    except shopify_source.InvalidOrderName:
        return jsonify(error="This shipment's order number cannot be looked up in Shopify."), 422
    except (ValueError, KeyError, json.JSONDecodeError):
        return jsonify(error="Shopify configuration is invalid or incomplete."), 503
    orders = found["orders"]
    queue_complete = not store.get("truncated") and not store.get("skipped_statuses") and ssk_source.contents_proven(store)
    result = order_check.check(client_id, shipment, orders, same_order, complete=found["complete"],
                               queue_complete=queue_complete,
                               search_complete=found["search_complete"])
    unique = len(orders) == 1 and found["search_complete"]
    return {"order": orders[0] if unique else None, "matches": len(orders), **result, "writes": "disabled"}


@app.get("/api/shopify/daily-orders")
@protected
def shopify_daily_orders():
    """#14: one client's Shopify orders for one day vs. EOD shipped vs. the Sheet. Read-only and
    display-only: nothing changes the EOD, the ledger, Shopify or the Sheets. No customer fields.
    The read runs in the background; the page polls until the status is done or failed."""
    if not shopify_source.enabled():
        return jsonify(error="Shopify is not connected."), 503
    if not inventory_enabled():
        return jsonify(error="Needs the Google Sheets connection (Daily Sales and Dashboard)."), 503
    client_id = request.args.get("client_id", "")
    if client_id not in [client["id"] for client in CLIENTS]:
        return jsonify(error="Choose one client."), 400
    today = datetime.now(ZoneInfo("America/New_York")).date()
    try:
        day = datetime.strptime(request.args.get("date", ""), "%Y-%m-%d").date()
    except ValueError:
        return jsonify(error="Choose a date."), 400
    if day > today or (today - day).days > 366:
        return jsonify(error="Choose a date in the last year, not in the future."), 400
    if client_id not in shopify_order_clients():
        return jsonify(error="No Shopify store is mapped for this client."), 503
    if client_rules.package(client_id) is None:
        # Nothing could be compared, so Shopify and the Sheets are never read for it.
        return jsonify(error="No SKU rules are defined for this client yet."), 409
    state = daily_orders.status(client_id, day, today)
    return state, 202 if state["status"] == "running" else 200


@app.get("/api/ssk/shipment-fields")
@protected
def ssk_shipment_fields():
    """Issue #17 discovery: which fields ShipSidekick shipments carry. Names and status words only."""
    if not ssk_source.enabled():
        return jsonify(error="ShipSidekick API is not connected."), 503
    client_id = request.args.get("client_id", "")
    if client_id not in [client["id"] for client in CLIENTS]:
        return jsonify(error="Choose one client."), 400
    key = ssk_source.api_key(client_id)
    if not key:
        return jsonify(error=ssk_source.ERRORS["not_configured"]), 503
    try:
        result = ssk_source.shipment_fields(key)
    except ssk_source.SourceError as error:
        ssk_source.failure(client_id, error.code, error.status)
        return jsonify(error=ssk_source.ERRORS[error.code]), 502
    app.logger.warning("ssk shipment fields client=%s %s", client_id, json.dumps(result, separators=(",", ":")))
    return dict(result, client_id=client_id, writes="disabled")


@app.get("/api/ssk/inventory")
@protected
def ssk_inventory():
    """Read-only ShipSidekick stock next to the client Sheet. Never writes to ShipSidekick."""
    if not ssk_source.enabled():
        return jsonify(error="ShipSidekick API is not connected."), 503
    selected = request.args.get("client_id", "all")
    client_ids = [client["id"] for client in CLIENTS]
    if selected != "all" and selected not in client_ids:
        return jsonify(error="Unknown client."), 400
    ids = client_ids if selected == "all" else [selected]
    with ThreadPoolExecutor(max_workers=2) as pool:
        # The two sources are independent; a slow Sheet must not delay ShipSidekick stock.
        sheet_future = pool.submit(read_dashboards, ids) if inventory_enabled() else None
        stores = pool.submit(ssk_source.read_stores, ids).result()
        sheets = {}
        if sheet_future:
            try:
                sheets = {source["id"]: source for source in sheet_future.result()}
            except (ValueError, KeyError, json.JSONDecodeError):
                sheets = {}
    clients = []
    for store in stores:
        if "error_code" in store:
            clients.append({"client_id": store["id"], "error_code": store["error_code"], "error": store["error"]})
            continue
        result = ssk_check.compare(store["id"], store["levels"], sheets.get(store["id"]), store["truncated"])
        warnings = []
        if store["truncated"]:
            warnings.append(f"More than {ssk_source.PAGE_SIZE * ssk_source.MAX_PAGES:,} inventory rows; the rest were not read.")
        if store["environment"] == "test":
            warnings.append("Reading ShipSidekick's TEST environment, not production.")
        clients.append(dict(result, warnings=warnings, environment=store["environment"], fetched_at=store["fetched_at"]))
    return {"clients": clients, "as_of": utcnow().isoformat(), "writes": "disabled"}


@app.get("/api/template.csv")
@protected
def template():
    return Response("order_number,tracking_number,carrier,fulfillment_status,carrier_status,shipped_at,label_created_at,last_movement_at\n", mimetype="text/csv", headers={"Content-Disposition": 'attachment; filename="shipment-import-template.csv"'})


@app.post("/api/import")
@writable
def import_csv():
    body = request.get_json(silent=True) or {}
    if not isinstance(body.get("csv"), str):
        return jsonify(error="Provide a CSV file."), 400
    try:
        rows = parse_csv(body["csv"], body.get("client_id"))
    except ValueError as error:
        return jsonify(error=str(error)), 400
    from psycopg.types.json import Jsonb
    inserted = updated = 0
    with db() as conn:
        for row in rows:
            key = (row["client_id"], row["carrier"], row["tracking_number"])
            # Serialize imports and webhook updates for the same tracking identity.
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("|".join(key),))
            found = conn.execute("SELECT id,record FROM shipments WHERE client_id=%s AND carrier=%s AND tracking_number=%s FOR UPDATE", key).fetchone()
            if found:
                identity, old = found
                # Manifests enrich dates/order metadata; they never overwrite newer carrier evidence or case work.
                for field in ("order_number", "fulfillment_status", "shipped_at", "label_created_at", "mission_number"):
                    if row.get(field) and row[field] != "unknown":
                        old[field] = row[field]
                if old.get("source") != "ShipSidekick":
                    incoming = parse_date(row.get("last_movement_at"))
                    existing = parse_date(old.get("last_movement_at"))
                    if incoming and (not existing or incoming > existing):
                        old["last_movement_at"] = row["last_movement_at"]
                        old["carrier_status"] = row["carrier_status"]
                    elif row["carrier_status"] in {"delivered", "cancelled"}:
                        old["carrier_status"] = row["carrier_status"]
                conn.execute("UPDATE shipments SET record=%s WHERE id=%s", (Jsonb(old), identity))
                updated += 1
            else:
                conn.execute("INSERT INTO shipments(client_id,carrier,tracking_number,record) VALUES(%s,%s,%s,%s)", (*key, Jsonb(row)))
                inserted += 1
    return {"inserted": inserted, "updated": updated}


MAX_REVISION = 2 ** 53 - 1  # the largest whole number the page can hold exactly


def _revision_ok(value):
    return type(value) is int and 0 <= value <= MAX_REVISION


CASE_STATUSES = {"open", "investigating", "carrier_contacted"}


def _storable(text):
    return not any(c == "\0" or "\ud800" <= c <= "\udfff" for c in text)


# The one form a review time is ever written in (update_case): a real UTC moment, to the second or the microsecond.
# The page holds the very same pattern (workspace.js, reviewTime). It bounds every part itself, because Python's and
# JavaScript's own date readers disagree about what else is a time.
REVIEW_TIME = r"(2\d{3})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])T([01]\d|2[0-3]):[0-5]\d:[0-5]\d(\.\d{6})?(Z|\+00:00)"


def _review_time_ok(value):
    found = isinstance(value, str) and re.fullmatch(REVIEW_TIME, value, re.ASCII)
    return bool(found) and int(found[3]) <= monthrange(int(found[1]), int(found[2]))[1]


def saved_follow_up(record):
    """The stored (status, note, revision), or None when it is damaged. Nothing damaged is ever repaired by a guess.

    Only a record that was never changed under a revision may lack a status, a note or a review time; every change
    writes all of them. The page applies the same rule (goodCase); both are tested on test_follow_up_shapes.json."""
    revision = record.get("case_revision", 0)
    if type(revision) is float and revision.is_integer():
        revision = int(revision)  # JSON has one kind of number: a stored 1.0 is 1, as the page reads it
    if not _revision_ok(revision) or revision and not {"case_status", "notes"} <= record.keys():
        return None
    status, notes, reviewed = record.get("case_status", "open"), record.get("notes", ""), record.get("reviewed_at")
    if not isinstance(status, str) or status not in CASE_STATUSES or not isinstance(notes, str) or not _storable(notes):
        return None
    if not _review_time_ok(reviewed) and (revision or reviewed is not None):
        return None
    return status, notes, revision


def checked_follow_up(found):
    """A shipment's row (client_id, carrier, tracking_number, record) as its stored (status, note, revision), or None
    when that is damaged or the record names another shipment. Saving and reading its history both ask this first."""
    *key, record = found
    if key != [record.get(k) for k in ("client_id", "carrier", "tracking_number")] or key[0] not in {c["id"] for c in CLIENTS}:
        return None
    return saved_follow_up(record)


HISTORY_PAGE = 50  # replaced versions in one answer; the page asks again for older ones


def history_days():
    """How many whole days a replaced follow-up is kept, or None. There is no default: the period is Gly's decision."""
    text = os.getenv("FOLLOW_UP_HISTORY_DAYS", "")
    return int(text) if re.fullmatch(r"[1-9]\d{0,3}", text, re.ASCII) and int(text) <= 3650 else None


def history_cutoff(now):
    """A version replaced at this moment or earlier has expired. The same rule for reading and for pruning."""
    return now - timedelta(days=history_days())


def follow_up_failure(error):
    """Logs a database failure and returns its code. Never its message: PostgreSQL quotes the row, and so the note."""
    code = getattr(error, "sqlstate", None)
    code = code if isinstance(code, str) and re.fullmatch(r"[0-9A-Z]{5}", code, re.ASCII) else ""
    app.logger.warning("follow-up database failure type=%s code=%s", type(error).__name__, code or "none")
    return code


@app.patch("/api/shipments/<int:identity>")
@writable
def update_case(identity):
    """Save a follow-up only over the version the person was looking at (#119).

    `case_revision` counts changes to the status and note alone, so a carrier update or an import is never a
    conflict. Records saved before it existed have none, which means 0."""
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    status, notes, seen = body.get("case_status"), body.get("notes"), body.get("case_revision")
    if not isinstance(status, str) or status not in CASE_STATUSES or not isinstance(notes, str) or len(notes) > 4000:
        return jsonify(error="Choose a valid case status and keep notes under 4,000 characters."), 400
    if not _storable(notes):
        return jsonify(error="The note contains a character that cannot be saved. Remove it and try again."), 400
    if not _revision_ok(seen):
        return jsonify(error="This page is out of date. Refresh it, then save again."), 400
    lines = lambda text: text.replace("\r\n", "\n").replace("\r", "\n")
    notes = lines(notes)
    try:
        return save_follow_up(identity, status, notes, seen)
    except Exception as error:  # the transaction is already undone, unless the answer to its commit was lost
        if follow_up_failure(error)[:2] in {"23", "42"}:  # refused by a rule or for a missing table: surely not saved
            return jsonify(error="The version being replaced could not be kept, so nothing was changed.", saved=False), 503
        return jsonify(error="The save could not be confirmed. Press Save again."), 503


def save_follow_up(identity, status, notes, seen):
    """One transaction under the shipment's row lock: the replaced version and the new one are both stored, or neither."""
    lines = lambda text: text.replace("\r\n", "\n").replace("\r", "\n")
    from psycopg.types.json import Jsonb
    with db() as conn:
        found = conn.execute("SELECT client_id,carrier,tracking_number,record FROM shipments WHERE id=%s FOR UPDATE", (identity,)).fetchone()
        if not found:
            return jsonify(error="Shipment not found."), 404
        record, stored = found[3], checked_follow_up(found)
        if not stored:
            return jsonify(error="The saved follow-up could not be checked, so nothing was changed.", saved=False), 503
        old_status, old_notes, revision = stored
        saved = lambda: {"id": identity, "client_id": record.get("client_id"), "case_status": record.get("case_status", "open"),
                         "notes": record.get("notes", ""), "case_revision": record.get("case_revision", 0), "reviewed_at": record.get("reviewed_at")}
        if seen > revision:
            return jsonify(error="This page does not match the saved follow-up. Refresh it, then save again."), 400
        if status == old_status and notes == lines(old_notes):
            return {"saved": True, "changed": False, **saved()}  # already so: a repeated save after a lost reply writes nothing
        if seen < revision:
            return jsonify(error="This follow-up was changed after you opened it. Yours is not saved.", conflict=saved()), 409
        if revision == MAX_REVISION:
            return jsonify(error="The saved follow-up could not be checked, so nothing was changed.", saved=False), 503
        if not history_days():
            return jsonify(error="Saving is off until it is decided how long replaced follow-ups are kept. Nothing was changed.", saved=False), 503
        now, written = utcnow(), record.get("reviewed_at")
        if written and datetime.fromisoformat(written.replace("Z", "+00:00")) > now:  # it cannot be kept with a true time
            return jsonify(error="The saved follow-up is dated later than now, so nothing was changed.", saved=False), 503
        conn.execute("INSERT INTO follow_up_history(shipment_id,case_revision,case_status,notes,written_at,replaced_at) VALUES(%s,%s,%s,%s,%s,%s)",
                     (identity, revision, record.get("case_status"), record.get("notes"), written, now))
        record.update(case_status=status, notes=notes, case_revision=revision + 1, reviewed_at=now.isoformat())
        conn.execute("UPDATE shipments SET record=%s WHERE id=%s", (Jsonb(record), identity))
        return {"saved": True, "changed": True, **saved()}


@app.get("/api/shipments/<int:identity>/follow-up-history")
@protected
def follow_up_history(identity):
    """Replaced versions of one follow-up, newest first. Asked for by hand; never part of the workspace answer or an export."""
    if not live():
        return jsonify(error="Earlier versions exist only in the live workspace."), 409
    before = request.args.get("before")
    if before is not None and not (re.fullmatch(r"[1-9]\d{0,15}", before, re.ASCII) and int(before) <= MAX_REVISION):
        return jsonify(error="Open the earlier versions again."), 400
    if not history_days():
        return jsonify(error="Earlier versions are off until it is decided how long they are kept."), 503
    unclear = jsonify(error="The earlier versions could not be checked, so none are shown."), 503
    if identity >= 2 ** 63:
        return jsonify(error="Shipment not found."), 404
    try:
        with db() as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")  # every answer below is from one moment
            found = conn.execute("SELECT client_id,carrier,tracking_number,record FROM shipments WHERE id=%s", (identity,)).fetchone()
            if not found:
                return jsonify(error="Shipment not found."), 404
            stored = checked_follow_up(found)
            if not stored:
                return unclear
            revision, now = stored[2], utcnow()
            cutoff = history_cutoff(now)
            # Every version still kept is checked, not only the page shown: a damaged one must never be counted as kept.
            kept, damaged = conn.execute("SELECT count(*), count(*) FILTER (WHERE (case_revision<%s AND replaced_at<=%s"
                                         " AND (case_status=ANY(%s) OR case_status IS NULL AND case_revision=0) AND (notes IS NOT NULL OR case_revision=0)"
                                         " AND (written_at BETWEEN '2000-01-01T00:00:00Z' AND replaced_at OR written_at IS NULL AND case_revision=0)) IS NOT TRUE)"
                                         " FROM follow_up_history WHERE shipment_id=%s AND replaced_at>%s",
                                         (revision, now, sorted(CASE_STATUSES), identity, cutoff)).fetchone()
            if damaged:
                return unclear
            rows = conn.execute("SELECT case_revision,case_status,notes,written_at,replaced_at FROM follow_up_history WHERE shipment_id=%s AND replaced_at>%s"
                                " AND case_revision<%s ORDER BY case_revision DESC LIMIT %s",
                                (identity, cutoff, min(revision, int(before or revision)), HISTORY_PAGE + 1)).fetchall()
        utc = lambda moment: moment and moment.astimezone(timezone.utc).isoformat()
        versions = [{"case_revision": number, "case_status": status, "notes": notes, "written_at": utc(written), "replaced_at": utc(replaced),
                     "expires_at": utc(replaced + timedelta(days=history_days()))} for number, status, notes, written, replaced in rows]
        # The rule for a stored follow-up, with a field that was never recorded left out as it was in the record.
        if not all(saved_follow_up({"case_revision": v["case_revision"], "reviewed_at": v["written_at"],
                                                  **{k: v[k] for k in ("case_status", "notes") if v[k] is not None}}) for v in versions):
            return unclear
    except Exception as error:
        follow_up_failure(error)
        return unclear
    more = len(versions) > HISTORY_PAGE
    versions = versions[:HISTORY_PAGE]
    return {"id": identity, "client_id": found[0], "case_revision": revision, "as_of": now.isoformat(), "versions": versions, "kept": kept,
            "unavailable": revision - kept, "next": versions[-1]["case_revision"] if more else None}


def history_command(work, confirm):
    """Runs one deletion and prints only a count or a fixed message, never what was stored."""
    if not live() or not ready():
        raise click.ClickException("Only for the configured live workspace. Nothing was changed.")
    try:
        with db() as conn:
            count = work(conn)
    except Exception as error:
        follow_up_failure(error)
        raise click.ClickException("The database did not confirm this. Run it again without --confirm to see what is left.") from None
    if count is None:
        raise click.ClickException("No such shipment. Nothing was changed.")
    click.echo(f"Replaced follow-ups deleted: {count}." if confirm else f"Replaced follow-ups that would be deleted: {count}. Nothing was changed; add --confirm to delete them.")


@app.cli.command("prune-follow-up-history")
@click.option("--confirm", is_flag=True, help="Delete them. Without this, only count them.")
def prune_follow_up_history(confirm):
    """Delete replaced follow-ups older than FOLLOW_UP_HISTORY_DAYS."""
    if not history_days():
        raise click.ClickException("FOLLOW_UP_HISTORY_DAYS is not a whole number from 1 to 3650. Nothing was changed.")

    def work(conn):
        if confirm:
            return conn.execute("DELETE FROM follow_up_history WHERE replaced_at<=%s", (history_cutoff(utcnow()),)).rowcount
        return conn.execute("SELECT count(*) FROM follow_up_history WHERE replaced_at<=%s", (history_cutoff(utcnow()),)).fetchone()[0]
    history_command(work, confirm)


@app.cli.command("delete-follow-up-history")
@click.argument("shipment")
@click.option("--confirm", is_flag=True, help="Delete them. Without this, only count them.")
def delete_follow_up_history(shipment, confirm):
    """Delete every replaced follow-up of one shipment ID. The current note, and any backup, are not touched."""
    if not re.fullmatch(r"[1-9]\d{0,18}", shipment, re.ASCII) or int(shipment) >= 2 ** 63:
        raise click.ClickException("Give one shipment ID, a whole number. Nothing was changed.")

    def work(conn):
        # The same lock a save takes, so a save comes wholly before or wholly after this.
        if not conn.execute("SELECT id FROM shipments WHERE id=%s FOR UPDATE", (int(shipment),)).fetchone():
            return None
        if confirm:
            return conn.execute("DELETE FROM follow_up_history WHERE shipment_id=%s", (int(shipment),)).rowcount
        return conn.execute("SELECT count(*) FROM follow_up_history WHERE shipment_id=%s", (int(shipment),)).fetchone()[0]
    history_command(work, confirm)


@app.post("/api/shipsidekick/<client_id>")
def webhook(client_id):
    if not live() or not ready():
        return jsonify(error="Live tracking is not enabled."), 503
    if client_id not in {c["id"] for c in CLIENTS}:
        return jsonify(error="Unknown client."), 404
    secret = os.getenv("SSK_WEBHOOK_SECRET_" + client_id.upper().replace("-", "_"))
    if not secret:
        return jsonify(error="Client connection is not configured."), 503
    signature = request.headers.get("X-SSK-Signature", "")
    expected = hmac.new(secret.encode(), request.get_data(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        return jsonify(error="Invalid webhook signature."), 401
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("id"), str) or not payload["id"] or len(payload["id"]) > 200:
        return jsonify(error="Missing event ID."), 400
    if payload.get("mode") != "production":
        return jsonify(ignored="Only production events enter the live queue."), 200
    try:
        incoming = tracker_update(payload)
    except (ValueError, TypeError, AttributeError) as error:
        return jsonify(error=str(error)), 422
    from psycopg.types.json import Jsonb
    key = (client_id, incoming["carrier"], incoming["tracking_number"])
    with db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("|".join(key),))
        added = conn.execute("INSERT INTO tracking_events(client_id,event_id) VALUES(%s,%s) ON CONFLICT DO NOTHING RETURNING event_id", (client_id, payload["id"])).fetchone()
        if not added:
            return {"duplicate": True}
        found = conn.execute("SELECT id,record FROM shipments WHERE client_id=%s AND carrier=%s AND tracking_number=%s FOR UPDATE", key).fetchone()
        identity, record = found if found else (None, {"client_id": client_id, "order_number": "", "fulfillment_status": "unknown", "case_status": "open", "notes": "", "shipped_at": None, "label_created_at": None, "events": []})
        old_stamp = parse_date(record.get("provider_event_at"))
        if not old_stamp or parse_date(incoming["provider_event_at"]) > old_stamp:
            old_movement = record.get("last_movement_at")
            merged_events = {json.dumps(e, sort_keys=True): e for e in record.get("events", []) + incoming["events"]}
            record.update(incoming)
            if old_movement and (not incoming["last_movement_at"] or parse_date(old_movement) > parse_date(incoming["last_movement_at"])):
                record["last_movement_at"] = old_movement
            record["events"] = sorted(merged_events.values(), key=lambda e: e["at"])[-100:]
        record.update(source="ShipSidekick", last_received_at=utcnow().isoformat())
        if identity:
            conn.execute("UPDATE shipments SET record=%s WHERE id=%s", (Jsonb(record), identity))
        else:
            conn.execute("INSERT INTO shipments(client_id,carrier,tracking_number,record) VALUES(%s,%s,%s,%s)", (*key, Jsonb(record)))
    return {"received": True}


@app.errorhandler(413)
def too_large(error):
    return jsonify(error="The file is too large. Maximum upload size is 5 MB."), 413


@app.errorhandler(500)
def service_error(error):
    return jsonify(error="The workspace could not load or save data. Please try again; contact the workspace administrator if it continues."), 500


def warm_shipsidekick():
    """Start the read-only ShipSidekick store reads when the server boots (opt-in with
    SSK_WARM_ON_START=true), so No Movement has data before anyone opens it and each store's
    result shows in the logs right after a deploy. Same background GET reads as the page."""
    if os.getenv("SSK_WARM_ON_START", "").lower() == "true" and ssk_source.enabled():
        ssk_source.queue_snapshot([client["id"] for client in CLIENTS])


warm_shipsidekick()
