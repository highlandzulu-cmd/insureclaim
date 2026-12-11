-- Functions, triggers and views

---------------------------------------------------------------- policy validation on claim submission
CREATE FUNCTION trg_validate_claim() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE p policies%ROWTYPE;
BEGIN
    SELECT * INTO p FROM policies WHERE policy_id = NEW.policy_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Policy not found for this customer' USING ERRCODE = 'check_violation';
    END IF;
    IF p.status <> 'Active' THEN
        RAISE EXCEPTION 'Policy % is % and cannot be claimed against', p.policy_number, lower(p.status)
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.incident_date NOT BETWEEN p.start_date AND p.end_date THEN
        RAISE EXCEPTION 'Incident date % is outside the coverage period of % (% to %)',
            NEW.incident_date, p.policy_number, p.start_date, p.end_date USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.incident_date > CURRENT_DATE THEN
        RAISE EXCEPTION 'Incident date cannot be in the future' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status <> 'Submitted' THEN
        RAISE EXCEPTION 'A new claim must start as Submitted' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER claims_validate BEFORE INSERT ON claims
    FOR EACH ROW EXECUTE FUNCTION trg_validate_claim();

---------------------------------------------------------------- status state machine
CREATE FUNCTION trg_claim_status() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (OLD.status, NEW.status) NOT IN (('Submitted', 'Under Review'),
                                        ('Under Review', 'Approved'),
                                        ('Under Review', 'Rejected')) THEN
        RAISE EXCEPTION 'Illegal status change: % -> %', OLD.status, NEW.status USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER claims_status BEFORE UPDATE OF status ON claims
    FOR EACH ROW WHEN (OLD.status IS DISTINCT FROM NEW.status) EXECUTE FUNCTION trg_claim_status();

---------------------------------------------------------------- settlement guard
CREATE FUNCTION trg_settlement_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE c claims%ROWTYPE;
BEGIN
    SELECT * INTO c FROM claims WHERE claim_id = NEW.claim_id;
    IF c.status IS DISTINCT FROM 'Approved' THEN
        RAISE EXCEPTION 'Only an approved claim can be settled' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.approved_amount > c.claimed_amount THEN
        RAISE EXCEPTION 'Approved amount % exceeds claimed amount %', NEW.approved_amount, c.claimed_amount
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER settlements_guard BEFORE INSERT OR UPDATE ON settlements
    FOR EACH ROW EXECUTE FUNCTION trg_settlement_guard();

---------------------------------------------------------------- tamper-evident, append-only audit log
CREATE FUNCTION audit_hash(prev TEXT, uid INT, op TEXT, tbl TEXT, rec INT, o JSONB, n JSONB, at TIMESTAMPTZ)
RETURNS TEXT LANGUAGE sql STABLE AS $$
    SELECT encode(sha256(convert_to(concat_ws('|', prev, uid, op, tbl, rec, o::text, n::text,
                  extract(epoch FROM at)::text), 'UTF8')), 'hex')
$$;

-- SECURITY DEFINER: the application role cannot write audit_logs itself, only this trigger can
CREATE FUNCTION trg_audit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    o JSONB; n JSONB; rec INT; uid INT; prev TEXT; at TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF TG_OP <> 'INSERT' THEN o := to_jsonb(OLD); END IF;
    IF TG_OP <> 'DELETE' THEN n := to_jsonb(NEW); END IF;
    rec := (COALESCE(n, o) ->> TG_ARGV[0])::INT;
    uid := NULLIF(current_setting('app.user_id', true), '')::INT;
    PERFORM pg_advisory_xact_lock(4242);                    -- serialise the hash chain
    SELECT row_hash INTO prev FROM audit_logs ORDER BY log_id DESC LIMIT 1;
    prev := COALESCE(prev, 'GENESIS');
    INSERT INTO audit_logs (user_id, operation, table_name, record_id, old_value, new_value, logged_at, prev_hash, row_hash)
    VALUES (uid, TG_OP, TG_TABLE_NAME, rec, o, n, at, prev,
            audit_hash(prev, uid, TG_OP, TG_TABLE_NAME, rec, o, n, at));
    RETURN NULL;
END $$;

CREATE TRIGGER audit_claims      AFTER INSERT OR UPDATE OR DELETE ON claims          FOR EACH ROW EXECUTE FUNCTION trg_audit('claim_id');
CREATE TRIGGER audit_evidence    AFTER INSERT OR UPDATE OR DELETE ON evidence        FOR EACH ROW EXECUTE FUNCTION trg_audit('evidence_id');
CREATE TRIGGER audit_decisions   AFTER INSERT OR UPDATE OR DELETE ON claim_decisions FOR EACH ROW EXECUTE FUNCTION trg_audit('decision_id');
CREATE TRIGGER audit_settlements AFTER INSERT OR UPDATE OR DELETE ON settlements     FOR EACH ROW EXECUTE FUNCTION trg_audit('settlement_id');
CREATE TRIGGER audit_policies    AFTER INSERT OR UPDATE OR DELETE ON policies        FOR EACH ROW EXECUTE FUNCTION trg_audit('policy_id');

CREATE FUNCTION trg_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_logs is append-only' USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER audit_no_change BEFORE UPDATE OR DELETE ON audit_logs
    FOR EACH ROW EXECUTE FUNCTION trg_append_only();

-- returns the first broken link, or no rows when the chain is intact
CREATE FUNCTION verify_audit_chain() RETURNS TABLE (broken_log_id BIGINT) LANGUAGE sql STABLE AS $$
    SELECT log_id FROM (
        SELECT a.*, LAG(row_hash, 1, 'GENESIS') OVER (ORDER BY log_id) AS expected_prev FROM audit_logs a
    ) x
    WHERE prev_hash <> expected_prev
       OR row_hash <> audit_hash(prev_hash, user_id, operation, table_name, record_id, old_value, new_value, logged_at)
    ORDER BY log_id LIMIT 1
$$;

---------------------------------------------------------------- settlement estimate
-- min(claimed, own-damage / theft limit) - depreciation (unless zero-dep) - compulsory deductible
CREATE FUNCTION estimate_payable(p_claim INT) RETURNS NUMERIC LANGUAGE sql STABLE AS $$
    SELECT GREATEST(0, ROUND(
             LEAST(c.claimed_amount, COALESCE(pc.coverage_limit, 0))
             * CASE WHEN pr.zero_dep OR c.claim_type = 'Theft' THEN 1.0 ELSE 0.90 END
             - pr.deductible, 2))
    FROM claims c
    JOIN policies p            ON p.policy_id = c.policy_id
    JOIN insurance_products pr ON pr.product_id = p.product_id
    LEFT JOIN policy_coverage pc ON pc.policy_id = p.policy_id
         AND pc.coverage_type = CASE c.claim_type WHEN 'Theft' THEN 'Theft' WHEN 'Fire' THEN 'Fire'
                                    WHEN 'Third Party' THEN 'Third Party' ELSE 'Own Damage' END
    WHERE c.claim_id = p_claim
$$;

---------------------------------------------------------------- officer decision: one atomic procedure
CREATE FUNCTION decide_claim(p_claim INT, p_employee INT, p_decision TEXT, p_reason TEXT, p_amount NUMERIC DEFAULT NULL)
RETURNS VOID LANGUAGE plpgsql AS $$
DECLARE cur TEXT;
BEGIN
    SELECT status INTO cur FROM claims WHERE claim_id = p_claim FOR UPDATE;   -- row lock: no double decision
    IF NOT FOUND THEN RAISE EXCEPTION 'Claim not found'; END IF;
    IF cur IN ('Approved', 'Rejected') THEN
        RAISE EXCEPTION 'Claim is already %', lower(cur) USING ERRCODE = 'check_violation';
    END IF;
    IF cur = 'Submitted' THEN UPDATE claims SET status = 'Under Review' WHERE claim_id = p_claim; END IF;

    INSERT INTO claim_decisions (claim_id, employee_id, decision, reason)
    VALUES (p_claim, p_employee, p_decision, p_reason);

    IF p_decision = 'Approved' THEN
        IF p_amount IS NULL THEN RAISE EXCEPTION 'An approved amount is required' USING ERRCODE = 'check_violation'; END IF;
        IF p_amount > estimate_payable(p_claim) THEN
            RAISE EXCEPTION 'Approved amount exceeds the payable limit of %', estimate_payable(p_claim)
                USING ERRCODE = 'check_violation';
        END IF;
        UPDATE claims SET status = 'Approved' WHERE claim_id = p_claim;
        INSERT INTO settlements (claim_id, approved_amount) VALUES (p_claim, p_amount);
    ELSIF p_decision = 'Rejected' THEN
        UPDATE claims SET status = 'Rejected' WHERE claim_id = p_claim;
    END IF;
END $$;

---------------------------------------------------------------- views (security_invoker keeps row security in force)
CREATE VIEW v_claim_summary WITH (security_invoker = true) AS
SELECT c.claim_id, 'CLM-' || lpad(c.claim_id::text, 3, '0') AS claim_no,
       c.customer_id, cu.name AS customer, v.registration_no, v.manufacturer || ' ' || v.model AS vehicle,
       c.policy_id, p.policy_number, pr.name AS product, c.claim_type, c.incident_date, c.incident_location,
       c.description, c.claimed_amount, c.status, c.filed_at, c.centre_id, cc.name AS centre,
       (SELECT consistency_score FROM verifications x WHERE x.claim_id = c.claim_id
         ORDER BY verification_id DESC LIMIT 1) AS score,
       (SELECT count(*) FROM evidence e WHERE e.claim_id = c.claim_id) AS evidence_count,
       s.approved_amount, s.payment_status, s.payment_date
FROM claims c
JOIN customers cu          ON cu.customer_id = c.customer_id
JOIN vehicles v            ON v.vehicle_id   = c.vehicle_id
JOIN policies p            ON p.policy_id    = c.policy_id
JOIN insurance_products pr ON pr.product_id  = p.product_id
LEFT JOIN claim_centres cc ON cc.centre_id   = c.centre_id
LEFT JOIN settlements s    ON s.claim_id     = c.claim_id;

CREATE VIEW v_dashboard WITH (security_invoker = true) AS
SELECT count(*) FILTER (WHERE status = 'Submitted')    AS submitted,
       count(*) FILTER (WHERE status = 'Under Review') AS under_review,
       count(*) FILTER (WHERE status = 'Approved')     AS approved,
       count(*) FILTER (WHERE status = 'Rejected')     AS rejected,
       COALESCE(sum(claimed_amount) FILTER (WHERE status IN ('Submitted', 'Under Review')), 0) AS open_value,
       (SELECT COALESCE(sum(approved_amount), 0) FROM settlements WHERE payment_status = 'Pending') AS pending_settlement,
       (SELECT round(avg(extract(epoch FROM d.decision_date - c2.filed_at) / 86400)::numeric, 1)
          FROM claim_decisions d JOIN claims c2 USING (claim_id) WHERE d.decision <> 'Clarification Required') AS avg_days
FROM claims;

-- the report's VERIFICATIONS(mismatches, missing_information) columns, derived instead of stored
CREATE VIEW v_verifications WITH (security_invoker = true) AS
SELECT v.verification_id, v.claim_id, v.consistency_score, v.verified_at,
       string_agg(k.detail, '; ') FILTER (WHERE k.result = 'Mismatch') AS mismatches,
       string_agg(k.detail, '; ') FILTER (WHERE k.result = 'Missing')  AS missing_information
FROM verifications v LEFT JOIN verification_checks k USING (verification_id)
GROUP BY v.verification_id;
