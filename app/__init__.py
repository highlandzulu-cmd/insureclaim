"""InsureClaim web application."""
import hashlib
import io
import json
import os
import secrets
import tempfile
import threading
import uuid
from datetime import date
from functools import wraps
from pathlib import Path

import psycopg
from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template, request,
                   send_from_directory, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from . import db, pipeline, rag

ROOT = Path(__file__).resolve().parent.parent
UPLOADS = pipeline.UPLOADS
MAGIC = {".pdf": b"%PDF", ".png": b"\x89PNG", ".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff"}
EVIDENCE_FIELDS = [("image", "Image", "Damage photo"), ("police", "Police Report", "Police report"),
                   ("estimate", "Repair Estimate", "Repair estimate")]


def secret_key():
    path = ROOT / ".secret"
    if not path.exists():
        path.write_text(secrets.token_hex(32))
        path.chmod(0o600)
    return path.read_text()


app = Flask(__name__)
app.config.update(SECRET_KEY=secret_key(), MAX_CONTENT_LENGTH=20 * 1024 * 1024,
                  SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_NAME="insureclaim")


@app.template_filter("inr")
def inr(value):
    """Indian digit grouping: 485000 -> ₹4,85,000"""
    if value is None:
        return "—"
    digits = str(int(round(float(value))))
    head, tail = digits[:-3], digits[-3:]
    groups = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return "₹" + ",".join(groups + [tail])


@app.template_filter("d")
def day(value):
    return value.strftime("%d %b %Y") if value else "—"


# ------------------------------------------------------------------ session, CSRF, RBAC
@app.before_request
def load_user():
    g.user = None
    if request.endpoint == "static":
        return
    session.setdefault("csrf", secrets.token_hex(16))
    if request.method == "POST":
        sent = request.form.get("csrf") or request.headers.get("X-CSRF-Token", "")
        if not secrets.compare_digest(sent, session["csrf"]):
            abort(400, "The form expired. Reload the page and try again.")
    uid = session.get("user_id")
    if uid:
        with db.tx("system") as conn:
            g.user = conn.execute(
                """SELECT u.user_id, u.customer_id, u.employee_id, coalesce(c.name, e.name) AS name,
                          coalesce(c.email, e.email) AS email, coalesce(e.role, 'customer') AS role
                   FROM users u LEFT JOIN customers c USING (customer_id) LEFT JOIN employees e USING (employee_id)
                   WHERE u.user_id = %s""", (uid,)).fetchone()
            if g.user:
                g.user["permissions"] = {r["permission"] for r in conn.execute(
                    "SELECT permission FROM role_permissions WHERE role_name = %s", (g.user["role"],))}


@app.context_processor
def inject():
    return {"user": g.get("user"), "csrf": session.get("csrf"), "today": date.today()}


def require(*permissions):
    """Server-side role check: anything outside the role is HTTP 403."""
    def decorate(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not g.user:
                return redirect(url_for("login"))
            if permissions and not g.user["permissions"].intersection(permissions):
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorate


def as_user():
    """A transaction acting as the signed-in user (row level security applies)."""
    return db.tx(g.user["role"], g.user["user_id"], g.user["customer_id"])


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(413)
def error_page(error):
    return render_template("error.html", error=error), error.code


@app.route("/")
def index():
    if not g.user:
        return redirect(url_for("login"))
    return redirect(url_for("home" if g.user["role"] == "customer" else "dashboard"))


@app.route("/login", methods=["GET", "POST"])
def login():
    role = request.form.get("role", "customer")
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        # The role comes from the account, not from the card that happens to be selected
        with db.tx("system") as conn:
            row = conn.execute("""SELECT u.* FROM users u LEFT JOIN customers c USING (customer_id)
                                  LEFT JOIN employees e USING (employee_id)
                                  WHERE lower(coalesce(e.email, c.email)) = %s
                                  ORDER BY u.employee_id NULLS LAST LIMIT 1""", (email,)).fetchone()
        if row and check_password_hash(row["password_hash"], request.form.get("password", "")):
            session.clear()
            session["user_id"] = row["user_id"]
            return redirect(url_for("index"))
        flash("Wrong email or password.", "bad")
    return render_template("login.html", role=role)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    errors, form = {}, request.form
    if request.method == "POST":
        name, email = form.get("name", "").strip(), form.get("email", "").strip().lower()
        phone, password = form.get("phone", "").strip(), form.get("password", "")
        if not 2 <= len(name) <= 100:
            errors["name"] = "Enter 2 to 100 characters."
        if "@" not in email or "." not in email.split("@")[-1] or " " in email:
            errors["email"] = "Enter a valid email address."
        if not (len(phone) == 10 and phone.isdigit()):
            errors["phone"] = "Enter exactly 10 digits."
        if len(password) < 8:
            errors["password"] = "Use at least 8 characters."
        if not errors:
            try:
                with db.tx("system") as conn:       # customer + login account: both or neither
                    cid = conn.execute("INSERT INTO customers (name, email, phone) VALUES (%s,%s,%s) RETURNING customer_id",
                                       (name, email, phone)).fetchone()["customer_id"]
                    conn.execute("INSERT INTO users (password_hash, customer_id) VALUES (%s,%s)",
                                 (generate_password_hash(password), cid))
                flash("Account created. Sign in to continue.", "good")
                return redirect(url_for("login"))
            except psycopg.errors.UniqueViolation:
                errors["email"] = "This email is already registered."
            except psycopg.errors.CheckViolation as error:
                flash(db.message(error), "bad")
    return render_template("register.html", errors=errors, form=form)


# ------------------------------------------------------------------ customer
def my_policies(conn):
    return conn.execute(
        """SELECT p.*, pr.name AS product, pr.deductible, pr.zero_dep, v.registration_no, v.manufacturer, v.model, v.year,
                  string_agg(pc.coverage_type || ' · ' || to_char(pc.coverage_limit, 'FM99,99,99,990'), ', ' ORDER BY pc.coverage_id) AS cover
           FROM policies p JOIN insurance_products pr USING (product_id) JOIN vehicles v USING (vehicle_id)
           LEFT JOIN policy_coverage pc USING (policy_id)
           WHERE p.customer_id = %s GROUP BY p.policy_id, pr.product_id, v.vehicle_id ORDER BY p.status, p.policy_id""",
        (g.user["customer_id"],)).fetchall()


@app.route("/home")
@require("claims.read_own")
def home():
    with as_user() as conn:
        policies = my_policies(conn)
        claims = conn.execute("SELECT * FROM v_claim_summary ORDER BY claim_id DESC").fetchall()
    return render_template("home.html", policies=policies, claims=claims)


def save_uploads():
    """Validate type and size and write the files. Returns the metadata rows."""
    saved = []
    try:
        for field, kind, label in EVIDENCE_FIELDS:
            for upload in request.files.getlist(field):
                if not upload.filename:
                    continue
                name = Path(upload.filename).name[:190]
                suffix = Path(name).suffix.lower()
                data = upload.read()
                if suffix not in MAGIC or not data.startswith(MAGIC[suffix]):
                    raise ValueError(f"{label}: only real PDF, JPG or PNG files are accepted.")
                if len(data) > 5 * 1024 * 1024:
                    raise ValueError(f"{label}: files must be 5 MB or smaller.")
                stored = uuid.uuid4().hex + suffix
                UPLOADS.mkdir(exist_ok=True)
                (UPLOADS / stored).write_bytes(data)
                saved.append((kind, name, stored, len(data), hashlib.sha256(data).hexdigest()))
    except Exception:
        discard(saved)
        raise
    return saved


def discard(saved):
    for row in saved:
        (UPLOADS / row[2]).unlink(missing_ok=True)


def insert_evidence(conn, claim_id, saved):
    for row in saved:
        conn.execute("INSERT INTO evidence (claim_id, evidence_type, file_name, stored_name, file_size, sha256)"
                     " VALUES (%s,%s,%s,%s,%s,%s)", (claim_id, *row))


def auto_verify(claim_id):
    try:
        pipeline.verify_claim(claim_id, g.user["user_id"])
    except Exception as error:
        app.logger.exception("verification failed")
        flash(f"Automatic verification could not run: {db.message(error)}", "bad")


@app.route("/claims/new", methods=["GET", "POST"])
@require("claims.create")
def new_claim():
    form, failure = request.form, None
    if request.method == "POST":
        saved = []
        try:
            saved = save_uploads()
            with as_user() as conn:                  # claim + evidence + audit rows: one transaction
                policy = conn.execute("SELECT * FROM policies WHERE policy_id = %s",
                                      (form.get("policy_id", type=int),)).fetchone()
                if not policy:
                    abort(403)
                claim_id = conn.execute(
                    """INSERT INTO claims (customer_id, vehicle_id, policy_id, centre_id, claim_type, incident_date,
                                           incident_location, description, claimed_amount)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING claim_id""",
                    (g.user["customer_id"], policy["vehicle_id"], policy["policy_id"],
                     form.get("centre_id", type=int), form.get("claim_type"), form.get("incident_date") or None,
                     form.get("incident_location", "").strip()[:150] or "Not stated",
                     form.get("description", "").strip(), form.get("claimed_amount") or None)).fetchone()["claim_id"]
                insert_evidence(conn, claim_id, saved)
            auto_verify(claim_id)
            flash("Claim registered and checked automatically. A claims officer will review it.", "good")
            return redirect(url_for("claim", claim_id=claim_id))
        except psycopg.Error as error:
            discard(saved)
            failure = db.message(error)
        except ValueError as error:
            failure = str(error)
        except Exception:
            discard(saved)
            raise
    with as_user() as conn:
        policies = my_policies(conn)
        centres = conn.execute("SELECT centre_id, name, city FROM claim_centres ORDER BY city, name").fetchall()
    return render_template("new_claim.html", policies=policies, centres=centres, form=form, failure=failure,
                           fields=EVIDENCE_FIELDS)


@app.route("/api/read-documents", methods=["POST"])
@require("claims.create")
def read_documents():
    """OCR the chosen documents in a temporary folder and suggest form values. Nothing is stored."""
    texts, problems = {}, []
    with tempfile.TemporaryDirectory() as folder:
        for field in ("police", "estimate"):
            upload = request.files.get(field)
            texts[field] = ""
            if not upload or not upload.filename:
                continue
            suffix, data = Path(upload.filename).suffix.lower(), upload.read(5 * 1024 * 1024 + 1)
            if suffix not in MAGIC or not data.startswith(MAGIC[suffix]) or len(data) > 5 * 1024 * 1024:
                problems.append(f"{upload.filename}: use a real PDF, JPG or PNG up to 5 MB.")
                continue
            path = Path(folder) / (field + suffix)
            path.write_bytes(data)
            try:
                texts[field] = pipeline.read_text(path)
            except Exception:
                app.logger.exception("OCR failed")
                problems.append(f"{upload.filename}: could not be read.")
    found = pipeline.suggest_from_documents(texts["police"], texts["estimate"])
    found["policy_id"] = None
    if found["registration_no"]:
        with as_user() as conn:                      # row level security: only this customer's policies
            row = conn.execute(
                """SELECT p.policy_id FROM policies p JOIN vehicles v USING (vehicle_id)
                   WHERE v.registration_no = %(reg)s AND p.status = 'Active'
                     AND (%(day)s::date IS NULL OR %(day)s::date BETWEEN p.start_date AND p.end_date)
                   ORDER BY p.policy_id LIMIT 1""",
                {"reg": found["registration_no"], "day": found["incident_date"]}).fetchone()
        if row:
            found["policy_id"] = row["policy_id"]
        else:
            problems.append(f"{found['registration_no']} has no active policy of yours on that date. Check the policy.")
    found["problems"] = problems
    return jsonify(found)


@app.route("/api/precheck", methods=["POST"])
@require("claims.create")
def precheck():
    data = request.get_json(force=True)
    with as_user() as conn:
        p = conn.execute(
            """SELECT p.*, v.registration_no FROM policies p JOIN vehicles v USING (vehicle_id)
               WHERE policy_id = %s""", (int(data.get("policy_id") or 0),)).fetchone()
    try:
        incident = date.fromisoformat(data.get("incident_date") or "")
    except ValueError:
        incident = None
    try:
        amount = float(data.get("claimed_amount") or 0)
    except ValueError:
        amount = 0
    length = len((data.get("description") or "").strip())
    checks = [("Signed in as customer (RBAC)", True),
              ("Policy belongs to you", bool(p)),
              (f"Policy status = Active{'' if not p else ' (now: ' + p['status'] + ')'}", bool(p) and p["status"] == "Active"),
              ("Incident date within policy period", bool(p and incident) and p["start_date"] <= incident <= p["end_date"]),
              ("Incident date not in the future", bool(incident) and incident <= date.today()),
              ("Description 20–2000 characters", 20 <= length <= 2000),
              ("Claimed amount > 0", amount > 0)]
    return jsonify([{"check": c, "ok": ok} for c, ok in checks])


# ------------------------------------------------------------------ claims (both roles)
@app.route("/claims")
@require("claims.read_own", "claims.read_all")
def claims():
    status = request.args.get("status", "")
    search = request.args.get("q", "").strip()
    with as_user() as conn:
        rows = conn.execute(
            """SELECT * FROM v_claim_summary
               WHERE (%(s)s = '' OR status = %(s)s)
                 AND (%(q)s = '' OR claim_no ILIKE %(like)s OR customer ILIKE %(like)s OR registration_no ILIKE %(like)s)
               ORDER BY claim_id DESC""", {"s": status, "q": search, "like": f"%{search}%"}).fetchall()
    return render_template("claims.html", claims=rows, status=status, search=search)


def visible_claim(conn, claim_id):
    """Row level security hides other people's claims, so 'not visible' means 'not allowed'."""
    row = conn.execute("SELECT * FROM v_claim_summary WHERE claim_id = %s", (claim_id,)).fetchone()
    if not row:
        abort(403)
    return row


@app.route("/claims/<int:claim_id>")
@require("claims.read_own", "claims.read_all")
def claim(claim_id):
    staff = g.user["role"] != "customer"
    with as_user() as conn:
        c = visible_claim(conn, claim_id)
        q = lambda sql, p=(claim_id,): conn.execute(sql, p).fetchall()
        evidence = q("SELECT * FROM evidence WHERE claim_id = %s ORDER BY evidence_id")
        extracted = {}
        for r in q("SELECT x.* FROM extracted_document_data x JOIN evidence e USING (evidence_id) WHERE e.claim_id = %s"):
            extracted.setdefault(r["evidence_id"], []).append((r["field_name"], r["field_value"]))
        verification = conn.execute("SELECT * FROM verifications WHERE claim_id = %s ORDER BY verification_id DESC LIMIT 1",
                                    (claim_id,)).fetchone()
        checks = q("SELECT * FROM verification_checks WHERE verification_id = %s ORDER BY (result = 'Match'), check_name",
                   (verification["verification_id"],)) if verification else []
        findings = q("SELECT * FROM ai_assessments WHERE claim_id = %s ORDER BY confidence DESC, damaged_part")
        decisions = q("SELECT d.*, e.name AS officer FROM claim_decisions d LEFT JOIN employees e USING (employee_id)"
                      " WHERE claim_id = %s ORDER BY decision_id")
        payable = conn.execute("SELECT estimate_payable(%s) AS v", (claim_id,)).fetchone()["v"]
        clauses, similar = [], []
        if staff:
            about = f"{c['claim_type']} claim: {c['description']}"
            clauses = rag.search(conn, about + " coverage exclusions required documents", k=3)
            similar = rag.similar_claims(conn, about)
    summary = pipeline.verdict(checks, float(verification["consistency_score"]), staff) if verification else None
    return render_template("claim.html", summary=summary, c=c, evidence=evidence, extracted=extracted, verification=verification,
                           checks=checks, findings=findings, decisions=decisions, payable=payable,
                           clauses=clauses, similar=similar, staff=staff, fields=EVIDENCE_FIELDS)


@app.route("/claims/<int:claim_id>/evidence", methods=["POST"])
@require("claims.create", "claims.decide")
def add_evidence(claim_id):
    saved = []
    try:
        saved = save_uploads()
        if not saved:
            raise ValueError("Choose at least one file.")
        with as_user() as conn:
            if visible_claim(conn, claim_id)["status"] in ("Approved", "Rejected"):
                raise ValueError("This claim is closed.")
            insert_evidence(conn, claim_id, saved)
        auto_verify(claim_id)
        flash("Evidence added and the claim was re-checked.", "good")
    except (ValueError, psycopg.Error) as error:
        discard(saved)
        flash(db.message(error), "bad")
    return redirect(url_for("claim", claim_id=claim_id))


@app.route("/evidence/<int:evidence_id>")
@require("claims.read_own", "claims.read_all")
def evidence_file(evidence_id):
    with as_user() as conn:
        row = conn.execute("SELECT * FROM evidence WHERE evidence_id = %s", (evidence_id,)).fetchone()
    if not row:
        abort(403)
    response = send_from_directory(UPLOADS, row["stored_name"], download_name=row["file_name"])
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.route("/claims/<int:claim_id>/<action>", methods=["POST"])
@require("claims.decide")
def claim_action(claim_id, action):
    try:
        if action == "verify":
            flash(f"Verification re-run. Evidence Consistency Score: {pipeline.verify_claim(claim_id, g.user['user_id'])}", "good")
        else:
            with as_user() as conn:
                if action == "review":
                    conn.execute("UPDATE claims SET status = 'Under Review' WHERE claim_id = %s", (claim_id,))
                elif action == "decide":
                    conn.execute("SELECT decide_claim(%s,%s,%s,%s,%s::numeric)",
                                 (claim_id, g.user["employee_id"], request.form.get("decision"),
                                  request.form.get("reason", "").strip(), request.form.get("amount") or None))
                    flash("Decision recorded.", "good")
                elif action == "pay":
                    conn.execute("UPDATE settlements SET payment_status = 'Paid', payment_date = CURRENT_DATE"
                                 " WHERE claim_id = %s AND payment_status = 'Pending'", (claim_id,))
                    flash("Settlement marked as paid (record only, no money is moved).", "good")
                else:
                    abort(404)
    except (psycopg.Error, LookupError) as error:
        flash(db.message(error), "bad")
    return redirect(url_for("claim", claim_id=claim_id))


# ------------------------------------------------------------------ assistant and claim centres
@app.route("/assistant")
@require("assistant.use")
def assistant():
    with as_user() as conn:
        history = conn.execute("SELECT question, answer, engine, latency_ms, asked_at FROM rag_search_logs"
                               " WHERE user_id = %s ORDER BY search_id DESC LIMIT 5", (g.user["user_id"],)).fetchall()
    return render_template("assistant.html", history=list(reversed(history)))


@app.route("/api/ask", methods=["POST"])
@require("assistant.use")
def ask():
    question = (request.get_json(force=True).get("question") or "").strip()[:500]
    if not question:
        abort(400)
    user = dict(g.user)

    def stream():
        try:
            for event in rag.answer(question, user):
                yield json.dumps(event, default=str) + "\n"
        except Exception:
            app.logger.exception("assistant failed")
            yield json.dumps({"type": "replace", "text": "Something went wrong while searching. Please try again."}) + "\n"
    return Response(stream(), mimetype="application/x-ndjson")


@app.route("/centres")
@require()
def centres():
    city, kind, make = (request.args.get(k, "") for k in ("city", "type", "make"))
    with as_user() as conn:
        rows = conn.execute(
            """SELECT cc.*, string_agg(cm.manufacturer, ', ' ORDER BY cm.manufacturer) AS makes
               FROM claim_centres cc LEFT JOIN centre_manufacturers cm USING (centre_id)
               WHERE (%(city)s = '' OR cc.city = %(city)s) AND (%(type)s = '' OR cc.centre_type = %(type)s)
                 AND (%(make)s = '' OR EXISTS (SELECT 1 FROM centre_manufacturers m
                                               WHERE m.centre_id = cc.centre_id AND m.manufacturer = %(make)s))
               GROUP BY cc.centre_id ORDER BY cc.city, cc.centre_type, cc.name""",
            {"city": city, "type": kind, "make": make}).fetchall()
        cities = [r["city"] for r in conn.execute("SELECT DISTINCT city FROM claim_centres ORDER BY 1")]
        makes = [r["manufacturer"] for r in conn.execute("SELECT DISTINCT manufacturer FROM centre_manufacturers ORDER BY 1")]
    return render_template("centres.html", centres=rows, cities=cities, makes=makes, city=city, kind=kind, make=make)


# ------------------------------------------------------------------ staff
@app.route("/dashboard")
@require("claims.read_all")
def dashboard():
    with as_user() as conn:
        q = lambda sql: conn.execute(sql).fetchall()
        stats = q("SELECT * FROM v_dashboard")[0]
        queue = q("SELECT * FROM v_claim_summary WHERE status IN ('Submitted','Under Review') ORDER BY filed_at LIMIT 8")
        monthly = q("""SELECT to_char(date_trunc('month', incident_date), 'Mon YY') AS label, count(*) AS n,
                              sum(claimed_amount) AS amount
                       FROM claims GROUP BY date_trunc('month', incident_date) ORDER BY date_trunc('month', incident_date)""")
        by_type = q("SELECT claim_type AS label, count(*) AS n FROM claims GROUP BY claim_type ORDER BY n DESC")
        activity = q("SELECT operation, table_name, record_id, logged_at FROM audit_logs ORDER BY log_id DESC LIMIT 8")
    return render_template("dashboard.html", s=stats, queue=queue, monthly=monthly, by_type=by_type, activity=activity)


@app.route("/policies", methods=["GET", "POST"])
@require("policies.manage")
def policies():
    if request.method == "POST":
        f = request.form
        try:
            with as_user() as conn:              # vehicle + policy + coverage in one transaction
                cid = f.get("customer_id", type=int)
                reg = f.get("registration_no", "").upper().replace(" ", "").replace("-", "")
                vehicle = conn.execute("SELECT * FROM vehicles WHERE registration_no = %s", (reg,)).fetchone()
                if not vehicle:
                    vehicle = conn.execute(
                        "INSERT INTO vehicles (customer_id, registration_no, manufacturer, model, year)"
                        " VALUES (%s,%s,%s,%s,%s) RETURNING *",
                        (cid, reg, f.get("manufacturer", "").strip() or None, f.get("model", "").strip() or None,
                         f.get("year", type=int))).fetchone()
                pid = conn.execute(
                    "INSERT INTO policies (customer_id, vehicle_id, product_id, policy_number, start_date, end_date)"
                    " VALUES (%s,%s,%s,%s,%s,%s) RETURNING policy_id",
                    (cid, vehicle["vehicle_id"], f.get("product_id", type=int), f.get("policy_number", "").strip() or None,
                     f.get("start_date") or None, f.get("end_date") or None)).fetchone()["policy_id"]
                idv = f.get("idv") or None
                third_party_only = conn.execute("SELECT name FROM insurance_products WHERE product_id = %s",
                                                (f.get("product_id", type=int),)).fetchone()["name"] == "Third Party Only"
                for kind, limit in ([("Third Party", 750000)] if third_party_only else
                                    [("Own Damage", idv), ("Theft", idv), ("Fire", idv), ("Third Party", 750000)]):
                    conn.execute("INSERT INTO policy_coverage (policy_id, coverage_type, coverage_limit) VALUES (%s,%s,%s)",
                                 (pid, kind, limit))
            flash("Policy issued.", "good")
        except psycopg.Error as error:
            flash(db.message(error), "bad")
        return redirect(url_for("policies"))
    with as_user() as conn:
        rows = conn.execute(
            """SELECT p.*, c.name AS customer, v.registration_no, v.manufacturer, v.model, pr.name AS product,
                      (SELECT count(*) FROM claims x WHERE x.policy_id = p.policy_id) AS claims
               FROM policies p JOIN customers c USING (customer_id) JOIN vehicles v USING (vehicle_id)
               JOIN insurance_products pr USING (product_id) ORDER BY p.policy_id""").fetchall()
        customers = conn.execute("SELECT customer_id, name, email FROM customers ORDER BY name").fetchall()
        products = conn.execute("SELECT * FROM insurance_products ORDER BY product_id").fetchall()
    return render_template("policies.html", policies=rows, customers=customers, products=products)


@app.route("/knowledge", methods=["GET", "POST"])
@require("knowledge.manage", "claims.read_all")
def knowledge():
    if request.method == "POST":
        if "knowledge.manage" not in g.user["permissions"]:
            abort(403)
        upload, title = request.files.get("document"), request.form.get("title", "").strip()
        try:
            if not upload or not upload.filename:
                raise ValueError("Choose a PDF, TXT or MD file.")
            data = upload.read()
            suffix = Path(upload.filename).suffix.lower()
            if suffix == ".pdf":
                from pypdf import PdfReader
                text = "\n\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages)
            elif suffix in (".txt", ".md"):
                text = data.decode("utf-8", "replace")
            else:
                raise ValueError("Only PDF, TXT or MD files can be added.")
            with as_user() as conn:
                n = rag.add_document(conn, title or Path(upload.filename).stem[:150], "Uploaded", text.replace("\x00", ""))
            flash(f"Document indexed: {n} chunks embedded into pgvector.", "good")
        except psycopg.errors.UniqueViolation:
            flash("A document with this title already exists.", "bad")
        except Exception as error:
            flash(f"Could not index the document: {db.message(error)}", "bad")
        return redirect(url_for("knowledge"))
    with as_user() as conn:
        docs = conn.execute("""SELECT d.*, count(c.chunk_id) AS chunks FROM knowledge_documents d
                               LEFT JOIN document_chunks c USING (doc_id) GROUP BY d.doc_id ORDER BY d.doc_id""").fetchall()
        history = conn.execute("SELECT count(*) AS n, coalesce(round(avg(latency_ms)), 0) AS ms FROM rag_search_logs").fetchone()
    return render_template("knowledge.html", docs=docs, history=history)


@app.route("/users", methods=["GET", "POST"])
@require("users.manage")
def users():
    if request.method == "POST":
        f = request.form
        try:
            if len(f.get("password", "")) < 8:
                raise ValueError("Use a password of at least 8 characters.")
            with as_user() as conn:
                eid = conn.execute("INSERT INTO employees (name, email, role) VALUES (%s,%s,%s) RETURNING employee_id",
                                   (f.get("name", "").strip(), f.get("email", "").strip().lower(), f.get("role"))
                                   ).fetchone()["employee_id"]
                conn.execute("INSERT INTO users (password_hash, employee_id) VALUES (%s,%s)",
                             (generate_password_hash(f["password"]), eid))
            flash("Employee account created.", "good")
        except (psycopg.Error, ValueError) as error:
            flash(db.message(error), "bad")
        return redirect(url_for("users"))
    with as_user() as conn:
        rows = conn.execute(
            """SELECT u.user_id, coalesce(c.name, e.name) AS name, coalesce(c.email, e.email) AS email,
                      coalesce(e.role, 'customer') AS role
               FROM users u LEFT JOIN customers c USING (customer_id) LEFT JOIN employees e USING (employee_id)
               ORDER BY u.user_id""").fetchall()
        matrix = conn.execute("""SELECT r.role_name, r.description, string_agg(p.permission, ', ' ORDER BY p.permission) AS perms
                                 FROM roles r JOIN role_permissions p USING (role_name) GROUP BY r.role_name""").fetchall()
    return render_template("users.html", users=rows, matrix=matrix)


@app.route("/audit")
@require("audit.view")
def audit():
    with as_user() as conn:
        logs = conn.execute(
            """SELECT a.*, coalesce(c.name, e.name, 'system') AS actor FROM audit_logs a
               LEFT JOIN users u USING (user_id) LEFT JOIN customers c USING (customer_id)
               LEFT JOIN employees e USING (employee_id) ORDER BY log_id DESC LIMIT 100""").fetchall()
        broken = conn.execute("SELECT * FROM verify_audit_chain()").fetchone()
        total = conn.execute("SELECT count(*) AS n FROM audit_logs").fetchone()["n"]
    for row in logs:
        old, new = row["old_value"] or {}, row["new_value"] or {}
        row["changes"] = [(k, old.get(k), new.get(k)) for k in (new or old) if old.get(k) != new.get(k)]
    return render_template("audit.html", logs=logs, broken=broken, total=total)


from . import lab  # noqa: E402,F401  (registers the DBMS Lab routes)

if os.environ.get("IC_WARM"):         # load the embedding model now, not on the first question
    threading.Thread(target=rag.embed, args=(["warm up"],), daemon=True).start()
