-- Report section 5.2 as runnable tables: 0NF -> 1NF -> 2NF -> 3NF/BCNF  (schema "norm")
CREATE SCHEMA norm;

-- 0NF: lists packed into single cells
CREATE TABLE norm.claim_0nf (claim_id TEXT, customer TEXT, vehicle TEXT, policy TEXT, description TEXT, evidence_list TEXT, ai_findings_list TEXT);
INSERT INTO norm.claim_0nf VALUES
 ('CLM-001', 'Rahul Sharma', 'KA03AB1234 (Maruti Swift)', 'POL-101', 'Front accident damage', 'Front.jpg; Police.pdf; Repair.pdf', 'Bumper; Headlight');

-- 1NF: atomic cells, composite key, but values repeat
CREATE TABLE norm.claim_evidence_1nf (
    claim_id TEXT, evidence_id TEXT, customer_name TEXT, registration_no TEXT, claimed_amount NUMERIC,
    evidence_type TEXT, file_name TEXT, PRIMARY KEY (claim_id, evidence_id));
INSERT INTO norm.claim_evidence_1nf VALUES
 ('CLM-001', 'EVD-001', 'Rahul Sharma', 'KA03AB1234', 40000, 'Image', 'Front.jpg'),
 ('CLM-001', 'EVD-002', 'Rahul Sharma', 'KA03AB1234', 40000, 'Police Report', 'Police.pdf'),
 ('CLM-001', 'EVD-003', 'Rahul Sharma', 'KA03AB1234', 40000, 'Repair Estimate', 'Repair.pdf');

-- 2NF: partial dependencies removed
CREATE TABLE norm.claim_2nf (claim_id TEXT PRIMARY KEY, customer_id TEXT, customer_name TEXT, vehicle_id TEXT, registration_no TEXT, policy_id TEXT, claimed_amount NUMERIC);
INSERT INTO norm.claim_2nf VALUES ('CLM-001', 'CUS-001', 'Rahul Sharma', 'VEH-001', 'KA03AB1234', 'POL-101', 40000);
CREATE TABLE norm.evidence_2nf (evidence_id TEXT PRIMARY KEY, claim_id TEXT REFERENCES norm.claim_2nf, evidence_type TEXT, file_name TEXT);
INSERT INTO norm.evidence_2nf SELECT evidence_id, claim_id, evidence_type, file_name FROM norm.claim_evidence_1nf;

-- 3NF / BCNF: transitive dependencies (claim -> customer_id -> customer_name) removed
CREATE TABLE norm.customer_3nf (customer_id TEXT PRIMARY KEY, name TEXT);
INSERT INTO norm.customer_3nf SELECT DISTINCT customer_id, customer_name FROM norm.claim_2nf;
CREATE TABLE norm.vehicle_3nf (vehicle_id TEXT PRIMARY KEY, registration_no TEXT UNIQUE);
INSERT INTO norm.vehicle_3nf SELECT DISTINCT vehicle_id, registration_no FROM norm.claim_2nf;
CREATE TABLE norm.claim_3nf (claim_id TEXT PRIMARY KEY, customer_id TEXT REFERENCES norm.customer_3nf, vehicle_id TEXT REFERENCES norm.vehicle_3nf, policy_id TEXT, claimed_amount NUMERIC);
INSERT INTO norm.claim_3nf SELECT claim_id, customer_id, vehicle_id, policy_id, claimed_amount FROM norm.claim_2nf;

GRANT USAGE ON SCHEMA norm TO ic_app, ic_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA norm TO ic_app, ic_readonly;
