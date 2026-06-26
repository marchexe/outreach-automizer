from __future__ import annotations

import csv
from functools import lru_cache
from pathlib import Path
from typing import Mapping

from . import config

MAPPING_COLUMNS = ["university_name", "display_name"]


def clean(value: object) -> str:
    if value is None:
        return ""
    return " ".join(str(value).replace("\xa0", " ").split()).strip()


def get_university_name(record: Mapping[str, object]) -> str:
    return clean(record.get("parent_institution_name")) or clean(
        record.get("raw_institute_name") or record.get("raw_institute") or record.get("institute")
    )


def get_university_display_name(
    record_or_name: Mapping[str, object] | object,
    *,
    default: str = "",
) -> str:
    university_name = (
        get_university_name(record_or_name)
        if isinstance(record_or_name, Mapping)
        else clean(record_or_name)
    )
    return _load_mapping().get(university_name) or university_name or default


def clear_mapping_cache() -> None:
    _load_mapping.cache_clear()


def load_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return [
            {key: clean(value) for key, value in row.items()}
            for row in csv.DictReader(handle)
        ]


def write_rows(path: Path, columns: list[str], rows: list[dict[str, str]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows({column: row.get(column, "") for column in columns} for row in rows)
    return path


@lru_cache(maxsize=1)
def _load_mapping(path: Path = config.UNIVERSITY_MAPPING_PATH) -> dict[str, str]:
    return {
        row["university_name"]: row["display_name"]
        for row in load_rows(path)
        if row.get("university_name") and row.get("display_name")
    }
