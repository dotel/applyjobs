from __future__ import annotations

import logging
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

logger = logging.getLogger(__name__)


class WorkExperience(BaseModel):
    company: str
    title: str
    start_date: str
    end_date: str


class UserProfile(BaseModel):
    name: str
    email: str
    phone: str
    location: str
    gender: str = ""
    ethnicity: str = ""
    linkedin: str = ""
    github: str = ""
    portfolio: str = ""
    resume_path: str = ""
    years_of_experience: int = 0
    work_experience: list[WorkExperience] = []
    skills: list[str] = []

    @model_validator(mode="after")
    def _validate_name(self):
        if not self.name or not self.name.strip():
            raise ValueError("user_profile.name must not be empty")
        parts = self.name.strip().split()
        if len(parts) < 2:
            raise ValueError(
                f"user_profile.name must have at least first and last name, got: '{self.name}'"
            )
        return self


class JobSearchConfig(BaseModel):
    titles: list[str] = []
    keywords: list[str] = []
    exclude_companies: list[str] = []
    min_experience: int = 0
    max_experience: int = 99
    career_urls: list[str] = []
    # If set, only career_pages.json rows with matching ``ats`` are used (e.g. greenhouse, workday).
    # Rows with ``enabled: false`` are always skipped. None = use all enabled rows.
    career_ats_allowlist: list[str] | None = None


class BrowserConfig(BaseModel):
    max_parallel: int = 3
    # Application flow (run_application): visible vs headless Chrome.
    headless: bool = False
    # Job scout / career crawl / read_page / career_navigator (separate from apply browser).
    # true = headless, false = headful window so you can watch navigation.
    scout_headless: bool = True
    stealth_mode: bool = True
    min_delay_seconds: float = 2
    max_delay_seconds: float = 5

    @model_validator(mode="after")
    def _validate_delays(self):
        if self.min_delay_seconds < 0:
            raise ValueError("browser.min_delay_seconds must be >= 0")
        if self.max_delay_seconds < self.min_delay_seconds:
            raise ValueError(
                "browser.max_delay_seconds must be >= browser.min_delay_seconds"
            )
        return self


class ApplicationConfig(BaseModel):
    auto_submit: bool = True
    screenshot_on_error: bool = True
    retry_failed: bool = True
    max_retries: int = 2
    # Use ApplicationNavigatorAgent (LLM) for Apply/Next/Review instead of fixed selectors.
    use_llm_navigator: bool = False

    @model_validator(mode="after")
    def _validate_retries(self):
        if self.max_retries < 0:
            raise ValueError("application.max_retries must be >= 0")
        return self


class LLMConfig(BaseModel):
    model: str = "gemini/gemini-2.0-flash"
    # LiteLLM: set for Ollama (e.g. http://localhost:11434). Omit for cloud APIs.
    api_base: str | None = None
    # Optional separate model for title reachability only; omit to use ``model`` everywhere.
    classifier_model: str | None = None
    classifier_api_base: str | None = None
    classifier_max_tokens: int = Field(default=128, ge=32, le=512)
    max_tokens: int = 2048
    # Gemini free tier: 15 RPM. Paid: 1000+. Set higher if you have quota.
    requests_per_minute: int = 15
    # Hard cap on agent loop iterations per run (each iteration = 1 LLM call).
    max_iterations: int = 20
    # Minimum minutes between agent runs to avoid burning through daily quota.
    min_run_interval_minutes: int = 60
    # Maximum total jobs to save in a single agent run.
    max_jobs_per_run: int = 200
    # Maximum jobs to save from a single company's career board.
    max_jobs_per_company: int = 50
    # LLM iterations for navigating custom (non-GH/Lever) career pages per crawl.
    career_navigator_max_iterations: int = 25
    # Max chars of body aria_snapshot per read_careers_snapshot call (large job grids
    # can exceed this; increase if you have a big context window and accept token cost).
    career_navigator_snapshot_max_chars: int = Field(default=120_000, ge=8_000, le=500_000)
    # ApplicationNavigatorAgent: max LLM iterations per navigation phase (open apply, next, review).
    application_navigator_max_iterations: int = 15

    @field_validator("api_base", "classifier_api_base", mode="before")
    @classmethod
    def _empty_api_base_none(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return v.strip() if isinstance(v, str) else v

    @field_validator("classifier_model", mode="before")
    @classmethod
    def _empty_classifier_model_none(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return v.strip() if isinstance(v, str) else v


class AppConfig(BaseModel):
    user_profile: UserProfile | None = None
    job_search: JobSearchConfig = JobSearchConfig()
    browser: BrowserConfig = BrowserConfig()
    application: ApplicationConfig = ApplicationConfig()
    llm: LLMConfig = LLMConfig()
    known_answers: dict[str, str] = {}


class ConfigError(Exception):
    """Raised when config.yaml is missing, malformed, or invalid."""


def load_config(path: str = "config.yaml") -> AppConfig:
    """Load and validate application config from a YAML file.

    user_profile is now optional — profile data lives in the database.
    Raises ConfigError with a human-readable message on any failure.
    """
    config_path = Path(path)
    if not config_path.exists():
        logger.info("config.yaml not found, using defaults")
        return AppConfig()

    try:
        with open(config_path) as f:
            raw = yaml.safe_load(f)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {config_path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError(
            f"Config file must be a YAML mapping, got {type(raw).__name__}"
        )

    try:
        config = AppConfig(**raw)
    except Exception as exc:
        raise ConfigError(f"Config validation failed: {exc}") from exc

    logger.info("Config loaded from %s", config_path)
    return config
