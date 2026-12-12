"""PharmaTrail web app (Flask).

Viewer pages run every query as the read-only pharmatrail_viewer role, which can
only see published Part D tables and the approved-only v_public_* views.
Curator pages run as pharmatrail_curator, which can read the review tables but
can change data only through the audited curator_decide_match() function.

Run:  python3 app/app.py      (settings in environment variables, see README.md)
"""
import os
import re
import secrets
from contextlib import contextmanager
from decimal import Decimal
from functools import wraps
from pathlib import Path

import psycopg2
import psycopg2.extras
import psycopg2.pool
from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for

ROOT = Path(__file__).resolve().parent.parent
QUERIES_FILE = ROOT / "database" / "queries.sql"

# Keep database credentials outside the source tree. Supply both roles at runtime.
VIEWER_DSN = os.environ.get("VIEWER_DSN")
CURATOR_DSN = os.environ.get("CURATOR_DSN")
MIN_PEERS = 10
US_STATES = ["NJ", "NY"]

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")


# ------------------------------------------------------------------ database
def load_queries(path):
    text = path.read_text()
    found = re.finditer(r"^-- name: (\S+)\n(.*?)(?=^-- name:|\Z)", text, re.S | re.M)
    return {m.group(1): m.group(2).strip() for m in found}


QUERIES = load_queries(QUERIES_FILE)
_pools = {}


def pool(role):
    if role not in _pools:
        dsn = VIEWER_DSN if role == "viewer" else CURATOR_DSN
        if not dsn:
            raise RuntimeError(f"Set {role.upper()}_DSN before starting the app.")
        _pools[role] = psycopg2.pool.ThreadedConnectionPool(1, 8, dsn)
    return _pools[role]


@contextmanager
def connection(role):
    p = pool(role)
    conn = p.getconn()
    broken = False
    try:
        if role == "viewer":
            conn.set_session(readonly=True)   # second guard on top of the role's grants
        yield conn
    except (psycopg2.OperationalError, psycopg2.InterfaceError):
        broken = True
        raise
    finally:
        if not broken and not conn.closed:
            try:
                conn.rollback()
            except psycopg2.Error:
                broken = True
        # A hosted database that sleeps when idle (e.g. Neon) closes pooled connections:
        # throw a dead connection away instead of handing it to the next request.
        p.putconn(conn, close=broken or bool(conn.closed))


def query(name, role="viewer", **params):
    # Reads are retried once on a fresh connection if the pooled one had gone stale.
    for attempt in (1, 2):
        try:
            with connection(role) as conn:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(QUERIES[name], params)
                    return cur.fetchall()
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            if attempt == 2:
                raise


def query_one(name, role="viewer", **params):
    rows = query(name, role, **params)
    return rows[0] if rows else None


def execute(name, role, **params):
    # Writes are never retried blindly: first make sure the pooled connection is alive
    # (a cheap SELECT 1, retried once), then run the write exactly once.
    alive = False
    for attempt in (1, 2):
        try:
            with connection(role) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                    alive = True
                    cur.execute(QUERIES[name], params)
                conn.commit()
                return
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            if attempt == 2 or alive:
                raise


# ------------------------------------------------------------------ helpers
@app.template_filter("money")
def money(value):
    if value is None:
        return "Unavailable"
    return "${:,.2f}".format(Decimal(value))


@app.template_filter("num")
def num(value):
    return "{:,}".format(value) if value is not None else "Unavailable"


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


def check_csrf():
    if not session.get("csrf") or not secrets.compare_digest(request.form.get("csrf", "").encode(), session["csrf"].encode()):
        abort(400, "Form expired. Go back, reload the page and try again.")


def curator_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("curator_id"):
            return redirect(url_for("curator_login", next=request.path))
        g.curator_id = session["curator_id"]
        return view(*args, **kwargs)
    return wrapped


def valid_npi(npi):
    if not re.fullmatch(r"[0-9]{10}", npi or ""):
        abort(404)
    return npi


_site_counts = {}


def site_counts():
    """Home-page headline numbers; they change only when the data is reloaded."""
    if not _site_counts:
        row = query_one("V0_site_counts")
        _site_counts.update({k: float(v) for k, v in row.items()})
        _site_counts["physicians"] = int(row["physicians"])
    return _site_counts


# ------------------------------------------------------------------ viewer pages
@app.route("/")
def index():
    name = request.args.get("name", "").strip()
    state = request.args.get("state", "").strip().upper()
    results = None
    if name:
        # Strip LIKE wildcards and backslashes from each word; a word left empty would match everyone.
        words = [re.sub(r"[%_\\]", "", w) for w in re.split(r"\s+", name)]
        patterns = ["%" + w + "%" for w in words if w][:4]
        results = query("V1_search_providers", patterns=patterns, longest=max(patterns, key=len),
                        state=state if state in US_STATES else "") if patterns else []
    return render_template("index.html", name=name, state=state, states=US_STATES, results=results,
                           counts=None if results is not None else site_counts())


@app.route("/provider/<npi>")
def provider(npi):
    profile = query_one("V3_provider_profile", npi=valid_npi(npi))
    if not profile:
        abort(404)
    drugs = query("V2_provider_drugs", npi=npi)
    return render_template("provider.html", p=profile, drugs=drugs)


@app.route("/provider/<npi>/drug/<int:drug_id>")
def result(npi, drug_id):
    profile = query_one("V3_provider_profile", npi=valid_npi(npi))
    drug = query_one("V3b_drug", drug_id=drug_id)
    if not profile or not drug:
        abort(404)
    rate = query_one("V4_claim_rate", npi=npi, drug_id=drug_id)
    peers = query_one("V5_peer_median", npi=npi, drug_id=drug_id)
    peers_ok = peers and peers["peer_count"] >= MIN_PEERS
    identity = query_one("V6_payment_identity", npi=npi)
    matched = identity["approved_profiles"] > 0
    companies = named = records = None
    if matched:
        companies = query("V7_payments_by_company", npi=npi, drug_id=drug_id)
        named = query_one("V8_drug_named_payments", npi=npi, drug_id=drug_id)
        records = query("V9_payment_records", npi=npi, drug_id=drug_id)
    total = None
    if companies is not None:
        total = {"payments": sum(c["payments"] for c in companies),
                 "usd": sum((c["total_usd"] for c in companies), Decimal(0)),
                 "companies": len(companies)}
    return render_template(
        "result.html", p=profile, drug=drug, rate=rate, peers=peers, peers_ok=peers_ok,
        min_peers=MIN_PEERS, matched=matched, identity=identity, companies=companies,
        total=total, named=named, records=records, sources=query("V10_sources"))


@app.route("/methodology")
def methodology():
    return render_template("methodology.html", sources=query("V10_sources"), min_peers=MIN_PEERS)


# ------------------------------------------------------------------ curator pages
@app.route("/curator/login", methods=["GET", "POST"])
def curator_login():
    if request.method == "POST":
        check_csrf()
        email = request.form.get("email", "").strip()
        row = query_one("C0_login", "curator", email=email, password=request.form.get("password", ""))
        if row and row["curator_id"]:
            nxt = request.args.get("next", "")
            session.clear()
            session["curator_id"] = row["curator_id"]
            session["curator_email"] = email.lower()
            return redirect(nxt if nxt.startswith("/curator") else url_for("curator_queue"))
        flash("Email or password not recognised.", "error")
    return render_template("curator_login.html")


@app.route("/curator/logout", methods=["POST"])
def curator_logout():
    check_csrf()
    session.clear()
    return redirect(url_for("index"))


@app.route("/curator")
@curator_required
def curator_queue():
    return render_template("curator_queue.html", queue=query("C1_pending_queue", "curator"),
                           summary=query("C7_match_summary", "curator"))


@app.route("/curator/match/<profile_id>", methods=["GET", "POST"])
@curator_required
def curator_match(profile_id):
    if request.method == "POST":
        check_csrf()
        decision = request.form.get("decision")
        try:
            execute("C4_decide_match", "curator", curator_id=g.curator_id, profile_id=profile_id,
                    decision=decision, npi=request.form.get("npi", "").strip() or None,
                    method=request.form.get("method", "").strip(), note=request.form.get("note", "").strip())
        except psycopg2.Error as e:
            flash("Not saved: " + (e.diag.message_primary or "database error"), "error")
            return redirect(url_for("curator_match", profile_id=profile_id))
        flash(f"Profile {profile_id} marked {decision}. Audit entry written.", "ok")
        return redirect(url_for("curator_queue"))
    r = query_one("C2_profile", "curator", profile_id=profile_id)
    if not r:
        abort(404)
    candidates = query("C3_candidate_npis", "curator", first=r["first_name"] or "", last=r["last_name"] or "",
                       state=r["state"] or "")
    return render_template("curator_match.html", r=r, candidates=candidates)


@app.route("/curator/imports")
@curator_required
def curator_imports():
    return render_template("curator_imports.html", runs=query("C6_import_runs", "curator"))


@app.route("/curator/audit")
@curator_required
def curator_audit():
    return render_template("curator_audit.html", rows=query("C5_audit_log", "curator"))


@app.errorhandler(404)
def not_found(_):
    return render_template("message.html", title="Not found", text="That page or record does not exist."), 404


if __name__ == "__main__":
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", 5050)),
            debug=os.environ.get("FLASK_DEBUG") == "1")
