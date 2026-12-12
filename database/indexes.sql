\set ON_ERROR_STOP on
BEGIN;
-- ---------------------------------------------------------------- indexes
-- Each one serves a query in database/queries.sql (see the comment on that query).
CREATE INDEX IF NOT EXISTS provider_name_trgm      ON provider USING gin (full_name gin_trgm_ops);       -- V1
CREATE INDEX IF NOT EXISTS ppdy_peer               ON partd_provider_drug_year (drug_id, program_year);   -- V5
CREATE INDEX IF NOT EXISTS ppy_peer_group          ON partd_provider_year (program_year, specialty_2024, state_2024); -- V5
CREATE INDEX IF NOT EXISTS rmatch_npi              ON recipient_match (matched_npi) WHERE match_status = 'approved'; -- V6
CREATE INDEX IF NOT EXISTS rmatch_pending          ON recipient_match (last_name) WHERE match_status = 'pending';    -- C1
CREATE INDEX IF NOT EXISTS payment_profile         ON payment (recipient_profile_id);                     -- V7, V8
CREATE INDEX IF NOT EXISTS payment_product_drug    ON payment_product (drug_id);                          -- V8, V9

COMMIT;
ANALYZE;
