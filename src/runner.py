"""Application runner — orchestrates a single job application end-to-end.

Detects the ATS, creates DB records, launches a browser, runs the adapter,
and updates application status + logs throughout.  Supports retries via
config.application.max_retries.
"""
from __future__ import annotations

import logging
import traceback

from src.ats.base import ApplyResult
from src.ats.detector import ATSType, detect_ats
from src.ats.greenhouse import GreenhouseAdapter
from src.ats.workday import WorkdayAdapter
from src.browser.session import BrowserSession
from src.config import AppConfig
from src.db.database import get_session
from src.db.models import ApplicationStatus
from src.db.repositories import (
    ApplicationLogRepository,
    ApplicationRepository,
    CustomQuestionRepository,
    JobRepository,
    UserRepository,
)
from src.resolver import QuestionResolver

logger = logging.getLogger(__name__)

_SUPPORTED_ATS = {ATSType.GREENHOUSE, ATSType.WORKDAY}


def run_application(
    job_url: str,
    config: AppConfig,
    *,
    headless: bool | None = None,
    keep_browser_open_for_user: bool = False,
) -> ApplyResult:
    """Run a single job application with automatic retries.

    ``headless`` overrides ``config.browser.headless`` when set (e.g. force a
    visible window for manual follow-up).

    When ``keep_browser_open_for_user`` is True and the outcome is ``stuck`` or
    ``ready``, the Playwright browser is left open so the user can finish the form.
    """
    ats_type = detect_ats(job_url)
    if ats_type not in _SUPPORTED_ATS:
        return ApplyResult(
            status="failed",
            error=f"Unsupported ATS (detected: {ats_type.value}). "
            f"Supported: {', '.join(a.value for a in _SUPPORTED_ATS)}.",
        )

    cfg = config
    if headless is not None:
        cfg = config.model_copy(
            deep=True,
            update={
                "browser": config.browser.model_copy(update={"headless": headless}),
            },
        )

    max_attempts = (cfg.application.max_retries + 1) if cfg.application.retry_failed else 1
    last_result = ApplyResult(status="failed", error="No attempts made")

    for attempt in range(1, max_attempts + 1):
        if attempt > 1:
            logger.info("Retry attempt %d/%d for %s", attempt, max_attempts, job_url)
        last_result = _run_single_attempt(
            job_url,
            ats_type,
            cfg,
            attempt,
            keep_browser_open_for_user=keep_browser_open_for_user,
        )

        if last_result.status in ("submitted", "ready", "stuck"):
            return last_result

    return last_result


def _run_single_attempt(
    job_url: str,
    ats_type: ATSType,
    config: AppConfig,
    attempt: int,
    *,
    keep_browser_open_for_user: bool = False,
) -> ApplyResult:
    """Execute one apply attempt.  Browser may stay open for manual completion."""
    session = None
    browser = None
    application_id: int | None = None
    attempt_result: ApplyResult | None = None

    try:
        # --- DB setup ---
        session = get_session()
        job_repo = JobRepository(session)
        app_repo = ApplicationRepository(session)
        log_repo = ApplicationLogRepository(session)
        user_repo = UserRepository(session)
        question_repo = CustomQuestionRepository(session)

        if config.user_profile is None:
            raise ValueError("run_application requires a config with user_profile set")
        user = user_repo.get_by_email(config.user_profile.email)
        if user is None:
            raise ValueError(
                f"No user found for email {config.user_profile.email!r}. "
                "Profile must be created via signup before applying."
            )
        logger.info("Runner: resolved user email=%s id=%s", config.user_profile.email, user.id)

        # Merge DB-answered custom_questions into config.known_answers so FormFillerAgent
        # can answer them from its system prompt. Config answers win on collision.
        answered_qs = question_repo.find_answered(user.id)
        if answered_qs:
            db_answers = {q.question_text: q.answer for q in answered_qs if q.answer}
            config = config.model_copy(
                deep=True,
                update={"known_answers": {**db_answers, **(config.known_answers or {})}},
            )
            logger.info("Runner: merged %d DB answers into known_answers", len(db_answers))

        job = job_repo.get_by_url(job_url, user_id=user.id)
        if not job:
            job = job_repo.create(
                user_id=user.id,
                title="(pending)",
                company="(pending)",
                url=job_url,
                ats_type=ats_type.value,
                source="manual",
            )

        application = app_repo.create(user_id=user.id, job_id=job.id)
        application_id = application.id
        app_repo.update_status(application_id, ApplicationStatus.IN_PROGRESS)
        log_repo.create(
            application_id=application_id,
            action="started",
            details=f"ATS: {ats_type.value}  attempt: {attempt}  URL: {job_url}",
        )

        # --- Browser setup ---
        use_stealth = config.browser.stealth_mode and ats_type == ATSType.WORKDAY
        browser = BrowserSession(headless=config.browser.headless, stealth=use_stealth)
        browser.launch()

        # Resolver is still used to persist unknown questions flagged by the agent
        resolver = QuestionResolver(
            known_answers=config.known_answers,
            question_repo=question_repo,
            user_id=user.id,
        )

        if ats_type == ATSType.WORKDAY:
            adapter = WorkdayAdapter(page=browser.page, config=config, resolver=resolver)
        else:
            adapter = GreenhouseAdapter(page=browser.page, config=config, resolver=resolver)

        logger.info(
            "Runner: adapter.apply starting (application_id=%s ats=%s)",
            application_id,
            ats_type.value,
        )
        attempt_result = adapter.apply(job_url)
        logger.info(
            "Runner: adapter.apply finished status=%s error=%r unknown=%s",
            attempt_result.status,
            (attempt_result.error or "")[:500],
            len(attempt_result.unknown_questions or []),
        )

        # --- Process result ---
        _record_result(
            attempt_result, application_id, app_repo, log_repo, session, browser, config,
            user_id=user.id,
            question_repo=question_repo,
        )
        return attempt_result

    except Exception as exc:
        logger.exception(
            "Application failed with unhandled error (application_id=%s): %s",
            application_id,
            exc,
        )
        attempt_result = ApplyResult(status="failed", error=str(exc))

        if session and application_id:
            try:
                app_repo.update_status(application_id, ApplicationStatus.FAILED)
                app = app_repo.get(application_id)
                if app is not None:
                    app.error_log = traceback.format_exc()
                    session.commit()

                if config.application.screenshot_on_error and browser:
                    path = browser.screenshot(f"error_{application_id}.png")
                    if path and app is not None:
                        app.screenshot_path = path
                        session.commit()
            except Exception:
                logger.debug("Failed to record error in DB", exc_info=True)

        return attempt_result

    finally:
        if browser:
            if (
                keep_browser_open_for_user
                and attempt_result is not None
                and attempt_result.status in ("stuck", "ready")
            ):
                logger.info(
                    "Leaving browser open — close the window when you are done (status=%s).",
                    attempt_result.status,
                )
            else:
                browser.close()
        if session:
            session.close()


def _record_result(
    result: ApplyResult,
    application_id: int,
    app_repo: ApplicationRepository,
    log_repo: ApplicationLogRepository,
    session,
    browser: BrowserSession,
    config: AppConfig,
    user_id: int | None = None,
    question_repo: CustomQuestionRepository | None = None,
) -> None:
    """Persist the outcome of an adapter's apply() call."""
    if result.status == "submitted":
        app_repo.update_status(application_id, ApplicationStatus.SUBMITTED)
        log_repo.create(application_id=application_id, action="submitted")

    elif result.status == "ready":
        log_repo.create(
            application_id=application_id,
            action="ready_to_submit",
            details="Paused before submit (auto_submit=false)",
        )
        logger.info("Application ready but auto_submit=false")

    elif result.status == "stuck":
        app_repo.update_status(application_id, ApplicationStatus.STUCK)
        for q in result.unknown_questions:
            log_repo.create(
                application_id=application_id,
                action="unknown_question",
                details=q,
            )
            # Persist to custom_questions so the user can answer them on the Questions page.
            if user_id is not None and question_repo is not None:
                try:
                    question_repo.get_or_create(user_id, q, answer=None)
                    logger.info("Saved unknown question for user_id=%s: %r", user_id, q[:120])
                except Exception:
                    logger.exception("Failed to save unknown question for user_id=%s", user_id)
            else:
                logger.warning(
                    "Cannot save unknown question — user_id=%s question_repo=%s",
                    user_id, question_repo,
                )

    elif result.status == "failed":
        app_repo.update_status(application_id, ApplicationStatus.FAILED)
        app = app_repo.get(application_id)
        if app is not None:
            app.error_log = result.error
            session.commit()
            if config.application.screenshot_on_error:
                path = browser.screenshot(f"failed_{application_id}.png")
                if path:
                    app.screenshot_path = path
                    session.commit()
