from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class ApplyResult:
    """Outcome of an adapter's apply() call."""
    status: str  # "submitted" | "ready" | "stuck" | "failed"
    unknown_questions: list[str] = field(default_factory=list)
    error: str | None = None


class ATSAdapter(ABC):
    """Base class all ATS-specific adapters must implement."""

    @abstractmethod
    def apply(self, job_url: str) -> ApplyResult:
        """Navigate to the job URL and fill out the application form."""
        ...

    @abstractmethod
    def get_ats_type(self) -> str:
        """Return the ATS type identifier string (e.g. 'greenhouse')."""
        ...
