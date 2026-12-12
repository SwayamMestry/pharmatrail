"""PharmaTrail acceptance tests, organized by the Fall 2026 class project requirements.

Usage (from the project folder, with a local PostgreSQL database already loaded, for example by
setup_local.py):
    python3 tests/run_tests.py

The two role connection strings come from VIEWER_DSN / CURATOR_DSN in the environment, or else
from the .local.json that setup_local.py writes. The suite copies that database to a throwaway
`<name>_test` database (curator decisions write append-only audit rows, so they must not touch the
real one), adds four temporary curator accounts with random passwords to the copy, runs every check
through the real Flask app and the real database roles, prints a report and drops the copy.
Run it as an OS user that owns the database (it needs createdb). Stop the running app first:
PostgreSQL cannot copy a database that has open connections. Exit code 0 when every check passes.
Set LIVE_URL=https://... to record the deployed address.
"""
import json
import os
import random
import re
import secrets
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

import psycopg2
from psycopg2.extensions import make_dsn, parse_dsn

ROOT = Path(__file__).resolve().parent.parent
PG = os.environ.get("PG_BIN") or str(Path(shutil.which("createdb") or "/opt/homebrew/opt/postgresql@16/bin/createdb").parent)

if os.environ.get("VIEWER_DSN") and os.environ.get("CURATOR_DSN"):
    VIEWER_SRC, CURATOR_SRC = os.environ["VIEWER_DSN"], os.environ["CURATOR_DSN"]
elif (ROOT / ".local.json").exists():
    _local = json.loads((ROOT / ".local.json").read_text())
    VIEWER_SRC, CURATOR_SRC = _local["VIEWER_DSN"], _local["CURATOR_DSN"]
else:
    sys.exit("Set VIEWER_DSN and CURATOR_DSN, or run setup_local.py first so .local.json exists.")
SRC_DB = parse_dsn(VIEWER_SRC)["dbname"]
TEST_DB = SRC_DB + "_test"
ROLE_DSN = {"pharmatrail_viewer": make_dsn(VIEWER_SRC, dbname=TEST_DB),
            "pharmatrail_curator": make_dsn(CURATOR_SRC, dbname=TEST_DB)}
_host = {k: v for k, v in parse_dsn(VIEWER_SRC).items() if k in ("host", "port")}
# Owner connection for copying the database: DATABASE_URL if set (as in README step 2),
# otherwise the current OS user on the same host. Passed through PG* variables, not arguments.
_owner = parse_dsn(os.environ["DATABASE_URL"]) if os.environ.get("DATABASE_URL") else dict(_host)
_owner.pop("dbname", None)
_pg_env = dict(os.environ, **{"PG" + k.upper(): v for k, v in _owner.items()
                              if k in ("host", "port", "user", "password", "sslmode")})

subprocess.run([f"{PG}/dropdb", "--if-exists", TEST_DB], check=True, env=_pg_env)
subprocess.run([f"{PG}/createdb", "-T", SRC_DB, TEST_DB], check=True, env=_pg_env)
os.environ["VIEWER_DSN"] = ROLE_DSN["pharmatrail_viewer"]
os.environ["CURATOR_DSN"] = ROLE_DSN["pharmatrail_curator"]

sys.path.insert(0, str(ROOT / "app"))
import app as A  # noqa: E402

A.app.config["TESTING"] = True
admin = psycopg2.connect(make_dsn(dbname=TEST_DB, **_owner))
admin.autocommit = True

# Temporary curator accounts, only in the throwaway copy. Passwords are random per run.
CURATORS = ["anmol", "arun", "aryan", "swayam"]
PW = {w: f"test-{w}-{secrets.token_urlsafe(9)}" for w in CURATORS}
with admin.cursor() as _cur:
    for _w in CURATORS:
        _cur.execute("""INSERT INTO curator_user (email, password_hash)
                        VALUES (%s, crypt(%s, gen_salt('bf', 10)))
                        ON CONFLICT (email) DO UPDATE SET password_hash = EXCLUDED.password_hash, is_active = true""",
                     (f"{_w}@pharmatrail.test", PW[_w]))
random.seed(2026)
results = []  # (section, name, ok, detail)
section = "?"


def sql(q, *p):
    with admin.cursor() as cur:
        cur.execute(q, p)
        return cur.fetchall() if cur.description else None


def check(name, ok, detail=""):
    results.append((section, name, bool(ok), detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{('  — ' + detail) if detail else ''}")


def text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def viewer():
    return A.app.test_client()


def signed_in(email="swayam@pharmatrail.test", password=None):
    password = PW["swayam"] if password is None else password
    c = A.app.test_client()
    c.get("/curator/login")
    with c.session_transaction() as s:
        tok = s["csrf"]
    r = c.post("/curator/login", data={"csrf": tok, "email": email, "password": password})
    return c, r


def csrf(c):
    with c.session_transaction() as s:
        return s.get("csrf")


def role_conn(role):
    return psycopg2.connect(ROLE_DSN[role])


def denied(conn, stmt, params=()):
    try:
        with conn.cursor() as cur:
            cur.execute(stmt, params)
        conn.rollback()
        return False
    except psycopg2.Error:
        conn.rollback()
        return True


# =====================================================================================
section = "1. Database loaded at scale (≥1M rows, realistic data)"
print(f"\n{section}")
counts = dict(sql("""SELECT 'partd_provider_drug_year', count(*) FROM partd_provider_drug_year
    UNION ALL SELECT 'payment', count(*) FROM payment UNION ALL SELECT 'payment_product', count(*) FROM payment_product
    UNION ALL SELECT 'provider', count(*) FROM provider UNION ALL SELECT 'partd_provider_year', count(*) FROM partd_provider_year
    UNION ALL SELECT 'recipient_match', count(*) FROM recipient_match UNION ALL SELECT 'drug', count(*) FROM drug
    UNION ALL SELECT 'manufacturer', count(*) FROM manufacturer"""))
check("Primary table partd_provider_drug_year has ≥ 1,000,000 rows", counts["partd_provider_drug_year"] >= 1_000_000,
      f"{counts['partd_provider_drug_year']:,} rows")
check("Every physician has a published denominator", counts["provider"] == counts["partd_provider_year"],
      f"{counts['provider']:,} providers")
orphans = sql("""SELECT (SELECT count(*) FROM partd_provider_drug_year r WHERE NOT EXISTS (SELECT 1 FROM partd_provider_year y WHERE y.npi = r.npi)),
                        (SELECT count(*) FROM payment_product pp WHERE NOT EXISTS (SELECT 1 FROM payment p WHERE p.payment_id = pp.payment_id)),
                        (SELECT count(*) FROM partd_provider_drug_year r JOIN partd_provider_year y USING (npi) WHERE r.claim_count > y.total_claims)""")[0]
check("No orphan fact rows; no drug count above its provider total", orphans == (0, 0, 0), str(orphans))
# Realistic cardinality and skew (real CMS data, so this documents rather than enforces)
per_prov = [r[0] for r in sql("SELECT count(*) FROM partd_provider_drug_year GROUP BY npi")]
top1 = sql("""SELECT sum(c) / (SELECT sum(claim_count) FROM partd_provider_drug_year)::numeric FROM
              (SELECT sum(claim_count) c FROM partd_provider_drug_year GROUP BY npi ORDER BY c DESC LIMIT (SELECT count(*)/100 FROM provider)) t""")[0][0]
check("Cardinality: drugs per prescriber is skewed, not uniform", max(per_prov) > 10 * statistics.median(per_prov),
      f"median {statistics.median(per_prov):.0f}, max {max(per_prov)}; top 1% of prescribers write {float(top1):.0%} of claims")
pay_skew = sql("""SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY n), max(n) FROM
                  (SELECT count(*) n FROM payment GROUP BY recipient_profile_id) t""")[0]
check("Skew: payments per physician (few get many, most get few)", pay_skew[1] > 20 * pay_skew[0],
      f"median {pay_skew[0]:.0f}, max {pay_skew[1]:,}")
dow = sql("SELECT extract(isodow FROM payment_date)::int d, count(*) FROM payment WHERE payment_date IS NOT NULL GROUP BY 1 ORDER BY 1")
wk = {d: n for d, n in dow}
check("Timing: payments cluster on weekdays (real dates)", min(wk[d] for d in range(1, 6)) > 3 * max(wk.get(6, 0), wk.get(7, 0)),
      "Mon–Sun " + ", ".join(f"{n:,}" for _, n in dow))
size = sql("SELECT pg_database_size(current_database())")[0][0]
check("Database size recorded (course suggests ~256 MB; recommendation, not graded)", True, f"{size / 1e6:.0f} MB")

# =====================================================================================
section = "2. Viewer features (search, comparison, evidence)"
print(f"\n{section}")
v = viewer()
r = v.get("/")
check("Home page loads with headline counts", r.status_code == 200 and "103,255" in r.get_data(as_text=True))
h = v.get("/?name=Steven+Zukerman&state=NJ").get_data(as_text=True)
check("Search by full name + state finds the physician", "/provider/1326015306" in h)
h = v.get("/?name=zukerman").get_data(as_text=True)
check("Search is case-insensitive, last name only, both states", "/provider/1326015306" in h)
h = v.get("/?name=smith&state=NY").get_data(as_text=True)
states = set(re.findall(r"<td>(NJ|NY)</td>", h))
check("State filter only returns that state", states == {"NY"}, str(states))
check("Search shows specialty and NPI ending, not the full NPI", "••••••" in h and not re.search(r">\d{10}<", h))
h = v.get("/?name=qqqzzzxxy").get_data(as_text=True)
check("No-match search shows a friendly empty state", "No physician" in h)
h = v.get("/?name=%27%20OR%201%3D1--").get_data(as_text=True)
check("SQL-injection text is treated as a name (0 rows, no error)", "No physician" in h)
h = v.get("/?name=%3Cscript%3Ealert(1)%3C/script%3E").get_data(as_text=True)
check("HTML in the search box is escaped (no XSS)", "<script>alert(1)</script>" not in h and "&lt;script&gt;" in h)
r = v.get("/?name=" + "%25" * 5 + "_")
check("Wildcard characters do not match everything", r.status_code == 200 and "No physician" in r.get_data(as_text=True))
h = v.get("/provider/1326015306").get_data(as_text=True)
check("Provider page lists the drugs they prescribe", h.count("/drug/") >= 50, f"{h.count('/drug/')} drugs")
t = text(v.get("/provider/1326015306/drug/700").get_data(as_text=True))
check("Result page: claim rate, peer median with n, payments by company, evidence, limits, question",
      all(s in t for s in ["153.65", "136.67", "n = 73", "payments by company", "Evidence and sources",
                           "What it cannot tell us", "Take this to your appointment"]))
check("Evidence panel shows CMS record IDs and source files", "1101231153" in t and "OP_DTL_GNRL_PGYR2024" in t)
for u, code in [("/provider/0000000000", 404), ("/provider/abc", 404), ("/provider/1326015306/drug/999999", 404),
                ("/provider/1326015306/drug/abc", 404), ("/methodology", 200), ("/nope", 404)]:
    check(f"GET {u} → {code}", v.get(u).status_code == code)

# Robustness: random real pages must all render
pairs = sql("SELECT npi, drug_id FROM partd_provider_drug_year TABLESAMPLE SYSTEM (0.05) LIMIT 200")
bad = [(n, d) for n, d in pairs if v.get(f"/provider/{n}/drug/{d}").status_code != 200]
check(f"{len(pairs)} random provider × drug result pages render", not bad, f"failures: {bad[:3]}" if bad else "")
provs = [r[0] for r in sql("SELECT npi FROM provider TABLESAMPLE SYSTEM (1) LIMIT 100")]
bad = [n for n in provs if v.get(f"/provider/{n}").status_code != 200]
check(f"{len(provs)} random provider pages render", not bad)
# Drug the provider does not prescribe -> unavailable, not 0
nd = sql("""SELECT d.drug_id FROM drug d WHERE NOT EXISTS (SELECT 1 FROM partd_provider_drug_year r
            WHERE r.npi = '1326015306' AND r.drug_id = d.drug_id) LIMIT 1""")[0][0]
t = text(v.get(f"/provider/1326015306/drug/{nd}").get_data(as_text=True))
check("Unpublished drug row → 'Unavailable', never 0 claims", "Unavailable" in t and "Published claims 0 " not in t)

# =====================================================================================
section = "3. Query rules from the data team (correctness against independent SQL)"
print(f"\n{section}")
sql("SELECT setseed(0.2026)")
sample = sql("""SELECT r.npi, r.drug_id FROM (SELECT * FROM partd_provider_drug_year TABLESAMPLE SYSTEM (2)) r
                JOIN recipient_match m ON m.matched_npi = r.npi AND m.match_status = 'approved'
                ORDER BY random() LIMIT 40""")
mism = []
for npi, drug in sample:
    app_rate = A.query_one("V4_claim_rate", npi=npi, drug_id=drug)
    exp = sql("""SELECT round(1000.0 * r.claim_count / y.total_claims, 2) FROM partd_provider_drug_year r
                 JOIN partd_provider_year y USING (npi, program_year) WHERE r.npi = %s AND r.drug_id = %s""", npi, drug)[0][0]
    if app_rate["claims_per_1000"] != exp:
        mism.append(("rate", npi, drug))
    peers = sql("""SELECT 1000.0 * r.claim_count / y.total_claims FROM partd_provider_drug_year r
                   JOIN partd_provider_year y USING (npi, program_year)
                   JOIN partd_provider_year me ON me.npi = %s AND me.program_year = 2024
                   WHERE r.drug_id = %s AND y.specialty_2024 = me.specialty_2024 AND y.state_2024 = me.state_2024
                     AND y.npi <> %s""", npi, drug, npi)
    app_peer = A.query_one("V5_peer_median", npi=npi, drug_id=drug)
    if app_peer["peer_count"] != len(peers) or (peers and abs(float(app_peer["peer_median"]) - float(statistics.median([p[0] for p in peers]))) > 0.006):
        mism.append(("peer", npi, drug))
    exp_tot = sql("""SELECT count(*), coalesce(sum(p.amount_usd), 0) FROM payment p JOIN recipient_match m
                     ON m.recipient_profile_id = p.recipient_profile_id AND m.match_status = 'approved' AND m.matched_npi = %s""", npi)[0]
    comp = A.query("V7_payments_by_company", npi=npi, drug_id=drug)
    if (sum(c["payments"] for c in comp), sum(c["total_usd"] for c in comp)) != (exp_tot[0], exp_tot[1]):
        mism.append(("payments", npi, drug))
    exp_named = sql("""SELECT count(DISTINCT p.payment_id), coalesce(sum(p.amount_usd), 0) FROM payment p
                       JOIN recipient_match m ON m.recipient_profile_id = p.recipient_profile_id AND m.match_status = 'approved'
                       WHERE m.matched_npi = %s AND EXISTS (SELECT 1 FROM payment_product pp WHERE pp.payment_id = p.payment_id
                       AND pp.drug_id = %s AND pp.match_status <> 'rejected')""", npi, drug)[0]
    named = A.query_one("V8_drug_named_payments", npi=npi, drug_id=drug)
    if (named["payments"], named["total_usd"]) != exp_named:
        mism.append(("named", npi, drug))
check(f"Claim rate = claims ÷ partd_provider_year.total_claims × 1,000 ({len(sample)} samples)", not [m for m in mism if m[0] == "rate"])
check("Peer median and peer count match an independent calculation", not [m for m in mism if m[0] == "peer"], str([m for m in mism if m[0] == "peer"][:2]))
check("Company totals = approved-match payments, each counted once", not [m for m in mism if m[0] == "payments"])
check("Drug-named totals count each payment once (DISTINCT payment_id)", not [m for m in mism if m[0] == "named"])

multi = sql("""SELECT p.payment_id FROM payment_product pp JOIN payment p USING (payment_id)
               JOIN recipient_match m ON m.recipient_profile_id = p.recipient_profile_id AND m.match_status = 'approved'
               GROUP BY p.payment_id HAVING count(*) > 1 LIMIT 1""")
if multi:
    npi, = sql("SELECT m.matched_npi FROM payment p JOIN recipient_match m USING (recipient_profile_id) WHERE p.payment_id = %s", multi[0][0])[0]
    comp = A.query("V7_payments_by_company", npi=npi, drug_id=1)
    raw = sql("""SELECT count(*) FROM payment p JOIN recipient_match m USING (recipient_profile_id)
                 WHERE m.matched_npi = %s AND m.match_status = 'approved'""", npi)[0][0]
    check("A payment naming several products is not double-counted in company totals", sum(c["payments"] for c in comp) == raw)

few = sql("""WITH g AS (SELECT r.npi, r.drug_id, count(*) OVER (PARTITION BY r.drug_id, y.specialty_2024, y.state_2024) - 1 AS peers
             FROM partd_provider_drug_year r JOIN partd_provider_year y USING (npi, program_year))
             SELECT npi, drug_id, peers FROM g WHERE peers BETWEEN 1 AND 9 LIMIT 15""")
withheld_ok = True
for npi, drug, peers in few:
    t = text(v.get(f"/provider/{npi}/drug/{drug}").get_data(as_text=True))
    med = A.query_one("V5_peer_median", npi=npi, drug_id=drug)["peer_median"]
    if "Withheld" not in t or (med is not None and f"Peer median per 1,000 {med}" in t):
        withheld_ok = False
check(f"Peer median hidden when fewer than 10 peers ({len(few)} cases with 1–9 peers)", withheld_ok and few)
ten = sql("""WITH g AS (SELECT r.npi, r.drug_id, count(*) OVER (PARTITION BY r.drug_id, y.specialty_2024, y.state_2024) - 1 AS peers
             FROM partd_provider_drug_year r JOIN partd_provider_year y USING (npi, program_year))
             SELECT npi, drug_id FROM g WHERE peers = 10 LIMIT 1""")[0]
t = text(v.get(f"/provider/{ten[0]}/drug/{ten[1]}").get_data(as_text=True))
check("Exactly 10 peers → median shown (boundary)", "n = 10" in t and "Withheld" not in t)

unm = sql("""SELECT r.npi, r.drug_id FROM partd_provider_drug_year r WHERE NOT EXISTS
             (SELECT 1 FROM recipient_match m WHERE m.matched_npi = r.npi AND m.match_status = 'approved') LIMIT 25""")
bad = []
for npi, drug in unm:
    t = text(v.get(f"/provider/{npi}/drug/{drug}").get_data(as_text=True))
    if "Unavailable" not in t or "$0" in t or "payments by company" in t:
        bad.append(npi)
check(f"No approved match → payments 'Unavailable', never $0 ({len(unm)} physicians)", not bad, str(bad[:3]))

leak = sql("""SELECT count(*) FROM payment p JOIN recipient_match m USING (recipient_profile_id)
              WHERE m.match_status <> 'approved' AND p.payment_id IN (SELECT payment_id FROM v_public_payment)""")[0][0]
check("Public payment view contains no payment from a pending/unmatched profile", leak == 0)

# =====================================================================================
section = "4. Access rules enforced (curator vs public viewer)"
print(f"\n{section}")
v = viewer()
for u in ["/curator", "/curator/imports", "/curator/audit", "/curator/match/181542"]:
    r = v.get(u)
    check(f"Anonymous GET {u} → redirected to sign-in", r.status_code == 302 and "/curator/login" in r.headers["Location"])
r = v.post("/curator/match/181542", data={"decision": "approved", "npi": "1003044884", "note": "x"})
check("Anonymous POST of a decision is refused (URL editing does not help)", r.status_code in (302, 400))
check("…and nothing changed in the database",
      sql("SELECT match_status FROM recipient_match WHERE recipient_profile_id = '181542'")[0][0] == "pending")
c, r = signed_in(password="wrong-password")
check("Wrong password is rejected", r.status_code == 200 and "not recognised" in r.get_data(as_text=True))
c, r = signed_in(email="nobody@pharmatrail.test", password="x")
check("Unknown email is rejected", "not recognised" in r.get_data(as_text=True))
for who in CURATORS:
    c, r = signed_in(f"{who}@pharmatrail.test", PW[who])
    check(f"Curator sign-in works: {who}@pharmatrail.test", r.status_code == 302 and c.get("/curator").status_code == 200)
sql("UPDATE curator_user SET is_active = false WHERE email = 'arun@pharmatrail.test'")
c, r = signed_in("arun@pharmatrail.test", PW["arun"])
check("Deactivated curator cannot sign in", "not recognised" in r.get_data(as_text=True))
sql("UPDATE curator_user SET is_active = true WHERE email = 'arun@pharmatrail.test'")
c, r = signed_in()
r = c.post("/curator/match/181542", data={"csrf": "forged", "decision": "unmatched", "note": "x"})
check("Signed-in POST with a forged CSRF token is refused", r.status_code == 400)
c.get("/curator/login")
r = c.post("/curator/login?next=//evil.example/steal", data={"csrf": csrf(c), "email": "swayam@pharmatrail.test", "password": PW["swayam"]})
check("Login 'next' cannot redirect off-site", r.headers.get("Location", "").startswith("/curator"))
r = c.get("/curator/logout")
check("Sign-out requires POST (GET is not allowed)", r.status_code == 405)
check("Sign-out without a form token is refused", c.post("/curator/logout", data={}).status_code == 400)
c.get("/curator")  # a real browser lands on a page with the sign-out form, which issues the token
c.post("/curator/logout", data={"csrf": csrf(c)})
check("After sign-out, curator pages are closed again", c.get("/curator").status_code == 302)
c, r = signed_in()
cookie = r.headers.get("Set-Cookie", "")
check("Session cookie is HttpOnly and SameSite=Lax", "HttpOnly" in cookie and "SameSite=Lax" in cookie)
hashes = [h for (h,) in sql("SELECT password_hash FROM curator_user")]
check("Passwords stored only as bcrypt hashes", all(h.startswith("$2a$") and len(h) == 60 for h in hashes) and not any(p in h for h in hashes for p in PW.values()))

vc = role_conn("pharmatrail_viewer")
for stmt in ["SELECT * FROM payment LIMIT 1", "SELECT * FROM recipient_match LIMIT 1", "SELECT * FROM curator_user LIMIT 1",
             "SELECT * FROM review_audit LIMIT 1", "SELECT * FROM payment_product LIMIT 1",
             "UPDATE provider SET state = state WHERE false", "INSERT INTO review_audit (curator_id, object_type, object_key) VALUES (1,'x','x')",
             "DELETE FROM partd_provider_drug_year WHERE false", "SELECT curator_decide_match(1, '181542', 'unmatched', NULL, '', 'x')",
             "SELECT curator_login('swayam@pharmatrail.test', 'x')"]:
    check(f"DB viewer role blocked: {stmt[:62]}", denied(vc, stmt))
cc = role_conn("pharmatrail_curator")
for stmt in ["UPDATE recipient_match SET match_status = 'approved' WHERE false", "INSERT INTO review_audit (curator_id, object_type, object_key) VALUES (1,'x','x')",
             "SELECT password_hash FROM curator_user", "UPDATE payment SET amount_usd = 0 WHERE false", "DELETE FROM provider WHERE false"]:
    check(f"DB curator role blocked: {stmt[:62]}", denied(cc, stmt))
for args, why in [((99, "181542", "approved", "1003044884", "m", "n"), "unknown curator"),
                  ((1, "181542", "maybe", None, "m", "n"), "invalid decision"),
                  ((1, "181542", "approved", "1003044884", "m", "  "), "empty evidence note"),
                  ((1, "181542", "approved", "9999999999", "m", "n"), "NPI outside cohort"),
                  ((1, "no-such", "unmatched", None, "m", "n"), "unknown profile")]:
    check(f"Decision function rejects {why}", denied(cc, "SELECT curator_decide_match(%s,%s,%s,%s,%s,%s)", args))
for stmt in ["UPDATE review_audit SET object_key = 'x'", "DELETE FROM review_audit", "TRUNCATE review_audit"]:
    check(f"Audit log append-only even for the DB owner: {stmt.split()[0]}", denied(admin, stmt))

# =====================================================================================
section = "5. Curator features (update data, audit, provenance)"
print(f"\n{section}")
npi = "1003044884"  # profile 181542 proposes this NPI; check it has no other approved profile
other = sql("SELECT count(*) FROM recipient_match WHERE matched_npi = %s AND match_status = 'approved'", npi)[0][0]
drug = sql("SELECT drug_id FROM partd_provider_drug_year WHERE npi = %s LIMIT 1", npi)
v = viewer()
if other == 0 and drug:
    before = text(v.get(f"/provider/{npi}/drug/{drug[0][0]}").get_data(as_text=True))
    check("Before approval, the pending profile's payments are hidden from viewers", "Unavailable" in before)
c, _ = signed_in()
h = c.get("/curator").get_data(as_text=True)
check("Queue lists every pending profile", h.count("/curator/match/") == sql("SELECT count(*) FROM recipient_match WHERE match_status='pending'")[0][0])
h = c.get("/curator/match/181542").get_data(as_text=True)
check("Review page pre-fills the NPI written on the payment record", f'value="{npi}"' in h)
n_audit = sql("SELECT count(*) FROM review_audit")[0][0]
r = c.post("/curator/match/181542", data={"csrf": csrf(c), "decision": "approved", "npi": npi, "method": "curator review",
                                          "note": "Same NPI on record; NPPES shows maiden name Eisenbrock"})
row = sql("SELECT match_status, matched_npi, reviewed_by, reviewed_at IS NOT NULL FROM recipient_match WHERE recipient_profile_id = '181542'")[0]
check("Approve updates recipient_match (status, NPI, reviewer, time)", r.status_code == 302 and row == ("approved", npi, 4, True), str(row))
aud = sql("SELECT curator_id, old_value->>'match_status', new_value->>'match_status' FROM review_audit ORDER BY audit_id DESC LIMIT 1")[0]
check("…and writes exactly one review_audit row with old and new values",
      sql("SELECT count(*) FROM review_audit")[0][0] == n_audit + 1 and aud == (4, "pending", "approved"), str(aud))
if other == 0 and drug:
    after = text(v.get(f"/provider/{npi}/drug/{drug[0][0]}").get_data(as_text=True))
    check("After approval, the viewer immediately sees that physician's payments", "payments by company" in after and "$29.93" in after)
r = c.post("/curator/match/181542", data={"csrf": csrf(c), "decision": "approved", "npi": "", "note": "x"})
check("Approve without NPI is refused with a clear message",
      "enter the NPI" in c.get(r.headers["Location"]).get_data(as_text=True))
pid = sql("SELECT recipient_profile_id FROM recipient_match WHERE match_status = 'pending' AND matched_npi IS NULL LIMIT 1")[0][0]
c.post(f"/curator/match/{pid}", data={"csrf": csrf(c), "decision": "unmatched", "note": "No cohort physician with this name"})
check("Reject sets the profile to 'unmatched'", sql("SELECT match_status FROM recipient_match WHERE recipient_profile_id = %s", pid)[0][0] == "unmatched")
t = text(c.get("/curator/audit").get_data(as_text=True))
check("Audit log page shows both decisions with curator and note", "maiden name" in t and "No cohort physician" in t and "swayam@" in t)
t = text(c.get("/curator/imports").get_data(as_text=True))
check("Imports page lists 3 source releases with rows, status and SHA-256", t.count("succeeded") == 3 and "5a7e66bb28c678ee" in t)

# =====================================================================================
section = "6. Behavior at scale (page timings over the full database)"
print(f"\n{section}")
v = viewer()
urls = {"home": "/", "search": "/?name=smith&state=NY", "provider": "/provider/1326015306",
        "result (largest payment history)": None, "result": "/provider/1326015306/drug/700"}
big = sql("""SELECT m.matched_npi FROM payment p JOIN recipient_match m USING (recipient_profile_id)
             WHERE m.match_status = 'approved' GROUP BY 1 ORDER BY count(*) DESC LIMIT 1""")[0][0]
bdrug = sql("SELECT drug_id FROM partd_provider_drug_year WHERE npi = %s ORDER BY claim_count DESC LIMIT 1", big)[0][0]
urls["result (largest payment history)"] = f"/provider/{big}/drug/{bdrug}"
c, _ = signed_in()
for name, u in urls.items():
    ts = []
    for _ in range(15):
        t0 = time.perf_counter(); v.get(u); ts.append((time.perf_counter() - t0) * 1000)
    ts.sort()
    check(f"{name}: p50 {ts[7]:.0f} ms, p95 {ts[13]:.0f} ms (target < 500 ms)", ts[13] < 500)
ts = []
for _ in range(10):
    t0 = time.perf_counter(); c.get("/curator"); ts.append((time.perf_counter() - t0) * 1000)
ts.sort()
check(f"curator queue: p50 {ts[5]:.0f} ms, p95 {ts[9]:.0f} ms (target < 500 ms)", ts[9] < 500)
idx = {r[0] for r in sql("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")}
need = {"provider_name_trgm", "ppdy_peer", "ppy_peer_group", "rmatch_npi", "rmatch_pending", "payment_profile", "payment_product_drug"}
check("All benchmarked app indexes exist", need <= idx, str(need - idx) if need - idx else "")
check("Benchmark with EXPLAIN (ANALYZE, BUFFERS) plans and timings is in the repo",
      (ROOT / "evidence" / "after_timings.json").exists() and (ROOT / "evidence" / "before_timings.json").exists()
      and (ROOT / "database" / "benchmark.py").exists())

# =====================================================================================
section = "7. Deliverables outside the code (manual)"
print(f"\n{section}")
readme = (ROOT / "README.md").read_text()
check("Setup / rebuild instructions present", "Reproduce the application" in readme and "Test and start" in readme)
check("Sign-in instructions written down for every user type",
      "Public viewer" in readme and "Local curator" in readme and "Hosted curator" in readme)
check("Data load script submitted and re-runnable from empty DB",
      all((ROOT / f).exists() for f in ["schema.sql", "database_load/load_data.psql", "database/app_setup.sql",
                                         "database/indexes.sql", "setup_local.py"]))
guides = list(ROOT.glob("**/*guide*")) + list(ROOT.glob("**/*Guide*"))
check("User guide per user type with screenshots", any(g.suffix in (".md", ".pdf", ".docx", ".html") for g in guides),
      "not written yet" if not guides else ", ".join(g.name for g in guides))
check("Deployed at a public URL (not laptop-only)", bool(os.environ.get("LIVE_URL")),
      os.environ.get("LIVE_URL") or "not deployed yet — set LIVE_URL to re-check")
check("Database fits the free host tier (Neon free plan: 1 GB per project)", size < 1e9, f"{size / 1e6:.0f} MB")

# =====================================================================================
admin.close(); vc.close(); cc.close()
for p in A._pools.values():
    p.closeall()
subprocess.run([f"{PG}/dropdb", TEST_DB], check=True, env=_pg_env)
failed = [r for r in results if not r[2]]
print(f"\n{len(results) - len(failed)}/{len(results)} checks passed.")
if failed:
    print("Failed:")
    for s, n, _, d in failed:
        print(f"  [{s.split('.')[0]}] {n}{('  — ' + d) if d else ''}")
sys.exit(1 if failed else 0)
