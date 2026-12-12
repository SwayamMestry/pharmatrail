# PharmaTrail | Group 10: Final project page

**Live app:** https://pharmatrail.onrender.com
**Code:** https://github.com/SwayamMestry/pharmatrail

**Sign-ins**
- Public viewer: no sign-in needed.
- Curators: `anmol@pharmatrail.test` / `trail-anmol-24`. Same pattern for `arun`, `aryan` and `swayam`.

The app runs on a free server that sleeps after 15 minutes idle, so the first visit can take up to a minute.

---

## Value proposition

Medicare publishes what each doctor prescribes (Part D). Drug makers must report what they pay each doctor (Open Payments). The two datasets share no identifier, so patients, reporters and researchers can't see both at once.

PharmaTrail links them for every Part D prescriber in New Jersey and New York (2024). Pick a doctor and a drug, and you see:
- the doctor's claim rate for that drug against same-specialty, same-state peers;
- the payments the doctor received, grouped by company;
- the share of those payments that name that drug.

It shows association, never wrongdoing. Each result ends with a fair question a patient could ask their clinician.

## Working with the data

- **Sources.** We used three 2024 CMS releases:
  - Part D Prescribers by Provider
  - Part D Prescribers by Provider and Drug
  - Open Payments General Payments

  Each release is stored in `source_release` with its hash, so every row traces back to its file.
- **Cohort.**
  - **Prescribers.** We kept individual NJ/NY prescribers after nine specialty exclusions.
  - **Claims.** Part D does not publish drug rows with fewer than 11 claims. So the claim rate always divides by the prescriber's published annual total from `partd_provider_year`, never by a sum of drug rows.
- **Linking payments to prescribers.**
  - **Matching rule.** Each Open Payments recipient profile is linked to an NPI when the NPI is in our cohort and the normalized surname agrees. This approved 49,479 of 50,047 profiles.
  - **Pending profiles.** The other 568 stay pending for a human curator: 180 have no NPI, and 388 have a surname discrepancy.
  - **Visibility.** Public pages show payments only for approved links.
- **Linking payments to drugs.** Each payment's five product slots become deduplicated rows in `payment_product` (708,208 links).
  - A payment can name several drugs, so the app counts each payment once per result.
  - Problem dates and unmatched product names go to separate log files instead of being dropped silently.
- **Rules every screen follows.**
  - Payments show only for approved matches.
  - The claim rate comes from the published total.
  - The peer median is hidden under 10 peers.
  - Missing or unmatched data says "unavailable", never zero.
- **Schema.** 17 tables with keys, constraints and an append-only audit trigger. The tables for drug-company maps, taxonomy, FDA labels and aliases are reserved and empty in this release.

## Behavior at scale

**Size.** 3,767,961 rows loaded from CSV. The largest table, `partd_provider_drug_year`, has 1,826,785 rows. The database is 571.57 MiB locally after indexing and 570 MB on Neon.

**Load time.** One re-runnable command, `python setup_local.py`, rebuilds everything in 85.2 s locally, 81.2 s of which is the CSV load. Our hosted load on Neon took 72 s.

**Query timings.** Median of five runs after one warm-up, on the full dataset. "Before" has only the primary and unique key indexes; "after" adds the seven application indexes.

| Application query | Before | After | Speed-up |
|---|---|---|---|
| Physician search (NJ) | 42.01 ms | 0.137 ms | 306.6× |
| Eliquis peer median | 22.23 ms | 0.584 ms | 38.1× |
| Payments by company | 142.19 ms | 7.62 ms | 18.7× |
| Curator queue (568 rows) | 200.59 ms | 121.83 ms | 1.6× |

**What the plans show** (EXPLAIN ANALYZE, BUFFERS; all plans are in `evidence/`):
- **Physician search:** switches from a full scan of `provider` to the `provider_name_trgm` trigram index.
- **Peer median:** uses `ppy_peer_group` to find same-year, same-state, same-specialty peers. It then fetches their drug rows by primary key.
- **Payments by company:** uses `rmatch_npi`, `payment_profile` and `payment_product_drug` instead of scanning three tables.
- **Curator queue:** totals payments across all 568 pending profiles, so both runs scan. It ran faster, but the plans don't show that the indexes caused it.

## Engineering difficulties

- **One thing that didn't work: the first search query ignored its index.** We matched multi-word names with `full_name ILIKE ALL (array of words)`. PostgreSQL can't use a trigram index for that form, so every search scanned all 103,255 prescribers. We fixed it by adding one plain `ILIKE` on the longest word, which lets the index narrow the candidates first.
- **Every product link in the team data was still "pending".** No link had been manually approved, so a strict "approved only" rule would have hidden every drug-named payment. The public view shows links that are not rejected, and the README documents this rule.
- **Two record-linkage problems.** Names in Open Payments don't match Part D exactly. Strict rules left 568 uncertain profiles, which we turned into a curator queue rather than guessing. Every decision needs a note and writes an audit row in the same transaction.
- **Hosting.** Neon closes idle connections, which broke the first requests after a quiet period. The app now discards broken connections. It retries reads once, and retries a write only if the write never started, so a decision is never applied twice.
- **Security found during testing.** A form check accepted an empty token when a fresh session had none. The final code refuses that, and a test covers it.

## Sustainability

- **Cost.** It runs on free tiers: Neon (570 MB of the 1 GB free) and Render's free web service. The only cost of staying free is the cold start after 15 idle minutes.
- **Refreshing the data.** Each yearly CMS release becomes a new `source_release` and `import_run`. Scripts rebuild the CSV exports from the national files (`build_partd.py`, `build_payments.py`), and `setup_local.py` reloads everything in about 85 s.
- **Safety in operation.**
  - The public role is read-only.
  - Curators can change data only through one audited function.
  - The audit log rejects edits and deletes.
  - Secrets live only in environment variables.
- **Checks.** 104 acceptance checks (`tests/run_tests.py`) and 9 app tests (`tests/check_app.py`) re-verify the data rules, access control and performance after any change.

## Given more time

- Fill the reserved tables: drug-to-company mapping, specialty taxonomy, FDA labels and brand aliases. Then a payment could be tied to the drug's actual maker, not only to drugs it names.
- Add a manual review step for product links, so the public view can show approved links instead of all links not rejected.
- Extend beyond NJ/NY and 2024, and compare across years.
- Give curators bulk tools and a built-in NPPES registry lookup for the pending queue.
- Handle missing ownership indicators separately from a reported "no".
- Move to a paid tier to remove the cold start.
