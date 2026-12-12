#!/usr/bin/env bash
# Load the full PharmaTrail database into an EMPTY Neon (or any hosted) Postgres database.
# This is how the live site's database was built.
#
# Usage, from the project folder (the CSV exports from PharmaTrail_Codebase.zip must be present):
#   1. Put the Neon *owner* connection string (direct, not "-pooler") in a file named .neon_url
#      e.g. postgresql://neondb_owner:...@ep-xxx.us-east-2.aws.neon.tech/neondb?sslmode=require
#   2. bash database/deploy_neon.sh
#
# It creates the two app roles with strong random passwords, loads schema + data + app setup
# (app_setup.sql also runs indexes.sql), and writes the app connection strings (pooled endpoint)
# and the generated demo curator password to .neon_app_secrets for the web host.
# .neon_url and .neon_app_secrets are git-ignored. Nothing secret is printed.
set -euo pipefail
cd "$(dirname "$0")/.."
PSQL="${PSQL:-psql}"
URL="$(tr -d '[:space:]' < .neon_url)"
[ -n "$URL" ] || { echo "empty .neon_url"; exit 1; }
[ -f exports_openpayments/payment.csv ] || { echo "CSV exports missing: unzip PharmaTrail_Codebase.zip first."; exit 1; }

echo "Checking the target database is empty..."
n=$("$PSQL" -X "$URL" -tAc "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
[ "$n" = "0" ] || { echo "Target has $n tables in public; use an empty database."; exit 1; }

# app_setup.sql reads these with \getenv; they never appear in a process argument list.
export VIEWER_DB_PASSWORD CURATOR_DB_PASSWORD DEMO_PASSWORD
VIEWER_DB_PASSWORD=$(python3 -c "import secrets; print(secrets.token_urlsafe(24))")
CURATOR_DB_PASSWORD=$(python3 -c "import secrets; print(secrets.token_urlsafe(24))")
DEMO_PASSWORD=$(python3 -c "import secrets; print(secrets.token_urlsafe(15))")

echo "Creating app roles..."
"$PSQL" -X "$URL" -q -v ON_ERROR_STOP=1 <<'SQL'
\getenv vpw VIEWER_DB_PASSWORD
\getenv cpw CURATOR_DB_PASSWORD
SELECT format('CREATE ROLE pharmatrail_viewer LOGIN PASSWORD %L', :'vpw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pharmatrail_viewer') \gexec
SELECT format('CREATE ROLE pharmatrail_curator LOGIN PASSWORD %L', :'cpw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pharmatrail_curator') \gexec
SELECT format('ALTER ROLE pharmatrail_viewer PASSWORD %L', :'vpw') \gexec
SELECT format('ALTER ROLE pharmatrail_curator PASSWORD %L', :'cpw') \gexec
SQL

start=$(date +%s)
echo "Loading schema..."
"$PSQL" -X "$URL" -q -v ON_ERROR_STOP=1 -f schema.sql
echo "Loading data (uploads about 200 MB; a few minutes)..."
"$PSQL" -X "$URL" -v ON_ERROR_STOP=1 -f database_load/load_data.psql | sed -n '/table_name/,/rows)/p'
echo "Views, grants, curator functions, demo account, import runs, indexes..."
"$PSQL" -X "$URL" -q -v ON_ERROR_STOP=1 -f database/app_setup.sql 2>&1 | grep -v NOTICE || true
echo "Loaded in $(( $(date +%s) - start )) s. Size: $("$PSQL" -X "$URL" -tAc "SELECT pg_size_pretty(pg_database_size(current_database()))")"

# App connection strings use Neon's pooled endpoint (host with -pooler)
python3 - "$URL" <<'PY'
import os, sys, urllib.parse as u
url = sys.argv[1]
vpw, cpw, demo = (os.environ[k] for k in ("VIEWER_DB_PASSWORD", "CURATOR_DB_PASSWORD", "DEMO_PASSWORD"))
p = u.urlsplit(url)
host = p.hostname
if host.endswith(".neon.tech") and "-pooler" not in host:   # only Neon has a -pooler twin
    first, rest = host.split(".", 1)
    host = f"{first}-pooler.{rest}"
if p.port:
    host = f"{host}:{p.port}"
q = p.query or "sslmode=require"
def dsn(user, pw):
    return f"postgresql://{user}:{u.quote(pw)}@{host}{p.path}?{q}"
fd = os.open(".neon_app_secrets", os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
with os.fdopen(fd, "w") as f:
    f.write(f"VIEWER_DSN={dsn('pharmatrail_viewer', vpw)}\nCURATOR_DSN={dsn('pharmatrail_curator', cpw)}\n"
            f"DEMO_PASSWORD={demo}\n")
print("Wrote .neon_app_secrets (VIEWER_DSN, CURATOR_DSN, DEMO_PASSWORD) — paste the DSNs into the web host's settings.")
PY
