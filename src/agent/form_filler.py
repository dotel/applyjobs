"""Agentic form filler — uses LLM tool calling to fill a single form page.

Design:
  The adapter (Greenhouse/Workday) still handles all navigation:
    - click Apply
    - click Next / Submit
    - detect page type
    - handle sign-in gates

  FormFillerAgent handles only the filling:
    1. read_form_state()  →  Playwright aria snapshot of #application_form (same idea as read_page)
    2. fill_field() / select_option() / check_option()  →  aria-ref from the snapshot, or role/label locators
    3. flag_unknown()     →  LLM marks questions it can't answer

  Field discovery uses ``locator.aria_snapshot()`` (YAML a11y tree). On Playwright **1.59+**,
  ``mode="ai"`` adds ``[ref=eN]`` markers; actions then use ``page.locator("aria-ref=eN")``.
  On older Playwright (e.g. 1.58), the snapshot has no refs — use accessible names as ``label``.

  Pass a Playwright Page **or** the Frame that contains the application form (Greenhouse
  often embeds the form in an iframe on job-boards.greenhouse.io).

  The adapter calls fill_page() and gets back a list of unknown required
  questions (empty list = all filled, proceed to Next).
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from playwright.sync_api import Frame, Page

from src.agent.core import AgentLoop, ToolDef
from src.config import AppConfig

logger = logging.getLogger(__name__)

# Page or the iframe Frame that contains the ATS form (Greenhouse embeds forms often).
PlaywrightFormRoot = Page | Frame

_MAX_ARIA_SNAPSHOT_CHARS = 24_000

_SCAN_EMPTY_REQUIRED_JS = """
() => {
    const form = document.querySelector('#application_form') || document.body;
    const result = [];

    function getLabel(el) {
        if (el.getAttribute('aria-label'))
            return el.getAttribute('aria-label').trim();
        const lbid = el.getAttribute('aria-labelledby');
        if (lbid) {
            const parts = lbid.trim().split(/\\s+/);
            const text = parts.map(id => {
                const n = document.getElementById(id);
                return n ? n.textContent.trim() : '';
            }).filter(Boolean).join(' ');
            if (text) return text;
        }
        if (el.id) {
            const lbl = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
            if (lbl) return lbl.textContent.trim();
        }
        return el.getAttribute('placeholder') || el.getAttribute('name') || el.id || '(unknown field)';
    }

    const sel = [
        'input[required]:not([type="hidden"]):not([type="submit"]):not([type="button"]):not([type="reset"]):not([type="file"])',
        'textarea[required]',
        'select[required]',
        '[aria-required="true"]:not([type="hidden"])',
    ].join(',');

    form.querySelectorAll(sel).forEach(el => {
        const st = window.getComputedStyle(el);
        if (st.display === 'none' || st.visibility === 'hidden') return;
        const r = el.getBoundingClientRect();
        if (r.width < 2 || r.height < 2) return;
        if (!el.value || !String(el.value).trim()) {
            result.push(getLabel(el));
        }
    });
    return result;
}
"""


def _form_root_locator(root: PlaywrightFormRoot):
    """Prefer ``#application_form``, then a likely application ``form``, else ``body``."""
    for sel in ("#application_form", "form[action*='application']"):
        loc = root.locator(sel).first
        try:
            if loc.count() > 0:
                loc.wait_for(state="attached", timeout=3_000)
                return loc
        except Exception:
            continue
    return root.locator("body").first


def _owner_page(root: PlaywrightFormRoot) -> Page:
    """Tab ``Page`` that owns ``root``. ``aria-ref=…`` from iframe snapshots resolves here, not on ``Frame``."""
    if isinstance(root, Page):
        return root
    return root.page


def _normalize_aria_ref(ref: str) -> str:
    ref = (ref or "").strip()
    if not ref:
        return ""
    if ref.startswith("e") and ref[1:].isdigit():
        return ref
    if ref.isdigit():
        return f"e{ref}"
    return ref


# ======================================================================
# Tool implementations (closures over the Playwright page)
# ======================================================================

def _build_tools(page: PlaywrightFormRoot, resume_path: str, unknown_out: list[str]) -> list[ToolDef]:
    """Create the tool set for one fill_page() call."""
    tab = _owner_page(page)

    # --- read_form_state ---

    def read_form_state() -> dict[str, Any]:
        """Snapshot the application form subtree via Playwright's accessibility tree (aria snapshot)."""
        root = _form_root_locator(page)
        try:
            try:
                yaml = root.aria_snapshot(mode="ai")
            except TypeError:
                # Playwright < 1.59: no ``mode`` kwarg — default snapshot (no [ref=eN]).
                yaml = root.aria_snapshot()
        except Exception as exc:
            return {"error": str(exc)}

        n_refs = len(re.findall(r"\[ref=e\d+\]", yaml))
        if len(yaml) > _MAX_ARIA_SNAPSHOT_CHARS:
            yaml = yaml[:_MAX_ARIA_SNAPSHOT_CHARS] + "\n...(truncated)"

        logger.info(
            "FormFiller read_form_state: aria_snapshot chars=%d ref_markers=%d",
            len(yaml),
            n_refs,
        )
        return {
            "aria_snapshot": yaml,
            "ref_markers": n_refs,
            "hint": (
                "Controls show [ref=eN] in ai mode. Prefer fill_field(ref='eN', ...) / "
                "select_option(ref='eN', ...) / check_option(ref='eN', ...). "
                "If a line has no ref, use the quoted accessible name as `label`."
            ),
        }

    # --- fill_field ---

    def fill_field(
        label: str,
        value: str,
        ref: str = "",
    ) -> dict[str, Any]:
        """Fill a text field using ``aria-ref`` from read_form_state, or label/role locators."""
        ref = _normalize_aria_ref(ref)

        def _fill_via_playwright_locator(loc) -> None:
            loc.click(timeout=2_000)
            loc.fill(value, timeout=5_000)

        if ref:
            try:
                loc = tab.locator(f"aria-ref={ref}")
                if loc.count() > 0:
                    el = loc.first
                    el.wait_for(state="visible", timeout=3_000)
                    _fill_via_playwright_locator(el)
                    logger.info("FormFiller fill_field: ok via aria-ref=%s", ref)
                    return {"ok": True, "label": label, "ref": ref, "via": "aria-ref", "value": value}
            except Exception as exc:
                logger.debug("fill_field aria-ref=%s: %s", ref, exc)

        label_short = (label or "").split("\n")[0].strip()[:120]
        for strategy in (
            lambda: page.get_by_label(label_short, exact=False),
            lambda: page.get_by_label(label, exact=False),
            lambda: page.get_by_role("textbox", name=label_short, exact=False),
            lambda: page.get_by_role("textbox", name=label, exact=False),
            lambda: page.get_by_role("spinbutton", name=label_short, exact=False),
            lambda: page.get_by_placeholder(label_short, exact=False),
        ):
            try:
                loc = strategy()
                if loc.count() > 0 and loc.first.is_visible(timeout=1_000):
                    _fill_via_playwright_locator(loc.first)
                    logger.info("FormFiller fill_field: ok via a11y_locator label=%r", label_short[:60])
                    return {"ok": True, "label": label, "via": "a11y_locator", "value": value}
            except Exception:
                continue
        logger.warning(
            "FormFiller fill_field failed label=%r ref=%r",
            label_short[:80],
            ref or "(none)",
        )
        return {
            "ok": False,
            "label": label,
            "error": "Field not found — pass ref from read_form_state (e.g. e12) or a matching accessible name as label",
        }

    # --- select_option ---

    def select_option(label: str, option: str, ref: str = "") -> dict[str, Any]:
        """Select a dropdown option via ``aria-ref`` or combobox/listbox role locators."""
        ref = _normalize_aria_ref(ref)
        if ref:
            try:
                loc = tab.locator(f"aria-ref={ref}")
                if loc.count() == 0:
                    return {"ok": False, "label": label, "error": f"No element for aria-ref={ref}"}
                el = loc.first
                el.wait_for(state="visible", timeout=3_000)
                tag = el.evaluate("e => e.tagName.toLowerCase()")
                if tag == "select":
                    opts = [o.inner_text().strip() for o in el.locator("option").all()]
                    match = next((o for o in opts if o.lower() == option.lower()), None)
                    match = match or next((o for o in opts if option.lower() in o.lower()), None)
                    if match:
                        el.select_option(label=match)
                        return {"ok": True, "label": label, "ref": ref, "selected": match}
                    return {"ok": False, "label": label, "error": f"Option {option!r} not in native select"}
                el.click()
                tab.wait_for_timeout(400)
                listbox = page.get_by_role("listbox")
                if listbox.count() > 0:
                    opt_loc = listbox.get_by_role("option", name=option, exact=False)
                    if opt_loc.count() > 0:
                        opt_loc.first.click()
                        return {"ok": True, "label": label, "ref": ref, "selected": option}
                    for opt in listbox.get_by_role("option").all():
                        text = opt.inner_text().strip()
                        if option.lower() in text.lower():
                            opt.click()
                            return {"ok": True, "label": label, "ref": ref, "selected": text}
                tab.keyboard.press("Escape")
            except Exception as exc:
                logger.debug("select_option aria-ref: %s", exc)

        label_short = (label or "").split("\n")[0].strip()[:120]
        # Try native <select> first
        for loc_fn in [
            lambda: page.get_by_label(label_short, exact=False),
            lambda: page.get_by_label(label, exact=False),
            lambda: page.get_by_role("combobox", name=label_short, exact=False),
            lambda: page.get_by_role("combobox", name=label, exact=False),
        ]:
            try:
                loc = loc_fn()
                if loc.count() == 0:
                    continue
                el = loc.first
                if not el.is_visible(timeout=1000):
                    continue
                tag = el.evaluate("el => el.tagName.toLowerCase()")
                if tag == "select":
                    # Native select — try exact then partial
                    opts = [o.inner_text().strip() for o in el.locator("option").all()]
                    match = next((o for o in opts if o.lower() == option.lower()), None)
                    match = match or next((o for o in opts if option.lower() in o.lower()), None)
                    if match:
                        el.select_option(label=match)
                        return {"ok": True, "label": label, "selected": match}
                else:
                    # Custom dropdown (Workday) — click trigger, find option in listbox
                    el.click()
                    tab.wait_for_timeout(600)
                    listbox = page.get_by_role("listbox")
                    if listbox.count() > 0:
                        # exact match
                        opt_loc = listbox.get_by_role("option", name=option, exact=False)
                        if opt_loc.count() > 0:
                            opt_loc.first.click()
                            return {"ok": True, "label": label, "selected": option}
                        # partial match
                        all_opts = listbox.get_by_role("option").all()
                        for opt in all_opts:
                            text = opt.inner_text().strip()
                            if option.lower() in text.lower():
                                opt.click()
                                return {"ok": True, "label": label, "selected": text}
                    # Escape if nothing matched
                    tab.keyboard.press("Escape")
                    return {"ok": False, "label": label, "error": f"Option '{option}' not found in listbox"}
            except Exception as exc:
                continue

        return {"ok": False, "label": label, "error": "Dropdown not found"}

    # --- check_option ---

    def check_option(label: str, option: str, ref: str = "") -> dict[str, Any]:
        """Check a control using ``aria-ref`` from the snapshot, or radiogroup / role locators."""
        ref = _normalize_aria_ref(ref)
        if ref:
            try:
                loc = tab.locator(f"aria-ref={ref}")
                if loc.count() > 0:
                    loc.first.check()
                    return {"ok": True, "label": label, "ref": ref, "checked": option}
            except Exception as exc:
                logger.debug("check_option aria-ref: %s", exc)

        # Try radio buttons in a group named label
        try:
            group = page.get_by_role("radiogroup", name=label, exact=False)
            if group.count() > 0:
                radio = group.get_by_role("radio", name=option, exact=False)
                if radio.count() > 0:
                    radio.first.check()
                    return {"ok": True, "label": label, "checked": option}
        except Exception:
            pass

        # Try individual radio/checkbox by its own label
        for role in ("radio", "checkbox"):
            try:
                loc = page.get_by_role(role, name=option, exact=False)
                if loc.count() > 0 and loc.first.is_visible(timeout=1000):
                    loc.first.check()
                    return {"ok": True, "label": label, "checked": option}
            except Exception:
                continue

        # Fallback: find by label text then check sibling input
        try:
            loc = page.get_by_label(option, exact=False)
            if loc.count() > 0:
                loc.first.check()
                return {"ok": True, "label": label, "checked": option}
        except Exception:
            pass

        return {"ok": False, "label": label, "error": f"Radio/checkbox '{option}' not found"}

    # --- upload_resume ---

    def upload_resume() -> dict[str, Any]:
        """Upload the configured resume file."""
        if not resume_path:
            return {"ok": False, "error": "No resume_path configured in config.yaml"}
        path = Path(resume_path)
        if not path.exists():
            return {"ok": False, "error": f"Resume file not found: {resume_path}"}
        try:
            file_input = page.locator("input[type='file']").first
            if file_input.count() == 0:
                return {"ok": False, "error": "No file input found on page"}
            file_input.set_input_files(str(path))
            return {"ok": True, "file": path.name}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # --- flag_unknown ---

    def flag_unknown(question_text: str, reason: str = "") -> dict[str, Any]:
        """Mark a question as unanswerable — it will be stored for human review."""
        unknown_out.append(question_text)
        logger.warning("Unknown question flagged: %s", question_text)
        return {"recorded": True, "question": question_text}

    # --- assemble tool list ---

    return [
        ToolDef(
            name="read_form_state",
            description=(
                "Read the application form via the browser accessibility tree (Playwright aria snapshot). "
                "Returns YAML with roles and names; in ai mode, interactive nodes include [ref=eN]. "
                "Always call this first. Scope is #application_form when present."
            ),
            parameters={"type": "object", "properties": {}},
            function=read_form_state,
        ),
        ToolDef(
            name="fill_field",
            description=(
                "Fill a text-style control. Prefer ref from read_form_state (e.g. ref=e12). "
                "Otherwise pass label as the quoted accessible name from the snapshot."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "label": {
                        "type": "string",
                        "description": "Accessible name for the field (from the snapshot line) if ref is not used",
                    },
                    "value": {"type": "string", "description": "The value to fill in"},
                    "ref": {
                        "type": "string",
                        "description": "Element ref from the snapshot, e.g. e12 (include the e prefix)",
                    },
                },
                "required": ["label", "value"],
            },
            function=fill_field,
        ),
        ToolDef(
            name="select_option",
            description=(
                "Open a dropdown and pick an option. Prefer ref from read_form_state for the combobox/select."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "label": {"type": "string", "description": "Accessible name of the dropdown if ref is not used"},
                    "option": {"type": "string", "description": "The option text to select"},
                    "ref": {
                        "type": "string",
                        "description": "Snapshot ref for the dropdown control, e.g. e15",
                    },
                },
                "required": ["label", "option"],
            },
            function=select_option,
        ),
        ToolDef(
            name="check_option",
            description=(
                "Check a radio or checkbox. Prefer ref from the snapshot for that control; "
                "otherwise use label (group) and option (choice text)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "label": {"type": "string", "description": "Radio group / question accessible name"},
                    "option": {"type": "string", "description": "The specific choice to select"},
                    "ref": {
                        "type": "string",
                        "description": "Snapshot ref for the radio or checkbox to check",
                    },
                },
                "required": ["label", "option"],
            },
            function=check_option,
        ),
        ToolDef(
            name="upload_resume",
            description="Upload the user's resume file to the file input on the current page.",
            parameters={"type": "object", "properties": {}},
            function=upload_resume,
        ),
        ToolDef(
            name="flag_unknown",
            description=(
                "Use this when you encounter a required question you cannot answer "
                "from the user's profile. The question will be stored for human review "
                "and the application will be paused."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "question_text": {"type": "string", "description": "The full question text"},
                    "reason": {"type": "string", "description": "Why you can't answer it"},
                },
                "required": ["question_text"],
            },
            function=flag_unknown,
        ),
    ]


# ======================================================================
# System prompt
# ======================================================================

def _build_system_prompt(config: AppConfig) -> str:
    p = config.user_profile

    name_parts = p.name.strip().split()
    first_name = name_parts[0] if name_parts else ""
    last_name = " ".join(name_parts[1:]) if len(name_parts) > 1 else ""

    gender_lower = (p.gender or "").lower()
    if any(w in gender_lower for w in ("male", "man", "boy")):
        pronouns_default = "He/Him"
    elif any(w in gender_lower for w in ("female", "woman", "girl")):
        pronouns_default = "She/Her"
    else:
        pronouns_default = "Prefer not to say"

    exp_lines = "\n".join(
        f"  - {e.title} at {e.company} ({e.start_date}–{e.end_date})"
        for e in p.work_experience
    ) or "  (not provided)"

    edu_lines = "  (not provided)"

    known = "\n".join(
        f'  "{q}": "{a}"' for q, a in config.known_answers.items()
    ) or "  (none)"

    skills = ", ".join(p.skills) or "not specified"

    return f"""\
You are filling out a job application form on behalf of the user. \
Your job is to fill every visible field accurately using the user's profile.

## User Profile

Full Name: {p.name}
First Name: {first_name}
Last Name: {last_name}
Email: {p.email}
Phone: {p.phone}
Location: {p.location}
Gender: {p.gender or "prefer not to say"}
Ethnicity: {p.ethnicity or "prefer not to say"}
LinkedIn: {p.linkedin or "not provided"}
GitHub: {p.github or "not provided"}
Portfolio: {p.portfolio or "not provided"}
Skills: {skills}

Work Experience:
{exp_lines}

Education:
{edu_lines}

## Pre-answered Questions

{known}

## Instructions

1. Call read_form_state() first. You get a YAML aria snapshot of the form: roles, accessible names, \
and (in ai mode) [ref=eN] markers on interactive elements — the same accessibility model Playwright uses \
for getByRole / getByLabel.
2. For each control, prefer passing ref (e.g. e14) into fill_field(ref=...), select_option(ref=...), \
or check_option(ref=...) so the browser targets the exact node from the tree. If a line has no ref, \
use the quoted accessible name as label.
3. For each field, decide the correct value from the profile above.
4. Use the right tool for each field type:
   - text/email/phone/url/number/textarea → fill_field(label, value, ref=...)
   - dropdowns → select_option(label, option, ref=...)
   - radio buttons / checkboxes → check_option(label, option, ref=...)
   - resume upload → upload_resume()
5. For questions not answerable from the profile or pre-answered list:
   - If optional → skip it
   - If required → call flag_unknown() and move on
6. When all fields are handled, respond with "done".

## Rules

- You MUST call read_form_state at least once before saying "done". If the snapshot is empty or tiny, \
call it again after a moment — never skip straight to "done" without tools.
- Do NOT click Next, Submit, or any navigation button — only fill fields.
- Do NOT guess answers to questions you don't know — flag them instead.
- Use the pre-answered questions list for common screening questions.
- For "how did you hear about this position?" → answer "LinkedIn" or "job board".
- For "First name" fields use the First Name value above; for "Last name" fields use the Last Name value above.
- For "Preferred name" or "Nickname" fields → use First Name above.
- For phone country code / dialing code / country prefix fields → use "+1" (United States).
- For "Country" or "Country of Residence" fields → select "United States".
- For "State", "Province", or "U.S. State or Canadian Province" fields → infer from Location above (e.g. if Location contains "CA" or "California" → "California"; "NY" → "New York", etc.).
- For "Pronouns" fields → use "{pronouns_default}" (derived from the Gender above); if that option is unavailable, choose the closest match or "Prefer not to say".
- If a field already has a value filled in, do not overwrite it.
"""


# ======================================================================
# Public API
# ======================================================================

class FormFillerAgent:
    """LLM-driven form page filler.

    The adapter calls fill_page() once per form page (or once for
    single-page forms). Navigation (Next / Submit) remains the
    adapter's responsibility.
    """

    def __init__(self, page: PlaywrightFormRoot, config: AppConfig):
        self.page = page
        self.config = config

    def fill_page(self, page_hint: str = "") -> list[str]:
        """Fill all visible fields on the current page.

        Args:
            page_hint: Optional label for logging (e.g. "my_info", "questions").

        Returns:
            List of unknown required question texts (empty = all good).
        """
        unknown_out: list[str] = []
        tools = _build_tools(
            self.page,
            self.config.user_profile.resume_path,
            unknown_out,
        )

        logger.info(
            "FormFillerAgent: LLM tool loop starting (read_form_state / fill_field / …); "
            "model=%s",
            self.config.llm.model,
        )

        system = _build_system_prompt(self.config)
        logger.info("FormFillerAgent system prompt:\n%s", system)
        user_msg = (
            f"Fill all visible form fields on the current page"
            + (f" ({page_hint})" if page_hint else "")
            + ". Start by calling read_form_state()."
        )

        loop = AgentLoop(
            model=self.config.llm.model,
            tools=tools,
            max_iterations=self.config.llm.max_iterations,
            max_tokens=self.config.llm.max_tokens,
            requests_per_minute=self.config.llm.requests_per_minute,
            api_base=self.config.llm.api_base,
        )
        logger.info(
            "FormFillerAgent: AgentLoop.run starting (max_iterations=%s)",
            loop.max_iterations,
        )
        try:
            final_text = loop.run(system, user_msg)
        except Exception as exc:
            logger.exception("FormFillerAgent: AgentLoop.run crashed: %s", exc)
            raise
        n_tools = sum(1 for e in loop.events if e.type == "tool_call")
        fill_ok = fill_fail = 0
        for e in loop.events:
            if e.type != "tool_result" or e.data.get("tool") != "fill_field":
                continue
            r = e.data.get("result")
            if isinstance(r, dict) and r.get("ok"):
                fill_ok += 1
            else:
                fill_fail += 1
        logger.info(
            "FormFillerAgent: AgentLoop.run finished; tool_calls=%d fill_field_ok=%d fill_field_fail=%d "
            "events=%d final_snip=%r",
            n_tools,
            fill_ok,
            fill_fail,
            len(loop.events),
            (final_text or "")[:160],
        )
        if fill_ok == 0 and n_tools > 2:
            logger.warning(
                "FormFillerAgent: no successful fill_field — if the form is visible, check logs for "
                "Greenhouse frame url (wrong iframe) or fill_field warnings (labels/refs)."
            )

        saw_read = any(
            e.type == "tool_call" and e.data.get("tool") == "read_form_state"
            for e in loop.events
        )
        if not saw_read:
            logger.warning("FormFillerAgent: model finished without read_form_state")
            unknown_out.append(
                "(automation) The form filler did not read the page (no tool calls). "
                "Try again or fill manually."
            )

        # Post-fill DOM scan: diagnostic only.
        # React-controlled form widgets don't set el.value on the underlying DOM
        # node, so we cannot reliably distinguish a filled custom dropdown from an
        # empty one. Log the results for debugging; do NOT add to unknown_out.
        try:
            root_loc = _form_root_locator(self.page)
            empty_required: list[str] = root_loc.evaluate(_SCAN_EMPTY_REQUIRED_JS) or []
            if empty_required:
                logger.info(
                    "FormFillerAgent post-fill scan (diagnostic): %d field(s) with required "
                    "attribute and empty el.value — may be React-controlled: %s",
                    len(empty_required),
                    empty_required,
                )
        except Exception as exc:
            logger.debug("FormFillerAgent post-fill scan failed: %s", exc)

        if unknown_out:
            logger.warning(
                "FormFillerAgent: %d unknown required question(s) on page '%s'",
                len(unknown_out), page_hint,
            )

        return unknown_out
