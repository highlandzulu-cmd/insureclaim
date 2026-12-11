"""Retrieval-Augmented Generation: chunk -> embed -> pgvector + full-text search -> local LLM."""
import json
import os
import re
import time
import urllib.request
from functools import lru_cache

from . import db

EMBED_MODEL = "sentence-transformers/all-MiniLM-L6-v2"   # 384 dimensions
LLM_MODEL = os.environ.get("IC_LLM", "llama3.2:3b")
OLLAMA = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")


@lru_cache(maxsize=1)
def _model():
    from sentence_transformers import SentenceTransformer
    try:
        return SentenceTransformer(EMBED_MODEL, local_files_only=True)
    except Exception:
        return SentenceTransformer(EMBED_MODEL)


def embed(texts):
    return [db.vector(v) for v in _model().encode(list(texts), normalize_embeddings=True)]


def chunk(text, size=700):
    """Split on '## ' headings, then pack paragraphs into pieces of about `size` characters."""
    chunks, section = [], "General"
    for block in re.split(r"\n(?=#{1,3} )", "\n" + text.strip()):
        block = block.strip()
        if block.startswith("#"):
            head, _, block = block.partition("\n")
            section = head.lstrip("# ").strip()
        piece = ""
        for para in filter(None, (p.strip() for p in re.split(r"\n\s*\n", block))):
            while len(para) > size:                       # very long paragraph (e.g. from a PDF)
                cut = para.rfind(" ", 0, size)
                cut = cut if cut > size // 2 else size
                chunks.append((section, para[:cut].strip()))
                para = para[cut:].strip()
            if piece and len(piece) + len(para) > size:
                chunks.append((section, piece))
                piece = ""
            piece = (piece + "\n" + para).strip()
        if piece:
            chunks.append((section, piece))
    return chunks


def add_document(conn, title, doc_type, text):
    parts = chunk(text)
    if not parts:
        raise ValueError("No readable text in the document")
    doc_id = conn.execute("INSERT INTO knowledge_documents (title, doc_type) VALUES (%s, %s) RETURNING doc_id",
                          (title, doc_type)).fetchone()["doc_id"]
    vectors = embed(f"{title}. {s}. {c}" for s, c in parts)
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO document_chunks (doc_id, chunk_no, section, content, embedding) VALUES (%s,%s,%s,%s,%s::vector)",
            [(doc_id, n, s[:150], c, v) for n, ((s, c), v) in enumerate(zip(parts, vectors), 1)])
    return len(parts)


# Hybrid search: vector similarity and keyword rank, merged with Reciprocal Rank Fusion
SEARCH_SQL = """
WITH q AS (
    SELECT %(vec)s::vector AS v,
           to_tsquery('english', replace(plainto_tsquery('english', %(text)s)::text, '&', '|')) AS t
), semantic AS (
    SELECT chunk_id, row_number() OVER (ORDER BY embedding <=> q.v) AS r
    FROM document_chunks, q ORDER BY embedding <=> q.v LIMIT 20
), keyword AS (
    SELECT chunk_id, row_number() OVER (ORDER BY ts_rank_cd(tsv, q.t) DESC) AS r
    FROM document_chunks, q WHERE tsv @@ q.t ORDER BY ts_rank_cd(tsv, q.t) DESC LIMIT 20
)
SELECT c.chunk_id, d.title, c.section, c.content,
       round((1 - (c.embedding <=> q.v))::numeric, 4) AS similarity,
       coalesce(1.0 / (60 + s.r), 0) + coalesce(1.0 / (60 + k.r), 0) AS rrf
FROM semantic s FULL JOIN keyword k USING (chunk_id)
JOIN document_chunks c USING (chunk_id)
JOIN knowledge_documents d USING (doc_id)
CROSS JOIN q
ORDER BY rrf DESC, similarity DESC
LIMIT %(k)s
"""


def search(conn, question, k=4):
    return conn.execute(SEARCH_SQL, {"vec": embed([question])[0], "text": question, "k": k}).fetchall()


def similar_claims(conn, text, k=3):
    v = embed([text])[0]
    return conn.execute(
        "SELECT summary, outcome, settled_amount, round((1 - (embedding <=> %s::vector))::numeric, 2) AS similarity"
        " FROM historical_claims ORDER BY embedding <=> %s::vector LIMIT %s", (v, v, k)).fetchall()


# ---------------------------------------------------------------- structured facts from the database
WHERE_WORDS = re.compile(r"\b(where|garage|workshop|branch|centre|center|desk|near|nearest|address|visit|cashless)\b", re.I)


def find_centres(conn, question, home_city=None, makes=()):
    cities = [r["city"] for r in conn.execute("SELECT DISTINCT city FROM claim_centres").fetchall()]
    low = question.lower()
    aliases = {"bangalore": "Bengaluru", "mysore": "Mysuru", "bombay": "Mumbai", "madras": "Chennai"}
    city = next((c for c in cities if c.lower() in low), None) \
        or next((v for a, v in aliases.items() if a in low), None) or home_city or "Bengaluru"
    all_makes = [r["manufacturer"] for r in conn.execute("SELECT DISTINCT manufacturer FROM centre_manufacturers").fetchall()]
    wanted = [m for m in all_makes if m.lower().split()[0] in low] or list(makes)
    rows = conn.execute(
        """SELECT cc.name, cc.centre_type, cc.city, cc.address, cc.pincode, cc.phone, cc.open_hours,
                  string_agg(cm.manufacturer, ', ' ORDER BY cm.manufacturer) AS makes
           FROM claim_centres cc LEFT JOIN centre_manufacturers cm USING (centre_id)
           WHERE cc.city = %s GROUP BY cc.centre_id
           ORDER BY coalesce(bool_or(cm.manufacturer = ANY(%s)), false) DESC, cc.centre_type, cc.name
           LIMIT 5""", (city, wanted)).fetchall()
    return city, rows


def user_facts(conn, user):
    """What the database knows about the asking customer. RLS already limits these rows to their own."""
    if not user or not user.get("customer_id"):
        return ""
    cid = user["customer_id"]
    policies = conn.execute(
        """SELECT p.policy_number, pr.name AS product, v.registration_no, v.manufacturer, v.model, p.status,
                  p.start_date, p.end_date, pr.deductible,
                  string_agg(pc.coverage_type || ' up to Rs ' || pc.coverage_limit, '; ') AS cover
           FROM policies p JOIN insurance_products pr USING (product_id) JOIN vehicles v USING (vehicle_id)
           LEFT JOIN policy_coverage pc USING (policy_id) WHERE p.customer_id = %s
           GROUP BY p.policy_id, pr.product_id, v.vehicle_id ORDER BY p.policy_id""", (cid,)).fetchall()
    claims = conn.execute(
        "SELECT claim_no, incident_date, claimed_amount, status, approved_amount, payment_status"
        " FROM v_claim_summary WHERE customer_id = %s ORDER BY claim_id", (cid,)).fetchall()
    lines = [f"Customer name: {user['name']}"]
    lines += [f"Policy {p['policy_number']} ({p['product']}) for {p['manufacturer']} {p['model']} {p['registration_no']}: "
              f"{p['status']}, {p['start_date']} to {p['end_date']}, deductible Rs {p['deductible']}; {p['cover']}"
              for p in policies]
    lines += [f"Claim {c['claim_no']}: incident {c['incident_date']}, claimed Rs {c['claimed_amount']}, status {c['status']}"
              + (f", approved Rs {c['approved_amount']} ({c['payment_status']})" if c["approved_amount"] is not None else "")
              for c in claims]
    return "\n".join(lines)


def gather(conn, question, user):
    chunks = search(conn, question)
    facts = user_facts(conn, user)
    city, centres = (None, [])
    if WHERE_WORDS.search(question):
        makes, home = (), None
        if user and user.get("customer_id"):
            cid = user["customer_id"]
            makes = [r["manufacturer"] for r in conn.execute("SELECT manufacturer FROM vehicles WHERE customer_id = %s", (cid,))]
            home = conn.execute("SELECT city FROM customers WHERE customer_id = %s", (cid,)).fetchone()["city"]
        city, centres = find_centres(conn, question, home, makes)
    return chunks, facts, city, centres


# Wording chosen by evaluation: quoting before concluding stops a small model from flipping yes/no.
SYSTEM_PROMPT = """You are the InsureClaim assistant for vehicle insurance. Answer ONLY from the numbered policy excerpts and database records given, and cite excerpts like [1]. If they do not contain the answer, say you do not have that information. Never promise that a claim will be approved: an authorised claims officer decides. Be concise: at most 150 words."""

VERDICT_RULE = """For a yes/no coverage question: first quote the one sentence from the excerpts that mentions the thing asked about, then on a new line write 'So: Yes, it is covered' or 'So: No, it is not covered'. A sentence saying something 'is covered' means yes. A sentence saying 'not covered' or 'no claim is payable' means no."""
COVERAGE_WORDS = re.compile(r"\b(cover(ed|s)?|paid|pay|get (any )?money|claim (on|for|if))\b", re.I)
OPEN_QUESTION = re.compile(r"^\W*(what|where|how|when|who|which|why|show|list|tell|explain)\b", re.I)


def needs_verdict(question):
    return bool(COVERAGE_WORDS.search(question) and not OPEN_QUESTION.search(question))


STATUS_WORDS = re.compile(r"\b(status|progress|update)\b.*\bclaims?\b|\bclaims?\b.*\b(status|progress)\b|\bwhere is my claim\b", re.I)
CENTRE_WORDS = re.compile(r"\b(where (can|do|should|to)|nearest|near me|garages?|workshops?|branch(es)?|claim (desk|centre|center)s?)\b", re.I)
PLAIN_STATUS = {"Submitted": "received and waiting for an officer", "Under Review": "being reviewed by an officer",
                "Approved": "approved", "Rejected": "rejected"}


def claim_status_answer(conn, user):
    """No language model needed: these are facts, so they are read and worded directly."""
    claims = conn.execute("SELECT claim_no, vehicle, incident_date, status, approved_amount, payment_status FROM v_claim_summary"
                          " WHERE customer_id = %s ORDER BY claim_id DESC", (user["customer_id"],)).fetchall()
    if not claims:
        return "You haven't filed any claims yet. Use \u201cFile a claim\u201d to start one."
    lines = []
    for c in claims:
        line = f"{c['claim_no']} ({c['vehicle']}, {c['incident_date']:%d %b}) is {PLAIN_STATUS[c['status']]}"
        if c["approved_amount"] is not None:
            line += f". \u20b9{c['approved_amount']:,.0f} " + ("has been paid" if c["payment_status"] == "Paid" else "is waiting to be paid")
        lines.append(line + ".")
    return "\n".join(lines)


def centres_answer(city, centres):
    if not centres:
        return f"I don't have a claim centre in {city}."
    lines = [f"You can claim at these places in {city}:", ""]
    lines += [f"\u2022 {c['name']} ({c['centre_type']}) \u2014 {c['address']}, {c['phone']}" for c in centres]
    return "\n".join(lines + ["", "At a cashless garage the insurer pays the garage directly."])


def friendly(text, chunks):
    """Turns the model's 'quote, then verdict' reply into a short human answer followed by the clause."""
    low = text.lower()
    found = re.findall(r"so:\s*\W*(yes|no)\b", low) or re.findall(r"^\W*(?:\[\d\]\W*)?(yes|no)\b", low)
    if not found:
        return text.strip()
    head = "Yes, that is covered." if found[-1] == "yes" else "No, that isn't covered."
    cited = re.search(r"\[(\d)\]", text)
    clause = chunks[int(cited[1]) - 1] if cited and 0 < int(cited[1]) <= len(chunks) else (chunks[0] if chunks else None)
    quote = re.split(r"\bso:", text, flags=re.I)[0]
    # drop the citation number, document heading and leading yes/no the model copied along with the sentence
    quote = re.sub(r"^[\s\"\u201c]*(\[\d\]\s*)*", "", quote.strip())
    for c in chunks:
        for heading in (f"{c['title']} - {c['section']}:", f"{c['section']}:"):
            if quote.lower().startswith(heading.lower()):
                quote = quote[len(heading):]
    quote = re.sub(r"^\s*(yes|no)[.,]\s*", "", quote, flags=re.I).strip(" \"\u201c\u201d\n")
    if len(quote) < 25 or re.match(r"(yes|no)\b", quote, re.I):
        return head + (f"\n\nSee the policy section \u201c{clause['section']}\u201d." if clause else "")
    return f"{head}\n\nThe policy says: \u201c{quote.rstrip(';')}\u201d"


def system_prompt(question):
    """The verdict rule is only for yes/no coverage questions; elsewhere a small model would tack a verdict on."""
    if needs_verdict(question):
        return SYSTEM_PROMPT + "\n" + VERDICT_RULE
    return SYSTEM_PROMPT


def build_prompt(question, chunks, facts, city, centres):
    parts = ["POLICY EXCERPTS:"] + [
        f"[{i}] {c['title']} - {c['section']}: "
        + ("(Everything in this excerpt is NOT covered.) " if "exclusion" in c["section"].lower() else "") + c["content"]
        for i, c in enumerate(chunks, 1)]
    if facts:
        parts += ["", "DATABASE RECORDS OF THIS CUSTOMER:", facts]
    if centres:
        parts += ["", f"CLAIM CENTRES IN {city} (from the database):"] + [
            f"- {c['name']} ({c['centre_type']}), {c['address']} {c['pincode']}, phone {c['phone']}, {c['open_hours']}"
            + (f", repairs {c['makes']}" if c["makes"] else "") for c in centres]
    return "\n".join(parts + ["", f"QUESTION: {question}"])


def llm_stream(prompt, system=SYSTEM_PROMPT):
    body = json.dumps({"model": LLM_MODEL, "stream": True, "keep_alive": "30m",
                       "options": {"temperature": 0, "seed": 7, "num_ctx": 4096},
                       "messages": [{"role": "system", "content": system},
                                    {"role": "user", "content": prompt}]}).encode()
    request = urllib.request.Request(f"{OLLAMA}/api/chat", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=180) as response:
        for line in response:
            data = json.loads(line)
            if data.get("error"):
                raise RuntimeError(data["error"])
            yield data.get("message", {}).get("content", "")


def fallback_answer(chunks, city, centres):
    """Used when the language model is not running: quote what retrieval found."""
    out = ["(Language model unavailable - showing the retrieved information directly.)", ""]
    out += [f"[{i}] {c['section']}: {c['content']}" for i, c in enumerate(chunks[:2], 1)]
    if centres:
        out += ["", f"Claim centres in {city}:"] + [f"- {c['name']}, {c['address']}, {c['phone']}" for c in centres]
    return "\n".join(out)


def answer(question, user):
    """Generator of JSON-able events: sources first, then answer tokens, then a summary. Logs the search."""
    started = time.time()
    context = dict(role=user["role"], user_id=user["user_id"], customer_id=user.get("customer_id"))
    with db.tx(**context) as conn:
        chunks, facts, city, centres = gather(conn, question, user)
    yield {"type": "sources", "city": city, "centres": centres,
           "sources": [{"n": i, "title": c["title"], "section": c["section"], "content": c["content"],
                        "similarity": float(c["similarity"])} for i, c in enumerate(chunks, 1)]}
    text, engine = "", LLM_MODEL
    if user.get("customer_id") and STATUS_WORDS.search(question):
        with db.tx(**context) as conn:
            text, engine = claim_status_answer(conn, user), "from your records"
        yield {"type": "replace", "text": text}
    elif centres and CENTRE_WORDS.search(question):
        text, engine = centres_answer(city, centres), "from the claim centre list"
        yield {"type": "replace", "text": text}
    else:
        verdict = needs_verdict(question)        # a yes/no reply is reworded before it is shown
        try:
            for token in llm_stream(build_prompt(question, chunks, facts, city, centres), system_prompt(question)):
                text += token
                if not verdict:
                    yield {"type": "token", "text": token}
            if verdict:
                text = friendly(text, chunks)
                yield {"type": "replace", "text": text}
        except Exception:
            engine = "retrieval-only"
            text = fallback_answer(chunks, city, centres)
            yield {"type": "replace", "text": text}
    latency = int((time.time() - started) * 1000)
    with db.tx(**context) as conn:
        sid = conn.execute(
            "INSERT INTO rag_search_logs (user_id, question, answer, engine, latency_ms) VALUES (%s,%s,%s,%s,%s)"
            " RETURNING search_id", (user["user_id"], question, text, engine, latency)).fetchone()["search_id"]
        for rank, c in enumerate(chunks, 1):
            conn.execute("INSERT INTO rag_search_hits VALUES (%s,%s,%s,%s)", (sid, rank, c["chunk_id"], c["similarity"]))
    yield {"type": "done", "engine": engine, "latency_ms": latency}
