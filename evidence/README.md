# PharmaTrail database measurements

Group 10 · 2024 Medicare Part D and Open Payments · New Jersey and New York

This is a fresh local PostgreSQL 16.16 build with the bundled CSV exports. The measurements describe this rebuild. Hosted database size and latency can differ. The snapshot uses one generated local curator and no saved review decisions.

## Loading time

| Stage | Seconds |
|---|---:|
| `schema.sql` | 0.095 |
| `database_load/load_data.psql` | 81.176 |
| `database/app_setup.sql` | 0.293 |
| `database/indexes.sql` | 3.588 |
| **Total setup** | **85.152** |

The CSV load includes both datasets, transaction commit, planner statistics and the loader’s checks. Total setup adds schema creation, role and view setup, and query indexes. The measurement excludes national file downloads, CSV preparation, benchmark runs, tests and the final storage report. No separate timing was recorded for each input file.

## Table and index storage

The complete database occupied **599,333,911 bytes (571.57 MiB)**. PostgreSQL also stores system catalogs and other objects outside the tables below. All sizes in the tables are bytes. Table storage includes auxiliary storage such as TOAST.

| Table | Rows | Table bytes | Index bytes | Total bytes |
|---|---:|---:|---:|---:|
| `partd_provider_drug_year` | 1,826,785 | 141,746,176 | 103,800,832 | 245,547,008 |
| `payment` | 972,533 | 155,975,680 | 68,452,352 | 224,428,032 |
| `payment_product` | 708,208 | 45,129,728 | 27,353,088 | 72,482,816 |
| `partd_provider_year` | 103,255 | 9,142,272 | 8,093,696 | 17,235,968 |
| `provider` | 103,255 | 9,142,272 | 8,568,832 | 17,711,104 |
| `recipient_match` | 50,047 | 8,617,984 | 3,309,568 | 11,927,552 |
| `drug` | 2,545 | 425,984 | 229,376 | 655,360 |
| `manufacturer` | 1,330 | 196,608 | 106,496 | 303,104 |
| `import_run` | 3 | 16,384 | 16,384 | 32,768 |
| `source_release` | 3 | 16,384 | 32,768 | 49,152 |
| `curator_user` | 1 | 16,384 | 32,768 | 49,152 |
| `drug_alias` | 0 | 8,192 | 16,384 | 24,576 |
| `drug_company_map` | 0 | 8,192 | 16,384 | 24,576 |
| `fda_drug_label` | 0 | 8,192 | 8,192 | 16,384 |
| `import_error` | 0 | 8,192 | 8,192 | 16,384 |
| `provider_taxonomy` | 0 | 8,192 | 8,192 | 16,384 |
| `review_audit` | 0 | 8,192 | 8,192 | 16,384 |
| **Total** | 3,767,965 | 370,475,008 | 220,061,696 | 590,536,704 |

## Query performance

The baseline retains primary and unique key indexes. Both runs use the same database, application SQL, roles and parameters. The second run adds seven query indexes and refreshes planner statistics. Each query ran once to warm the cache, followed by five EXPLAIN (ANALYZE, BUFFERS) measurements. The values below are median database execution times in milliseconds and exclude planning, network transfer and page rendering.

| Query | Rows returned | Before (ms) | After (ms) | Before / after |
|---|---:|---:|---:|---:|
| Physician search in NJ | 1 | 42.01 | 0.137 | 306.64× |
| Eliquis peer median | 1 | 22.233 | 0.584 | 38.07× |
| Payments by company | 7 | 142.185 | 7.621 | 18.66× |
| Pending curator queue | 568 | 200.586 | 121.827 | 1.65× |

The viewer examples use Steven Zukerman in New Jersey and Eliquis (drug ID 700). A ratio above 1 means the indexed run was faster. Ratios describe the index set as a whole. PostgreSQL can choose different plans on other systems.

### Physician search in NJ

Before indexing, the plan used Seq Scan on `provider`, Index Scan on `partd_provider_year_pkey`. After indexing, it used Bitmap Heap Scan on `provider`, Bitmap Index Scan on `provider_name_trgm`, Index Scan on `partd_provider_year_pkey`.

### Eliquis peer median

Before indexing, the plan used Seq Scan on `partd_provider_year`, Index Scan on `partd_provider_year_pkey`, Index Scan on `partd_provider_drug_year_pkey`. After indexing, it used Index Scan on `partd_provider_year_pkey`, Index Scan on `ppy_peer_group`, Index Scan on `partd_provider_drug_year_pkey`.

### Payments by company

Before indexing, the plan used Seq Scan on `payment`, Seq Scan on `recipient_match`, Index Scan on `manufacturer_pkey`, Seq Scan on `payment_product`. After indexing, it used Bitmap Heap Scan on `payment_product`, Bitmap Index Scan on `payment_product_drug`, Index Scan on `rmatch_npi`, Bitmap Heap Scan on `payment`, Bitmap Index Scan on `payment_profile`, Index Scan on `manufacturer_pkey`.

### Pending curator queue

Before indexing, the plan used Seq Scan on `payment`, Seq Scan on `provider`, Seq Scan on `recipient_match`. After indexing, it used Seq Scan on `payment`, Seq Scan on `provider`, Seq Scan on `recipient_match`.

The evidence directory in the code archive contains the full JSON plans from the fifth run, all five execution times, the setup logs and the storage report.

## Individual indexes

These sizes are already included in the table totals above.

| Table | Index | Bytes |
|---|---|---:|
| `curator_user` | `curator_user_email_key` | 16,384 |
| `curator_user` | `curator_user_pkey` | 16,384 |
| `drug` | `drug_pkey` | 73,728 |
| `drug` | `drug_source_drug_key_key` | 155,648 |
| `drug_alias` | `drug_alias_drug_id_source_name_alias_text_key` | 8,192 |
| `drug_alias` | `drug_alias_pkey` | 8,192 |
| `drug_company_map` | `drug_company_map_drug_id_manufacturer_id_program_year_key` | 8,192 |
| `drug_company_map` | `drug_company_map_pkey` | 8,192 |
| `fda_drug_label` | `fda_drug_label_pkey` | 8,192 |
| `import_error` | `import_error_pkey` | 8,192 |
| `import_run` | `import_run_pkey` | 16,384 |
| `manufacturer` | `manufacturer_cms_company_id_key` | 57,344 |
| `manufacturer` | `manufacturer_pkey` | 49,152 |
| `partd_provider_drug_year` | `partd_provider_drug_year_pkey` | 90,693,632 |
| `partd_provider_drug_year` | `ppdy_peer` | 13,107,200 |
| `partd_provider_year` | `partd_provider_year_pkey` | 3,276,800 |
| `partd_provider_year` | `ppy_peer_group` | 4,816,896 |
| `payment` | `payment_pkey` | 21,864,448 |
| `payment` | `payment_profile` | 7,749,632 |
| `payment` | `payment_source_record_id_key` | 38,838,272 |
| `payment_product` | `payment_product_drug` | 5,013,504 |
| `payment_product` | `payment_product_pkey` | 22,339,584 |
| `provider` | `provider_name_trgm` | 5,292,032 |
| `provider` | `provider_pkey` | 3,276,800 |
| `provider_taxonomy` | `provider_taxonomy_pkey` | 8,192 |
| `recipient_match` | `recipient_match_pkey` | 1,703,936 |
| `recipient_match` | `rmatch_npi` | 1,572,864 |
| `recipient_match` | `rmatch_pending` | 32,768 |
| `review_audit` | `review_audit_pkey` | 8,192 |
| `source_release` | `source_release_pkey` | 16,384 |
| `source_release` | `source_release_source_name_release_label_key` | 16,384 |
