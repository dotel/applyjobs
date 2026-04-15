"""System prompt builder for the job scout agent."""
from __future__ import annotations

import random

from src.career_pages import get_career_urls
from src.config import AppConfig


def build_scout_prompt(config: AppConfig) -> str:
    profile = config.user_profile
    search = config.job_search

    skills_str = ", ".join(profile.skills) if profile.skills else "not specified"
    titles_str = ", ".join(search.titles) if search.titles else "Software Engineer"
    keywords_str = ", ".join(search.keywords) if search.keywords else "none"
    exclude_str = ", ".join(search.exclude_companies) if search.exclude_companies else "none"

    yoe = profile.years_of_experience or 0
    work_history_lines = [
        f"  - {exp.title} at {exp.company} ({exp.start_date} – {exp.end_date})"
        for exp in (profile.work_experience or [])
    ] or ["  not specified"]

    # Merge career URLs: registry file + config.yaml (deduplicated)
    allow_ats: frozenset[str] | None = None
    if search.career_ats_allowlist:
        allow_ats = frozenset(
            x.strip().lower()
            for x in search.career_ats_allowlist
            if x and str(x).strip()
        )
    registry_urls = get_career_urls(allowed_ats=allow_ats)
    config_urls = search.career_urls or []
    seen = set()
    all_urls = []
    for url in registry_urls + config_urls:
        normalized = url.rstrip("/").lower()
        if normalized not in seen:
            seen.add(normalized)
            all_urls.append(url)

    # Shuffle so every run covers a different slice of the registry.
    # Config-provided URLs are pinned to the front (user explicitly added them).
    config_set = {u.rstrip("/").lower() for u in config_urls}
    pinned = [u for u in all_urls if u.rstrip("/").lower() in config_set]
    rotatable = [u for u in all_urls if u.rstrip("/").lower() not in config_set]
    random.shuffle(rotatable)
    all_urls = pinned + rotatable

    # Cap the URL list to a workable batch per run.
    # Listing all 182 URLs in the system prompt sends them to the LLM on every
    # iteration — a big token waste. We only need as many URLs as the agent can
    # realistically crawl: ~3 tool calls per iteration × max_iterations.
    # The shuffle ensures a different slice is covered each run.
    max_iterations = config.llm.max_iterations
    batch_size = max(len(pinned), min(len(all_urls), max_iterations * 3))
    all_urls = all_urls[:batch_size]

    action_section = _build_action_section()
    filter_note = ""
    if search.career_ats_allowlist:
        filter_note = (
            f"\n\n**Registry ATS filter (testing):** only "
            f"{', '.join(search.career_ats_allowlist)} boards are listed; "
            "other companies stay in career_pages.json but are skipped."
        )
    career_urls_section = _build_career_urls_section(
        all_urls, len(rotatable) + len(pinned), filter_note
    )

    return f"""\
You are a job search agent. Your goal is to find real job postings that match \
the user's profile and preferences.

## User Profile

Name: {profile.name}
Location: {profile.location}
Skills: {skills_str}
Years of experience: {yoe}

Work history:
{chr(10).join(work_history_lines)}

## Job Preferences

Target titles: {titles_str}
Keywords: {keywords_str}
Companies to SKIP: {exclude_str}

## Discovery Strategy

You have TWO discovery methods. Use BOTH for best coverage.

### Strategy 1: Career Page Crawling (PRIMARY — most reliable)

Use crawl_careers_page to directly crawl company career pages and discover job \
listings. This is your most reliable method — no search API needed, no CAPTCHAs.

{career_urls_section}

For each career page:
1. Call crawl_careers_page with the URL (and an optional keyword filter)
2. ALL jobs are saved automatically — you do NOT need to call save_job afterwards
3. The tool returns a summary: how many were saved
4. Move on to the next career page immediately

If a careers page has pagination or "Load more" links, try crawling those too.

### Strategy 2: Web Search (SUPPLEMENTARY)

Use search_jobs to find postings beyond the career pages above:
- Search each target title separately
- Combine titles with key skills (e.g. "Backend Engineer Python AWS remote")
- Add ATS names to target specific platforms (e.g. "Python Engineer greenhouse.io", \
"Software Engineer myworkdayjobs.com apply")
- Try variations: "remote", "hybrid", specific cities

If search_jobs returns an error (network or blocking), skip it and rely on crawling.

### Deduplication

1. For each result, optionally use read_page to load the full job description \
   for more detail. If a page returns very little text (login-gated), skip that \
   specific page but still save the job using the information you already have.

2. Use list_saved_jobs to check for duplicates before saving a job.

3. Skip only jobs from excluded companies: {exclude_str}. \
   Save all others regardless of how well they seem to match — \
   the fit score is calculated automatically when you call save_job.

{action_section}

Be systematic. Explain your reasoning at each step. After finishing, provide \
a concise summary of what you found and what actions were taken."""


def _build_career_urls_section(
    career_urls: list[str], total_in_registry: int, filter_note: str = ""
) -> str:
    """Build the career URLs section for the prompt."""
    if career_urls:
        urls_list = "\n".join(f"  - {url}" for url in career_urls)
        rotation_note = (
            f" (this run's batch — {total_in_registry} URLs match your filters, "
            "shuffled each run so coverage rotates)"
            if total_in_registry > len(career_urls)
            else ""
        )
        return f"""\
Crawl these {len(career_urls)} career pages{rotation_note}:{filter_note}
{urls_list}

Greenhouse (boards.greenhouse.io) and Lever (jobs.lever.co) boards use a free \
JSON API — call crawl_careers_page and ALL jobs are saved instantly, no browser needed. \
Custom URLs use the browser (slower). Prioritize Greenhouse/Lever boards.

For each URL: call crawl_careers_page, jobs save automatically, move on immediately."""
    else:
        return f"""\
No career page URLs matched your current filters (empty list for this run).{filter_note}
Try adjusting job_search.career_ats_allowlist or add job_search.career_urls.
Greenhouse: https://boards.greenhouse.io/<company>  Lever: https://jobs.lever.co/<company>"""


def _build_action_section() -> str:
    return """\
## Action Instructions

crawl_careers_page saves ALL discovered jobs automatically — you do NOT need to \
call save_job for jobs found via crawling. Just call crawl_careers_page for each \
URL and move on.

Only use save_job for jobs you find via search_jobs or read_page that were NOT \
already discovered via crawl_careers_page.

The fit score is calculated automatically. The user reviews jobs in the UI and \
starts applications from there (not via this agent)."""
