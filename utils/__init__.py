"""Shared utilities for the unified job scraper pipeline."""

from utils.email_extractor import (
    EMAIL_REGEX,
    ExtractedEmail,
    extract_emails_from_html,
    extract_emails_from_text,
    filter_and_categorize_emails,
    normalize_email,
)
from utils.jd_analyzer import (
    clean_jd_html_to_text,
    detect_area,
    detect_skills,
    detect_work_mode,
    extract_experience,
    make_jd_summary,
)

__all__ = [
    "EMAIL_REGEX",
    "ExtractedEmail",
    "clean_jd_html_to_text",
    "detect_area",
    "detect_skills",
    "detect_work_mode",
    "extract_emails_from_html",
    "extract_emails_from_text",
    "extract_experience",
    "filter_and_categorize_emails",
    "make_jd_summary",
    "normalize_email",
]
