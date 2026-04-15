"""Workday ATS adapter.

Handles multi-page Workday application flows at *.myworkdayjobs.com.

Navigation (Apply / Next / Review) can be **deterministic** (default) or **LLM-driven**
via ``ApplicationNavigatorAgent`` when ``application.use_llm_navigator`` is true.
``FormFillerAgent`` always handles field filling on each step.

Workday applications typically proceed through these pages:
  1. Job details → click Apply
  2. Sign-in / account gate (try to bypass)
  3. My Information  — name, contact, source
  4. My Experience   — resume upload, work history, education
  5. Application Questions — custom employer questions
  6. Voluntary Self-Identification — EEO (usually skippable)
  7. Review & Submit

Each page is detected by header text and characteristic elements, then
filled with the appropriate handler.
"""
from __future__ import annotations

import logging
import random
import re
import time

from playwright.sync_api import Page
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from src.agent.application_navigator import ApplicationNavigatorAgent
from src.ats.base import ApplyResult, ATSAdapter
from src.config import AppConfig
from src.resolver import QuestionResolver

logger = logging.getLogger(__name__)

# Workday uses data-automation-id extensively
_SEL = {
    "apply_btn": '[data-automation-id="jobPostingApplyButton"]',
    "apply_manually": 'a:has-text("Apply Manually"), button:has-text("Apply Manually")',
    "use_last_app": 'button:has-text("Use My Last Application"), a:has-text("Use My Last Application")',
    "next_btn": '[data-automation-id="bottom-navigation-next-button"]',
    "submit_btn": '[data-automation-id="bottom-navigation-submit-button"]',
    "agree_checkbox": '[data-automation-id="agreementCheckbox"] input, input[data-automation-id="autofillCheckbox"]',
}

MAX_PAGES = 12


class WorkdayAdapter(ATSAdapter):
    """Fills and optionally submits a Workday application form.

    Navigation, page detection, and sign-in gate handling stay here.
    All form field filling is delegated to FormFillerAgent.
    """

    def __init__(self, page: Page, config: AppConfig, resolver: QuestionResolver):
        from src.agent.form_filler import FormFillerAgent

        self.page = page
        self.config = config
        self.resolver = resolver
        self._min_delay = config.browser.min_delay_seconds
        self._max_delay = config.browser.max_delay_seconds
        self._filler = FormFillerAgent(page, config)

    def get_ats_type(self) -> str:
        return "workday"

    # ==================================================================
    # Main entry
    # ==================================================================

    def apply(self, job_url: str) -> ApplyResult:
        use_llm_nav = self.config.application.use_llm_navigator

        # 1–3. Job posting → Apply → gate (deterministic or LLM navigator)
        if use_llm_nav:
            nav = ApplicationNavigatorAgent(self.page, self.config)
            code, detail = nav.open_apply_from_job_posting(job_url)
            if code == "sign_in_gate":
                return ApplyResult(
                    status="stuck",
                    unknown_questions=[
                        detail or "Workday requires sign-in; no guest path found",
                    ],
                )
            if code == "failed":
                return ApplyResult(
                    status="failed",
                    error=detail or "Application navigator could not start apply flow",
                )
            self._wait_for_ready()
        else:
            try:
                self.page.goto(job_url, wait_until="domcontentloaded", timeout=45_000)
                self._wait_for_ready()
            except PlaywrightTimeout:
                return ApplyResult(status="failed", error=f"Timed out loading {job_url}")

            if not self._click_apply():
                return ApplyResult(
                    status="failed", error="Apply button not found on job page"
                )

            gate_result = self._handle_signin_gate()
            if gate_result is not None:
                return gate_result

        # 4. Walk through multi-page form
        all_unknown: list[str] = []
        for page_num in range(1, MAX_PAGES + 1):
            self._wait_for_ready()
            page_type = self._detect_page()
            logger.info("Page %d detected as: %s", page_num, page_type)

            unknown = self._fill_page(page_type)
            if unknown:
                all_unknown.extend(unknown)
                logger.warning("Unknown questions on page %d: %s", page_num, unknown)
                return ApplyResult(status="stuck", unknown_questions=all_unknown)

            if page_type == "review":
                return (
                    self._handle_review_llm()
                    if use_llm_nav
                    else self._handle_review()
                )

            if use_llm_nav:
                nav = ApplicationNavigatorAgent(self.page, self.config)
                step_code, step_detail = nav.proceed_after_filled_page()
                if step_code == "review_visible":
                    return self._handle_review_llm()
                if step_code != "next_clicked":
                    return ApplyResult(
                        status="failed",
                        error=step_detail or "Navigator could not advance to next step",
                    )
            else:
                if not self._click_next():
                    if self._is_submit_visible():
                        return self._handle_review()
                    logger.warning("No Next or Submit button on page %d", page_num)
                    break

            self._delay()

        return ApplyResult(
            status="failed",
            error=f"Could not complete flow after {MAX_PAGES} pages",
        )

    def _handle_review_llm(self) -> ApplyResult:
        """Review/submit via ApplicationNavigatorAgent."""
        nav = ApplicationNavigatorAgent(self.page, self.config)
        code, detail = nav.handle_review_page()
        if code == "submitted":
            return ApplyResult(status="submitted")
        if code == "ready_no_submit":
            return ApplyResult(status="ready")
        return ApplyResult(status="failed", error=detail or "Review step failed")

    # ==================================================================
    # Page detection
    # ==================================================================

    def _detect_page(self) -> str:
        p = self.page

        if self._is_submit_visible():
            return "review"

        # Collect visible header text
        header_text = self._get_header_text()

        if re.search(r"my\s*information|personal\s*info|contact|source", header_text):
            return "my_info"
        if re.search(r"experience|resume|education|work\s*history", header_text):
            return "experience"
        if re.search(r"question|screening|additional", header_text):
            return "questions"
        if re.search(r"voluntary|self.identification|eeo|diversity|veteran|disability", header_text):
            return "voluntary"
        if re.search(r"review|summary|confirm", header_text):
            return "review"

        # Fallback: if Next button exists, try generic form fill
        if p.locator(_SEL["next_btn"]).count() > 0:
            return "generic_form"

        return "unknown"

    def _get_header_text(self) -> str:
        headers = self.page.locator(
            "h2, h3, "
            '[data-automation-id*="pageHeader"], '
            '[data-automation-id*="stepHeader"], '
            '[data-automation-id*="sectionHeader"]'
        )
        parts: list[str] = []
        for i in range(min(headers.count(), 8)):
            try:
                parts.append(headers.nth(i).inner_text(timeout=1500))
            except Exception:
                continue
        return " ".join(parts).lower()

    # ==================================================================
    # Page handlers — all delegated to FormFillerAgent
    # ==================================================================

    def _fill_page(self, page_type: str) -> list[str]:
        """Fill the current page via LLM. Returns unknown required questions."""
        if page_type in ("review", "unknown"):
            return []
        return self._filler.fill_page(page_type)

    # ==================================================================
    # Navigation
    # ==================================================================

    def _click_apply(self) -> bool:
        for sel in [
            _SEL["apply_btn"],
            'a:has-text("Apply")',
            'button:has-text("Apply")',
        ]:
            btn = self.page.locator(sel)
            if btn.count() > 0 and btn.first.is_visible():
                btn.first.click()
                self._delay()
                self._wait_for_ready()
                logger.info("Clicked Apply button")
                return True
        return False

    def _handle_signin_gate(self) -> ApplyResult | None:
        """Try to bypass the sign-in page.  Returns ApplyResult only on failure."""
        self._wait_for_ready()

        # Best case: "Apply Manually" link (skips account creation)
        for sel in [_SEL["apply_manually"], _SEL["use_last_app"]]:
            btn = self.page.locator(sel)
            if btn.count() > 0 and btn.first.is_visible():
                btn.first.click()
                self._delay()
                self._wait_for_ready()
                logger.info("Bypassed sign-in gate")
                return None

        # Check if we're on a sign-in wall
        signin_indicators = self.page.locator(
            '[data-automation-id="signIn"], '
            'button:has-text("Sign In"), '
            '[data-automation-id="createAccountSubmitButton"]'
        )
        if signin_indicators.count() > 0 and signin_indicators.first.is_visible():
            # We're stuck at the sign-in wall
            return ApplyResult(
                status="stuck",
                unknown_questions=["Workday requires sign-in/account creation to apply"],
            )

        # No gate detected — form is directly visible
        return None

    def _click_next(self) -> bool:
        btn = self.page.locator(_SEL["next_btn"])
        if btn.count() > 0 and btn.first.is_visible():
            btn.first.click()
            self._wait_for_ready()
            return True
        return False

    def _is_submit_visible(self) -> bool:
        btn = self.page.locator(_SEL["submit_btn"])
        return btn.count() > 0 and btn.first.is_visible()

    def _handle_review(self) -> ApplyResult:
        """On the final review page: agree to terms and optionally submit."""
        # Try to check the agreement checkbox
        agree = self.page.locator(_SEL["agree_checkbox"])
        if agree.count() > 0:
            try:
                agree.first.check()
                self._delay(short=True)
            except Exception:
                pass

        if self.config.application.auto_submit:
            submit = self.page.locator(_SEL["submit_btn"])
            if submit.count() > 0 and submit.first.is_visible():
                submit.first.click()
                self._wait_for_ready()
                logger.info("Application submitted")
                return ApplyResult(status="submitted")
            return ApplyResult(status="failed", error="Submit button not found on review page")

        logger.info("Application filled — paused before submit (auto_submit=false)")
        return ApplyResult(status="ready")

    # ==================================================================
    # Utility
    # ==================================================================

    def _wait_for_ready(self) -> None:
        """Wait for Workday's dynamic rendering to settle."""
        try:
            self.page.wait_for_load_state("domcontentloaded", timeout=15_000)
        except PlaywrightTimeout:
            pass
        # Give React a moment to render
        self.page.wait_for_timeout(1500)

    def _delay(self, *, short: bool = False) -> None:
        """Human-like pause between actions."""
        if short:
            time.sleep(random.uniform(0.3, 0.8))
        else:
            time.sleep(random.uniform(self._min_delay, self._max_delay))
