"""End-to-end tests against a throw-away database.  Run:  .venv/bin/python -m unittest discover -s tests -v"""
import io
import json
import os
import re
import sys
import unittest
from pathlib import Path

os.environ["IC_PG_DB"] = "insureclaim_test"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import psycopg  # noqa: E402

import manage  # noqa: E402
import seed  # noqa: E402
from app import app, db, lab, pipeline, rag  # noqa: E402

SAMPLE = seed.SAMPLE_DAY.isoformat()
manage_uploads = ROOT / "uploads_test"
pipeline.UPLOADS = manage_uploads
import app as web  # noqa: E402

web.UPLOADS = manage_uploads


def setUpModule():
    import shutil
    real_rmtree = shutil.rmtree
    # reset() clears ./uploads for the real database; tests must not touch it
    manage.shutil.rmtree = lambda path, **kw: real_rmtree(manage_uploads, **kw)
    try:
        manage.reset()
    finally:
        manage.shutil.rmtree = real_rmtree


def client(role=None):
    c = app.test_client()
    if role:
        email = {"customer": "rahul@gmail.com", "other": "priya@gmail.com",
                 "officer": "officer@insureclaim.in", "admin": "admin@insureclaim.in"}[role]
        token = csrf(c, "/login")
        r = c.post("/login", data={"csrf": token, "role": "customer" if role == "other" else role,
                                   "email": email, "password": seed.DEMO_PASSWORD})
        assert r.status_code == 302, f"login failed for {role}"
    return c


def csrf(c, url):
    c.get(url)
    with c.session_transaction() as s:
        return s["csrf"]


def post(c, url, **data):
    data["csrf"] = csrf(c, "/")
    return c.post(url, data=data, content_type="multipart/form-data")


def one(sql, params=()):
    with db.tx("admin") as conn:
        return conn.execute(sql, params).fetchone()


class Pages(unittest.TestCase):
    def test_every_page_loads_for_its_role(self):
        pages = {"customer": ["/home", "/claims", "/claims/new", "/claims/1", "/assistant", "/centres"],
                 "officer": ["/dashboard", "/claims", "/claims/1", "/policies", "/knowledge", "/lab", "/lab/schema",
                             "/lab/normalization", "/lab/sql", "/assistant"],
                 "admin": ["/dashboard", "/users", "/audit", "/knowledge", "/policies"]}
        for role, urls in pages.items():
            c = client(role)
            for url in urls:
                with self.subTest(role=role, url=url):
                    self.assertEqual(c.get(url).status_code, 200)

    def test_role_checks_return_403(self):
        c = client("customer")
        for url in ["/dashboard", "/users", "/audit", "/lab", "/lab/sql", "/policies", "/claims/2"]:
            with self.subTest(url=url):
                self.assertEqual(c.get(url).status_code, 403)
        self.assertEqual(client("officer").get("/audit").status_code, 403)
        self.assertEqual(client("admin").get("/claims/new").status_code, 403)

    def test_other_customers_evidence_is_hidden(self):
        eid = one("SELECT evidence_id FROM evidence WHERE claim_id = 1 LIMIT 1")["evidence_id"]
        self.assertEqual(client("customer").get(f"/evidence/{eid}").status_code, 200)
        self.assertEqual(client("other").get(f"/evidence/{eid}").status_code, 403)

    def test_post_without_csrf_token_is_refused(self):
        self.assertEqual(client("customer").post("/claims/new", data={}).status_code, 400)

    def test_every_lab_query_demo_and_experiment(self):
        c = client("officer")
        for key in lab.QUERIES:
            with self.subTest(query=key):
                self.assertEqual(c.get(f"/lab/query/{key}").status_code, 200)
        for key in lab.DEMOS:
            with self.subTest(demo=key):
                html = post(c, f"/lab/demo/{key}").get_data(as_text=True)
                self.assertIn("Refused by PostgreSQL", html)
        for url in ["/lab/transaction", "/lab/rls", "/lab/index-demo"]:
            with self.subTest(url=url):
                self.assertEqual(post(c, url).status_code, 200)

    def test_sql_console_is_read_only_and_hides_passwords(self):
        c = client("officer")
        for sql in ["DELETE FROM claims", "SELECT password_hash FROM users", "SELECT 1; DROP TABLE claims",
                    "SET default_transaction_read_only = off"]:
            with self.subTest(sql=sql):
                post(c, "/lab/sql", sql=sql)
        self.assertGreaterEqual(one("SELECT count(*) AS n FROM claims")["n"], 6)
        self.assertIn("permission denied", post(c, "/lab/sql", sql="SELECT password_hash FROM users").get_data(as_text=True))


class Workflow(unittest.TestCase):
    def submit(self, policy, day, amount="25000", files=True):
        data = {"policy_id": str(policy), "claim_type": "Collision", "incident_date": day, "claimed_amount": amount,
                "incident_location": "Test road",
                "description": "A van hit my car from behind and damaged the rear bumper and tail light."}
        if files:
            folder = ROOT / "data" / "sample_evidence"
            for field, name in [("image", "damage_photo.jpg"), ("police", "police_report_scan.png"),
                                ("estimate", "repair_estimate.pdf")]:
                data[field] = (io.BytesIO((folder / name).read_bytes()), name)
        return post(client("customer"), "/claims/new", **data)

    def counts(self):
        return one("SELECT (SELECT count(*) FROM claims) AS c, (SELECT count(*) FROM evidence) AS e,"
                   " (SELECT count(*) FROM audit_logs) AS a")

    def test_full_lifecycle_submit_ocr_verify_approve_pay(self):
        r = self.submit(101, SAMPLE)
        self.assertEqual(r.status_code, 302, r.get_data(as_text=True)[:2000])
        cid = int(r.headers["Location"].rsplit("/", 1)[1])
        fields = one("""SELECT string_agg(field_name || '=' || field_value, ' ') AS f FROM extracted_document_data x
                        JOIN evidence e USING (evidence_id) WHERE e.claim_id = %s AND e.evidence_type = 'Police Report'""",
                     (cid,))["f"]
        self.assertIn("registration_no=KA03AB1234", fields, "OCR should read the scanned police report")
        self.assertIn(f"date={SAMPLE}", fields)
        score = float(one("SELECT consistency_score AS s FROM verifications WHERE claim_id = %s", (cid,))["s"])
        self.assertGreaterEqual(score, 90, one("SELECT mismatches, missing_information FROM v_verifications WHERE claim_id=%s", (cid,)))

        officer = client("officer")
        post(officer, f"/claims/{cid}/decide", decision="Approved", reason="All documents agree.", amount="999999")
        self.assertEqual(one("SELECT status FROM claims WHERE claim_id = %s", (cid,))["status"], "Submitted",
                         "over-limit approval must roll back completely")
        payable = one("SELECT estimate_payable(%s) AS v", (cid,))["v"]
        self.assertEqual(float(payable), 25000 * 0.9 - 1000)
        post(officer, f"/claims/{cid}/decide", decision="Approved", reason="All documents agree.", amount=str(payable))
        post(officer, f"/claims/{cid}/pay")
        row = one("SELECT status, payment_status FROM v_claim_summary WHERE claim_id = %s", (cid,))
        self.assertEqual((row["status"], row["payment_status"]), ("Approved", "Paid"))
        self.assertIsNone(one("SELECT * FROM verify_audit_chain()"))

    def test_expired_policy_is_rolled_back(self):
        before = self.counts()
        r = self.submit(102, "2026-11-24")
        self.assertIn("Claim not saved", r.get_data(as_text=True))
        self.assertEqual(before, self.counts())

    def test_bad_file_saves_nothing(self):
        before = self.counts()
        r = post(client("customer"), "/claims/new", policy_id="101", claim_type="Collision", incident_date="2026-11-20",
                 claimed_amount="100", description="Long enough description of the damage.",
                 image=(io.BytesIO(b"MZ not really a picture"), "photo.png"))
        self.assertIn("only real PDF", r.get_data(as_text=True))
        self.assertEqual(before, self.counts())

    def test_cannot_file_on_someone_elses_policy(self):
        self.assertEqual(self.submit(103, "2026-11-20", files=False).status_code, 403)

    def test_reused_evidence_is_flagged(self):
        r1 = self.submit(101, SAMPLE)
        r2 = self.submit(101, SAMPLE)
        cid = int(r2.headers["Location"].rsplit("/", 1)[1])
        self.assertEqual(r1.status_code, 302)
        self.assertIn("Identical file", one("SELECT mismatches FROM v_verifications WHERE claim_id = %s", (cid,))["mismatches"])

    def test_registration_and_policy_issue(self):
        c = app.test_client()
        token = csrf(c, "/register")
        bad = c.post("/register", data={"csrf": token, "name": "A", "email": "rahul@gmail.com", "phone": "12",
                                        "password": "x"}).get_data(as_text=True)
        self.assertIn("exactly 10 digits", bad)
        r = c.post("/register", data={"csrf": token, "name": "New Person", "email": "new@example.com",
                                      "phone": "9000000001", "password": "longenough"})
        self.assertEqual(r.status_code, 302)
        cid = one("SELECT customer_id FROM customers WHERE email = 'new@example.com'")["customer_id"]
        post(client("officer"), "/policies", customer_id=str(cid), registration_no="KA 09 AB 1111",
             manufacturer="Tata", model="Punch", year="2025", product_id="2", policy_number="PN-T-1", idv="500000",
             start_date="2026-12-01", end_date="2027-11-30")
        self.assertEqual(one("SELECT count(*) AS n FROM policy_coverage pc JOIN policies p USING (policy_id)"
                             " WHERE p.policy_number = 'PN-T-1'")["n"], 4)

    def test_audit_chain_detects_tampering(self):
        with psycopg.connect(db.dsn(manage.SUPER)) as conn:          # even the owner is blocked by the trigger
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                conn.execute("UPDATE audit_logs SET operation = 'X' WHERE log_id = 1")
        conn = psycopg.connect(db.dsn(manage.SUPER))
        try:
            conn.execute("ALTER TABLE audit_logs DISABLE TRIGGER audit_no_change")
            conn.execute("UPDATE audit_logs SET new_value = '{\"claimed_amount\": 1}' WHERE log_id = 1")
            self.assertEqual(conn.execute("SELECT * FROM verify_audit_chain()").fetchone()[0], 1)
        finally:
            conn.rollback()
            conn.close()


class Simpler(unittest.TestCase):
    def read(self, role="customer"):
        folder, c = ROOT / "data" / "sample_evidence", client(role)
        return c.post("/api/read-documents", headers={"X-CSRF-Token": csrf(c, "/")}, content_type="multipart/form-data",
                      data={"police": (io.BytesIO((folder / "police_report_scan.png").read_bytes()), "p.png"),
                            "estimate": (io.BytesIO((folder / "repair_estimate.pdf").read_bytes()), "e.pdf")}).get_json()

    def test_documents_fill_the_form_without_saving_anything(self):
        before = one("SELECT (SELECT count(*) FROM claims) AS c, (SELECT count(*) FROM evidence) AS e")
        d = self.read()
        self.assertEqual((d["policy_id"], d["incident_date"], d["claimed_amount"]), (101, SAMPLE, "25000"))
        self.assertEqual(d["parts"], ["Rear Bumper", "Tail Light"])
        self.assertNotIn("description", d)
        self.assertEqual(before, one("SELECT (SELECT count(*) FROM claims) AS c, (SELECT count(*) FROM evidence) AS e"))

    def test_someone_elses_vehicle_gets_no_policy(self):
        d = self.read("other")
        self.assertIsNone(d["policy_id"])
        self.assertTrue(d["problems"])

    def test_verdict_wording(self):
        checks = [{"result": "Match", "detail": "a"}, {"result": "Mismatch", "detail": "Fender not described"}]
        self.assertIn("Check one thing", pipeline.verdict(checks, 95, True)["title"])
        self.assertEqual(pipeline.verdict(checks, 95, False)["points"], [])      # customer sees no mismatch detail
        self.assertEqual(pipeline.verdict(checks[:1], 100, True)["title"], "Everything matches")

    def test_detail_table_is_for_staff_and_folded(self):
        customer = client("customer").get("/claims/1").get_data(as_text=True)
        officer = client("officer").get("/claims/1").get_data(as_text=True)
        self.assertNotIn("<th>Weight</th>", customer)
        self.assertEqual(officer.count("<th>Weight</th>"), 1)
        self.assertIn("<summary>All ", officer)
        self.assertLess(officer.index("Check one thing"), officer.index("Decision and settlement"))

    def test_login_does_not_depend_on_the_selected_card(self):
        c = app.test_client()
        r = c.post("/login", data={"csrf": csrf(c, "/login"), "role": "customer",
                                   "email": "officer@insureclaim.in", "password": seed.DEMO_PASSWORD})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(c.get("/dashboard").status_code, 200)

    def test_navigation_is_short(self):
        nav = lambda role: client(role).get("/centres").get_data(as_text=True).split("<nav>")[1].split("</nav>")[0].count("<a ")
        self.assertEqual((nav("customer"), nav("officer"), nav("admin")), (3, 2, 2))

    def test_status_and_centre_answers_need_no_model(self):
        user = {"role": "customer", "user_id": 1, "customer_id": 1, "name": "Rahul Sharma"}
        for question, word in [("What is the status of my claims?", "CLM-001"), ("Where can I claim near me?", "Bengaluru")]:
            events = list(rag.answer(question, user))
            self.assertIn(word, events[-2]["text"])
            self.assertTrue(events[-1]["engine"].startswith("from"))


class Wording(unittest.TestCase):
    def test_quote_is_cleaned_and_verdict_comes_first(self):
        chunks = [{"title": "Motor Policy Wording", "section": "Theft cover", "content": ""}]
        out = rag.friendly("[1] Motor Policy Wording - Theft cover: Theft of personal belongings is not covered.\n\nSo: No, it is not covered", chunks)
        self.assertEqual(out, "No, that isn't covered.\n\nThe policy says: \u201cTheft of personal belongings is not covered.\u201d")


class Retrieval(unittest.TestCase):
    def sections(self, question):
        with db.tx("admin") as conn:
            return [r["section"] for r in rag.search(conn, question)]

    def test_relevant_clause_is_retrieved(self):
        cases = {"Is drunk driving covered?": "Exclusions - what is NOT covered",
                 "What documents do I need for an accident claim?": "Documents required for a collision claim",
                 "What does bumper to bumper cover mean?": "Zero depreciation add-on",
                 "Can I claim if my policy has expired?": "Can I claim on an expired policy?"}
        for question, section in cases.items():
            with self.subTest(question=question):
                self.assertIn(section, self.sections(question))

    def test_where_question_uses_database_centres(self):
        with db.tx("admin") as conn:
            city, rows = rag.find_centres(conn, "Where can I claim in Mysore?")
        self.assertEqual(city, "Mysuru")
        self.assertTrue(rows)

    def test_verdict_rule_only_for_yes_no_coverage_questions(self):
        for q in ["Is drunk driving covered?", "Can I claim on an expired policy?", "Will the claim be paid?"]:
            self.assertIn("So: Yes", rag.system_prompt(q), q)
        for q in ["What is the status of my claims?", "Where can I claim near me?", "What documents do I need?"]:
            self.assertNotIn("So: Yes", rag.system_prompt(q), q)

    def test_ocr_zero_and_letter_o_in_number_plates(self):
        self.assertIn(("registration_no", "KA03AB1234"), pipeline.extract_fields("Vehicle: KAO3AB1234"))

    def test_assistant_streams_and_logs(self):
        c = client("customer")
        r = c.post("/api/ask", json={"question": "Is drunk driving covered?"}, headers={"X-CSRF-Token": csrf(c, "/")})
        events = [json.loads(l) for l in r.get_data(as_text=True).splitlines()]
        self.assertEqual(events[0]["type"], "sources")
        self.assertEqual(events[-1]["type"], "done")
        answer = "".join(e.get("text", "") for e in events)
        print("\n   engine:", events[-1]["engine"], "| answer:", re.sub(r"\s+", " ", answer)[:300])
        self.assertTrue(one("SELECT count(*) AS n FROM rag_search_hits")["n"] > 0)


if __name__ == "__main__":
    unittest.main()
