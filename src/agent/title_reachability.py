"""LLM-only gate: is this job title clearly above the candidate's level?

Runs before opening each listing in Playwright during bulk discovery. Use
``llm.classifier_model`` (and optional ``llm.classifier_api_base``) for a cheap
or local model; defaults to the main ``llm.model`` when unset.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any

import litellm

from src.config import AppConfig

litellm.drop_params = True

logger = logging.getLogger(__name__)

_last_completion_ts = 0.0


def _throttle(rpm: int) -> None:
    global _last_completion_ts
    interval = (60.0 / max(1, rpm)) * 1.1
    elapsed = time.monotonic() - _last_completion_ts
    wait = interval - elapsed
    if wait > 0:
        time.sleep(wait)


def _strip_json_blob(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return text
    if text.startswith("```"):
        lines = text.split("\n")
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines)
    return text.strip()


def _parse_skip_response(content: str) -> tuple[bool, str]:
    try:
        data = json.loads(_strip_json_blob(content))
    except json.JSONDecodeError:
        return False, "unparseable"
    if not isinstance(data, dict):
        return False, "not_object"
    skip = data.get("skip")
    reason = str(data.get("reason", "") or "")
    if skip is True:
        return True, reason
    return False, reason


def should_skip_unreachable_title(config: AppConfig, title: str) -> bool:
    """Return True to skip Playwright + DB save for this title (LLM decides)."""
    if not title or not title.strip():
        return False
    up = config.user_profile
    if up is None:
        return False

    yoe = up.years_of_experience or 0
    targets = ", ".join(config.job_search.titles or []) or "(any technical IC role)"
    skills_preview = ", ".join(list(up.skills or [])[:12]) or "(none listed)"

    system = (
        "You decide if a job title is clearly too senior or out of reach for the "
        "candidate, using only the title and their stated experience. "
        "Examples that are usually too senior for about 3 years YOE: Staff Engineer, "
        "Principal Engineer, Distinguished Engineer, Director of Engineering, VP Engineering. "
        "Do not skip for plain Senior Engineer or Lead when the candidate could plausibly "
        "apply — only skip when the title alone strongly signals a much higher level. "
        "If uncertain, do not skip. "
        'Reply with ONLY valid JSON: {"skip": true|false, "reason": "short phrase"}'
    )
    user_msg = (
        f"Candidate years of experience (approx): {yoe}\n"
        f"Target roles they want: {targets}\n"
        f"Skills (context): {skills_preview}\n\n"
        f'Job title: "{title.strip()}"'
    )

    model = config.llm.classifier_model or config.llm.model
    api_base = config.llm.classifier_api_base or config.llm.api_base

    kwargs: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user_msg},
        ],
        "max_tokens": config.llm.classifier_max_tokens,
        "temperature": 0,
    }
    if api_base:
        kwargs["api_base"] = api_base

    _throttle(config.llm.requests_per_minute)

    try:
        resp = litellm.completion(**kwargs)
        content = (resp.choices[0].message.content or "").strip()
        _last_completion_ts = time.monotonic()
    except Exception as exc:
        _last_completion_ts = time.monotonic()
        logger.warning("Title reachability LLM failed (%s); not skipping job", exc)
        return False

    skip, reason = _parse_skip_response(content)
    if skip:
        logger.debug("Title reachability skip: %s — %s", title, reason)
    return skip
