"""Automated claim verification: OCR -> field extraction -> damage findings -> consistency score.

The score assists the officer. It never approves or rejects anything.
"""
import re
from datetime import date, datetime
from pathlib import Path

from . import db

UPLOADS = Path(__file__).resolve().parent.parent / "uploads"

PARTS = {  # canonical part -> words that mean it
    "Front Bumper": r"front\s+bumper", "Rear Bumper": r"rear\s+bumper", "Headlight": r"head\s?-?\s?(light|lamp)",
    "Tail Light": r"tail\s?-?\s?(light|lamp)", "Fender": r"fender", "Bonnet": r"bonnet|\bhood\b",
    "Windshield": r"wind\s?(shield|screen)", "Front Door": r"front\s+door", "Rear Door": r"rear\s+door",
    "Side Mirror": r"(side|wing|rear\s?view)\s+mirror|\borvm\b", "Radiator": r"radiator", "Boot Lid": r"boot\s+(lid|door)|\bdicky\b",
}


def read_text(path):
    """Text of a document. Images and scanned PDFs go through Tesseract OCR."""
    import pytesseract
    from PIL import Image

    if path.suffix.lower() == ".pdf":
        from pypdf import PdfReader
        pages = []
        for page in PdfReader(path).pages:
            text = page.extract_text() or ""
            if not text.strip():
                text = "\n".join(pytesseract.image_to_string(i.image, timeout=30) for i in page.images)
            pages.append(text)
        return "\n".join(pages)
    with Image.open(path) as image:
        return pytesseract.image_to_string(image, timeout=30)


def find_parts(text):
    """{part: severity} for every vehicle part mentioned; severity comes from the words on the same line."""
    found = {}
    for line in re.split(r"[\n.;]", text.lower()):
        for part, pattern in PARTS.items():
            if re.search(pattern, line):
                if re.search(r"shatter|crush|totall|severe|beyond repair", line):
                    severity = "Severe"
                elif re.search(r"scratch|paint|minor|polish", line):
                    severity = "Minor"
                else:
                    severity = "Moderate"
                found.setdefault(part, severity)
    return found


def find_dates(text):
    out = set()
    for token in re.findall(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[/-]\d{1,2}[/-]\d{4}\b|\b\d{1,2}\s+[A-Z][a-z]{2,8}\s+\d{4}\b", text):
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d %b %Y", "%d %B %Y"):
            try:
                out.add(datetime.strptime(" ".join(token.split()), fmt).date())
                break
            except ValueError:
                pass
    return out


def extract_fields(text):
    fields = []
    # OCR often confuses 0/O, 1/I and 5/S; the plate format says which one each position must be
    to_digit, to_letter = str.maketrans("OIlS", "0115"), str.maketrans("01", "OI")
    for state, rto, series, number in re.findall(
            r"\b([A-Z]{2})[ -]?([0-9OIlS]{2})[ -]?([A-Z01]{1,3}?)[ -]?([0-9OIlS]{4})\b", text):
        fields.append(("registration_no",
                       state + rto.translate(to_digit) + series.translate(to_letter) + number.translate(to_digit)))
    fields += [("date", d.isoformat()) for d in sorted(find_dates(text))]
    totals = re.findall(r"(?:grand\s+total|total\s+estimate|total\s+amount|total)\D{0,20}?([\d,]+(?:\.\d{1,2})?)", text, re.I)
    if totals:
        fields.append(("total_amount", totals[-1].replace(",", "")))
    fir = re.search(r"FIR\s*(?:No\.?|Number)?\s*[:#]?\s*([A-Z0-9/-]*\d[A-Z0-9/-]*)", text, re.I)
    if fir:
        fields.append(("fir_no", fir.group(1)))
    fields += [("damaged_part", part) for part in find_parts(text)]
    return list(dict.fromkeys(fields))


def suggest_from_documents(police_text, estimate_text):
    """Form values read from the documents. The customer's own description is deliberately NOT generated:
    it must stay independent so that comparing it with the estimate still means something."""
    police, estimate = extract_fields(police_text), extract_fields(estimate_text)
    first = lambda fields, name: next((v for f, v in fields if f == name), None)
    place = re.search(r"^\s*Place\s*:\s*(.+)$", police_text, re.I | re.M)
    dates = sorted(find_dates(police_text))
    return {"registration_no": first(police, "registration_no") or first(estimate, "registration_no"),
            "incident_date": dates[0].isoformat() if dates else None,
            "claimed_amount": first(estimate, "total_amount"),
            "incident_location": place.group(1).strip()[:150] if place else None,
            "parts": list(find_parts(estimate_text))}


def verdict(checks, score, staff):
    """The checks put into one plain sentence plus the points that need a human look."""
    issues = [c for c in checks if c["result"] != "Match"]
    if not staff:                       # customers only see what they can act on
        missing = [c["detail"] for c in issues if c["result"] == "Missing"]
        if missing:
            return {"level": "warn", "title": "Something is missing from your claim", "points": missing}
        return {"level": "ok", "title": "We have your claim. A claims officer will review it.", "points": []}
    if not issues:
        return {"level": "ok", "title": "Everything matches", "points": []}
    n = len(issues)
    things = "one thing" if n == 1 else f"{n} things"
    if score >= 80:
        return {"level": "warn", "title": f"Mostly consistent. Check {things}:", "points": [c["detail"] for c in issues]}
    return {"level": "bad", "title": f"Needs careful review. Check {things}:", "points": [c["detail"] for c in issues]}


def required_documents(claim_type):
    return {"Collision": ["Image", "Police Report", "Repair Estimate"],
            "Theft": ["Police Report"],
            "Fire": ["Image", "Police Report", "Repair Estimate"],
            "Third Party": ["Image", "Police Report"],
            "Natural Calamity": ["Image", "Repair Estimate"]}[claim_type]


def evaluate(claim, coverage, evidence, texts, reused, prior_claims):
    """Pure function: facts in, (checks, damage findings, score) out. `texts` maps evidence_id -> document text."""
    checks = []

    def add(name, result, detail, weight):
        checks.append((name, result, detail[:400], weight))

    add("Policy active on incident date", "Match",
        f"{claim['policy_number']} covers {claim['incident_date']:%d %b %Y}", 10)

    have = {e["evidence_type"] for e in evidence}
    for doc in required_documents(claim["claim_type"]):
        add(f"Document: {doc}", "Match" if doc in have else "Missing",
            f"{doc} attached" if doc in have else f"{doc} has not been uploaded", 8)

    by_type = {}
    for e in evidence:
        by_type.setdefault(e["evidence_type"], "")
        by_type[e["evidence_type"]] += "\n" + texts.get(e["evidence_id"], "")
    police, estimate = by_type.get("Police Report", ""), by_type.get("Repair Estimate", "")

    regs = {v for f, v in extract_fields(police + "\n" + estimate) if f == "registration_no"}
    if not regs:
        add("Registration number in documents", "Missing", "No registration number could be read from the documents", 12)
    elif regs == {claim["registration_no"]}:
        add("Registration number in documents", "Match", f"Documents show {claim['registration_no']}", 12)
    else:
        add("Registration number in documents", "Mismatch",
            f"Documents show {', '.join(sorted(regs))}; insured vehicle is {claim['registration_no']}", 12)

    if "Police Report" in have:
        dates = find_dates(police)
        if not dates:
            add("Incident date vs police report", "Missing", "No date could be read from the police report", 10)
        else:
            ok = claim["incident_date"] in dates
            add("Incident date vs police report", "Match" if ok else "Mismatch",
                f"Police report {'confirms' if ok else 'does not mention'} {claim['incident_date']:%d %b %Y}", 10)

    if "Repair Estimate" in have:
        total = next((float(v) for f, v in extract_fields(estimate) if f == "total_amount"), None)
        claimed = float(claim["claimed_amount"])
        if total is None:
            add("Claimed amount vs repair estimate", "Missing", "No total could be read from the estimate", 12)
        else:
            ok = claimed <= total * 1.10
            add("Claimed amount vs repair estimate", "Match" if ok else "Mismatch",
                f"Claimed Rs {claimed:,.0f}; estimate total Rs {total:,.0f}", 12)

    limit = coverage.get({"Theft": "Theft", "Fire": "Fire", "Third Party": "Third Party"}.get(claim["claim_type"], "Own Damage"))
    if limit is None:
        add("Coverage for this claim type", "Mismatch", f"The policy has no cover for a {claim['claim_type']} claim", 15)
    else:
        ok = claim["claimed_amount"] <= limit
        add("Coverage for this claim type", "Match" if ok else "Mismatch",
            f"Coverage limit Rs {limit:,.0f}; claimed Rs {claim['claimed_amount']:,.0f}", 10)

    delay = (claim["filed_at"].date() - claim["incident_date"]).days
    add("Claim intimation delay", "Match" if delay <= 7 else "Mismatch", f"Filed {delay} day(s) after the incident", 5)

    add("Evidence not reused", "Mismatch" if reused else "Match",
        f"Identical file already used in {', '.join(reused)}" if reused else "No identical file found in other claims", 20)

    if prior_claims:
        add("Claim history", "Match" if prior_claims < 3 else "Mismatch",
            f"{prior_claims} other claim(s) on this policy", 5)

    # damaged parts: what the customer described vs what the estimate bills
    said, billed = find_parts(claim["description"]), find_parts(estimate)
    findings = []
    for part in sorted(set(said) | set(billed)):
        if part in said and part in billed:
            findings.append((part, billed[part], 0.92, "Description + repair estimate"))
            add(f"Damage: {part}", "Match", f"{part} described and listed in the estimate", 6)
        elif part in billed:
            findings.append((part, billed[part], 0.70, "Repair estimate only"))
            add(f"Damage: {part}", "Mismatch", f"{part} is in the estimate but was not described", 6)
        else:
            findings.append((part, said[part], 0.55, "Description only"))
            if "Repair Estimate" in have:
                add(f"Damage: {part}", "Mismatch", f"{part} was described but is not in the estimate", 6)

    score = round(100 * sum(w for _, r, _, w in checks if r == "Match") / sum(w for *_, w in checks), 2)
    return checks, findings, score


def verify_claim(claim_id, user_id=None):
    """Run the whole pipeline for one claim and store the result in one transaction."""
    with db.tx("system", user_id) as conn:
        claim = conn.execute(
            "SELECT s.*, v.registration_no FROM v_claim_summary s JOIN claims c USING (claim_id)"
            " JOIN vehicles v ON v.vehicle_id = c.vehicle_id WHERE s.claim_id = %s", (claim_id,)).fetchone()
        if not claim:
            raise LookupError("Claim not found")
        coverage = {r["coverage_type"]: r["coverage_limit"] for r in conn.execute(
            "SELECT coverage_type, coverage_limit FROM policy_coverage WHERE policy_id = %s", (claim["policy_id"],))}
        evidence = conn.execute("SELECT * FROM evidence WHERE claim_id = %s ORDER BY evidence_id", (claim_id,)).fetchall()

        texts = {}
        for e in evidence:
            if e["evidence_type"] in ("Police Report", "Repair Estimate"):
                try:
                    texts[e["evidence_id"]] = read_text(UPLOADS / e["stored_name"])
                except Exception as error:       # unreadable file must not block the claim
                    print(f"OCR failed for evidence {e['evidence_id']}: {error}")
                    texts[e["evidence_id"]] = ""
            conn.execute("DELETE FROM extracted_document_data WHERE evidence_id = %s", (e["evidence_id"],))
            for field, value in extract_fields(texts.get(e["evidence_id"], "")):
                conn.execute("INSERT INTO extracted_document_data VALUES (%s,%s,%s)", (e["evidence_id"], field, value[:500]))

        # subquery + join: the same file bytes attached to a different claim
        reused = [r["claim_no"] for r in conn.execute(
            """SELECT DISTINCT 'CLM-' || lpad(claim_id::text, 3, '0') AS claim_no FROM evidence
               WHERE claim_id <> %s AND sha256 IN (SELECT sha256 FROM evidence WHERE claim_id = %s)""",
            (claim_id, claim_id))]
        prior = conn.execute("SELECT count(*) AS n FROM claims WHERE policy_id = %s AND claim_id < %s",
                             (claim["policy_id"], claim_id)).fetchone()["n"]

        checks, findings, score = evaluate(claim, coverage, evidence, texts, reused, prior)

        conn.execute("DELETE FROM ai_assessments WHERE claim_id = %s", (claim_id,))
        for part, severity, confidence, source in findings:
            conn.execute("INSERT INTO ai_assessments (claim_id, damaged_part, severity, confidence, source)"
                         " VALUES (%s,%s,%s,%s,%s)", (claim_id, part, severity, confidence, source))
        vid = conn.execute("INSERT INTO verifications (claim_id, consistency_score) VALUES (%s,%s)"
                           " RETURNING verification_id", (claim_id, score)).fetchone()["verification_id"]
        for check in checks:
            conn.execute("INSERT INTO verification_checks VALUES (%s,%s,%s,%s,%s)", (vid, *check))
    return score
