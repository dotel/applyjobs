"""Greenhouse ATS adapter.

Loads the posting, ensures ``#application_form`` is visible, then ``FormFillerAgent``
fills fields. The **listing** "Apply" / "Apply now" link is only clicked when that
form is not already present — it opens the application UI; it is not the final
"Submit application" control (that runs only after filling).

URL normalisation
-----------------
``job-boards.greenhouse.io/COMPANY/jobs/ID`` is a newer Greenhouse listing page that
embeds the application form in an ``#grnhse_iframe`` iframe.  The iframe src is set
by JavaScript only after passing a **reCAPTCHA Enterprise** challenge — which
Playwright (even visible/non-headless) typically fails silently (score-based, no
visible checkbox).  The result is that the iframe stays ``about:blank`` and the form
never loads.

``boards.greenhouse.io/COMPANY/jobs/ID`` now redirects back to ``job-boards.`` on
newer Greenhouse setups, so a simple subdomain swap does not help.

``boards.greenhouse.io/embed/job_app?for=COMPANY&token=ID`` is the **raw embed form
endpoint** that gets loaded inside ``#grnhse_iframe`` on the listing page.  Greenhouse
cannot redirect this endpoint without breaking every third-party embed, so it is
stable.  Navigating to it directly renders ``#application_form`` in the main document
with no reCAPTCHA gate.
"""
from __future__ import annotations

import logging
import re
import time

from playwright.sync_api import Frame, Page
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from src.agent.application_navigator import ApplicationNavigatorAgent
from src.agent.form_filler import FormFillerAgent
from src.ats.base import ApplyResult, ATSAdapter
from src.config import AppConfig
from src.resolver import QuestionResolver

logger = logging.getLogger(__name__)

# Matches: https://job-boards.greenhouse.io/COMPANY/jobs/JOB_ID
_JOB_BOARDS_RE = re.compile(
    r"https?://job-boards\.greenhouse\.io/([^/?#]+)/jobs/(\d+)",
    re.IGNORECASE,
)


def _to_embed_url(url: str) -> str:
    """Rewrite a ``job-boards.greenhouse.io`` listing URL to the raw embed form URL.

    ``job-boards.greenhouse.io/CO/jobs/ID`` embeds the form via ``#grnhse_iframe``
    whose src is set only after passing reCAPTCHA Enterprise (score-based, invisible,
    blocks Playwright).  ``boards.greenhouse.io/CO/jobs/ID`` now redirects back to
    the listing page on newer Greenhouse setups.

    ``boards.greenhouse.io/embed/job_app?for=CO&token=ID`` is the stable embed
    endpoint: it renders ``#application_form`` in the main document with no
    reCAPTCHA gate (Greenhouse cannot redirect it without breaking existing embeds).

    Returns the original URL unchanged if it does not match the listing pattern.
    """
    m = _JOB_BOARDS_RE.match(url)
    if not m:
        return url
    company, job_id = m.group(1), m.group(2)
    embed_url = f"https://boards.greenhouse.io/embed/job_app?for={company}&token={job_id}"
    logger.info(
        "Greenhouse: rewrote listing URL → embed form URL: %s → %s",
        url,
        embed_url,
    )
    return embed_url


# Third-party frames to ignore when looking for the application document.
_SKIP_FRAME_URL_SUBSTR = (
    "recaptcha.net",
    "google.com/recaptcha",
    "googleapis.com/static/proxy",
    "googletagmanager.com",
    "doubleclick.net",
)

# job-boards.greenhouse.io usually loads the form inside an iframe (often starts as about:blank).
_APP_IFRAME_LOCATOR = (
    "iframe#grnhse_iframe, "
    "iframe[id^='grnhse'], "
    "iframe[name^='grnhse'], "
    "iframe[src*='boards.greenhouse.io'], "
    "iframe[src*='boards.greenhouse.com'], "
    "iframe[src*='greenhouse.io/embed']"
)


class GreenhouseAdapter(ATSAdapter):
    """Fills and optionally submits a Greenhouse application form."""

    def __init__(self, page: Page, config: AppConfig, resolver: QuestionResolver):
        self.page = page
        self.config = config
        self.resolver = resolver
        # Set in apply() to the frame that actually contains #application_form (often an iframe).
        self._form_scope: Page | Frame = page

    def get_ats_type(self) -> str:
        return "greenhouse"

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def apply(self, job_url: str) -> ApplyResult:
        # Rewrite job-boards.greenhouse.io listing URL → direct embed form URL (bypasses
        # the reCAPTCHA Enterprise gate that prevents the #grnhse_iframe from loading).
        job_url = _to_embed_url(job_url)
        logger.info("Greenhouse apply: start url=%s", job_url)
        # 1–2. Navigate + Apply (LLM navigator or selectors)
        if self.config.application.use_llm_navigator:
            nav = ApplicationNavigatorAgent(self.page, self.config)
            code, detail = nav.open_apply_from_job_posting(job_url)
            if code == "sign_in_gate":
                return ApplyResult(
                    status="stuck",
                    unknown_questions=[detail or "Sign-in or account required"],
                )
            if code == "failed":
                return ApplyResult(
                    status="failed",
                    error=detail or "Could not open Greenhouse application",
                )
        else:
            try:
                logger.info("Greenhouse: loading job page (domcontentloaded)…")
                self.page.goto(job_url, wait_until="domcontentloaded", timeout=30_000)
            except PlaywrightTimeout:
                return ApplyResult(status="failed", error=f"Timed out loading {job_url}")

            try:
                self.page.wait_for_load_state("networkidle", timeout=12_000)
            except PlaywrightTimeout:
                logger.warning(
                    "Greenhouse: initial networkidle timeout (continuing — page may keep polling)"
                )
            logger.info(
                "Greenhouse: loaded title=%r url=%s",
                (self.page.title() or "")[:100],
                self.page.url,
            )

            self.page.wait_for_timeout(800)
            if self._application_form_already_visible():
                logger.info(
                    "Greenhouse: #application_form already visible — skipping listing Apply click"
                )
            else:
                self._click_listing_apply_to_open_form()

        # 3. Wait for #application_form (main document or embedded iframe — job-boards.greenhouse.io)
        logger.info("Greenhouse: waiting for #application_form (main or embed iframe, up to 90s)…")
        self._log_frames_snapshot("before form wait")
        scope = self._wait_for_application_form_scope(timeout_ms=90_000)
        if scope is None:
            return ApplyResult(
                status="failed",
                error=(
                    "Application form #application_form not found in time. "
                    "On job-boards.greenhouse.io the form loads in a boards.greenhouse.io iframe after Apply; "
                    "reCAPTCHA may block the embed until solved (use a visible browser). "
                    "Capture a screenshot if this persists."
                ),
            )
        self._form_scope = scope

        # 4. Let the agent fill all fields (a11y snapshot + LLM tools run inside _form_scope)
        logger.info(
            "Greenhouse: starting FormFillerAgent on form scope (frame url=%s)",
            (getattr(scope, "url", None) or "")[:120],
        )
        filler = FormFillerAgent(scope, self.config)
        try:
            unknown = filler.fill_page("greenhouse_form")
        except Exception as exc:
            logger.exception("Greenhouse: FormFillerAgent raised")
            return ApplyResult(
                status="failed",
                error=f"Form fill crashed: {exc}",
            )
        logger.info("Greenhouse: FormFillerAgent returned; unknown_count=%d", len(unknown))
        if unknown:
            logger.warning("Stuck on %d unknown question(s)", len(unknown))
            return ApplyResult(status="stuck", unknown_questions=unknown)

        # 4b. Never submit if the main application still looks empty (avoids validation failure)
        blank, blank_detail = self._application_form_looks_mostly_blank()
        if blank:
            logger.warning("Skipping submit — form still appears unfilled: %s", blank_detail)
            return ApplyResult(
                status="stuck",
                unknown_questions=[
                    "Application form still has empty required-looking fields after automation. "
                    f"{blank_detail} Complete the form in the browser, then submit yourself."
                ],
            )

        # 5. Submit or pause
        if self.config.application.auto_submit:
            self._click_submit()
            return ApplyResult(status="submitted")

        logger.info("Form filled — paused before submit (auto_submit=false)")
        return ApplyResult(status="ready")

    # ------------------------------------------------------------------
    # Navigation helpers (adapter's responsibility, not the agent's)
    # ------------------------------------------------------------------

    def _application_form_already_visible(self, timeout_ms: int = 3_000) -> bool:
        """True if the application form is already on-screen (any frame), no Apply click needed.

        Checks ``#application_form`` first (classic Greenhouse).  If absent, accepts any
        non-skipped frame that has at least ``_MIN_FALLBACK_FIELDS`` interactive inputs
        (new Greenhouse React UI which dropped the wrapper element ID).
        """
        deadline = time.monotonic() + timeout_ms / 1000.0
        while time.monotonic() < deadline:
            for frame in self.page.frames:
                if self._frame_url_skipped(frame.url or ""):
                    continue
                try:
                    loc = frame.locator("#application_form")
                    if loc.count() > 0 and loc.first.is_visible():
                        return True
                except Exception:
                    pass
                try:
                    n = self._form_interactive_count(frame)
                    if n >= self._MIN_FALLBACK_FIELDS:
                        return True
                except Exception:
                    pass
            self.page.wait_for_timeout(200)
        return False

    def _log_frames_snapshot(self, label: str) -> None:
        """Log iframe / frame URLs for debugging stuck loads."""
        try:
            parts: list[str] = []
            for i, fr in enumerate(self.page.frames):
                u = (fr.url or "").strip() or "(about:blank)"
                parts.append(f"[{i}] {u[:90]}")
            logger.info("Greenhouse frames %s: count=%d %s", label, len(parts), " | ".join(parts[:12]))
        except Exception as exc:
            logger.warning("Greenhouse: could not list frames: %s", exc)

    def _frame_url_skipped(self, url: str) -> bool:
        u = (url or "").lower()
        return any(s in u for s in _SKIP_FRAME_URL_SUBSTR)

    def _prime_application_iframe(self, budget_ms: int) -> None:
        """Wait for the Greenhouse embed iframe node on the listing page (src may fill after about:blank)."""
        if budget_ms < 2_000:
            return
        loc = self.page.locator(_APP_IFRAME_LOCATOR).first
        try:
            loc.wait_for(state="attached", timeout=budget_ms)
            logger.info("Greenhouse: embed iframe attached (selector prefix: iframe#grnhse…)")
        except PlaywrightTimeout:
            logger.info(
                "Greenhouse: embed iframe selector not attached within %sms — polling frames for #application_form",
                budget_ms,
            )

    def _form_interactive_count(self, frame: Frame) -> int:
        """Count interactive inputs for frame ranking.

        Prefers the count scoped to ``#application_form`` when that element exists.
        Falls back to counting all visible interactive inputs in the frame so that
        newer Greenhouse pages (job-boards.greenhouse.io React UI, no #application_form)
        are ranked correctly and not treated as empty.
        """
        if self._frame_url_skipped(frame.url or ""):
            return 0
        try:
            _interactive = (
                "input:not([type='hidden']):not([type='submit'])"
                ":not([type='button']):not([type='reset']), "
                "textarea, select"
            )
            if frame.locator("#application_form").count() > 0:
                return frame.locator(
                    "#application_form input:not([type='hidden']):not([type='submit'])"
                    ":not([type='button']):not([type='reset']), "
                    "#application_form textarea, #application_form select"
                ).count()
            # No #application_form — count all interactive fields in this frame.
            return frame.locator(_interactive).count()
        except Exception:
            return 0

    # Minimum visible interactive inputs required to accept a frame that has no
    # #application_form (new Greenhouse React UI on job-boards.greenhouse.io).
    _MIN_FALLBACK_FIELDS = 4

    def _try_form_scope_in_frame(self, frame: Frame) -> Frame | None:
        """Return ``frame`` if it contains the application form.

        Primary path: ``#application_form`` exists and is attached/visible (classic
        Greenhouse ``boards.greenhouse.io`` embed format).

        Fallback path: ``#application_form`` absent but the frame has at least
        ``_MIN_FALLBACK_FIELDS`` visible interactive inputs (new Greenhouse React UI on
        ``job-boards.greenhouse.io`` which dropped the wrapper element ID).
        """
        if self._frame_url_skipped(frame.url or ""):
            return None
        try:
            loc = frame.locator("#application_form")
            if loc.count() == 0:
                # No #application_form — accept the frame if it has enough form fields.
                n = self._form_interactive_count(frame)
                if n >= self._MIN_FALLBACK_FIELDS:
                    logger.info(
                        "Greenhouse: no #application_form in frame url=%s but %d interactive "
                        "fields found — using frame as form scope (new Greenhouse UI)",
                        (frame.url or "")[:100],
                        n,
                    )
                    return frame
                return None
            el = loc.first
            el.wait_for(state="attached", timeout=2_500)
        except Exception:
            return None
        try:
            el.wait_for(state="visible", timeout=4_000)
            return frame
        except Exception:
            pass
        try:
            el.scroll_into_view_if_needed(timeout=5_000)
            el.wait_for(state="visible", timeout=6_000)
            return frame
        except Exception:
            pass
        try:
            box = el.bounding_box()
            if box and box.get("width", 0) > 2 and box.get("height", 0) > 2:
                logger.warning(
                    "Greenhouse: #application_form attached with non-zero box but not 'visible' "
                    "(url=%s) — using this frame anyway",
                    (frame.url or "")[:100],
                )
                return frame
        except Exception:
            pass
        return None

    def _wait_for_application_form_scope(self, timeout_ms: int = 90_000) -> Frame | Page | None:
        """Return the Frame (or main Page) where ``#application_form`` is attached / visible."""
        started = time.monotonic()
        deadline = started + timeout_ms / 1000.0
        last_heartbeat = started
        # Short wait for the embed iframe on the listing page — do not burn the whole timeout here
        # (we still poll all frames below; CAPTCHA can delay iframe src / inner navigation).
        prime_budget = min(20_000, max(4_000, timeout_ms // 5))
        logger.info("Greenhouse: waiting up to %dms for embed iframe selector…", prime_budget)
        self._prime_application_iframe(prime_budget)

        captcha_warned = False
        while time.monotonic() < deadline:
            frames_list = list(self.page.frames)
            scored = [(self._form_interactive_count(f), f) for f in frames_list]
            scored.sort(key=lambda x: -x[0])
            ordered: list[Frame] = []
            seen: set[int] = set()
            for _, f in scored:
                fid = id(f)
                if fid not in seen:
                    ordered.append(f)
                    seen.add(fid)
            for frame in ordered:
                got = self._try_form_scope_in_frame(frame)
                if got is not None:
                    n_fields = self._form_interactive_count(frame)
                    logger.info(
                        "Greenhouse: resolved #application_form in frame url=%s (~%d interactive field(s))",
                        (frame.url or "")[:120],
                        n_fields,
                    )
                    return got

            now = time.monotonic()
            if now - last_heartbeat >= 5.0:
                elapsed = now - started
                logger.info(
                    "Greenhouse: still waiting for #application_form (%.0fs elapsed)…",
                    elapsed,
                )
                self._log_frames_snapshot("heartbeat")
                if not captcha_warned and elapsed >= 12.0:
                    captcha_warned = True
                    if any(
                        "recaptcha" in (fr.url or "").lower()
                        for fr in self.page.frames
                    ):
                        logger.warning(
                            "Greenhouse: reCAPTCHA frame detected — complete verification in the "
                            "browser if the application form never appears."
                        )
                for i, fr in enumerate(self.page.frames):
                    try:
                        n = fr.locator("#application_form").count()
                        if n > 0:
                            logger.info(
                                "Greenhouse: frame [%d] has #application_form count=%s url=%s",
                                i,
                                n,
                                (fr.url or "")[:100],
                            )
                    except Exception:
                        pass
                last_heartbeat = now
            self.page.wait_for_timeout(350)
        logger.error("Greenhouse: timeout — #application_form not found in any frame")
        self._log_frames_snapshot("timeout")
        return None

    def _click_listing_apply_to_open_form(self) -> None:
        """Click the job-posting CTA that opens the Greenhouse application (not Submit)."""
        for sel in [
            "a:has-text('Apply for this job')",
            "a:has-text('Apply now')",
            "a:has-text('Apply')",
            "button:has-text('Apply')",
        ]:
            btn = self.page.locator(sel)
            if btn.count() > 0 and btn.first.is_visible():
                logger.info("Greenhouse: clicking listing control matching %s", sel)
                try:
                    btn.first.scroll_into_view_if_needed(timeout=3_000)
                except Exception:
                    pass
                btn.first.click()
                logger.info(
                    "Greenhouse: Apply click dispatched; settling (avoid networkidle hang)…"
                )
                try:
                    self.page.wait_for_load_state("domcontentloaded", timeout=25_000)
                except PlaywrightTimeout:
                    logger.warning("Greenhouse: domcontentloaded timeout after Apply click")
                self.page.wait_for_timeout(1500)
                try:
                    self.page.wait_for_load_state("networkidle", timeout=10_000)
                except PlaywrightTimeout:
                    logger.warning(
                        "Greenhouse: networkidle timeout after Apply (normal for live polling) — continuing"
                    )
                logger.info(
                    "Greenhouse: after Apply: top url=%s title=%r",
                    self.page.url,
                    (self.page.title() or "")[:80],
                )
                self._log_frames_snapshot("after Apply click")
                return
        logger.warning("Greenhouse: no visible listing Apply control matched")

    def _application_form_looks_mostly_blank(self) -> tuple[bool, str]:
        """Detect when automation clearly did nothing (safety net against submitting empty forms).

        Only blocks if zero visible text fields were filled — i.e. the agent ran but
        touched nothing.  Empty optional fields are expected and must not block
        submission.  Falls back to ``document.body`` when ``#application_form`` is
        absent (new Greenhouse React UI).
        """
        try:
            result = self._form_scope.evaluate(
                """
                () => {
                    const form = document.querySelector('#application_form') || document.body;
                    let emptyText = 0, filledText = 0;
                    form.querySelectorAll(
                        'input[type="text"], input[type="email"], input[type="tel"], textarea'
                    ).forEach((el) => {
                        const st = window.getComputedStyle(el);
                        if (st.display === 'none' || st.visibility === 'hidden') return;
                        const r = el.getBoundingClientRect();
                        if (r.width < 2 || r.height < 2) return;
                        if (!el.value || !String(el.value).trim()) emptyText++;
                        else filledText++;
                    });
                    // Only flag as blank when automation touched nothing at all.
                    // Empty optional fields are normal and must not block submission.
                    const blank = filledText === 0 && emptyText >= 3;
                    const detail = filledText + ' filled, ' + emptyText + ' empty visible text fields.';
                    return { blank, detail };
                }
                """
            )
            return bool(result.get("blank")), str(result.get("detail", ""))
        except Exception as exc:
            logger.debug("blank-check failed: %s", exc)
            return False, ""

    def _click_submit(self) -> None:
        # Prefer submit control inside the application form (avoid stray page buttons).
        form_loc = self._form_scope.locator("#application_form")
        scopes = [form_loc, self._form_scope.locator("body")]
        for scope in scopes:
            if scope.count() == 0:
                continue
            container = scope.first
            for sel in [
                "button:has-text('Submit application')",
                "button:has-text('Submit Application')",
                "input[type='submit'][value*='Submit']",
                "button[type='submit']",
                "input[type='submit']",
                "button:has-text('Submit')",
            ]:
                btn = container.locator(sel)
                try:
                    if btn.count() > 0 and btn.last.is_visible():
                        btn.last.click()
                        logger.info("Clicked submit (%s)", sel)
                        try:
                            self.page.wait_for_load_state("networkidle", timeout=20_000)
                        except PlaywrightTimeout:
                            logger.warning("Greenhouse: networkidle timeout after submit")
                        return
                except Exception:
                    continue
        logger.warning("Submit button not found")
