from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from loguru import logger
from playwright.async_api import BrowserContext, Error as PlaywrightError, Page, TimeoutError as PlaywrightTimeoutError
from pydantic import ValidationError

from . import config
from .models import ListParticipantRow, ParticipantDetail
from .parser import detail_url, normalize_author, split_experiments


@dataclass
class DetailScrapeResult:
    details: list[ParticipantDetail] = field(default_factory=list)
    already_in_processed_csv: int = 0
    already_in_checkpoint: int = 0
    detail_pages_scraped_this_run: int = 0
    emails_found_this_run: int = 0


class DetailBrowserClosedError(RuntimeError):
    def __init__(self, result: DetailScrapeResult) -> None:
        super().__init__("Browser closed during detail scraping")
        self.result = result


async def scrape_details(
    context: BrowserContext,
    list_rows: Iterable[ListParticipantRow],
    *,
    existing_participant_ids: set[str] | None = None,
    limit_details: int | None = None,
    force_rescrape: bool = False,
    resume: bool = True,
    checkpoint_path: Path = config.DETAIL_CHECKPOINT_PATH,
    failed_path: Path = config.DETAIL_FAILED_PATH,
) -> DetailScrapeResult:
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    completed = _load_checkpoint(checkpoint_path) if resume and not force_rescrape else {}
    existing_participant_ids = existing_participant_ids or set()

    unique_ids = sorted({row.participant_id for row in list_rows if row.participant_id})
    processed_ids = set() if force_rescrape else existing_participant_ids
    checkpoint_ids = set() if force_rescrape else set(completed)
    already_processed = len(set(unique_ids) & processed_ids)
    already_checkpointed = len((set(unique_ids) - processed_ids) & checkpoint_ids)
    pending_ids = [
        participant_id
        for participant_id in unique_ids
        if participant_id not in processed_ids and participant_id not in checkpoint_ids
    ]
    if limit_details is not None:
        pending_ids = pending_ids[:limit_details]

    result = DetailScrapeResult(
        details=[completed[participant_id] for participant_id in unique_ids if participant_id in checkpoint_ids],
        already_in_processed_csv=already_processed,
        already_in_checkpoint=already_checkpointed,
    )
    logger.info("Already in processed CSV: {}", already_processed)
    logger.info("Already in checkpoint: {}", already_checkpointed)
    logger.info("Pending detail pages: {}", len(pending_ids))
    logger.info(
        "Detail scrape has {} unique participants, {} already processed, {} checkpointed, {} pending",
        len(unique_ids),
        already_processed,
        already_checkpointed,
        len(pending_ids),
    )

    lock = asyncio.Lock()
    fatal_event = asyncio.Event()
    fatal_errors: list[Exception] = []
    counter = {"processed": 0, "emails": 0}
    queue: asyncio.Queue[str] = asyncio.Queue()
    for participant_id in pending_ids:
        queue.put_nowait(participant_id)

    async def worker(worker_id: int) -> None:
        try:
            page = await context.new_page()
        except PlaywrightError as exc:
            if not _is_target_closed_error(exc):
                raise
            fatal_errors.append(exc)
            fatal_event.set()
            return
        page.set_default_timeout(config.TIMEOUT_MS)
        worker_processed = 0
        try:
            while not fatal_event.is_set():
                try:
                    if worker_processed and worker_processed % config.DETAIL_PAGE_RECYCLE_EVERY == 0:
                        await _close_page(page)
                        page = await context.new_page()
                        page.set_default_timeout(config.TIMEOUT_MS)
                    participant_id = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                except PlaywrightError as exc:
                    if not _is_target_closed_error(exc):
                        raise
                    logger.error("Worker {} could not recycle its browser page; requesting browser restart", worker_id)
                    fatal_errors.append(exc)
                    fatal_event.set()
                    return
                try:
                    async with lock:
                        result.detail_pages_scraped_this_run += 1
                    detail = await scrape_detail(page, participant_id)
                    if detail:
                        async with lock:
                            result.details.append(detail)
                            result.emails_found_this_run += 1
                            counter["emails"] += 1
                            with checkpoint_path.open("a", encoding="utf-8") as handle:
                                handle.write(detail.model_dump_json() + "\n")
                    else:
                        await _write_failed(failed_path, participant_id, "missing_email")
                except PlaywrightError as exc:
                    if not _is_target_closed_error(exc):
                        raise
                    logger.error("Worker {} lost its browser page; requesting browser restart", worker_id)
                    fatal_errors.append(exc)
                    fatal_event.set()
                    return
                except Exception as exc:
                    logger.exception("Worker {} failed participant {}: {}", worker_id, participant_id, exc)
                    await _write_failed(failed_path, participant_id, str(exc))
                finally:
                    worker_processed += 1
                    async with lock:
                        counter["processed"] += 1
                        if counter["processed"] % config.SAVE_EVERY == 0:
                            logger.info(
                                "Detail progress: {} processed this run, {} emails found total",
                                counter["processed"],
                                counter["emails"],
                            )
                    queue.task_done()
        finally:
            if not page.is_closed():
                await _close_page(page)

    workers = [asyncio.create_task(worker(i + 1)) for i in range(config.MAX_WORKERS)]
    await asyncio.gather(*workers)
    if fatal_errors:
        raise DetailBrowserClosedError(result)

    logger.info(
        "Detail scrape complete: {} pages scraped this run, {} new emails found",
        result.detail_pages_scraped_this_run,
        result.emails_found_this_run,
    )
    return result


async def scrape_detail(page: Page, participant_id: str) -> ParticipantDetail | None:
    url = detail_url(participant_id)
    last_error: Exception | None = None
    for attempt in range(1, config.RETRIES + 1):
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=config.NAVIGATION_TIMEOUT_MS)
            await _wait_for_network_quiet(page)
            await _wait_for_detail_content(page, participant_id)
            raw = await _extract_detail(page)
            raw["participant_id"] = participant_id
            raw["greybook_url"] = url
            raw["author"] = normalize_author(raw.get("author", ""))
            raw["experiments"] = split_experiments(raw.get("experiments", []))
            if not raw.get("email"):
                logger.info("Skipping participant {} without email", participant_id)
                return None
            return ParticipantDetail(**raw)
        except ValidationError as exc:
            logger.warning("Invalid detail for participant {}: {}", participant_id, exc)
            return None
        except Exception as exc:
            if _is_target_closed_error(exc):
                raise
            last_error = exc
            logger.warning(
                "Detail attempt {}/{} failed for participant {}: {}",
                attempt,
                config.RETRIES,
                participant_id,
                exc,
            )
            await asyncio.sleep(config.RETRY_BACKOFF_SECONDS * attempt)
    raise RuntimeError(f"Unable to scrape participant {participant_id}") from last_error


def _is_target_closed_error(exc: Exception) -> bool:
    return "target page, context or browser has been closed" in str(exc).lower()


async def _extract_detail(page: Page) -> dict[str, object]:
    return await asyncio.wait_for(
        page.evaluate(
            """
        () => {
          const text = (node) => (node && node.innerText || '').replace(/\\s+/g, ' ').trim();
          const emailLink = document.querySelector("a[href^='mailto:']");
          const email = emailLink ? emailLink.getAttribute('href').replace(/^mailto:/i, '').split('?')[0].trim() : '';

          let fullName = '';
          if (emailLink) {
            const infoBlock = emailLink.closest("div[class*='ParticipationInfo_container']") || emailLink.closest('div');
            const headings = Array.from((infoBlock || document).querySelectorAll('h1, h2, h3')).map(text).filter(Boolean);
            fullName = headings.find((heading) => !heading.includes('@')) || '';
          }

          const participationTables = Array.from(document.querySelectorAll('table')).map((table) => {
            const headers = Array.from(table.querySelectorAll('thead th')).map(text);
            const rows = Array.from(table.querySelectorAll('tbody tr')).map((row) => {
              const instituteLink = row.querySelector("a[href*='/institute/detail']");
              return {
                cells: Array.from(row.querySelectorAll('td')).map(text),
                instituteUrl: instituteLink ? instituteLink.href : ''
              };
            });
            return { headers, rows };
          });

          const activeTable = participationTables.find((table) =>
            table.headers.includes('Institute Name') &&
            table.headers.includes('Experiment Name') &&
            table.headers.includes('Author')
          );

          const institutes = [];
          const instituteIds = [];
          const instituteUrls = [];
          const experiments = [];
          const authors = [];
          if (activeTable) {
            const instituteIndex = activeTable.headers.indexOf('Institute Name');
            const experimentIndex = activeTable.headers.indexOf('Experiment Name');
            const authorIndex = activeTable.headers.indexOf('Author');
            for (const row of activeTable.rows) {
              if (instituteIndex >= 0 && row.cells[instituteIndex]) institutes.push(row.cells[instituteIndex]);
              if (experimentIndex >= 0 && row.cells[experimentIndex]) experiments.push(row.cells[experimentIndex]);
              if (authorIndex >= 0 && row.cells[authorIndex]) authors.push(row.cells[authorIndex]);
              if (row.instituteUrl) {
                instituteUrls.push(row.instituteUrl);
                const id = new URL(row.instituteUrl).searchParams.get('id') || '';
                if (id) instituteIds.push(id);
              }
            }
          }

          if (!fullName) {
            fullName = text(document.querySelector("div[class*='ParticipationInfo_container'] h2"));
          }

          return {
            full_name: fullName,
            email,
            institute: institutes.find(Boolean) || '',
            institute_id: instituteIds.find(Boolean) || '',
            institute_url: instituteUrls.find(Boolean) || '',
            author: authors.includes('Y') ? 'Y' : (authors.find(Boolean) || ''),
            experiments
          };
        }
            """
        ),
        timeout=config.TIMEOUT_MS / 1000,
    )


async def _wait_for_detail_content(page: Page, participant_id: str) -> None:
    try:
        await page.locator("a[href^='mailto:'], table").first.wait_for(timeout=config.TIMEOUT_MS)
    except PlaywrightTimeoutError:
        logger.debug("Participant {} detail content did not appear before timeout", participant_id)


async def _wait_for_network_quiet(page: Page) -> None:
    try:
        await page.wait_for_load_state("networkidle", timeout=10_000)
    except PlaywrightTimeoutError:
        logger.debug("Network did not become idle; continuing after DOM readiness")


async def _close_page(page: Page) -> None:
    try:
        await asyncio.wait_for(page.close(), timeout=5)
    except Exception:
        pass


def _load_checkpoint(path: Path) -> dict[str, ParticipantDetail]:
    if not path.exists():
        return {}
    loaded: dict[str, ParticipantDetail] = {}
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                detail = ParticipantDetail(**json.loads(line))
                if _is_stale_checkpoint_detail(detail):
                    logger.warning("Ignoring stale checkpoint detail for participant {}", detail.participant_id)
                    continue
                loaded[detail.participant_id] = detail
            except Exception as exc:
                logger.warning("Ignoring malformed checkpoint line: {}", exc)
    return loaded


def _is_stale_checkpoint_detail(detail: ParticipantDetail) -> bool:
    return (
        detail.full_name.lower() == "the cern experimental programme"
        or detail.institute.lower() == "program; experiment name; title; author"
    )


async def _write_failed(path: Path, participant_id: str, reason: str) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"participant_id": participant_id, "reason": reason}, ensure_ascii=False) + "\n")
