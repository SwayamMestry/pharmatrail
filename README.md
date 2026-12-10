# Loading the PharmaTrail database

You need `psql` and an **empty** PostgreSQL database. Run these from the **project folder**, not from `database_load/`.

```sh
export DATABASE_URL="postgresql://USER:PASSWORD@HOST:5432/DBNAME"   # your own values; don't commit them

psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f schema.sql
psql "$DATABASE_URL" -f database_load/load_data.psql
```

The load script covers your teammate's Part D files too, so don't also run their `load_partd.psql`.

If a file fails, nothing is loaded; fix the problem and run the second command again.

## Expected row counts

| Table | Rows |
|---|---|
| source_release | 3 |
| provider | 103,255 |
| drug | 2,545 |
| drug_alias | 0 |
| partd_provider_year | 103,255 |
| partd_provider_drug_year | 1,826,785 |
| manufacturer | 1,330 |
| payment | 972,533 |
| recipient_match | 50,047 |
| payment_product | 708,208 |

In a test on PostgreSQL 16 the database was 535 MB, before adding any query indexes.
