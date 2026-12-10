"""Job Description (JD) parsing, skill detection, work mode, experience, and area tagging."""

from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup

EXPERIENCE_REGEX = re.compile(
    r"(\d+\s*[-–to]+\s*\d+\s*\+?\s*(?:years?|yrs?)|\d+\+?\s*(?:years?|yrs?)|freshers?)",
    re.IGNORECASE,
)

HYBRID_REGEX = re.compile(r"\b(hybrid|flexible\s+work|partial\s+remote)\b", re.IGNORECASE)
REMOTE_REGEX = re.compile(
    r"\b(remote|work\s+from\s+home|wfh|telecommute|100%\s+remote)\b", re.IGNORECASE
)
ONSITE_REGEX = re.compile(
    r"\b(on-?site|onsite|work\s+from\s+office|wfo|in-office)\b", re.IGNORECASE
)


def clean_jd_html_to_text(html_or_text: str) -> str:
    """Strip HTML tags, scripts, and styles and collapse whitespace into clean plain text."""
    if not html_or_text:
        return ""
    if "<" in html_or_text and ">" in html_or_text:
        soup = BeautifulSoup(html_or_text, "lxml")
        for tag in soup(["script", "style", "noscript", "svg"]):
            tag.decompose()
        text = soup.get_text(" ", strip=True)
    else:
        text = html_or_text
    return " ".join(text.split()).strip()


def make_jd_summary(full_jd: str, max_chars: int = 300) -> str:
    """Return a clean condensed summary of the first max_chars characters of the JD."""
    cleaned = " ".join((full_jd or "").split()).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max_chars - 3].rstrip() + "..."


def detect_skills(jd_text: str, skills: list[str]) -> list[str]:
    """Match JD text against a configurable list of target skills/keywords."""
    if not jd_text or not skills:
        return []

    lowered = jd_text.lower()
    matched: list[str] = []
    seen: set[str] = set()

    for skill in skills:
        skill_clean = skill.strip()
        if not skill_clean:
            continue
        kw = skill_clean.lower()
        if kw in seen:
            continue
        pattern = rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])"
        if re.search(pattern, lowered):
            seen.add(kw)
            matched.append(skill_clean)

    return matched


def extract_experience(jd_text: str) -> str:
    """Extract experience requirements such as '2-4 years', '0-1 yrs', or 'Fresher'."""
    if not jd_text:
        return "Not Specified"
    match = EXPERIENCE_REGEX.search(jd_text)
    if match:
        return " ".join(match.group(1).split())
    return "Not Specified"


def detect_work_mode(text: str) -> str:
    """Detect Onsite, Hybrid, or Remote from job description or location text."""
    if not text:
        return "Onsite"
    if HYBRID_REGEX.search(text):
        return "Hybrid"
    if REMOTE_REGEX.search(text):
        return "Remote"
    if ONSITE_REGEX.search(text):
        return "Onsite"
    return "Onsite"


def detect_area(
    jd_text: str,
    location_data: dict[str, Any] | None,
    target_city: str = "",
    default_area: str = "",
) -> str:
    """Scan JD text for local sectors/hubs (e.g. 'Phase 8B', 'IT City', 'IT Park')."""
    if not jd_text or not location_data:
        return default_area or "Not Specified"

    lowered = jd_text.lower()
    target_city_lower = target_city.strip().lower()

    for state_entry in location_data.get("states", []):
        for city_entry in state_entry.get("cities", []):
            city_name = str(city_entry.get("city", "")).strip()
            if target_city_lower and city_name.lower() != target_city_lower:
                continue
            for area_entry in city_entry.get("areas", []):
                area_name = str(area_entry.get("name", "")).strip()
                aliases = [str(a).strip().lower() for a in area_entry.get("aliases", [])]
                candidates = [area_name.lower(), *aliases]
                for alias in candidates:
                    if not alias:
                        continue
                    pattern = rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])"
                    if re.search(pattern, lowered):
                        return area_name

    return default_area or "Not Specified"
