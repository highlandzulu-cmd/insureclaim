-- Database-level access control: GRANT / REVOKE + Row Level Security.
-- Roles ic_app (the web application) and ic_readonly (SQL console) are created by manage.py.

GRANT USAGE ON SCHEMA public TO ic_app, ic_readonly;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO ic_app;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO ic_app;
REVOKE INSERT, UPDATE, DELETE ON audit_logs FROM ic_app;      -- only the audit trigger writes it

GRANT SELECT ON ALL TABLES IN SCHEMA public TO ic_readonly;
REVOKE SELECT ON users FROM ic_readonly;                      -- never expose password hashes
GRANT SELECT (user_id, customer_id, employee_id) ON users TO ic_readonly;

-- The application states who it is acting for with set_config('app.role' / 'app.customer_id') per transaction
CREATE FUNCTION is_staff() RETURNS BOOLEAN LANGUAGE sql STABLE AS $$
    SELECT COALESCE(current_setting('app.role', true), '') IN ('officer', 'admin', 'system') OR current_user = 'ic_readonly'
$$;
CREATE FUNCTION me() RETURNS INT LANGUAGE sql STABLE AS $$
    SELECT NULLIF(current_setting('app.customer_id', true), '')::INT
$$;

DO $$
DECLARE t TEXT;
BEGIN
    -- tables that carry customer_id
    FOREACH t IN ARRAY ARRAY['vehicles', 'policies', 'claims'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('CREATE POLICY read_own ON %I FOR SELECT USING (is_staff() OR customer_id = me())', t);
        EXECUTE format('CREATE POLICY staff_write ON %I FOR ALL USING (is_staff()) WITH CHECK (is_staff())', t);
    END LOOP;
    -- child tables of claims: visible only if the parent claim is visible
    FOREACH t IN ARRAY ARRAY['evidence', 'ai_assessments', 'verifications', 'claim_decisions', 'settlements'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('CREATE POLICY read_own ON %I FOR SELECT USING (EXISTS (SELECT 1 FROM claims c WHERE c.claim_id = %I.claim_id))', t, t);
        EXECUTE format('CREATE POLICY staff_write ON %I FOR ALL USING (is_staff()) WITH CHECK (is_staff())', t);
    END LOOP;
END $$;

-- customers may create (never update) their own claims and attach evidence to them
CREATE POLICY customer_files ON claims FOR INSERT WITH CHECK (customer_id = me());
CREATE POLICY customer_uploads ON evidence FOR INSERT
    WITH CHECK (EXISTS (SELECT 1 FROM claims c WHERE c.claim_id = evidence.claim_id AND c.customer_id = me()));
