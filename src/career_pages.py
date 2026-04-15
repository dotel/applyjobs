"""Loader and writer for the community career pages registry.

career_pages.json is a flat JSON array of objects:
  - company, url, ats (required strings; ats e.g. greenhouse, lever, workday, unknown)
  - enabled (optional bool, default true) — set false to keep the row but skip it in job search

The agent appends new Greenhouse/Lever boards automatically when discovered.
"""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

_DEFAULT_PATH = Path(__file__).resolve().parent.parent / "career_pages.json"
_write_lock = threading.Lock()


def load_career_pages(path: Path = _DEFAULT_PATH) -> list[dict]:
    """Load career pages from the JSON registry file."""
    if not path.exists():
        return []
    try:
        with open(path) as f:
            data = json.load(f)
        if not isinstance(data, list):
            return []
        return data
    except Exception as exc:
        logger.warning("Failed to load career_pages.json: %s", exc)
        return []


def filter_career_page_entries(
    pages: list[dict],
    *,
    allowed_ats: frozenset[str] | None = None,
) -> list[dict]:
    """Drop disabled rows and optionally keep only given ``ats`` values (lowercase)."""
    out: list[dict] = []
    for p in pages:
        if p.get("enabled") is False:
            continue
        url = p.get("url")
        if not url:
            continue
        ats = (p.get("ats") or "unknown").strip().lower()
        if allowed_ats is not None and ats not in allowed_ats:
            continue
        out.append(p)
    return out


def get_career_urls(
    path: Path = _DEFAULT_PATH,
    *,
    allowed_ats: frozenset[str] | None = None,
) -> list[str]:
    """Return registry URLs for the scout prompt (respects ``enabled`` and allowlist)."""
    pages = filter_career_page_entries(
        load_career_pages(path), allowed_ats=allowed_ats
    )
    return [p["url"] for p in pages]


def add_career_page(
    company: str,
    url: str,
    ats: str = "unknown",
    path: Path = _DEFAULT_PATH,
) -> bool:
    """Append a new career page to the registry if the URL isn't already present.

    Thread-safe. Returns True if added, False if duplicate.
    """
    with _write_lock:
        pages = load_career_pages(path)
        existing_urls = {p.get("url", "").rstrip("/").lower() for p in pages}
        if url.rstrip("/").lower() in existing_urls:
            return False

        pages.append({"company": company, "url": url, "ats": ats})
        pages.sort(key=lambda p: p.get("company", "").lower())

        try:
            with open(path, "w") as f:
                json.dump(pages, f, indent=2)
                f.write("\n")
        except Exception as exc:
            logger.warning("Failed to write career_pages.json: %s", exc)
            return False

        logger.info("Added career page: %s (%s)", company, url)
        return True
