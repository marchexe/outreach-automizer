"""Shareable default configuration for the Gmail draft outreach campaign."""

from __future__ import annotations

import os
from pathlib import Path

from . import config
from .env import load_project_env


load_project_env()

SUBJECT = "Research Visit Inquiry"

# Paths are resolved relative to the project root.
ATTACHMENTS = [
    "attachments/CV.pdf",
    "attachments/Recommendation_Letter.pdf",
]

EMAIL_TEMPLATE = """\
Dear {first_name},

I found your contact details in the CERN Grey Book while looking at researchers affiliated with {email_institution_name}.

I am writing to ask whether there might be an opportunity to contribute to your group, either through an ongoing project or by assisting wherever an extra pair of hands would be useful.

Briefly introduce yourself here and explain why this group is relevant to your work.

Add one or two concrete project details and links here.

For your reference, I have attached my CV and supporting materials.

Thank you for your time and consideration.

Best regards,
Your Name
"""

SUBJECT = os.getenv("EMAIL_SUBJECT", SUBJECT).strip() or SUBJECT

_attachment_value = os.getenv("EMAIL_ATTACHMENTS", "").strip()
if _attachment_value:
    ATTACHMENTS = [item.strip() for item in _attachment_value.split(",") if item.strip()]

_template_path = os.getenv("EMAIL_TEMPLATE_PATH", "").strip()
_template_value = os.getenv("EMAIL_TEMPLATE", "").strip()
if _template_path:
    path = Path(_template_path)
    if not path.is_absolute():
        path = config.PROJECT_ROOT / path
    EMAIL_TEMPLATE = path.read_text(encoding="utf-8")
elif _template_value:
    EMAIL_TEMPLATE = _template_value.replace("\\n", "\n")
