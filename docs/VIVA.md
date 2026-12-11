# Demonstration and viva notes

## 6-minute demo (run `manage.py reset` first, then start the app)
1. **The main moment (customer, Rahul).** File a claim. Add the three files from `data/sample_evidence/`. The policy,
   date, amount and place fill themselves from the documents. Type: "A van hit my car from behind and damaged the rear
   bumper and tail light." Submit. It is registered and checked automatically.
2. **Ask.** "Is drunk driving covered?", "Where can I claim near me?", "What is the status of my claims?"
3. **Officer.** Claims -> CLM-001: "Mostly consistent. Check one thing" (a fender billed but not described).
   Approve the suggested Rs 35,000 and mark it paid.
4. **Database Lab.** Two "try to break the database" buttons, Atomic rollback, Row Level Security, Normalization.
5. **If time allows.** File against the expired policy (rolled back); Admin menu -> Audit log (hash chain).

## Likely questions
**If the form is filled from the documents, what is left to check?** The customer confirms the values and describes
the damage in their own words; that description is never generated. Checks still catch a changed amount or date,
another vehicle's documents, parts billed but not described, and reused files.

**Why PostgreSQL and not a separate vector database?** pgvector keeps embeddings beside relational data: one
transaction, one backup, and SQL joins between clauses and documents.

**What is RAG here?** Documents are cut into chunks, embedded (all-MiniLM-L6-v2, 384 dimensions) and indexed with
HNSW. A question is embedded and matched by cosine distance and full-text rank, merged by Reciprocal Rank Fusion.
The top 4 chunks plus the customer's own rows are given to llama3.2:3b. Claim status and "where can I
claim" are answered straight from SQL, with no model: facts should not be generated.

**Can the AI be wrong?** Yes. It is a small local model, so the sources are always shown beside the answer and it
never decides claims. Check `tests/eval_assistant.py` for what was measured (14 questions, not a general guarantee).

**How is the score calculated?** Weighted checks (documents present, plate number, incident date, estimate total,
cover limit, reused files, parts described vs billed). Score = matched weight / total weight. Rules, not AI,
so every point can be explained.

**Where are ACID properties?** Atomicity: claim + evidence + audit rows in one transaction. Consistency:
constraints and triggers. Isolation: `SELECT ... FOR UPDATE` in `decide_claim`, advisory lock for the audit chain.
Durability: PostgreSQL write-ahead log.

**Is CLAIMS really in BCNF?** Not strictly. A policy fixes the customer and vehicle, so
policy_id -> customer_id, vehicle_id inside CLAIMS (and vehicle_id -> customer_id inside POLICIES). We keep these
columns as controlled redundancy, matching the ER diagram and making row security simple, and composite foreign
keys make an inconsistent row impossible. The strict BCNF form would drop `claims.customer_id`,
`claims.vehicle_id` and `policies.customer_id` and join to get them.

## Report
`InsureClaim_DBMS_Report.pdf` is the full report; `InsureClaim_DBMS_Report.docx` is the editable copy.
