from __future__ import annotations

import re
from urllib.parse import parse_qs, urljoin, urlparse

from . import config


EXPERIMENT_SPLIT_RE = re.compile(r"\s*(?:;|,|\n|\|)\s*")


def participant_id_from_url(url: str) -> str:
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    participant_id = query.get("id", [""])[0].strip()
    if participant_id:
        return participant_id
    match = re.search(r"(?:id=|/)(\d{3,})", url)
    return match.group(1) if match else ""


def detail_url(participant_id: str) -> str:
    return config.DETAIL_URL.format(participant_id=participant_id)


def absolute_url(url: str) -> str:
    return urljoin(config.BASE_URL, url)


def normalize_author(value: str) -> str:
    normalized = " ".join((value or "").split()).upper()
    if normalized in {"Y", "YES", "TRUE", "AUTHOR"}:
        return "Y"
    if normalized in {"N", "NO", "FALSE", "NON-AUTHOR", "NON AUTHOR"}:
        return "N"
    return normalized[:1] if normalized[:1] in {"Y", "N"} else normalized


def split_experiments(value: str | list[str]) -> list[str]:
    if isinstance(value, list):
        raw = value
    else:
        raw = EXPERIMENT_SPLIT_RE.split(value or "")
    seen: set[str] = set()
    experiments: list[str] = []
    for item in raw:
        experiment = " ".join(str(item).split()).strip()
        key = experiment.upper()
        if experiment and key not in seen:
            seen.add(key)
            experiments.append(experiment)
    return experiments


def split_name(full_name: str) -> tuple[str, str]:
    parts = [part for part in " ".join(full_name.split()).split(" ") if part]
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], " ".join(parts[1:])


def first_non_empty(*values: str | None) -> str:
    for value in values:
        cleaned = " ".join((value or "").split()).strip()
        if cleaned:
            return cleaned
    return ""

