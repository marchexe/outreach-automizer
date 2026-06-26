from __future__ import annotations

from collections import defaultdict
from pathlib import Path

import pandas as pd
from loguru import logger
from pydantic import ValidationError

from . import config
from .models import OutreachParticipant
from .models import ListParticipantRow
from .parser import first_non_empty, normalize_author, split_experiments


CSV_COLUMNS = [
    "first_name",
    "last_name",
    "full_name",
    "email",
    "institute",
    "institute_id",
    "institute_url",
    "country",
    "experiments",
    "author",
    "participant_id",
    "greybook_url",
]


def export_csv(participants: list[OutreachParticipant], output_path: Path = config.OUTPUT_CSV_PATH) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    frame = pd.DataFrame([participant.model_dump() for participant in participants])
    if frame.empty:
        frame = pd.DataFrame(columns=CSV_COLUMNS)
    else:
        frame = frame[CSV_COLUMNS]
    frame.to_csv(output_path, index=False)
    logger.info("Final CSV size: {} rows at {}", len(frame), output_path)
    return output_path


def load_existing_csv(output_path: Path = config.OUTPUT_CSV_PATH) -> list[OutreachParticipant]:
    if not output_path.exists():
        return []
    frame = pd.read_csv(output_path, dtype=str, keep_default_na=False)
    participants: list[OutreachParticipant] = []
    for record in frame.to_dict(orient="records"):
        try:
            participants.append(OutreachParticipant(**record))
        except ValidationError as exc:
            logger.warning("Ignoring invalid existing CSV row for participant {}: {}", record.get("participant_id", ""), exc)
    logger.info("Loaded {} valid existing participants from {}", len(participants), output_path)
    return participants


def merge_participants(
    existing: list[OutreachParticipant],
    new: list[OutreachParticipant],
    *,
    overwrite_existing: bool = False,
) -> list[OutreachParticipant]:
    merged: list[OutreachParticipant] = []
    by_id: dict[str, int] = {}
    by_email: dict[str, int] = {}

    for participant, is_new in [*((item, False) for item in existing), *((item, True) for item in new)]:
        participant_id = participant.participant_id.strip()
        email = str(participant.email).lower()
        index = by_id.get(participant_id) if participant_id else None
        if index is None:
            index = by_email.get(email)
        if index is None:
            by_id[participant_id] = len(merged)
            by_email[email] = len(merged)
            merged.append(participant)
            continue

        current = merged[index]
        incoming_wins = overwrite_existing and is_new
        preferred = participant if incoming_wins else current
        fallback = current if incoming_wins else participant
        experiments = split_experiments([*split_experiments(current.experiments), *split_experiments(participant.experiments)])
        merged[index] = OutreachParticipant(
            first_name=first_non_empty(preferred.first_name, fallback.first_name),
            last_name=first_non_empty(preferred.last_name, fallback.last_name),
            full_name=first_non_empty(preferred.full_name, fallback.full_name),
            email=preferred.email,
            institute=first_non_empty(preferred.institute, fallback.institute),
            institute_id=first_non_empty(preferred.institute_id, fallback.institute_id),
            institute_url=first_non_empty(preferred.institute_url, fallback.institute_url),
            country=first_non_empty(preferred.country, fallback.country),
            experiments=";".join(experiments),
            author="Y" if "Y" in {normalize_author(current.author), normalize_author(participant.author)} else normalize_author(preferred.author),
            participant_id=first_non_empty(preferred.participant_id, fallback.participant_id),
            greybook_url=first_non_empty(preferred.greybook_url, fallback.greybook_url),
        )
        by_id[merged[index].participant_id] = index
        by_email[str(merged[index].email).lower()] = index

    merged.sort(key=lambda item: (item.country.lower(), item.institute.lower(), item.last_name.lower(), item.first_name.lower()))
    logger.info("Merged {} existing and {} new participants into {} CSV rows", len(existing), len(new), len(merged))
    return merged


def apply_list_institute_metadata(
    participants: list[OutreachParticipant],
    list_rows: list[ListParticipantRow],
) -> list[OutreachParticipant]:
    metadata_by_id: dict[str, list[ListParticipantRow]] = defaultdict(list)
    for row in list_rows:
        if row.participant_id and (row.institute_id or row.institute_url):
            metadata_by_id[row.participant_id].append(row)

    updated: list[OutreachParticipant] = []
    for participant in participants:
        candidates = metadata_by_id.get(participant.participant_id, [])
        metadata = next(
            (
                row
                for row in candidates
                if _normalize_institute(row.institute) == _normalize_institute(participant.institute)
            ),
            None,
        )
        if metadata is None and not participant.institute:
            distinct = {
                (row.institute_id, row.institute_url): row
                for row in candidates
                if row.institute_id or row.institute_url
            }
            if len(distinct) == 1:
                metadata = next(iter(distinct.values()))
        if not metadata:
            if candidates:
                updated.append(participant.model_copy(update={"institute_id": "", "institute_url": ""}))
            else:
                updated.append(participant)
            continue
        updated.append(
            participant.model_copy(
                update={
                    "institute_id": metadata.institute_id,
                    "institute_url": metadata.institute_url,
                }
            )
        )
    return updated


def _normalize_institute(value: str) -> str:
    return " ".join((value or "").replace("\xa0", " ").split()).strip().casefold()
