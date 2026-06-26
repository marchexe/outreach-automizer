from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).replace("\xa0", " ").split()).strip()


class ListParticipantRow(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    participant_id: str
    full_name: str
    institute: str = ""
    institute_id: str = ""
    institute_url: str = ""
    country: str = ""
    experiment: str = ""
    author: str = ""
    greybook_url: str
    source_query: str

    @field_validator("*", mode="before")
    @classmethod
    def clean_strings(cls, value: Any) -> Any:
        return _clean(value) if isinstance(value, str) or value is None else value


class ParticipantDetail(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    participant_id: str
    full_name: str
    email: EmailStr
    institute: str = ""
    institute_id: str = ""
    institute_url: str = ""
    author: str = ""
    experiments: list[str] = Field(default_factory=list)
    greybook_url: str

    @field_validator(
        "participant_id",
        "full_name",
        "institute",
        "institute_id",
        "institute_url",
        "author",
        "greybook_url",
        mode="before",
    )
    @classmethod
    def clean_strings(cls, value: Any) -> Any:
        return _clean(value)

    @field_validator("experiments", mode="before")
    @classmethod
    def clean_experiments(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            items = value.replace(",", ";").split(";")
        else:
            items = list(value)
        seen: set[str] = set()
        cleaned: list[str] = []
        for item in items:
            experiment = _clean(item)
            key = experiment.upper()
            if experiment and key not in seen:
                seen.add(key)
                cleaned.append(experiment)
        return cleaned


class OutreachParticipant(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    first_name: str = ""
    last_name: str = ""
    full_name: str
    email: EmailStr
    institute: str = ""
    institute_id: str = ""
    institute_url: str = ""
    country: str = ""
    experiments: str = ""
    author: str = ""
    participant_id: str
    greybook_url: str
