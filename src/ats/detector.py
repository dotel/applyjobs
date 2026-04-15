from __future__ import annotations

import enum
import logging
import re
from urllib.parse import urlparse

logger = logging.getLogger(__name__)


class ATSType(enum.Enum):
    WORKDAY = "workday"
    GREENHOUSE = "greenhouse"
    LEVER = "lever"
    ICIMS = "icims"
    UNKNOWN = "unknown"


_HOSTNAME_PATTERNS: list[tuple[re.Pattern, ATSType]] = [
    (re.compile(r"myworkdayjobs\.com$"), ATSType.WORKDAY),
    (re.compile(r"(^|\.)greenhouse\.io$"), ATSType.GREENHOUSE),
    (re.compile(r"(^|\.)lever\.co$"), ATSType.LEVER),
    (re.compile(r"(^|\.)icims\.com$"), ATSType.ICIMS),
]


def detect_ats(url: str) -> ATSType:
    """Classify a URL to its ATS type by matching the hostname against known patterns."""
    try:
        parsed = urlparse(url if "://" in url else f"https://{url}")
        hostname = (parsed.hostname or "").lower()
    except Exception:
        logger.warning("Failed to parse URL: %s", url)
        return ATSType.UNKNOWN

    for pattern, ats_type in _HOSTNAME_PATTERNS:
        if pattern.search(hostname):
            return ats_type

    return ATSType.UNKNOWN
