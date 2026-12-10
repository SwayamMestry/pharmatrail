# PharmaTrail: database, queries and web app

## What is here

| Path | What it does |
|---|---|
| `PharmaTrail_Database_Package/` | **The team's data (use this).** `schema.sql`, `load_data.psql` and the CSVs under `data/` |
| `database/build_exports.py`, `database/load.psql` | Backup only: rebuilds similar CSVs straight from the raw CMS files (counts differ slightly) |
| `database/app_setup.sql` | Indexes, approved-only views, the two database roles, curator functions, demo accounts |
| `database/queries.sql` | Every SQL query the app runs, by name. The app reads this file directly |
| `database/benchmark.py` | EXPLAIN (ANALYZE, BUFFERS) for every query, without and with indexes |
| `database/benchmark_results.md` | Latest benchmark output and table/index sizes |
| `app/` | Flask app: `app.py`, `templates/`, `static/style.css` |

## Load the database

Needs PostgreSQL 16 (`psql`) and an **empty** database.

```sh
export DATABASE_URL="postgresql://USER:PASSWORD@HOST:5432/DBNAME"

cd PharmaTrail_Database_Package                      # the team's package (unzipped)
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f schema.sql
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f load_data.psql
cd ..
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f database/app_setup.sql   # indexes, views, roles, curators, import_run
```

Expected counts: provider and partd_provider_year 103,255; drug 2,545; partd_provider_drug_year 1,826,785;
manufacturer 1,330; payment 972,533; recipient_match 50,047 (49,479 approved by shared NPI, 568 pending);
payment_product 708,208. About 572 MB with indexes, so the host needs more than the course's 256 MB suggestion.

Two things `app_setup.sql` adds for the team package:
- **`import_run`**: the package has no import runs, so the script records one per source release (rows
  in the file and rows loaded). The elapsed time is unknown, so it is left empty.
- **Product links**: every `payment_product` row is `pending`, because no brand review is done. The viewer
  shows every link that is not `rejected`, and the app describes it as an automatic match on the product name.

**On a hosted database**, change the two role passwords in `app_setup.sql` before running it
(`viewer-local-only`, `curator-local-only`). Some hosts do not allow `CREATE ROLE`. In that case create
the two roles in the host's dashboard first, and the script will skip creating them.

### Curator queue
The 568 pending profiles are of two kinds:
- **388** whose payment record carries an NPI from our Part D data, but whose last name differs from Part D
  (often a name change). The queue shows the proposed physician, and the review page pre-fills the NPI.
- **180** with no NPI at all. The review page suggests cohort physicians with the same last name.

### Backup: rebuild from the raw CMS files
`python3 database/build_exports.py` writes `database/exports/*.csv`. Load them with `database/load.psql`
instead of the package's `load_data.psql`. The counts differ slightly from the team package. For example,
this build sends only the 180 profiles that have no NPI to the review queue.

## Run the app locally

```sh
python3 -m pip install -r requirements.txt
python3 app/app.py            # http://127.0.0.1:5050  (stop: Ctrl+C, or pkill -f app/app.py)
```

Settings (environment variables; the defaults point to a local `pharmatrail` database):

| Variable | Default |
|---|---|
| `VIEWER_DSN` | `dbname=pharmatrail user=pharmatrail_viewer password=viewer-local-only host=localhost` |
| `CURATOR_DSN` | `dbname=pharmatrail user=pharmatrail_curator password=curator-local-only host=localhost` |
| `SECRET_KEY` | random on each start (set it in production, or sign-ins reset when the app restarts) |

## Tests

```sh
pkill -f app/app.py                 # the suite copies the database, which needs no open connections
python3 tests/run_tests.py          # about 2 minutes; prints PASS/FAIL per requirement
```

103 checks, grouped by the class project requirements: data at scale, viewer features, query rules (checked
against independent SQL), access rules (app and database roles), curator writes and audit, page timings,
and deliverables. The suite runs on a throwaway copy (`pharmatrail_test`) and drops it at the end.

A rebuild from an empty database (schema, then `load_data.psql`, then `app_setup.sql`) took **46.5 s**:
0.1 s for the schema, 43.0 s to load and 3.5 s for indexes, views, roles and accounts.

## Test sign-ins (curators)

| Email | Password |
|---|---|
| anmol@pharmatrail.test | trail-anmol-24 |
| arun@pharmatrail.test | trail-arun-24 |
| aryan@pharmatrail.test | trail-aryan-24 |
| swayam@pharmatrail.test | trail-swayam-24 |

Passwords are stored only as bcrypt hashes (`pgcrypto`). Viewers need no account.

## Demo path

1. Search **Steven Zukerman**, NJ, then choose **This is them**.
2. Pick **Eliquis**. You see 153.65 claims per 1,000 against a peer median of 136.67 (n = 73),
   $5,146.71 from 7 companies, and $4,365.86 in payments that name Eliquis.
3. Open **Evidence and sources** to see the CMS record IDs.
4. Sign in as a curator and open the **Review queue** (568 pending profiles; 388 come with a proposed NPI). Approve or reject one with an
   evidence note, then check the **Audit log** and **Imports** pages.

## Security model
- **Viewer** pages use the `pharmatrail_viewer` role in a read-only session. It can read only the published
  Part D tables, `source_release` and the `v_public_*` views, which contain approved matches only.
  It cannot read raw `payment`, `recipient_match` or any curator table.
- **Curator** pages require a server-side session. The `pharmatrail_curator` role has no UPDATE or INSERT
  rights. Its only write path is `curator_decide_match()`, which updates the match and inserts the
  `review_audit` row in one transaction. `review_audit` rejects UPDATE, DELETE and TRUNCATE through a trigger.
- Forms carry a CSRF token. Password checks run inside the database (`curator_login()`), so the app never
  reads password hashes.

## Display rules (enforced in queries.sql and the templates)
- Payments appear only for approved recipient matches. Otherwise the page shows "Unavailable", never $0.
- Claim rate = drug claims ÷ `partd_provider_year.total_claims` × 1,000.
- The peer median (same drug, 2024 specialty and state) is withheld when fewer than 10 peers qualify.
- Payments are grouped by the company that made them. Each payment counts once, even when it names
  several products.

## Deploy (Neon database + Render web app)

**1. Database on Neon (free tier, 1 GB).** Create a project (Postgres 16). Copy the **direct** owner connection
string (not the `-pooler` one) into a file named `.neon_url` in the project folder, then run:

```sh
bash database/deploy_neon.sh
```

The script refuses a database that already has tables. It creates the two app roles with random passwords,
loads schema + data + app setup (about 45 s locally, longer over the network), and writes the app's two
connection strings to `.neon_app_secrets`. These use Neon's pooled endpoint. `.neon_url` and
`.neon_app_secrets` are git-ignored and must never be committed.

**2. Web app on Render (free).** Push this folder to a GitHub repo (the `.gitignore` leaves out the raw data and
the secrets). In Render choose **New + → Blueprint**, pick the repo, and paste `VIEWER_DSN` and `CURATOR_DSN` from
`.neon_app_secrets` when asked. `render.yaml` sets up the build, the start command
(`gunicorn --chdir app -w 2 -b 0.0.0.0:$PORT app:app`) and a generated `SECRET_KEY`.

Free Render services sleep after 15 minutes idle, so the first click can take 30–60 s. Neon also suspends when
idle. The app throws away connections the database has closed and reconnects, so the first request after a
pause still works.
