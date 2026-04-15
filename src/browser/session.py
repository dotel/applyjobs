"""Thin wrapper around a single sync Playwright browser instance."""
from __future__ import annotations

import logging
import random
import time
from pathlib import Path

from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright

from src.browser.stealth import REALISTIC_USER_AGENT, apply_stealth

logger = logging.getLogger(__name__)

SCREENSHOTS_DIR = Path("screenshots")


class BrowserSession:
    def __init__(self, *, headless: bool = False, stealth: bool = False):
        self.headless = headless
        self.stealth = stealth
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self.page: Page | None = None

    # -- Context manager protocol --

    def __enter__(self):
        self.launch()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False

    # -- Lifecycle --

    def launch(self) -> Page:
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=self.headless)

        context_kwargs: dict = {"viewport": {"width": 1280, "height": 900}}
        if self.stealth:
            context_kwargs["user_agent"] = REALISTIC_USER_AGENT

        self._context = self._browser.new_context(**context_kwargs)

        if self.stealth:
            apply_stealth(self._context)

        self.page = self._context.new_page()
        logger.info(
            "Browser launched (headless=%s, stealth=%s)", self.headless, self.stealth
        )
        return self.page

    def screenshot(self, filename: str) -> str | None:
        """Save a full-page screenshot.  Returns the path, or None on failure."""
        if not self.page:
            logger.warning("Cannot take screenshot — no active page")
            return None
        try:
            SCREENSHOTS_DIR.mkdir(exist_ok=True)
            path = SCREENSHOTS_DIR / filename
            self.page.screenshot(path=str(path), full_page=True)
            logger.info("Screenshot saved: %s", path)
            return str(path)
        except Exception:
            logger.warning("Screenshot failed", exc_info=True)
            return None

    def human_delay(self, min_s: float = 1.0, max_s: float = 3.0) -> None:
        """Sleep for a random duration to mimic human pacing."""
        delay = random.uniform(min_s, max_s)
        time.sleep(delay)

    def close(self) -> None:
        for resource, name in [
            (self._context, "context"),
            (self._browser, "browser"),
            (self._pw, "playwright"),
        ]:
            if resource is None:
                continue
            try:
                resource.close() if name != "playwright" else resource.stop()
            except Exception:
                logger.debug("Error closing %s", name, exc_info=True)
        self._context = self._browser = self._pw = self.page = None
        logger.info("Browser closed")
