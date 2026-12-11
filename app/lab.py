"""DBMS Lab: shows the database concepts of the project running live."""
import psycopg
from flask import render_template, request
from psycopg.rows import dict_row

from . import app, as_user, db, require, rag

QUERIES = {
    "join": ("Multi-table JOIN", "Officer view of every claim with its customer, vehicle and policy",
             """SELECT c.claim_id, cu.name AS customer, v.registration_no, p.policy_number, c.claimed_amount, c.status
FROM claims c
JOIN customers cu ON cu.customer_id = c.customer_id
JOIN vehicles  v  ON v.vehicle_id   = c.vehicle_id
JOIN policies  p  ON p.policy_id    = c.policy_id
ORDER BY c.claim_id"""),
    "outer": ("LEFT OUTER JOIN", "Every policy, including those with no claim",
              """SELECT p.policy_number, p.status, count(c.claim_id) AS claims
FROM policies p LEFT JOIN claims c USING (policy_id)
GROUP BY p.policy_id ORDER BY claims DESC, p.policy_number"""),
    "agg": ("GROUP BY / HAVING", "Customers whose total claimed amount exceeds ₹20,000",
            """SELECT cu.name, count(*) AS claims, sum(c.claimed_amount) AS total_claimed, round(avg(c.claimed_amount), 2) AS average
FROM customers cu JOIN claims c USING (customer_id)
GROUP BY cu.customer_id
HAVING sum(c.claimed_amount) > 20000
ORDER BY total_claimed DESC"""),
    "sub": ("Correlated subquery", "Claims larger than the average claim of the same claim type",
            """SELECT c.claim_id, c.claim_type, c.claimed_amount
FROM claims c
WHERE c.claimed_amount > (SELECT avg(x.claimed_amount) FROM claims x WHERE x.claim_type = c.claim_type)"""),
    "exists": ("NOT EXISTS", "Customers who have never made a claim",
               """SELECT cu.name, cu.email FROM customers cu
WHERE NOT EXISTS (SELECT 1 FROM claims c WHERE c.customer_id = cu.customer_id)"""),
    "division": ("Relational division", "Garages that repair every make insured with us",
                 """SELECT cc.name, cc.city FROM claim_centres cc
WHERE cc.centre_type = 'Cashless Garage'
  AND NOT EXISTS (
      SELECT DISTINCT manufacturer FROM vehicles
      EXCEPT
      SELECT manufacturer FROM centre_manufacturers m WHERE m.centre_id = cc.centre_id)"""),
    "window": ("Window functions", "Rank claims inside each status and keep a running total",
               """SELECT status, claim_id, claimed_amount,
       rank() OVER (PARTITION BY status ORDER BY claimed_amount DESC) AS rank_in_status,
       sum(claimed_amount) OVER (ORDER BY filed_at, claim_id) AS running_total
FROM claims ORDER BY status, rank_in_status"""),
    "cte": ("Recursive CTE", "Month calendar with the number of incidents, including empty months",
            """WITH RECURSIVE months(m) AS (
    SELECT date_trunc('month', CURRENT_DATE - interval '5 months')::date
    UNION ALL
    SELECT (m + interval '1 month')::date FROM months WHERE m < date_trunc('month', CURRENT_DATE)
)
SELECT to_char(m, 'Mon YYYY') AS month, count(c.claim_id) AS incidents
FROM months LEFT JOIN claims c ON date_trunc('month', c.incident_date) = m
GROUP BY m ORDER BY m"""),
    "view": ("View", "The derived VERIFICATIONS columns of the report",
             "SELECT claim_id, consistency_score, mismatches, missing_information FROM v_verifications ORDER BY claim_id"),
    "json": ("JSONB", "What changed in each audited claim update",
             """SELECT log_id, record_id AS claim_id, old_value->>'status' AS from_status, new_value->>'status' AS to_status
FROM audit_logs WHERE table_name = 'claims' AND operation = 'UPDATE' ORDER BY log_id"""),
    "fts": ("Full-text search", "Policy clauses mentioning theft (GIN index)",
            """SELECT section, round(ts_rank(tsv, q)::numeric, 3) AS rank
FROM document_chunks, to_tsquery('english', 'theft') q
WHERE tsv @@ q ORDER BY rank DESC LIMIT 5"""),
    "vector": ("pgvector similarity", "The clauses closest in meaning to the first chunk (cosine distance operator <=>)",
               """SELECT section, round((1 - (embedding <=> (SELECT embedding FROM document_chunks ORDER BY chunk_id LIMIT 1)))::numeric, 3) AS similarity
FROM document_chunks ORDER BY embedding <=> (SELECT embedding FROM document_chunks ORDER BY chunk_id LIMIT 1) LIMIT 5"""),
}

# Each demo tries something that must fail. The transaction is always rolled back.
DEMOS = {
    "check": ("CHECK constraint", "Insert a claim with a negative amount", "customer",
              """INSERT INTO claims (customer_id, vehicle_id, policy_id, incident_date, description, claimed_amount)
VALUES (1, 1, 101, '2026-11-20', 'A description that is long enough to pass.', -500)"""),
    "unique": ("UNIQUE constraint", "Register a second customer with the same email", "admin",
               "INSERT INTO customers (name, email, phone) SELECT 'Copy', email, '9000000000' FROM customers LIMIT 1"),
    "fk": ("Composite FOREIGN KEY", "File a claim joining one customer's policy to another vehicle", "admin",
           """INSERT INTO claims (customer_id, vehicle_id, policy_id, incident_date, description, claimed_amount)
VALUES (1, 2, 101, '2026-11-20', 'Vehicle 2 does not belong to policy 101.', 5000)"""),
    "trigger": ("Trigger: coverage period", "Claim against the expired policy POL-102", "admin",
                """INSERT INTO claims (customer_id, vehicle_id, policy_id, incident_date, description, claimed_amount)
VALUES (1, 1, 102, '2026-11-24', 'Rear bumper damaged at a traffic signal.', 25000)"""),
    "exclude": ("EXCLUDE constraint", "Issue a second active policy for an already insured vehicle and period", "admin",
                """INSERT INTO policies (customer_id, vehicle_id, product_id, policy_number, start_date, end_date)
VALUES (1, 1, 2, 'PN-DEMO-0001', '2026-06-01', '2027-05-31')"""),
    "state": ("Trigger: state machine", "Jump a claim from Submitted straight to Approved", "officer",
              """UPDATE claims SET status = 'Approved'
WHERE claim_id = (SELECT claim_id FROM claims WHERE status = 'Submitted' LIMIT 1)"""),
    "audit": ("Append-only audit log", "Try to erase history as the application user", "admin",
              "DELETE FROM audit_logs"),
}


@app.route("/lab")
@require("lab.view")
def lab_home():
    return render_template("lab.html", queries=QUERIES, demos=DEMOS)


@app.route("/lab/query/<key>")
@require("lab.view")
def lab_query(key):
    title, about, sql = QUERIES[key]
    with as_user() as conn:
        rows = conn.execute(sql).fetchall()
    return render_template("lab_result.html", title=title, about=about, sql=sql, rows=rows)


@app.route("/lab/demo/<key>", methods=["POST"])
@require("lab.view")
def lab_demo(key):
    title, about, role, sql = DEMOS[key]
    outcome, code = "The statement unexpectedly succeeded (it was rolled back).", None
    try:
        with db.tx(role, None, 1 if role == "customer" else None) as conn:
            conn.execute(sql)
            conn.rollback()
    except psycopg.Error as error:
        outcome, code = db.message(error), error.sqlstate
    return render_template("lab_result.html", title=title, about=about, sql=sql, rejected=outcome, code=code)


@app.route("/lab/transaction", methods=["POST"])
@require("lab.view")
def lab_transaction():
    """Atomicity: a good claim row followed by a bad evidence row leaves nothing behind."""
    count = lambda: _count("SELECT (SELECT count(*) FROM claims) AS claims, (SELECT count(*) FROM evidence) AS evidence,"
                           " (SELECT count(*) FROM audit_logs) AS audit_logs")
    steps, before = ["BEGIN"], count()
    try:
        with db.tx("admin") as conn:
            cid = conn.execute(
                """INSERT INTO claims (customer_id, vehicle_id, policy_id, incident_date, description, claimed_amount)
                   VALUES (1, 1, 101, '2026-11-20', 'Demonstration claim for the rollback test.', 1000)
                   RETURNING claim_id""").fetchone()["claim_id"]
            inside = conn.execute("SELECT count(*) AS n FROM claims").fetchone()["n"]
            steps.append(f"INSERT claim #{cid} succeeded — inside the transaction there are {inside} claims")
            steps.append("INSERT evidence 'virus.exe' (6 MB) …")
            conn.execute("INSERT INTO evidence (claim_id, evidence_type, file_name, stored_name, file_size, sha256)"
                         " VALUES (%s,'Image','virus.exe','x',6000000,%s)", (cid, "0" * 64))
    except psycopg.Error as error:
        steps += [f"ERROR: {db.message(error)}", "ROLLBACK"]
    return render_template("lab_result.html", title="Transaction atomicity", steps=steps,
                           about="Claim, evidence and audit rows commit together or not at all.",
                           rows=[{"when": "before", **before}, {"when": "after", **count()}])


def _count(sql):
    with db.tx("admin") as conn:
        return conn.execute(sql).fetchone()


@app.route("/lab/index-demo", methods=["POST"])
@require("lab.view")
def lab_index():
    """EXPLAIN ANALYZE on 200,000 temporary rows, before and after creating a B-tree index."""
    plans = []
    probe = "EXPLAIN (ANALYZE, COSTS OFF) SELECT * FROM demo_claims WHERE policy_no = 'PN-123456'"
    with db.tx("admin") as conn:
        conn.execute("CREATE TEMP TABLE demo_claims ON COMMIT DROP AS SELECT g AS id, 'PN-' || g AS policy_no,"
                     " (g % 90000) + 1000 AS amount FROM generate_series(1, 200000) g")
        conn.execute("ANALYZE demo_claims")
        plans.append(("Without index", [r["QUERY PLAN"] for r in conn.execute(probe)]))
        conn.execute("CREATE INDEX ON demo_claims (policy_no)")
        conn.execute("ANALYZE demo_claims")
        plans.append(("With B-tree index", [r["QUERY PLAN"] for r in conn.execute(probe)]))
    return render_template("lab_result.html", title="Index performance", plans=plans, sql=probe,
                           about="The same lookup over 200,000 rows: sequential scan versus index scan.")


@app.route("/lab/rls", methods=["POST"])
@require("lab.view")
def lab_rls():
    """Same SQL, different identity, different rows: enforced by PostgreSQL, not by the application."""
    sql = "SELECT count(*) AS claims_visible, count(DISTINCT customer_id) AS customers_visible FROM claims"
    rows = []
    for label, role, customer in [("Customer #1", "customer", 1), ("Customer #2", "customer", 2),
                                  ("No identity", "", None), ("Claims officer", "officer", None)]:
        with db.tx(role, None, customer) as conn:
            rows.append({"identity": label, **conn.execute(sql).fetchone()})
    return render_template("lab_result.html", title="Row Level Security", sql=sql, rows=rows,
                           about="CREATE POLICY read_own ON claims FOR SELECT USING (is_staff() OR customer_id = me())")


@app.route("/lab/schema")
@require("lab.view")
def lab_schema():
    with as_user() as conn:
        q = lambda sql: conn.execute(sql).fetchall()
        tables = q("""SELECT c.relname AS name, c.relrowsecurity AS rls FROM pg_class c
                      WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r' ORDER BY 1""")
        columns = q("""SELECT c.relname AS tbl, a.attname AS col, format_type(a.atttypid, a.atttypmod) AS type, a.attnotnull
                       FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
                       WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r' AND a.attnum > 0
                         AND NOT a.attisdropped ORDER BY c.relname, a.attnum""")
        constraints = q("""SELECT c.relname AS tbl, pg_get_constraintdef(k.oid) AS def, k.contype
                           FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid
                           WHERE c.relnamespace = 'public'::regnamespace AND k.contype IN ('p','f','u','c','x')
                           ORDER BY c.relname, position(k.contype::text in 'pfucx')""")
        triggers = q("""SELECT tgname AS trigger, c.relname AS "table", p.proname AS function FROM pg_trigger t
                        JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_proc p ON p.oid = t.tgfoid
                        WHERE NOT t.tgisinternal ORDER BY 2, 1""")
        views = q("SELECT viewname AS view FROM pg_views WHERE schemaname = 'public' ORDER BY 1")
        indexes = q("""SELECT tablename AS "table", indexname AS index, regexp_replace(indexdef, '^.* USING ', '') AS definition
                       FROM pg_indexes WHERE schemaname = 'public' ORDER BY 1, 2""")
        for t in tables:                           # names come from the catalog, not from the user
            t["rows"] = conn.execute(f'SELECT count(*) AS n FROM "{t["name"]}"').fetchone()["n"] \
                if t["name"] != "users" else None
            t["columns"] = [c for c in columns if c["tbl"] == t["name"]]
            t["constraints"] = [c for c in constraints if c["tbl"] == t["name"]]
    return render_template("lab_schema.html", tables=tables, triggers=triggers, views=views, indexes=indexes)


@app.route("/lab/normalization")
@require("lab.view")
def lab_normalization():
    steps = [("0NF — unnormalised sheet", "Lists inside single cells: cannot be searched; update and delete anomalies.", ["claim_0nf"]),
             ("1NF — atomic values", "One value per cell, composite key (claim_id, evidence_id), but customer data repeats.", ["claim_evidence_1nf"]),
             ("2NF — no partial dependency", "Facts that depend on only claim_id or evidence_id move to their own relation.", ["claim_2nf", "evidence_2nf"]),
             ("3NF / BCNF — no transitive dependency", "claim → customer_id → name is removed; every determinant is a key.", ["customer_3nf", "vehicle_3nf", "claim_3nf", "evidence_2nf"])]
    with as_user() as conn:
        data = [(title, why, [(t, conn.execute(f"SELECT * FROM norm.{t}").fetchall()) for t in tables])
                for title, why, tables in steps]
    return render_template("lab_normalization.html", steps=data)


@app.route("/lab/sql", methods=["GET", "POST"])
@require("lab.view")
def lab_sql():
    sql, rows, error = request.form.get("sql", "SELECT * FROM v_claim_summary ORDER BY claim_id"), None, None
    if request.method == "POST":
        try:
            # separate database role with SELECT only, read-only transaction, 3 second limit, one statement
            with psycopg.connect(db.dsn("ic_readonly"), row_factory=dict_row) as conn:
                conn.read_only = True
                conn.execute("SET LOCAL statement_timeout = '3s'")
                cur = conn.execute(sql, prepare=True)
                rows = cur.fetchmany(200) if cur.description else []
                conn.rollback()
        except psycopg.Error as e:
            error = db.message(e)
    return render_template("lab_sql.html", sql=sql, rows=rows, error=error)
