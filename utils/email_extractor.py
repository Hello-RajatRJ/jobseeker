"""Utilities for extracting, normalizing, and verifying career/HR email addresses."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup

# Strict email regex requested for scanning raw page text, mailto links, and job descriptions
EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")

# Recruitment-focused local-part prefixes
HR_CAREER_PREFIXES: tuple[str, ...] = (
    "hr",
    "careers",
    "career",
    "jobs",
    "job",
    "talent",
    "recruitment",
    "recruiting",
    "hiring",
    "people",
    "campus",
)

# General company contact prefixes
GENERAL_CONTACT_PREFIXES: tuple[str, ...] = (
    "info",
    "contact",
    "hello",
    "enquiry",
    "enquiries",
    "inquiry",
    "admin",
    "office",
    "connect",
)

# Image/asset extensions and retina suffixes that cause false positives
FALSE_POSITIVE_EXTENSIONS: tuple[str, ...] = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".ico",
    ".css",
    ".js",
    ".woff",
    ".woff2",
    ".ttf",
    ".pdf",
)

PLACEHOLDER_DOMAINS: frozenset[str] = frozenset(
    {
        "example.com",
        "example.org",
        "example.net",
        "domain.com",
        "yourdomain.com",
        "yourcompany.com",
        "company.com",
        "test.com",
        "email.com",
        "mail.com",
        "sentry.io",
        "sentry-next.wixpress.com",
        "wixpress.com",
        "placeholder.com",
    }
)

IGNORED_NOREPLY_PREFIXES: tuple[str, ...] = (
    "noreply",
    "no-reply",
    "donotreply",
    "do-not-reply",
    "mailer-daemon",
    "postmaster",
)

KNOWN_ATS_DOMAINS: tuple[str, ...] = (
    "zohorecruit.com",
    "zohorecruit.in",
    "greenhouse.io",
    "lever.co",
    "workday.com",
    "myworkdayjobs.com",
    "ashbyhq.com",
    "bamboohr.com",
    "smartrecruiters.com",
    "freshteam.com",
    "keka.com",
    "darwinbox.in",
    "darwinbox.com",
    "icims.com",
    "jobvite.com",
)


@dataclass(frozen=True, slots=True)
class ExtractedEmail:
    """Normalized and categorized email address."""

    email: str
    category: str  # "HR / Careers" or "General Contact"


def normalize_email(raw_email: str) -> str:
    """Lowercase an email, decode URL escapes, and strip query params or trailing punctuation."""
    cleaned = unquote(raw_email or "").strip()
    if cleaned.lower().startswith("mailto:"):
        cleaned = cleaned[7:]
    # Strip ?subject=... or similar URL parameters
    cleaned = cleaned.split("?", 1)[0].split("#", 1)[0]
    cleaned = cleaned.strip(" \t\r\n.,;:!?)>\"'")
    return cleaned.lower()


def _extract_registrable_domain(host: str) -> str:
    """Extract the base domain (e.g. 'netsolutions.com' from 'www.netsolutions.com')."""
    host = host.lower().split(":", 1)[0].strip(".")
    if host.startswith("www."):
        host = host[4:]
    parts = host.split(".")
    # Handle common two-level ccTLDs like .co.in, .org.in, .co.uk
    if len(parts) >= 3 and parts[-1] in {"in", "uk", "au"} and parts[-2] in {"co", "org", "net", "ac"}:
        return ".".join(parts[-3:])
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host


def is_valid_company_domain(email_domain: str, company_url: str) -> bool:
    """Verify the email domain matches the company's website domain or a known ATS domain."""
    if not email_domain or email_domain in PLACEHOLDER_DOMAINS:
        return False

    email_base = _extract_registrable_domain(email_domain)
    if email_base in PLACEHOLDER_DOMAINS:
        return False

    # Allow known ATS domains
    if any(email_domain == ats or email_domain.endswith(f".{ats}") for ats in KNOWN_ATS_DOMAINS):
        return True

    parsed = urlparse(company_url)
    site_host = parsed.netloc or parsed.path
    if not site_host:
        return True

    site_base = _extract_registrable_domain(site_host)
    return email_domain == site_base or email_domain.endswith(f".{site_base}")


def is_false_positive(email: str) -> bool:
    """Return True if the candidate looks like an asset filename, placeholder, or noreply address."""
    if not email or "@" not in email:
        return True

    local, _, domain = email.partition("@")
    if not local or not domain:
        return True

    if email.endswith(FALSE_POSITIVE_EXTENSIONS):
        return True
    if re.search(r"@\d+x\.", email):
        return True
    if domain in PLACEHOLDER_DOMAINS:
        return True
    if any(local == prefix or local.startswith(f"{prefix}.") or local.startswith(f"{prefix}_") for prefix in IGNORED_NOREPLY_PREFIXES):
        return True
    return False


def categorize_email(email: str) -> str | None:
    """Tag an email as 'HR / Careers' or 'General Contact' (None for generic support unless fallback)."""
    local = email.partition("@")[0]

    for prefix in HR_CAREER_PREFIXES:
        if local == prefix or local.startswith(f"{prefix}.") or local.startswith(f"{prefix}-") or local.startswith(f"{prefix}_") or prefix in local:
            return "HR / Careers"

    for prefix in GENERAL_CONTACT_PREFIXES:
        if local == prefix or local.startswith(f"{prefix}.") or local.startswith(f"{prefix}-") or local.startswith(f"{prefix}_"):
            return "General Contact"

    if local == "support" or local.startswith("support."):
        return "Support Fallback"

    # Other valid domain emails (e.g. mohali@company.com) treated as General Contact
    return "General Contact"


def extract_raw_candidates(text: str) -> list[str]:
    """Find all raw email-like strings in plain text using EMAIL_REGEX."""
    if not text:
        return []
    return EMAIL_REGEX.findall(text)


def extract_emails_from_html(
    html: str,
    company_url: str,
    allow_external_org_domains: bool = False,
) -> list[ExtractedEmail]:
    """Extract, normalize, validate, and tag emails from HTML (mailto links + visible text)."""
    if not html:
        return []

    soup = BeautifulSoup(html, "lxml")
    candidates: list[str] = []

    # 1. Scan mailto: anchor links
    for anchor in soup.select('a[href^="mailto:"], a[href^="MAILTO:"]'):
        href = str(anchor.get("href") or "")
        normalized = normalize_email(href)
        if normalized:
            candidates.append(normalized)
        candidates.extend(extract_raw_candidates(anchor.get_text(" ", strip=True)))

    # 2. Scan raw visible text (strip script/style noise first)
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    candidates.extend(extract_raw_candidates(soup.get_text(" ", strip=True)))

    return filter_and_categorize_emails(
        candidates,
        company_url,
        allow_external_org_domains=allow_external_org_domains,
    )


def extract_emails_from_text(
    text: str,
    company_url: str,
    allow_external_org_domains: bool = False,
) -> list[ExtractedEmail]:
    """Extract, normalize, validate, and tag emails from plain text / job descriptions."""
    return filter_and_categorize_emails(
        extract_raw_candidates(text),
        company_url,
        allow_external_org_domains=allow_external_org_domains,
    )


def filter_and_categorize_emails(
    raw_candidates: Iterable[str],
    company_url: str,
    allow_external_org_domains: bool = False,
) -> list[ExtractedEmail]:
    """Deduplicate, filter false positives, verify domain, and prioritize HR/Career emails."""
    seen: set[str] = set()
    hr_emails: list[ExtractedEmail] = []
    general_emails: list[ExtractedEmail] = []
    support_fallback: list[ExtractedEmail] = []

    for raw in raw_candidates:
        email = normalize_email(raw)
        if not email or email in seen:
            continue
        if not EMAIL_REGEX.fullmatch(email):
            continue
        if is_false_positive(email):
            continue

        domain = email.partition("@")[2]
        if not allow_external_org_domains and not is_valid_company_domain(domain, company_url):
            continue

        seen.add(email)
        category = categorize_email(email)
        if category == "HR / Careers":
            hr_emails.append(ExtractedEmail(email=email, category="HR / Careers"))
        elif category == "Support Fallback":
            support_fallback.append(ExtractedEmail(email=email, category="General Contact"))
        else:
            general_emails.append(ExtractedEmail(email=email, category="General Contact"))

    # Only include support@ if no HR/Career or other general email was found
    if not hr_emails and not general_emails and support_fallback:
        return support_fallback

    return hr_emails + general_emails
