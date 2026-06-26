from __future__ import annotations

import argparse
import csv
import importlib.util
import sys
from dataclasses import dataclass
from pathlib import Path

from . import config, email_config
from .env import load_project_env
from .gmail_auth import CREDENTIALS_PATH, TOKEN_PATH


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate local readiness for scraping and Gmail draft creation.")
    parser.add_argument(
        "--gmail",
        action="store_true",
        help="Also check Gmail OAuth files and GMAIL_SENDER. Does not authenticate.",
    )
    return parser.parse_args()


def check_python() -> Check:
    version = sys.version_info
    ok = version >= (3, 12)
    return Check("python", ok, f"{version.major}.{version.minor}.{version.micro}")


def check_dependency(module_name: str, package_name: str | None = None) -> Check:
    ok = importlib.util.find_spec(module_name) is not None
    return Check(package_name or module_name, ok, "installed" if ok else "missing")


def check_csv(path: Path, required_columns: set[str]) -> Check:
    if not path.exists():
        return Check(path.name, False, f"missing: {path}")
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        columns = set(reader.fieldnames or [])
        missing = sorted(required_columns - columns)
        rows = sum(1 for _ in reader)
    if missing:
        return Check(path.name, False, f"missing columns: {', '.join(missing)}")
    return Check(path.name, True, f"{rows} rows")


def check_directory(path: Path) -> Check:
    ok = path.exists() and path.is_dir()
    return Check(path.name, ok, str(path) if ok else f"missing: {path}")


def check_attachments() -> Check:
    paths = [config.PROJECT_ROOT / path for path in email_config.ATTACHMENTS]
    missing = [str(path) for path in paths if not path.is_file()]
    if missing:
        return Check("attachments", False, "missing: " + ", ".join(missing))
    return Check("attachments", True, f"{len(paths)} files")


def check_gmail_sender() -> Check:
    load_project_env()
    import os

    sender = os.getenv("GMAIL_SENDER", "").strip()
    return Check("GMAIL_SENDER", bool(sender), sender or "missing")


def check_file(name: str, path: Path) -> Check:
    return Check(name, path.is_file(), str(path) if path.is_file() else f"missing: {path}")


def run(args: argparse.Namespace) -> int:
    checks = [
        check_python(),
        check_dependency("playwright"),
        check_dependency("pandas"),
        check_dependency("pydantic"),
        check_dependency("loguru"),
        check_directory(config.DATA_DIR),
        check_directory(config.OUTREACH_DIR),
        check_csv(
            config.RESEARCHER_CONTACTS_PATH,
            {"email", "first_name", "university_display_name"},
        ),
        check_csv(config.UNIVERSITY_MAPPING_PATH, {"university_name", "display_name"}),
        check_attachments(),
    ]
    if args.gmail:
        checks.extend(
            [
                check_dependency("googleapiclient", "google-api-python-client"),
                check_dependency("google_auth_oauthlib", "google-auth-oauthlib"),
                check_gmail_sender(),
                check_file("credentials.json", CREDENTIALS_PATH),
                Check("token.json", True, str(TOKEN_PATH) if TOKEN_PATH.exists() else "will be created on first OAuth login"),
            ]
        )

    for check in checks:
        status = "OK" if check.ok else "FAIL"
        print(f"{status:4} {check.name}: {check.detail}")

    return 0 if all(check.ok for check in checks) else 1


def main() -> None:
    raise SystemExit(run(parse_args()))


if __name__ == "__main__":
    main()
