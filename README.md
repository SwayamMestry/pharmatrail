# PharmaTrail | Group 10

[Open the application](https://pharmatrail.onrender.com/) · [Methodology](https://pharmatrail.onrender.com/methodology) · [Curator sign-in](https://pharmatrail.onrender.com/curator/login)

PharmaTrail links 2024 Medicare Part D prescribing records for New Jersey and New York with CMS Open Payments General Payments. A viewer can compare one physician’s prescribing rate with peers, then inspect which payments explicitly name a particular medication. Curators can resolve recipient identities and review the audit history. A payment record alone cannot explain a treatment decision.

## Reproduce the application from the bundled data

The full course archive includes the filtered CSV exports. The national raw files are only needed to regenerate those exports. Use Python 3.12 and PostgreSQL 16 with the command-line client, **pgcrypto** and **pg_trgm** available. Reserve several GB of free space for the database, transaction logs, extraction and indexes. Run all commands from the folder containing this file.

### 1. Create a Python environment

On macOS or Linux, run the following in a terminal.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
psql --version
```

### 2. Prepare an isolated PostgreSQL database

Use a fresh local PostgreSQL cluster. The setup creates two cluster roles, installs extensions and sets privileges within the public schema. The owner needs permission to do this. Never point the setup at the classroom database. For an existing local installation, use an empty dedicated database and the owner connection URL. PostgreSQL's password file can supply the owner password.

An optional way to create the local server with Docker is shown below. The client `psql` must still be installed on your computer. Use a new container name and free port if necessary.

```sh
export POSTGRES_PASSWORD="$(python -c 'import secrets;print(secrets.token_hex(24))')"
docker run --name pharmatrail-course -e POSTGRES_PASSWORD -e POSTGRES_DB=pharmatrail \
  -p 127.0.0.1:55432:5432 -d postgres:16
export DATABASE_URL="postgresql://postgres:${POSTGRES_PASSWORD}@127.0.0.1:55432/pharmatrail"
```

Wait until PostgreSQL is ready. Check the connection with `psql "$DATABASE_URL" -c 'SELECT version()'`. Keep the owner connection private.

### 3. Load and measure once

```sh
python setup_local.py --benchmark
```

The script requires an empty database on a loopback address. It stops if either application role already exists or if this folder contains a previous local configuration. It runs these stages in order.

| File | Purpose |
|---|---|
| `schema.sql` | Create the 17 tables, keys, constraints and append-only audit trigger. |
| `database_load/load_data.psql` | Copy both datasets in a single transaction, advance identity sequences, analyze tables and print counts. |
| `database/app_setup.sql` | Install extensions, three views, restricted roles, login and decision functions, one local demo account and source-import summaries. |
| `database/benchmark.py` | With the optional flag, measure four application reads before and after indexing. |
| `database/indexes.sql` | Add seven query indexes and refresh planner statistics. |
| `database/PharmaTrail_database_report.psql` | Record exact table counts and sizes, individual index sizes, match counts and the million-row check. |

Results go to `local_results/`. The supplied measurements in `evidence/` remain separate. Each SQL stage commits independently. On failure, read the error and the corresponding log before retrying. A failed CSV copy rolls back the copy transaction. If a later stage fails, keep the configuration private and use a fresh disposable cluster and newly extracted folder for another complete build.

### 4. Test and start

```sh
unset DATABASE_URL POSTGRES_PASSWORD
python tests/check_app.py
python run_local.py
```

Open [the local app](http://127.0.0.1:5050/). Use Ctrl+C to stop Flask. To restart on the same database, run only `python run_local.py` after starting PostgreSQL. The tests use the Flask test client, including a local curator decision that rolls back. Run them before manual reviews, as they expect the initial data.

For the full acceptance suite, grouped by the course requirements (data rules, access control, URL editing, performance and deliverables), stop the app and keep the owner connection in `DATABASE_URL`, then run `python tests/run_tests.py`. It reads the role settings from `.local.json`, copies the database to a throwaway `<name>_test` copy with temporary curator accounts, and drops the copy when done. Add `LIVE_URL=https://pharmatrail.onrender.com` to record the deployment.

- **Public viewer.** No sign-in. Select **Steven Zukerman, NJ**, confirm the NPI ending in 5306, choose **This is them**, filter for **Eliquis**, then select **Compare**. Expect 1,454 claims out of 9,463, a rate of 153.65 per 1,000, and a median of 136.67 among 73 peers. The total is $5,146.71 across 39 payments, of which 20 records totaling $4,365.86 mention Eliquis.
- **Local curator.** Use `demo@pharmatrail.test` with the generated `DEMO_PASSWORD` in the private `.local.json` file. Select **Review** on a pending identity. Compare the evidence and use **Back to queue** to leave it pending. For a supported decision, provide the required note and approve the verified NPI or reject the link. Check **Audit log**, **Imports**, then **Sign out**.
- **Hosted curator.** Use the class account provided separately on the course page. The local setup generates independent credentials. Do not submit local settings, database credentials or personal passwords.

## Rebuild the CSV exports from CMS

Use a separate copy of the project for these commands. Move the existing export folders aside before regenerating. Keep named payment links and drug IDs from the same build. The Part D script uses DuckDB. The payment script streams the national CMS file in batches through pandas. Allow space for the two Part D downloads, the Open Payments ZIP, temporary files and exports.

```sh
python -m pip install -r requirements-data.txt
mkdir -p raw
mv PharmaTrail_PartD_Handoff/exports original_partd_exports
mv exports_openpayments original_payment_exports
curl -fL 'https://data.cms.gov/sites/default/files/2026-08/373e45e5-33ec-452c-9302-a4bdbc203459/mup_dpr_ry26_p04_v20_dy24_npi.csv' -o raw/provider.csv
curl -fL 'https://data.cms.gov/sites/default/files/2026-05/0ae165f4-eb44-495d-8cac-67f4571b6b83/MUP_DPR_RY26_P04_V10_DY24_NPIBN.csv' -o raw/detail.csv
python PharmaTrail_PartD_Handoff/build_partd.py --provider raw/provider.csv --detail raw/detail.csv \
  --output PharmaTrail_PartD_Handoff/exports --retrieved-date "$(date +%F)"
curl -fL 'https://download.cms.gov/openpayments/PGYR2024_P06302026_06032026.zip' -o raw/payments.zip
python database_load/build_payments.py raw/payments.zip
```

Inspect `PharmaTrail_PartD_Handoff/exports/validation.json` and both `source_release.csv` files. The payment script derives the download time from the archive modification time unless supplied with `--retrieved-at` and an ISO time with UTC offset. Run setup in a fresh database as above. The course archive contains the required exports even though generated data is excluded from ordinary Git commits.

The original `dataset.ipynb` documents the payment exploration and transformation. It expects the extracted national CSV in the working directory and reads it all into memory. The command-line script above is sufficient for the build. It applies the same cohort and product rules with a smaller memory footprint. It logs problematic dates and product names separately. The two processing routes are alternatives.

## How the records fit together

| Source or process | Tables and rules |
|---|---|
| National Part D provider file | `provider` and `partd_provider_year` retain individual NJ/NY prescribers after the nine specialty exclusions in the script. The annual total includes claims outside the published detail. |
| National Part D provider and drug file | `drug` stores brand and generic pairs. `partd_provider_drug_year` stores a single row per NPI, drug ID and year. Its composite key prevents duplicate claims rows. |
| CMS General Payments | `manufacturer` identifies the reporting company. `payment` retains a single dollar amount per CMS record. `recipient_match` links recipient profiles to NPIs. Five product slots become a deduplicated `payment_product` association per payment and drug. |
| Source and load records | `source_release` stores the three release identifiers and hashes. `import_run` summarizes the rows loaded per source at setup. Per-source seconds are unknown. `import_error` is empty in this build. The CSV exception logs are separate. |
| Local curation | `curator_user` holds one local bcrypt hash. Each decision updates `recipient_match` and appends a `review_audit` record in a single transaction. A trigger prevents audit edits and deletions. |
| Reserved tables | `provider_taxonomy`, `drug_alias`, `drug_company_map` and `fda_drug_label` are empty in this release. The brand review worksheet is not a list of approved aliases. |

### What a result means

- The rate is 1,000 × published drug claims divided by annual Part D claims. It measures claims, including refills. The peer median uses other prescribers in the same year, specialty and state with published rows for the selected drug. At least ten peers must qualify.
- **Recipient identity** controls payment visibility. An in-cohort NPI combined with the notebook’s normalized surname check yields automatic approval. Missing NPIs and surname discrepancies remain pending. The 568 pending profiles initially comprise 180 without an NPI and 388 with a surname discrepancy. Profiles excluded as unmatched by the build are removed along with their payments.
- **Product identity** uses a different rule. The public queries join approved recipients’ payments to automatic name matches unless the product link was rejected. No links in this export are manually approved. A record may name several products. `V7` and `V8` count each qualifying payment once within a result. Never add the named totals across drugs as if each amount had been allocated exclusively to that product.
- **Limitations.** The normalized surname is searched within the provider’s full name. A substring can coincide with part of a different name. Some product names resolve to multiple Part D brand/generic pairs. The source notebook and batch script map missing ownership indicators to false. Treat ownership as unsuitable for distinguishing a missing response from a reported negative. These rules preserve the supplied processing logic for comparison with the class demonstration.

## Code and deployment

- `app/app.py` contains the Flask routes, parameter handling, sessions, CSRF checks and separate connection pools. The HTML templates and styles are in `app/templates/` and `app/static/`. Flask checks curator access on the server for the queue, reviews, audit log and import history.
- `database/queries.sql` is loaded by name at runtime. Viewer requests use a read-only connection and limited database grants. The curator role can read review data and invoke the login and decision functions. Direct changes to the recipient table are restricted.
- `render.yaml` runs Gunicorn from the app directory. A hosted installation requires an initialized PostgreSQL database and separate runtime settings for `VIEWER_DSN`, `CURATOR_DSN` and `SECRET_KEY`. Never give the app the database owner connection. Existing hosted deployments do not need to be reloaded to evaluate this package.
- For a new dedicated hosted database, use the database owner and run the schema, combined loader and app setup in order from the root with `psql -X "$DATABASE_URL" -v ON_ERROR_STOP=1 -f FILE`. Before app setup, supply private, unique `VIEWER_DB_PASSWORD`, `CURATOR_DB_PASSWORD` and `DEMO_PASSWORD` values in the shell. Pre-create the two login roles through the database provider if required. Existing role passwords stay unchanged. In this manual path app setup includes the index file automatically. Supply the two role connection strings to the hosting environment.
- `database/deploy_neon.sh` automates that manual path and is how the live database was built on Neon. Put the owner's direct connection string in a private `.neon_url` file and run `bash database/deploy_neon.sh` against an empty database. It creates both roles with random passwords, loads everything and writes the pooled role connection strings and a demo password to the private `.neon_app_secrets` file. The live app runs on Render from `render.yaml` with those two strings and a generated `SECRET_KEY`. Both private files are ignored by Git.

## Documents

- `PharmaTrail_User_Interaction_Guide.pdf`: step-by-step guide with screenshots for the public viewer and the curator.
- `PharmaTrail_Database_Measurements.pdf` (also in `evidence/`): row counts, table and index sizes, load time and before/after query timings.

## Changes to the course copy

This archive combines the team's application, schema, notebook, loader and Part D exports. It adds a batch payments builder, local setup and startup scripts, a read-only storage report, tests and a reproducible benchmark. The seven application indexes are in their own SQL file so plans can be measured before and after creation. The application reads role settings from the environment and requires a session token on form submissions. Local demo credentials are generated on setup. The shared class accounts and their passwords are excluded. No changes were applied to the deployed service.

The repository also keeps the hosted deployment script (`database/deploy_neon.sh`) and the full acceptance suite (`tests/run_tests.py`), both updated for the loader, environment-supplied passwords and separate index file above. The generated CSV exports are not in Git: one file exceeds GitHub's size limit. They ship in `PharmaTrail_Codebase.zip`. The evidence folder records this local build, including its own measured timings. Running a fresh setup produces new logs in `local_results/`.
