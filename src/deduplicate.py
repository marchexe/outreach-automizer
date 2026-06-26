from __future__ import annotations

from collections import defaultdict

from loguru import logger

from .models import ListParticipantRow, OutreachParticipant, ParticipantDetail
from .parser import detail_url, first_non_empty, normalize_author, split_name


def build_outreach_participants(
    list_rows: list[ListParticipantRow],
    details: list[ParticipantDetail],
) -> list[OutreachParticipant]:
    list_by_id: dict[str, list[ListParticipantRow]] = defaultdict(list)
    for row in list_rows:
        list_by_id[row.participant_id].append(row)

    by_key: dict[str, dict[str, object]] = {}
    duplicate_count = 0

    for detail in details:
        email_key = detail.email.lower()
        key = detail.participant_id or email_key
        existing_email_key = next(
            (existing_key for existing_key, value in by_key.items() if value.get("email", "").lower() == email_key),
            None,
        )
        if existing_email_key and existing_email_key != key:
            key = existing_email_key
            duplicate_count += 1

        related_rows = list_by_id.get(detail.participant_id, [])
        country = first_non_empty(*(row.country for row in related_rows))
        institute = first_non_empty(detail.institute, *(row.institute for row in related_rows))
        institute_id = first_non_empty(detail.institute_id, *(row.institute_id for row in related_rows))
        institute_url = first_non_empty(detail.institute_url, *(row.institute_url for row in related_rows))
        author_values = [detail.author, *(row.author for row in related_rows)]
        author = "Y" if any(normalize_author(value) == "Y" for value in author_values) else first_non_empty(*author_values)
        experiments = [*detail.experiments, *(row.experiment for row in related_rows)]

        if key not in by_key:
            first_name, last_name = split_name(detail.full_name)
            by_key[key] = {
                "first_name": first_name,
                "last_name": last_name,
                "full_name": detail.full_name,
                "email": detail.email,
                "institute": institute,
                "institute_id": institute_id,
                "institute_url": institute_url,
                "country": country,
                "experiments": [],
                "author": normalize_author(author),
                "participant_id": detail.participant_id,
                "greybook_url": detail.greybook_url or detail_url(detail.participant_id),
            }
        else:
            duplicate_count += 1
            by_key[key]["institute"] = first_non_empty(str(by_key[key].get("institute", "")), institute)
            by_key[key]["country"] = first_non_empty(str(by_key[key].get("country", "")), country)
            if normalize_author(author) == "Y":
                by_key[key]["author"] = "Y"

        current_experiments = by_key[key]["experiments"]
        assert isinstance(current_experiments, list)
        for experiment in experiments:
            cleaned = " ".join((experiment or "").split()).strip()
            if cleaned and cleaned.upper() not in {item.upper() for item in current_experiments}:
                current_experiments.append(cleaned)

    participants: list[OutreachParticipant] = []
    for value in by_key.values():
        experiments = value.pop("experiments")
        assert isinstance(experiments, list)
        participants.append(OutreachParticipant(**value, experiments=";".join(experiments)))

    participants.sort(key=lambda item: (item.country.lower(), item.institute.lower(), item.last_name.lower(), item.first_name.lower()))
    logger.info("Duplicates removed/merged: {}", duplicate_count)
    logger.info("Final participant count after deduplication: {}", len(participants))
    return participants
