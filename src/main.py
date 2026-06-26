from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from loguru import logger
from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright

from . import config
from .deduplicate import build_outreach_participants
from .exporter import apply_list_institute_metadata, export_csv, load_existing_csv, merge_participants
from .scraper_detail import DetailBrowserClosedError, DetailScrapeResult, scrape_details
from .scraper_list import scrape_all_lists


@dataclass
class ScrapeReport:
    queries: list[str]
    raw_list_rows: int = 0
    unique_participants_in_lists: int = 0
    already_in_processed_csv: int = 0
    already_in_checkpoint: int = 0
    detail_pages_scraped_this_run: int = 0
    emails_found_this_run: int = 0
    final_csv_rows: int = 0
    zero_row_queries: list[str] = field(default_factory=list)
    debug_artifacts_created: list[str] = field(default_factory=list)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Scrape CERN Grey Book participants into an outreach CSV.")
    parser.add_argument("--queries", nargs="+", default=None, help="Search queries. Defaults to src.config.QUERIES.")
    headless_group = parser.add_mutually_exclusive_group()
    headless_group.add_argument("--headless", dest="headless", action="store_true", help="Run Chromium without a UI.")
    headless_group.add_argument("--headed", dest="headless", action="store_false", help="Show the Chromium window.")
    parser.set_defaults(headless=None)
    parser.add_argument("--limit-list-rows", type=positive_int, default=None, help="Limit list rows per query for debugging.")
    parser.add_argument("--limit-details", type=positive_int, default=None, help="Limit new detail pages scraped this run.")
    parser.add_argument("--skip-details", action="store_true", help="Only scrape list pages.")
    parser.add_argument("--force-rescrape-details", action="store_true", help="Revisit details even when already completed.")
    parser.add_argument("--no-resume", action="store_true", help="Ignore existing CSV and checkpoints for this run.")
    parser.add_argument("--debug", action="store_true", help="Enable verbose logs and zero-row artifacts.")
    return parser.parse_args()


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def setup_logging(debug: bool = False) -> None:
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger.remove()
    logger.add(sys.stderr, level="DEBUG" if debug else "INFO", enqueue=True)
    logger.add(
        config.LOG_DIR / "greybook_outreach.log",
        level="DEBUG",
        rotation="10 MB",
        retention="14 days",
        enqueue=True,
        backtrace=True,
        diagnose=False,
    )


def write_report(report: ScrapeReport, path: Path = config.SCRAPE_REPORT_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(report), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    logger.info("Scrape report written to {}", path)


async def run(args: argparse.Namespace) -> None:
    setup_logging(args.debug)
    for path in (config.RAW_DIR, config.PROCESSED_DIR, config.LOG_DIR, config.DEBUG_DIR):
        path.mkdir(parents=True, exist_ok=True)

    queries = args.queries or config.QUERIES
    headless = config.HEADLESS if args.headless is None else args.headless
    report = ScrapeReport(queries=queries)
    existing = [] if args.no_resume else load_existing_csv()
    existing_ids = {participant.participant_id for participant in existing if participant.participant_id}
    existing_emails = {str(participant.email).lower() for participant in existing}
    logger.info("Starting CERN Grey Book outreach scrape")
    logger.info("Queries: {}", queries)
    logger.info("Existing processed CSV contacts with valid email: {} IDs, {} emails", len(existing_ids), len(existing_emails))

    async with async_playwright() as playwright:
        browser, context = await create_browser_context(playwright, headless)
        try:
            list_result = await scrape_all_lists(
                context,
                queries,
                limit_list_rows=args.limit_list_rows,
                debug=args.debug,
            )
            list_rows = list_result.rows
            list_ids = {row.participant_id for row in list_rows}
            report.raw_list_rows = len(list_rows)
            report.unique_participants_in_lists = len(list_ids)
            report.zero_row_queries = list_result.zero_row_queries
            report.debug_artifacts_created = list_result.debug_artifacts_created
            report.already_in_processed_csv = len(list_ids & existing_ids)
            logger.info("Participants found in lists: {} unique from {} rows", len(list_ids), len(list_rows))

            if args.skip_details:
                participants = apply_list_institute_metadata(existing, list_rows)
                if participants:
                    export_csv(participants)
                report.final_csv_rows = len(participants)
                logger.info(
                    "--skip-details enabled: backfilled list-page institute metadata for {} existing CSV rows",
                    len(participants),
                )
                write_report(report)
                return

            detail_result = DetailScrapeResult()
            scraped_pages = 0
            found_emails = 0
            for browser_attempt in range(1, config.MAX_BROWSER_RESTARTS + 1):
                try:
                    remaining_detail_limit = (
                        None if args.limit_details is None else max(args.limit_details - scraped_pages, 0)
                    )
                    detail_result = await scrape_details(
                        context,
                        list_rows,
                        existing_participant_ids=existing_ids,
                        limit_details=remaining_detail_limit,
                        force_rescrape=args.force_rescrape_details,
                        resume=not args.no_resume,
                    )
                    scraped_pages += detail_result.detail_pages_scraped_this_run
                    found_emails += detail_result.emails_found_this_run
                    break
                except DetailBrowserClosedError as exc:
                    scraped_pages += exc.result.detail_pages_scraped_this_run
                    found_emails += exc.result.emails_found_this_run
                    if browser_attempt == config.MAX_BROWSER_RESTARTS:
                        raise
                    logger.warning(
                        "Chromium closed during detail scraping; restarting browser ({}/{}) and resuming from checkpoint",
                        browser_attempt,
                        config.MAX_BROWSER_RESTARTS,
                    )
                    await close_browser_context(browser, context)
                    browser, context = await create_browser_context(playwright, headless)
            detail_result.detail_pages_scraped_this_run = scraped_pages
            detail_result.emails_found_this_run = found_emails
            report.already_in_processed_csv = detail_result.already_in_processed_csv
            report.already_in_checkpoint = detail_result.already_in_checkpoint
            report.detail_pages_scraped_this_run = detail_result.detail_pages_scraped_this_run
            report.emails_found_this_run = detail_result.emails_found_this_run

            new_participants = build_outreach_participants(list_rows, detail_result.details)
            participants = merge_participants(
                existing,
                new_participants,
                overwrite_existing=args.force_rescrape_details,
            )
            participants = apply_list_institute_metadata(participants, list_rows)
            output_path = export_csv(participants)
            report.final_csv_rows = len(participants)
            write_report(report)
            logger.success("Done. CSV written to {}", output_path)
        finally:
            await close_browser_context(browser, context)


async def create_browser_context(playwright: Playwright, headless: bool) -> tuple[Browser, BrowserContext]:
    browser = await playwright.chromium.launch(headless=headless)
    context = await browser.new_context(
        user_agent=config.USER_AGENT,
        viewport={"width": 1440, "height": 1000},
        locale="en-US",
    )
    return browser, context


async def close_browser_context(browser: Browser, context: BrowserContext) -> None:
    try:
        await asyncio.wait_for(context.close(), timeout=5)
    except Exception:
        pass
    try:
        await asyncio.wait_for(browser.close(), timeout=5)
    except Exception:
        pass


def main() -> None:
    asyncio.run(run(parse_args()))


if __name__ == "__main__":
    main()
