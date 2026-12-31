"""Demo data. Every name, number, address and document here is fictional sample data."""
import hashlib
import random
import uuid
from datetime import date, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from werkzeug.security import generate_password_hash

from app import db, pipeline, rag

ROOT = Path(__file__).resolve().parent
DEMO_PASSWORD = "Demo@123"          # local demo accounts only
SAMPLE_DAY = date.today() - timedelta(days=2)   # keeps the upload samples recent on every reset


# ---------------------------------------------------------------- tiny document generators
def text_pdf(path, lines):
    """A minimal one-page PDF with a real text layer."""
    esc = lambda s: s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    body = "BT /F1 12 Tf 50 780 Td 18 TL " + " ".join(f"({esc(l)}) Tj T*" for l in lines) + " ET"
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               f"<< /Length {len(body)} >>\nstream\n{body}\nendstream"]
    out, offsets = "%PDF-1.4\n", []
    for n, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{obj}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010d} 00000 n \n" for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    path.write_bytes(out.encode("latin-1"))


def scan_png(path, lines):
    """A 'scanned' document: an image of text, so that OCR really has to read it."""
    image = Image.new("RGB", (1240, 120 + 58 * len(lines)), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=32)
    for i, line in enumerate(lines):
        draw.text((70, 60 + 58 * i), line, fill="black", font=font)
    image.save(path)


def photo_png(path, label):
    """Placeholder damage photograph (a drawing, clearly marked as a sample)."""
    image = Image.new("RGB", (900, 560), "#9fb3c8")
    d = ImageDraw.Draw(image)
    d.rectangle((0, 400, 900, 560), fill="#4b5563")
    d.polygon([(130, 380), (170, 260), (300, 250), (380, 170), (610, 170), (700, 260), (800, 280), (800, 380)], fill="#b91c1c")
    for x in (270, 660):
        d.ellipse((x - 62, 330, x + 62, 454), fill="#111827")
        d.ellipse((x - 28, 364, x + 28, 420), fill="#9ca3af")
    d.line([(150, 300), (195, 330), (165, 345), (215, 372)], fill="#111827", width=7)
    d.text((30, 25), f"SAMPLE PHOTO - {label}", fill="#111827", font=ImageFont.load_default(size=34))
    image.save(path)


def police_lines(fir, reg, day, place):
    return ["KARNATAKA POLICE - SAMPLE REPORT (fictional)", f"FIR No: {fir}", f"Date of incident: {day:%d-%m-%Y}",
            f"Vehicle registration: {reg}", f"Place: {place}", "Statement recorded. No injuries reported."]


def estimate_lines(reg, items):
    return ["SAMPLE GARAGE - REPAIR ESTIMATE (fictional)", f"Vehicle registration: {reg}", ""] + \
           [f"{name} ........ Rs. {amount}" for name, amount in items] + ["", f"Total: Rs. {sum(a for _, a in items)}"]


def make_evidence(conn, claim_id, kind, file_name, maker, *args):
    stored = uuid.uuid4().hex + Path(file_name).suffix
    pipeline.UPLOADS.mkdir(exist_ok=True)
    path = pipeline.UPLOADS / stored
    maker(path, *args)
    data = path.read_bytes()
    conn.execute("INSERT INTO evidence (claim_id, evidence_type, file_name, stored_name, file_size, sha256)"
                 " VALUES (%s,%s,%s,%s,%s,%s)", (claim_id, kind, file_name, stored, len(data), hashlib.sha256(data).hexdigest()))


def seed():
    with db.tx("system") as conn:
        run = conn.execute
        for role, about in [("customer", "Policyholder"), ("officer", "Reviews and decides claims"), ("admin", "Manages users, knowledge and audit")]:
            run("INSERT INTO roles VALUES (%s,%s)", (role, about))
        for role, perms in {"customer": ["claims.create", "claims.read_own", "assistant.use"],
                            "officer": ["claims.read_all", "claims.decide", "policies.manage", "assistant.use", "lab.view"],
                            "admin": ["claims.read_all", "policies.manage", "users.manage", "audit.view", "knowledge.manage",
                                      "assistant.use", "lab.view"]}.items():
            for p in perms:
                run("INSERT INTO role_permissions VALUES (%s,%s)", (role, p))
        hashed = lambda: generate_password_hash(DEMO_PASSWORD)

        for name, email, phone, city in [
                ("Rahul Sharma", "rahul@gmail.com", "9845011111", "Bengaluru"),
                ("Priya Kumar", "priya@gmail.com", "9845022222", "Bengaluru"),
                ("Arjun Rao", "arjun@example.com", "9845033333", "Mysuru"),
                ("Meera Nair", "meera@example.com", "9845044444", "Bengaluru"),
                ("Kiran Das", "kiran@example.com", "9845055555", "Chennai")]:
            cid = run("INSERT INTO customers (name,email,phone,city) VALUES (%s,%s,%s,%s) RETURNING customer_id",
                      (name, email, phone, city)).fetchone()["customer_id"]
            run("INSERT INTO users (password_hash, customer_id) VALUES (%s,%s)", (hashed(), cid))
        for name, email, role in [("Anita Desai", "officer@insureclaim.in", "officer"), ("Vikram Shetty", "admin@insureclaim.in", "admin")]:
            eid = run("INSERT INTO employees (name,email,role) VALUES (%s,%s,%s) RETURNING employee_id", (name, email, role)).fetchone()["employee_id"]
            run("INSERT INTO users (password_hash, employee_id) VALUES (%s,%s)", (hashed(), eid))

        for row in [("Third Party Only", "Compulsory liability cover.", 0, False),
                    ("Comprehensive", "Own damage, theft, fire and third party.", 1000, False),
                    ("Comprehensive Zero Dep", "Comprehensive without depreciation deduction.", 2000, True)]:
            run("INSERT INTO insurance_products (name,description,deductible,zero_dep) VALUES (%s,%s,%s,%s)", row)

        for row in [(1, "KA03AB1234", "Maruti Suzuki", "Swift", 2022), (2, "KA05MN4521", "Hyundai", "i20", 2021),
                    (3, "KA01HK7788", "Tata", "Nexon", 2023), (4, "KA51ZX0912", "Honda", "City", 2020),
                    (5, "TN09CD3456", "Mahindra", "XUV300", 2022)]:
            run("INSERT INTO vehicles (customer_id,registration_no,manufacturer,model,year) VALUES (%s,%s,%s,%s,%s)", row)

        # customer, vehicle, product, number, start, end, status, insured value   -> ids 101..106
        for cid, vid, product, number, start, end, status, idv in [
                (1, 1, 2, "PN-2026-0101", "2026-04-01", "2027-03-31", "Active", 400000),
                (1, 1, 2, "PN-2025-0102", "2025-11-01", "2026-10-31", "Expired", 450000),
                (2, 2, 3, "PN-2026-0103", "2026-02-15", "2027-02-14", "Active", 600000),
                (3, 3, 2, "PN-2026-0104", "2026-06-10", "2027-06-09", "Active", 850000),
                (4, 4, 3, "PN-2026-0105", "2026-01-20", "2027-01-19", "Active", 700000),
                (5, 5, 1, "PN-2026-0106", "2026-03-05", "2027-03-04", "Active", 0)]:
            pid = run("INSERT INTO policies (customer_id,vehicle_id,product_id,policy_number,start_date,end_date,status)"
                      " VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING policy_id", (cid, vid, product, number, start, end, status)).fetchone()["policy_id"]
            covers = [("Third Party", 750000)] if product == 1 else \
                [("Own Damage", idv), ("Theft", idv), ("Fire", idv), ("Third Party", 750000)]
            for kind, limit in covers:
                run("INSERT INTO policy_coverage (policy_id,coverage_type,coverage_limit) VALUES (%s,%s,%s)", (pid, kind, limit))

        everyone = ["Maruti Suzuki", "Hyundai", "Tata", "Honda", "Mahindra"]
        centres = [
            ("InsureClaim Jayanagar Branch", "Branch Office", "Bengaluru", "11th Main, 4th Block, Jayanagar", "560011", []),
            ("RV Road Claim Desk", "Claim Desk", "Bengaluru", "Mysuru Road, near RVCE", "560059", []),
            ("Deccan Auto Care", "Cashless Garage", "Bengaluru", "80 Feet Road, Koramangala", "560034", ["Maruti Suzuki", "Hyundai", "Honda"]),
            ("Sapphire Motors", "Cashless Garage", "Bengaluru", "Outer Ring Road, Marathahalli", "560037", everyone),
            ("Northline Body Shop", "Cashless Garage", "Bengaluru", "Bellary Road, Hebbal", "560024", ["Tata", "Mahindra"]),
            ("InsureClaim Mysuru Branch", "Branch Office", "Mysuru", "Sayyaji Rao Road", "570001", []),
            ("Palace City Garage", "Cashless Garage", "Mysuru", "Hunsur Road", "570017", everyone),
            ("InsureClaim Chennai Branch", "Branch Office", "Chennai", "Anna Salai, Teynampet", "600018", []),
            ("Marina Car Works", "Cashless Garage", "Chennai", "OMR, Perungudi", "600096", ["Mahindra", "Hyundai", "Maruti Suzuki"]),
            ("InsureClaim Mumbai Branch", "Branch Office", "Mumbai", "Andheri East", "400069", []),
            ("Harbour Auto Hub", "Cashless Garage", "Mumbai", "LBS Marg, Bhandup", "400078", ["Tata", "Honda", "Maruti Suzuki"]),
            ("InsureClaim Delhi Claim Desk", "Claim Desk", "Delhi", "Connaught Place", "110001", []),
            ("Capital Motor Garage", "Cashless Garage", "Delhi", "Okhla Phase II", "110020", everyone),
            ("InsureClaim Hyderabad Branch", "Branch Office", "Hyderabad", "Banjara Hills Road 12", "500034", []),
        ]
        random.seed(7)
        for name, kind, city, address, pin, makes in centres:
            centre = run("INSERT INTO claim_centres (name,centre_type,city,address,pincode,phone,open_hours)"
                         " VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING centre_id",
                         (name, kind, city, address, pin, f"1800-000-{random.randint(1000, 9999)}",
                          "Mon–Sat, 9 am – 7 pm" if kind == "Cashless Garage" else "Mon–Fri, 10 am – 5 pm")).fetchone()["centre_id"]
            for make in makes:
                run("INSERT INTO centre_manufacturers VALUES (%s,%s)", (centre, make))

        for path, kind, title in [("01_comprehensive_policy.md", "Policy Wording", "Motor Policy Wording"),
                                  ("02_claim_guideline.md", "Claim Guideline", "Claim Guideline"),
                                  ("03_faq.md", "FAQ", "Frequently Asked Questions")]:
            rag.add_document(conn, title, kind, (ROOT / "data" / "knowledge" / path).read_text())

        past = [
            ("Front-end collision at a signal; front bumper and headlight replaced.", "Approved", 31500),
            ("Rear-ended in traffic; rear bumper and tail light damaged.", "Approved", 18200),
            ("Side swipe broke the side mirror and scratched the front door.", "Approved", 7400),
            ("Hailstorm cracked the windshield and dented the bonnet.", "Approved", 26800),
            ("Vehicle submerged in flood and engine cranked afterwards; engine damage claimed.", "Rejected", 0),
            ("Two-vehicle collision where the driver held no valid licence.", "Rejected", 0),
            ("Parked car stolen at night; police non-traceable report received.", "Approved", 415000),
            ("Short circuit fire in engine bay while driving.", "Approved", 96000),
            ("Tyres worn out and claimed as accident damage.", "Rejected", 0),
            ("Accident two days after the policy had expired.", "Rejected", 0),
        ]
        for (summary, outcome, amount), vec in zip(past, rag.embed(p[0] for p in past)):
            run("INSERT INTO historical_claims (summary,outcome,settled_amount,embedding) VALUES (%s,%s,%s,%s::vector)",
                (summary, outcome, amount, vec))

    # ------------------------------------------------------------ sample claims CLM-001 .. CLM-006
    claims = [
        (1, 1, 101, 3, "2026-11-20", 40000, "12th Main, Jayanagar",
         "Front accident damage: the car ahead braked suddenly and my front bumper and headlight were damaged.",
         [("Front Bumper replacement", 24000), ("Headlight assembly", 11000), ("Fender repair and paint", 5000)], True),
        (2, 2, 103, 3, "2026-12-02", 15000, "Indiranagar 100 Feet Road",
         "A two wheeler hit the side of my parked car and broke the side mirror and scratched the front door.",
         [("Side mirror replacement", 9000), ("Front door scratch repair", 6000)], False),
        (1, 1, 101, 4, "2026-10-12", 8000, "Koramangala 5th Block",
         "Reversing in a basement I hit a pillar and damaged the rear bumper of the car.",
         [("Rear bumper repair", 8500)], True),
        (4, 4, 105, 4, "2026-11-05", 30000, "Hosur Road",
         "A hailstorm on the highway cracked the windshield and dented the bonnet of my car.",
         [("Windshield replacement", 11000), ("Bonnet dent repair", 6000)], True),
        (3, 3, 104, 7, "2026-12-05", 62500, "Mysuru Ring Road",
         "Collision with a divider damaged the front bumper, radiator and bonnet of my car.",
         [("Front bumper", 22000), ("Radiator", 24500), ("Bonnet", 16000)], True),
        (4, 4, 105, 3, "2026-11-28", 22000, "Silk Board Junction",
         "An auto rickshaw hit my car from behind and damaged the rear bumper and tail light.",
         [("Rear bumper replacement", 14000), ("Tail light", 8000)], True),
    ]
    for n, (cust, veh, pol, centre, day_s, amount, place, text, items, police) in enumerate(claims, 1):
        day = date.fromisoformat(day_s)
        reg = ["KA03AB1234", "KA05MN4521", "KA01HK7788", "KA51ZX0912"][veh - 1]
        with db.tx("system", cust) as conn:
            cid = conn.execute(
                "INSERT INTO claims (customer_id,vehicle_id,policy_id,centre_id,incident_date,incident_location,description,"
                "claimed_amount,filed_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::date + interval '1 day 10 hours') RETURNING claim_id",
                (cust, veh, pol, centre, day, place, text, amount, day)).fetchone()["claim_id"]
            make_evidence(conn, cid, "Image", f"damage_{cid}.png", photo_png, f"claim {cid}")
            if police:
                make_evidence(conn, cid, "Police Report", "police.png", scan_png,
                              police_lines(f"{200 + cid}/2026", reg, day, place))
            make_evidence(conn, cid, "Repair Estimate", "repair.pdf", text_pdf, estimate_lines(reg, items))
            if n == 4:
                conn.execute("UPDATE claims SET claim_type = 'Natural Calamity' WHERE claim_id = %s", (cid,))
        pipeline.verify_claim(cid)

    officer_user, officer = 6, 1
    with db.tx("officer", officer_user) as conn:
        run = conn.execute
        run("UPDATE claims SET status='Under Review' WHERE claim_id IN (1, 6)")
        run("SELECT decide_claim(1,%s,'Clarification Required','Estimate lists a fender repair that was not described.')", (officer,))
        run("SELECT decide_claim(3,%s,'Approved','Documents consistent with the description.', estimate_payable(3))", (officer,))
        run("UPDATE settlements SET payment_status='Paid', payment_date=CURRENT_DATE WHERE claim_id=3")
        run("SELECT decide_claim(4,%s,'Rejected','Photographs do not show hail damage; the dents predate the incident.')", (officer,))
        # sample history: date the seeded decisions a few days after filing instead of "now"
        run("UPDATE claim_decisions d SET decision_date = c.filed_at + interval '3 days' FROM claims c WHERE c.claim_id = d.claim_id")

    # ------------------------------------------------------------ files to upload during a live demonstration
    samples = ROOT / "data" / "sample_evidence"
    samples.mkdir(parents=True, exist_ok=True)
    day = SAMPLE_DAY
    photo_png(samples / "damage_photo.png", "rear damage")
    scan_png(samples / "police_report_scan.png", police_lines("318/2026", "KA03AB1234", day, "Jayanagar 12th Main"))
    text_pdf(samples / "repair_estimate.pdf", estimate_lines("KA03AB1234", [("Rear bumper replacement", 17000), ("Tail light", 8000)]))
