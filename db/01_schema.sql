-- InsureClaim : relational schema (PostgreSQL 16 + pgvector)
-- Core entities follow Fig. 1 / Table 2 of the project report.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS btree_gist;   -- needed by the no-overlap constraint on policies

---------------------------------------------------------------- people & access
CREATE TABLE roles (
    role_name   VARCHAR(20)  PRIMARY KEY,
    description VARCHAR(200) NOT NULL
);

CREATE TABLE role_permissions (
    role_name  VARCHAR(20) NOT NULL REFERENCES roles ON DELETE CASCADE,
    permission VARCHAR(40) NOT NULL,
    PRIMARY KEY (role_name, permission)
);

CREATE TABLE customers (
    customer_id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        VARCHAR(100) NOT NULL CHECK (char_length(btrim(name)) >= 2),
    email       VARCHAR(120) NOT NULL UNIQUE CHECK (email ~* '^[^@\s]+@[^@\s]+\.[a-z]{2,}$'),
    phone       CHAR(10)     NOT NULL CHECK (phone ~ '^[0-9]{10}$'),
    city        VARCHAR(60)  NOT NULL DEFAULT 'Bengaluru'
);

CREATE TABLE employees (
    employee_id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        VARCHAR(100) NOT NULL,
    email       VARCHAR(120) NOT NULL UNIQUE,
    role        VARCHAR(20)  NOT NULL REFERENCES roles CHECK (role IN ('officer', 'admin'))
);

-- Login accounts. E-mail and role are NOT repeated here: they are reached through the owner.
CREATE TABLE users (
    user_id       INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    password_hash TEXT    NOT NULL,
    customer_id   INT     UNIQUE REFERENCES customers ON DELETE CASCADE,
    employee_id   INT     UNIQUE REFERENCES employees ON DELETE CASCADE,
    CHECK (num_nonnulls(customer_id, employee_id) = 1)
);

---------------------------------------------------------------- products, vehicles, policies
CREATE TABLE insurance_products (
    product_id  INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        VARCHAR(80)   NOT NULL UNIQUE,
    description TEXT          NOT NULL,
    deductible  NUMERIC(10,2) NOT NULL CHECK (deductible >= 0),
    zero_dep    BOOLEAN       NOT NULL DEFAULT FALSE
);

CREATE TABLE vehicles (
    vehicle_id      INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id     INT         NOT NULL REFERENCES customers ON DELETE CASCADE,
    registration_no VARCHAR(12) NOT NULL UNIQUE CHECK (registration_no ~ '^[A-Z]{2}[0-9]{2}[A-Z]{1,3}[0-9]{4}$'),
    manufacturer    VARCHAR(50) NOT NULL,
    model           VARCHAR(50) NOT NULL,
    year            INT         NOT NULL CHECK (year BETWEEN 1990 AND 2100),
    UNIQUE (vehicle_id, customer_id)
);

CREATE TABLE policies (
    policy_id     INT GENERATED ALWAYS AS IDENTITY (START WITH 101) PRIMARY KEY,
    customer_id   INT         NOT NULL REFERENCES customers ON DELETE RESTRICT,
    vehicle_id    INT         NOT NULL,
    product_id    INT         NOT NULL REFERENCES insurance_products,
    policy_number VARCHAR(20) NOT NULL UNIQUE,
    start_date    DATE        NOT NULL,
    end_date      DATE        NOT NULL,
    status        VARCHAR(10) NOT NULL DEFAULT 'Active' CHECK (status IN ('Active', 'Expired', 'Cancelled')),
    CHECK (end_date > start_date),
    -- the insured vehicle must belong to the policyholder
    FOREIGN KEY (vehicle_id, customer_id) REFERENCES vehicles (vehicle_id, customer_id),
    UNIQUE (policy_id, customer_id, vehicle_id),
    -- one vehicle can never have two overlapping ACTIVE policies
    CONSTRAINT no_overlapping_active_policy
        EXCLUDE USING gist (vehicle_id WITH =, daterange(start_date, end_date, '[]') WITH &&)
        WHERE (status = 'Active')
);

CREATE TABLE policy_coverage (
    coverage_id    INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    policy_id      INT           NOT NULL REFERENCES policies ON DELETE CASCADE,
    coverage_type  VARCHAR(40)   NOT NULL CHECK (coverage_type IN ('Own Damage', 'Third Party', 'Theft', 'Fire', 'Personal Accident')),
    coverage_limit NUMERIC(12,2) NOT NULL CHECK (coverage_limit > 0),
    UNIQUE (policy_id, coverage_type)
);

---------------------------------------------------------------- where a claim can be made
CREATE TABLE claim_centres (
    centre_id   INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        VARCHAR(100) NOT NULL,
    centre_type VARCHAR(20)  NOT NULL CHECK (centre_type IN ('Branch Office', 'Cashless Garage', 'Claim Desk')),
    city        VARCHAR(60)  NOT NULL,
    address     VARCHAR(200) NOT NULL,
    pincode     CHAR(6)      NOT NULL CHECK (pincode ~ '^[0-9]{6}$'),
    phone       VARCHAR(20)  NOT NULL,
    open_hours  VARCHAR(60)  NOT NULL,
    UNIQUE (name, city)
);

-- M:N  garages <-> vehicle makes they repair
CREATE TABLE centre_manufacturers (
    centre_id    INT         NOT NULL REFERENCES claim_centres ON DELETE CASCADE,
    manufacturer VARCHAR(50) NOT NULL,
    PRIMARY KEY (centre_id, manufacturer)
);

---------------------------------------------------------------- claim lifecycle
CREATE TABLE claims (
    claim_id          INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id       INT           NOT NULL REFERENCES customers ON DELETE RESTRICT,
    vehicle_id        INT           NOT NULL REFERENCES vehicles  ON DELETE RESTRICT,
    policy_id         INT           NOT NULL REFERENCES policies  ON DELETE RESTRICT,
    centre_id         INT           REFERENCES claim_centres ON DELETE SET NULL,
    claim_type        VARCHAR(20)   NOT NULL DEFAULT 'Collision' CHECK (claim_type IN ('Collision', 'Theft', 'Fire', 'Third Party', 'Natural Calamity')),
    incident_date     DATE          NOT NULL,
    incident_location VARCHAR(150)  NOT NULL DEFAULT 'Not stated',
    description       VARCHAR(2000) NOT NULL CHECK (char_length(btrim(description)) >= 20),
    claimed_amount    NUMERIC(12,2) NOT NULL CHECK (claimed_amount > 0),
    status            VARCHAR(15)   NOT NULL DEFAULT 'Submitted' CHECK (status IN ('Submitted', 'Under Review', 'Approved', 'Rejected')),
    filed_at          TIMESTAMPTZ   NOT NULL DEFAULT now(),
    -- the claim's customer and vehicle must be exactly those of the policy
    FOREIGN KEY (policy_id, customer_id, vehicle_id) REFERENCES policies (policy_id, customer_id, vehicle_id)
);

CREATE TABLE evidence (
    evidence_id   INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    claim_id      INT          NOT NULL REFERENCES claims ON DELETE CASCADE,
    evidence_type VARCHAR(20)  NOT NULL CHECK (evidence_type IN ('Image', 'Video', 'Police Report', 'Repair Estimate')),
    file_name     VARCHAR(200) NOT NULL CHECK (lower(file_name) ~ '\.(pdf|jpg|jpeg|png)$'),
    stored_name   VARCHAR(100) NOT NULL UNIQUE,
    file_size     INT          NOT NULL CHECK (file_size > 0 AND file_size <= 5242880),
    sha256        CHAR(64)     NOT NULL,
    upload_date   TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- one row per field read from a document by OCR (keeps 1NF)
CREATE TABLE extracted_document_data (
    evidence_id INT          NOT NULL REFERENCES evidence ON DELETE CASCADE,
    field_name  VARCHAR(40)  NOT NULL,
    field_value VARCHAR(500) NOT NULL,
    PRIMARY KEY (evidence_id, field_name, field_value)
);

CREATE TABLE ai_assessments (
    assessment_id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    claim_id      INT          NOT NULL REFERENCES claims ON DELETE CASCADE,
    damaged_part  VARCHAR(50)  NOT NULL,
    severity      VARCHAR(10)  NOT NULL CHECK (severity IN ('Minor', 'Moderate', 'Severe')),
    confidence    NUMERIC(3,2) NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    source        VARCHAR(40)  NOT NULL,
    UNIQUE (claim_id, damaged_part)
);

CREATE TABLE verifications (
    verification_id   INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    claim_id          INT          NOT NULL REFERENCES claims ON DELETE CASCADE,
    consistency_score NUMERIC(5,2) NOT NULL CHECK (consistency_score BETWEEN 0 AND 100),
    verified_at       TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- the individual matches / mismatches / missing items behind a score
CREATE TABLE verification_checks (
    verification_id INT          NOT NULL REFERENCES verifications ON DELETE CASCADE,
    check_name      VARCHAR(60)  NOT NULL,
    result          VARCHAR(10)  NOT NULL CHECK (result IN ('Match', 'Mismatch', 'Missing')),
    detail          VARCHAR(400) NOT NULL,
    weight          INT          NOT NULL CHECK (weight > 0),
    PRIMARY KEY (verification_id, check_name)
);

CREATE TABLE claim_decisions (
    decision_id   INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    claim_id      INT          NOT NULL REFERENCES claims ON DELETE RESTRICT,
    employee_id   INT          NOT NULL REFERENCES employees ON DELETE RESTRICT,
    decision      VARCHAR(25)  NOT NULL CHECK (decision IN ('Clarification Required', 'Approved', 'Rejected')),
    reason        VARCHAR(500) NOT NULL CHECK (char_length(btrim(reason)) >= 5),
    decision_date TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE TABLE settlements (
    settlement_id   INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    claim_id        INT           NOT NULL UNIQUE REFERENCES claims ON DELETE RESTRICT,
    approved_amount NUMERIC(12,2) NOT NULL CHECK (approved_amount >= 0),
    payment_status  VARCHAR(10)   NOT NULL DEFAULT 'Pending' CHECK (payment_status IN ('Pending', 'Paid')),
    payment_date    DATE,
    CHECK ((payment_status = 'Paid') = (payment_date IS NOT NULL))
);

CREATE TABLE audit_logs (
    log_id    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id   INT         REFERENCES users ON DELETE RESTRICT,
    operation VARCHAR(10) NOT NULL,
    table_name VARCHAR(40) NOT NULL,
    record_id INT         NOT NULL,
    old_value JSONB,
    new_value JSONB,
    logged_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    prev_hash TEXT        NOT NULL,
    row_hash  TEXT        NOT NULL
);

---------------------------------------------------------------- RAG knowledge base
CREATE TABLE knowledge_documents (
    doc_id     INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    title      VARCHAR(150) NOT NULL UNIQUE,
    doc_type   VARCHAR(20)  NOT NULL CHECK (doc_type IN ('Policy Wording', 'Claim Guideline', 'FAQ', 'Uploaded')),
    added_at   TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE TABLE document_chunks (
    chunk_id  INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    doc_id    INT          NOT NULL REFERENCES knowledge_documents ON DELETE CASCADE,
    chunk_no  INT          NOT NULL,
    section   VARCHAR(150) NOT NULL,
    content   TEXT         NOT NULL,
    embedding vector(384)  NOT NULL,
    tsv       tsvector GENERATED ALWAYS AS (to_tsvector('english', section || ' ' || content)) STORED,
    UNIQUE (doc_id, chunk_no)
);

-- anonymised past cases: deliberately no customer or claim reference
CREATE TABLE historical_claims (
    history_id     INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    summary        TEXT          NOT NULL,
    outcome        VARCHAR(10)   NOT NULL CHECK (outcome IN ('Approved', 'Rejected')),
    settled_amount NUMERIC(12,2) NOT NULL CHECK (settled_amount >= 0),
    embedding      vector(384)   NOT NULL
);

CREATE TABLE rag_search_logs (
    search_id  INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id    INT         REFERENCES users ON DELETE SET NULL,
    question   TEXT        NOT NULL,
    answer     TEXT        NOT NULL,
    engine     VARCHAR(40) NOT NULL,
    latency_ms INT         NOT NULL CHECK (latency_ms >= 0),
    asked_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE rag_search_hits (
    search_id INT          NOT NULL REFERENCES rag_search_logs ON DELETE CASCADE,
    rank      INT          NOT NULL,
    chunk_id  INT          NOT NULL REFERENCES document_chunks ON DELETE CASCADE,
    similarity NUMERIC(5,4) NOT NULL,
    PRIMARY KEY (search_id, rank)
);

---------------------------------------------------------------- indexes
CREATE INDEX ix_vehicles_customer  ON vehicles (customer_id);
CREATE INDEX ix_policies_customer  ON policies (customer_id);
CREATE INDEX ix_claims_customer    ON claims (customer_id);
CREATE INDEX ix_claims_policy      ON claims (policy_id);
CREATE INDEX ix_claims_status      ON claims (status, filed_at);
CREATE INDEX ix_claims_open        ON claims (filed_at) WHERE status IN ('Submitted', 'Under Review'); -- partial index
CREATE INDEX ix_evidence_claim     ON evidence (claim_id);
CREATE INDEX ix_evidence_hash      ON evidence (sha256);
CREATE INDEX ix_decisions_claim    ON claim_decisions (claim_id);
CREATE INDEX ix_centres_city       ON claim_centres (city);
CREATE INDEX ix_chunks_embedding   ON document_chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX ix_chunks_tsv         ON document_chunks USING gin (tsv);
