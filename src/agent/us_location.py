"""US-only job filter: drop listings whose location text clearly is not US-based.

Uses the structured ``location`` string (e.g. Greenhouse) plus an excerpt of the
description. Intentionally conservative on bare city names (e.g. no ``georgia``)
to avoid false rejects for US places.
"""
from __future__ import annotations

import re

# Canadian province / territory codes after a comma (e.g. "Toronto, ON").
_CA_PROVINCE = re.compile(
    r",\s*(ON|BC|AB|SK|MB|QC|NS|NB|PE|NL|YT|NT|NU)\b",
    re.IGNORECASE,
)

# Standalone country / region tokens (location is often just "Canada" or "Singapore").
_NON_US_COUNTRY_RE = re.compile(
    r"(?<!\bnew )\bmexico\b|"
    r"\b("
    r"canada|singapore|thailand|australia|germany|france|spain|italy|japan|china|india|"
    r"brazil|poland|netherlands|belgium|ireland|sweden|norway|denmark|finland|"
    r"austria|switzerland|portugal|greece|russia|ukraine|romania|czechia|hungary|"
    r"israel|taiwan|vietnam|philippines|indonesia|malaysia|new zealand|bangladesh|"
    r"pakistan|nigeria|kenya|south africa|egypt|argentina|chile|colombia|peru|"
    r"saudi arabia|united arab emirates|qatar|bangkok|uk\b"
    r")\b",
    re.IGNORECASE,
)

_DISQUALIFY_PHRASES = (
    "remote canada",
    "remote canadian",
    "remote uk",
    "remote u.k.",
    "remote poland",
    "remote eu",
    "remote europe",
    "remote india",
    "remote germany",
    "remote france",
    "remote spain",
    "remote ireland",
    "remote netherlands",
    "remote australia",
    "remote singapore",
    "remote japan",
    "remote china",
    "remote brazil",
    "remote mexico",
    "united kingdom",
    "great britain",
    "northern ireland",
    "(uk)",
    ", uk",
    " uk ",
    " / uk",
    "emea",
    " apac",
    " apac,",
    "latam",
    "lat am",
    "eu-only",
    "eu only",
    "europe only",
    "must be based in the uk",
    "must be located in canada",
    "based in london",
    "based in berlin",
    "based in toronto",
    "based in singapore",
    "based in dublin",
    "based in bangalore",
    "based in hyderabad",
)


def job_is_us_eligible(location: str, description: str) -> bool:
    """Return True if the listing does not clearly require non-US work location."""
    loc = location or ""
    desc = (description or "")[:8000]

    if _CA_PROVINCE.search(loc) or _CA_PROVINCE.search(desc[:3000]):
        return False

    blob = f"{loc} {desc}".lower()
    if _NON_US_COUNTRY_RE.search(blob):
        return False
    for phrase in _DISQUALIFY_PHRASES:
        if phrase in blob:
            return False
    if re.search(r"\bsoutheast asia\b", blob, re.IGNORECASE):
        return False

    return True
