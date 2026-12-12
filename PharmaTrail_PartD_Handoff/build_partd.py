"""Build the 2024 NJ/NY Part D handoff from CMS's two national CSV files."""
from argparse import ArgumentParser
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import duckdb

parser=ArgumentParser()
parser.add_argument('--provider',required=True,type=Path)
parser.add_argument('--detail',required=True,type=Path)
parser.add_argument('--output',required=True,type=Path)
parser.add_argument('--retrieved-date',required=True,help='Actual date both source files were downloaded, YYYY-MM-DD')
args=parser.parse_args()
out=args.output
out.mkdir(parents=True,exist_ok=True)
if any(out.glob('*.csv')): raise SystemExit('Use a new output directory so an older export stays intact.')
db=duckdb.connect()
db.execute("SET threads = 4")
db.execute("SET memory_limit = '1GB'")
db.execute("SET preserve_insertion_order=false")
def scalar(sql): return db.execute(sql).fetchone()[0]
def save(table,order):
    db.execute(f"COPY (SELECT * FROM {table} ORDER BY {order}) TO ? (HEADER,FORMAT CSV)",[str(out/(table+'.csv'))])
def digest(path):
    with path.open('rb') as file: return hashlib.file_digest(file,'sha256').hexdigest()
non_physicians=('Nurse Practitioner','Physician Assistant','Pharmacist','Certified Nurse Midwife','Certified Clinical Nurse Specialist','Registered Nurse','Certified Registered Nurse Anesthetist (CRNA)','Midwife','Licensed Practical Nurse')
db.execute("""CREATE TEMP TABLE totals AS SELECT trim(Prscrbr_NPI) AS npi,
    concat_ws(' ',nullif(trim(Prscrbr_First_Name),''),nullif(trim(Prscrbr_MI),''),nullif(trim(Prscrbr_Last_Org_Name),'')) AS full_name,
    upper(trim(Prscrbr_State_Abrvtn)) AS state,trim(Prscrbr_Type) AS specialty,
    trim(Prscrbr_Ent_Cd) AS entity, cast(replace(Tot_Clms,',','') as BIGINT) AS total_claims
    FROM read_csv(?,all_varchar=true,header=true)""",[str(args.provider)])
db.execute("CREATE TEMP TABLE cohort AS SELECT * FROM totals WHERE state IN ('NJ','NY') AND entity='I' AND specialty NOT IN (SELECT unnest(?))",[list(non_physicians)])
db.execute("""CREATE TEMP TABLE provider AS SELECT npi,full_name,state,specialty,CAST(NULL AS INTEGER) AS nppes_release_id,CAST(NULL AS VARCHAR) AS match_note FROM cohort""")
db.execute("""CREATE TEMP TABLE partd_provider_year AS SELECT npi,2024 AS program_year,total_claims,state AS state_2024,specialty AS specialty_2024,2 AS source_release_id FROM cohort""")
db.execute("""CREATE TEMP TABLE detail AS SELECT trim(d.Prscrbr_NPI) AS npi,trim(d.Brnd_Name) AS brand_name,trim(d.Gnrc_Name) AS generic_name,
    cast(replace(d.Tot_Clms,',','') AS BIGINT) AS claim_count,cast(replace(d.Tot_Drug_Cst,',','') AS DECIMAL(16,2)) AS total_drug_cost
    FROM read_csv(?,all_varchar=true,header=true) d SEMI JOIN cohort c ON trim(d.Prscrbr_NPI)=c.npi""",[str(args.detail)])
db.execute("""CREATE TEMP TABLE drug AS SELECT row_number() OVER(ORDER BY brand_name,generic_name) AS drug_id,brand_name||'|'||generic_name AS source_drug_key,
    brand_name,generic_name, false AS is_supported_brand FROM (SELECT DISTINCT brand_name,generic_name FROM detail)""")
db.execute("""CREATE TEMP TABLE partd_provider_drug_year AS SELECT d.npi,k.drug_id,2024 AS program_year,d.claim_count,d.total_drug_cost,3 AS source_release_id FROM detail d JOIN drug k USING(brand_name,generic_name)""")
db.execute("""CREATE TEMP TABLE drug_alias(alias_id INTEGER,drug_id INTEGER,source_name VARCHAR,alias_text VARCHAR,source_release_id INTEGER)""")
checks={
 'duplicate_provider_ids':"SELECT count(*)-count(DISTINCT npi) FROM provider",
 'invalid_npis':"SELECT count(*) FROM provider WHERE npi IS NULL OR NOT regexp_full_match(npi,'[0-9]{10}')",
 'duplicate_drug_keys':"SELECT count(*)-count(DISTINCT source_drug_key) FROM drug",
 'duplicate_fact_keys':"SELECT count(*)-count(DISTINCT (npi,drug_id,program_year)) FROM partd_provider_drug_year",
 'missing_fk':"SELECT count(*) FROM partd_provider_drug_year f LEFT JOIN provider p USING(npi) LEFT JOIN drug d USING(drug_id) WHERE p.npi IS NULL OR d.drug_id IS NULL",
 'lost_joins':"SELECT (SELECT count(*) FROM detail)-(SELECT count(*) FROM partd_provider_drug_year)",
 'invalid_detail_values':"SELECT count(*) FROM partd_provider_drug_year WHERE claim_count<11 OR claim_count IS NULL OR total_drug_cost IS NULL",
 'invalid_provider_total':"SELECT count(*) FROM cohort WHERE total_claims<11 OR total_claims IS NULL",
 'drug_claims_exceed_all_drug_total':"SELECT count(*) FROM partd_provider_drug_year f JOIN cohort c USING(npi) WHERE f.claim_count>c.total_claims"}
results={k:scalar(q) for k,q in checks.items()}
if any(results.values()): raise ValueError(results)
tables={'provider':'npi','partd_provider_year':'npi','drug':'drug_id','partd_provider_drug_year':'npi,drug_id','drug_alias':'alias_id'}
for table,order in tables.items(): save(table,order)
counts={t:scalar('SELECT count(*) FROM '+t) for t in tables}
if counts['partd_provider_drug_year'] < 1000000: raise ValueError('Under the project minimum.')
urls=[
'https://data.cms.gov/sites/default/files/2026-08/373e45e5-33ec-452c-9302-a4bdbc203459/mup_dpr_ry26_p04_v20_dy24_npi.csv',
'https://data.cms.gov/sites/default/files/2026-05/0ae165f4-eb44-495d-8cac-67f4571b6b83/MUP_DPR_RY26_P04_V10_DY24_NPIBN.csv']
raw_detail_count=db.execute("SELECT count(*) FROM read_csv(?,all_varchar=true,header=true)",[str(args.detail)]).fetchone()[0]
sources=[]
for rid,path,url,n in zip([2,3],[args.provider,args.detail],urls,[scalar('SELECT count(*) FROM totals'),raw_detail_count]):
    sources.append({'source_release_id':rid,'source_file':url.split('/')[-1],'download_url':url,'retrieved_date':args.retrieved_date,'source_rows':n,'source_bytes':path.stat().st_size,'sha256':digest(path)})
audit={'generated_utc':datetime.now(timezone.utc).isoformat(),'source_releases':sources,'cohort':'NJ and NY individual providers, nine listed nonphysician types excluded',
 'scope_counts':counts,'validation_failure_counts':results,'minimum_drug_claims':scalar('SELECT min(claim_count) FROM detail'),
 'minimum_annual_claims':scalar('SELECT min(total_claims) FROM cohort'),'geography':db.execute("SELECT state,count(*) FROM cohort GROUP BY state ORDER BY state").fetchall(),
 'outside_scope':{'providers_outside_nj_ny_or_missing_state':scalar("SELECT count(*) FROM totals WHERE state IS NULL OR state NOT IN ('NJ','NY')"),'in_state_excluded_entity_or_specialty':scalar("SELECT (SELECT count(*) FROM totals WHERE state IN ('NJ','NY'))-(SELECT count(*) FROM cohort)"),'detail_rows_outside_cohort':raw_detail_count-counts['partd_provider_drug_year']},
 'export_sha256':{t:digest(out/(t+'.csv')) for t in tables}}
(out/'validation.json').write_text(json.dumps(audit,indent=2)+'\n')
print(json.dumps({k:audit[k] for k in ('scope_counts','validation_failure_counts','geography')},indent=2))
with (out/'source_release.csv').open('w',newline='') as file:
    writer=csv.writer(file)
    writer.writerow(['release_id','source_name','program_year','release_label','source_url','retrieved_at','sha256','row_count'])
    for src,path,name in zip(sources,[args.provider,args.detail],['CMS Part D by Provider','CMS Part D by Provider and Drug']):
        writer.writerow([src['source_release_id'],name,2024,src['source_file'],src['download_url'],datetime.fromtimestamp(path.stat().st_mtime,timezone.utc).isoformat(),src['sha256'],src['source_rows']])
