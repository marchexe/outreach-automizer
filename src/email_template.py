from __future__ import annotations

import html
import re
from collections import defaultdict
from typing import Mapping

from . import email_config
from .outreach_data import get_university_display_name


SUPPORTED_PLACEHOLDERS = {
    "first_name",
    "last_name",
    "full_name",
    "email",
    "institute",
    "institution_display",
    "parent_institution_name",
    "parent_display_name",
    "email_institution_name",
    "university_name",
    "university_display_name",
    "country",
    "experiments",
    "author",
    "participant_id",
    "greybook_url",
}


def render_email_body(contact: Mapping[str, object], template: str = email_config.EMAIL_TEMPLATE) -> str:
    values: defaultdict[str, str] = defaultdict(str)
    for placeholder in SUPPORTED_PLACEHOLDERS:
        values[placeholder] = _clean(contact.get(placeholder, ""))
    values["university_display_name"] = (
        values["university_display_name"]
        or get_university_display_name({**contact, **values})
    )
    values["email_institution_name"] = values["university_display_name"]
    if not values["first_name"]:
        raise ValueError("Contact is missing first_name")
    if not values["email_institution_name"]:
        raise ValueError("Contact is missing university display name")
    return template.format_map(values)


def render_email_html(body: str) -> str:
    escaped = html.escape(body)
    linked = re.sub(
        r"(https?://[^\s<]+)",
        _linkify_url,
        escaped,
    )
    paragraphs = [paragraph.replace("\n", "<br>\n") for paragraph in linked.split("\n\n")]
    return "\n".join(f"<p>{paragraph}</p>" for paragraph in paragraphs)


def _linkify_url(match: re.Match[str]) -> str:
    url = match.group(1)
    clean_url = url.rstrip(".,;:!?)]}")
    trailing = url[len(clean_url) :]
    return f'<a href="{clean_url}">{clean_url}</a>{trailing}'


def _clean(value: object) -> str:
    if value is None:
        return ""
    return " ".join(str(value).replace("\xa0", " ").split()).strip()
