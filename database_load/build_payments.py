"""Build the team's Open Payments export using the notebook’s matching rules.

Run from the project root with Python 3.12. Read only the CMS General Payments
member of the specified release ZIP or the matching extracted CSV. Filter
in batches while keeping input order so payment IDs follow dataset.ipynb.
"""
from argparse import ArgumentParser
from pathlib import Path
from datetime import datetime, timezone
from contextlib import ExitStack
import hashlib
import zipfile

import pandas as pd

PATH = "OP_DTL_GNRL_PGYR2024_P06302026_06032026.csv"

PRODUCT_NAME = "Name_of_Drug_or_Biological_or_Device_or_Medical_Supply_{}"
PRODUCT_TYPE = "Indicate_Drug_or_Biological_or_Device_or_Medical_Supply_{}"

COLUMNS = [
    "Record_ID",
    "Program_Year",
    "Date_of_Payment",
    "Total_Amount_of_Payment_USDollars",
    "Number_of_Payments_Included_in_Total_Amount",
    "Nature_of_Payment_or_Transfer_of_Value",
    "Covered_Recipient_Type",
    "Covered_Recipient_Profile_ID",
    "Covered_Recipient_NPI",
    "Covered_Recipient_First_Name",
    "Covered_Recipient_Middle_Name",
    "Covered_Recipient_Last_Name",
    "Covered_Recipient_Specialty_1",
    "Recipient_City",
    "Recipient_State",
    "Applicable_Manufacturer_or_Applicable_GPO_Making_Payment_ID",
    "Applicable_Manufacturer_or_Applicable_GPO_Making_Payment_Name",
    "Physician_Ownership_Indicator",
    "Third_Party_Payment_Recipient_Indicator",
    "Dispute_Status_for_Publication",
    *[PRODUCT_NAME.format(i) for i in range(1, 6)],
    *[PRODUCT_TYPE.format(i) for i in range(1, 6)],
]

# Only columns that have a counterpart in the Part D files are renamed.
RENAME = {
    "Covered_Recipient_NPI": "Prscrbr_NPI",
    "Covered_Recipient_Last_Name": "Prscrbr_Last_Org_Name",
    "Covered_Recipient_First_Name": "Prscrbr_First_Name",
    "Recipient_City": "Prscrbr_City",
    "Recipient_State": "Prscrbr_State_Abrvtn",
    **{PRODUCT_NAME.format(i): f"Brnd_Name_{i}" for i in range(1, 6)},
}


# Compact dtypes so all rows fit in memory: text that repeats is stored as "category"
DTYPES = {column: "category" for column in COLUMNS}
DTYPES.update({
    "Record_ID": "int64",
    "Covered_Recipient_Profile_ID": "Int64",  # nullable: blank for teaching hospitals
    "Covered_Recipient_NPI": "Int64",
    "Total_Amount_of_Payment_USDollars": "float64",
    "Number_of_Payments_Included_in_Total_Amount": "Int64",
})


parser = ArgumentParser(description=__doc__)
parser.add_argument("source", type=Path, help="CMS ZIP or raw General Payments CSV")
parser.add_argument("--retrieved-at", help="ISO timestamp of original download with timezone")
args = parser.parse_args()
out = Path("exports_openpayments")
if any(out.glob("*.csv")):
    raise SystemExit("Use a clean copy or move the old exports_openpayments folder first.")
retrieved_at = datetime.fromisoformat(args.retrieved_at) if args.retrieved_at else datetime.fromtimestamp(
    args.source.stat().st_mtime, timezone.utc)
if not retrieved_at.tzinfo:
    parser.error("--retrieved-at requires a timezone")
provider = pd.read_csv("PharmaTrail_PartD_Handoff/exports/provider.csv", dtype="string")
parts = []
source_rows = 0
digest = hashlib.sha256()


class HashedReader:
    """Hash the original uncompressed bytes as the CSV parser consumes them."""
    def __init__(self, stream):
        self.stream = stream

    def read(self, size=-1):
        data = self.stream.read(size)
        digest.update(data)
        return data


with ExitStack() as stack:
    if args.source.suffix.lower() == ".zip":
        archive = stack.enter_context(zipfile.ZipFile(args.source))
        stream = stack.enter_context(archive.open(PATH))
    else:
        if args.source.name != PATH:
            parser.error("Use the pinned General Payments CSV filename " + PATH)
        stream = stack.enter_context(args.source.open("rb"))
    # Identifiers use string storage after normalization. Avoid a national
    # DataFrame in memory and preserve row order across batches.
    with pd.read_csv(HashedReader(stream), usecols=COLUMNS, dtype=DTYPES,
                     chunksize=250000) as batches:
        for batch in batches:
            source_rows += len(batch)
            eligible = batch["Covered_Recipient_Type"].eq("Covered Recipient Physician")
            in_scope = batch["Recipient_State"].isin(["NJ", "NY"]) | (
                batch["Covered_Recipient_NPI"].astype("string").isin(provider["npi"]))
            block = batch.loc[eligible & in_scope, COLUMNS].rename(columns=RENAME)
            block = block.drop(columns=["Covered_Recipient_Type"])
            for col in block.select_dtypes(include="category").columns:
                block[col] = block[col].astype("string")
            parts.append(block)
            if len(parts) % 8 == 0:
                print("Source rows scanned:", source_rows, flush=True)
if source_rows != 15498687:
    raise ValueError(f"Expected the pinned 2024 source with 15,498,687 rows, got {source_rows:,}")
op = pd.concat(parts, ignore_index=True)
del parts, batch, block
print("Retained before identity checks:", len(op), flush=True)


# Convert columns to the types used in schema.sql

# IDs are text, not numbers
op["Record_ID"] = op["Record_ID"].astype("string")
op["Covered_Recipient_Profile_ID"] = op["Covered_Recipient_Profile_ID"].astype("string")
op["Prscrbr_NPI"] = op["Prscrbr_NPI"].astype("string")

# Dates: save the ones that are not in 2024, then leave them empty
dates = pd.to_datetime(op["Date_of_Payment"], format="%m/%d/%Y", errors="coerce")
bad_dates = op.loc[dates.dt.year != 2024, ["Record_ID", "Date_of_Payment"]]
op["Date_of_Payment"] = dates.where(dates.dt.year == 2024)

# Yes/No to True/False
op["Physician_Ownership_Indicator"] = op["Physician_Ownership_Indicator"].isin(["Yes", True])
op["Dispute_Status_for_Publication"] = op["Dispute_Status_for_Publication"].isin(["Yes", True])

# Numbers
op["Program_Year"] = op["Program_Year"].astype("int16")
op["Total_Amount_of_Payment_USDollars"] = op["Total_Amount_of_Payment_USDollars"].round(2)

print("Dates left empty:", op["Date_of_Payment"].isna().sum())
print("Missing NPI:", op["Prscrbr_NPI"].isna().sum())


# Step 2: manufacturer table (one row per company, using its most common name)
COMPANY_ID = "Applicable_Manufacturer_or_Applicable_GPO_Making_Payment_ID"
COMPANY_NAME = "Applicable_Manufacturer_or_Applicable_GPO_Making_Payment_Name"

# Count each (ID, name) pair; the most common comes first
manufacturer = op[[COMPANY_ID, COMPANY_NAME]].astype("string").value_counts().reset_index()

# Keep the first (most common) name for each ID
manufacturer = manufacturer.drop_duplicates(COMPANY_ID)
manufacturer = manufacturer.sort_values(COMPANY_ID)

manufacturer = manufacturer.rename(columns={COMPANY_ID: "cms_company_id", COMPANY_NAME: "manufacturer_name"})
manufacturer = manufacturer[["cms_company_id", "manufacturer_name"]]
manufacturer["manufacturer_name"] = manufacturer["manufacturer_name"].str.strip()
manufacturer.insert(0, "manufacturer_id", range(1, len(manufacturer) + 1))

print("Companies:", len(manufacturer))



# Step 3: Creating Payments table

#Lookup table for the manufacturer
manufacturer_lookup = dict(zip(manufacturer['cms_company_id'], manufacturer['manufacturer_id']))

# Columns for Payments table
payment_cols = ['Record_ID', 'Covered_Recipient_Profile_ID', 'Prscrbr_NPI', 'Program_Year',
                'Date_of_Payment', 'Total_Amount_of_Payment_USDollars', 'Nature_of_Payment_or_Transfer_of_Value',
                'Number_of_Payments_Included_in_Total_Amount', 'Physician_Ownership_Indicator', 'Dispute_Status_for_Publication',
                'Third_Party_Payment_Recipient_Indicator', 'Applicable_Manufacturer_or_Applicable_GPO_Making_Payment_ID']

payment = op[payment_cols].copy()

# Rename schema
column_mapping = {
    "Record_ID": "source_record_id",
    "Covered_Recipient_Profile_ID": "recipient_profile_id",
    "Prscrbr_NPI": "recipient_npi",
    "Program_Year": "program_year",
    "Date_of_Payment": "payment_date",
    "Total_Amount_of_Payment_USDollars": "amount_usd",
    "Nature_of_Payment_or_Transfer_of_Value": "payment_category",
    "Number_of_Payments_Included_in_Total_Amount": "number_of_payments",
    "Physician_Ownership_Indicator": "physician_ownership",
    "Dispute_Status_for_Publication": "is_disputed",
    "Third_Party_Payment_Recipient_Indicator": "third_party_recipient",
}

payment = payment.rename(columns=column_mapping)

payment['manufacturer_id'] = (
    payment['Applicable_Manufacturer_or_Applicable_GPO_Making_Payment_ID']
    .astype("string")
    .map(manufacturer_lookup)
)

print(payment['manufacturer_id'].isna().sum())

payment = payment.drop(columns='Applicable_Manufacturer_or_Applicable_GPO_Making_Payment_ID')
payment['source_release_id'] = 1
payment.insert(0, "payment_id", range(1, len(payment) + 1))



# Step 4: Recipient Match table (one row per physician)

# Rows with an NPI sort last, so keep="last" keeps the NPI and the latest details
recipient_match = op.sort_values(["Prscrbr_NPI", "Date_of_Payment"], na_position="first")
recipient_match = recipient_match.drop_duplicates("Covered_Recipient_Profile_ID", keep="last")

match_columns = {
    "Covered_Recipient_Profile_ID": "recipient_profile_id",
    "Prscrbr_First_Name": "first_name",
    "Covered_Recipient_Middle_Name": "middle_name",
    "Prscrbr_Last_Org_Name": "last_name",
    "Prscrbr_City": "city",
    "Prscrbr_State_Abrvtn": "state",
    "Covered_Recipient_Specialty_1": "specialty",
    "Prscrbr_NPI": "matched_npi",
}
recipient_match = recipient_match[list(match_columns)].rename(columns=match_columns)

# approved = NPI is in Part D, pending = no NPI, unmatched = everyone else
no_npi = recipient_match["matched_npi"].isna()
in_partd = recipient_match["matched_npi"].isin(provider["npi"])

recipient_match["match_status"] = "unmatched"
recipient_match.loc[no_npi, "match_status"] = "pending"
recipient_match.loc[in_partd, "match_status"] = "approved"
recipient_match.loc[in_partd, "match_method"] = "shared NPI"
recipient_match.loc[~in_partd, "matched_npi"] = pd.NA

# These are filled in later by a curator
recipient_match["evidence_note"] = None
recipient_match["reviewed_by"] = None
recipient_match["reviewed_at"] = None

print(recipient_match.shape)
print(recipient_match["match_status"].value_counts())


# Step 5: Payment Product table (one row per payment and drug it names)

REVIEWED_BRANDS = []  # The app labels these as automatic product-name matches.

drug = pd.read_csv("PharmaTrail_PartD_Handoff/exports/drug.csv")
drug_alias = pd.read_csv("PharmaTrail_PartD_Handoff/exports/drug_alias.csv", dtype={"drug_id": "int64"})

# Put the five product columns under each other
slots = []
for i in range(1, 6):
    slot = op[["Record_ID", f"Brnd_Name_{i}", PRODUCT_TYPE.format(i)]].astype("string")
    slot.columns = ["source_record_id", "reported_product", "product_type"]
    slots.append(slot)
products = pd.concat(slots).dropna(subset=["reported_product"])

# Keep only drugs; note the ones with no type
untyped_products = products[products["product_type"].isna()]
products = products[products["product_type"].isin(["Drug", "Biological"])]

# Every name a drug can be matched by (brand names and aliases), in capitals
brand_names = drug[["drug_id", "brand_name"]].rename(columns={"brand_name": "name"})
alias_names = drug_alias[["drug_id", "alias_text"]].rename(columns={"alias_text": "name"})
drug_names = pd.concat([brand_names, alias_names])
drug_names["name"] = drug_names["name"].str.upper()
products["name"] = products["reported_product"].str.upper().str.strip()

# Match products to drugs, then to payment_id
matched = products.merge(drug_names, on="name")
matched = matched.merge(payment[["payment_id", "source_record_id"]], on="source_record_id")

payment_product = matched[["payment_id", "drug_id", "reported_product"]]
payment_product = payment_product.drop_duplicates(["payment_id", "drug_id"])
payment_product = payment_product.sort_values(["payment_id", "drug_id"])

reviewed_ids = drug.loc[drug["brand_name"].isin(REVIEWED_BRANDS), "drug_id"]
payment_product["match_status"] = "pending"
payment_product.loc[payment_product["drug_id"].isin(reviewed_ids), "match_status"] = "approved"

# Names that did not match any drug
unmatched_products = products.loc[~products["name"].isin(drug_names["name"]), "reported_product"].value_counts()

print(payment_product.shape)



# 1) Send approved matches with a different last name to a curator
partd_names = dict(zip(provider["npi"], provider["full_name"]))

def letters_only(text):
    """Capital letters only, so spaces, hyphens and dots don't count."""
    return "".join(character for character in str(text).upper() if character.isalpha())

name_differs = []
for last_name, npi, status in zip(recipient_match["last_name"], recipient_match["matched_npi"], recipient_match["match_status"]):
    name_differs.append(status == "approved" and letters_only(last_name) not in letters_only(partd_names[npi]))

recipient_match.loc[name_differs, "match_status"] = "pending"
recipient_match.loc[name_differs, "evidence_note"] = "last name differs from Part D"

# 2) Remove payments that can never be matched (physician not in the Part D data)
unmatched_ids = recipient_match.loc[recipient_match["match_status"] == "unmatched", "recipient_profile_id"]

payment = payment[~payment["recipient_profile_id"].isin(unmatched_ids)]
payment_product = payment_product[payment_product["payment_id"].isin(payment["payment_id"])]
recipient_match = recipient_match[recipient_match["match_status"] != "unmatched"]

print(recipient_match["match_status"].value_counts())
print("payment:", len(payment))
print("payment_product:", len(payment_product))


# Step 6: Check and export the tables
import os

OUT = "exports_openpayments"
os.makedirs(OUT, exist_ok=True)

# Stop if something is wrong
assert payment["source_record_id"].is_unique
assert payment["manufacturer_id"].notna().all()
assert payment["recipient_profile_id"].isin(recipient_match["recipient_profile_id"]).all()
assert not payment_product.duplicated(["payment_id", "drug_id"]).any()

# One row describing the source file
sha256 = digest.hexdigest()

source_release = pd.DataFrame([{
    "release_id": 1,
    "source_name": "CMS Open Payments General Payments",
    "program_year": 2024,
    "release_label": PATH,
    "source_url": "https://download.cms.gov/openpayments/PGYR2024_P06302026_06032026/" + PATH,
    "retrieved_at": retrieved_at.isoformat(),
    "sha256": sha256,
    "row_count": source_rows,
}])

# Database tables
source_release.to_csv(f"{OUT}/source_release.csv", index=False)
manufacturer.to_csv(f"{OUT}/manufacturer.csv", index=False)
payment.to_csv(f"{OUT}/payment.csv", index=False)
recipient_match.to_csv(f"{OUT}/recipient_match.csv", index=False)
payment_product.to_csv(f"{OUT}/payment_product.csv", index=False)

# Logs of values we could not use
bad_dates[bad_dates["Record_ID"].isin(payment["source_record_id"])].to_csv(f"{OUT}/log_bad_dates.csv", index=False)
untyped_products.to_csv(f"{OUT}/log_untyped_products.csv", index=False)
unmatched_products.to_csv(f"{OUT}/log_unmatched_products.csv")

print("manufacturer:", len(manufacturer))
print("payment:", len(payment))
print("recipient_match:", len(recipient_match))
print("payment_product:", len(payment_product))
