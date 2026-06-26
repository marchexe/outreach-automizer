from __future__ import annotations

import base64
import mimetypes
from email.message import EmailMessage
from pathlib import Path


def build_mime_message(
    sender: str,
    recipient: str,
    subject: str,
    body: str,
    attachment_paths: list[str],
    html_body: str = "",
) -> dict[str, dict[str, str]]:
    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)
    if html_body:
        message.add_alternative(html_body, subtype="html")

    for attachment_path in attachment_paths:
        path = Path(attachment_path)
        mime_type, _ = mimetypes.guess_type(path.name)
        maintype, subtype = (mime_type or "application/octet-stream").split("/", maxsplit=1)
        message.add_attachment(
            path.read_bytes(),
            maintype=maintype,
            subtype=subtype,
            filename=path.name,
        )

    raw_message = base64.urlsafe_b64encode(message.as_bytes()).decode()
    return {"message": {"raw": raw_message}}
