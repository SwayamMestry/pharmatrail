# Query benchmark

PostgreSQL 16.16 (Homebrew) on aarch64-apple-darwin25.6.0. Median of 5 runs of EXPLAIN (ANALYZE, BUFFERS) per query, warm cache. Sample inputs are in database/benchmark.py.

| Query | No app indexes (ms) | With indexes (ms) | Speed-up | Buffers hit/read after | Scans after |
|---|---:|---:|---:|---|---|
| V1_search_providers | 19.94 | 0.16 | 121.6x | 259/0 | Bitmap Heap provider, Bitmap Index, Index partd_provider_year |
| V2_provider_drugs | 0.16 | 0.15 | 1.0x | 53/0 | Index partd_provider_drug_year, Seq drug |
| V3_provider_profile | 0.01 | 0.01 | 1.0x | 8/0 | Index partd_provider_year, Index provider |
| V3b_drug | 0.00 | 0.00 | 1.0x | 3/0 | Index drug |
| V4_claim_rate | 0.01 | 0.01 | 1.0x | 8/0 | Index partd_provider_drug_year, Index partd_provider_year |
| V5_peer_median | 6.38 | 0.28 | 22.4x | 391/0 | Index partd_provider_drug_year, Index partd_provider_year |
| V6_payment_identity | 3.00 | 0.01 | 499.5x | 4/0 | Index recipient_match |
| V7_payments_by_company | 40.55 | 1.99 | 20.4x | 1517/0 | Bitmap Heap payment, Bitmap Heap payment_product, Bitmap Index, Index manufacturer, Index recipient_match |
| V8_drug_named_payments | 34.72 | 0.15 | 236.2x | 591/0 | Bitmap Heap payment, Bitmap Index, Index payment_product, Index recipient_match |
| V9_payment_records | 34.48 | 0.21 | 160.4x | 990/0 | Bitmap Heap payment, Bitmap Index, Index manufacturer, Index payment_product, Index recipient_match |
| V10_sources | 0.00 | 0.00 | 1.5x | 1/0 | Seq source_release |
| C1_pending_queue | 35.89 | 36.05 | 1.0x | 5231/15997 | Seq payment, Seq provider, Seq recipient_match |
| C3_candidate_npis | 18.06 | 0.17 | 109.5x | 37/0 | Bitmap Heap provider, Bitmap Index |
| C5_audit_log | 0.01 | 0.01 | 1.2x | 2/0 | Seq curator_user, Seq review_audit |
| C6_import_runs | 0.01 | 0.01 | 1.1x | 2/0 | Seq import_error, Seq import_run, Seq source_release |
| C7_match_summary | 4.89 | 4.94 | 1.0x | 1048/0 | Seq recipient_match |

Scans before indexes:

- V1_search_providers: Index partd_provider_year, Seq provider
- V2_provider_drugs: Index partd_provider_drug_year, Seq drug
- V3_provider_profile: Index partd_provider_year, Index provider
- V3b_drug: Index drug
- V4_claim_rate: Index partd_provider_drug_year, Index partd_provider_year
- V5_peer_median: Index partd_provider_drug_year, Index partd_provider_year, Seq partd_provider_year
- V6_payment_identity: Seq recipient_match
- V7_payments_by_company: Index manufacturer, Seq payment, Seq payment_product, Seq recipient_match
- V8_drug_named_payments: Index payment_product, Seq payment, Seq recipient_match
- V9_payment_records: Index manufacturer, Index payment_product, Seq payment, Seq recipient_match
- V10_sources: Seq source_release
- C1_pending_queue: Seq payment, Seq provider, Seq recipient_match
- C3_candidate_npis: Seq provider
- C5_audit_log: Seq curator_user, Seq review_audit
- C6_import_runs: Seq import_error, Seq import_run, Seq source_release
- C7_match_summary: Seq recipient_match

## Sizes (database total 572 MB)

| Table | Data | Indexes | Total | Rows (estimate) |
|---|---:|---:|---:|---:|
| partd_provider_drug_year | 135 MB | 99 MB | 234 MB | 1,826,785 |
| payment | 149 MB | 65 MB | 214 MB | 972,533 |
| payment_product | 43 MB | 26 MB | 69 MB | 708,208 |
| provider | 8928 kB | 8368 kB | 17 MB | 103,255 |
| partd_provider_year | 8928 kB | 7904 kB | 16 MB | 103,255 |
| recipient_match | 8416 kB | 3232 kB | 11 MB | 50,047 |
| drug | 416 kB | 224 kB | 640 kB | 2,545 |
| manufacturer | 192 kB | 104 kB | 296 kB | 1,330 |
| curator_user | 16 kB | 32 kB | 48 kB | 4 |
| source_release | 16 kB | 32 kB | 48 kB | 3 |
| review_audit | 16 kB | 16 kB | 32 kB | 2 |
| import_run | 16 kB | 16 kB | 32 kB | 3 |
| drug_alias | 8192 bytes | 16 kB | 24 kB | 0 |
| drug_company_map | 8192 bytes | 16 kB | 24 kB | 0 |
| fda_drug_label | 8192 bytes | 8192 bytes | 16 kB | 0 |
| import_error | 8192 bytes | 8192 bytes | 16 kB | 0 |
| provider_taxonomy | 8192 bytes | 8192 bytes | 16 kB | 0 |

App indexes:

| Index | Size |
|---|---:|
| ppdy_peer | 13 MB |
| payment_profile | 7568 kB |
| provider_name_trgm | 5168 kB |
| payment_product_drug | 4896 kB |
| ppy_peer_group | 4704 kB |
| rmatch_npi | 1536 kB |
| rmatch_pending | 32 kB |
