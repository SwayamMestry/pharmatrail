"""Integration checks for a fresh *local* 2024 build. No live HTTP requests.

The curator decision test runs inside one uncommitted transaction and rolls
back, so no recipient status or audit row is kept. Sequences may advance.
"""
from pathlib import Path
import re
import sys
import unittest

import psycopg2
from psycopg2.extensions import parse_dsn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_local import configure

cfg = configure()
for key in ("VIEWER_DSN", "CURATOR_DSN"):
    if parse_dsn(cfg[key])["host"] not in {"127.0.0.1", "localhost", "::1"}:
        raise SystemExit("Use this test on the new local database only.")
from app import app, QUERIES, query_one

app.testing = True


class PharmaTrail(unittest.TestCase):
    def setUp(self):
        self.web = app.test_client()

    def page(self, path, *expected):
        r = self.web.get(path)
        self.assertEqual(r.status_code, 200)
        for phrase in expected:
            self.assertTrue(phrase in r.get_data(as_text=True), f"Missing {phrase} on {path}")

    def test_primary_table(self):
        self.assertEqual(query_one("V0_site_counts")["rx_rows"], 1826785)

    def test_search_and_profile(self):
        self.page("/", "Follow the data")
        self.page("/?name=Steven+Zukerman&state=NJ", "L Steven Zukerman", "5306")
        self.page("/provider/1326015306", "Apixaban", "Eliquis")
        self.page("/methodology", "Peer median")

    def test_eliquis_claims_and_payments(self):
        self.page("/provider/1326015306/drug/700", "153.65", "136.67",
                  "$5,146.71", "$4,365.86", "1130931960")
        peers = query_one("V5_peer_median", npi="1326015306", drug_id=700)
        self.assertEqual(peers["peer_count"], 73)
        named = query_one("V8_drug_named_payments", npi="1326015306", drug_id=700)
        self.assertEqual((named["payments"], named["multi_product"]), (20, 3))

    def test_withheld(self):
        self.page("/provider/1326015306/drug/1443", "1.48", "Withheld", "$0.00")

    def test_unavailable(self):
        self.page("/provider/1821785429/drug/1684", "109.24", "Unavailable")

    def test_separate_annual_total(self):
        self.page("/provider/1326041872/drug/117", "720.00", "$101.14", "$0.00")

    def test_curator_login_and_pages(self):
        for path in ["/curator", "/curator/audit", "/curator/imports", "/curator/match/1388699"]:
            r = self.web.get(path)
            self.assertEqual(r.status_code, 302)
            self.assertTrue(r.location.startswith("/curator/login"))
        login = self.web.get("/curator/login").get_data(as_text=True)
        token = re.search('name="csrf" value="([^"]+)"', login).group(1)
        r = self.web.post("/curator/login", data={"csrf": token, "email": "demo@pharmatrail.test",
                                                 "password": cfg["DEMO_PASSWORD"]})
        self.assertEqual(r.status_code, 302)
        self.page("/curator", "Identity review queue")
        self.page("/curator/match/1388699", "Evidence note")
        self.page("/curator/imports", "Source releases")
        self.page("/curator/audit", "Review audit log")

    def test_role_permissions(self):
        for role in ("VIEWER_DSN", "CURATOR_DSN"):
            conn = psycopg2.connect(cfg[role])
            try:
                with conn.cursor() as cur:
                    cur.execute("""SELECT has_table_privilege(current_user,'payment','SELECT'),
                        has_table_privilege(current_user,'recipient_match','UPDATE'),
                        has_column_privilege(current_user,'curator_user','password_hash','SELECT')""")
                    self.assertEqual(cur.fetchone(), (role == "CURATOR_DSN", False, False))
            finally:
                conn.close()

    def test_audited_decision_rollback(self):
        conn = psycopg2.connect(cfg["CURATOR_DSN"])
        try:
            with conn.cursor() as cur:
                cur.execute(QUERIES["C0_login"], {"email": "demo@pharmatrail.test",
                                                 "password": cfg["DEMO_PASSWORD"]})
                curator_id = cur.fetchone()[0]
                self.assertTrue(curator_id)
                cur.execute("SELECT recipient_profile_id FROM recipient_match WHERE match_status='pending' LIMIT 1")
                profile_id = cur.fetchone()[0]
                cur.execute(QUERIES["C4_decide_match"], dict(curator_id=curator_id, profile_id=profile_id,
                            decision="unmatched", npi=None, method="", note="Temporary local rollback test"))
                cur.execute("""SELECT r.match_status, a.old_value->>'match_status', a.new_value->>'match_status'
                    FROM recipient_match r JOIN review_audit a ON a.object_key=r.recipient_profile_id
                    WHERE r.recipient_profile_id=%s ORDER BY audit_id DESC LIMIT 1""", (profile_id,))
                self.assertEqual(cur.fetchone(), ("unmatched", "pending", "unmatched"))
                conn.rollback()
                cur.execute("SELECT match_status FROM recipient_match WHERE recipient_profile_id=%s", (profile_id,))
                self.assertEqual(cur.fetchone()[0], "pending")
        finally:
            conn.rollback()
            conn.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
