"""LLM-driven navigation for job application flows (Workday-style multi-step).

FormFillerAgent fills fields on the *current* page and must not click Next/Submit.
This agent handles *navigation*: Apply, bypass sign-in gates when possible, Next,
and detecting Review/Submit — mirroring the split used for career discovery
(career_navigator) vs listing extraction.

Enable with ``application.use_llm_navigator: true`` in config. When false,
adapters keep deterministic selectors (default).
"""
from __future__ import annotations

import logging
from typing import Any

from playwright.sync_api import Page

from src.agent.core import AgentLoop, ToolDef
from src.config import AppConfig

logger = logging.getLogger(__name__)

# Outcome codes the model must pass to report_navigation_outcome.
_OPEN_CODES = frozenset({"form_ready", "sign_in_gate", "failed"})
_STEP_CODES = frozenset({"next_clicked", "review_visible", "failed"})
_REVIEW_CODES = frozenset({"submitted", "ready_no_submit", "failed"})


def _snapshot_limit(config: AppConfig) -> int:
    return max(8_000, int(config.llm.career_navigator_snapshot_max_chars))


def _build_apply_navigation_tools(page: Page, state: dict[str, Any], snapshot_max: int) -> list[ToolDef]:
    """Tools: snapshot, click, dropdown, scroll, wait, keys, terminal report."""

    def read_apply_snapshot() -> dict[str, Any]:
        try:
            snap = page.locator("body").aria_snapshot()
        except Exception as exc:
            return {"error": str(exc)}
        if not snap:
            return {"warning": "empty snapshot", "content": ""}
        limit = snapshot_max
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
        roles: list[str] = [role.lower()] if role else [
            "button", "link", "tab", "menuitem", "option",
        ]
        for r in roles:
            try:
                loc = page.get_by_role(r, name=name, exact=False)  # type: ignore[arg-type]
                if loc.count() > 0:
                    first = loc.first
                    if first.is_visible(timeout=2500):
                        first.click()
                        page.wait_for_timeout(900)
                        return {"ok": True, "role": r, "name": name}
            except Exception:
                continue
        try:
            tloc = page.get_by_text(name, exact=False)
            if tloc.count() > 0:
                first = tloc.first
                if first.is_visible(timeout=1500):
                    first.click()
                    page.wait_for_timeout(900)
                    return {"ok": True, "role": "text", "name": name}
        except Exception:
            pass
        return {"ok": False, "error": f"No control matched: {name!r}"}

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
                    return {"ok": False, "error": f"Option {option!r} not in list"}
            except Exception:
                continue
        return {"ok": False, "error": "Dropdown not found"}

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
            page.wait_for_timeout(800)
            return {"ok": True, "direction": d}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def wait_ms(milliseconds: int = 1500) -> dict[str, Any]:
        try:
            ms = max(200, min(int(milliseconds), 20_000))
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

    def report_navigation_outcome(code: str, detail: str = "") -> dict[str, Any]:
        code_norm = code.strip().lower().replace(" ", "_").replace("-", "_")
        state["outcome_code"] = code_norm
        state["outcome_detail"] = (detail or "").strip()
        return {"recorded": True, "code": code_norm}

    return [
        ToolDef(
            name="read_apply_snapshot",
            description="Accessibility snapshot of the page body. Call first.",
            parameters={"type": "object", "properties": {}},
            function=read_apply_snapshot,
        ),
        ToolDef(
            name="click_control",
            description="Click a visible button or link by its name (partial match ok).",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "role": {"type": "string", "description": "Optional: button, link, tab, menuitem"},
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
                    "label": {"type": "string"},
                    "option": {"type": "string"},
                },
                "required": ["label", "option"],
            },
            function=select_dropdown,
        ),
        ToolDef(
            name="scroll_page",
            description="Scroll: down, bottom, up, or top.",
            parameters={
                "type": "object",
                "properties": {"direction": {"type": "string"}},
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
            description='Press a key, e.g. "Escape".',
            parameters={
                "type": "object",
                "properties": {"key": {"type": "string"}},
                "required": ["key"],
            },
            function=press_key,
        ),
        ToolDef(
            name="report_navigation_outcome",
            description=(
                "REQUIRED when done: report exactly one outcome code for this phase. "
                "Do not end without calling this."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "Phase-specific outcome code (see system prompt).",
                    },
                    "detail": {"type": "string", "description": "Short reason if failed or gate"},
                },
                "required": ["code"],
            },
            function=report_navigation_outcome,
        ),
    ]


class ApplicationNavigatorAgent:
    """LLM + Playwright tools for application flow navigation (not field filling)."""

    def __init__(self, page: Page, config: AppConfig):
        self.page = page
        self.config = config

    def _max_iter(self) -> int:
        n = self.config.llm.application_navigator_max_iterations
        return max(5, min(int(n), 60))

    def _run_phase(
        self,
        allowed_codes: frozenset[str],
        system: str,
        user: str,
    ) -> tuple[str, str]:
        state: dict[str, Any] = {"outcome_code": None, "outcome_detail": ""}
        tools = _build_apply_navigation_tools(
            self.page, state, _snapshot_limit(self.config)
        )
        loop = AgentLoop(
            model=self.config.llm.model,
            tools=tools,
            max_iterations=self._max_iter(),
            requests_per_minute=self.config.llm.requests_per_minute,
            max_tokens=min(self.config.llm.max_tokens, 4096),
            api_base=self.config.llm.api_base,
        )
        loop.run(system, user)
        code = state.get("outcome_code") or "failed"
        detail = state.get("outcome_detail") or ""
        if code not in allowed_codes:
            logger.warning("Application navigator returned unknown code %r", code)
            return ("failed", detail or f"invalid outcome {code!r}")
        return (code, detail)

    def open_apply_from_job_posting(self, job_url: str) -> tuple[str, str]:
        """Load job URL, reach application flow. Outcomes: form_ready | sign_in_gate | failed."""
        try:
            self.page.goto(job_url, wait_until="domcontentloaded", timeout=45_000)
            self.page.wait_for_timeout(1500)
        except Exception as exc:
            return ("failed", str(exc))

        codes = ", ".join(sorted(_OPEN_CODES))
        system = f"""You navigate a job posting page (often Workday at myworkdayjobs.com).

Goal: start the application without signing in.

1. read_apply_snapshot first.
2. Click **Apply** for the job (not unrelated links).
3. If you see **Apply Manually** or **Use My Last Application**, prefer that over creating an account.
4. If the application form / questions are clearly visible (fields, steps), report form_ready.
5. If only **Sign In** / **Create Account** is available with no guest path, report sign_in_gate.
6. If stuck, report failed with a short detail.

When finished, call report_navigation_outcome with code exactly one of: {codes}."""

        user = (
            "The job posting should be loaded. Start the application flow as a guest "
            "when possible, then report the outcome."
        )
        return self._run_phase(_OPEN_CODES, system, user)

    def proceed_after_filled_page(self) -> tuple[str, str]:
        """After FormFillerAgent filled the current step. Outcomes: next_clicked | review_visible | failed."""
        codes = ", ".join(sorted(_STEP_CODES))
        system = f"""You are on a job application page where fields were just filled by another agent.

Do NOT fill form fields. Only navigate.

1. read_apply_snapshot.
2. If you see **Review**, **Summary**, **Submit** application, or a prominent final **Submit** for the whole application, report review_visible.
3. Otherwise click **Next** or **Continue** (often bottom navigation on Workday) to go to the next step.
4. After a successful Next click, report next_clicked.
5. If Next is missing and it is not clearly the final review page, report failed.

Call report_navigation_outcome with exactly one of: {codes}."""

        user = "Advance to the next application step or detect the review/submit page."
        return self._run_phase(_STEP_CODES, system, user)

    def handle_review_page(self) -> tuple[str, str]:
        """Review / submit page. Outcomes: submitted | ready_no_submit | failed."""
        auto = self.config.application.auto_submit
        codes = ", ".join(sorted(_REVIEW_CODES))
        system = f"""You are on the final review (or submit) step of a job application.

1. read_apply_snapshot.
2. If there is an agreement / terms checkbox, check it.
3. auto_submit for this run is **{auto}**.
   - If true: click **Submit** (or equivalent) to send the application, then report submitted.
   - If false: do NOT submit; ensure the form is ready, then report ready_no_submit.
4. If you cannot complete the step, report failed with detail.

Call report_navigation_outcome with exactly one of: {codes}."""

        user = "Complete the review step per instructions."
        return self._run_phase(_REVIEW_CODES, system, user)
