# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Project Is

Job Agent — an AI-powered job application copilot. An LLM-driven **scout** discovers jobs (career page crawling + web search), evaluates fit, and **saves** matches for review. **Applying** is separate: use **Apply with automation** on the Jobs page (or `POST /api/jobs/{id}/apply-browser`), which runs Playwright with LLM tool-calling for form interaction (litellm, provider-agnostic). The scout does **not** call `apply_job`; it only discovers and saves.

Currently supports **Greenhouse** and **Workday** ATS platforms for automated apply. **Lever** is supported for discovery only (JSON API). Other ATS types are detected and saved for manual review.

## Commands

```bash
# Install dependencies
pip install -r requirements.txt
playwright install chromium   # once per machine / venv
cd frontend && npm install

# Run the API server (FastAPI + serves built frontend)
uvicorn src.api.app:app --reload

# Frontend
cd frontend && npm run dev               # dev server (Vite + React, proxies to API)
cd frontend && npm run build             # production build (served by FastAPI)
```

## Architecture

### Backend (Python)

- **`src/config.py`** — Pydantic models that validate `config.yaml` (user profile, job search prefs, browser settings, LLM config, known answers)
- **`src/runner.py`** — Orchestrator: detects ATS → creates DB records → launches browser → runs adapter → handles retries and status tracking. `run_application(..., keep_browser_open_for_user=True)` leaves the window open on **stuck** / **ready** (e.g. manual CAPTCHA or review before submit).
- **`src/resolver.py`** — Question answering pipeline with 3-tier matching: exact normalized match → substring containment → difflib similarity (≥0.80 threshold). Unanswered questions are stored in DB for future resolution.

**ATS layer (`src/ats/`):**
- `detector.py` — URL-based ATS classification via hostname regex patterns
- `base.py` — `ATSAdapter` ABC and `ApplyResult` dataclass
- `greenhouse.py` — Greenhouse adapter (single-page form); delegates filling to `FormFillerAgent`. If `application.use_llm_navigator`, `ApplicationNavigatorAgent` opens the posting → Apply; otherwise fixed selectors + waits. **URL normalisation**: `job-boards.greenhouse.io/CO/jobs/ID` is rewritten to `boards.greenhouse.io/embed/job_app?for=CO&token=ID` before any navigation — the listing page embeds the form behind a reCAPTCHA Enterprise gate (iframe stays `about:blank` in Playwright); `boards.greenhouse.io/CO/jobs/ID` redirects back on newer setups; the `/embed/job_app` endpoint is stable (Greenhouse cannot break it without destroying existing third-party embeds) and renders `#application_form` in the main document with no reCAPTCHA gate. On pages that still require an Apply click, waits for the form in main page or embed iframe; picks the frame with the most interactive fields. Waits up to ~90s; logs frame URLs for debugging.
- `workday.py` — Workday adapter; multi-page flow (My Info → Experience → Questions → EEO → Review). Detects page type via header text, delegates all field filling to `FormFillerAgent`. Handles sign-in gate bypass.

**Agent layer (`src/agent/`):**
- `core.py` — Generic `AgentLoop`: runs an autonomous LLM tool-calling loop until the model stops or hits `max_iterations` (from config; default 20). Provider-agnostic via litellm (`litellm.drop_params = True`). Emits `AgentEvent`s (`tool_call`, `tool_result`, etc.) for observability.
- `scout.py` — `JobScoutAgent`: discovers jobs using two strategies, evaluates fit, **saves** matches. Runs in a daemon thread, controllable via API. Tools: `search_jobs`, `crawl_careers_page`, `read_page`, `save_job`, `list_saved_jobs` only (no `apply_job`). Uses `browser.scout_headless` for the shared reading browser.
- `tools.py` — Scout tools above plus shared helpers. `read_page` uses `locator.aria_snapshot()` (accessibility YAML). `apply_job` exists for other callers but is **not** wired into the scout. Browser: scout tools share one session; `run_application()` uses a **separate** browser per apply (see `runner.py`).
- `application_navigator.py` — Optional LLM flow to open **Apply** from a job posting (Greenhouse path when `use_llm_navigator` is on).
- `form_filler.py` — `FormFillerAgent`: LLM-driven form filler. `read_form_state()` snapshots `#application_form` (or fallback root) via **`locator.aria_snapshot()`** — same accessibility model as `read_page`. On Playwright **1.59+**, `mode="ai"` adds `[ref=eN]`; on **1.58** (`requirements.txt`: `playwright>=1.58.0,<2`) the kwarg is omitted (no refs). **`fill_field` / `select_option` / `check_option`**: optional `ref` resolves with **`frame.page.locator("aria-ref=eN")`** (owner **Page**), because refs from iframe snapshots do not resolve on `Frame.locator` alone; label/role strategies use the **form Frame** (`get_by_label`, `get_by_role`, …). Tools: `read_form_state`, `fill_field`, `select_option`, `check_option`, `upload_resume`, `flag_unknown`. Logs `fill_field_ok` / `fill_field_fail` counts after a run.
- `prompts.py` — System prompt builder for the scout agent. Injects user profile, skills, experience, search preferences, career page list, and save instructions.

**Career pages registry:**
- `src/career_pages.py` — Loader/writer for `career_pages.json`. Thread-safe append with deduplication; auto-called when new Greenhouse/Lever boards are discovered during a run.
- `career_pages.json` — Community registry of company career pages (`{company, url, ats}` entries). Checked into the repo; the agent appends to it automatically as it finds new boards.

**API layer (`src/api/`):**
- `app.py` — FastAPI app with REST endpoints: jobs CRUD, applications + logs, questions + answering, scout agent start/stop/status, profile, stats. **`POST /api/jobs/{job_id}/apply-browser`** starts `run_application()` in a background thread (Greenhouse / Workday). Serves the built React frontend as SPA. CORS configured for Vite dev server.

**Browser (`src/browser/`):**
- `session.py` — Playwright browser lifecycle wrapper (context manager, screenshots, human-delay)
- `stealth.py` — Anti-detection JS patches (webdriver flag, plugins, chrome runtime stub). Stealth is enabled only for Workday.

**Database (`src/db/`):**
- SQLite via SQLAlchemy ORM (`jobagent.db`)
- `models.py` — Tables: `users`, `jobs`, `applications`, `custom_questions`, `application_logs`
- `repositories.py` — Repository pattern for all DB operations
- `database.py` — Engine/session factory with `session_scope()` context manager

### Frontend (React + TypeScript)

React 19 + React Router 7 + Vite + Tailwind CSS (CDN). Vite dev server proxies `/api` to `localhost:8000`.

- `src/api.ts` — typed API client (`fetch`-based) with interfaces matching backend response models
- `src/components/Layout.tsx` — sidebar nav with profile display, wraps all pages via `<Outlet />`
- `src/components/StatusBadge.tsx` — color-coded badge for application statuses and ATS types
- Pages: Dashboard (stat cards + quick actions), Jobs (list + detail panel + **Apply with automation** for supported ATS), Applications (table), Questions (answer inline), Agent (start/stop scout with live event log via polling)

## Configuration

Copy `config.yaml.example` to `config.yaml`. Keep it minimal: user profile fields now live in the DB (signup/profile UI), while YAML is mainly runtime defaults. Key sections:
- `browser` — headless mode for **apply** (`headless`), stealth, delays; **`scout_headless`** controls the scout’s shared reading browser (often `true` while apply uses a visible window)
- `application` — auto_submit, retries, screenshot on error; **`use_llm_navigator`** (Greenhouse) uses an LLM to reach Apply instead of selector-only navigation
- `llm` — model + optional `api_base` (e.g. `http://localhost:11434` for Ollama + `ollama_chat/qwen2.5:latest`)

## Key Design Decisions

- **Two-tier agent design**: Scout discovers with a **shared** reading browser (`browser.scout_headless`); each **apply** uses its **own** browser session via `run_application()`.
- **Scout vs apply**: Scout is **save-only** on the wire; automated apply is user-triggered (Jobs **Apply with automation** or `POST /api/jobs/{id}/apply-browser`).
- **Two-strategy discovery**: `crawl_careers_page` is the primary method — it hits Greenhouse/Lever JSON APIs directly (no CAPTCHA, structured data) and falls back to browser crawling for custom career pages. `search_jobs` (DuckDuckGo) is supplementary for finding jobs outside the registry.
- **Career pages registry**: `career_pages.json` is a checked-in list of company career pages. The agent appends new Greenhouse/Lever boards to it automatically as they are discovered, so coverage grows over time. Users can also add extra URLs by editing `career_pages.json` (or add a small UI/API later if needed).
- **Greenhouse/Lever JSON APIs**: For `boards.greenhouse.io/<slug>` and `jobs.lever.co/<slug>` URLs, `crawl_careers_page` uses the platforms' free public JSON APIs instead of the browser — instant structured results with no rendering overhead.
- **Navigation vs filling split**: ATS adapters own page navigation; `FormFillerAgent` only fills fields — keeps adapter logic testable without LLM calls.
- **Accessibility tree for reading and filling**: `read_page` and `read_form_state` both use Playwright **aria snapshots** (YAML), not raw HTML. On Playwright **1.59+**, `aria_snapshot(mode="ai")` adds `[ref=eN]`; on **1.58** (`playwright>=1.58.0,<2` in `requirements.txt`) there is no `mode` kwarg (no refs). **`aria-ref`** targets use the owning **`Page`** (`frame.page.locator("aria-ref=…")`); **label / role** targets use the **form `Frame`** from the adapter.
- **Greenhouse job-boards**: The application UI often loads in a **child iframe**; the adapter waits for embed iframes and **scores** frames by interactive field count under `#application_form` so automation targets the same document the user sees.
- **Provider-agnostic LLM**: All LLM calls go through litellm — set `llm.model` (and `llm.api_base` for Ollama local models). `AgentLoop` uses `litellm.drop_params = True` and `max_iterations` from config (default 20 in `core.py`).
- **Question learning**: `QuestionResolver` merges config answers with DB-stored answers (config wins on collision), so the system learns from previous applications.
- Stealth mode (JS patches) is only applied for Workday, not Greenhouse.
