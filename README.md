# CERN Grey Book Outreach

Python 3.12+ project for collecting CERN Grey Book participants, enriching their institute metadata, and creating reviewable Gmail drafts. The project never sends email.

## Shareable State

This repository is intended to be shared without private local artifacts. Keep these files out of git:

```text
.env
credentials.json
token.json
attachments/
data/
logs/
campaign_email_template.txt
```

Use the tracked templates when setting up a new machine:

```text
.env.example
src/email_config.py
```

`src/email_config.py` contains safe placeholder campaign text. For a real campaign, set `EMAIL_SUBJECT`, `EMAIL_ATTACHMENTS`, and either `EMAIL_TEMPLATE_PATH` or `EMAIL_TEMPLATE` in `.env`. A long campaign body is easiest to keep in the ignored `campaign_email_template.txt` file and reference with `EMAIL_TEMPLATE_PATH`.

## Install

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

Check local readiness:

```bash
python -m src.doctor
python -m src.doctor --gmail
```

`--gmail` validates local Gmail config files and environment variables without authenticating or creating drafts.

## Files You Use

The human-facing workflow has exactly three CSV files:

```text
data/outreach/researcher_contacts.csv
data/outreach/university_contacts.csv
data/outreach/university_mapping.csv
```

`researcher_contacts.csv` contains one row per Grey Book participant with email.

`university_contacts.csv` contains send-ready institute and experiment-program-coordinator email addresses. Use it for a separate outreach campaign to university contacts.

`university_mapping.csv` is the only manually edited mapping file:

```text
university_name,display_name
Central China Normal University CCNU,Central China Normal University
KEK High Energy Accelerator Research Organization,KEK
```

Leave `display_name` empty when the scraped university name is already suitable for an email. Filled values override the scraped name.

## Build Outreach Files

Refresh the three clean CSV files:

```bash
python -m src.export_outreach_data --stats
```

The exporter preserves existing edits in `university_mapping.csv`, adds newly discovered universities, and rebuilds both contact lists.

University name selection:

1. Parent institution from the CERN institute detail page.
2. Raw institute name when no parent exists.

Email display name selection:

1. Curated `display_name` from `university_mapping.csv`.
2. Selected university name.

Contacts without `first_name`, email, or a university display name are excluded from draft creation. The script does not generate generic greetings or generic institution placeholders.

## Scrape Participants

Run the participant scraper:

```bash
python -m src.main --queries edinburgh Japan Korea China
```

Useful flags:

```bash
python -m src.main --queries Japan Korea --headed --debug --skip-details
python -m src.main --queries Japan --limit-list-rows 50
python -m src.main --queries Japan --limit-details 20
python -m src.main --force-rescrape-details
python -m src.main --no-resume
```

- `--skip-details` refreshes list data without visiting participant profiles.
- `--force-rescrape-details` revisits profiles explicitly.
- `--no-resume` ignores existing participant output and checkpoints.
- `--debug` writes diagnostics for zero-row list searches.

Participant scraping is resume-safe. Existing contacts with valid email and append-only checkpoints are skipped by default.

For long detail-page batches, reduce the Playwright worker pool if Chromium becomes unstable:

```bash
MAX_WORKERS=3 python -m src.main --queries "Massachusetts Inst. of Technology" "Stanford University"
```

The default remains `MAX_WORKERS=5`.

## Scrape Institute Metadata

After participant scraping, collect institute detail pages:

```bash
python -m src.scraper_institute
```

Useful flags:

```bash
python -m src.scraper_institute --limit 20
python -m src.scraper_institute --headed --debug
python -m src.scraper_institute --force
```

Institute scraping is resume-safe. Existing valid institute rows are skipped unless `--force` is passed.

Then rebuild the clean outreach files:

```bash
python -m src.export_outreach_data --stats
```

## Gmail Drafts

The tracked default campaign config lives in:

```text
src/email_config.py
```

For private local campaign values, use `.env`:

```bash
EMAIL_SUBJECT="Research Visit Inquiry"
EMAIL_ATTACHMENTS="attachments/CV.pdf,attachments/Recommendation_Letter.pdf"
EMAIL_TEMPLATE_PATH="campaign_email_template.txt"
```

The sender address is read from `GMAIL_SENDER`, usually defined in `.env`.

Preview researcher drafts without Gmail authentication:

```bash
python -m src.create_gmail_drafts --limit 5 --dry-run
```

Create researcher drafts for manual review:

```bash
python -m src.create_gmail_drafts --limit 5 --create
```

Preview a separate university-contact campaign:

```bash
python -m src.create_gmail_drafts \
  --input data/outreach/university_contacts.csv \
  --limit 5 \
  --dry-run
```

Filters:

```bash
python -m src.create_gmail_drafts --country Japan --limit 10 --dry-run
python -m src.create_gmail_drafts --region Europe --limit 10 --dry-run
python -m src.create_gmail_drafts --region Asia --limit 10 --dry-run
python -m src.create_gmail_drafts --region America --limit 10 --dry-run
python -m src.create_gmail_drafts --institute "Kyushu" --limit 10 --dry-run
python -m src.create_gmail_drafts --country Japan --exclude-institute UTokyo --limit 10 --dry-run
python -m src.create_gmail_drafts --region America --exclude-institute MIT --exclude-institute Stanford --limit 10 --dry-run
python -m src.create_gmail_drafts --author Y --limit 10 --dry-run
python -m src.create_gmail_drafts --email-domain cern.ch --limit 10 --dry-run
```

The default mode is `--dry-run`. Real draft creation requires `--create`, confirmation by typing `CREATE`, Gmail OAuth, and valid attachments. The code only calls the Gmail drafts API. It never calls Gmail send and does not use SMTP.

Draft progress is saved after every successfully created draft:

```text
data/processed/gmail_draft_log.csv
data/processed/gmail_draft_state.json
```

The CSV keeps one current row per recipient. Repeated `--create` runs skip addresses already logged with `draft_created` or `sent` before applying `--limit`, so the next command continues with new contacts. Dry runs do not modify the progress CSV. Use `--force` only when duplicate drafts are intentional.

New draft batches use a random sample from remaining contacts by default. This avoids generating one university block at a time. Use `--sequential` only when CSV-order selection is useful for debugging.

Select at most one researcher per university:

```bash
python -m src.create_gmail_drafts --unique-institutes --limit 20 --dry-run
```

After manually sending drafts in Gmail, record the sent addresses:

```bash
python -m src.create_gmail_drafts --mark-sent \
  first.person@example.com \
  second.person@example.com
```

Both `draft_created` and `sent` addresses are excluded from future draft batches.

If Gmail drafts were created before the local progress log existed, restore the log safely:

```bash
python -m src.create_gmail_drafts --sync-existing-drafts
```

This reads Gmail Drafts, imports matching recipients into the local log, and does not create or send email.

Delete only currently existing Gmail drafts tracked by the local log:

```bash
python -m src.create_gmail_drafts --delete-existing-managed-drafts
```

After confirmation, matching drafts are removed from Gmail and their local `draft_created` rows are removed from the progress log. Sent history and unrelated Gmail drafts are preserved.

## Gmail OAuth

1. Enable Gmail API in [Google Cloud Console](https://console.cloud.google.com/).
2. Configure the OAuth consent screen.
3. Create Desktop app OAuth credentials.
4. Place the downloaded file in the project root as `credentials.json`.
5. Create `.env` from `.env.example` and add the Gmail sender address:

```bash
GMAIL_SENDER="your.email@gmail.com"
```

The script loads this file automatically. An already exported shell variable takes priority.

The first real draft run opens a browser login and creates `token.json`. The requested scope is:

```text
https://www.googleapis.com/auth/gmail.compose
```

## Internal Files

These are technical artifacts. You normally do not edit them:

```text
data/processed/greybook_participants.csv
data/processed/institutes_enriched.csv
data/processed/scrape_report.json
data/processed/institute_enrichment_report.json
data/raw/list_rows.jsonl
data/raw/detail_checkpoint.jsonl
data/raw/detail_failed.jsonl
logs/greybook_outreach.log
```

Debug artifacts are written under `data/debug/` when requested.

## Production Checklist

Before sharing or handing off the project:

```bash
python -m compileall src
python -m src.doctor
python -m src.create_gmail_drafts --limit 3 --dry-run
```

Before creating real Gmail drafts:

```bash
python -m src.doctor --gmail
python -m src.create_gmail_drafts --limit 5 --dry-run
python -m src.create_gmail_drafts --limit 5 --create
```

Confirm that the dry-run previews use the intended subject, body, recipients, and attachments before running `--create`.

## Architecture

- `src/main.py` orchestrates participant collection and resume behavior.
- `src/scraper_list.py` reads paginated React/MUI list pages.
- `src/scraper_detail.py` collects participant emails with a worker pool.
- `src/scraper_institute.py` collects technical institute metadata.
- `src/export_outreach_data.py` builds the three clean outreach CSV files.
- `src/outreach_data.py` contains shared mapping and CSV helpers.
- `src/create_gmail_drafts.py` previews or creates Gmail drafts only.
- `src/doctor.py` validates local setup without network or Gmail side effects.
