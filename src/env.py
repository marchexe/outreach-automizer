from __future__ import annotations

import os
import shlex
from pathlib import Path

from . import config


def load_project_env(path: Path | None = None) -> None:
    path = path or config.PROJECT_ROOT / ".env"
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line.removeprefix("export ").strip()
        key, separator, value = line.partition("=")
        if not separator or not key.strip():
            continue
        parsed = shlex.split(value, comments=True)
        os.environ.setdefault(key.strip(), parsed[0] if parsed else "")
