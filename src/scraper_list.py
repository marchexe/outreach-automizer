from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlencode

from loguru import logger
from playwright.async_api import BrowserContext, Page, TimeoutError as PlaywrightTimeoutError

from . import config
from .models import ListParticipantRow
from .parser import absolute_url, detail_url, normalize_author, participant_id_from_url


@dataclass
class ListScrapeResult:
    rows: list[ListParticipantRow] = field(default_factory=list)
    zero_row_queries: list[str] = field(default_factory=list)
    debug_artifacts_created: list[str] = field(default_factory=list)


async def scrape_all_lists(
    context: BrowserContext,
    queries: list[str],
    *,
    limit_list_rows: int | None = None,
    debug: bool = False,
    output_path: Path = config.LIST_ROWS_PATH,
) -> ListScrapeResult:
    result = ListScrapeResult()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("", encoding="utf-8")

    for query in queries:
        query_rows, artifacts = await scrape_query(
            context,
            query,
            limit_list_rows=limit_list_rows,
            debug=debug,
        )
        result.rows.extend(query_rows)
        result.debug_artifacts_created.extend(artifacts)
        if not query_rows:
            result.zero_row_queries.append(query)
        with output_path.open("a", encoding="utf-8") as handle:
            for row in query_rows:
                handle.write(row.model_dump_json() + "\n")
        logger.info("Query '{}' produced {} list rows", query, len(query_rows))

    logger.info("Collected {} raw list rows across {} queries", len(result.rows), len(queries))
    return result


async def scrape_query(
    context: BrowserContext,
    query: str,
    *,
    limit_list_rows: int | None = None,
    debug: bool = False,
) -> tuple[list[ListParticipantRow], list[str]]:
    last_error: Exception | None = None
    for attempt in range(1, config.RETRIES + 1):
        try:
            return await _scrape_query_once(
                context,
                query,
                limit_list_rows=limit_list_rows,
                debug=debug,
            )
        except Exception as exc:
            last_error = exc
            logger.warning("Query '{}' attempt {}/{} failed: {}", query, attempt, config.RETRIES, exc)
            await asyncio.sleep(config.RETRY_BACKOFF_SECONDS * attempt)
    raise RuntimeError(f"Unable to scrape list query {query}") from last_error


async def _scrape_query_once(
    context: BrowserContext,
    query: str,
    *,
    limit_list_rows: int | None = None,
    debug: bool = False,
) -> tuple[list[ListParticipantRow], list[str]]:
    page = await context.new_page()
    page.set_default_timeout(config.TIMEOUT_MS)
    url = f"{config.LIST_URL}?{urlencode({'q': query})}"
    rows: list[ListParticipantRow] = []
    artifacts: list[str] = []

    try:
        await _goto_with_retries(page, url)
        await _wait_for_list_controls(page)
        await _ensure_author_filter_all(page)
        await _set_largest_page_size(page)
        await _wait_for_result_state(page)

        page_number = 1
        seen_page_signatures: set[str] = set()
        while True:
            await _wait_for_result_state(page)
            page_rows = await _extract_table_rows(page, query)
            if not page_rows and page_number == 1:
                logger.warning("Query '{}' returned zero rows; retrying with search input submission", query)
                await _submit_search_input(page, query)
                await _wait_for_result_state(page, require_settled_delay=True)
                page_rows = await _extract_table_rows(page, query)
                if not page_rows:
                    artifacts = await _save_debug_artifacts(page, query)
                    await _log_page_diagnostics(page, query)
            signature = "|".join(f"{row.participant_id}:{row.experiment}" for row in page_rows)
            if signature and signature in seen_page_signatures:
                logger.warning("Stopping query '{}' after repeated page signature on page {}", query, page_number)
                break
            seen_page_signatures.add(signature)
            rows.extend(page_rows)
            logger.info("Query '{}' page {} yielded {} rows", query, page_number, len(page_rows))

            if limit_list_rows is not None and len(rows) >= limit_list_rows:
                rows = rows[:limit_list_rows]
                logger.info("Query '{}' reached --limit-list-rows {}", query, limit_list_rows)
                break
            if not await _go_to_next_page(page):
                break
            page_number += 1

        logger.info("Query '{}' complete after {} pages", query, page_number)
        if debug:
            await _log_page_diagnostics(page, query)
        return rows, artifacts
    finally:
        await page.close()


async def _goto_with_retries(page: Page, url: str) -> None:
    last_error: Exception | None = None
    for attempt in range(1, config.RETRIES + 1):
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=config.NAVIGATION_TIMEOUT_MS)
            await _wait_for_network_quiet(page)
            return
        except Exception as exc:  # Playwright raises several transport-specific subclasses.
            last_error = exc
            logger.warning("List navigation attempt {}/{} failed for {}: {}", attempt, config.RETRIES, url, exc)
            if page.is_closed():
                break
            await asyncio.sleep(config.RETRY_BACKOFF_SECONDS * attempt)
    raise RuntimeError(f"Unable to load list page {url}") from last_error


async def _set_largest_page_size(page: Page) -> None:
    for value in ("1000", "500"):
        if await _select_page_size(page, value):
            logger.info("Rows per page set to {}", value)
            await _wait_for_network_quiet(page)
            return
    logger.warning("Could not change rows per page; continuing with default page size")


async def _wait_for_list_controls(page: Page) -> None:
    try:
        await page.locator("#searchCriteria").wait_for(timeout=config.TIMEOUT_MS)
        await page.locator("select#author, select[name='author']").first.wait_for(timeout=config.TIMEOUT_MS)
        await page.locator("table").first.wait_for(timeout=config.TIMEOUT_MS)
    except PlaywrightTimeoutError:
        logger.warning("List controls did not fully mount before timeout; continuing with available DOM")


async def _select_page_size(page: Page, value: str) -> bool:
    try:
        native = page.locator("select").filter(has=page.locator(f"option[value='{value}']")).first
        if await native.count():
            await native.select_option(value)
            return True
    except Exception:
        pass

    for locator in (
        page.get_by_label("Rows per page"),
        page.get_by_role("combobox", name="Rows per page"),
        page.locator("[aria-haspopup='listbox']").last,
    ):
        try:
            if await locator.count() == 0:
                continue
            await locator.click()
            option = page.get_by_role("option", name=value, exact=True)
            await option.click(timeout=5_000)
            return True
        except Exception:
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass
    return False


async def _wait_for_result_state(page: Page, *, require_settled_delay: bool = False) -> None:
    await page.locator("table").first.wait_for(timeout=config.TIMEOUT_MS)
    pagination = page.locator(".MuiTablePagination-displayedRows").first
    try:
        await pagination.wait_for(timeout=config.TIMEOUT_MS)
    except PlaywrightTimeoutError:
        logger.debug("Pagination text did not appear before timeout")

    await page.wait_for_timeout(1_500 if require_settled_delay else 750)

    try:
        await page.wait_for_function(
            """
            () => {
              const rows = document.querySelectorAll("table tbody tr").length;
              const pagination = document.querySelector(".MuiTablePagination-displayedRows");
              const text = (pagination && pagination.textContent || "").trim();
              return rows > 0 || /(?:0\\s*[–-]\\s*0|0)\\s+of\\s+0/i.test(text);
            }
            """,
            timeout=config.TIMEOUT_MS,
        )
    except PlaywrightTimeoutError:
        logger.debug("Table did not settle into rows or an explicit zero state before timeout")


async def _extract_table_rows(page: Page, query: str) -> list[ListParticipantRow]:
    raw_rows = await page.evaluate(
        """
        () => Array.from(document.querySelectorAll('table tbody tr')).map((row) => {
          const cells = Array.from(row.querySelectorAll('td')).map((cell) =>
            (cell.innerText || '').replace(/\\s+/g, ' ').trim()
          );
          const link = row.querySelector("a[href*='/participant/detail']");
          const instituteLink = row.querySelector("a[href*='/institute/detail']");
          return {
            cells,
            href: link ? link.getAttribute('href') : '',
            instituteHref: instituteLink ? instituteLink.getAttribute('href') : ''
          };
        })
        """
    )
    parsed: list[ListParticipantRow] = []
    for raw in raw_rows:
        cells = raw.get("cells", [])
        href = absolute_url(raw.get("href", ""))
        institute_url = absolute_url(raw.get("instituteHref", "")) if raw.get("instituteHref") else ""
        institute_id = participant_id_from_url(institute_url)
        participant_id = participant_id_from_url(href)
        if not participant_id or len(cells) < 5:
            continue
        try:
            parsed.append(
                ListParticipantRow(
                    participant_id=participant_id,
                    full_name=cells[0],
                    institute=cells[1],
                    institute_id=institute_id,
                    institute_url=institute_url,
                    country=cells[2],
                    experiment=cells[3],
                    author=normalize_author(cells[4]),
                    greybook_url=href or detail_url(participant_id),
                    source_query=query,
                )
            )
        except Exception as exc:
            logger.warning("Skipping malformed list row for query '{}': {} ({})", query, json.dumps(raw), exc)
    return parsed


async def _go_to_next_page(page: Page) -> bool:
    candidates = [
        page.get_by_label("Go to next page"),
        page.get_by_role("button", name="Go to next page"),
        page.get_by_role("button", name="next page"),
        page.locator("button[aria-label*='next' i]").last,
    ]
    for button in candidates:
        try:
            if await button.count() == 0:
                continue
            selected = button.first
            disabled = await selected.is_disabled()
            aria_disabled = (await selected.get_attribute("aria-disabled")) == "true"
            if disabled or aria_disabled:
                return False
            await selected.click()
            await _wait_for_network_quiet(page)
            await page.wait_for_timeout(500)
            return True
        except Exception:
            continue
    return False


async def _submit_search_input(page: Page, query: str) -> None:
    search_input = page.locator("#searchCriteria").first
    if await search_input.count() == 0:
        logger.warning("Search input not found while retrying query '{}'", query)
        return
    await search_input.fill(query)
    await search_input.press("Enter")
    await _wait_for_network_quiet(page)


async def _ensure_author_filter_all(page: Page) -> None:
    author_filter = page.locator("select#author, select[name='author']").first
    if await author_filter.count() == 0:
        logger.warning("Author filter not found; continuing with page default")
        return
    if await author_filter.input_value() != "Y,N":
        await author_filter.select_option("Y,N")
        await _wait_for_network_quiet(page)
    logger.info("Author filter set to All")


async def _save_debug_artifacts(page: Page, query: str) -> list[str]:
    config.DEBUG_DIR.mkdir(parents=True, exist_ok=True)
    safe_query = re.sub(r"[^A-Za-z0-9_.-]+", "_", query).strip("_") or "query"
    html_path = config.DEBUG_DIR / f"{safe_query}_page.html"
    screenshot_path = config.DEBUG_DIR / f"{safe_query}_screenshot.png"
    body_path = config.DEBUG_DIR / f"{safe_query}_body_text.txt"
    html_path.write_text(await page.content(), encoding="utf-8")
    body_path.write_text(await page.locator("body").inner_text(), encoding="utf-8")
    await page.screenshot(path=screenshot_path, full_page=True)
    artifacts = [str(html_path), str(screenshot_path), str(body_path)]
    logger.warning("Saved zero-row debug artifacts for query '{}': {}", query, artifacts)
    return artifacts


async def _log_page_diagnostics(page: Page, query: str) -> None:
    diagnostics = await page.evaluate(
        """
        () => {
          const value = (selector) => {
            const node = document.querySelector(selector);
            return node ? (node.value || node.textContent || '').replace(/\\s+/g, ' ').trim() : '';
          };
          const selects = Array.from(document.querySelectorAll("select, [role='combobox']"));
          const selectInfo = selects.map((node) => ({
            label: node.getAttribute('aria-label') || node.getAttribute('name') || '',
            value: node.value || node.textContent || ''
          }));
          return {
            searchInput: value("#searchCriteria"),
            pagination: value(".MuiTablePagination-displayedRows"),
            rowsPerPage: selectInfo.find((item) => /rows per page/i.test(item.label))?.value || selectInfo.at(-1)?.value || '',
            authorFilter: selectInfo.find((item) => /author/i.test(item.label))?.value || '',
            rowCount: document.querySelectorAll("table tbody tr").length,
            bodyText: (document.body.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 500)
          };
        }
        """
    )
    logger.info(
        "Diagnostics query='{}' url='{}' search_input='{}' pagination='{}' rows_per_page='{}' "
        "author_filter='{}' table_rows={} body_text='{}'",
        query,
        page.url,
        diagnostics["searchInput"],
        diagnostics["pagination"],
        diagnostics["rowsPerPage"],
        diagnostics["authorFilter"],
        diagnostics["rowCount"],
        diagnostics["bodyText"],
    )


async def _wait_for_network_quiet(page: Page) -> None:
    try:
        await page.wait_for_load_state("networkidle", timeout=10_000)
    except PlaywrightTimeoutError:
        logger.debug("Network did not become idle; continuing after DOM readiness")
