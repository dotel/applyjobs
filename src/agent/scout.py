"""Job Scout Agent — discovers jobs and saves them for review.

The agent searches, reads job pages with Playwright, evaluates fit, and saves
matches. Apply from the Jobs tab in the UI (visible browser; you can finish
stuck applications manually).

The scout uses a shared browser during its run (see ``browser.scout_headless``).
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field

from src.agent.core import AgentEvent, AgentLoop
from src.agent.prompts import build_scout_prompt
from src.agent.tools import (
    crawl_careers_page_tool,
    list_saved_jobs_tool,
    read_page_tool,
    save_job_tool,
    search_jobs_tool,
)
from src.browser.session import BrowserSession
from src.config import AppConfig
from src.db.database import get_session
from src.db.repositories import JobRepository, UserRepository

logger = logging.getLogger(__name__)


@dataclass
class ScoutStatus:
    running: bool = False
    result: str = ""
    error: str = ""
    events: list[AgentEvent] = field(default_factory=list)


class JobScoutAgent:
    """Background-runnable job discovery (and optionally apply) agent."""

    def __init__(self, config: AppConfig):
        self.config = config
        self.status = ScoutStatus()
        self._loop: AgentLoop | None = None
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self.status.running

    def start(self, config: AppConfig | None = None) -> None:
        if self.status.running:
            logger.warning("Scout agent is already running")
            return

        if config is not None:
            self.config = config

        self.status = ScoutStatus(running=True)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        logger.info("Scout agent started")

    def stop(self) -> None:
        if self._loop:
            self._loop.stop()
        self.status.running = False
        logger.info("Scout agent stop requested")

    def _run(self) -> None:
        session = None
        reading_browser: BrowserSession | None = None

        try:
            session = get_session()
            job_repo = JobRepository(session)

            # Resolve the user record so we can scope jobs to this user.
            user_repo = UserRepository(session)
            user = user_repo.get_by_email(self.config.user_profile.email)
            if user is None:
                raise RuntimeError(
                    f"No user found for email {self.config.user_profile.email}"
                )
            user_id = user.id

            # Shared browser for job search tools (crawl, read_page, career navigator).
            # Separate from run_application() which uses browser.headless.
            scout_headless = self.config.browser.scout_headless
            reading_browser = BrowserSession(headless=scout_headless, stealth=False)
            reading_browser.launch()
            logger.info("Scout reading browser launched (headless=%s)", scout_headless)

            # Pre-load all known job URLs for this user into a shared mutable set.
            # Every tool that saves a job adds to it; every tool that checks for
            # duplicates does an O(1) set lookup instead of a per-URL DB query.
            known_urls: set[str] = job_repo.get_known_urls(user_id)
            logger.info("Loaded %d known job URLs for deduplication", len(known_urls))

            tools = [
                search_jobs_tool(known_urls),
                crawl_careers_page_tool(reading_browser, job_repo, user_id, self.config, known_urls),
                read_page_tool(reading_browser, job_repo, user_id, known_urls),
                list_saved_jobs_tool(job_repo, user_id),
            ]

            tools.append(save_job_tool(job_repo, user_id, self.config, known_urls))

            self._loop = AgentLoop(
                model=self.config.llm.model,
                tools=tools,
                max_iterations=self.config.llm.max_iterations,
                requests_per_minute=self.config.llm.requests_per_minute,
                max_tokens=self.config.llm.max_tokens,
                api_base=self.config.llm.api_base,
            )
            # Point status.events at the loop's live list so the API exposes
            # events in real time while the agent is running.
            self.status.events = self._loop.events

            if self.config.user_profile is None:
                raise RuntimeError(
                    "No user profile configured. Please complete your profile before running the agent."
                )

            system_prompt = build_scout_prompt(self.config)
            titles = ", ".join(self.config.job_search.titles) or "software engineering"
            user_message = (
                f"Find me {titles} jobs. "
                f"Search thoroughly using different queries and sources. "
                f"Location preference: {self.config.user_profile.location}."
            )

            result = self._loop.run(system_prompt, user_message)
            self.status.result = result

        except Exception as exc:
            logger.exception("Scout agent failed")
            self.status.error = str(exc)
        finally:
            self.status.running = False
            if reading_browser:
                reading_browser.close()
            if session:
                session.close()
            logger.info("Scout agent finished")
