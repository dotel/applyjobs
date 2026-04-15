"""Heuristic job-fit scorer.

Produces a 0-100 score from the posting body only (no title or location):

  Skills match    60 pts  -- user skills found in the job description
  Experience      40 pts  -- user's YOE vs seniority / years required in text

Hard gates:
- Clearly non-tech posting (from description text) -> score capped at 5.
- If the user has listed skills and none appear in the description, the score
  is capped low (~10): experience cannot compensate.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class FitResult:
    score: int          # 0-100
    reasons: list[str]  # short human-readable explanations


MAX_SCORE_WITHOUT_SKILL_MATCH = 10

_TECH_TITLE_KW = {
    "engineer", "engineering", "developer", "programmer", "architect",
    "scientist", "analyst", "data", "ml", "ai", "machine learning",
    "software", "hardware", "firmware", "embedded", "cloud", "devops",
    "sre", "reliability", "platform", "infrastructure", "backend",
    "frontend", "front-end", "back-end", "fullstack", "full-stack",
    "full stack", "mobile", "android", "ios", "security", "cyber",
    "network", "systems", "research", "robotics", "computer vision",
    "nlp", "llm", "generative", "quantum", "kernel", "compiler",
    "database", "dba", "site reliability", "technical program",
    "solutions engineer", "forward deployed", "implementation engineer",
    "it ", " it", "technical", "technology", "product engineer",
    "test engineer", "qa engineer", "automation engineer",
    "designer", " ux", "ui/", "ui ",
}

_NON_TECH_TITLE_KW = {
    "account executive", "account manager", "sales", "business development",
    "bdr", "sdr", "ae ", "recruiter", "recruiting", "talent acquisition",
    "hr ", "human resources", "people operations", "marketing",
    "copywriter", "content writer", "brand", "growth hacker",
    "legal", "counsel", "attorney", "paralegal", "compliance officer",
    "finance", "financial advisor", "accountant", "controller",
    "customer success", "customer support", "customer service",
    "operations analyst", "supply chain", "logistics", "procurement",
    "executive assistant", "office manager", "administrative",
    "pr ", "public relations", "communications manager",
    "project coordinator", "program coordinator",
    "business partner", "executive partner",
}


def listing_is_tech_target(title: str, description: str) -> bool:
    """True if title or description shows a technical/engineering-related role (strict).

    Used before saving jobs: non-tech titles are rejected; title+body must include at
    least one tech keyword (see _TECH_TITLE_KW). Multi-word phrases use substring
    match; single tokens use word boundaries (so ``data`` does not match ``metadata``).
    """
    t = (title or "").lower()
    if any(kw in t for kw in _NON_TECH_TITLE_KW):
        return False
    blob = f"{t} {(description or '')[:4000].lower()}"
    for kw in _TECH_TITLE_KW:
        if " " in kw:
            if kw in blob:
                return True
        else:
            escaped = re.escape(kw)
            if re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", blob, re.IGNORECASE):
                return True
    return False


_JUNIOR_KW = {"junior", "jr", "entry", "entry-level", "associate", "intern",
               "graduate", "new grad", "entry level", "junior level"}
_MID_KW    = {"mid", "mid-level", "mid level", "intermediate", " ii "}
_SENIOR_KW = {"senior", "sr", "lead", "principal", "staff", "architect",
               "level iii", "level 3"}
_LEAD_KW   = {"director", "vp", "vice president", "head of", "chief", "cto",
               "ceo", "vpe", "engineering manager", "manager"}

# When the body is at least this long, keyword seniority is inferred from the
# description first, then the title — explicit year counts always prefer body before title.
_DESCRIPTION_TRUST_MIN_LEN = 80


def _required_yoe(title: str, description: str) -> tuple[int, int]:
    """Return (min_years, max_years) inferred from posting text.

    Numeric requirements (e.g. '8+ years of experience') are matched in the
    **description first**, then the title. Keyword bands (senior, lead, …) use
    the description when it is substantial; otherwise title + description together.
    """
    desc = (description or "").strip()
    tit = (title or "").strip()

    patterns = [
        r"\((\d+)\s*\+\s*yoe\)",
        r"\b(\d+)\s*\+\s*yoe\b",
        r"(\d+)\s*[-–]\s*(\d+)\s*(?:years?|yrs?)",
        r"(\d+)\+\s*(?:years?|yrs?)",
        r"(?:minimum|at least|min\.?)\s+(\d+)\+\s*(?:years?|yrs?|yoe)\b",
        r"(?:minimum|at least|min\.?)\s+(\d+)\s*(?:years?|yrs?)\b",
        r"\b(\d+)\+?\s*years?\s+of\s+(?:[a-z]+\s+)?experience\b",
        r"\b(\d+)\+?\s*years?\s+experience\b",
        r"\b(\d+)\s*to\s*(\d+)\s*(?:years?|yrs?)\s+of\s+experience\b",
    ]

    def _first_pattern_match(blob: str) -> tuple[int, int] | None:
        if not blob:
            return None
        t = blob[:8000].lower()
        for pat in patterns:
            m = re.search(pat, t)
            if m:
                nums = [int(x) for x in m.groups() if x is not None]
                if len(nums) > 1:
                    return min(nums), max(nums)
                return nums[0], nums[0] + 3
        return None

    hit = _first_pattern_match(desc)
    if hit is not None:
        return hit
    hit = _first_pattern_match(tit)
    if hit is not None:
        return hit

    def _keyword_band(blob: str) -> tuple[int, int] | None:
        if not blob:
            return None
        t = blob[:8000].lower()
        if any(k in t for k in _LEAD_KW):
            return 8, 99
        if any(k in t for k in _SENIOR_KW):
            return 5, 99
        if any(k in t for k in _MID_KW):
            return 2, 5
        if any(k in t for k in _JUNIOR_KW):
            return 0, 2
        return None

    if len(desc) >= _DESCRIPTION_TRUST_MIN_LEN:
        band = _keyword_band(desc)
        if band is not None:
            return band
        band = _keyword_band(tit)
        if band is not None:
            return band
    else:
        band = _keyword_band(f"{tit} {desc}")
        if band is not None:
            return band

    return 0, 99


# Skip saving when implied min YOE is more than this many years above the profile.
DEFAULT_MAX_EXPERIENCE_GAP_BEFORE_SKIP = 1


def listing_experience_gap_too_large(
    user_years: int,
    title: str,
    description: str,
    *,
    max_gap: int = DEFAULT_MAX_EXPERIENCE_GAP_BEFORE_SKIP,
) -> bool:
    """True if the listing implies a minimum YOE more than ``max_gap`` above ``user_years``."""
    min_req, max_req = _required_yoe(title, description)
    if min_req == 0 and max_req == 99:
        return False
    return (min_req - int(user_years or 0)) > max_gap


def _skill_overlap(user_skills: list[str], job_text: str) -> list[str]:
    """Return user skills that appear in the job text (case-insensitive)."""
    text = job_text.lower()
    matched = []
    for skill in user_skills:
        escaped = re.escape(skill)
        if re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", text, re.IGNORECASE):
            matched.append(skill)
    return matched


_SKILLS_MAX = 60
_EXP_MAX = 40


def calculate_fit(
    job_title: str,
    job_description: str,
    user_skills: list[str],
    years_of_experience: int,
) -> FitResult:
    """Calculate a 0-100 fit score from the job description only (skills + experience)."""

    desc = job_description or ""

    if not listing_is_tech_target(job_title, desc):
        return FitResult(
            score=5,
            reasons=["Not a technical/engineering role (title + description)"],
        )

    reasons: list[str] = []
    total = 0

    matched_skills = _skill_overlap(user_skills, desc)
    if user_skills:
        ratio = len(matched_skills) / len(user_skills)
        skills_score = min(_SKILLS_MAX, round(ratio * _SKILLS_MAX))
    else:
        skills_score = _SKILLS_MAX // 2
    total += skills_score

    if matched_skills:
        reasons.append(
            "Skills matched: "
            + ", ".join(matched_skills[:6])
            + (f" +{len(matched_skills)-6} more" if len(matched_skills) > 6 else "")
        )
    else:
        reasons.append("No skill overlap in description")

    min_req, max_req = _required_yoe(job_title, desc)
    user_years = years_of_experience

    if min_req == 0 and max_req == 99:
        exp_score = _EXP_MAX // 2
        reasons.append(
            f"Experience: not specified in posting (you have ~{user_years} yrs)"
        )
    elif user_years < min_req:
        gap = min_req - user_years
        exp_score = max(0, _EXP_MAX - gap * 11)
        reasons.append(
            f"Experience gap: needs {min_req}+ yrs, you have ~{user_years} yrs"
        )
    elif max_req < 99 and user_years > max_req + 2:
        exp_score = round(18 * _EXP_MAX / 30)
        reasons.append(
            f"Overqualified: needs at most {max_req} yrs, you have ~{user_years} yrs"
        )
    else:
        exp_score = _EXP_MAX
        label = f"{min_req}+" if max_req == 99 else f"{min_req}-{max_req}"
        reasons.append(f"Experience: {label} yrs vs your ~{user_years} yrs")
    total += exp_score

    final = min(100, max(0, total))

    if user_skills and not matched_skills:
        final = min(final, MAX_SCORE_WITHOUT_SKILL_MATCH)
        reasons.insert(
            0,
            "Skill match required: none of your listed skills appear in the description",
        )

    return FitResult(score=final, reasons=reasons)
