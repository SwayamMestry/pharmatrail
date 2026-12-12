"""Run four of the application's actual reads using its own database roles."""
import json
from pathlib import Path
from statistics import median
import sys

import psycopg2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
from app import QUERIES

EXAMPLES = {
    "V1_search_providers": dict(patterns=["%Steven%", "%Zukerman%"], longest="%Zukerman%", state="NJ"),
    "V5_peer_median": dict(npi="1326015306", drug_id=700),
    "V7_payments_by_company": dict(npi="1326015306", drug_id=700),
    "C1_pending_queue": {},
}


def measure(settings, out, stage):
    """Warm up once, then save five execution times and one full plan per query."""
    results = {}
    for name, params in EXAMPLES.items():
        role = "VIEWER_DSN" if name.startswith("V") else "CURATOR_DSN"
        conn = psycopg2.connect(settings[role])
        conn.set_session(readonly=True)
        try:
            with conn.cursor() as cur:
                # All examples are fixed SELECT statements from queries.sql.
                sql = QUERIES[name]
                cur.execute(sql, params)
                rows = len(cur.fetchall())
                timings = []
                for _ in range(5):
                    cur.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql, params)
                    plan = cur.fetchone()[0][0]
                    timings.append(plan["Execution Time"])
                results[name] = {"rows": rows, "times_ms": timings, "median_ms": median(timings)}
                (out / f"{stage}_{name}.json").write_text(json.dumps(plan, indent=2) + "\n")
        finally:
            conn.close()
    (out / f"{stage}_timings.json").write_text(json.dumps(results, indent=2) + "\n")
    return results


def compare(before, after, out):
    rows = ["query,rows,baseline_median_ms,indexed_median_ms,baseline_over_indexed"]
    for name in EXAMPLES:
        a, b = before[name], after[name]
        if a["rows"] != b["rows"]:
            raise RuntimeError(f"Row counts changed during benchmark for {name}")
        rows.append(f'{name},{a["rows"]},{a["median_ms"]},{b["median_ms"]},'
                    f'{a["median_ms"]/b["median_ms"]:.2f}')
    (out / "comparison.csv").write_text("\n".join(rows) + "\n")
