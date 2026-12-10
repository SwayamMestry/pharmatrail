"""Time every app query with EXPLAIN (ANALYZE, BUFFERS), without and with the app indexes.

Usage (from the project folder, as a database owner; use a copy, since indexes are dropped):
    BENCH_DSN="dbname=pharmatrail_test" python3 database/benchmark.py

Writes database/benchmark_results.md: median execution time of 5 runs per query,
shared buffers read/hit, the plan's top scan types, and table and index sizes.
"""
import json
import os
import re
import statistics
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parent.parent
DSN = os.environ.get("BENCH_DSN", "dbname=pharmatrail_test")
RUNS = 5
OUT = ROOT / "database" / "benchmark_results.md"

text = (ROOT / "database" / "queries.sql").read_text()
QUERIES = {m.group(1): m.group(2).strip().rstrip(";")
           for m in re.finditer(r"^-- name: (\S+)\n(.*?)(?=^-- name:|\Z)", text, re.S | re.M)}
INDEXES = re.findall(r"^(CREATE INDEX IF NOT EXISTS (\w+) .*?;)",
                     (ROOT / "database" / "app_setup.sql").read_text(), re.M)

# Sample inputs: a NJ electrophysiologist and Eliquis (drug 700), a common name search,
# and the first pending recipient profile.
NPI, DRUG = "1326015306", 700
PARAMS = {
    "V1_search_providers": dict(patterns=["%john%", "%smith%"], longest="%smith%", state="NY"),
    "V2_provider_drugs": dict(npi=NPI),
    "V3_provider_profile": dict(npi=NPI),
    "V3b_drug": dict(drug_id=DRUG),
    "V4_claim_rate": dict(npi=NPI, drug_id=DRUG),
    "V5_peer_median": dict(npi=NPI, drug_id=DRUG),
    "V6_payment_identity": dict(npi=NPI),
    "V7_payments_by_company": dict(npi=NPI, drug_id=DRUG),
    "V8_drug_named_payments": dict(npi=NPI, drug_id=DRUG),
    "V9_payment_records": dict(npi=NPI, drug_id=DRUG),
    "V10_sources": {},
    "C1_pending_queue": {},
    "C3_candidate_npis": dict(first="PRAKASH", last="MASAND", state="NY"),
    "C5_audit_log": {},
    "C6_import_runs": {},
    "C7_match_summary": {},
}


def scans(plan, found=None):
    found = found if found is not None else []
    node = plan["Node Type"]
    if "Scan" in node:
        found.append(node.replace(" Scan", "") + (f" {plan['Relation Name']}" if "Relation Name" in plan else ""))
    for child in plan.get("Plans", []):
        scans(child, found)
    return found


def measure(cur):
    results = {}
    for name, params in PARAMS.items():
        times, plan = [], None
        for _ in range(RUNS):
            cur.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + QUERIES[name], params)
            out = cur.fetchone()[0][0]
            times.append(out["Execution Time"])
            plan = out["Plan"]
        results[name] = dict(ms=statistics.median(times), hit=plan.get("Shared Hit Blocks", 0),
                             read=plan.get("Shared Read Blocks", 0), scans=sorted(set(scans(plan))))
    return results


def main():
    conn = psycopg2.connect(DSN)
    conn.autocommit = True
    cur = conn.cursor()

    for _, idx in INDEXES:
        cur.execute(f"DROP INDEX IF EXISTS {idx}")
    cur.execute("ANALYZE")
    before = measure(cur)

    for create, _ in INDEXES:
        cur.execute(create)
    cur.execute("ANALYZE")
    after = measure(cur)

    cur.execute("""
        SELECT c.relname, pg_size_pretty(pg_table_size(c.oid)), pg_size_pretty(pg_indexes_size(c.oid)),
               pg_size_pretty(pg_total_relation_size(c.oid)), c.reltuples::bigint
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind = 'r'
        ORDER BY pg_total_relation_size(c.oid) DESC""")
    sizes = cur.fetchall()
    cur.execute("""SELECT indexrelname, pg_size_pretty(pg_relation_size(indexrelid)) FROM pg_stat_user_indexes
                   WHERE indexrelname = ANY(%s) ORDER BY pg_relation_size(indexrelid) DESC""",
                ([i for _, i in INDEXES],))
    idx_sizes = cur.fetchall()
    cur.execute("SELECT pg_size_pretty(pg_database_size(current_database())), version()")
    db_size, version = cur.fetchone()

    lines = ["# Query benchmark", "",
             f"{version.split(',')[0]}. Median of {RUNS} runs of EXPLAIN (ANALYZE, BUFFERS) per query, "
             "warm cache. Sample inputs are in database/benchmark.py.", "",
             "| Query | No app indexes (ms) | With indexes (ms) | Speed-up | Buffers hit/read after | Scans after |",
             "|---|---:|---:|---:|---|---|"]
    for name in PARAMS:
        b, a = before[name], after[name]
        speed = f"{b['ms'] / a['ms']:.1f}x" if a["ms"] > 0 else "-"
        lines.append(f"| {name} | {b['ms']:.2f} | {a['ms']:.2f} | {speed} | {a['hit']}/{a['read']} | {', '.join(a['scans'])} |")
    lines += ["", "Scans before indexes:", ""]
    for name in PARAMS:
        lines.append(f"- {name}: {', '.join(before[name]['scans'])}")
    lines += ["", f"## Sizes (database total {db_size})", "",
              "| Table | Data | Indexes | Total | Rows (estimate) |", "|---|---:|---:|---:|---:|"]
    lines += [f"| {r[0]} | {r[1]} | {r[2]} | {r[3]} | {r[4]:,} |" for r in sizes]
    lines += ["", "App indexes:", "", "| Index | Size |", "|---|---:|"]
    lines += [f"| {n} | {s} |" for n, s in idx_sizes]
    OUT.write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
