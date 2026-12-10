"""Build every PharmaTrail table as CSV from the three raw CMS files.

Usage (from the project folder):
    python3 database/build_exports.py

Inputs (paths below, relative to the project folder):
  1. Medicare Part D Prescribers by Provider, 2024
  2. Medicare Part D Prescribers by Provider and Drug, 2024
  3. Open Payments General Payments, program year 2024

Output: database/exports/*.csv, one file per table, columns in schema.sql order.

Rules (from the team's Part D brief and decision list):
  * Cohort: NJ and NY individual prescribers, minus nine non-physician types.
  * total_claims comes from the by-Provider file, never from summing drug rows.
  * Payments: physicians only; kept when the recipient's NPI is in the cohort
    (approved match) or when a NJ/NY recipient profile has no NPI at all
    (pending, for curator review).
  * Yes/No flags: blank stays NULL, never False.
  * payment_product: every drug/biological named on a payment, matched to a
    Part D drug by exact normalized brand name (automatic, so 'approved');
    one payment can name several products.
  * No brand review: is_supported_brand stays false; drug_company_map,
    provider_taxonomy and fda_drug_label stay empty.
"""
import duckdb
import hashlib
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "database" / "exports"

PROVIDER_CSV = ROOT / "Medicare_Part_D_Prescribers_by_Provider_2024.csv"
DETAIL_CSV = ROOT / "Medicare Part D Prescribers - by Provider and Drug/2024/MUP_DPR_RY26_P04_V10_DY24_NPIBN.csv"
GENERAL_CSV = ROOT / "PGYR2024_P06302026_06032026/OP_DTL_GNRL_PGYR2024_P06302026_06032026.csv"

STATES = ["NJ", "NY"]
EXCLUDED_TYPES = [
    "Nurse Practitioner", "Physician Assistant", "Pharmacist",
    "Certified Nurse Midwife", "Certified Clinical Nurse Specialist",
    "Registered Nurse", "Certified Registered Nurse Anesthetist (CRNA)",
    "Midwife", "Licensed Practical Nurse",
]

# release_id 1 = Open Payments, 2 = Part D by Provider, 3 = Part D by Provider and Drug
RELEASES = [
    (1, "CMS Open Payments General Payments", GENERAL_CSV,
     "https://download.cms.gov/openpayments/PGYR2024_P06302026_06032026/OP_DTL_GNRL_PGYR2024_P06302026_06032026.csv",
     "2026-12-07 21:04:00-05"),
    (2, "CMS Medicare Part D Prescribers by Provider", PROVIDER_CSV,
     "https://data.cms.gov/provider-summary-by-type-of-service/medicare-part-d-prescribers/medicare-part-d-prescribers-by-provider",
     None),
    (3, "CMS Medicare Part D Prescribers by Provider and Drug", DETAIL_CSV,
     "https://data.cms.gov/provider-summary-by-type-of-service/medicare-part-d-prescribers/medicare-part-d-prescribers-by-provider-and-drug",
     None),
]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 24), b""):
            h.update(block)
    return h.hexdigest()


def q(values):
    return ", ".join("'" + v.replace("'", "''") + "'" for v in values)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("SET preserve_insertion_order = false")
    runs = []  # (release_id, rows_seen, rows_loaded, seconds)

    def export(table, sql):
        con.execute(f"COPY ({sql}) TO '{OUT / (table + '.csv')}' (HEADER, DELIMITER ',')")
        n = con.execute(f"SELECT count(*) FROM ({sql})").fetchone()[0]
        print(f"  {table}: {n:,}")
        return n

    # ---------- Part D by Provider -> cohort ----------
    t = time.time()
    print("Reading Part D by Provider")
    con.execute(f"""
        CREATE TABLE prov_raw AS
        SELECT * FROM read_csv('{PROVIDER_CSV}', all_varchar = true, header = true)
    """)
    prov_seen = con.execute("SELECT count(*) FROM prov_raw").fetchone()[0]
    con.execute(f"""
        CREATE TABLE cohort AS
        SELECT trim(Prscrbr_NPI) AS npi,
               concat_ws(' ', nullif(trim(Prscrbr_First_Name), ''), nullif(trim(Prscrbr_MI), ''),
                         nullif(trim(Prscrbr_Last_Org_Name), '')) AS full_name,
               upper(trim(Prscrbr_State_Abrvtn)) AS state,
               trim(Prscrbr_Type) AS specialty,
               CAST(replace(Tot_Clms, ',', '') AS INTEGER) AS total_claims
        FROM prov_raw
        WHERE upper(trim(Prscrbr_State_Abrvtn)) IN ({q(STATES)})
          AND Prscrbr_Ent_Cd = 'I'
          AND trim(Prscrbr_Type) NOT IN ({q(EXCLUDED_TYPES)})
          AND Tot_Clms IS NOT NULL AND trim(Tot_Clms) <> ''
    """)
    bad = con.execute("SELECT count(*) FROM cohort WHERE NOT regexp_full_match(npi, '[0-9]{10}')").fetchone()[0]
    assert bad == 0, f"{bad} invalid NPIs"
    dup = con.execute("SELECT count(*) - count(DISTINCT npi) FROM cohort").fetchone()[0]
    assert dup == 0, "duplicate NPIs in cohort"
    con.execute("DROP TABLE prov_raw")
    print("Exporting Part D provider tables")
    n_prov = export("provider", "SELECT npi, full_name, state, specialty, NULL AS nppes_release_id, NULL AS match_note FROM cohort ORDER BY npi")
    export("partd_provider_year", "SELECT npi, 2024 AS program_year, total_claims, state AS state_2024, specialty AS specialty_2024, 2 AS source_release_id FROM cohort ORDER BY npi")
    runs.append((2, prov_seen, n_prov, time.time() - t))

    # ---------- Part D by Provider and Drug ----------
    t = time.time()
    print("Reading Part D by Provider and Drug (about 4 GB)")
    detail_seen = con.execute(f"SELECT count(*) FROM read_csv('{DETAIL_CSV}', all_varchar = true, header = true)").fetchone()[0]
    con.execute(f"""
        CREATE TABLE detail AS
        SELECT trim(d.Prscrbr_NPI) AS npi, trim(d.Brnd_Name) AS brand_name, trim(d.Gnrc_Name) AS generic_name,
               CAST(replace(d.Tot_Clms, ',', '') AS INTEGER) AS claim_count,
               round(CAST(replace(d.Tot_Drug_Cst, ',', '') AS DECIMAL(16,2)), 2) AS total_drug_cost
        FROM read_csv('{DETAIL_CSV}', all_varchar = true, header = true) d
        JOIN cohort c ON c.npi = trim(d.Prscrbr_NPI)
    """)
    con.execute("""
        CREATE TABLE drug AS
        SELECT row_number() OVER (ORDER BY brand_name, generic_name) AS drug_id,
               brand_name || '|' || generic_name AS source_drug_key, brand_name, generic_name
        FROM (SELECT DISTINCT brand_name, generic_name FROM detail)
    """)
    con.execute("ALTER TABLE drug ADD COLUMN is_supported_brand BOOLEAN DEFAULT false")
    dup = con.execute("SELECT count(*) FROM (SELECT npi, brand_name, generic_name FROM detail GROUP BY ALL HAVING count(*) > 1)").fetchone()[0]
    assert dup == 0, "duplicate provider-drug rows"
    over = con.execute("SELECT count(*) FROM detail d JOIN cohort c USING (npi) WHERE d.claim_count > c.total_claims").fetchone()[0]
    assert over == 0, "drug claims exceed the provider total"
    print("Exporting Part D drug tables")
    export("drug", "SELECT drug_id, source_drug_key, brand_name, generic_name, is_supported_brand FROM drug ORDER BY drug_id")
    n_pdy = export("partd_provider_drug_year", """
        SELECT d.npi, g.drug_id, 2024 AS program_year, d.claim_count, d.total_drug_cost, 3 AS source_release_id
        FROM detail d JOIN drug g USING (brand_name, generic_name) ORDER BY d.npi, g.drug_id""")
    runs.append((3, detail_seen, n_pdy, time.time() - t))

    # ---------- Open Payments General Payments ----------
    t = time.time()
    print("Reading Open Payments General Payments (about 9 GB)")
    prod_cols = ", ".join(
        f'"Name_of_Drug_or_Biological_or_Device_or_Medical_Supply_{i}" AS pname{i}, '
        f'"Indicate_Drug_or_Biological_or_Device_or_Medical_Supply_{i}" AS ptype{i}'
        for i in range(1, 6))
    con.execute(f"""
        CREATE TABLE op AS
        SELECT Record_ID AS source_record_id,
               Covered_Recipient_Profile_ID AS profile_id,
               nullif(trim(Covered_Recipient_NPI), '') AS npi,
               Covered_Recipient_First_Name AS first_name, Covered_Recipient_Middle_Name AS middle_name,
               Covered_Recipient_Last_Name AS last_name, Recipient_City AS city,
               upper(trim(Recipient_State)) AS state, Covered_Recipient_Specialty_1 AS specialty,
               Program_Year AS program_year, Date_of_Payment AS date_raw,
               Total_Amount_of_Payment_USDollars AS amount,
               Number_of_Payments_Included_in_Total_Amount AS n_payments,
               Nature_of_Payment_or_Transfer_of_Value AS category,
               Physician_Ownership_Indicator AS ownership, Dispute_Status_for_Publication AS disputed,
               Third_Party_Payment_Recipient_Indicator AS third_party,
               Applicable_Manufacturer_or_Applicable_GPO_Making_Payment_ID AS company_id,
               Applicable_Manufacturer_or_Applicable_GPO_Making_Payment_Name AS company_name,
               {prod_cols}
        FROM read_csv('{GENERAL_CSV}', all_varchar = true, header = true)
        WHERE Covered_Recipient_Type = 'Covered Recipient Physician'
    """)
    op_seen = con.execute(f"SELECT count(*) FROM read_csv('{GENERAL_CSV}', all_varchar = true, header = true)").fetchone()[0]
    # NPIs stored as numbers in some releases: normalize to 10-digit text
    con.execute("UPDATE op SET npi = lpad(npi, 10, '0') WHERE npi IS NOT NULL")

    # One row per recipient profile. approved = an NPI in the cohort; pending = NJ/NY profile with no NPI.
    con.execute("""
        CREATE TABLE profile AS
        SELECT profile_id,
               max(npi) AS npi,
               count(DISTINCT npi) AS n_npi,
               arg_max(first_name, source_record_id) AS first_name,
               arg_max(middle_name, source_record_id) AS middle_name,
               arg_max(last_name, source_record_id) AS last_name,
               arg_max(city, source_record_id) AS city,
               arg_max(state, source_record_id) AS state,
               arg_max(specialty, source_record_id) AS specialty,
               bool_or(state IN ('NJ', 'NY')) AS any_nj_ny
        FROM op WHERE profile_id IS NOT NULL GROUP BY profile_id
    """)
    con.execute("""
        CREATE TABLE rmatch AS
        SELECT p.*, CASE WHEN p.n_npi = 1 AND c.npi IS NOT NULL THEN 'approved'
                         WHEN p.npi IS NULL AND p.any_nj_ny THEN 'pending' END AS match_status
        FROM profile p LEFT JOIN cohort c ON c.npi = p.npi
    """)
    con.execute("DELETE FROM rmatch WHERE match_status IS NULL")

    con.execute("""
        CREATE TABLE pay AS
        SELECT o.*, row_number() OVER (ORDER BY CAST(o.source_record_id AS BIGINT)) AS payment_id
        FROM op o JOIN rmatch r ON r.profile_id = o.profile_id
    """)
    con.execute("DROP TABLE op")

    con.execute("""
        CREATE TABLE mfr AS
        SELECT row_number() OVER (ORDER BY company_id) AS manufacturer_id, company_id AS cms_company_id,
               trim(name) AS manufacturer_name
        FROM (SELECT company_id, arg_max(company_name, n) AS name
              FROM (SELECT company_id, company_name, count(*) AS n FROM pay GROUP BY ALL) GROUP BY company_id)
    """)

    print("Exporting Open Payments tables")
    export("manufacturer", "SELECT manufacturer_id, cms_company_id, manufacturer_name FROM mfr ORDER BY manufacturer_id")
    n_pay = export("payment", """
        SELECT p.payment_id, p.source_record_id, p.profile_id AS recipient_profile_id, p.npi AS recipient_npi,
               CAST(p.program_year AS SMALLINT) AS program_year,
               CASE WHEN year(try_strptime(p.date_raw, '%m/%d/%Y')) = 2024
                    THEN CAST(try_strptime(p.date_raw, '%m/%d/%Y') AS DATE) END AS payment_date,
               round(CAST(p.amount AS DECIMAL(14,2)), 2) AS amount_usd,
               p.category AS payment_category,
               CAST(p.n_payments AS INTEGER) AS number_of_payments,
               CASE p.ownership WHEN 'Yes' THEN true WHEN 'No' THEN false END AS physician_ownership,
               CASE p.disputed WHEN 'Yes' THEN true WHEN 'No' THEN false END AS is_disputed,
               p.third_party AS third_party_recipient,
               m.manufacturer_id, 1 AS source_release_id
        FROM pay p JOIN mfr m ON m.cms_company_id = p.company_id
        ORDER BY p.payment_id""")
    export("recipient_match", """
        SELECT profile_id AS recipient_profile_id, first_name, middle_name, last_name, city, state, specialty,
               CASE WHEN match_status = 'approved' THEN npi END AS matched_npi, match_status,
               CASE WHEN match_status = 'approved' THEN 'shared NPI' END AS match_method,
               NULL AS evidence_note, NULL AS reviewed_by, NULL AS reviewed_at
        FROM rmatch ORDER BY profile_id""")

    # Products named on each payment, matched to the 20 supported brands by normalized name.
    union = " UNION ALL ".join(
        f"SELECT payment_id, pname{i} AS reported_product, ptype{i} AS ptype FROM pay WHERE pname{i} IS NOT NULL"
        for i in range(1, 6))
    con.execute(f"""
        CREATE TABLE named AS
        SELECT payment_id, trim(reported_product) AS reported_product,
               regexp_replace(upper(reported_product), '[^A-Z0-9]', '', 'g') AS norm
        FROM ({union}) WHERE ptype IN ('Drug', 'Biological')
    """)
    con.execute("""
        CREATE TABLE brand_norm AS
        SELECT drug_id, regexp_replace(upper(brand_name), '[^A-Z0-9]', '', 'g') AS norm FROM drug
    """)
    export("payment_product", """
        SELECT n.payment_id, b.drug_id, min(n.reported_product) AS reported_product, 'approved' AS match_status
        FROM named n JOIN brand_norm b USING (norm)
        GROUP BY n.payment_id, b.drug_id ORDER BY n.payment_id, b.drug_id""")
    runs.append((1, op_seen, n_pay, time.time() - t))

    # Product names that matched no Part D brand (for the write-up; candidates for drug_alias)
    export("log_unmatched_products", """
        SELECT reported_product, count(*) AS mentions FROM named
        WHERE norm NOT IN (SELECT norm FROM brand_norm)
        GROUP BY ALL ORDER BY mentions DESC""")

    # ---------- provenance ----------
    print("Hashing source files")
    rows = []
    for rid, name, path, url, retrieved in RELEASES:
        seen = next(r[1] for r in runs if r[0] == rid)
        if retrieved is None:
            retrieved = time.strftime("%Y-%m-%d %H:%M:%S%z", time.localtime(os.path.getmtime(path)))
        rows.append((rid, name, 2024, path.name, url, retrieved, sha256(path), seen))
    con.execute("CREATE TABLE sr (release_id INT, source_name TEXT, program_year INT, release_label TEXT, source_url TEXT, retrieved_at TEXT, sha256 TEXT, row_count BIGINT)")
    con.executemany("INSERT INTO sr VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    export("source_release", "SELECT * FROM sr ORDER BY release_id")

    now = time.strftime("%Y-%m-%d %H:%M:%S%z")
    con.execute("CREATE TABLE ir (run_id INT, release_id INT, started_at TEXT, status TEXT, rows_seen BIGINT, rows_loaded BIGINT, elapsed_seconds DOUBLE)")
    con.executemany("INSERT INTO ir VALUES (?, ?, ?, 'succeeded', ?, ?, ?)",
                    [(i + 1, rid, now, seen, loaded, round(sec, 2)) for i, (rid, seen, loaded, sec) in enumerate(sorted(runs))])
    export("import_run", "SELECT * FROM ir ORDER BY run_id")
    print("Done.")


if __name__ == "__main__":
    main()
