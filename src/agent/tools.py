"""Tool implementations for the job scout agent.

Each public function returns a ToolDef ready to hand to AgentLoop.

Browser sharing strategy:
  read_page_tool() requires a BrowserSession that the caller (scout) owns.
  The same headless browser is reused across all read_page calls in one agent
  run, avoiding the cost of launching a new browser per URL.

  Automated apply is user-triggered via POST /api/jobs/{id}/apply-browser,
  which calls run_application() in a background thread with its own browser.

Deduplication strategy:
  A single mutable set[str] of known job URLs is created at run start in
  scout._run() and threaded through all tool factories.  Every tool that
  saves a job adds the URL to the set; every tool that checks for duplicates
  does an O(1) set lookup instead of a per-URL DB query.

Staleness filtering:
  Greenhouse and Lever API fetchers skip jobs whose posting date is older
  than _STALE_JOB_DAYS days.  Browser-crawled pages carry no date metadata
  so staleness cannot be checked there; startup pruning handles that path.
"""
from __future__ import annotations

import json
import logging
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any

from src.agent.career_navigator import run_career_page_navigator
from src.agent.core import ToolDef
from src.agent.fit_score import (
    calculate_fit,
    listing_experience_gap_too_large,
    listing_is_tech_target,
)
from src.agent.title_reachability import should_skip_unreachable_title
from src.agent.us_location import job_is_us_eligible
from src.ats.detector import detect_ats
from src.career_pages import add_career_page
from src.browser.session import BrowserSession
from src.config import AppConfig
from src.db.repositories import JobRepository, normalize_job_url

logger = logging.getLogger(__name__)

_MAX_CHARS = 8000
_STALE_JOB_DAYS = 15     # jobs posted more than this many days ago are not worth saving
_SEARCH_RECENCY_DAYS = 3 # DuckDuckGo date-from filter: surface jobs posted in the last N days
MIN_FIT_SCORE_TO_SAVE = 20  # heuristic fit (0-100): below this, do not save or auto-apply

_HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/json",
    "Accept-Language": "en-US,en;q=0.9",
}


# ======================================================================
# Tool: search_jobs  (DuckDuckGo HTML — no API key, no browser needed)
# ======================================================================


class _DDGResultParser(HTMLParser):
    """Parse DuckDuckGo HTML search results page."""

    def __init__(self):
        super().__init__()
        self.results: list[dict] = []
        self._in_title = False
        self._in_snippet = False
        self._current: dict = {}

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        cls = attrs_dict.get("class", "")
        if tag == "a" and "result__a" in cls:
            self._in_title = True
            raw_href = attrs_dict.get("href", "")
            # Unwrap DDG redirect: //duckduckgo.com/l/?uddg=<encoded_url>&...
            url = _unwrap_ddg_url(raw_href)
            self._current = {"title": "", "url": url, "snippet": ""}
        if tag == "a" and "result__snippet" in cls:
            self._in_snippet = True

    def handle_data(self, data):
        if self._in_title:
            self._current["title"] += data
        elif self._in_snippet and self._current:
            self._current["snippet"] += data

    def handle_endtag(self, tag):
        if tag == "a" and self._in_title:
            self._in_title = False
        if tag == "a" and self._in_snippet:
            self._in_snippet = False
            if self._current.get("url"):
                self._current["title"] = self._current["title"].strip()
                self._current["snippet"] = self._current["snippet"].strip()[:300]
                self.results.append(self._current)
            self._current = {}


def _unwrap_ddg_url(raw: str) -> str:
    """Extract the real URL from a DDG redirect link."""
    if "uddg=" in raw:
        match = re.search(r"uddg=([^&]+)", raw)
        if match:
            return urllib.parse.unquote(match.group(1))
    # Already a direct URL
    if raw.startswith("http"):
        return raw
    return raw


def _search_jobs(query: str, max_results: int = 10) -> list[dict]:
    """Search DuckDuckGo HTML for job postings.

    Applies a date-from filter (df=YYYY-MM-DD) so results are limited to
    postings from the last _SEARCH_RECENCY_DAYS days, surfacing fresh jobs first.
    """
    from datetime import timedelta

    encoded = urllib.parse.quote_plus(query)
    date_from = (datetime.now(timezone.utc) - timedelta(days=_SEARCH_RECENCY_DAYS)).strftime("%Y-%m-%d")
    url = f"https://html.duckduckgo.com/html/?q={encoded}&df={date_from}"

    req = urllib.request.Request(url, headers=_HTTP_HEADERS)
    try:
        resp = urllib.request.urlopen(req, timeout=15)
        html = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:
        logger.warning("DuckDuckGo search failed: %s", exc)
        return [{"error": f"Search failed: {exc}"}]

    parser = _DDGResultParser()
    parser.feed(html)

    if not parser.results:
        return [{"info": "No results found", "query": query}]

    return parser.results[:max_results]


def search_jobs_tool(known_urls: set[str] | None = None) -> ToolDef:
    """Return a search_jobs tool that marks already-saved URLs so the LLM can skip them."""

    def _search_with_dedup(query: str, max_results: int = 10) -> list[dict]:
        results = _search_jobs(query, max_results)
        if known_urls:
            for r in results:
                u = r.get("url")
                if u and normalize_job_url(u) in known_urls:
                    r["already_saved"] = True
        return results

    return ToolDef(
        name="search_jobs",
        description=(
            "Search the web for job postings using DuckDuckGo. "
            "No API key needed. Returns a list of results with title, url, and snippet. "
            "Results that are already in your database will have already_saved=true — "
            "skip those with read_page/save_job to avoid wasting time. "
            "Use specific queries like 'Senior Python Engineer remote site:greenhouse.io' "
            "or 'Backend Engineer Python AWS site:myworkdayjobs.com'. "
            "The site: operator is very effective for targeting specific ATS platforms. "
            "Run several searches with different query variations to find more results."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query — use site: to target specific platforms",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum number of results (default 10, max 20)",
                },
            },
            "required": ["query"],
        },
        function=_search_with_dedup,
    )


# ======================================================================
# Tool: crawl_careers_page  (Greenhouse/Lever API + browser fallback)
# ======================================================================


def _stale_cutoff() -> datetime:
    """Return a timezone-aware UTC datetime _STALE_JOB_DAYS ago."""
    from datetime import timedelta
    return datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=_STALE_JOB_DAYS)


def _fetch_greenhouse_jobs(
    board_slug: str, keyword: str = ""
) -> tuple[list[dict], int] | None:
    """Fetch jobs from Greenhouse's public JSON API.

    Returns (results, stale_skipped) or None if the URL is not a GH board.
    Jobs older than _STALE_JOB_DAYS are filtered out.
    """
    api_url = f"https://boards-api.greenhouse.io/v1/boards/{board_slug}/jobs"
    req = urllib.request.Request(api_url, headers=_HTTP_HEADERS)
    try:
        resp = urllib.request.urlopen(req, timeout=15)
        data = json.loads(resp.read())
    except Exception:
        return None

    cutoff = _stale_cutoff()
    keyword_lower = keyword.lower()
    results = []
    stale_skipped = 0

    for job in data.get("jobs", []):
        title = job.get("title", "")
        location = job.get("location", {}).get("name", "")
        url = job.get("absolute_url", "")

        # Staleness check — Greenhouse provides updated_at per job
        posted_at: datetime | None = None
        updated_at_str = job.get("updated_at", "")
        if updated_at_str:
            try:
                updated_at = datetime.fromisoformat(updated_at_str)
                if updated_at.tzinfo is None:
                    updated_at = updated_at.replace(tzinfo=timezone.utc)
                if updated_at < cutoff:
                    stale_skipped += 1
                    continue
                posted_at = updated_at
            except ValueError:
                pass  # unparseable date — include the job to be safe

        if keyword_lower and keyword_lower not in title.lower() and keyword_lower not in location.lower():
            continue
        results.append({
            "title": title,
            "url": url,
            "location": location,
            "ats_type": "greenhouse",
            "posted_at": posted_at,
        })
    return results, stale_skipped


def _fetch_lever_jobs(
    company_slug: str, keyword: str = ""
) -> tuple[list[dict], int] | None:
    """Fetch jobs from Lever's public JSON API.

    Returns (results, stale_skipped) or None if the URL is not a Lever board.
    Jobs older than _STALE_JOB_DAYS are filtered out.
    """
    api_url = f"https://api.lever.co/v0/postings/{company_slug}"
    req = urllib.request.Request(api_url, headers=_HTTP_HEADERS)
    try:
        resp = urllib.request.urlopen(req, timeout=15)
        jobs = json.loads(resp.read())
    except Exception:
        return None

    if not isinstance(jobs, list):
        return None

    cutoff = _stale_cutoff()
    keyword_lower = keyword.lower()
    results = []
    stale_skipped = 0

    for job in jobs:
        title = job.get("text", "")
        categories = job.get("categories", {})
        location = categories.get("location", "")
        url = job.get("hostedUrl", "") or job.get("applyUrl", "")

        # Staleness check — Lever provides createdAt as epoch milliseconds
        posted_at: datetime | None = None
        created_at_ms = job.get("createdAt", 0)
        if created_at_ms:
            posted_at = datetime.fromtimestamp(created_at_ms / 1000, tz=timezone.utc)
            if posted_at < cutoff:
                stale_skipped += 1
                continue

        if keyword_lower and keyword_lower not in title.lower() and keyword_lower not in location.lower():
            continue
        results.append({
            "title": title,
            "url": url,
            "location": location,
            "ats_type": "lever",
            "posted_at": posted_at,
        })
    return results, stale_skipped


def _extract_board_slug(url: str) -> tuple[str | None, str | None]:
    """Try to extract a Greenhouse or Lever board slug from a URL.

    Returns (ats_type, slug) or (None, None).
    """
    lower = url.lower()
    # boards.greenhouse.io/<slug> or boards-api.greenhouse.io/.../<slug>/jobs
    gh_match = re.search(r"boards\.greenhouse\.io/([a-z0-9_-]+)", lower)
    if gh_match:
        return "greenhouse", gh_match.group(1)
    # lever.co/<slug>
    lever_match = re.search(r"(?:jobs|api)\.lever\.co/(?:v0/postings/)?([a-z0-9_-]+)", lower)
    if lever_match:
        return "lever", lever_match.group(1)
    return None, None


def _auto_save_jobs(
    results: list[dict],
    job_repo: "JobRepository",
    user_id: int,
    config: "AppConfig",
    browser: BrowserSession | None = None,
    company_fallback: str = "",
    known_urls: set[str] | None = None,
) -> tuple[int, int, int, int, int, int, int]:
    """Bulk-save a list of crawled job dicts.

    Returns (saved, skipped_duplicate, skipped_title_unreachable, skipped_non_us,
    skipped_non_tech, skipped_exp_gap, skipped_low_fit).

    When known_urls is provided, uses O(1) set lookups for dedup and updates
    the set after each new save so subsequent calls in the same run are consistent.
    """
    saved = skipped = skipped_title = skipped_non_us = skipped_non_tech = 0
    skipped_exp_gap = skipped_low_fit = 0
    for job in results:
        url = job.get("url", "")
        title = job.get("title", "").strip()
        if not url or not title or url.startswith("http") is False:
            continue

        # Dedup: prefer set lookup (fast), fall back to DB query
        norm = normalize_job_url(url)
        if known_urls is not None:
            if norm in known_urls:
                skipped += 1
                continue
        elif job_repo.get_by_url(url, user_id=user_id):
            skipped += 1
            continue

        company = company_fallback
        location = job.get("location", "") or ""
        ats = job.get("ats_type", detect_ats(url).value)

        if should_skip_unreachable_title(config, title):
            skipped_title += 1
            logger.debug("Skipping job (title unreachable per LLM): %s", title)
            continue

        if not listing_is_tech_target(title, ""):
            skipped_non_tech += 1
            logger.debug("Skipping job (non-tech title): %s", title)
            continue

        up = config.user_profile

        if not job_is_us_eligible(location, ""):
            skipped_non_us += 1
            logger.debug("Skipping job (non-US location field): %s", location)
            continue

        description = _read_job_description_for_scoring(browser, url)
        if not job_is_us_eligible(location, description):
            skipped_non_us += 1
            logger.debug("Skipping job (non-US after description read): %s", title)
            continue

        if not listing_is_tech_target(title, description):
            skipped_non_tech += 1
            logger.debug("Skipping job (non-tech after description): %s", title)
            continue

        if up is not None and listing_experience_gap_too_large(
            up.years_of_experience or 0, title, description
        ):
            skipped_exp_gap += 1
            logger.debug("Skipping job (experience gap after description): %s", title)
            continue

        fit_score, fit_reasons = _score_job(config, title, description, location)
        if fit_score < MIN_FIT_SCORE_TO_SAVE:
            skipped_low_fit += 1
            logger.debug("Skipping job (fit %s < %s): %s", fit_score, MIN_FIT_SCORE_TO_SAVE, title)
            continue
        try:
            job_repo.create(
                user_id=user_id,
                title=title,
                company=company,
                url=url,
                ats_type=ats,
                location=location or None,
                description=description or None,
                source="agent",
                fit_score=fit_score,
                fit_reasons=fit_reasons,
                posted_at=job.get("posted_at"),
            )
            if known_urls is not None:
                known_urls.add(norm)
            saved += 1
        except Exception as exc:
            logger.warning("Auto-save failed for %s: %s", url, exc)
    return (
        saved,
        skipped,
        skipped_title,
        skipped_non_us,
        skipped_non_tech,
        skipped_exp_gap,
        skipped_low_fit,
    )


def _read_job_description_for_scoring(browser: BrowserSession | None, url: str) -> str:
    """Read job page content with the shared browser for better fit scoring."""
    if browser is None or browser.page is None:
        return ""

    try:
        browser.page.goto(url, wait_until="domcontentloaded", timeout=20_000)
        browser.page.wait_for_timeout(1200)
        content = browser.page.locator("body").aria_snapshot() or ""
    except Exception as exc:
        logger.debug("Job page read failed for scoring (%s): %s", url, exc)
        return ""

    if len(content) > _MAX_CHARS:
        return content[:_MAX_CHARS]
    return content


def _make_crawl_careers_page(
    browser: BrowserSession,
    job_repo: "JobRepository",
    user_id: int,
    config: "AppConfig",
    known_urls: set[str] | None = None,
):
    """Return a function that crawls career pages and auto-saves all discovered jobs.

    Strategy:
    1. If URL is a Greenhouse or Lever board, use their free JSON APIs to discover listings.
       Jobs older than _STALE_JOB_DAYS are skipped at the API level.
       Each new listing is classified by LLM (title reachability) when a user profile exists, then
       read once in Playwright so fit scoring can use real content.
    2. Otherwise, run CareerPageNavigator (LLM + Playwright tools: snapshot, click,
       dropdowns, scroll, collect_job_links) then save discovered URLs.

    All discovered jobs are saved to the DB automatically so the scout agent doesn't need
    to call save_job for each listing from crawling.
    """

    def _crawl_careers_page(url: str, keyword: str = "") -> dict:
        # --- Strategy 1: Greenhouse / Lever JSON API ---
        ats_type, slug = _extract_board_slug(url)
        if ats_type == "greenhouse" and slug:
            fetch_result = _fetch_greenhouse_jobs(slug, keyword)
            if fetch_result is not None:
                results, stale_skipped = fetch_result
                company = slug.replace("-", " ").replace("_", " ").title()
                add_career_page(company, f"https://boards.greenhouse.io/{slug}", "greenhouse")
                if not results:
                    return {
                        "info": f"No fresh jobs matched keyword '{keyword}' on Greenhouse board '{slug}'",
                        "stale_skipped": stale_skipped,
                        "url": url,
                        "saved": 0,
                    }
                (
                    saved,
                    dupes,
                    title_skipped,
                    non_us_skipped,
                    non_tech_skipped,
                    exp_gap_skipped,
                    low_fit_skipped,
                ) = _auto_save_jobs(
                    results,
                    job_repo,
                    user_id,
                    config,
                    browser,
                    company,
                    known_urls,
                )
                return {
                    "company": company,
                    "saved": saved,
                    "duplicates_skipped": dupes,
                    "title_unreachable_skipped": title_skipped,
                    "non_us_skipped": non_us_skipped,
                    "non_tech_skipped": non_tech_skipped,
                    "experience_gap_skipped": exp_gap_skipped,
                    "low_fit_skipped": low_fit_skipped,
                    "stale_skipped": stale_skipped,
                    "total_found": len(results),
                }
        if ats_type == "lever" and slug:
            fetch_result = _fetch_lever_jobs(slug, keyword)
            if fetch_result is not None:
                results, stale_skipped = fetch_result
                company = slug.replace("-", " ").replace("_", " ").title()
                add_career_page(company, f"https://jobs.lever.co/{slug}", "lever")
                if not results:
                    return {
                        "info": f"No fresh jobs matched keyword '{keyword}' on Lever board '{slug}'",
                        "stale_skipped": stale_skipped,
                        "url": url,
                        "saved": 0,
                    }
                (
                    saved,
                    dupes,
                    title_skipped,
                    non_us_skipped,
                    non_tech_skipped,
                    exp_gap_skipped,
                    low_fit_skipped,
                ) = _auto_save_jobs(
                    results,
                    job_repo,
                    user_id,
                    config,
                    browser,
                    company,
                    known_urls,
                )
                return {
                    "company": company,
                    "saved": saved,
                    "duplicates_skipped": dupes,
                    "title_unreachable_skipped": title_skipped,
                    "non_us_skipped": non_us_skipped,
                    "non_tech_skipped": non_tech_skipped,
                    "experience_gap_skipped": exp_gap_skipped,
                    "low_fit_skipped": low_fit_skipped,
                    "stale_skipped": stale_skipped,
                    "total_found": len(results),
                }

        # --- Strategy 2: Agentic browser navigation (custom career sites) ---
        if browser.page is None:
            return {"error": "Browser page not available"}

        try:
            results = run_career_page_navigator(
                browser.page,
                config,
                url,
                keyword=keyword or "",
            )
        except Exception as exc:
            logger.exception("Career page navigator failed for %s", url)
            return {"error": f"Career navigator failed: {exc}", "url": url}

        page_title = browser.page.title() if browser.page else ""
        company = page_title.split("|")[0].split("-")[0].strip() or url

        if not results:
            return {
                "info": "No job links found after agent navigation",
                "url": url,
                "saved": 0,
                "company": company,
                "method": "career_navigator",
            }

        (
            saved,
            dupes,
            title_skipped,
            non_us_skipped,
            non_tech_skipped,
            exp_gap_skipped,
            low_fit_skipped,
        ) = _auto_save_jobs(
            results, job_repo, user_id, config, browser, company, known_urls
        )
        return {
            "company": company,
            "saved": saved,
            "duplicates_skipped": dupes,
            "title_unreachable_skipped": title_skipped,
            "non_us_skipped": non_us_skipped,
            "non_tech_skipped": non_tech_skipped,
            "experience_gap_skipped": exp_gap_skipped,
            "low_fit_skipped": low_fit_skipped,
            "total_found": len(results),
            "method": "career_navigator",
        }

    return _crawl_careers_page


def crawl_careers_page_tool(
    browser: BrowserSession,
    job_repo: "JobRepository",
    user_id: int,
    config: "AppConfig",
    known_urls: set[str] | None = None,
) -> ToolDef:
    return ToolDef(
        name="crawl_careers_page",
        description=(
            "Crawl a company careers page to discover AND automatically save all job listings. "
            "For Greenhouse boards (boards.greenhouse.io/<company>) and Lever boards "
            "(jobs.lever.co/<company>), this uses their free JSON APIs for instant, "
            "structured results. For other career pages, an inner LLM agent navigates "
            "(filters, sort, scroll) and collects job links. "
            f"Jobs older than {_STALE_JOB_DAYS} days are automatically skipped for GH/Lever. "
            "Before opening each new job in the browser, an LLM classifies the title and may skip "
            "roles clearly above the candidate's level (requires user profile). "
            "ALL remaining discovered jobs are saved automatically — you do NOT "
            "need to call save_job afterwards. Returns saved count, duplicates_skipped, "
            "title_unreachable_skipped, non_us_skipped, non_tech_skipped, experience_gap_skipped, "
            f"low_fit_skipped (heuristic fit below {MIN_FIT_SCORE_TO_SAVE}%), "
            "and method (greenhouse_api | lever_api | career_navigator). "
            "Only US-eligible, tech-relevant listings are saved; listings whose implied minimum "
            "years of experience exceed the profile by more than one year are skipped. "
            f"Listings with heuristic fit score under {MIN_FIT_SCORE_TO_SAVE}% are not saved. "
            "Use this as your PRIMARY discovery method."
        ),
        parameters={
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": (
                        "Company careers page URL. Best formats:\n"
                        "- Greenhouse: https://boards.greenhouse.io/<company>\n"
                        "- Lever: https://jobs.lever.co/<company>\n"
                        "- Custom: https://company.com/careers"
                    ),
                },
                "keyword": {
                    "type": "string",
                    "description": "Optional keyword to filter results (e.g. 'engineer', 'python', 'backend')",
                },
            },
            "required": ["url"],
        },
        function=_make_crawl_careers_page(browser, job_repo, user_id, config, known_urls),
    )


# ======================================================================
# Tool: read_page  (Playwright-backed, with DB cache for known URLs)
# ======================================================================


def _make_read_page(
    browser: BrowserSession,
    job_repo: "JobRepository | None" = None,
    user_id: int | None = None,
    known_urls: set[str] | None = None,
):
    """Return a read_page function that uses the accessibility tree for extraction.

    If the URL is already in the database (detected via known_urls set),
    returns the cached DB record immediately — no browser navigation needed.
    """

    def _read_page(url: str) -> dict[str, Any]:
        # Return cached DB record for already-saved jobs — saves browser navigation
        # and keeps already-seen content out of the LLM context.
        if (
            known_urls is not None
            and normalize_job_url(url) in known_urls
            and job_repo is not None
            and user_id is not None
        ):
            existing = job_repo.get_by_url(url, user_id=user_id)
            if existing:
                return {
                    "url": url,
                    "title": existing.title,
                    "ats_type": existing.ats_type,
                    "already_saved": True,
                    "note": "This job is already in your database — no need to save it again.",
                    "content": existing.description or "(no description cached)",
                }

        if browser.page is None:
            return {"error": "Browser page not available"}

        try:
            browser.page.goto(url, wait_until="domcontentloaded", timeout=20_000)
            browser.page.wait_for_timeout(1500)
        except Exception as exc:
            return {"error": f"Navigation failed: {exc}", "url": url}

        ats_type = detect_ats(url).value
        page_title = browser.page.title()

        try:
            content = browser.page.locator("body").aria_snapshot()
        except Exception as exc:
            return {"error": f"Aria snapshot failed: {exc}", "url": url}

        if not content:
            return {
                "url": url,
                "title": page_title,
                "ats_type": ats_type,
                "warning": "Empty accessibility tree — page may require login or be heavily gated",
                "content": "",
            }

        if len(content) > _MAX_CHARS:
            content = content[:_MAX_CHARS] + "\n...(truncated)"

        if len(content) < 80:
            return {
                "url": url,
                "title": page_title,
                "ats_type": ats_type,
                "warning": "Very little content in accessibility tree — page may require login",
                "content": content,
            }

        return {
            "url": url,
            "title": page_title,
            "ats_type": ats_type,
            "content": content,
        }

    return _read_page


def read_page_tool(
    browser: BrowserSession,
    job_repo: "JobRepository | None" = None,
    user_id: int | None = None,
    known_urls: set[str] | None = None,
) -> ToolDef:
    return ToolDef(
        name="read_page",
        description=(
            "Fetch a job posting page using a real browser (JavaScript fully rendered). "
            "Content is extracted from the accessibility tree — structured, semantic, "
            "no nav chrome or cookie banners. Returns page title, ATS type, and content. "
            "If the job is already in your database, returns the cached record immediately "
            "without loading the browser — check already_saved in the response. "
            "Use this to read actual job requirements before deciding whether to save or apply."
        ),
        parameters={
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "Full URL of the job posting to read",
                },
            },
            "required": ["url"],
        },
        function=_make_read_page(browser, job_repo, user_id, known_urls),
    )


# ======================================================================
# Tool: save_job  (fallback for unsupported ATS)
# ======================================================================


def _score_job(config: AppConfig, title: str, description: str, location: str) -> tuple[int, list[str]]:
    """Compute fit score from AppConfig + job fields. Returns (score, reasons)."""
    up = config.user_profile
    if up is None:
        return 50, ["~ Profile not configured — default score"]
    result = calculate_fit(
        job_title=title,
        job_description=description,
        user_skills=list(up.skills or []),
        years_of_experience=up.years_of_experience or 0,
    )
    return result.score, result.reasons


def _make_save_job(
    job_repo: JobRepository,
    user_id: int,
    config: AppConfig,
    known_urls: set[str] | None = None,
):
    def _save_job(
        title: str,
        company: str,
        url: str,
        ats_type: str = "unknown",
        location: str = "",
        description: str = "",
        notes: str = "",
    ) -> dict[str, Any]:
        # Dedup: prefer set lookup over DB query
        if known_urls is not None:
            if normalize_job_url(url) in known_urls:
                return {"status": "duplicate"}
        else:
            existing = job_repo.get_by_url(url, user_id=user_id)
            if existing:
                return {"status": "duplicate", "job_id": existing.id}

        if should_skip_unreachable_title(config, title):
            return {"status": "skipped_title_unreachable"}

        if not listing_is_tech_target(title, description):
            return {"status": "skipped_non_tech"}

        up_save = config.user_profile
        if up_save is not None and listing_experience_gap_too_large(
            up_save.years_of_experience or 0, title, description
        ):
            return {"status": "skipped_experience_gap"}

        if not job_is_us_eligible(location, description):
            return {"status": "skipped_non_us"}

        fit_score, fit_reasons = _score_job(config, title, description, location)
        if fit_score < MIN_FIT_SCORE_TO_SAVE:
            return {"status": "skipped_low_fit", "fit_score": fit_score}

        try:
            job = job_repo.create(
                user_id=user_id,
                title=title,
                company=company,
                url=url,
                ats_type=ats_type,
                location=location or None,
                description=description or None,
                notes=notes or None,
                source="agent",
                fit_score=fit_score,
                fit_reasons=fit_reasons,
            )
            if known_urls is not None:
                known_urls.add(normalize_job_url(url))
            return {"status": "saved", "job_id": job.id, "fit_score": fit_score}
        except Exception as exc:
            return {"status": "error", "message": str(exc)}

    return _save_job


def save_job_tool(
    job_repo: JobRepository,
    user_id: int,
    config: AppConfig,
    known_urls: set[str] | None = None,
) -> ToolDef:
    return ToolDef(
        name="save_job",
        description=(
            "Save a job for later review. Use this for jobs on any ATS platform "
            "(Greenhouse, Workday, Lever, iCIMS, etc.). Automated apply is triggered "
            "separately by the user via the Jobs UI or API."
        ),
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Job title"},
                "company": {"type": "string", "description": "Company name"},
                "url": {"type": "string", "description": "Job posting URL"},
                "ats_type": {"type": "string", "description": "ATS platform (lever, icims, unknown, etc.)"},
                "location": {"type": "string", "description": "Job location"},
                "description": {"type": "string", "description": "Brief job description"},
                "notes": {"type": "string", "description": "Why this job looks interesting"},
            },
            "required": ["title", "company", "url"],
        },
        function=_make_save_job(job_repo, user_id, config, known_urls),
    )


# ======================================================================
# Tool: list_saved_jobs
# ======================================================================


def _make_list_saved_jobs(job_repo: JobRepository, user_id: int):
    def _list_saved_jobs() -> list[dict]:
        return [
            {
                "id": j.id,
                "title": j.title,
                "company": j.company,
                "url": j.url,
                "ats_type": j.ats_type,
                "source": j.source,
            }
            for j in job_repo.list_all(user_id=user_id)
        ]

    return _list_saved_jobs


def list_saved_jobs_tool(job_repo: JobRepository, user_id: int) -> ToolDef:
    return ToolDef(
        name="list_saved_jobs",
        description="List all jobs currently saved in the database. Use to avoid duplicates.",
        parameters={"type": "object", "properties": {}},
        function=_make_list_saved_jobs(job_repo, user_id),
    )
