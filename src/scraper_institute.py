from __future__ import annotations

import argparse
import asyncio
import csv
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

from loguru import logger
from playwright.async_api import Page, TimeoutError as PlaywrightTimeoutError, async_playwright

from . import config


INSTITUTE_COLUMNS = [
    "institute_id",
    "raw_institute_name",
    "parent_institution_name",
    "parent_institution_id",
    "parent_institution_url",
    "external_url",
    "country",
    "town",
    "institute_email",
    "research_type",
    "research_program",
    "experiment_program_coordinator_email",
    "contact_person",
    "total_participants",
    "users",
    "external_participants",
    "other_participants",
    "institute_url",
]

@dataclass
class InstituteEnrichmentReport:
    total_unique_institutes: int = 0
    already_enriched: int = 0
    scraped_this_run: int = 0
    failed: int = 0
    parent_institutions_found: int = 0
    contact_records_found: int = 0
    participants_enriched: int = 0
    participants_with_parent_institution: int = 0
    participants_with_institution_display: int = 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Scrape CERN Grey Book institute detail metadata.")
    parser.add_argument("--input", type=Path, default=config.OUTPUT_CSV_PATH, help="Participant CSV with institute IDs.")
    parser.add_argument("--output", type=Path, default=config.INSTITUTES_ENRICHED_PATH, help="Institute enrichment CSV.")
    parser.add_argument("--limit", type=positive_int, default=None, help="Maximum new institute pages to scrape.")
    parser.add_argument("--force", action="store_true", help="Re-scrape institutes already present in the output.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--headless", dest="headless", action="store_true", help="Run Chromium without a UI.")
    mode.add_argument("--headed", dest="headless", action="store_false", help="Show the Chromium window.")
    parser.set_defaults(headless=config.HEADLESS)
    parser.add_argument("--debug", action="store_true", help="Save failed institute HTML, screenshot, and body text.")
    return parser.parse_args()


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


async def run(args: argparse.Namespace) -> InstituteEnrichmentReport:
    participants = load_csv_rows(args.input)
    targets = collect_institute_targets(participants)
    existing = load_existing_institutes(args.output)
    valid_existing_ids = {institute_id for institute_id, row in existing.items() if is_valid_enrichment(row)}
    pending = [
        target
        for institute_id, target in targets.items()
        if args.force or institute_id not in valid_existing_ids
    ]
    if args.limit is not None:
        pending = pending[: args.limit]

    report = InstituteEnrichmentReport(
        total_unique_institutes=len(targets),
        already_enriched=0 if args.force else len(set(targets) & valid_existing_ids),
    )
    logger.info("Institutes loaded: {}", len(targets))
    logger.info("Already enriched: {}", report.already_enriched)
    logger.info("Pending institute pages: {}", len(pending))

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=args.headless)
        context = await browser.new_context(user_agent=config.USER_AGENT, locale="en-US")
        page = await context.new_page()
        page.set_default_timeout(config.TIMEOUT_MS)
        try:
            for target in pending:
                institute_id = target["institute_id"]
                try:
                    row = await scrape_institute_detail(page, institute_id, target["institute_url"])
                    existing[institute_id] = row
                    report.scraped_this_run += 1
                    write_csv_rows(args.output, INSTITUTE_COLUMNS, existing.values())
                    logger.info("Scraped institute {}: {}", institute_id, row["raw_institute_name"])
                except Exception as exc:
                    report.failed += 1
                    logger.error("Failed institute {}: {}", institute_id, exc)
                    if args.debug:
                        try:
                            await save_debug_artifacts(page, institute_id)
                        except Exception as debug_exc:
                            logger.warning("Could not save debug artifacts for institute {}: {}", institute_id, debug_exc)
        finally:
            await close_browser_context(context, browser)

    all_rows = list(existing.values())
    report.parent_institutions_found = sum(bool(row.get("parent_institution_name")) for row in all_rows)
    report.contact_records_found = sum(
        bool(
            row.get("contact_person")
            or row.get("institute_email")
            or row.get("experiment_program_coordinator_email")
        )
        for row in all_rows
    )
    write_report(report)
    logger.info("Scraped successfully this run: {}", report.scraped_this_run)
    logger.info("Failed: {}", report.failed)
    logger.info("Parent institutions found: {}", report.parent_institutions_found)
    logger.info("Contact persons or institute emails found: {}", report.contact_records_found)
    return report


async def scrape_institute_detail(page: Page, institute_id: str, institute_url: str) -> dict[str, str]:
    url = institute_url or institute_detail_url(institute_id)
    last_error: Exception | None = None
    for attempt in range(1, config.RETRIES + 1):
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=config.NAVIGATION_TIMEOUT_MS)
            await wait_for_institute_content(page)
            raw = await extract_institute_detail(page, institute_id)
            raw["institute_id"] = institute_id
            raw["institute_url"] = institute_detail_url(institute_id)
            if not raw.get("raw_institute_name"):
                diagnostics = await get_page_diagnostics(page)
                raise ValueError(f"Institute detail page did not contain a name: {diagnostics}")
            return {column: clean(raw.get(column, "")) for column in INSTITUTE_COLUMNS}
        except Exception as exc:
            last_error = exc
            logger.warning("Institute {} attempt {}/{} failed: {}", institute_id, attempt, config.RETRIES, exc)
            await asyncio.sleep(config.RETRY_BACKOFF_SECONDS * attempt)
    raise RuntimeError(f"Unable to scrape institute {institute_id}") from last_error


async def wait_for_institute_content(page: Page) -> None:
    try:
        await page.wait_for_load_state("networkidle", timeout=10_000)
    except PlaywrightTimeoutError:
        logger.debug("Institute page network did not become idle; waiting for rendered overview")
    await page.wait_for_function(
        """
        () => {
          const route = document.querySelector("div[class*='App_routeContainer']");
          if (!route) return false;
          const title = (route.querySelector('h1')?.innerText || '').trim();
          const nameLabel = Array.from(route.querySelectorAll('span')).find(
            (node) => node.innerText.trim() === 'Name:'
          );
          const nameValue = nameLabel?.parentElement?.innerText
            .replace(nameLabel.innerText, '')
            .trim() || '';
          return Boolean(title || nameValue);
        }
        """,
        timeout=config.TIMEOUT_MS,
    )
    await page.wait_for_timeout(250)


async def get_page_diagnostics(page: Page) -> dict[str, str]:
    return await page.evaluate(
        """
        () => {
          const route = document.querySelector("div[class*='App_routeContainer']");
          return {
            url: location.href,
            title: document.title,
            route_h1: route?.querySelector('h1')?.innerText || '',
            body_excerpt: (document.body.innerText || '').replace(/\\s+/g, ' ').slice(0, 500)
          };
        }
        """
    )


async def extract_institute_detail(page: Page, institute_id: str) -> dict[str, str]:
    return await page.evaluate(
        """
        ({ instituteId, baseUrl }) => {
          const clean = (value) => (value || '').replace(/\\s+/g, ' ').trim();
          const route = document.querySelector("div[class*='App_routeContainer']") || document.body;
          const title = clean(route.querySelector('h1')?.innerText);
          const fields = {};
          for (const label of Array.from(route.querySelectorAll('span'))) {
            const key = clean(label.innerText).replace(/:$/, '');
            if (!key) continue;
            const container = label.parentElement;
            if (!container) continue;
            const value = clean(container.innerText).slice(clean(label.innerText).length).trim();
            if (value || !(key in fields)) fields[key] = value;
          }

          const detailLinks = Array.from(route.querySelectorAll("a[href*='/institute/detail?id=']"));
          const parent = detailLinks.find((link) => {
            const url = new URL(link.getAttribute('href') || '', baseUrl);
            return url.searchParams.get('id') !== instituteId && !link.closest('nav');
          });
          const external = Array.from(route.querySelectorAll("a[data-testid='externalLink']")).find((link) => {
            const href = link.getAttribute('href') || '';
            return /^https?:/i.test(href);
          });
          const countValue = (labelText) => {
            const label = Array.from(route.querySelectorAll('span')).find((node) =>
              clean(node.innerText).replace(/:$/, '').toLowerCase() === labelText.toLowerCase()
            );
            if (!label || !label.parentElement) return '';
            return clean(label.parentElement.innerText).slice(clean(label.innerText).length).trim();
          };
          const parentUrl = parent ? new URL(parent.getAttribute('href') || '', baseUrl).href : '';
          return {
            raw_institute_name: fields['Name'] || title,
            parent_institution_name: clean(parent?.innerText),
            parent_institution_id: parentUrl ? new URL(parentUrl).searchParams.get('id') || '' : '',
            parent_institution_url: parentUrl,
            external_url: external ? new URL(external.getAttribute('href') || '', baseUrl).href : '',
            country: fields['Country'] || '',
            town: fields['Town'] || '',
            institute_email: fields["Institute's Email"] || '',
            research_type: fields['Research Type'] || '',
            research_program: fields['Research Prog.'] || '',
            experiment_program_coordinator_email: fields['Email of Experiment Program Coordinator'] || '',
            contact_person: fields['Contact Person'] || '',
            total_participants: countValue('Total number of participants'),
            users: countValue('Users'),
            external_participants: countValue('External Participants'),
            other_participants: countValue('Other Participants')
          };
        }
        """,
        {"instituteId": institute_id, "baseUrl": config.BASE_URL},
    )


def collect_institute_targets(participants: list[dict[str, str]]) -> dict[str, dict[str, str]]:
    targets: dict[str, dict[str, str]] = {}
    for participant in participants:
        institute_url = clean(participant.get("institute_url", ""))
        institute_id = clean(participant.get("institute_id", "")) or id_from_url(institute_url)
        if not institute_id:
            continue
        targets[institute_id] = {
            "institute_id": institute_id,
            "institute_url": institute_url or institute_detail_url(institute_id),
        }
    return dict(sorted(targets.items()))


def load_existing_institutes(path: Path) -> dict[str, dict[str, str]]:
    return {row["institute_id"]: row for row in load_csv_rows(path) if row.get("institute_id")}


def is_valid_enrichment(row: dict[str, str]) -> bool:
    return bool(row.get("institute_id") and row.get("raw_institute_name"))


def load_csv_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return [{key: clean(value) for key, value in row.items()} for row in csv.DictReader(handle)]


def write_csv_rows(path: Path, columns: list[str], rows: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = sorted(rows, key=lambda row: row.get("institute_id", ""))
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for row in normalized:
            writer.writerow({column: row.get(column, "") for column in columns})


async def save_debug_artifacts(page: Page, institute_id: str) -> None:
    config.INSTITUTE_DEBUG_DIR.mkdir(parents=True, exist_ok=True)
    (config.INSTITUTE_DEBUG_DIR / f"{institute_id}.html").write_text(await page.content(), encoding="utf-8")
    (config.INSTITUTE_DEBUG_DIR / f"{institute_id}.txt").write_text(
        await page.locator("body").inner_text(),
        encoding="utf-8",
    )
    await page.screenshot(path=config.INSTITUTE_DEBUG_DIR / f"{institute_id}.png", full_page=True)


async def close_browser_context(context: object, browser: object) -> None:
    try:
        await context.close()
    except Exception:
        pass
    try:
        await browser.close()
    except Exception:
        pass


def write_report(report: InstituteEnrichmentReport) -> None:
    config.INSTITUTE_ENRICHMENT_REPORT_PATH.write_text(
        json.dumps(asdict(report), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def institute_detail_url(institute_id: str) -> str:
    return f"{config.BASE_URL}/institute/detail?id={institute_id}"


def id_from_url(url: str) -> str:
    return parse_qs(urlparse(url).query).get("id", [""])[0].strip()


def clean(value: object) -> str:
    if value is None:
        return ""
    return " ".join(str(value).replace("\xa0", " ").split()).strip()


def main() -> None:
    asyncio.run(run(parse_args()))


if __name__ == "__main__":
    main()
