"""LLM-driven navigation for custom company career pages (non-Greenhouse / non-Lever).

Greenhouse and Lever are handled via JSON APIs in tools.py. For everything else,
this module runs a small AgentLoop with Playwright tools similar to FormFillerAgent:
read snapshot, click controls, use dropdowns, scroll, then collect job links from
the current DOM (heuristic), merge-deduped across steps.
"""
from __future__ import annotations

import logging
from typing import Any

from playwright.sync_api import Page

from src.agent.core import AgentLoop, ToolDef
from src.ats.detector import detect_ats
from src.config import AppConfig

logger = logging.getLogger(__name__)

_JOB_PATH_PATTERNS = [
    "/jobs/", "/job/", "/careers/", "/career/",
    "/positions/", "/position/", "/openings/", "/opening/",
    "/opportunities/", "/apply/", "/requisition/",
    "greenhouse.io/", "myworkdayjobs.com/",
    "lever.co/", "boards.greenhouse.io",
]

_TITLE_HINTS = (
    "engineer", "developer", "manager", "analyst", "designer", "scientist",
    "director", "lead", "architect", "research", "data ", "software",
    "product", "technical", "qa ", "devops", "sre", "apply",
)


def _heuristic_extract(page: Page, keyword: str) -> list[dict[str, Any]]:
    """Pull job-like links from the current DOM (same idea as tools.crawl fallback)."""
    try:
        links = page.eval_on_selector_all(
            "a[href]",
            """(elements) => elements.map(el => ({
                text: (el.innerText || '').trim().substring(0, 200),
                href: el.href
            })).filter(l => l.text.length > 0 && l.href.startsWith('http'))""",
        )
    except Exception as exc:
        logger.warning("heuristic job link extract failed: %s", exc)
        return []

    keyword_lower = (keyword or "").lower()
    results: list[dict[str, Any]] = []
    seen_hrefs: set[str] = set()

    for link in links:
        href = link["href"]
        text = link["text"]
        if href in seen_hrefs:
            continue
        href_lower = href.lower()
        text_lower = text.lower()
        is_job_link = (
            any(pat in href_lower for pat in _JOB_PATH_PATTERNS)
            or any(w in text_lower for w in _TITLE_HINTS)
        )
        if not is_job_link:
            continue
        if keyword_lower and keyword_lower not in text_lower and keyword_lower not in href_lower:
            continue
        seen_hrefs.add(href)
        results.append({
            "title": text[:150],
            "url": href,
            "ats_type": detect_ats(href).value,
        })
    return results


def _build_system_prompt(config: AppConfig, page_url: str, keyword: str) -> str:
    search = config.job_search
    titles = ", ".join(search.titles) if search.titles else "software / engineering roles"
    kw = keyword or "(none — consider all technical roles)"
    return f"""\
You are navigating a company's careers / jobs website in a real browser. \
Your goal is to surface job posting URLs that match the user's interests, then \
collect them using the collect_job_links tool.

## Target page (already loaded)
{page_url}

## User filter keyword (optional — job title/link text should match if set)
{kw}

## Target job families
{titles}

## Tools

1. read_careers_snapshot — ALWAYS start here. Accessibility tree of the page body. \
Very long pages may be truncated (see chars_total vs chars_returned in the result). \
Use it to find sort controls, filters, tabs, "Load more", country/team dropdowns, and job rows.

2. click_control — Click a button, link, tab, or menu item by its visible name. \
Examples: "Engineering", "Search jobs", "United States", "Sort by date", "Apply filters". \
Optional `role`: button, link, tab, menuitem, option.

3. select_dropdown — For labeled dropdowns/comboboxes: pass the field label and \
the option text to select (e.g. label "Location", option "Remote").

4. scroll_page — direction: "down" (default), "bottom", "up", or "top". Use after \
filters or to trigger infinite scroll.

5. wait_ms — Wait for network/rendering (200–15000 ms).

6. press_key — e.g. "Escape" to close overlays.

7. collect_job_links — Scans the **current** DOM for job-like links and records them. \
Call after you change filters/sort or scroll. Call multiple times as the list updates.

## Strategy

- Prefer sorting by **newest / date posted** if such a control exists.
- Apply filters (location, department, job type) that match the user's keyword and titles.
- Scroll to load lazy content, then collect_job_links again.
- When listings stabilize, call collect_job_links a final time and end with a short summary.

Do not navigate away from this site's job listings permanently (no external apply flows \
unless the listing is still on this careers domain)."""


def _build_navigator_tools(
    page: Page,
    keyword: str,
    state: dict[str, Any],
    snapshot_max_chars: int,
) -> list[ToolDef]:
    """state keys: seen_urls set, collected list."""

    def merge_rows(rows: list[dict[str, Any]]) -> int:
        added = 0
        seen: set[str] = state["seen_urls"]
        collected: list[dict[str, Any]] = state["collected"]
        for row in rows:
            u = row.get("url", "")
            if not u or u in seen:
                continue
            seen.add(u)
            collected.append(row)
            added += 1
        return added

    def read_careers_snapshot() -> dict[str, Any]:
        try:
            snap = page.locator("body").aria_snapshot()
        except Exception as exc:
            return {"error": str(exc)}
        if not snap:
            return {"warning": "empty snapshot", "content": ""}
        limit = max(8_000, snapshot_max_chars)
        truncated = len(snap) > limit
        content = snap[:limit] + ("\n...(truncated)" if truncated else "")
        return {
            "content": content,
            "truncated": truncated,
            "chars_returned": min(len(snap), limit),
            "chars_total": len(snap),
        }

    def click_control(name: str, role: str = "") -> dict[str, Any]:
        name = name.strip()
        if not name:
            return {"ok": False, "error": "name is empty"}
        roles: list[str]
        if role:
            roles = [role.lower()]
        else:
            roles = ["button", "link", "tab", "menuitem", "option"]

        for r in roles:
            try:
                loc = page.get_by_role(r, name=name, exact=False)  # type: ignore[arg-type]
                if loc.count() > 0:
                    first = loc.first
                    if first.is_visible(timeout=2500):
                        first.click()
                        page.wait_for_timeout(800)
                        return {"ok": True, "role": r, "name": name}
            except Exception:
                continue
        try:
            tloc = page.get_by_text(name, exact=False)
            if tloc.count() > 0:
                first = tloc.first
                if first.is_visible(timeout=1500):
                    first.click()
                    page.wait_for_timeout(800)
                    return {"ok": True, "role": "text", "name": name}
        except Exception:
            pass
        return {"ok": False, "error": f"No clickable control matched: {name!r}"}

    def select_dropdown(label: str, option: str) -> dict[str, Any]:
        label, option = label.strip(), option.strip()
        if not label or not option:
            return {"ok": False, "error": "label and option required"}

        for loc_fn in [
            lambda: page.get_by_label(label, exact=False),
            lambda: page.get_by_role("combobox", name=label, exact=False),
        ]:
            try:
                el = loc_fn()
                if el.count() == 0:
                    continue
                first = el.first
                if not first.is_visible(timeout=2000):
                    continue
                tag = first.evaluate("e => e.tagName.toLowerCase()")
                if tag == "select":
                    opts = [o.inner_text().strip() for o in first.locator("option").all()]
                    match = next((o for o in opts if o.lower() == option.lower()), None)
                    match = match or next((o for o in opts if option.lower() in o.lower()), None)
                    if match:
                        first.select_option(label=match)
                        page.wait_for_timeout(600)
                        return {"ok": True, "label": label, "selected": match}
                else:
                    first.click()
                    page.wait_for_timeout(500)
                    listbox = page.get_by_role("listbox")
                    if listbox.count() > 0:
                        opt_loc = listbox.get_by_role("option", name=option, exact=False)
                        if opt_loc.count() > 0:
                            opt_loc.first.click()
                            page.wait_for_timeout(600)
                            return {"ok": True, "label": label, "selected": option}
                        for opt in listbox.get_by_role("option").all():
                            text = opt.inner_text().strip()
                            if option.lower() in text.lower():
                                opt.click()
                                page.wait_for_timeout(600)
                                return {"ok": True, "label": label, "selected": text}
                    page.keyboard.press("Escape")
                    return {"ok": False, "error": f"Option {option!r} not found in list"}
            except Exception:
                continue
        return {"ok": False, "error": "Dropdown not found for label"}

    def scroll_page(direction: str = "down") -> dict[str, Any]:
        d = (direction or "down").lower()
        try:
            if d in ("bottom", "end"):
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            elif d in ("up", "top"):
                page.evaluate("window.scrollTo(0, 0)")
            else:
                page.evaluate(
                    "() => window.scrollBy(0, Math.min(800, window.innerHeight * 0.85))"
                )
            page.wait_for_timeout(1200)
            return {"ok": True, "direction": d}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def wait_ms(milliseconds: int = 1500) -> dict[str, Any]:
        try:
            ms = max(200, min(int(milliseconds), 15_000))
            page.wait_for_timeout(ms)
            return {"ok": True, "waited_ms": ms}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def press_key(key: str) -> dict[str, Any]:
        try:
            page.keyboard.press(key)
            page.wait_for_timeout(400)
            return {"ok": True, "key": key}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def collect_job_links() -> dict[str, Any]:
        rows = _heuristic_extract(page, keyword)
        added = merge_rows(rows)
        return {
            "ok": True,
            "links_matched_in_dom_this_scan": len(rows),
            "new_unique_links_added": added,
            "total_unique_collected": len(state["collected"]),
        }

    return [
        ToolDef(
            name="read_careers_snapshot",
            description=(
                "Read an accessibility snapshot of the careers page body. "
                "Call first to see filters, sort controls, tabs, and job listings."
            ),
            parameters={"type": "object", "properties": {}},
            function=read_careers_snapshot,
        ),
        ToolDef(
            name="click_control",
            description=(
                "Click a visible control by name (button, link, tab, etc.). "
                "Use the exact or partial text shown in the snapshot."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Visible or accessible name"},
                    "role": {
                        "type": "string",
                        "description": "Optional: button, link, tab, menuitem, option",
                    },
                },
                "required": ["name"],
            },
            function=click_control,
        ),
        ToolDef(
            name="select_dropdown",
            description="Choose an option in a labeled dropdown or combobox.",
            parameters={
                "type": "object",
                "properties": {
                    "label": {"type": "string", "description": "Dropdown field label"},
                    "option": {"type": "string", "description": "Option text to select"},
                },
                "required": ["label", "option"],
            },
            function=select_dropdown,
        ),
        ToolDef(
            name="scroll_page",
            description="Scroll the page: down (default), bottom, up, or top.",
            parameters={
                "type": "object",
                "properties": {
                    "direction": {
                        "type": "string",
                        "description": "One of: down, bottom, up, top",
                    },
                },
            },
            function=scroll_page,
        ),
        ToolDef(
            name="wait_ms",
            description="Wait for loading (milliseconds).",
            parameters={
                "type": "object",
                "properties": {"milliseconds": {"type": "integer"}},
            },
            function=wait_ms,
        ),
        ToolDef(
            name="press_key",
            description='Press a keyboard key, e.g. "Escape" to close a modal.',
            parameters={
                "type": "object",
                "properties": {"key": {"type": "string"}},
                "required": ["key"],
            },
            function=press_key,
        ),
        ToolDef(
            name="collect_job_links",
            description=(
                "Scan the current page for job posting links and merge them into the run. "
                "Call after filters, sort, or scroll when the list may have changed."
            ),
            parameters={"type": "object", "properties": {}},
            function=collect_job_links,
        ),
    ]


def run_career_page_navigator(
    page: Page,
    config: AppConfig,
    start_url: str,
    keyword: str = "",
) -> list[dict[str, Any]]:
    """Navigate a custom careers page with an LLM loop; return deduped job dicts."""
    state: dict[str, Any] = {
        "seen_urls": set(),
        "collected": [],
    }

    try:
        page.goto(start_url, wait_until="domcontentloaded", timeout=45_000)
        page.wait_for_timeout(2000)
    except Exception as exc:
        logger.warning("Career navigator: goto failed %s: %s", start_url, exc)
        return []

    snap_limit = int(config.llm.career_navigator_snapshot_max_chars)
    tools = _build_navigator_tools(page, keyword, state, snap_limit)
    max_iter = max(5, min(config.llm.career_navigator_max_iterations, 80))

    loop = AgentLoop(
        model=config.llm.model,
        tools=tools,
        max_iterations=max_iter,
        requests_per_minute=config.llm.requests_per_minute,
        max_tokens=min(config.llm.max_tokens, 4096),
        api_base=config.llm.api_base,
    )
    system = _build_system_prompt(config, start_url, keyword)
    user_msg = (
        "The careers page should now be loaded. "
        "Start with read_careers_snapshot(), then use filters/sort/scroll as needed, "
        "and call collect_job_links() whenever the job list changes. "
        "Finish with a brief summary when done."
    )
    loop.run(system, user_msg)

    # Final merge: catch anything visible after the last LLM step
    final_rows = _heuristic_extract(page, keyword)
    seen: set[str] = state["seen_urls"]
    collected: list[dict[str, Any]] = state["collected"]
    for row in final_rows:
        u = row.get("url", "")
        if u and u not in seen:
            seen.add(u)
            collected.append(row)

    logger.info(
        "Career navigator finished for %s: %d unique job links",
        start_url,
        len(collected),
    )
    return collected
