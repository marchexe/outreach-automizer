from __future__ import annotations

import argparse
import csv
import json
import os
import random
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from email.utils import getaddresses
from pathlib import Path
from typing import Iterable

from . import config, email_config
from .email_template import render_email_body, render_email_html
from .env import load_project_env
from .gmail_auth import get_gmail_service
from .gmail_draft_builder import build_mime_message
from .regions import normalize_region
DEFAULT_INPUT_PATH = (
    config.RESEARCHER_CONTACTS_PATH
    if config.RESEARCHER_CONTACTS_PATH.exists()
    else config.OUTPUT_CSV_PATH
)
DRAFT_LOG_PATH = config.PROCESSED_DIR / "gmail_draft_log.csv"
DRAFT_STATE_PATH = config.PROCESSED_DIR / "gmail_draft_state.json"
LOG_COLUMNS = [
    "timestamp",
    "email",
    "full_name",
    "institute",
    "country",
    "subject",
    "draft_id",
    "status",
    "error",
]


@dataclass
class DraftState:
    total_loaded: int
    selected_contacts: int
    skipped_incomplete: int = 0
    dry_run_count: int = 0
    drafts_created: int = 0
    skipped_duplicates: int = 0
    failed: int = 0
    attachments_used: list[str] | None = None
    created_at: str = ""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create reviewable Gmail drafts from scraped CERN contacts.")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT_PATH, help="Input contacts CSV.")
    parser.add_argument("--limit", type=non_negative_int, default=10, help="Maximum selected contacts.")
    parser.add_argument("--offset", type=non_negative_int, default=0, help="Skip contacts after filtering.")
    parser.add_argument("--country", help="Filter by exact country name, case-insensitive.")
    parser.add_argument("--region", help="Filter by region: Europe, Asia, or America.")
    parser.add_argument("--institute", help="Filter by institute substring, case-insensitive.")
    parser.add_argument(
        "--exclude-institute",
        action="append",
        help="Exclude an institute substring, case-insensitive. May be passed multiple times.",
    )
    parser.add_argument("--author", choices=("Y", "N", "y", "n"), help="Filter by author flag.")
    parser.add_argument("--email-domain", help="Filter by email domain, for example cern.ch.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Preview drafts without authenticating or creating anything.")
    mode.add_argument("--create", action="store_true", help="Create Gmail drafts after interactive confirmation.")
    parser.add_argument("--force", action="store_true", help="Create drafts even when the email is already logged.")
    parser.add_argument("--no-attachments", action="store_true", help="Do not attach files. Intended for testing.")
    parser.add_argument(
        "--sequential",
        action="store_true",
        help="Select contacts in CSV order instead of using the default random sample.",
    )
    parser.add_argument(
        "--unique-institutes",
        action="store_true",
        help="Select at most one contact per university display name.",
    )
    parser.add_argument(
        "--mark-sent",
        nargs="+",
        metavar="EMAIL",
        help="Append sent status for existing contacts without creating Gmail drafts.",
    )
    parser.add_argument(
        "--sync-existing-drafts",
        action="store_true",
        help="Import matching Gmail drafts into the local progress log without creating new drafts.",
    )
    parser.add_argument(
        "--delete-existing-managed-drafts",
        action="store_true",
        help="Delete currently existing Gmail drafts tracked by the local log and remove their log rows.",
    )
    return parser.parse_args()


def non_negative_int(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return parsed


def load_contacts(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        raise FileNotFoundError(f"Input CSV not found: {path}")
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return [{key: (value or "").strip() for key, value in row.items()} for row in csv.DictReader(handle)]


def filter_contacts(
    contacts: Iterable[dict[str, str]],
    args: argparse.Namespace,
    excluded_emails: set[str] | None = None,
) -> tuple[list[dict[str, str]], int, int]:
    filtered: list[dict[str, str]] = []
    skipped_incomplete = 0
    skipped_duplicates = 0
    excluded_emails = excluded_emails or set()
    for contact in contacts:
        if args.country and contact.get("country", "").lower() != args.country.lower():
            continue
        if getattr(args, "region", None):
            if contact.get("region", "").casefold() != normalize_region(args.region).casefold():
                continue
        if args.institute:
            searchable_institutions = " ".join(
                contact.get(field, "")
                for field in ("institute", "university_name", "university_display_name")
            )
            if args.institute.lower() not in searchable_institutions.lower():
                continue
        if getattr(args, "exclude_institute", None):
            searchable_institutions = " ".join(
                contact.get(field, "")
                for field in ("institute", "university_name", "university_display_name")
            )
            if any(value.lower() in searchable_institutions.lower() for value in args.exclude_institute):
                continue
        if args.author and contact.get("author", "").upper() != args.author.upper():
            continue
        if args.email_domain and _email_domain(contact.get("email", "")) != args.email_domain.lower().lstrip("@"):
            continue
        if not is_complete_contact(contact):
            skipped_incomplete += 1
            continue
        if contact["email"].strip().lower() in excluded_emails:
            skipped_duplicates += 1
            continue
        filtered.append(contact)
    candidates = filtered[args.offset :]
    if not args.sequential:
        random.SystemRandom().shuffle(candidates)
    if getattr(args, "unique_institutes", False):
        candidates = _one_contact_per_institute(candidates)
    selected = candidates[: args.limit]
    return selected, skipped_incomplete, skipped_duplicates


def _one_contact_per_institute(contacts: list[dict[str, str]]) -> list[dict[str, str]]:
    selected: list[dict[str, str]] = []
    seen: set[str] = set()
    for contact in contacts:
        key = contact.get("university_display_name", "").strip().casefold()
        if not key or key in seen:
            continue
        seen.add(key)
        selected.append(contact)
    return selected


def is_complete_contact(contact: dict[str, str]) -> bool:
    return bool(
        contact.get("email", "").strip()
        and contact.get("first_name", "").strip()
        and contact.get("university_display_name", "").strip()
    )


def load_completed_emails(path: Path | None = None) -> set[str]:
    path = path or DRAFT_LOG_PATH
    if not path.exists():
        return set()
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return {
            row.get("email", "").strip().lower()
            for row in csv.DictReader(handle)
            if row.get("status") in {"draft_created", "sent"} and row.get("email", "").strip()
        }


def load_log_rows(path: Path | None = None) -> dict[str, dict[str, str]]:
    path = path or DRAFT_LOG_PATH
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return {
            row.get("email", "").strip().lower(): row
            for row in csv.DictReader(handle)
            if row.get("email", "").strip()
        }


def resolve_attachments(no_attachments: bool) -> list[str]:
    if no_attachments:
        return []
    return [str(config.PROJECT_ROOT / path) for path in email_config.ATTACHMENTS]


def validate_attachments(attachment_paths: list[str]) -> None:
    missing = [path for path in attachment_paths if not Path(path).is_file()]
    if missing:
        formatted = "\n".join(f"- {path}" for path in missing)
        raise FileNotFoundError(f"Missing attachment files:\n{formatted}")


def upsert_log(rows: list[dict[str, str]], path: Path | None = None) -> None:
    path = path or DRAFT_LOG_PATH
    existing_rows = []
    if path.exists():
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            existing_rows = list(csv.DictReader(handle))

    rows_by_email = {
        row.get("email", "").strip().lower(): row
        for row in existing_rows
        if row.get("email", "").strip()
    }
    for row in rows:
        email = row.get("email", "").strip().lower()
        if not email:
            continue
        previous = rows_by_email.get(email, {})
        merged = {**previous, **row}
        if not merged.get("draft_id"):
            merged["draft_id"] = previous.get("draft_id", "")
        rows_by_email[email] = merged

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=LOG_COLUMNS)
        writer.writeheader()
        writer.writerows(rows_by_email.values())


def remove_log_emails(emails: set[str], path: Path | None = None) -> None:
    path = path or DRAFT_LOG_PATH
    if not path.exists() or not emails:
        return
    remaining = [
        row
        for row in load_log_rows(path).values()
        if row.get("email", "").strip().lower() not in emails
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=LOG_COLUMNS)
        writer.writeheader()
        writer.writerows(remaining)


def write_state(state: DraftState, path: Path | None = None) -> None:
    path = path or DRAFT_STATE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(state), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def print_summary(
    selected: list[dict[str, str]],
    attachment_paths: list[str],
    create: bool,
    skipped_incomplete: int,
    skipped_duplicates: int,
) -> None:
    print("Gmail draft campaign summary")
    print(f"Selected contacts: {len(selected)}")
    print(f"Skipped incomplete contacts: {skipped_incomplete}")
    print(f"Already drafted contacts skipped: {skipped_duplicates}")
    print(f"Subject: {email_config.SUBJECT}")
    print(f"Attachments: {', '.join(Path(path).name for path in attachment_paths) or '(none)'}")
    print(f"Mode: {'CREATE DRAFTS' if create else 'DRY RUN'}")


def print_previews(selected: list[dict[str, str]], attachment_paths: list[str], limit: int = 3) -> None:
    for index, contact in enumerate(selected[:limit], start=1):
        body = render_email_body(contact)
        print(f"\n--- Draft preview {index} ---")
        print(f"To: {contact['email']}")
        print(f"Subject: {email_config.SUBJECT}")
        print(body[:800])
        if len(body) > 800:
            print("...")
        print(f"Attachments: {', '.join(Path(path).name for path in attachment_paths) or '(none)'}")


def make_log_row(
    contact: dict[str, str],
    *,
    status: str,
    draft_id: str = "",
    error: str = "",
) -> dict[str, str]:
    return {
        "timestamp": datetime.now(UTC).isoformat(),
        "email": contact.get("email", ""),
        "full_name": contact.get("full_name", ""),
        "institute": contact.get("institute", ""),
        "country": contact.get("country", ""),
        "subject": email_config.SUBJECT,
        "draft_id": draft_id,
        "status": status,
        "error": error,
    }


def sync_existing_drafts(
    service: object,
    contacts: list[dict[str, str]],
) -> int:
    contacts_by_email = {
        contact["email"].strip().lower(): contact
        for contact in contacts
        if contact.get("email", "").strip()
    }
    logged_rows = load_log_rows()
    imported = 0
    page_token: str | None = None
    while True:
        response = (
            service.users()
            .drafts()
            .list(userId="me", pageToken=page_token)
            .execute()
        )
        for draft in response.get("drafts", []):
            draft_id = draft.get("id", "")
            details = (
                service.users()
                .drafts()
                .get(userId="me", id=draft_id, format="metadata")
                .execute()
            )
            headers = details.get("message", {}).get("payload", {}).get("headers", [])
            to_values = [
                header.get("value", "")
                for header in headers
                if header.get("name", "").lower() == "to"
            ]
            for _, recipient in getaddresses(to_values):
                email = recipient.strip().lower()
                if email not in contacts_by_email:
                    continue
                previous = logged_rows.get(email, {})
                if previous.get("draft_id") == draft_id:
                    continue
                row = make_log_row(
                    contacts_by_email[email],
                    status=previous.get("status") or "draft_created",
                    draft_id=draft_id,
                )
                upsert_log(
                    [
                        row
                    ]
                )
                logged_rows[email] = row
                imported += 1
        page_token = response.get("nextPageToken")
        if not page_token:
            break
    return imported


def delete_existing_managed_drafts(service: object) -> tuple[int, int]:
    logged_rows = load_log_rows()
    managed_by_draft_id = {
        row.get("draft_id", ""): email
        for email, row in logged_rows.items()
        if row.get("status") == "draft_created" and row.get("draft_id")
    }
    existing_draft_ids: set[str] = set()
    page_token: str | None = None
    while True:
        response = (
            service.users()
            .drafts()
            .list(userId="me", pageToken=page_token)
            .execute()
        )
        existing_draft_ids.update(
            draft.get("id", "")
            for draft in response.get("drafts", [])
            if draft.get("id")
        )
        page_token = response.get("nextPageToken")
        if not page_token:
            break

    emails_to_remove: set[str] = set()
    for draft_id in sorted(existing_draft_ids & set(managed_by_draft_id)):
        (
            service.users()
            .drafts()
            .delete(userId="me", id=draft_id)
            .execute()
        )
        email = managed_by_draft_id[draft_id]
        emails_to_remove.add(email)
        remove_log_emails({email})

    return len(emails_to_remove), len(existing_draft_ids)


def mark_sent(
    contacts: list[dict[str, str]],
    emails: list[str],
) -> int:
    contacts_by_email = {
        contact["email"].strip().lower(): contact
        for contact in contacts
        if contact.get("email", "").strip()
    }
    rows = []
    missing = []
    for raw_email in emails:
        email = raw_email.strip().lower()
        contact = contacts_by_email.get(email)
        if not contact:
            missing.append(raw_email)
            continue
        rows.append(make_log_row(contact, status="sent"))
    if missing:
        raise ValueError(f"Unknown contact emails: {', '.join(missing)}")
    upsert_log(rows)
    return len(rows)


def run(args: argparse.Namespace) -> DraftState:
    contacts = load_contacts(args.input)
    if args.delete_existing_managed_drafts:
        confirmation = input("Type DELETE DRAFTS to continue: ")
        if confirmation != "DELETE DRAFTS":
            print("Aborted. No Gmail drafts were deleted.")
            return DraftState(total_loaded=len(contacts), selected_contacts=0)
        deleted, existing = delete_existing_managed_drafts(get_gmail_service())
        print(f"Existing Gmail drafts found: {existing}")
        print(f"Tracked Gmail drafts deleted: {deleted}")
        print(f"Progress log updated: {DRAFT_LOG_PATH}")
        return DraftState(
            total_loaded=len(contacts),
            selected_contacts=0,
            created_at=datetime.now(UTC).isoformat(),
        )

    if args.mark_sent:
        marked = mark_sent(contacts, args.mark_sent)
        print(f"Marked sent contacts: {marked}")
        print(f"Progress log: {DRAFT_LOG_PATH}")
        return DraftState(
            total_loaded=len(contacts),
            selected_contacts=0,
            created_at=datetime.now(UTC).isoformat(),
        )

    if args.sync_existing_drafts:
        service = get_gmail_service()
        imported = sync_existing_drafts(service, contacts)
        state = DraftState(
            total_loaded=len(contacts),
            selected_contacts=0,
            drafts_created=imported,
            created_at=datetime.now(UTC).isoformat(),
        )
        write_state(state)
        print(f"Imported existing matching Gmail drafts: {imported}")
        print(f"Progress log: {DRAFT_LOG_PATH}")
        return state

    create_mode = bool(args.create)
    created_emails = load_completed_emails() if not args.force else set()
    selected, skipped_incomplete, skipped_duplicates = filter_contacts(
        contacts,
        args,
        excluded_emails=created_emails,
    )
    attachment_paths = resolve_attachments(args.no_attachments)
    state = DraftState(
        total_loaded=len(contacts),
        selected_contacts=len(selected),
        skipped_incomplete=skipped_incomplete,
        skipped_duplicates=skipped_duplicates,
        attachments_used=[Path(path).name for path in attachment_paths],
        created_at=datetime.now(UTC).isoformat(),
    )
    print_summary(
        selected,
        attachment_paths,
        create_mode,
        skipped_incomplete,
        skipped_duplicates,
    )
    write_state(state)

    if not create_mode:
        print_previews(selected, attachment_paths)
        state.dry_run_count = len(selected)
        write_state(state)
        return state

    validate_attachments(attachment_paths)
    sender = os.getenv("GMAIL_SENDER", "").strip()
    if not sender:
        raise ValueError("Set the GMAIL_SENDER environment variable before creating Gmail drafts.")
    confirmation = input("Type CREATE to continue: ")
    if confirmation != "CREATE":
        print("Aborted. No Gmail drafts were created.")
        write_state(state)
        return state

    service = get_gmail_service()
    for contact in selected:
        email = contact["email"].lower()
        if email in created_emails and not args.force:
            state.skipped_duplicates += 1
            write_state(state)
            continue
        try:
            body = render_email_body(contact)
            draft = build_mime_message(
                sender=sender,
                recipient=contact["email"],
                subject=email_config.SUBJECT,
                body=body,
                attachment_paths=attachment_paths,
                html_body=render_email_html(body),
            )
            response = service.users().drafts().create(userId="me", body=draft).execute()
            upsert_log(
                [
                    make_log_row(
                        contact,
                        status="draft_created",
                        draft_id=response.get("id", ""),
                    )
                ]
            )
            state.drafts_created += 1
            created_emails.add(email)
        except Exception as exc:
            upsert_log([make_log_row(contact, status="failed", error=str(exc))])
            state.failed += 1
        finally:
            write_state(state)
    print(f"Drafts created: {state.drafts_created}")
    print(f"Skipped duplicates: {state.skipped_duplicates}")
    print(f"Failed: {state.failed}")
    return state


def _email_domain(email: str) -> str:
    return email.rsplit("@", maxsplit=1)[-1].lower() if "@" in email else ""


def main() -> None:
    try:
        load_project_env()
        run(parse_args())
    except Exception as exc:
        raise SystemExit(f"Error: {exc}") from exc


if __name__ == "__main__":
    main()
