#!/usr/bin/env bash
# Load the full PharmaTrail database into an EMPTY Neon (or any hosted) Postgres database.
#
# Usage, from the project folder:
#   1. Put the Neon *owner* connection string (direct, not "-pooler") in a file named .neon_url
#      e.g. postgresql://neondb_owner:...@ep-xxx.us-east-2.aws.neon.tech/neondb?sslmode=require
#   2. bash database/deploy_neon.sh
#
# It creates the two app roles with strong random passwords, loads schema + data + app setup,
# and writes the two app connection strings (pooled endpoint) to .neon_app_secrets for the web host.
# .neon_url and .neon_app_secrets are git-ignored. Nothing secret is printed.
set -euo pipefail
cd "$(dirname "$0")/.."
PSQL="${PSQL:-/opt/homebrew/opt/postgresql@16/bin/psql}"
URL="$(tr -d '[:space:]' < .neon_url)"
[ -n "$URL" ] || { echo "empty .neon_url"; exit 1; }

echo "Checking the target database is empty..."
n=$("$PSQL" "$URL" -tAc "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
[ "$n" = "0" ] || { echo "Target has $n tables in public; use an empty database."; exit 1; }

VPW=$(python3 -c "import secrets; print(secrets.token_urlsafe(24))")
CPW=$(python3 -c "import secrets; print(secrets.token_urlsafe(24))")
echo "Creating app roles..."
"$PSQL" "$URL" -q -v ON_ERROR_STOP=1 -v vpw="$VPW" -v cpw="$CPW" <<'SQL'
SELECT format('CREATE ROLE pharmatrail_viewer LOGIN PASSWORD %L', :'vpw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pharmatrail_viewer') \gexec
SELECT format('CREATE ROLE pharmatrail_curator LOGIN PASSWORD %L', :'cpw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pharmatrail_curator') \gexec
SELECT format('ALTER ROLE pharmatrail_viewer PASSWORD %L', :'vpw') \gexec
SELECT format('ALTER ROLE pharmatrail_curator PASSWORD %L', :'cpw') \gexec
SQL

start=$(date +%s)
echo "Loading schema..."
(cd PharmaTrail_Database_Package && "$PSQL" "$URL" -q -v ON_ERROR_STOP=1 -f schema.sql)
echo "Loading data (uploads about 200 MB; a few minutes)..."
(cd PharmaTrail_Database_Package && "$PSQL" "$URL" -v ON_ERROR_STOP=1 -f load_data.psql | sed -n '/table_name/,/rows)/p')
echo "Indexes, views, roles' grants, curator accounts, import runs..."
"$PSQL" "$URL" -q -v ON_ERROR_STOP=1 -f database/app_setup.sql 2>&1 | grep -v NOTICE || true
echo "Loaded in $(( $(date +%s) - start )) s. Size: $("$PSQL" "$URL" -tAc "SELECT pg_size_pretty(pg_database_size(current_database()))")"

# App connection strings use Neon's pooled endpoint (host with -pooler)
python3 - "$URL" "$VPW" "$CPW" <<'PY'
import sys, urllib.parse as u
url, vpw, cpw = sys.argv[1:]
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
open(".neon_app_secrets", "w").write(
    f"VIEWER_DSN={dsn('pharmatrail_viewer', vpw)}\nCURATOR_DSN={dsn('pharmatrail_curator', cpw)}\n")
print("Wrote .neon_app_secrets (VIEWER_DSN, CURATOR_DSN) — paste these into the web host's environment settings.")
PY
