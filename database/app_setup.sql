-- PharmaTrail application layer: indexes, public views, roles, curator functions, demo accounts.
-- Run after schema.sql and database/load.psql. Safe to re-run.

\set ON_ERROR_STOP on
BEGIN;

CREATE EXTENSION IF NOT EXISTS pgcrypto;   -- bcrypt password hashes: crypt(pw, gen_salt('bf'))
CREATE EXTENSION IF NOT EXISTS pg_trgm;    -- fast partial-name search

-- ---------------------------------------------------------------- indexes
-- Each one serves a query in database/queries.sql (see the comment on that query).
CREATE INDEX IF NOT EXISTS provider_name_trgm      ON provider USING gin (full_name gin_trgm_ops);       -- V1
CREATE INDEX IF NOT EXISTS ppdy_peer               ON partd_provider_drug_year (drug_id, program_year);   -- V5
CREATE INDEX IF NOT EXISTS ppy_peer_group          ON partd_provider_year (program_year, specialty_2024, state_2024); -- V5
CREATE INDEX IF NOT EXISTS rmatch_npi              ON recipient_match (matched_npi) WHERE match_status = 'approved'; -- V6
CREATE INDEX IF NOT EXISTS rmatch_pending          ON recipient_match (last_name) WHERE match_status = 'pending';    -- C1
CREATE INDEX IF NOT EXISTS payment_profile         ON payment (recipient_profile_id);                     -- V7, V8
CREATE INDEX IF NOT EXISTS payment_product_drug    ON payment_product (drug_id);                          -- V8, V9

-- ---------------------------------------------------------------- public (viewer) views
-- The viewer role reads only these views plus the published Part D tables.
CREATE OR REPLACE VIEW v_approved_match AS
SELECT recipient_profile_id, matched_npi AS npi, match_method, reviewed_at
FROM recipient_match WHERE match_status = 'approved';

-- Payments whose recipient profile is an approved match, keyed by the matched NPI
CREATE OR REPLACE VIEW v_public_payment AS
SELECT p.payment_id, m.npi, p.manufacturer_id, p.program_year, p.payment_date, p.amount_usd,
       p.payment_category, p.number_of_payments, p.is_disputed, p.source_record_id, p.source_release_id
FROM payment p JOIN v_approved_match m USING (recipient_profile_id);

-- Products named on the payment record. No brand review is done, so every name match
-- that has not been rejected is shown (labelled as an automatic name match in the app).
CREATE OR REPLACE VIEW v_public_payment_product AS
SELECT payment_id, drug_id, reported_product FROM payment_product WHERE match_status <> 'rejected';

-- ---------------------------------------------------------------- curator functions
-- Login check without exposing password hashes to the app role.
CREATE OR REPLACE FUNCTION curator_login(p_email TEXT, p_password TEXT)
RETURNS BIGINT LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT curator_id FROM curator_user
    WHERE lower(email) = lower(p_email) AND is_active
      AND password_hash = crypt(p_password, password_hash);
$$;

-- Approve or reject one recipient profile. The match change and its audit row
-- happen in the same transaction, so neither can exist without the other.
CREATE OR REPLACE FUNCTION curator_decide_match(
    p_curator_id BIGINT, p_profile_id TEXT, p_decision TEXT,
    p_npi TEXT, p_method TEXT, p_note TEXT)
RETURNS VOID LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    old_row JSONB;
    new_row JSONB;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM curator_user WHERE curator_id = p_curator_id AND is_active) THEN
        RAISE EXCEPTION 'not an active curator';
    END IF;
    IF p_decision NOT IN ('approved', 'unmatched') THEN
        RAISE EXCEPTION 'decision must be approved or unmatched';
    END IF;
    IF coalesce(trim(p_note), '') = '' THEN
        RAISE EXCEPTION 'an evidence note is required';
    END IF;
    IF p_decision = 'approved' AND coalesce(trim(p_npi), '') = '' THEN
        RAISE EXCEPTION 'enter the NPI to approve a match';
    END IF;
    IF p_decision = 'approved' AND NOT EXISTS (SELECT 1 FROM provider WHERE npi = p_npi) THEN
        RAISE EXCEPTION 'NPI % is not in the Part D cohort', p_npi;
    END IF;

    SELECT to_jsonb(r) INTO old_row FROM recipient_match r
    WHERE recipient_profile_id = p_profile_id FOR UPDATE;
    IF old_row IS NULL THEN
        RAISE EXCEPTION 'unknown recipient profile %', p_profile_id;
    END IF;

    UPDATE recipient_match SET
        match_status  = p_decision,
        matched_npi   = CASE WHEN p_decision = 'approved' THEN p_npi END,
        match_method  = CASE WHEN p_decision = 'approved' THEN coalesce(nullif(trim(p_method), ''), 'curator review') END,
        evidence_note = p_note,
        reviewed_by   = p_curator_id,
        reviewed_at   = now()
    WHERE recipient_profile_id = p_profile_id
    RETURNING to_jsonb(recipient_match.*) INTO new_row;

    INSERT INTO review_audit (curator_id, object_type, object_key, old_value, new_value)
    VALUES (p_curator_id, 'recipient_match', p_profile_id, old_row, new_row);
END;
$$;

-- ---------------------------------------------------------------- roles
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pharmatrail_viewer') THEN
        CREATE ROLE pharmatrail_viewer LOGIN PASSWORD 'viewer-local-only';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pharmatrail_curator') THEN
        CREATE ROLE pharmatrail_curator LOGIN PASSWORD 'curator-local-only';
    END IF;
END $$;

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC, pharmatrail_viewer, pharmatrail_curator;
REVOKE ALL ON FUNCTION curator_login(TEXT, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION curator_decide_match(BIGINT, TEXT, TEXT, TEXT, TEXT, TEXT) FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO pharmatrail_viewer, pharmatrail_curator;

-- Viewer: published Part D facts, provenance and the approved-only views. No writes.
GRANT SELECT ON provider, drug, partd_provider_year, partd_provider_drug_year, manufacturer,
                source_release, v_approved_match, v_public_payment, v_public_payment_product
      TO pharmatrail_viewer;

-- Curator: reads everything except password hashes; writes only through the audited function.
GRANT SELECT ON provider, drug, partd_provider_year, partd_provider_drug_year, manufacturer,
                source_release, import_run, import_error, payment, payment_product,
                recipient_match, drug_company_map, review_audit,
                v_approved_match, v_public_payment, v_public_payment_product
      TO pharmatrail_curator;
GRANT SELECT (curator_id, email, is_active) ON curator_user TO pharmatrail_curator;
GRANT EXECUTE ON FUNCTION curator_login(TEXT, TEXT) TO pharmatrail_curator;
GRANT EXECUTE ON FUNCTION curator_decide_match(BIGINT, TEXT, TEXT, TEXT, TEXT, TEXT) TO pharmatrail_curator;

-- ---------------------------------------------------------------- demo curator accounts
-- Passwords are listed in README_APP.md. Stored only as bcrypt hashes.
INSERT INTO curator_user (email, password_hash) VALUES
    ('anmol@pharmatrail.test',  crypt('trail-anmol-24',  gen_salt('bf', 10))),
    ('arun@pharmatrail.test',   crypt('trail-arun-24',   gen_salt('bf', 10))),
    ('aryan@pharmatrail.test',  crypt('trail-aryan-24',  gen_salt('bf', 10))),
    ('swayam@pharmatrail.test', crypt('trail-swayam-24', gen_salt('bf', 10)))
ON CONFLICT (email) DO NOTHING;

-- ---------------------------------------------------------------- import runs
-- The team data package has no import_run rows: record one per source release,
-- with the rows loaded from it. elapsed_seconds is unknown, so it stays NULL.
INSERT INTO import_run (release_id, started_at, status, rows_seen, rows_loaded)
SELECT s.release_id, now(), 'succeeded', s.row_count,
       CASE s.release_id
            WHEN 1 THEN (SELECT count(*) FROM payment)
            WHEN 2 THEN (SELECT count(*) FROM partd_provider_year)
            WHEN 3 THEN (SELECT count(*) FROM partd_provider_drug_year) END
FROM source_release s
WHERE NOT EXISTS (SELECT 1 FROM import_run)
ORDER BY s.release_id;

COMMIT;
ANALYZE;
