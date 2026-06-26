from __future__ import annotations

import os
from pathlib import Path


BASE_URL = "https://greybook.cern.ch"
LIST_URL = f"{BASE_URL}/participant/list"
DETAIL_URL = f"{BASE_URL}/participant/detail?id={{participant_id}}"

QUERIES = [
    "edinburgh",
    "Japan",
    "Korea",
    "China",
    "Oxford",
    "ETH Zurich",
    "Imperial College",
    "University of London",
    "University of Cambridge",
    "The University of Manchester",
    "Uppsala University",
    "Massachusetts Inst. of Technology",
    "Stanford University",
    "University of Chicago",
    "University of California Berkeley",
    "California Institute of Technology",
    "Carnegie-Mellon University",
    "Cornell University",
    "University of Michigan",
    "University of Wisconsin",
    "Univ. Illinois at Urbana Champaign",
    "Princeton University",
    "Yale University",
    "Duke University",
    "University of Pennsylvania",
    "Fermi National Accelerator Lab.",
    "SLAC",
    "Brookhaven National Laboratory",
    "Argonne National Laboratory",
    "Lawrence Berkeley National Lab.",
]

HEADLESS = True
MAX_WORKERS = int(os.getenv("MAX_WORKERS", "5"))
SAVE_EVERY = 100
DETAIL_PAGE_RECYCLE_EVERY = 100
MAX_BROWSER_RESTARTS = 5

TIMEOUT_MS = 30_000
NAVIGATION_TIMEOUT_MS = 60_000
RETRIES = 3
RETRY_BACKOFF_SECONDS = 2.0

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"
OUTREACH_DIR = DATA_DIR / "outreach"
LOG_DIR = PROJECT_ROOT / "logs"
DEBUG_DIR = DATA_DIR / "debug"

LIST_ROWS_PATH = RAW_DIR / "list_rows.jsonl"
DETAIL_CHECKPOINT_PATH = RAW_DIR / "detail_checkpoint.jsonl"
DETAIL_FAILED_PATH = RAW_DIR / "detail_failed.jsonl"
OUTPUT_CSV_PATH = PROCESSED_DIR / "greybook_participants.csv"
SCRAPE_REPORT_PATH = PROCESSED_DIR / "scrape_report.json"
INSTITUTES_ENRICHED_PATH = PROCESSED_DIR / "institutes_enriched.csv"
INSTITUTE_ENRICHMENT_REPORT_PATH = PROCESSED_DIR / "institute_enrichment_report.json"
INSTITUTE_DEBUG_DIR = DEBUG_DIR / "institutes"
UNIVERSITY_MAPPING_PATH = OUTREACH_DIR / "university_mapping.csv"
RESEARCHER_CONTACTS_PATH = OUTREACH_DIR / "researcher_contacts.csv"
UNIVERSITY_CONTACTS_PATH = OUTREACH_DIR / "university_contacts.csv"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0 Safari/537.36"
)
