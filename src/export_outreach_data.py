from __future__ import annotations

import argparse
import re
from collections import Counter
from pathlib import Path

from . import config
from .outreach_data import (
    MAPPING_COLUMNS,
    clear_mapping_cache,
    get_university_display_name,
    get_university_name,
    load_rows,
    write_rows,
)
from .regions import get_region

RESEARCHER_COLUMNS = [
    "first_name",
    "last_name",
    "full_name",
    "email",
    "university_name",
    "university_display_name",
    "institute",
    "country",
    "region",
    "experiments",
    "author",
    "participant_id",
    "greybook_url",
]
UNIVERSITY_CONTACT_COLUMNS = [
    "first_name",
    "full_name",
    "email",
    "contact_type",
    "university_name",
    "university_display_name",
    "institute",
    "raw_institute_name",
    "country",
    "region",
    "town",
    "external_url",
    "institute_url",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build the three clean CSV files used for outreach.")
    parser.add_argument("--participants", type=Path, default=config.OUTPUT_CSV_PATH)
    parser.add_argument("--institutes", type=Path, default=config.INSTITUTES_ENRICHED_PATH)
    parser.add_argument("--stats", action="store_true")
    return parser.parse_args()


def export_outreach_data(participants_path: Path, institutes_path: Path) -> None:
    participants = load_rows(participants_path)
    institutes = load_rows(institutes_path)
    institutes_by_id = {
        institute["institute_id"]: institute
        for institute in institutes
        if institute.get("institute_id")
    }
    participants = [
        {**participant, **institutes_by_id.get(participant.get("institute_id", ""), {})}
        for participant in participants
    ]
    university_names = sorted(
        {
            name
            for record in [*participants, *institutes]
            if (name := get_university_name(record))
        },
        key=str.casefold,
    )
    _merge_mapping(university_names)
    clear_mapping_cache()

    researcher_candidates = [
        {
            **{column: participant.get(column, "") for column in RESEARCHER_COLUMNS},
            "university_name": get_university_name(participant),
            "university_display_name": get_university_display_name(participant),
            "region": get_region(participant.get("country", "")),
        }
        for participant in participants
        if participant.get("email")
    ]
    researchers = [
        row
        for row in researcher_candidates
        if row.get("first_name") and row.get("university_display_name")
    ]
    researchers.sort(
        key=lambda row: (
            row["country"].casefold(),
            row["university_display_name"].casefold(),
            row["last_name"].casefold(),
            row["first_name"].casefold(),
        )
    )
    write_rows(config.RESEARCHER_CONTACTS_PATH, RESEARCHER_COLUMNS, researchers)

    university_contacts_by_email: dict[str, dict[str, str]] = {}
    for institute in institutes:
        contact_person = institute.get("contact_person", "")
        first_name = _contact_first_name(contact_person)
        email_candidates = [
            ("institute", institute.get("institute_email", "")),
            ("experiment_program_coordinator", institute.get("experiment_program_coordinator_email", "")),
        ]
        for contact_type, email in email_candidates:
            email = email.strip()
            if not email or "@" not in email:
                continue
            university_contacts_by_email.setdefault(
                email.casefold(),
                {
                    "first_name": first_name,
                    "full_name": contact_person,
                    "email": email,
                    "contact_type": contact_type,
                    "institute": institute.get("raw_institute_name", ""),
                    "raw_institute_name": institute.get("raw_institute_name", ""),
                    "country": institute.get("country", ""),
                    "region": get_region(institute.get("country", "")),
                    "town": institute.get("town", ""),
                    "external_url": institute.get("external_url", ""),
                    "institute_url": institute.get("institute_url", ""),
                    "university_name": get_university_name(institute),
                    "university_display_name": get_university_display_name(institute),
                },
            )
    university_contact_candidates = list(university_contacts_by_email.values())
    university_contacts = [
        row
        for row in university_contact_candidates
        if row.get("first_name") and row.get("university_display_name")
    ]
    university_contacts.sort(
        key=lambda row: (
            row["country"].casefold(),
            row["university_display_name"].casefold(),
            row["raw_institute_name"].casefold(),
        )
    )
    write_rows(config.UNIVERSITY_CONTACTS_PATH, UNIVERSITY_CONTACT_COLUMNS, university_contacts)

    print(f"University mapping: {config.UNIVERSITY_MAPPING_PATH} ({len(university_names)} universities)")
    print(f"Researcher contacts: {config.RESEARCHER_CONTACTS_PATH} ({len(researchers)} rows)")
    print(f"Excluded incomplete researchers: {len(researcher_candidates) - len(researchers)}")
    print(f"University contacts: {config.UNIVERSITY_CONTACTS_PATH} ({len(university_contacts)} rows)")
    print(
        "Excluded incomplete university contacts: "
        f"{len(university_contact_candidates) - len(university_contacts)}"
    )


def _contact_first_name(contact_person: str) -> str:
    value = contact_person.strip()
    if not value or "@" in value:
        return ""
    lowered = value.casefold()
    if any(phrase in lowered for phrase in ("general email", "generic email", "general institute email")):
        return ""
    if lowered in {"team leader", "team ledaer"}:
        return ""

    value = re.sub(r"\([^)]*\)", "", value).strip()
    if ":" in value:
        value = value.rsplit(":", maxsplit=1)[-1].strip()
    comma_parts = [part.strip() for part in value.split(",") if part.strip()]
    if len(comma_parts) == 2 and comma_parts[1].casefold() not in {"director", "team leader"}:
        value = f"{comma_parts[1]} {comma_parts[0]}"
    else:
        value = comma_parts[0] if comma_parts else value

    ignored = {
        "dr",
        "mrs",
        "mr",
        "ms",
        "prof",
        "professor",
        "director",
        "institute",
        "representative",
        "team",
        "leader",
    }
    words = re.findall(r"[A-Za-z][A-Za-z.'-]*", value)
    return next((word.strip(".") for word in words if word.casefold().strip(".") not in ignored), "")


def _merge_mapping(university_names: list[str]) -> None:
    existing = {
        row["university_name"]: row.get("display_name", "")
        for row in load_rows(config.UNIVERSITY_MAPPING_PATH)
        if row.get("university_name")
    }
    rows = [
        {"university_name": name, "display_name": existing.get(name, "")}
        for name in sorted(set(existing) | set(university_names), key=str.casefold)
    ]
    write_rows(config.UNIVERSITY_MAPPING_PATH, MAPPING_COLUMNS, rows)


def print_stats() -> None:
    mapping = load_rows(config.UNIVERSITY_MAPPING_PATH)
    mapped = sum(bool(row.get("display_name")) for row in mapping)
    total = len(mapping)
    coverage = 100 * mapped / total if total else 100.0
    researchers = load_rows(config.RESEARCHER_CONTACTS_PATH)
    universities = Counter(row.get("university_name", "") for row in researchers)
    print(f"Universities: {total}")
    print(f"Mapped display names: {mapped}")
    print(f"Unmapped display names: {total - mapped}")
    print(f"Mapping coverage: {coverage:.1f}%")
    print(f"Researchers: {len(researchers)}")
    print(f"Universities represented by researchers: {len(universities)}")


def main() -> None:
    args = parse_args()
    export_outreach_data(args.participants, args.institutes)
    if args.stats:
        print_stats()


if __name__ == "__main__":
    main()
