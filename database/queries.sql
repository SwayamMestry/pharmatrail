-- PharmaTrail application queries.
-- The web app loads these by name (the "-- name:" lines), so this file is exactly
-- what runs. Parameters use psycopg2 %(name)s syntax. This is also the list to
-- benchmark with EXPLAIN (ANALYZE, BUFFERS).
--
-- Viewer queries (V*) run as pharmatrail_viewer and read only published Part D
-- tables and the approved-only v_public_* views.
-- Curator queries (C*) run as pharmatrail_curator.


-- name: V0_site_counts
-- Headline figures for the home page (cached by the app after the first request).
SELECT (SELECT count(*) FROM provider) AS physicians,
       (SELECT count(*) FROM partd_provider_drug_year) AS rx_rows,
       count(*) AS payments, coalesce(sum(amount_usd), 0) AS payments_usd
FROM v_public_payment;


-- name: V1_search_providers
-- Search by name words and state. Shows specialty and NPI ending to confirm identity.
-- Index: provider_name_trgm
SELECT p.npi, p.full_name, p.state, p.specialty, right(p.npi, 4) AS npi_last4, y.total_claims
FROM provider p
JOIN partd_provider_year y ON y.npi = p.npi AND y.program_year = 2024
WHERE p.full_name ILIKE %(longest)s          -- single pattern lets the trigram index apply
  AND p.full_name ILIKE ALL (%(patterns)s)
  AND (%(state)s = '' OR p.state = %(state)s)
ORDER BY p.full_name, p.npi
LIMIT 50;


-- name: V2_provider_drugs
-- Drugs this provider has a published 2024 row for (CMS publishes only 11+ claims).
-- These are the drugs the viewer can pick. Index: primary key (npi, drug_id, program_year)
SELECT d.drug_id, d.brand_name, d.generic_name, r.claim_count
FROM partd_provider_drug_year r
JOIN drug d ON d.drug_id = r.drug_id
WHERE r.npi = %(npi)s AND r.program_year = 2024
ORDER BY r.claim_count DESC, d.brand_name;


-- name: V3_provider_profile
-- One provider with the published all-drug denominator.
SELECT p.npi, p.full_name, p.state, p.specialty, right(p.npi, 4) AS npi_last4,
       y.total_claims, y.state_2024, y.specialty_2024
FROM provider p
JOIN partd_provider_year y ON y.npi = p.npi AND y.program_year = 2024
WHERE p.npi = %(npi)s;


-- name: V3b_drug
SELECT drug_id, brand_name, generic_name FROM drug WHERE drug_id = %(drug_id)s;


-- name: V4_claim_rate
-- Claim rate = drug claims / provider's published all-drug total x 1,000.
-- The denominator comes from partd_provider_year, never a sum of drug rows.
-- No row means "not published" (10 or fewer claims or none): the app says unavailable.
SELECT r.claim_count, y.total_claims, r.total_drug_cost,
       round(1000.0 * r.claim_count / nullif(y.total_claims, 0), 2) AS claims_per_1000
FROM partd_provider_drug_year r
JOIN partd_provider_year y ON y.npi = r.npi AND y.program_year = r.program_year
WHERE r.npi = %(npi)s AND r.drug_id = %(drug_id)s AND r.program_year = 2024;


-- name: V5_peer_median
-- Same drug, same 2024 specialty and state, other providers with a published row.
-- The app withholds the median when peer_count < 10.
-- Index: ppdy_peer, ppy_peer_group
WITH me AS (
    SELECT specialty_2024, state_2024 FROM partd_provider_year
    WHERE npi = %(npi)s AND program_year = 2024
)
SELECT count(*) AS peer_count,
       round(percentile_cont(0.5) WITHIN GROUP (ORDER BY 1000.0 * r.claim_count / y.total_claims)::numeric, 2) AS peer_median,
       min(me.specialty_2024) AS specialty, min(me.state_2024) AS state
FROM me
JOIN partd_provider_year y
  ON y.program_year = 2024 AND y.specialty_2024 = me.specialty_2024 AND y.state_2024 = me.state_2024
JOIN partd_provider_drug_year r
  ON r.npi = y.npi AND r.program_year = 2024 AND r.drug_id = %(drug_id)s
WHERE y.npi <> %(npi)s AND y.total_claims > 0;


-- name: V6_payment_identity
-- Is there an approved Open Payments profile for this NPI? If not, every payment
-- figure is "unavailable", never $0.
-- Index: rmatch_npi
SELECT count(*) AS approved_profiles, string_agg(DISTINCT match_method, ', ') AS methods
FROM v_approved_match WHERE npi = %(npi)s;


-- name: V7_payments_by_company
-- All 2024 general payments to this physician (approved matches only), grouped by
-- the company that made them. payment has one row per original record, so each
-- payment counts once. The last two columns are the subset that names the chosen drug.
-- Index: rmatch_npi, payment_profile
SELECT m.manufacturer_name,
       count(*) AS payments,
       sum(p.amount_usd) AS total_usd,
       count(*) FILTER (WHERE n.payment_id IS NOT NULL) AS naming_drug,
       coalesce(sum(p.amount_usd) FILTER (WHERE n.payment_id IS NOT NULL), 0) AS naming_drug_usd
FROM v_public_payment p
JOIN manufacturer m ON m.manufacturer_id = p.manufacturer_id
LEFT JOIN (SELECT DISTINCT payment_id FROM v_public_payment_product WHERE drug_id = %(drug_id)s) n
       ON n.payment_id = p.payment_id
WHERE p.npi = %(npi)s AND p.program_year = 2024
GROUP BY m.manufacturer_name
ORDER BY total_usd DESC;


-- name: V8_drug_named_payments
-- Payments that explicitly name this drug. DISTINCT payment_id so a payment that
-- names several products is counted once; multi_product counts those.
-- Index: payment_profile, payment_product_drug
WITH named AS (
    SELECT DISTINCT p.payment_id, p.amount_usd
    FROM v_public_payment p
    JOIN v_public_payment_product pp ON pp.payment_id = p.payment_id
    WHERE p.npi = %(npi)s AND pp.drug_id = %(drug_id)s AND p.program_year = 2024
)
SELECT count(*) AS payments, coalesce(sum(n.amount_usd), 0) AS total_usd,
       count(*) FILTER (WHERE (SELECT count(DISTINCT x.reported_product) FROM v_public_payment_product x
                               WHERE x.payment_id = n.payment_id) > 1) AS multi_product
FROM named n;


-- name: V9_payment_records
-- Source rows behind the figures, for the evidence panel: largest payments first,
-- with every Part D drug the record names.
SELECT p.payment_date, m.manufacturer_name, p.payment_category, p.amount_usd,
       p.source_record_id, p.is_disputed,
       (SELECT string_agg(DISTINCT x.reported_product, ', ')
        FROM v_public_payment_product x WHERE x.payment_id = p.payment_id) AS products_named,
       EXISTS (SELECT 1 FROM v_public_payment_product x
               WHERE x.payment_id = p.payment_id AND x.drug_id = %(drug_id)s) AS names_drug
FROM v_public_payment p
JOIN manufacturer m ON m.manufacturer_id = p.manufacturer_id
WHERE p.npi = %(npi)s AND p.program_year = 2024
ORDER BY names_drug DESC, p.amount_usd DESC, p.payment_date
LIMIT 25;


-- name: V10_sources
-- Evidence panel: the pinned source releases.
SELECT release_id, source_name, program_year, release_label, source_url, retrieved_at, row_count
FROM source_release ORDER BY release_id;


-- name: C0_login
-- Returns curator_id when the email and password match an active account (bcrypt via pgcrypto).
SELECT curator_login(%(email)s, %(password)s) AS curator_id;


-- name: C1_pending_queue
-- Pending recipient profiles (reported identity), largest payment totals first.
-- Some already carry a proposed NPI from the payment record that needs a human check
-- (e.g. last name differs from Part D); the rest have no NPI at all.
-- Index: rmatch_pending, payment_profile
SELECT r.recipient_profile_id, r.first_name, r.middle_name, r.last_name, r.city, r.state, r.specialty,
       r.matched_npi AS proposed_npi, pv.full_name AS proposed_name, r.evidence_note,
       count(p.payment_id) AS payments, coalesce(sum(p.amount_usd), 0) AS total_usd
FROM recipient_match r
LEFT JOIN provider pv ON pv.npi = r.matched_npi
LEFT JOIN payment p ON p.recipient_profile_id = r.recipient_profile_id
WHERE r.match_status = 'pending'
GROUP BY r.recipient_profile_id, pv.full_name
ORDER BY total_usd DESC, r.last_name;


-- name: C2_profile
SELECT r.*, c.email AS reviewed_by_email,
       pv.full_name AS proposed_name, pv.specialty AS proposed_specialty, pv.state AS proposed_state,
       (SELECT count(*) FROM payment p WHERE p.recipient_profile_id = r.recipient_profile_id) AS payments,
       (SELECT coalesce(sum(amount_usd), 0) FROM payment p WHERE p.recipient_profile_id = r.recipient_profile_id) AS total_usd
FROM recipient_match r
LEFT JOIN curator_user c ON c.curator_id = r.reviewed_by
LEFT JOIN provider pv ON pv.npi = r.matched_npi
WHERE r.recipient_profile_id = %(profile_id)s;


-- name: C3_candidate_npis
-- Cohort providers sharing the reported last name; first-name and same-state matches first.
-- Index: provider_name_trgm
SELECT p.npi, p.full_name, p.state, p.specialty,
       (p.full_name ILIKE %(first)s || ' %%') AS first_name_match,
       (p.state = %(state)s) AS same_state
FROM provider p
WHERE p.full_name ILIKE '%% ' || %(last)s
ORDER BY first_name_match DESC, same_state DESC, p.full_name
LIMIT 20;


-- name: C4_decide_match
-- Updates recipient_match and writes review_audit in one transaction.
SELECT curator_decide_match(%(curator_id)s, %(profile_id)s, %(decision)s, %(npi)s, %(method)s, %(note)s);


-- name: C5_audit_log
SELECT a.audit_id, a.changed_at, c.email, a.object_type, a.object_key,
       a.old_value ->> 'match_status' AS old_status, a.new_value ->> 'match_status' AS new_status,
       a.new_value ->> 'matched_npi' AS new_npi, a.new_value ->> 'evidence_note' AS note
FROM review_audit a JOIN curator_user c ON c.curator_id = a.curator_id
ORDER BY a.changed_at DESC LIMIT 100;


-- name: C6_import_runs
SELECT r.run_id, s.source_name, s.release_label, s.retrieved_at, s.sha256, s.row_count,
       r.started_at, r.status, r.rows_seen, r.rows_loaded, r.elapsed_seconds,
       (SELECT count(*) FROM import_error e WHERE e.run_id = r.run_id) AS errors
FROM import_run r JOIN source_release s ON s.release_id = r.release_id
ORDER BY r.run_id;


-- name: C7_match_summary
SELECT match_status, count(*) AS profiles FROM recipient_match GROUP BY match_status ORDER BY match_status;
