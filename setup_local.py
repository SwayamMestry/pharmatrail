"""Build a dedicated, empty local PostgreSQL database from the supplied exports.

Run from the root. This never replaces a schema, an existing role password,
or a previous configuration. Use a fresh PostgreSQL cluster for another run.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import time

import psycopg2
from psycopg2.extensions import make_dsn, parse_dsn

from database.benchmark import compare, measure

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
private = ROOT / ".local.json"
out = ROOT / "local_results"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", action="store_true", help="also compare plans before/after the seven indexes")
    args = parser.parse_args()
    owner = os.environ.get("DATABASE_URL")
    if not owner:
        parser.error("Set DATABASE_URL to a dedicated empty local database.")
    params = parse_dsn(owner)
    if params.get("host", "") not in {"127.0.0.1", "localhost", "::1"} or "hostaddr" in params or "service" in params:
        parser.error("This setup is for a local TCP database only. See README.md for hosted setup.")
    if private.exists() or out.exists():
        parser.error("Use a fresh extracted folder without .local.json or local_results/.")
    if not Path("exports_openpayments/payment.csv").exists():
        parser.error("Build the payment exports first or use the full archive.")
    conn = psycopg2.connect(owner)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM pg_tables WHERE schemaname='public'")
            if cur.fetchone()[0]:
                parser.error("Use an empty public schema.")
            cur.execute("SELECT count(*) FROM pg_roles WHERE rolname IN ('pharmatrail_viewer','pharmatrail_curator')")
            if cur.fetchone()[0]:
                parser.error("Use a separate PostgreSQL cluster without existing PharmaTrail roles.")
            cur.execute("SELECT current_database(), current_setting('server_version')")
            db, version = cur.fetchone()
    finally:
        conn.close()

    env = os.environ.copy()
    # psql treats PGDATABASE literally when inherited from the environment.
    # Pass separate settings so the owner password stays out of process arguments.
    env["PGDATABASE"] = db
    for key in ("host", "port", "user", "password", "sslmode"):
        if key in params:
            env["PG" + key.upper()] = params[key]
    env.update(VIEWER_DB_PASSWORD=secrets.token_urlsafe(28),
               CURATOR_DB_PASSWORD=secrets.token_urlsafe(28),
               DEMO_PASSWORD=secrets.token_urlsafe(15))
    settings = {"SECRET_KEY": secrets.token_hex(32), "DEMO_PASSWORD": env["DEMO_PASSWORD"]}
    for role in ["VIEWER", "CURATOR"]:
        settings[role + "_DSN"] = make_dsn(
            dbname=db, host=params["host"], port=params.get("port", os.getenv("PGPORT","5432")),
            user="pharmatrail_" + role.lower(), password=env[role + "_DB_PASSWORD"])
    out.mkdir()
    with os.fdopen(os.open(private, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as fp:
        json.dump(settings, fp, indent=2)
    times = {}

    def run(file, report, *extra):
        print(file, flush=True)
        start = time.perf_counter()
        with (out / report).open("w") as fp:
            subprocess.run(["psql", "-X", "-v", "ON_ERROR_STOP=1", *extra, "-f", file],
                           env=env, stdout=fp, check=True)
        times[file] = round(time.perf_counter() - start, 3)

    run("schema.sql", "schema.txt")
    run("database_load/load_data.psql", "load.txt")
    run("database/app_setup.sql", "app_setup.txt", "-v", "defer_indexes=1")
    if args.benchmark:
        baseline = measure(settings, out, "before")
    run("database/indexes.sql", "indexes.txt")
    total = round(sum(times.values()), 3)
    (out / "setup_times.json").write_text(json.dumps(
        {"postgresql": version, "seconds": times, "setup_seconds": total,
         "scope": "Wall time for the four psql commands. Excludes CSV preparation, query benchmarks and final report."},
        indent=2) + "\n")
    if args.benchmark:
        compare(baseline, measure(settings, out, "after"), out)
    run("database/PharmaTrail_database_report.psql", "storage.txt")
    print("Setup complete. See local_results/. The local demo password is in .local.json.")


if __name__ == "__main__":
    main()
